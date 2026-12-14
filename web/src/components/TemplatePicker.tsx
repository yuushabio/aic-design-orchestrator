import { useCallback, useContext, useEffect, useState } from "react";
import { FolderOpen } from "lucide-react";
import { copyTemplate, deleteTemplate, fetchTemplates, saveTemplate, type ParamDoc, type TemplateInfo } from "../api/templates";
import { defaultNetlistFile, sanitizeNetlistFile } from "../lib/netlist";
import { DesignContext } from "../lib/designContext";
import { describeError } from "../lib/consoleLog";
import {
  canInsertDefault, docDefaultText, filterParamDocs, findTemplate, groupTemplates, isTemplateFile, isUserTemplate, nextParams, paramsText, suggestCopyName, templateNameProblem, parseTemplateParams, setParamPath, templateFileLabel, templateForFile, templateLabel, usable,
  type TemplateForm, type TemplatePurpose,
} from "../lib/templates";
import { BrowseDialog } from "./PathField";
import { Disclosure, Empty, Field, Notice, ui } from "./ui";
import css from "./PluginPicker.module.css";
import docsCss from "./TemplateDocs.module.css";

export type TemplatesState = {
  templates: TemplateInfo[];
  /** What was looked for and where, or why nothing was found and how to fix it (the backend's own words). */
  messages: string[];
  loading: boolean;
  error: unknown;
  backend: string;
  /** The backend works only from a template (BAG): the picker is shown even when it lists none. */
  driven: boolean;
  /** Extensions a template file may have ([] when a template cannot be given as a file). */
  fileAccept: string[];
  /** Saving user templates: present when the backend keeps some (its directory is known). */
  manage: TemplateManage | undefined;
};

/** What the picker needs to save, copy and delete user templates of one backend; `reload` re-reads the list and returns it. */
export type TemplateManage = { backend: string; pdk?: string; userDir: string; reload: () => Promise<TemplateInfo[]> };

const EMPTY: TemplatesState = { templates: [], messages: [], loading: false, error: null, backend: "", driven: false, fileAccept: [], manage: undefined };

/** Generator templates of a backend for a PDK (GET /backends/{name}/templates); a backend without any lists none. */
export function useTemplates(backend: string | null, pdk?: string): TemplatesState {
  const [state, setState] = useState<TemplatesState>(EMPTY);
  const reload = useCallback(async (): Promise<TemplateInfo[]> => {
    const r = await fetchTemplates(backend ?? "", pdk);
    const templates = r?.templates ?? [];
    setState((s) => (s.backend === backend ? { ...s, templates, messages: r?.messages ?? [] } : s));
    return templates;
  }, [backend, pdk]);
  useEffect(() => {
    if (!backend) { setState(EMPTY); return; }
    let alive = true;
    setState((s) => ({ ...s, templates: s.backend === backend ? s.templates : [], loading: true, error: null, backend }));
    Promise.resolve()
      .then(() => fetchTemplates(backend, pdk))
      .then(
        (r) => alive && setState({
          templates: r?.templates ?? [], messages: r?.messages ?? [], loading: false, error: null, backend,
          driven: Boolean(r?.template_driven), fileAccept: (r?.template_files ?? []).map((a) => a.toLowerCase()),
          manage: r?.user_template_dir ? { backend, ...(pdk ? { pdk } : {}), userDir: r.user_template_dir, reload } : undefined,
        }),
        (e) => alive && setState({ ...EMPTY, loading: false, error: e, backend }),
      );
    return () => { alive = false; };
  }, [backend, pdk, reload]);
  return state;
}

