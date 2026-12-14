import { backendTitle } from "../lib/backendTitle";
import { useEffect, useMemo, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { ChevronsRight, Play, Trash2, Workflow } from "lucide-react";
import { api } from "../store/settings";
import { clearDraft, draftKey, getDraft, saveDraft, type BackendOpts, type StageDraft } from "../store/drafts";
import type { ActionStatus, BackendCompat, Constraints, Job, LibrarySummary, OpInfo, PdkInfo, StageState, StageStatus } from "../api/types";
import { useDesignCtx, useJobRevs } from "../lib/designContext";
import { designHref } from "../lib/route";
import { BackendField } from "../components/BackendField";
import { jobStage, resultJobFor, stageHistory, timeAgo } from "../lib/jobs";
import { buildForm, pruneValue, validate } from "../lib/schemaForm";
import { fromHereStages, hiddenFields, hideFields, LAYOUT_STAGES, notAsked, stageNumber, STAGE_LABELS, statusDot } from "../lib/stages";
import { constraintKind, FormContext, topScopeOf, type FormCtx, type NameRow } from "../lib/formContext";
import { buildSimParams, emptySim, simFormFromParams, simSetupError, type SimForm } from "../lib/sim";
import { isLayout, sourceError } from "../lib/simSource";
import { runLayoutSim, type SimSources } from "../api/sim";
import { useSimRun, useSuggestedTestbench } from "../lib/useSimRun";
import { defaultSubckt, parseSpice } from "../lib/spice";
import { SimRunCards } from "../components/SimRunCards";
import { SchemaForm } from "../components/SchemaForm";
import { PluginPicker } from "../components/PluginPicker";
import { AlgorithmPicker, useAlgorithms } from "../components/AlgorithmPicker";
import { AlgorithmList, useStageAlgorithms } from "../components/AlgorithmList";
import { chooseEntry, entryFor, entryInfo, entryRequest, pickable } from "../lib/algorithmList";
import { RenderPanel } from "../components/RenderPanel";
import { AbstractBlocks } from "../components/AbstractBlocks";
import { NetlistTemplatePicker, SubcircuitSplit } from "../components/NetlistTemplates";
import { PdkPicker } from "../components/PdkPicker";
import { PlacementSourceSelect } from "../components/PlacementSource";
import { cellGeneratorBlocker, cellRequestParams, onlyOptionsIn, onlyOptionsOf, chooseCell, currentOptions, effectiveBackend, fixedOptions, needsTemplate, pickProperties } from "../lib/algorithms";
import { cellOptionsWith, defaultTemplate, emptyTemplate, findTemplate, lastTemplateUsed, netlistOrigin, originLine, templateLabel, nextParams, parseTemplateParams, templateFromCellOptions, templateFromRequest, type TemplateForm } from "../lib/templates";
import { sanitizeNetlistFile } from "../lib/netlist";
import { TemplatePicker, useTemplates } from "../components/TemplatePicker";
import { describeError } from "../lib/consoleLog";
import { isRenderStage } from "../lib/renderSource";
import { pluginField, usePlugins } from "../lib/usePlugins";
import { AllPanel, DevicesPanel, NetlistTextPanel, SchematicPanel, useNetlistModel } from "../components/NetlistEditor";
import { ConsolePanel } from "../components/ConsolePanel";
import { DataPanel } from "../components/DataPanel";
import { useReveal, Workspace, type PanelDef } from "../components/Workspace";
import { useJobData } from "../lib/useJobData";
import { logUi } from "../store/console";
import { SimEditor } from "../components/SimEditor";
import { OutputPanel } from "../components/OutputPanel";
import { CheckResults } from "../components/CheckResults";
import { DrcResults } from "../components/DrcResults";
import { useMarkers } from "../lib/useMarkers";
import type { DrcRef } from "../lib/drcRules";
import { checkVerdict } from "../lib/verdict";
import { FlowDialog } from "../components/FlowDialog";
import { ClearJobsDialog } from "../components/ClearJobsDialog";
import { LayoutPanel } from "../components/LayoutViewer";
import { UploadCard, GenerationForm, buildGenParams, emptyGen, type GenForm } from "../components/Panels";
import { CheckField, Empty, ErrorBox, Field, FormGroup, Notice, PageHeader, RunBar, Section, StateChip, ui } from "../components/ui";
import { StageInputs, StageTemplate } from "../components/StageTemplate";
import { JobTable } from "./Jobs";

/** Stages that always offer the Layout view, even before there is a layout to show. */
const HISTORY_POLL_MS = 1500;
const HISTORY_POLL_MAX = 40;
const LAYOUT_PAGES = ["cell", "placing", "routing", "verification", "generation"];

/** Left-pane pointer to where the netlist is edited (the Netlist tab of the right pane). */
function NetlistHint() {
  const reveal = useReveal();
  return (
    <Notice tone="info">
      The netlist is edited in the Netlist panel (or the All view), with its Devices and Schematic views.
      {reveal && <> <button className="small" onClick={() => reveal("netlist")}>Show Netlist</button></>}
    </Notice>
  );
}

/** Request keys the simulation editor owns, so the generic form skips them. */
const SIM_KEYS = ["analyses", "sources", "corner", "temperature", "measures", "save", "testbench", "expose"];
const GEN_KEYS = ["template", "params", "outputs"];
/** Stage params of the planner (the foreign-cell policy and the options of the cell rebuild), not of the op request. */
const PLANNER_KEYS = ["foreign_cell", "cell_options"];

/** Request params the generic schema form shows: everything except the keys other editors or the design own. */
export function genericParams(last: Record<string, unknown> | undefined, op: string | null): Record<string, unknown> {
  if (!last) return {};
  const skip = new Set([...hiddenFields(op), ...PLANNER_KEYS, ...(op === "sim.run" ? SIM_KEYS : []), ...(op === "generator.generate" ? GEN_KEYS : [])]);
  return Object.fromEntries(Object.entries(last).filter(([k]) => !skip.has(k)));
}

/** The cell rebuild options of the last run as the picker's params (`{options}`), or none. */
export function rebuildFormFromParams(last: Record<string, unknown> | undefined): Record<string, unknown> {
  const o = last?.["cell_options"];
  return o && typeof o === "object" && !Array.isArray(o) && Object.keys(o).length ? { options: { ...(o as Record<string, unknown>) } } : {};
}

export function genFormFromParams(last: Record<string, unknown> | undefined): GenForm {
  if (!last) return emptyGen;
  const params = last["params"];
  return {
    template: typeof last["template"] === "string" ? last["template"] : "",
    params: params && typeof params === "object" && Object.keys(params).length ? JSON.stringify(params, null, 2) : "",
    outputs: Array.isArray(last["outputs"]) ? last["outputs"].map(String) : emptyGen.outputs,
  };
}

/** The form of a stage action before the user touches it: the last run's values where there are any, else the defaults. */
export function initialForm(last: Record<string, unknown> | undefined, o: { op: string | null; isCellCreate: boolean; isFromTemplate: boolean; foreignCell: "rebuild" | "error" | undefined; backend?: string | null }): StageDraft {
  return {
    backend: o.backend ?? "",
    pdk: o.isCellCreate && typeof last?.["pdk"] === "string" ? last["pdk"] : "",
    params: genericParams(last, o.op),
    sim: o.op === "sim.run" ? simFormFromParams(last) : simFormFromParams(null),
    gen: o.op === "generator.generate" ? genFormFromParams(last) : emptyGen,
    tpl: o.isFromTemplate ? templateFromRequest(last) : emptyTemplate,
    rebuild: o.foreignCell !== "error",
    cellRebuild: rebuildFormFromParams(last),
    perBackend: {},
  };
}

function pickKeys(o: Record<string, unknown>, keys: readonly string[]): Record<string, unknown> {
  return Object.fromEntries(keys.filter((k) => k in o).map((k) => [k, o[k]]));
}

/** The request keys that belong to one backend: its options and the placer / router it hosts. */
export const BACKEND_PARAM_KEYS = ["options", "placer", "router"] as const;

/**
 * The params of the last run as the form for `backend` starts from them: the backend's own keys (options, placer, router)
 * only when that run was made on this backend (a run with no recorded backend is taken as its own); another backend's
 * options mean nothing here and would show as its values.
 */
export function lastFor(last: Record<string, unknown> | undefined, ranOn: string | null | undefined, backend: string): Record<string, unknown> | undefined {
  if (!last || !ranOn || ranOn === backend) return last;
  return omitKeys(last, BACKEND_PARAM_KEYS);
}

function omitKeys(o: Record<string, unknown>, keys: readonly string[]): Record<string, unknown> {
  return Object.fromEntries(Object.entries(o).filter(([k]) => !keys.includes(k)));
}

/**
 * The stored draft of a form, unless a newer run of the same action (made elsewhere: the CLI, another tab) replaced
 * what it was edited from: then the server's params are the truth and the draft is dropped. A draft that was run from
 * here (`ran`) is superseded only by a job other than that run and the one that was last before it.
 */
export function resolveDraft(key: string, state: StageState, action: string): StageDraft | undefined {
  const d = getDraft(key);
  if (!d?.ran) return d;
  const lj = state.action === action ? state.last_job : null;
  if (lj && lj !== d.ran.job && lj !== d.ran.from) { clearDraft(key); return undefined; }
  return d;
}

export function StagePage({ design, stage, action: routeAction }: { design: string; stage: string; action: string | null }) {
  const ctx = useDesignCtx();
  const st: StageStatus | undefined = ctx.stages?.find((s) => s.id === stage);
  const actionId = routeAction ?? (stage === "netlist" ? "edit" : st?.default_action);
  const act: ActionStatus | undefined = st?.actions.find((a) => a.id === actionId);

  if (ctx.error && !st) return <div><ErrorBox error={ctx.error} /></div>;
  if (!st) return <div className={ui["muted"]}>Loading stage...</div>;
  if (!act) return <div className={ui["error"]}>Unknown action {actionId} for stage {stage}.</div>;
  return <StageBody key={`${stage}/${act.id}`} design={design} stage={st} act={act} />;
}

function StageBody({ design, stage, act: baseAct }: { design: string; stage: StageStatus; act: ActionStatus }) {
  const ctx = useDesignCtx();
  const d = ctx.design;
  // Routing may route a placement of another backend; then the backend list is the one for that placement.
  const handoffUi = stage.id === "routing" && baseAct.id === "route";
  const [handoff, setHandoff] = useState<BackendCompat[] | null>(null);
  const [handoffErr, setHandoffErr] = useState<unknown>(null);
  const [op, setOp] = useState<OpInfo | null>(null);
  const [opErr, setOpErr] = useState<unknown>(null);
  // Forms start from the params of the last run of this action (stored on the design's stage state)...
  const last = stage.state.action === baseAct.id ? stage.state.params : undefined;
  // Cell creation: the process of the job ("" = the default). The backend list is re-asked for the picked one.
  const isCellCreate = stage.id === "cell" && baseAct.id === "from_netlist";
  // From template: the picked generator template and its parameters (JSON text); the request gets `template` + `params`.
  const isFromTemplate = baseAct.op === "netlist.from_template";
  // ...unless the user already edited them: the draft (kept per design/stage/action across stage and tab switches,
  // the config hot reload and a page reload) wins until Reset.
  const key = draftKey(design, stage.id, baseAct.id);
  // the backend of the last run is part of "the last run's values" (when it is still offered)
  const lastBackend = last && stage.state.backend && baseAct.backends.some((b) => b.backend === stage.state.backend) ? stage.state.backend : null;
  const formOpts = { op: baseAct.op, isCellCreate, isFromTemplate, foreignCell: baseAct.foreign_cell, backend: lastBackend };
  // (the placer / router lists name hosts of plugins, not the backend of the run, so only Cell creation compares them here)
  const startLast = isCellCreate ? lastFor(last, stage.state.backend, effectiveBackend(baseAct, lastBackend ?? "")) : last;
  const [stored] = useState<StageDraft | undefined>(() => resolveDraft(key, stage.state, baseAct.id));
  const [initial] = useState<StageDraft>(() => stored ?? initialForm(startLast, formOpts));
  const [dirty, setDirty] = useState(() => stored !== undefined);
  const dirtyRef = useRef(dirty);
  // set when the form was run from here and not edited since: that job, and the last one before it
  const ranRef = useRef<StageDraft["ran"]>(stored?.ran);
  /** A setter the user drives: marks the form edited, so it is kept as a draft from now on. */
  const edited = <T,>(set: Dispatch<SetStateAction<T>>) => (v: SetStateAction<T>) => { ranRef.current = undefined; if (!dirtyRef.current) { dirtyRef.current = true; setDirty(true); } set(v); };
  const [params, setParams] = useState<Record<string, unknown>>(initial.params);
  const editParams = edited(setParams);
  const [pdk, setPdk] = useState<string>(initial.pdk);
  const [pdks, setPdks] = useState<PdkInfo[]>([]);
  const [detectedPdk, setDetectedPdk] = useState<string | null>(null);
  const [pdkBackends, setPdkBackends] = useState<BackendCompat[] | null>(null);
  const placementFrom = typeof params["placement_from"] === "string" ? params["placement_from"] : "";
  const act: ActionStatus = useMemo(() => {
    const list = handoff && placementFrom ? handoff : pdk && pdkBackends ? pdkBackends : null;
    return list
      ? { ...baseAct, backends: list, default_backend: list.some((b) => b.backend === baseAct.default_backend && b.ok) ? baseAct.default_backend : (list.find((b) => b.ok)?.backend ?? null) }
      : baseAct;
  }, [baseAct, handoff, placementFrom, pdk, pdkBackends]);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [sim, setSim] = useState<SimForm>({ ...emptySim, ...initial.sim });
  // what the server says about extracting the picked layout, and why the testbench builder is not ready (a missing role)
  const [simSources, setSimSources] = useState<SimSources | null>(null);
  const [simProblem, setSimProblem] = useState<string | null>(null);
  const [gen, setGen] = useState<GenForm>(initial.gen);
  const [tplForm, setTplForm] = useState<TemplateForm>(initial.tpl);
  const [backend, setBackend] = useState(initial.backend);
  // backends that cannot use the cell rebuild it; unchecked = refuse (stage param foreign_cell=error)
  const [rebuild, setRebuild] = useState(initial.rebuild);
  // the options of that rebuild (stage param cell_options), edited with the backend's cell generator picker
  const [cellRebuild, setCellRebuild] = useState<Record<string, unknown>>(initial.cellRebuild);
  // the backend-specific part of the form for each backend the user left, so coming back restores it
  const [perBackend, setPerBackend] = useState<Record<string, BackendOpts>>(initial.perBackend);
  const [overrideTpl, setOverrideTpl] = useState(stored?.overrideTpl ?? false);
  useEffect(() => {
    if (!dirty) return;
    saveDraft(key, { backend, pdk, params: draftParams(params), sim, gen, tpl: tplForm, rebuild, cellRebuild, perBackend, overrideTpl, ran: ranRef.current });
  }, [dirty, key, backend, pdk, params, sim, gen, tplForm, rebuild, cellRebuild, perBackend, overrideTpl]);
  const [library, setLibrary] = useState<LibrarySummary | null>(null);
  const [activeJob, setActiveJob] = useState<string | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [flow, setFlow] = useState<string[] | null>(null);
  const [clearing, setClearing] = useState(false);

  useEffect(() => {
    if (!handoffUi || !placementFrom) { setHandoff(null); setHandoffErr(null); return; }
    let alive = true;
    api.stageBackends(design, stage.id, { action: baseAct.id, placement_from: placementFrom })
      .then((b) => { if (alive) { setHandoff(b); setHandoffErr(null); } }, (e) => { if (alive) setHandoffErr(e); });
    return () => { alive = false; };
  }, [design, stage.id, baseAct.id, handoffUi, placementFrom]);

  useEffect(() => {
    if (!isCellCreate) return;
    let alive = true;
    api.pdks().then((p) => alive && setPdks(p), () => undefined);
    api.netlist(design).then((n) => alive && setDetectedPdk(n.detected_pdk ?? null), () => undefined);
    return () => { alive = false; };
  }, [design, isCellCreate, d?.updated_at]);

  useEffect(() => {
    if (!isCellCreate || !pdk) { setPdkBackends(null); return; }
    let alive = true;
    api.stageBackends(design, stage.id, { action: baseAct.id, pdk })
      .then((b) => { if (alive) setPdkBackends(b); }, () => { if (alive) setPdkBackends(null); });
    return () => { alive = false; };
  }, [design, stage.id, baseAct.id, isCellCreate, pdk]);

  useEffect(() => {
    setOp(null); setOpErr(null);
    if (!act.op) return;
    let alive = true;
    api.op(act.op).then((o) => alive && setOp(o), (e) => alive && setOpErr(e));
    return () => { alive = false; };
  }, [act.op]);

  const isSim = act.op === "sim.run";
  const isGen = act.op === "generator.generate";
  // Placing / Routing: the placer / router is picked from the plugin list (any backend whose op accepts it).
  const pField = pluginField(stage.id);
  const opHasPlugin = Boolean(pField && op?.request.properties && pField in op.request.properties);
  // The backend's own algorithms (GET /backends/{name}/algorithms) come first; a backend without any falls back to the plugin list.
  // Placing / Routing first ask for the providers (Backend select) and their placers / routers (plugins and the backends'
  // own engines): the user picks the backend, then the router; the host that runs a plugin follows. Only when that list is
  // unavailable do the backend's own algorithms / the plugin list below take over (its error is shown).
  const entriesState = useStageAlgorithms(design, pField && baseAct.op ? stage.id : null, baseAct.id, { placement_from: placementFrom }, d?.updated_at);
  const listPending = entriesState.loading;
  const listUi = Boolean(pField) && !listPending && entriesState.error == null && entriesState.entries.length > 0;
  const requestedAlg = pField && typeof params[pField] === "string" ? (params[pField] as string) : "";
  const selectedEntry = listUi ? entryFor(entriesState.entries, backend, requestedAlg) : undefined;
  const entryError = pField && !listPending && entriesState.error != null ? entriesState.error : null;
  const algBackend = opHasPlugin && !listUi && !listPending ? effectiveBackend(act, backend) : "";
  const alg = useAlgorithms(algBackend || null, pField);
  const algUi = opHasPlugin && alg.backend === algBackend && alg.algorithms.length > 0;
  const algPending = opHasPlugin && Boolean(algBackend) && (alg.backend !== algBackend || alg.loading);
  const pl = usePlugins(opHasPlugin && !algUi && !algPending && !listUi && !listPending ? pField : null);
  const pluginUi = opHasPlugin && !algUi && pl.plugins.length > 0;
  // Cell creation: how the chosen backend creates cells (IHP PCells, ALIGN primitives, a BAG template, ...)
  const cellBackend = isCellCreate ? effectiveBackend(act, backend) : "";
  const cellAlg = useAlgorithms(cellBackend || null, isCellCreate ? "cell" : null, pdk || d?.pdk || undefined);
  // Template-driven backends (BAG): From template and Cell creation share the template picker, fed by the
  // backend's template list for the process; the cell preselects the template the netlist was made from.
  // From template with no usable backend (BAG unconfigured) still asks the template-driven one, so the picker can say why
  // there is nothing to pick instead of leaving a bare text field.
  const tplBackend = isFromTemplate
    ? effectiveBackend(act, backend) || act.backends.find((b) => b.template_driven)?.backend || act.backends[0]?.backend || ""
    : isCellCreate || isGen ? effectiveBackend(act, backend) : "";
  const tpl = useTemplates(tplBackend || null, (isCellCreate ? pdk || d?.pdk : d?.pdk) || undefined);
  const tplPending = Boolean(tplBackend) && (tpl.backend !== tplBackend || tpl.loading);
  // From template always gets the picker (it lists, browses, or says why there is nothing). Cell creation gets it only
  // on a template-driven backend (BAG, even unconfigured: the action runs from `options.template`, not the netlist;
  // `BackendCompat.template_driven`, or the listing's `template_driven`). A backend whose templates are generator
  // examples (ALIGN, MAGICAL) still creates the cell from the netlist, so it gets its cell generators (ALIGN
  // primitives with "Snap devices to the grid") instead, never the template picker.
  const tplDriven = tpl.driven || Boolean((isCellCreate || isGen) && act.backends.find((b) => b.backend === tplBackend)?.template_driven);
  // a template-driven backend may also offer cell generators that need no template (BAG "devices": one cell per
  // device): they are the ones whose fixed request options name no template / spec file. Cell creation then offers
  // a mode select, and the template picker only shows in template mode.
  const modeAlgs = isCellCreate && tplDriven && cellAlg.backend === cellBackend
    ? cellAlg.algorithms.filter((a) => { const f = fixedOptions(a); return Object.keys(f).length > 0 && !("specs_file" in f) && !("template" in f); })
    : [];
  const modeAlg = modeAlgs.find((a) => { const o = currentOptions(params, "cell", false); return Object.entries(fixedOptions(a)).every(([k, v]) => o[k] === v); });
  // a mode that draws the rows of a template (BAG "one cell per row", `x-needs-template`) keeps the template picker next to it
  const modeNeedsTemplate = needsTemplate(modeAlg);
  const templateUi = Boolean(tplBackend) && !tplPending && (isFromTemplate || (isGen && tplDriven) || (isCellCreate && tplDriven && (!modeAlg || modeNeedsTemplate)));
  const templateNote = !isFromTemplate || !tplBackend ? null
    : tplPending ? "Looking for its templates..."
    : tpl.error !== null && tpl.error !== undefined ? "Its templates could not be listed (see Template below)."
    : tpl.templates.length ? `${tpl.templates.length} template${tpl.templates.length === 1 ? "" : "s"} for ${d?.pdk ?? "the design's process"}.`
    : `No templates for ${d?.pdk ?? "the design's process"} (see Template below).`;
  const lastUsed = lastTemplateUsed(ctx.stages);
  const cellTpl = templateFromCellOptions(params["options"]);
  // The Netlist stage recorded the template run that made the netlist: Cell creation uses it (the server fills it in
  // from the design when the request names none), unless the user overrides it below.
  const origin = netlistOrigin(d);
  const fromOrigin = isCellCreate && Boolean(origin) && !overrideTpl;
  const originInfo = origin ? findTemplate(tpl.templates, origin.template) : undefined;
  const cellUi = isCellCreate && !templateUi && cellAlg.backend === cellBackend && cellAlg.algorithms.length > 0;
  const modeOptionsUi = isCellCreate && templateUi && modeNeedsTemplate && cellAlg.backend === cellBackend;
  useEffect(() => {
    // first choice: the template From template used (when listed and usable), else the first usable one
    if (!templateUi || fromOrigin) return;
    if (isCellCreate && !cellTpl.template) {
      const t = defaultTemplate(tpl.templates, "layout", lastUsed);
      if (t) setParams((p) => ({ ...p, options: cellOptionsWith(p["options"], { template: t.name, params: nextParams(cellTpl.params, undefined, t) }, modeNeedsTemplate) }));
    } else if (isGen && !gen.template) {
      // Generation: the template the Netlist stage made the netlist from, else the first usable one
      // the record may name the template by its picker label or by its file (From template takes both)
      const made = origin ? tpl.templates.find((x) => x.name === origin.template || x.label === origin.template || `${x.package}/${x.label}` === origin.template) : undefined;
      const t = defaultTemplate(tpl.templates, "layout", made?.name ?? lastUsed);
      if (t) setGen((g) => ({ ...g, template: t.name, params: made && t.name === made.name && Object.keys(origin?.params ?? {}).length ? JSON.stringify(origin?.params, null, 2) : nextParams(g.params, undefined, t) }));
    } else if (isFromTemplate && !tplForm.template) {
      const t = defaultTemplate(tpl.templates, "netlist", lastUsed);
      if (t) setTplForm((f) => ({ template: t.name, params: nextParams(f.params, undefined, t) }));
    }
  }, [templateUi, isCellCreate, isFromTemplate, isGen, modeNeedsTemplate, cellTpl.template, cellTpl.params, tplForm.template, gen.template, origin, tpl.templates, lastUsed, fromOrigin]);
  const pickerPending = listPending || algPending || (opHasPlugin && !algUi && pl.loading); // no flash of the plain fields while looking
  const abstractsOp = act.op === "layout.create_from_netlist" || act.op === "generator.generate";
  // the backend that runs the request: the picked router's / placer's (the host of a plugin), else the backend select / default
  const runBackend = selectedEntry ? selectedEntry.backend : backend;
  const chosen = act.backends.find((b) => b.backend === (selectedEntry ? selectedEntry.backend : backend || act.default_backend));
  // The chosen backend's own options of this action (capability feature `options_schema`), shown as form fields
  const backendOptions = chosen?.ok && chosen.options_schema && Object.keys(chosen.options_schema.properties ?? {}).length > 0 ? chosen.options_schema : null;
  // Request fields nobody is asked for (the design or the engine fills them) and the ones only some backends take (the
  // op marks them; the selected backend lists the ones it takes): the form shows what this backend does with the action.
  const takes = chosen?.ok ? chosen.takes : undefined;
  // the design's abstract blocks have their own editor, shown for a backend that takes them (the op marks the field)
  const abstractsUi = abstractsOp && (takes ?? []).includes("abstracts");
  const hidden = useMemo(
    () => [...hiddenFields(act.op), ...notAsked(op?.request, takes), ...(abstractsOp ? ["abstracts"] : []), ...(isSim ? SIM_KEYS : []), ...(isGen ? GEN_KEYS : []), ...((pluginUi || algUi || listUi || pickerPending) && pField ? [pField, "options"] : []), ...(cellUi || backendOptions || (isCellCreate && (templateUi || tplPending)) ? ["options"] : []), ...(isFromTemplate && tplBackend ? ["template", "params", "netlist_file"] : [])],
    [act.op, op, takes, abstractsOp, isSim, isGen, pluginUi, algUi, listUi, pickerPending, pField, cellUi, backendOptions, isCellCreate, isFromTemplate, templateUi, tplPending, tplBackend],
  );
  const schema = useMemo(() => (op ? hideFields(op.request, hidden) : null), [op, hidden]);
  // the request fields the selected backend takes on its own (`x-feature`) are part of its Parameters; the others are
  // the action's general inputs, the same for every backend
  const ownKeys = useMemo(() => Object.entries(schema?.properties ?? {}).filter(([, p]) => typeof p["x-feature"] === "string").map(([k]) => k), [schema]);
  const ownSchema = useMemo(() => (schema && ownKeys.length > 0 ? pickProperties(schema, ownKeys) : null), [schema, ownKeys]);
  const generalSchema = useMemo(() => (schema ? hideFields(schema, ownKeys) : null), [schema, ownKeys]);
  const hasFields = generalSchema ? Object.keys(generalSchema.properties ?? {}).length > 0 : false;

  const libStamp = d?.layout?.device_lib ?? "";
  useEffect(() => {
    if (stage.id !== "cell" || !libStamp) { setLibrary(null); return; }
    let alive = true;
    api.deviceLibrary(design).then((l) => { if (alive) setLibrary(l); }, () => { if (alive) setLibrary(null); });
    return () => { alive = false; };
  }, [design, stage.id, libStamp, d?.updated_at]);

  const state = stage.state;
  const [history, setHistory] = useState<Job[]>([]);
  const [histTick, setHistTick] = useState(0);
  const reloadHistory = () => setHistTick((t) => t + 1);
  // the shared job events: any job of this design that started, changed state or ended (here, another stage, the CLI)
  const { jobsRev, doneRev } = useJobRevs();
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = (attempt: number) => {
      Promise.resolve().then(() => api.jobs())
        .then((js) => {
          if (!alive) return;
          const h = stageHistory(js, design, stage.id, d?.created_at);
          setHistory(h);
          // a run that is still going when the list is read (the design changes before the job ends): read again until it settles
          if (attempt < HISTORY_POLL_MAX && h.some((j) => j.state === "queued" || j.state === "running")) timer = setTimeout(() => load(attempt + 1), HISTORY_POLL_MS);
        }, () => undefined);
    };
    load(0);
    return () => { alive = false; clearTimeout(timer); };
  }, [design, stage.id, d?.updated_at, d?.created_at, activeJob, histTick, jobsRev, doneRev]);
  // a pinned run (own, a flow, a history row) gives way to a newer run of this stage, whoever started it: the page follows
  // the newest instead of staying on the old one until it is left and entered again
  const newestRun = history[0]?.id ?? null;
  const seenNewest = useRef<string | null | undefined>(undefined);
  useEffect(() => {
    const prev = seenNewest.current;
    seenNewest.current = newestRun;
    if (prev !== undefined && prev !== null && newestRun && newestRun !== prev && newestRun !== activeJob) setActiveJob(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [newestRun]);
  const jobId = activeJob ?? resultJobFor({ action: act.id, stateAction: state.action, lastJob: state.last_job, history });
  const backendTestbench = isSim && Boolean(backendOptions?.properties?.["testbench"]);
  // the canvas of a backend testbench run is the design's current layout, set when the run is submitted: never a value kept in the form
  const draftParams = (p: Record<string, unknown>): Record<string, unknown> => (backendTestbench ? withoutCanvas(p) : p);
  const shownOptions = draftParams(params)["options"];
  const optionValues = (shownOptions && typeof shownOptions === "object" ? shownOptions : {}) as Record<string, unknown>;
  const blocked = act.missing_inputs.length > 0;
  const idx = stageNumber(stage.id);
  const rebuilds = Boolean(act.op && chosen?.recreates_cell);
  // Request keys that belong to the backend: the placer / router and its options (or the cell generator's options).
  const backendKeys = useMemo(() => ["options", ...(pField ? [pField] : [])], [pField]);
  /**
   * Pick a backend. The backend-specific part of the form is remembered for the backend left and restored for one
   * picked again, so edits made for one backend never leak into another; a backend not visited yet starts where the
   * form started (the last run's values, or the defaults).
   */
  const changeBackend = (next: string) => {
    const from = effectiveBackend(act, backend);
    const to = effectiveBackend(act, next);
    if (from === to) { edited(setBackend)(next); return; }
    const mem = { ...perBackend, [from]: { params: pickKeys(params, backendKeys), cellRebuild, rebuild, tpl: tplForm } };
    const base = initialForm(lastFor(last, stage.state.backend, to), { ...formOpts, foreignCell: act.foreign_cell });
    const back = mem[to] ?? { params: pickKeys(base.params, backendKeys), cellRebuild: base.cellRebuild, rebuild: base.rebuild, tpl: base.tpl };
    setPerBackend(mem);
    setParams((p) => ({ ...omitKeys(p, backendKeys), ...back.params }));
    setCellRebuild(back.cellRebuild);
    setRebuild(back.rebuild);
    setTplForm(back.tpl);
    edited(setBackend)(next);
  };
  /** Drop the draft: back to the last run's values, or the defaults. */
  const reset = () => {
    clearDraft(key);
    dirtyRef.current = false;
    setDirty(false);
    ranRef.current = undefined;
    applyForm(initialForm(startLast, { ...formOpts, foreignCell: act.foreign_cell }));
    setErrors({}); setErr(null);
  };
  const applyForm = (f: StageDraft) => {
    setBackend(f.backend); setPdk(f.pdk); setParams(f.params); setSim(f.sim); setGen(f.gen); setTplForm(f.tpl);
    setRebuild(f.rebuild); setCellRebuild(f.cellRebuild); setPerBackend(f.perBackend); setOverrideTpl(false);
  };
  // The last run's params live on the server: a form nobody edited (or one that was run and not edited since) follows
  // them when another run of this action changes them (the CLI, another tab), instead of showing the old values.
  const lastKey = JSON.stringify([last ?? null, lastBackend]);
  const seenLast = useRef(lastKey);
  useEffect(() => {
    if (seenLast.current === lastKey) return;
    seenLast.current = lastKey;
    const lj = stage.state.last_job;
    if (dirtyRef.current) {
      const ran = ranRef.current;
      if (!ran || !lj || lj === ran.job || lj === ran.from) return;
      clearDraft(key); ranRef.current = undefined; dirtyRef.current = false; setDirty(false);
    }
    applyForm(initialForm(startLast, { ...formOpts, foreignCell: act.foreign_cell }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lastKey]);
  // Cell rebuild options: the cell generators of the rebuilding backend (what Cell creation shows for it), for the
  // process of the run; sent as the stage param `cell_options`, which the planner passes to the rebuild.
  const rebuildBackend = rebuilds && rebuild && chosen ? chosen.backend : "";
  const rebuildAlg = useAlgorithms(rebuildBackend || null, rebuildBackend ? "cell" : null, (typeof params["pdk"] === "string" && params["pdk"]) || d?.pdk || undefined);
  const rebuildUi = Boolean(rebuildBackend) && rebuildAlg.backend === rebuildBackend && rebuildAlg.algorithms.length > 0;
  const rebuildErr = rebuildBackend && rebuildAlg.backend === rebuildBackend && rebuildAlg.error !== null && rebuildAlg.error !== undefined ? rebuildAlg.error : null;
  const rebuildOptions = (): Record<string, unknown> | null => {
    if (!rebuildUi) return null;
    const o = pruneValue(cellRequestParams(cellRebuild, rebuildAlg.algorithms)["options"]) as Record<string, unknown> | undefined;
    return o && Object.keys(o).length ? o : null;
  };

  const collect = (): Record<string, unknown> | null => {
    if (schema) {
      const errs = validate(buildForm(schema), params);
      setErrors(errs);
      if (Object.keys(errs).length) { logUi("warn", `${stage.label}: not started, ${Object.keys(errs).length} parameter${Object.keys(errs).length === 1 ? " is" : "s are"} invalid (${Object.keys(errs).join(", ")})`); return null; }
    }
    let p = pruneValue(params) as Record<string, unknown>;
    if (listUi && pField) {
      // the router / placer the list shows is in the request even when the user never touched the selects
      const why = !selectedEntry ? `pick a ${pField}` : !pickable(selectedEntry) ? `${selectedEntry.title} ${selectedEntry.available ? `cannot take this layout: ${selectedEntry.compat_reason}` : `is unavailable: ${selectedEntry.reason}`}` : null;
      if (why || !selectedEntry) { setErr(new Error(why ?? "")); logUi("warn", `${stage.label}: not started, ${why}`); return null; }
      p = entryRequest(p, selectedEntry).params;
    }
    if (isCellCreate && pdk) p = { ...p, pdk };
    if (cellUi || modeOptionsUi) {
      // the generator the picker shows is in the request even when the user never touched the select
      const blocker = cellGeneratorBlocker(cellAlg.algorithms, p);
      if (blocker) { setErr(new Error(`${cellBackend}: ${blocker}`)); logUi("warn", `${stage.label}: not started, ${blocker}`); return null; }
      p = cellRequestParams(p, cellAlg.algorithms);
    }
    if (isCellCreate && templateUi && !fromOrigin) {
      const f = templateFromCellOptions(p["options"]);
      const parsed = parseTemplateParams(f.params);
      const why = !f.template ? (modeAlg ? `pick a template: ${modeAlg.label || modeAlg.name} draws the rows of the template` : `pick a template: ${tplBackend} draws a parameterized template and ignores the netlist`) : parsed.ok ? null : parsed.error;
      if (why) { setErr(new Error(why)); logUi("warn", `${stage.label}: not started, ${why}`); return null; }
    }
    if (isFromTemplate && tplBackend) {
      const t = templateRequest();
      if ("error" in t) { setErr(new Error(t.error)); logUi("warn", `${stage.label}: not started, ${t.error}`); return null; }
      p = { ...p, ...t.value };
    }
    // the Netlist stage's template is not sent: the server takes it from the design (the same record the line shows)
    if (isCellCreate && fromOrigin && p["options"] && typeof p["options"] === "object") p = { ...p, options: cellOptionsWith(p["options"], emptyTemplate, true) };
    if (rebuilds && !rebuild) p = { ...p, foreign_cell: "error" };
    else { const co = rebuildOptions(); if (co) p = { ...p, cell_options: co }; }
    if (isSim) {
      const error = backendTestbench ? null : simSetupError(sim) ?? simProblem ?? (isLayout(sim.source) ? sourceError(sim.source, simSources) : sourceError(sim.source, null));
      if (error) { setErr(new Error(error)); return null; }
      p = simulationRequest(p);
    }
    if (isGen) {
      const g = buildGenParams(gen);
      if (g.error) { setErr(new Error(g.error)); logUi("warn", `${stage.label}: not started, ${g.error}`); return null; }
      p = { ...p, ...g.value };
    }
    return p;
  };

  const runStage = async () => {
    setErr(null);
    const p = collect();
    if (!p) return;
    setBusy(true);
    try {
      const layoutSim = isSim && !backendTestbench && isLayout(sim.source) ? sim.source : null;
      const job = layoutSim
        // a layout is extracted first, then the testbench runs on the extracted netlist (one parent job)
        ? await runLayoutSim(design, { job: layoutSim.job, mode: layoutSim.mode, ...(layoutSim.backend ? { extract_backend: layoutSim.backend } : {}), ...(backend ? { backend } : {}), params: p })
        : await api.runStage(design, stage.id, { action: act.id, ...(runBackend ? { backend: runBackend } : {}), params: p });
      setActiveJob(job.id);
      // the draft now records this run: it stays (it is what the run used) until a different run replaces it
      ranRef.current = { job: job.id, from: stage.state.last_job ?? null };
      if (!dirtyRef.current) { dirtyRef.current = true; setDirty(true); } else saveDraft(key, { backend, pdk, params: draftParams(params), sim, gen, tpl: tplForm, rebuild, cellRebuild, perBackend, overrideTpl, ran: ranRef.current });
      logUi("info", `${stage.label}: ${act.label} submitted on ${job.backend || backend || "the default backend"} (job ${job.id})`);
      ctx.refresh();
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };

  const fromHere = () => {
    setErr(null);
    if (!collect()) return;
    setFlow(fromHereStages(stage.id, act.id, stage.default_action));
  };

  const configurable = Boolean(act.op) && act.id !== "import_gds";
  const lastHist = history[0];
  const shownJob = history.find((j) => j.id === jobId);
  // Verification: the verdict banner at the top of the pane shows the run the Results card shows (its live copy while it runs)
  const isCheck = stage.id === "verification";
  const netlistEditable = stage.id === "netlist" && act.id === "edit";
  const netlistOn = netlistEditable || Boolean(d?.netlist);
  const netlist = useNetlistModel(design, {
    editable: netlistEditable, enabled: netlistOn, onChanged: ctx.refresh,
    revision: d?.netlist_origin?.job ?? undefined,
  });
  const jobData = useJobData(jobId, () => { ctx.refresh(); reloadHistory(); });
  const simCircuit = useMemo(() => {
    if (!isSim || !netlist.text) return { pins: [], nodes: [] };
    const parsed = parseSpice(netlist.text);
    const top = defaultSubckt(parsed, d?.top);
    const circuit = parsed.subckts.find((s) => s.name === top) ?? parsed.top;
    const nodes = [...new Set([...circuit.ports, ...circuit.devices.flatMap((device) => device.nodes), "0"])];
    return { pins: circuit.ports.length ? circuit.ports : nodes, nodes };
  }, [d?.top, isSim, netlist.text]);
  // What the schema widgets of the forms pick from and save to: the netlist's devices and nets (name pickers), and the
  // design's shared constraints (fields bound with `x-bind: constraints.<kind>`, saved on the design at once).
  const deviceNames = useMemo<NameRow[] | null>(() => (netlistOn && netlist.loaded ? netlist.devices.map((r) => ({ name: r.name, scope: r.scope })) : null), [netlistOn, netlist.loaded, netlist.devices]);
  const netNames = useMemo<NameRow[] | null>(() => {
    if (!netlistOn || !netlist.loaded) return null;
    const parsed = parseSpice(netlist.text);
    const topName = defaultSubckt(parsed, d?.top);
    const circuit = parsed.subckts.find((x) => x.name === topName) ?? parsed.top;
    const scope = topScopeOf(deviceNames ?? [], d?.top);
    return [...new Set([...circuit.ports, ...circuit.devices.flatMap((dev) => dev.nodes)])].map((name) => ({ name, scope }));
  }, [netlistOn, netlist.loaded, netlist.text, d?.top, deviceNames]);
  const [boundState, setBoundState] = useState<Record<string, { busy: boolean; error: unknown }>>({});
  const constraintsRef = useRef<Constraints | null | undefined>(d?.constraints);
  constraintsRef.current = d?.constraints;
  const hasDesign = Boolean(d);
  const formCtx = useMemo<FormCtx>(() => ({
    names: (source) => (source === "devices" ? deviceNames : source === "nets" ? netNames : null),
    topScope: topScopeOf(deviceNames ?? [], d?.top),
    bound: (path) => {
      const kind = constraintKind(path);
      if (!kind || !hasDesign) return null;
      const save = (v: unknown) => {
        setBoundState((b) => ({ ...b, [kind]: { busy: true, error: null } }));
        const next = { ...(constraintsRef.current ?? {}), [kind]: v ?? [] } as Constraints;
        api.setConstraints(design, next).then(
          (res) => { constraintsRef.current = res.constraints; setBoundState((b) => ({ ...b, [kind]: { busy: false, error: null } })); ctx.refresh(); },
          (e) => setBoundState((b) => ({ ...b, [kind]: { busy: false, error: e } })),
        );
      };
      return { value: (d?.constraints as Record<string, unknown> | null | undefined)?.[kind], set: save, busy: boundState[kind]?.busy ?? false, error: boundState[kind]?.error ?? null };
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }), [deviceNames, netNames, d?.top, d?.constraints, hasDesign, design, boundState]);
  const layoutOn = Boolean(d?.layout) || LAYOUT_PAGES.includes(stage.id);
  // The banner's verdict comes from a check job of this action only: while a flow runs the shown job is its parent
  // ("Succeeded · flow"), so the banner then keeps the latest check job of the history.
  const liveJob = jobData.job && jobData.job.id === jobId ? jobData.job : shownJob ?? null;
  // a layout source runs as a parent job (extraction, then the simulation): its results are the simulation child's
  const simRun = useSimRun(isSim ? liveJob : null, jobData.artifacts);
  const suggestedTb = useSuggestedTestbench(isSim ? d?.netlist_origin : null, isSim ? d?.netlist_template : null, d?.pdk);
  const isActionJob = (j: Job | null | undefined): j is Job => Boolean(j && jobStage(j)?.action === act.id);
  const bannerJob = isActionJob(liveJob) ? liveJob : history.find(isActionJob) ?? null;
  // The DRC run the layout viewer marks up: the shown run when it is a finished DRC run (a failed one has no markers),
  // else (another check's tab) the latest finished DRC run of the design.
  const isDrcRun = (j: Job | undefined) => Boolean(j && jobStage(j)?.action === "drc" && j.state === "succeeded");
  // The live copy of the shown run first: the history list is read when the design changes, which the server does inside the
  // job before it counts as succeeded, so the list can still say "running" for a run that just finished.
  const drcShown = !isCheck ? null : isDrcRun(liveJob ?? undefined) ? liveJob : act.id !== "drc" ? history.find(isDrcRun) ?? null : null;
  const drcClean = drcShown ? checkVerdict(drcShown).kind === "clean" : false;
  const drcMarkers = useMarkers(isCheck && drcShown ? design : null, drcShown?.id ?? null);
  const [drcSel, setDrcSel] = useState<DrcRef | null>(null);
  const [drcFocus, setDrcFocus] = useState<(DrcRef & { seq: number }) | null>(null);
  const drcRun = drcShown?.id ?? null;
  useEffect(() => { setDrcSel(null); setDrcFocus(null); }, [drcRun]);
  const pickViolation = (ref: DrcRef) => { setDrcSel(ref); setDrcFocus((f) => ({ ...ref, seq: (f?.seq ?? 0) + 1 })); };

  const header = (
    <PageHeader num={idx} title={stage.label}
      status={<StateChip state={state.status} label={statusDot(state.status).label} />}
      meta={lastHist
        ? <span data-testid="last-run">Last run: {jobStage(lastHist)?.action ?? "?"} on <b>{backendTitle(lastHist.backend)}</b>, <StateChip state={lastHist.state} />{" "}
            {timeAgo(lastHist.started_at ?? lastHist.created_at)} · <a href={`#/jobs/${lastHist.id}`} className={ui["mono"]}>{lastHist.id}</a></span>
        : <span data-testid="last-run">{state.last_job ? <>Last run: {state.action} on <b>{state.backend ? backendTitle(state.backend) : "?"}</b></> : "No runs yet"}</span>}
      tabs={
        <nav className={ui["tabs"]} role="tablist" aria-label={`${stage.label} actions`}>
          {stage.actions.map((a) => (
            <a key={a.id} role="tab" aria-selected={a.id === act.id} href={designHref(design, stage.id, a.id)}
              className={`${ui["tab"]} ${a.id === act.id ? ui["tabOn"] : ""}`}>{a.label}</a>
          ))}
        </nav>
      } />
  );

  const data = (
    <>
      {netlistEditable && <NetlistHint />}
      {netlistEditable && d && <NetlistTemplatePicker design={d} onApplied={() => { ctx.refresh(); netlist.reload(); }} />}
      {netlistEditable && d && <SubcircuitSplit design={d} subckts={netlist.subckts} onChanged={ctx.refresh} />}
      {stage.id === "netlist" && act.id === "import" && (
        <UploadCard design={design} role="netlist" title="Upload a netlist file" accept=".sp,.spice,.cir,.cdl,.net,.txt" onDone={() => { ctx.refresh(); netlist.reload(); }} />
      )}
      {stage.id === "cell" && act.id === "import_gds" && (
        <UploadCard design={design} role="gds" title="Import a GDS file" accept=".gds,.gdsii,.gds2,.oas" onDone={ctx.refresh} />
      )}
      {d && abstractsUi && <AbstractBlocks design={d} onSaved={ctx.refresh} />}
    </>
  );
  const hasData = netlistEditable || (stage.id === "netlist" && act.id === "import") || (stage.id === "cell" && act.id === "import_gds") || Boolean(d && abstractsUi);

  // the generator / algorithm group: the template or cell generator picker, the backend's placer / router, or the plugin list
  const pickerGroup = isCellCreate && (templateUi || cellUi || (cellAlg.error !== null && cellAlg.error !== undefined))
    ? "Cell generator" : isFromTemplate && tplBackend ? "Template"
    : algUi || pluginUi ? (pField === "placer" ? "Placer" : "Router") : null;
  // Parameters shows only what the selected backend / algorithm / plugin declares for this action
  const declared = (listUi && Boolean(selectedEntry)) || cellUi || modeOptionsUi || algUi || pluginUi;
  const paramsOf = selectedEntry ? selectedEntry.title : chosen ? backendTitle(chosen.backend) : null;
  const configuration = configurable ? (
    <FormContext.Provider value={formCtx}>
    <Section title="Configuration" testId="configuration"
      aside={<>
        {dirty && (
          <button className="ghost small" data-testid="reset-form" onClick={reset}
            title={last ? "Back to the values of the last run" : "Back to the defaults"}>Reset</button>
        )}
        {op && <span className={ui["mono"]} title={op.summary}>{act.op}</span>}
      </>}>
      <ErrorBox error={opErr} />
      {listUi && pField ? (
        <FormGroup title={pField === "placer" ? "Placer" : "Router"} testId="group-picker">
          {handoffUi && (
            <PlacementSourceSelect design={design} version={d?.updated_at} value={placementFrom}
              onChange={(v) => editParams((p) => { const n = { ...p }; if (v) n["placement_from"] = v; else delete n["placement_from"]; return n; })} />
          )}
          <ErrorBox error={handoffErr} />
          <AlgorithmList field={pField} providers={entriesState.providers} entries={entriesState.entries} selected={selectedEntry} requested={requestedAlg}
            onPick={(e) => { edited(setBackend)(e.backend); editParams((p) => chooseEntry(p, e)); }} />
          {rebuilds && (
            <CheckField id="rebuild-cell" label={`Rebuild the cell with ${backendTitle(chosen?.backend)}`} checked={rebuild} onChange={edited(setRebuild)}
              help={`The current cell was made by another backend; ${chosen?.backend} rebuilds it from the netlist first. Unchecked: refuse instead.`} />
          )}
        </FormGroup>
      ) : listPending && pField ? (
        <FormGroup title={pField === "placer" ? "Placer" : "Router"} testId="group-picker"><div className={ui["muted"]}>Loading the {pField}s...</div></FormGroup>
      ) : (
      <FormGroup title="Backend" testId="group-backend">
        {entryError != null && <Notice tone="warn" testId="algorithm-list-error">Could not list the {pField}s: {describeError(entryError)}</Notice>}
        <BackendField act={act} value={backend} onChange={changeBackend} chosen={chosen} note={templateNote} />
        {rebuilds && (
          <CheckField id="rebuild-cell" label={`Rebuild the cell with ${backendTitle(chosen?.backend)}`} checked={rebuild} onChange={edited(setRebuild)}
            help={`The current cell was made by another backend; ${chosen?.backend} rebuilds it from the netlist first. Unchecked: refuse instead.`} />
        )}
        {isCellCreate && <PdkPicker value={pdk} onChange={edited(setPdk)} pdks={pdks} detected={detectedPdk} designPdk={d?.pdk} />}
        {handoffUi && (
          <PlacementSourceSelect design={design} version={d?.updated_at} value={placementFrom}
            onChange={(v) => editParams((p) => { const n = { ...p }; if (v) n["placement_from"] = v; else delete n["placement_from"]; return n; })} />
        )}
        <ErrorBox error={handoffErr} />
      </FormGroup>
      )}
      {(rebuildUi || rebuildErr !== null) && (
        <FormGroup title={`Cell rebuild options (${rebuildBackend})`} testId="group-cell-rebuild"
          aside={<span title={`Sent as the stage param cell_options; the same options Cell creation offers for ${rebuildBackend}`}>how {rebuildBackend} creates the cell</span>}>
          {rebuildErr !== null && <Notice tone="warn" testId="cell-rebuild-error">Could not list the cell generators of {rebuildBackend}: {describeError(rebuildErr)}</Notice>}
          {rebuildUi && <AlgorithmPicker field="cell" backend={rebuildBackend} algorithms={rebuildAlg.algorithms} params={cellRebuild} onChange={edited(setCellRebuild)} />}
        </FormGroup>
      )}
      {pickerGroup && (
        <FormGroup title={pickerGroup} testId="group-picker">
          {isCellCreate && cellAlg.error !== null && cellAlg.error !== undefined && (
            <Notice tone="warn" testId="cell-generators-error">Could not list the cell generators of {cellBackend}: {describeError(cellAlg.error)}</Notice>
          )}
          {modeAlgs.length > 0 && (
            <Field label="Mode" htmlFor="cell-mode" help={modeAlg ? (modeAlg.description ?? "") : "The backend draws one connected cell from a template (a generator spec); the netlist is not used."}>
              <select id="cell-mode" aria-label="cell mode" value={modeAlg?.name ?? ""}
                onChange={(e) => {
                  const a = modeAlgs.find((x) => x.name === e.target.value);
                  editParams((p) => (a ? chooseCell(p, a) : (() => { const n = { ...p }; delete n["options"]; return n; })()));
                }}>
                <option value="">Default template</option>
                {modeAlgs.map((a) => <option key={a.name} value={a.name} disabled={!a.available} title={a.reason ?? undefined}>{a.label || a.name}{a.available ? "" : " - unavailable"}</option>)}
              </select>
            </Field>
          )}
          {fromOrigin && origin && (
            <div data-testid="cell-template-origin">
              <Notice tone="info">{originLine(origin, originInfo ? templateLabel(originInfo) : origin.template)}</Notice>
              <button type="button" className="ghost small" data-testid="cell-template-override"
                onClick={() => { setOverrideTpl(true); editParams((p) => ({ ...p, options: cellOptionsWith(p["options"], { template: origin.template, params: Object.keys(origin.params).length ? JSON.stringify(origin.params) : "" }, modeNeedsTemplate) })); }}>
                Use a different template...
              </button>
            </div>
          )}
          {isCellCreate && templateUi && !fromOrigin && origin && (
            <Notice tone="warn" testId="cell-template-override-note">
              This overrides the template of the Netlist stage ({origin.template}): the cell may not match the design netlist.{" "}
              <button type="button" className="ghost small" data-testid="cell-template-back"
                onClick={() => { setOverrideTpl(false); editParams((p) => ({ ...p, options: cellOptionsWith(p["options"], emptyTemplate, modeNeedsTemplate) })); }}>Use the Netlist stage's template</button>
            </Notice>
          )}
          {isCellCreate && templateUi && !fromOrigin && (
            <TemplatePicker purpose="layout" backend={tplBackend} templates={tpl.templates} messages={tpl.messages} error={tpl.error} fileAccept={tpl.fileAccept} lastUsed={lastUsed} manage={tpl.manage}
              value={cellTpl} onChange={(v) => editParams((p) => ({ ...p, options: cellOptionsWith(p["options"], v, modeNeedsTemplate) }))} />
          )}
          {(cellUi || modeOptionsUi) && !modeAlg && <AlgorithmPicker part="select" field="cell" backend={cellBackend} algorithms={cellAlg.algorithms} params={params} onChange={editParams} />}
          {isFromTemplate && (templateUi || tplPending) && (
            <TemplatePicker purpose="netlist" backend={tplBackend} templates={tpl.templates} messages={tpl.messages} error={tpl.error} loading={tplPending} fileAccept={tpl.fileAccept} lastUsed={lastUsed} manage={tpl.manage}
              value={tplForm} onChange={edited(setTplForm)} />
          )}
          {algUi && pField && <AlgorithmPicker part="select" field={pField} backend={algBackend} algorithms={alg.algorithms} params={params} onChange={editParams} />}
          {pluginUi && pField && (
            <PluginPicker part="select" field={pField} plugins={pl.plugins} loading={pl.loading} error={pl.error}
              params={params} onChange={editParams} onReload={() => void pl.reload()} />
          )}
        </FormGroup>
      )}
      {(backendOptions || declared || ownSchema) && (
        <FormGroup title="Parameters" testId="group-parameters"
          aside={paramsOf ? <span title="What the selected backend, algorithm or plugin declares for this action; nothing else is listed here">{paramsOf}</span> : undefined}>
          {/* what the selected placer / router / cell generator declares: its options and the widgets it asks for */}
          {listUi && pField && selectedEntry && <AlgorithmPicker part="options" field={pField} backend={selectedEntry.backend} algorithms={[entryInfo(selectedEntry)]} params={params} onChange={editParams} />}
          {(cellUi || modeOptionsUi) && <AlgorithmPicker part="options" field="cell" backend={cellBackend} algorithms={modeAlg ? modeAlgs : cellAlg.algorithms} params={params} onChange={editParams} />}
          {algUi && pField && <AlgorithmPicker part="options" field={pField} backend={algBackend} algorithms={alg.algorithms} params={params} onChange={editParams} />}
          {pluginUi && pField && <PluginPicker part="options" field={pField} plugins={pl.plugins} params={params} onChange={editParams} onReload={() => void pl.reload()} />}
          {backendOptions && (
            <div data-testid="backend-options">
              <SchemaForm key={`${act.op}:${chosen?.backend}`} schema={backendOptions} value={optionValues}
                onChange={(o) => editParams((p) => ({ ...p, options: Object.fromEntries(Object.entries({ ...optionValues, ...o }).filter(([, v]) => v !== false && v !== undefined && v !== "")) }))} />
            </div>
          )}
          {/* request fields of the action that only some backends take, and this one does */}
          {ownSchema && <SchemaForm key={`${act.op}:own:${chosen?.backend}`} schema={ownSchema} value={params} onChange={editParams} errors={errors} />}
        </FormGroup>
      )}
      {(isSim || isGen || (generalSchema && hasFields)) && (
        <FormGroup title="General" testId="group-general" aside={<span title="Inputs of the action itself: the same whichever backend runs it">any backend</span>}>
          {isSim && <>
            {backendTestbench && <p>Uses the simulator backend’s canvas and testbench. Set the testbench and post-layout options under Parameters.</p>}
            <SimEditor value={sim} onChange={edited(setSim)} design={design} version={d?.updated_at} hasLayout={Boolean(d?.layout)} nodes={simCircuit.nodes}
              backendTestbench={backendTestbench} suggested={suggestedTb} onSources={setSimSources} onProblem={setSimProblem} />
          </>}
          {isGen && (
            <GenerationForm value={gen} onChange={edited(setGen)} op={op}
              templateSlot={templateUi || tplPending ? (
                <TemplatePicker purpose="layout" backend={tplBackend} templates={tpl.templates} messages={tpl.messages} error={tpl.error} loading={tplPending} fileAccept={tpl.fileAccept} lastUsed={lastUsed} manage={tpl.manage}
                  value={{ template: gen.template, params: gen.params }} onChange={(v) => edited(setGen)((g) => ({ ...g, ...v }))} />
              ) : undefined} />
          )}
          {generalSchema && hasFields && <SchemaForm key={act.op} schema={generalSchema} value={params} onChange={editParams} errors={errors} advanced />}
        </FormGroup>
      )}
      {schema && !hasFields && !ownSchema && !backendOptions && !declared && !isSim && !isGen && <Empty>{op?.summary}. Everything else this action needs comes from the design.</Empty>}
      {!op && !opErr && <Empty>Loading...</Empty>}
    </Section>
    </FormContext.Provider>
  ) : null;

  const runHint = blocked ? `Missing input: ${act.missing_inputs.join(", ")}`
    : `${act.label} on ${backend || act.default_backend || "the first usable backend"}${LAYOUT_STAGES.includes(stage.id) ? "; Run from here also runs the later layout stages" : ""}`;
  const run = configurable ? (
    <>
      <ErrorBox error={err} />
      <RunBar hint={runHint}>
        <button className="primary" disabled={busy || blocked || !op} onClick={() => void runStage()}><Play size={14} /> Run stage</button>
        {LAYOUT_STAGES.includes(stage.id) && (
          <button disabled={busy || blocked || !op} onClick={fromHere} title="Run this stage and the later layout stages as a flow"><ChevronsRight size={14} /> Run from here</button>
        )}
        <button disabled={!ctx.stages} onClick={() => setFlow(["cell", "placing", "routing", "verification"])}><Workflow size={14} /> Run flow...</button>
      </RunBar>
    </>
  ) : null;

  const results = jobId
    ? <OutputPanel key={jobId} jobId={jobId} data={jobData} summary={state.last_job === jobId ? state.summary : undefined}
        title={shownJob && jobStage(shownJob)?.action !== act.id ? `Results (${jobStage(shownJob)?.action ?? "run"})` : "Results"} />
    : configurable ? (
      <Section title="Results" testId="results">
        <Empty>No run of {act.label.toLowerCase()} yet. Configure it and press Run stage.</Empty>
      </Section>
    ) : null;

  const historyBlock = history.length > 0 ? (
    <Section title="History" aside={<>
      <span>{history.length} run{history.length === 1 ? "" : "s"} of {STAGE_LABELS[stage.id] ?? stage.label}; click a row to show it above</span>
      <button className="danger" onClick={() => setClearing(true)} title="Delete this stage's finished runs, except the ones the design still uses"><Trash2 size={13} /> Clear history</button>
    </>}>
      <JobTable jobs={history.slice(0, 25)} empty="No runs yet." selected={jobId} onSelect={(id) => { setActiveJob(id); }} label="stage history" />
      {clearing && (
        <ClearJobsDialog design={design} stage={stage.id} onClose={() => setClearing(false)}
          onDone={(r) => { if (activeJob && r.deleted.includes(activeJob)) setActiveJob(null); reloadHistory(); ctx.refresh(); }} />
      )}
    </Section>
  ) : null;

  const layoutNode = d?.layout ? (
    <div className={ui["fillCol"]} data-testid="stage-viewer">
      {isRenderStage(stage.id)
        ? <RenderPanel design={d} stage={stage.id} act={act} />
        : <LayoutPanel design={d} layout={d.layout} drcJob={drcShown?.id ?? null} drcClean={drcClean} stateKey={`${d.name}|${stage.id}`}
            markers={isCheck && drcShown ? drcMarkers.markers : undefined} focus={drcFocus} onMarkerSelect={(r) => setDrcSel(r)} />}
    </div>
  ) : <Empty>No layout yet. Create the cell first, then place and route it.</Empty>;
  const noNetlist = <Empty>No netlist yet. Add one on the Netlist stage.</Empty>;
  // every simulation run of the design is a card (class, source, ok / failed, metrics against targets, plots); a run still going is the first
  const simJobs = history.filter((j) => j.op === "sim.run");
  const live = simRun.job && !simJobs.some((j) => j.id === simRun.job?.id) ? [simRun.job] : [];
  const simCards = <SimRunCards design={design} jobs={[...live, ...simJobs]} selectedId={simRun.job?.id ?? null} onChanged={() => { reloadHistory(); ctx.refresh(); }} />;
  const panels: PanelDef[] = [
    { id: "layout", available: layoutOn || isSim, node: layoutNode },
    { id: "netlist", available: netlistOn, node: netlistOn ? <NetlistTextPanel model={netlist} /> : noNetlist },
    { id: "devices", available: netlistOn, node: netlistOn ? <DevicesPanel model={netlist} /> : noNetlist },
    { id: "schematic", available: netlistOn, node: netlistOn ? <SchematicPanel model={netlist} top={d?.top} pdk={d?.pdk} /> : noNetlist },
    { id: "all", available: netlistOn, node: netlistOn ? <AllPanel model={netlist} top={d?.top} pdk={d?.pdk} /> : noNetlist },
    { id: "waveform", available: isSim, node: simCards },
    { id: "console", available: true, node: <ConsolePanel data={jobData} /> },
    { id: "data", available: true, node: <DataPanel data={jobData} netlist={netlistOn ? netlist : null} /> },
  ];

  return (
    <>
      <Workspace stage={stage.id} panels={panels} controls={
        <StageTemplate
          header={header}
          verdict={isCheck ? (
            <>
              <CheckResults label={act.label} action={act.id} history={history} job={bannerJob} selected={jobId} onSelect={setActiveJob} />
              {drcShown && !drcClean && <DrcResults markers={drcMarkers.markers} note={drcMarkers.note} selected={drcSel} onSelect={pickViolation} />}
            </>
          ) : null}
          inputs={<StageInputs design={d} name={design} library={library} missing={act.missing_inputs} tops={netlist.subckts}
            onTop={async (top) => { try { await api.patchDesign(design, { top }); ctx.refresh(); logUi("info", `top cell set to ${top}`); } catch (e) { setErr(e); } }} />}
          data={hasData ? data : null}
          configuration={configuration}
          run={run}
          results={results}
          history={historyBlock}
        />} />
      {flow && ctx.stages && (
        <FlowDialog design={design} stages={ctx.stages} initial={flow}
          backends={backend ? { [stage.id]: backend } : {}}
          params={{ [stage.id]: (() => { try { return collectQuiet(); } catch { return {}; } })() }}
          onClose={() => setFlow(null)}
          onStarted={(id) => { ctx.setFlowJob(id); setActiveJob(id); logUi("info", `flow started (job ${id})`); ctx.refresh(); }} />
      )}
    </>
  );


  /** From template request fields from the picker: `template` and (when any) `params`, or why they are not valid. */
  function templateRequest(): { value: Record<string, unknown> } | { error: string } {
    if (!tplForm.template) return { error: `pick a template: ${tplBackend} generates the netlist from a template` };
    const r = parseTemplateParams(tplForm.params);
    if (!r.ok) return { error: r.error };
    const file = sanitizeNetlistFile(tplForm.netlistFile ?? "");
    return { value: { template: tplForm.template, ...(Object.keys(r.value).length ? { params: r.value } : {}), ...(file ? { netlist_file: file } : {}) } };
  }

  function collectQuiet(): Record<string, unknown> {
    let p = pruneValue(params) as Record<string, unknown>;
    if (selectedEntry) p = entryRequest(p, selectedEntry).params;
    if (isCellCreate && pdk) p = { ...p, pdk };
    if (cellUi) p = onlyOptionsOf(cellRequestParams(p, cellAlg.algorithms), cellAlg.algorithms);
    else if (backendOptions && !isSim && !(pluginUi || algUi || listUi || pickerPending || modeOptionsUi || templateUi)) p = onlyOptionsIn(p, backendOptions);
    if (isFromTemplate && tplBackend) { const t = templateRequest(); if ("value" in t) p = { ...p, ...t.value }; }
    const co = rebuildOptions();
    if (co) p = { ...p, cell_options: co };
    if (isSim) p = simulationRequest(p);
    if (isGen) { const g = buildGenParams(gen); if (g.value) p = { ...p, ...g.value }; }
    return p;
  }

  function simulationRequest(p: Record<string, unknown>): Record<string, unknown> {
    const request = { ...p, ...buildSimParams(backendTestbench ? { ...emptySim, corner: sim.corner } : sim) };
    const layout = d?.layout;
    if (!backendTestbench) return request;
    const own = withoutCanvas(request);
    if (layout?.kind === "session" && layout.backend === chosen?.backend && layout.canvas && !optionValues["sample"]) {
      return { ...own, options: { ...(own["options"] as Record<string, unknown> | undefined), canvas: layout.canvas } };
    }
    return own;
  }
}

/** The request params without `options.canvas` (a canvas name kept by an earlier run is stale: it follows the design layout). */
function withoutCanvas(p: Record<string, unknown>): Record<string, unknown> {
  const o = p["options"];
  if (!o || typeof o !== "object" || !("canvas" in o)) return p;
  const { canvas: _stale, ...rest } = o as Record<string, unknown>;
  return { ...p, options: rest };
}
