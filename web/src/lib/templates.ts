/** Pure logic of the generator template picker (BAG specs and the like) shared by From template and Cell creation. */
import type { ParamDoc, TemplateInfo } from "../api/templates";
import type { NetlistOrigin, StageStatus } from "../api/types";
import { parseJson } from "./schemaForm";

/** What the template is picked for: a netlist (any template) or a layout (schematic-only ones cannot). */
export type TemplatePurpose = "netlist" | "layout";

/** The picker's value: the template name (or a free-text class name) and its parameters as JSON text. */
export type TemplateForm = {
  template: string; params: string;
  /** From template only: the netlist file name the design stores the result under; empty or missing = the template's name. */
  netlistFile?: string;
};
export const emptyTemplate: TemplateForm = { template: "", params: "" };

export type TemplateGroup = { package: string; templates: TemplateInfo[] };

/** Templates grouped by package in first-seen order; templates without a package come last. */
export function groupTemplates(list: TemplateInfo[]): TemplateGroup[] {
  const groups = new Map<string, TemplateInfo[]>();
  for (const t of list) groups.set(t.package, [...(groups.get(t.package) ?? []), t]);
  const out = [...groups.entries()].map(([pkg, templates]) => ({ package: pkg, templates }));
  return [...out.filter((g) => g.package), ...out.filter((g) => !g.package)];
}

export function templateLabel(t: TemplateInfo): string {
  return t.label || t.name;
}

/** Whether the template is the user's own (saved over and deleted); anything else is bundled and read-only. */
export function isUserTemplate(t: TemplateInfo | undefined): boolean {
  return t?.source === "user" && t.readonly === false;
}

/** The rule of the server for a user template name: a letter, then letters, digits, `_` or `-`, at most 64 characters. */
export const TEMPLATE_NAME_RE = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/;

/** Why `name` is not a valid new template name (null when it is fine), or that it is taken by a listed template. */
export function templateNameProblem(name: string, list: TemplateInfo[]): string | null {
  if (!TEMPLATE_NAME_RE.test(name)) return "Start with a letter, then letters, digits, _ or - (at most 64 characters; no dots or slashes).";
  const hit = list.find((t) => t.label === name || (t.aliases ?? []).includes(name));
  return hit ? `A template named ${name} already exists (${hit.source ?? "bundled"}).` : null;
}

/** A name for a copy of `t` that is free in `list` (`inv_analog` gives `inv_analog_copy`, then `_copy2`...). */
export function suggestCopyName(t: TemplateInfo, list: TemplateInfo[]): string {
  const base = (t.label.split("/").at(-1) ?? t.label).replace(/[^A-Za-z0-9_-]/g, "_").replace(/^[^A-Za-z]+/, "") || "template";
  for (let i = 1; i < 100; i++) {
    const cand = `${base}_copy${i > 1 ? i : ""}`.slice(0, 64);
    if (!templateNameProblem(cand, list)) return cand;
  }
  return base;
}

/** Whether the template can serve the purpose (a schematic-only template draws no layout). */
export function usable(t: TemplateInfo, purpose: TemplatePurpose): boolean {
  return purpose === "netlist" || !t.schematic_only;
}

export function findTemplate(list: TemplateInfo[], name: string): TemplateInfo | undefined {
  return name ? list.find((t) => t.name === name) : undefined;
}

/**
 * The template to start from: `preferred` (the one From template used last) when it is listed and usable,
 * else the one the backend marks `default` (spec yaml `default: true`), else the first usable one.
 */
export function defaultTemplate(list: TemplateInfo[], purpose: TemplatePurpose, preferred?: string | null): TemplateInfo | undefined {
  const p = preferred ? findTemplate(list, preferred) : undefined;
  if (p && usable(p, purpose)) return p;
  return list.find((t) => t.default && usable(t, purpose)) ?? list.find((t) => usable(t, purpose));
}

/** The template's own parameters as editable JSON text ("" when it has none). */
export function paramsText(t: TemplateInfo | undefined): string {
  return t?.params && Object.keys(t.params).length ? JSON.stringify(t.params, null, 2) : "";
}

/**
 * The params text after switching from `prev` to `next`: the next template's own parameters, unless the user
 * has edited the text away from the previous template's defaults (then their edit is kept).
 */
export function nextParams(current: string, prev: TemplateInfo | undefined, next: TemplateInfo | undefined): string {
  const untouched = current.trim() === "" || current === paramsText(prev);
  return untouched ? paramsText(next) : current;
}

/** The params text as a JSON object (an empty text is {}), or why it is not one. */
export function parseTemplateParams(text: string): { ok: true; value: Record<string, unknown> } | { ok: false; error: string } {
  if (!text.trim()) return { ok: true, value: {} };
  const r = parseJson(text);
  if (!r.ok) return { ok: false, error: `Template parameters: ${r.error}` };
  if (typeof r.value !== "object" || r.value === null || Array.isArray(r.value)) return { ok: false, error: "Template parameters must be a JSON object" };
  return { ok: true, value: r.value as Record<string, unknown> };
}