/** The documented options of the picked template: a searchable list with default, units and description, and a Set button that puts the default into the params JSON. */
function OptionsPanel({ docs, params, onParams }: { docs: Record<string, ParamDoc>; params: string; onParams: (text: string) => void }) {
  const [query, setQuery] = useState("");
  const shown = filterParamDocs(docs, query);
  const total = Object.keys(docs).length;
  return (
    <Disclosure summary="Options " count={`(${total} documented)`} testId="template-options">
      <input type="search" aria-label="search options" placeholder="Search options (name, description, units)" value={query} onChange={(e) => setQuery(e.target.value)} />
      <ul className={docsCss["list"]} aria-label="template options">
        {shown.map(([path, d]) => {
          const insertable = canInsertDefault(path, d);
          return (
            <li key={path} className={docsCss["item"]} data-testid="template-option" title={`${path}${d.source ? `\nsource: ${d.source}` : ""}`}>
              <div className={docsCss["head"]}>
                <code>{path}</code>
                <span className={ui["faint"]}>default <code data-testid="option-default">{docDefaultText(d)}</code>{d.units ? <> · {d.units}</> : null}</span>
                <button type="button" className="small" disabled={!insertable} aria-label={`set ${path}`}
                  title={insertable ? "Put the default into the parameters" : "Edit this one in the JSON (no plain default)"}
                  onClick={() => { const next = setParamPath(params, path, d.default); if (next !== null) onParams(next); }}>Set</button>
              </div>
              {d.description && <div className={ui["muted"]}>{d.description}</div>}
            </li>
          );
        })}
        {shown.length === 0 && <li className={ui["faint"]}>No option matches.</li>}
      </ul>
    </Disclosure>
  );
}

type Pending = { kind: "copy" | "saveas"; name: string } | { kind: "delete" };

/**
 * Where a template came from (bundled templates are read-only, user templates are the user's own) and what can be done
 * with it: copy it unchanged, save the edited parameters as a copy under a new name (asks for the name), save over a user
 * template, delete a user template. The stage keeps using the template the action leaves picked.
 */
function ManageBar({ manage, current, templates, value, onChange, params }: {
  manage: TemplateManage; current: TemplateInfo; templates: TemplateInfo[]; value: TemplateForm; onChange: (v: TemplateForm) => void;
  params: ReturnType<typeof parseTemplateParams>;
}) {
  const [pending, setPending] = useState<Pending | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const user = isUserTemplate(current);
  const problem = pending && pending.kind !== "delete" ? templateNameProblem(pending.name, templates) : null;
  const run = async (job: () => Promise<TemplateInfo | null>) => {
    setBusy(true); setError(null);
    try {
      const info = await job();
      await manage.reload();
      onChange(info ? { ...value, template: info.name, params: paramsText(info) } : { ...value, template: "", params: "" });
      setPending(null);
    } catch (e) { setError(e); } finally { setBusy(false); }
  };
  const start = (kind: "copy" | "saveas") => { setError(null); setPending({ kind, name: suggestCopyName(current, templates) }); };
  const confirm = () => {
    if (!pending) return;
    if (pending.kind === "delete") void run(async () => { await deleteTemplate(manage.backend, current.name, manage.pdk); return null; });
    else if (pending.kind === "copy") void run(() => copyTemplate(manage.backend, current.name, pending.name, undefined, manage.pdk));
    else if (params.ok) void run(() => copyTemplate(manage.backend, current.name, pending.name, params.value, manage.pdk));
  };
  return (
    <div data-testid="template-manage">
      <div className={css["row"]}>
        <span className={ui["badge"]} data-testid="template-source" title={user ? "Your own template: it can be saved over and deleted" : "Shipped with aicdo or the tool: read-only; copy it to change it"}>
          {user ? "user" : "bundled (read-only)"}
        </span>
        <button type="button" className="small" disabled={busy} onClick={() => start("copy")} title="Save an unchanged copy under a new name">Copy template</button>
        <button type="button" className="small" disabled={busy || !params.ok} onClick={() => start("saveas")} title="Save the parameters above as the defaults of a new template">Save as copy</button>
        {user && <button type="button" className="small" disabled={busy || !params.ok} title="Overwrite this template with the parameters above"
          onClick={() => void run(() => saveTemplate(manage.backend, current.name, params.ok ? params.value : {}, manage.pdk))}>Save</button>}
        {user && <button type="button" className="small" disabled={busy} onClick={() => { setError(null); setPending({ kind: "delete" }); }}>Delete</button>}
      </div>
      {pending && pending.kind !== "delete" && (
        <div className={css["row"]}>
          <input aria-label="new template name" value={pending.name} spellCheck={false} autoFocus aria-invalid={Boolean(problem)}
            onChange={(e) => setPending({ ...pending, name: e.target.value })} onKeyDown={(e) => { if (e.key === "Enter" && !problem) confirm(); }} />
          <button type="button" className="small" disabled={busy || Boolean(problem)} onClick={confirm}>Create</button>
          <button type="button" className="small ghost" onClick={() => setPending(null)}>Cancel</button>
          <span className={ui["faint"]} data-testid="template-name-problem">{problem ?? `Saved in ${manage.userDir}`}</span>
        </div>
      )}
      {pending && pending.kind === "delete" && (
        <div className={css["row"]}>
          <span>Delete the template {templateLabel(current)}?</span>
          <button type="button" className="small" disabled={busy} onClick={confirm}>Confirm delete</button>
          <button type="button" className="small ghost" onClick={() => setPending(null)}>Cancel</button>
        </div>
      )}
      {error !== null && error !== undefined && <Notice tone="err" testId="template-manage-error">{describeError(error)}</Notice>}
    </div>
  );
}

