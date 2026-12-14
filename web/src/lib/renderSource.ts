/** Pure logic of the render source selector and the compare view (Cell creation, Placing, Routing). */
import type { ActionStatus } from "../api/types";
import type { DesignRenders, RenderInfo, RenderStage } from "../api/renders";
import type { ViewerSource } from "../components/LayoutViewer";
import type { LayerVisibility, ViewLayer } from "./layoutView";

export const RENDER_STAGES: readonly string[] = ["cell", "placing", "routing"];

export function isRenderStage(stage: string): stage is RenderStage {
  return RENDER_STAGES.includes(stage);
}

/** A choice in a source select: the design's current layout (job null) or one render. */
export type SourceChoice = { job: string | null; /** Cell stage: the job's own preview layout (the devices row), not its gallery. */ preview?: boolean };
export const CURRENT: SourceChoice = { job: null };

export type SourceBackend = {
  backend: string;
  /** Can run the stage's action now. */
  ok: boolean;
  /** Why it can or cannot (tooltip / greyed option). */
  reason: string;
  renders: RenderInfo[];
};

/** Every backend that can run the action (with availability) plus backends that only have past renders. */
export function sourceBackends(act: ActionStatus | undefined, renders: DesignRenders | null): SourceBackend[] {
  const byBackend = new Map<string, RenderInfo[]>((renders?.backends ?? []).map((b) => [b.backend, b.renders]));
  const out: SourceBackend[] = (act?.backends ?? []).map((b) => ({
    backend: b.backend, ok: b.ok, reason: b.reason, renders: byBackend.get(b.backend) ?? [],
  }));
  for (const [backend, list] of byBackend) {
    if (!out.some((o) => o.backend === backend)) out.push({ backend, ok: false, reason: "not available now; earlier runs are still listed", renders: list });
  }
  // backends with layouts first (stable), then the rest in the API's order
  return out.map((o, i) => ({ o, i })).sort((a, b) => Number(b.o.renders.length > 0) - Number(a.o.renders.length > 0) || a.i - b.i).map((x) => x.o);
}

/** All renders, newest first (job ids start with a sequence number). */
export function allRenders(sources: SourceBackend[]): RenderInfo[] {
  return sources.flatMap((s) => s.renders).sort((a, b) => (a.job < b.job ? 1 : a.job > b.job ? -1 : 0));
}

/**
 * What a stage shows before the user picks a source: its own newest viewable layout. The design's
 * current layout only when it is this stage's (a later stage's layout is not what this stage made),
 * or when the stage has no layout of its own yet.
 */
export function stageDefault(sources: SourceBackend[], stage?: string): SourceChoice {
  const all = allRenders(sources);
  if (stage === "cell") {
    // Cell creation always shows a cell job's own layout (the one that is the design's layout while it is the latest
    // stage, else the newest), as the job's preview: the same picture before and after later stages replace the
    // design's layout, so cycling the flow rail never swaps it for a gallery or another stage's layout.
    const own = all.find((r) => r.current && r.viewable)
      ?? all.find((r) => r.viewable && !r.render_only)
      ?? all.find((r) => r.viewable);
    return own ? (own.preview ? { job: own.job, preview: true } : { job: own.job }) : CURRENT;
  }
  if (all.some((r) => r.current)) return CURRENT;
  const own = all.find((r) => r.viewable);
  return own ? { job: own.job } : CURRENT;
}

export function findRender(sources: SourceBackend[], choice: SourceChoice): RenderInfo | null {
  const all = allRenders(sources);
  return choice.job === null ? all.find((r) => r.current) ?? null : all.find((r) => r.job === choice.job) ?? null;
}

const fmtTime = (iso: string): string => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toISOString().slice(5, 16).replace("T", " ");
};

/** Short label of a render: action, time and its most telling metric. */
export function renderLabel(r: RenderInfo): string {
  const m = r.metrics;
  const key = typeof m["hpwl_um"] === "number" ? `hpwl ${m["hpwl_um"]}` : typeof m["wirelength_um"] === "number" ? `wl ${m["wirelength_um"]}` : "";
  const placer = typeof r.action === "string" ? r.action : r.op;
  const badges = (r.badges ?? []).map((b) => `[${b}]`).join(" ");
  return [placer, fmtTime(r.created_at), key, badges].filter(Boolean).join(" · ");
}

