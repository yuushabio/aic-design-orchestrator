/**
 * Port/pin/terminal labels of the layout viewer: which text labels show (mode + layer visibility), where they land on the
 * screen at a constant pixel size, the declutter that hides overlapping ones, and hit-testing for the hover readout.
 * Pure logic, generic over layouts (no backend knowledge).
 */
import { worldToScreen, type Hit, type LayerVisibility, type ViewLabel, type ViewLayer, type Viewport } from "./layoutView";

/** off: none; top: labels of the shown cell itself; all: also the labels inside sub-cells. */
export type LabelMode = "off" | "top" | "all";
export const LABEL_MODES: LabelMode[] = ["off", "top", "all"];
export type LabelScope = "top" | "all";
/** Legend settings: labels shown or not, their scope while shown, and the pin-shape outline. */
export type LabelPrefs = { show: boolean; scope: LabelScope; pins: boolean };
export const DEFAULT_LABEL_PREFS: LabelPrefs = { show: true, scope: "top", pins: false };

/** The mode the selection logic works with. */
export function labelMode(p: LabelPrefs): LabelMode {
  return p.show ? p.scope : "off";
}

const STORE_KEY = "aicdo.layout.labels";

/** Accepts the current shape and the earlier `{mode: off|top|all, pins}` one (off = hidden, scope kept at top-level). */
export function sanitizeLabelPrefs(raw: unknown, fallback: LabelPrefs = DEFAULT_LABEL_PREFS): LabelPrefs {
  if (!raw || typeof raw !== "object") return fallback;
  const o = raw as Record<string, unknown>;
  const pins = typeof o["pins"] === "boolean" ? o["pins"] : fallback.pins;
  if (LABEL_MODES.includes(o["mode"] as LabelMode)) {
    const m = o["mode"] as LabelMode;
    return { show: m !== "off", scope: m === "all" ? "all" : "top", pins };
  }
  return {
    show: typeof o["show"] === "boolean" ? o["show"] : fallback.show,
    scope: o["scope"] === "top" || o["scope"] === "all" ? o["scope"] : fallback.scope,
    pins,
  };
}

/** Per-viewer convenience kept in localStorage; every failure yields the default. */
export function loadLabelPrefs(): LabelPrefs {
  try {
    const raw = window.localStorage.getItem(STORE_KEY);
    return raw ? sanitizeLabelPrefs(JSON.parse(raw)) : DEFAULT_LABEL_PREFS;
  } catch {
    return DEFAULT_LABEL_PREFS;
  }
}

export function saveLabelPrefs(p: LabelPrefs): void {
  try {
    window.localStorage.setItem(STORE_KEY, JSON.stringify(p));
  } catch {
    /* storage unavailable: the choice lasts for the session only */
  }
}

/** Labels of the current mode on visible layers. A dump without `depth` counts every label as top level. */
export function selectLabels(labels: ViewLabel[], mode: LabelMode, vis: LayerVisibility): ViewLabel[] {
  if (mode === "off") return [];
  return labels.filter((lb) => (mode === "all" || (lb.depth ?? 0) === 0) && vis[`${lb.layer}/${lb.datatype}`] !== false);
}

export type PlacedLabel = { label: ViewLabel; sx: number; sy: number; w: number; h: number };

/** Constant on-screen text height (px); the label's layout size only orders them. */
export const LABEL_PX = 11;
/** Candidates beyond this in the view are not even measured: the area is too dense to read at this zoom. */
export const MAX_CANDIDATES = 4000;
export const MAX_DRAWN = 400;

export type LabelPlacement = { placed: PlacedLabel[]; hidden: number; tooDense: boolean };

/**
 * Screen placement of `labels` (anchor right of the label point), declutter included: labels are taken in priority order
 * (top-level before sub-cell labels, then the larger text, then file order) and one that overlaps an already placed label
 * is dropped. `measure` gives a text width in px. Labels off screen are skipped. When more than `MAX_CANDIDATES` are in view
 * nothing is placed (`tooDense`): zooming in thins them out.
 */