const CUSTOM = "__class__";
const FILE = "__file__";

type Props = {
  backend: string;
  /** "layout" disables schematic-only templates (they draw nothing); "netlist" accepts every template. */
  purpose: TemplatePurpose;
  templates: TemplateInfo[];
  messages?: string[];
  error?: unknown;
  /** The list is still being fetched (the picker says so instead of "no templates"). */
  loading?: boolean;
  /** Extensions a template file may have; when given, a Browse... button picks one from the server's roots. */
  fileAccept?: string[];
  value: TemplateForm;
  onChange: (v: TemplateForm) => void;
  /** The template From template last used, marked so the cell can be made from the same one. */
  lastUsed?: string | null;
  /** Saving user templates (the backend keeps some): shows the bundled/user badge and Copy / Save as copy / Save / Delete. */
  manage?: TemplateManage | undefined;
};

/**
 * Pick a generator template: the backend's own list (grouped by package, schematic-only ones tagged, description shown),
 * a template file browsed for on the server (BAG: a specs .yaml; the BAG workspaces are among the browsable roots), or a
 * class name typed under Advanced. Parameters are edited as JSON, prefilled from a listed template's own. With no
 * templates the picker says why (the backend's reason) instead of hiding.
 */
export function TemplatePicker({ backend, purpose, templates, messages = [], error, loading = false, fileAccept = [], value, onChange, lastUsed, manage }: Props) {
  const design = useContext(DesignContext)?.name ?? null;
  const groups = groupTemplates(templates);
  const current = findTemplate(templates, value.template);
  const file = !current && isTemplateFile(value.template, fileAccept) ? value.template : "";
  const custom = value.template !== "" && !current && !file;
  const [advanced, setAdvanced] = useState(custom);
  const [browsing, setBrowsing] = useState(false);
  const params = parseTemplateParams(value.params);
  const pick = (name: string) => {
    if (name === CUSTOM) { setAdvanced(true); return; }
    if (name === FILE) { setBrowsing(true); return; }
    const next = findTemplate(templates, name);
    onChange({ ...value, template: name, params: nextParams(value.params, current, next) });
  };
  const pickFile = (path: string) => {
    const hit = templateForFile(templates, path);
    onChange({ ...value, template: hit.template, params: nextParams(value.params, current, hit.info) });
    setBrowsing(false);
  };
  // Browse when the backend said a template can be a file; also when the list failed (then unfiltered), so the user
  // is never left with only a text field
  const hasError = error !== null && error !== undefined;
  const canBrowse = fileAccept.length > 0 || hasError;
  const count = `${templates.length} template${templates.length === 1 ? "" : "s"} of ${backend}`;
  const help = file
    ? <><span className={css["filePath"]} data-testid="template-file">{file}</span> <span className={ui["faint"]}>(template file; its parameters are not prefilled)</span></>
    : <>{current?.description && <span data-testid="template-description">{current.description} </span>}
      {current && current.name === lastUsed && <span className={ui["muted"]} data-testid="template-last-used">(the template From template used, so the netlist and the cell match) </span>}
      <span className={ui["faint"]}>{count}</span></>;
  return (
    <div className={css["picker"]} data-testid="template-picker">
      <Field label="Template" htmlFor="tpl-select" required help={help}>
        <div className={css["row"]}>
          <select id="tpl-select" aria-label="template" value={current ? current.name : file ? FILE : custom ? CUSTOM : ""} onChange={(e) => pick(e.target.value)}>
            {!current && !custom && !file && <option value="">{templates.length ? "(select a template)" : "(none listed)"}</option>}
            {file && <option value={FILE}>{templateFileLabel(file)} (file)</option>}
            {custom && <option value={CUSTOM}>{value.template} (class name)</option>}
            {groups.map((g) => (
              <optgroup key={g.package || "-"} label={g.package || "templates"}>
                {g.templates.map((t) => (
                  <option key={t.name} value={t.name} disabled={!usable(t, purpose)} title={t.description || t.name}>
                    {templateLabel(t)}{t.schematic_only ? " [schematic-only]" : ""}{isUserTemplate(t) ? " [user]" : ""}{t.name === lastUsed ? " (From template)" : ""}
                  </option>
                ))}
              </optgroup>
            ))}
          </select>
          {canBrowse && (
            <button type="button" className="small" onClick={() => setBrowsing(true)} aria-label="Browse for template" title={`Pick a template file (${fileAccept.join(", ")}) on the server`}>
              <FolderOpen size={14} /> Browse...
            </button>
          )}
        </div>
      </Field>
      {manage && current && <ManageBar manage={manage} current={current} templates={templates} value={value} onChange={onChange} params={params} />}
      {loading && templates.length === 0 && <Empty>Looking for the templates of {backend}...</Empty>}
      {!loading && hasError && (
        <Notice tone="err" testId="templates-error">
          Could not list the templates of {backend}: {describeError(error)}. You can still browse for a template file (Browse...), or enter a class name under Advanced.
        </Notice>
      )}
      {!loading && !hasError && templates.length === 0 && (
        <Notice tone="warn" testId="template-empty">
          No templates found for {backend}{messages.length ? `: ${messages.join("; ")}` : ""}.{" "}
          {canBrowse ? "You can still browse for a template file (Browse...), or enter a class name under Advanced." : "You can still enter a class name under Advanced."}
        </Notice>
      )}
      {current?.schematic_only && purpose === "netlist" && (
        <Notice tone="info" testId="template-schematic-only">Schematic-only template: it gives a netlist, no layout can be drawn from it.</Notice>
      )}
      {purpose === "netlist" && (
        <Field label="Netlist file name" htmlFor="tpl-netlist-file" testId="netlist-file-field"
          help={`The file of the design's netlist. Empty means ${value.template ? defaultNetlistFile(value.template) : "the template's name"}. A file the design already has is never overwritten.`}>
          <input id="tpl-netlist-file" aria-label="netlist file name" value={value.netlistFile ?? ""} spellCheck={false}
            placeholder={value.template ? defaultNetlistFile(value.template) : "template name"}
            onChange={(e) => onChange({ ...value, netlistFile: e.target.value })}
            onBlur={() => { const s = sanitizeNetlistFile(value.netlistFile ?? ""); if (s !== (value.netlistFile ?? "")) onChange({ ...value, netlistFile: s }); }} />
        </Field>
      )}
      <Field label="Template parameters" htmlFor="tpl-params" help="JSON object merged into the template's own parameters (prefilled from a listed template)."
        error={params.ok ? undefined : params.error}>
        <textarea id="tpl-params" aria-label="template params" className={css["paramsArea"]} value={value.params} spellCheck={false} aria-invalid={!params.ok}
          placeholder="{}" onChange={(e) => onChange({ ...value, params: e.target.value })} />
      </Field>
      {current?.param_docs && Object.keys(current.param_docs).length > 0 && (
        <OptionsPanel docs={current.param_docs} params={value.params} onParams={(text) => onChange({ ...value, params: text })} />
      )}
      <Disclosure summary="Advanced " count={canBrowse ? "(class name or file path)" : "(class name)"} open={advanced} onToggle={setAdvanced} testId="template-advanced">
        <Field label={canBrowse ? "Class name or file" : "Class name"} htmlFor="tpl-class"
          help={canBrowse
            ? "A generator class path (BAG: a lay_class, or a sch_class for a netlist), or the path of a template file, instead of a listed template."
            : "A generator class path instead of a listed template (BAG: a lay_class, or a sch_class for a netlist)."}>
          <input id="tpl-class" aria-label="template class" value={custom || file ? value.template : ""} placeholder="package.layout.Class"
            onChange={(e) => onChange({ ...value, template: e.target.value })} />
        </Field>
      </Disclosure>
      {browsing && (
        <BrowseDialog field="template" design={design} spec={{ kind: "file", accept: fileAccept }} initial={file} onPick={pickFile} onClose={() => setBrowsing(false)} />
      )}
    </div>
  );
}