/** The template From template last ran with (the netlist stage's stored params), so the cell can match it. */
export function lastTemplateUsed(stages: StageStatus[] | null | undefined): string | null {
  const st = stages?.find((s) => s.id === "netlist")?.state;
  if (!st || st.action !== "from_template") return null;
  const t = st.params?.["template"];
  return typeof t === "string" && t ? t : null;
}

/** The template (and its parameters) the Netlist stage made the design netlist from, null when it did not come from a template. */
export function netlistOrigin(design: { netlist_origin?: NetlistOrigin | null } | null | undefined): NetlistOrigin | null {
  const o = design?.netlist_origin;
  return o && o.template ? o : null;
}

/** "Template: ota_5t with 1 parameter, from the Netlist stage (job j1)": what Cell creation uses without a pick. */
export function originLine(o: NetlistOrigin, label: string): string {
  const n = Object.keys(o.params ?? {}).length;
  return `Template: ${label} with ${n === 0 ? "its default parameters" : `${n} parameter${n === 1 ? "" : "s"}`}, from the Netlist stage${o.job ? ` (job ${o.job})` : ""}`;
}

/** Cell creation request options for a template: the spec file (a template name) and its params as a JSON string. */
export function cellOptionsFor(form: TemplateForm): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  if (form.template) out["specs_file"] = form.template;
  if (form.params.trim()) out["params"] = form.params.trim();
  return out;
}

/** Cell creation options for a template picked next to a mode that needs one (`keep`): the mode's other options stay, the template's replace the old ones. */
export function cellOptionsWith(options: unknown, form: TemplateForm, keep: boolean): Record<string, unknown> {
  const rest = keep && options && typeof options === "object"
    ? Object.fromEntries(Object.entries(options as Record<string, unknown>).filter(([k]) => k !== "specs_file" && k !== "params"))
    : {};
  return { ...rest, ...cellOptionsFor(form) };
}

/** The picker's value held in cell creation options (`specs_file` + JSON `params`), if any. */
export function templateFromCellOptions(options: unknown): TemplateForm {
  const o = options && typeof options === "object" ? (options as Record<string, unknown>) : {};
  const t = o["specs_file"];
  const p = o["params"];
  return { template: typeof t === "string" ? t : "", params: typeof p === "string" ? p : p && typeof p === "object" ? JSON.stringify(p, null, 2) : "" };
}

/**
 * Whether a template value is a template file given by path (BAG: a specs .yaml): by its extension when the backend
 * said which ones it takes, else anything with a directory separator (a class path has dots, not slashes).
 */
export function isTemplateFile(template: string, accept: readonly string[]): boolean {
  const lower = template.toLowerCase();
  return accept.length > 0 ? accept.some((a) => lower.endsWith(a.toLowerCase())) : template.includes("/");
}

/** The listed template a browsed file is (same absolute path), if any; else the path itself as the template. */
export function templateForFile(list: TemplateInfo[], path: string): { template: string; info: TemplateInfo | undefined } {
  const hit = list.find((t) => t.path && t.path === path);
  return { template: hit ? hit.name : path, info: hit };
}

/** The file name a template file is shown as in the select (the last path component). */
export function templateFileLabel(path: string): string {
  return path.split("/").filter(Boolean).at(-1) ?? path;
}

/** The picker's value from a From template request (`template` + object `params`). */
export function templateFromRequest(params: Record<string, unknown> | undefined): TemplateForm {
  if (!params) return emptyTemplate;
  const t = params["template"];
  const p = params["params"];
  const f = params["netlist_file"];
  return {
    template: typeof t === "string" ? t : "", params: p && typeof p === "object" && Object.keys(p).length ? JSON.stringify(p, null, 2) : "",
    ...(typeof f === "string" && f ? { netlistFile: f } : {}),
  };
}

/** The documented options matching `query` (every word, in the path, description or units), in the backend's order. */
export function filterParamDocs(docs: Record<string, ParamDoc> | undefined, query: string): [string, ParamDoc][] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  return Object.entries(docs ?? {}).filter(([path, d]) => {
    const hay = `${path} ${d.description} ${d.units}`.toLowerCase();
    return words.every((w) => hay.includes(w));
  });
}

/** The default of an option as shown ("required", "-" when unset, else compact JSON). */
export function docDefaultText(d: ParamDoc): string {
  if (d.required) return "required";
  return d.default === null || d.default === undefined ? "-" : JSON.stringify(d.default);
}

/** Whether the option's default can be inserted into the JSON: a plain path (no list item) with a default. */
export function canInsertDefault(path: string, d: ParamDoc): boolean {
  return !path.includes("[]") && !d.required && d.default !== null && d.default !== undefined;
}

/** The params text with the option at the dotted `path` set to `value` (null when the text is not a JSON object or a parent is not an object). */
export function setParamPath(text: string, path: string, value: unknown): string | null {
  const parsed = parseTemplateParams(text);
  if (!parsed.ok) return null;
  const root = parsed.value;
  const keys = path.split(".");
  let node: Record<string, unknown> = root;
  for (const k of keys.slice(0, -1)) {
    const next = node[k];
    if (next === undefined) node[k] = {};
    else if (typeof next !== "object" || next === null || Array.isArray(next)) return null;
    node = node[k] as Record<string, unknown>;
  }
  node[keys[keys.length - 1] as string] = value;
  return JSON.stringify(root, null, 2);
}