export function choiceSource(design: string, choice: SourceChoice): ViewerSource {
  return choice.job === null ? { kind: "design", design } : { kind: "render", design, job: choice.job, ...(choice.preview ? { preview: true } : {}) };
}

/** Value string of an <option> for a choice, and back. */
export const choiceValue = (c: SourceChoice): string => (c.job === null ? "" : c.job);
export const parseChoice = (v: string): SourceChoice => ({ job: v === "" ? null : v });

// ---- compare state ------------------------------------------------------------------------------

export type CompareState = { on: boolean; a: SourceChoice; b: SourceChoice };
export const INITIAL_COMPARE: CompareState = { on: false, a: CURRENT, b: CURRENT };

/** Turn compare on or off. Turning it on puts the newest render other than A on side B. */
export function toggleCompare(state: CompareState, sources: SourceBackend[]): CompareState {
  if (state.on) return { ...state, on: false };
  const a = findRender(sources, state.a);
  const other = allRenders(sources).find((r) => r.viewable && r.job !== a?.job);
  return { on: true, a: state.a, b: other ? { job: other.job } : state.b };
}

export function setSide(state: CompareState, side: "a" | "b", choice: SourceChoice): CompareState {
  return { ...state, [side]: choice };
}

// ---- metrics table --------------------------------------------------------------------------------

export type MetricRow = { key: string; label: string; unit: string; values: (string | null)[]; best: number | null };

const METRICS: { key: string; label: string; unit: string; lowerBetter: boolean; neutral?: boolean }[] = [
  { key: "devices", label: "Devices", unit: "", lowerBetter: true, neutral: true },
  { key: "cell_bbox_um2", label: "Cell bbox area", unit: "µm²", lowerBetter: true },
  { key: "device_area_um2", label: "Total device area", unit: "µm²", lowerBetter: true, neutral: true },
  { key: "runtime_s", label: "Runtime", unit: "s", lowerBetter: true },
  { key: "bbox_area_um2", label: "Area", unit: "µm²", lowerBetter: true },
  { key: "hpwl_um", label: "HPWL", unit: "µm", lowerBetter: true },
  { key: "wirelength_um", label: "Wirelength", unit: "µm", lowerBetter: true },
  { key: "vias", label: "Vias", unit: "", lowerBetter: true },
  { key: "unrouted", label: "Unrouted nets", unit: "", lowerBetter: true },
  { key: "drc", label: "DRC violations", unit: "", lowerBetter: true },
];

function metricValue(r: RenderInfo | null, key: string): number | string | null {
  if (!r) return null;
  if (key === "drc") return r.drc;
  const v = r.metrics[key];
  return v === undefined ? null : v;
}

/** Rows for the metrics table: only metrics at least one side has. `best` is the index of the lower number (when they differ). */
export function metricRows(renders: (RenderInfo | null)[]): MetricRow[] {
  const rows: MetricRow[] = [];
  for (const m of METRICS) {
    const vals = renders.map((r) => metricValue(r, m.key));
    if (vals.every((v) => v === null)) continue;
    const nums = vals.map((v) => (typeof v === "number" ? v : null));
    let best: number | null = null;
    const present = nums.filter((n): n is number => n !== null);
    if (!m.neutral && present.length > 1 && new Set(present).size > 1) {
      const target = m.lowerBetter ? Math.min(...present) : Math.max(...present);
      best = nums.indexOf(target);
    }
    rows.push({ key: m.key, label: m.label, unit: m.unit, values: vals.map((v) => (v === null ? null : String(v))), best });
  }
  return rows;
}

// ---- shared layer list ------------------------------------------------------------------------------

const isNumericName = (l: ViewLayer): boolean => !l.name || l.name === l.key || /^\d+\/\d+$/.test(l.name);

/** One layer list for both sides, by layer key; the first side's styling wins, but a real name beats a bare `L/D` number. */
export function unionLayers(...sides: (ViewLayer[] | undefined)[]): ViewLayer[] {
  const seen = new Map<string, ViewLayer>();
  for (const layers of sides) for (const l of layers ?? []) {
    const prev = seen.get(l.key);
    if (!prev) seen.set(l.key, l);
    else if (isNumericName(prev) && !isNumericName(l)) seen.set(l.key, { ...prev, name: l.name });
  }
  return [...seen.values()].sort((a, b) => a.layer - b.layer || a.datatype - b.datatype);
}

export const isVisible = (vis: LayerVisibility, key: string): boolean => vis[key] !== false;