export function placeLabels(
  labels: ViewLabel[], view: Viewport, size: { w: number; h: number }, measure: (text: string) => number,
  maxDrawn = MAX_DRAWN,
): LabelPlacement {
  const inView: { lb: ViewLabel; sx: number; sy: number }[] = [];
  for (const lb of labels) {
    const [sx, sy] = worldToScreen(view, lb.x, lb.y);
    if (sx < -2 || sx > size.w + 2 || sy < -2 || sy > size.h + 2) continue;
    inView.push({ lb, sx, sy });
  }
  if (inView.length > MAX_CANDIDATES) return { placed: [], hidden: inView.length, tooDense: true };
  const order = inView.map((c, i) => ({ c, i }));
  order.sort((a, b) => (a.c.lb.depth ?? 0) - (b.c.lb.depth ?? 0) || (b.c.lb.size ?? 0) - (a.c.lb.size ?? 0) || a.i - b.i);
  const placed: PlacedLabel[] = [];
  const h = LABEL_PX + 2;
  for (const { c } of order) {
    if (placed.length >= maxDrawn) break;
    const w = measure(c.lb.text) + 6;
    const box = { sx: c.sx, sy: c.sy, w, h };
    // a label spans [sx - 2, sx + w], centred on sy
    if (placed.some((p) => overlaps(p, box))) continue;
    placed.push({ label: c.lb, ...box });
  }
  return { placed, hidden: inView.length - placed.length, tooDense: false };
}

function overlaps(a: { sx: number; sy: number; w: number; h: number }, b: { sx: number; sy: number; w: number; h: number }): boolean {
  return a.sx - 2 < b.sx + b.w && b.sx - 2 < a.sx + a.w && Math.abs(a.sy - b.sy) < (a.h + b.h) / 2;
}

/** The label closest to the world point (dbu) within `tol` dbu, among the labels the mode and layer visibility show. */
export function hitLabel(labels: ViewLabel[], mode: LabelMode, vis: LayerVisibility, wx: number, wy: number, tol: number): ViewLabel | null {
  let best: ViewLabel | null = null;
  let bd = Infinity;
  for (const lb of selectLabels(labels, mode, vis)) {
    const d = Math.hypot(lb.x - wx, lb.y - wy);
    if (d <= tol && d < bd) { best = lb; bd = d; }
  }
  return best;
}

/** The label that names a hit shape: a label of the shape's own layer whose point lies in the shape's bounding box. */
export function labelOfShape(labels: ViewLabel[], hit: Hit): ViewLabel | null {
  const box = hit.kind === "box"
    ? hit.layer.boxes.slice(hit.index * 4, hit.index * 4 + 4)
    : polyBox(hit.layer.polys[hit.index] ?? []);
  if (box.length < 4) return null;
  for (const lb of labels) {
    if (lb.layer !== hit.layer.layer || lb.datatype !== hit.layer.datatype) continue;
    if (lb.x >= box[0]! && lb.x <= box[2]! && lb.y >= box[1]! && lb.y <= box[3]!) return lb;
  }
  return null;
}

function polyBox(p: number[]): number[] {
  if (p.length < 2) return [];
  let x1 = Infinity, y1 = Infinity, x2 = -Infinity, y2 = -Infinity;
  for (let i = 0; i + 1 < p.length; i += 2) {
    x1 = Math.min(x1, p[i]!); x2 = Math.max(x2, p[i]!);
    y1 = Math.min(y1, p[i + 1]!); y2 = Math.max(y2, p[i + 1]!);
  }
  return [x1, y1, x2, y2];
}

/** Layers whose shapes are pins and that are visible. */
export function pinLayers(layers: ViewLayer[], vis: LayerVisibility): ViewLayer[] {
  return layers.filter((l) => l.pin === true && vis[l.key] !== false);
}

/** The readout for a hovered label: text, owning cell when it is a sub-cell label, and its layer. */
export function describeLabel(lb: ViewLabel, layerName?: string): string {
  const where = (lb.depth ?? 0) > 0 && lb.cell ? ` in ${lb.cell}` : "";
  return `${lb.text}${where}${layerName ? ` (${layerName})` : ""}`;
}

/** Label count per `layer/datatype` key for the labels the scope covers (the legend's per-layer count). */
export function labelCounts(labels: ViewLabel[], scope: LabelScope): Map<string, number> {
  const m = new Map<string, number>();
  for (const lb of labels) {
    if (scope === "top" && (lb.depth ?? 0) !== 0) continue;
    const k = `${lb.layer}/${lb.datatype}`;
    m.set(k, (m.get(k) ?? 0) + 1);
  }
  return m;
}
