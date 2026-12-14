/** Pure state of the N-up compare grid: 2-6 renders side by side (Cell creation, Placing, Routing). */
import type { RenderInfo } from "../api/renders";
import { allRenders, type MetricRow, type SourceBackend } from "./renderSource";
import { fitViewport, type Rect, type Size } from "./layoutView";
import type { LinkedView } from "./layoutLink";

export const GRID_MIN = 2;
export const GRID_MAX = 6;

/** `jobs` are the selected renders, in panel order. */
export type GridState = { on: boolean; jobs: string[] };
export const INITIAL_GRID: GridState = { on: false, jobs: [] };

/** Columns of the grid for n panels: 2 -> 2, 3 -> 3, 4 -> 2 (2x2), 5-6 -> 3. Adaptive to the count. */
export function gridColumns(n: number): number {
  if (n <= 2) return Math.max(n, 1);
  if (n === 4) return 2;
  return 3;
}

/** The viewable render of each backend that was created last (the "All backends (latest)" preset). */
export function latestPerBackend(sources: SourceBackend[]): RenderInfo[] {
  const newest = new Map<string, RenderInfo>();
  for (const r of allRenders(sources)) if (r.viewable && !newest.has(r.backend)) newest.set(r.backend, r);
  return [...newest.values()].sort((a, b) => (a.backend < b.backend ? -1 : a.backend > b.backend ? 1 : 0));
}

/** Select the newest render of each backend (at most GRID_MAX). Needs two or more to make a grid. */
export function presetLatest(state: GridState, sources: SourceBackend[]): GridState {
  const jobs = latestPerBackend(sources).slice(0, GRID_MAX).map((r) => r.job);
  return { ...state, jobs };
}

/** Turn the grid on or off. Turning it on with nothing selected uses the preset. */
export function toggleGrid(state: GridState, sources: SourceBackend[]): GridState {
  if (state.on) return { ...state, on: false };
  const kept = state.jobs.filter((j) => allRenders(sources).some((r) => r.job === j && r.viewable));
  return { on: true, jobs: kept.length >= GRID_MIN ? kept : presetLatest(state, sources).jobs };
}

/** Add or remove one render. The sixth is the last that fits; a seventh is ignored. */
export function toggleGridJob(state: GridState, job: string): GridState {
  if (state.jobs.includes(job)) return { ...state, jobs: state.jobs.filter((j) => j !== job) };
  if (state.jobs.length >= GRID_MAX) return state;
  return { ...state, jobs: [...state.jobs, job] };
}

/** The selected renders that still exist and can be shown, in selection order. */
export function gridRenders(state: GridState, sources: SourceBackend[]): RenderInfo[] {
  const all = allRenders(sources);
  return state.jobs.map((j) => all.find((r) => r.job === j)).filter((r): r is RenderInfo => !!r && r.viewable);
}

/** True when the grid has enough renders to be a comparison. */
export const gridReady = (renders: RenderInfo[]): boolean => renders.length >= GRID_MIN;

// ---- metrics table, one column per render ------------------------------------------------------

const GRID_METRICS: { key: string; label: string; unit: string }[] = [
  { key: "devices", label: "Devices", unit: "" },
  { key: "cell_bbox_um2", label: "Cell bbox area", unit: "µm²" },
  { key: "device_area_um2", label: "Total device area", unit: "µm²" },
  { key: "runtime_s", label: "Runtime", unit: "s" },
];

const num = (r: RenderInfo, key: string): number | null => {
  const v = r.metrics[key];
  return typeof v === "number" ? v : null;
};

/** Device count, cell bbox area, total device area and runtime, one value per render (`null` when unknown). */
export function gridMetricRows(renders: RenderInfo[]): MetricRow[] {
  return GRID_METRICS.map((m) => {
    const vals = renders.map((r) => num(r, m.key));
    return { key: m.key, label: m.label, unit: m.unit, values: vals.map((v) => (v === null ? null : String(v))), best: null };
  });
}

// ---- one starting view for all panels ---------------------------------------------------------------

/** What a loaded layout dump says about its extent: grid size and bounding box in dbu. */
export type Extent = { dbu: number; bbox: Rect };

/**
 * The shared starting view of the grid: the union of every panel's bounding box in um, fitted to a
 * panel of `size` px. All panels then show the same scale, so cells of different backends are
 * comparable at a glance. `null` until there is something to fit.
 */
export function unionFit(extents: Extent[], size: Size): LinkedView | null {
  if (extents.length === 0 || size.w <= 0 || size.h <= 0) return null;
  let box: Rect | null = null;
  for (const { dbu, bbox } of extents) {
    const b: Rect = [bbox[0] * dbu, bbox[1] * dbu, bbox[2] * dbu, bbox[3] * dbu];
    box = box ? [Math.min(box[0], b[0]), Math.min(box[1], b[1]), Math.max(box[2], b[2]), Math.max(box[3], b[3])] : b;
  }
  const v = fitViewport(box!, size);
  return { x0Um: v.x0, y0Um: v.y0, pxPerUm: v.scale, from: "grid" };
}
