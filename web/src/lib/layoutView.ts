/** Pure logic of the layout viewer: transforms, zoom, fit, hit-testing, layer visibility, markers, rulers. */

// ---- data shapes (mirror aicdo.core.layoutview) -----------------------------------

export type Rect = [number, number, number, number]; // x1, y1, x2, y2

export type LayerPattern = "solid" | "hollow" | "dots" | "hatch-l" | "hatch-r" | "cross";

export type ViewLayer = {
  key: string; // "layer/datatype"
  layer: number;
  datatype: number;
  name: string;
  color: string;
  frame: string;
  pattern: LayerPattern;
  /** x1,y1,x2,y2 per box (dbu) */
  boxes: number[];
  /** x,y,... per polygon (dbu) */
  polys: number[][];
  count: number;
  /** A pin-purpose layer (its name says pin). */
  pin?: boolean;
};

/** A text label; `depth` 0 is a label of the shown cell, n > 0 sits n instance levels down (older dumps lack the extras). */
export type ViewLabel = { text: string; layer: number; datatype: number; x: number; y: number; size?: number; angle?: number; depth?: number; cell?: string };
export type NetWire = { net: string; layer: string; width: number; points: number[] };
export type NetVia = { net: string; via: string; x: number; y: number };
export type NetData = { wires: NetWire[]; vias: NetVia[]; unrouted: string[] };

export type LayoutViewData = {
  dbu: number;
  cell: string;
  tops: string[];
  cells: { name: string; children: string[] }[];
  bbox: Rect;
  layers: ViewLayer[];
  labels: ViewLabel[];
  total_shapes: number;
  shown_shapes: number;
  truncated: boolean;
  nets?: NetData | null;
};

export type MarkerShape = { kind: string; points: number[][] };
export type MarkerItem = { cell: string; shapes: MarkerShape[]; bbox: Rect };
export type MarkerCategory = { name: string; description: string; /** The rule text without section and limit. */ title?: string; /** The limit as the deck states it, e.g. "0.21 um". */ limit?: string; count: number; items: MarkerItem[] };
export type MarkerSet = { job: string; file: string; top_cell: string; categories: MarkerCategory[]; truncated: boolean };

// ---- viewport -------------------------------------------------------------------------

/** World point (x0, y0) in dbu sits at the top-left pixel; `scale` is pixels per dbu; y points up in the world. */
export type Viewport = { x0: number; y0: number; scale: number };
export type Size = { w: number; h: number };

export function worldToScreen(v: Viewport, wx: number, wy: number): [number, number] {
  return [(wx - v.x0) * v.scale, (v.y0 - wy) * v.scale];
}

export function screenToWorld(v: Viewport, sx: number, sy: number): [number, number] {
  return [v.x0 + sx / v.scale, v.y0 - sy / v.scale];
}

export function viewWorldRect(v: Viewport, size: Size): Rect {
  const [xa, yb] = screenToWorld(v, 0, size.h);
  const [xb, ya] = screenToWorld(v, size.w, 0);
  return [xa, yb, xb, ya];
}

/** Allowed scale range: a bit below "whole layout fits" up to 1 dbu = 64 px. */
export function scaleLimits(bbox: Rect, size: Size): { min: number; max: number } {
  const fit = fitViewport(bbox, size, 0).scale;
  return { min: fit / 8, max: 64 };
}

/** Zoom by `factor` keeping the world point under the screen position (sx, sy) fixed. */
export function zoomAt(v: Viewport, sx: number, sy: number, factor: number, limits?: { min: number; max: number }): Viewport {
  let scale = v.scale * factor;
  if (limits) scale = Math.min(limits.max, Math.max(limits.min, scale));
  if (scale === v.scale) return v;
  const [wx, wy] = screenToWorld(v, sx, sy);
  return { scale, x0: wx - sx / scale, y0: wy + sy / scale };
}

export function panBy(v: Viewport, dxPx: number, dyPx: number): Viewport {
  return { scale: v.scale, x0: v.x0 - dxPx / v.scale, y0: v.y0 + dyPx / v.scale };
}

/** Viewport showing `box` (dbu) centred with `margin` px around it. A zero-sized box is shown at 1 dbu per `minPx` pixels. */
export function fitViewport(box: Rect, size: Size, margin = 24, maxScale = 64): Viewport {
  const w = Math.max(box[2] - box[0], 1);
  const h = Math.max(box[3] - box[1], 1);
  const aw = Math.max(size.w - 2 * margin, 1);
  const ah = Math.max(size.h - 2 * margin, 1);
  const scale = Math.min(maxScale, aw / w, ah / h);
  const cx = (box[0] + box[2]) / 2;
  const cy = (box[1] + box[3]) / 2;
  return { scale, x0: cx - size.w / 2 / scale, y0: cy + size.h / 2 / scale };
}

/** Zoom target for a box of at least `minSpan` dbu, so a point-like marker does not zoom to infinity. */
export function zoomToBox(box: Rect, size: Size, minSpan: number, margin = 60): Viewport {
  const cx = (box[0] + box[2]) / 2;
  const cy = (box[1] + box[3]) / 2;
  const hw = Math.max((box[2] - box[0]) / 2, minSpan / 2);
  const hh = Math.max((box[3] - box[1]) / 2, minSpan / 2);
  return fitViewport([cx - hw, cy - hh, cx + hw, cy + hh], size, margin);
}

export function formatZoom(v: Viewport, dbu: number): string {
  const pxPerUm = v.scale / dbu;
  return pxPerUm >= 10 ? `${pxPerUm.toFixed(0)} px/um` : pxPerUm >= 1 ? `${pxPerUm.toFixed(1)} px/um` : `${(1 / pxPerUm).toFixed(1)} um/px`;
}

// ---- level of detail ------------------------------------------------------------------

/** Shapes narrower than this many pixels in both directions are drawn as a dot or skipped. */
export const MIN_PX = 0.8;

export function lodClass(widthPx: number, heightPx: number): "skip" | "dot" | "full" {
  if (widthPx < 0.15 && heightPx < 0.15) return "skip";
  return widthPx < MIN_PX && heightPx < MIN_PX ? "dot" : "full";
}

export function intersects(a: Rect, b: Rect): boolean {
  return a[0] <= b[2] && a[2] >= b[0] && a[1] <= b[3] && a[3] >= b[1];
}

export function polyBBox(p: number[]): Rect {
  let x1 = Infinity, y1 = Infinity, x2 = -Infinity, y2 = -Infinity;
  for (let i = 0; i + 1 < p.length; i += 2) {
    const x = p[i]!, y = p[i + 1]!;
    if (x < x1) x1 = x;
    if (x > x2) x2 = x;
    if (y < y1) y1 = y;
    if (y > y2) y2 = y;
  }
  return [x1, y1, x2, y2];
}

// ---- hit testing ----------------------------------------------------------------------

export function pointInPolygon(p: number[], x: number, y: number): boolean {
  let inside = false;
  const n = p.length / 2;
  for (let i = 0, j = n - 1; i < n; j = i++) {
    const xi = p[2 * i]!, yi = p[2 * i + 1]!, xj = p[2 * j]!, yj = p[2 * j + 1]!;
    if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

export type Hit = { layer: ViewLayer; kind: "box" | "poly"; index: number };

/**
 * The topmost visible layer with a shape under the world point (wx, wy), with `tol` dbu of slack.
 * `layers` is in panel order: the first layer is drawn on top.
 */
export function hitTest(layers: ViewLayer[], visible: LayerVisibility, wx: number, wy: number, tol = 0): Hit | null {
  for (const layer of layers) {
    if (visible[layer.key] === false) continue;
    const b = layer.boxes;
    for (let i = 0; i + 3 < b.length; i += 4) {
      if (wx >= b[i]! - tol && wx <= b[i + 2]! + tol && wy >= b[i + 1]! - tol && wy <= b[i + 3]! + tol) {
        return { layer, kind: "box", index: i / 4 };
      }
    }
    for (let k = 0; k < layer.polys.length; k++) {
      const p = layer.polys[k]!;
      const bb = polyBBox(p);
      if (wx < bb[0] - tol || wx > bb[2] + tol || wy < bb[1] - tol || wy > bb[3] + tol) continue;
      if (pointInPolygon(p, wx, wy) || (tol > 0 && bb[2] - bb[0] <= 2 * tol + 1 && bb[3] - bb[1] <= 2 * tol + 1)) {
        return { layer, kind: "poly", index: k };
      }
    }
  }
  return null;
}

// ---- layer visibility -----------------------------------------------------------------

export type LayerVisibility = Record<string, boolean>;

export function allVisible(layers: { key: string }[]): LayerVisibility {
  return Object.fromEntries(layers.map((l) => [l.key, true]));
}

export function setAllLayers(layers: { key: string }[], on: boolean): LayerVisibility {
  return Object.fromEntries(layers.map((l) => [l.key, on]));
}

export function toggleLayer(vis: LayerVisibility, key: string): LayerVisibility {
  return { ...vis, [key]: vis[key] === false };
}

export function isSolo(vis: LayerVisibility, layers: { key: string }[], key: string): boolean {
  return layers.every((l) => (vis[l.key] !== false) === (l.key === key));
}

/** Show only `key`; applying it again to the soloed layer shows all layers. */
export function soloLayer(vis: LayerVisibility, layers: { key: string }[], key: string): LayerVisibility {
  return isSolo(vis, layers, key) ? allVisible(layers) : Object.fromEntries(layers.map((l) => [l.key, l.key === key]));
}

export function visibleCount(vis: LayerVisibility, layers: { key: string }[]): number {
  return layers.filter((l) => vis[l.key] !== false).length;
}

/** Keep the user's choices for layers that still exist; new layers start visible. */
export function mergeVisibility(prev: LayerVisibility, layers: { key: string }[]): LayerVisibility {
  return Object.fromEntries(layers.map((l) => [l.key, prev[l.key] ?? true]));
}

// ---- decimation -------------------------------------------------------------------------

export const MAX_SHAPES_STEPS = [200_000, 1_000_000, 5_000_000];

export function decimationNote(d: Pick<LayoutViewData, "truncated" | "shown_shapes" | "total_shapes">): string | null {
  if (!d.truncated) return null;
  const n = (x: number) => x.toLocaleString("en-US");
  return `Showing the ${n(d.shown_shapes)} largest of ${n(d.total_shapes)} shapes; the smallest were dropped.`;
}

/** Next larger shape limit to ask the server for, or null when already at the top (or nothing is dropped). */
export function nextMaxShapes(d: Pick<LayoutViewData, "truncated" | "total_shapes">, current: number): number | null {
  if (!d.truncated) return null;
  return MAX_SHAPES_STEPS.find((s) => s > current) ?? null;
}

// ---- ruler ------------------------------------------------------------------------------

export type Measure = { dx: number; dy: number; dist: number }; // um

export function measure(a: [number, number], b: [number, number], dbu: number): Measure {
  const dx = (b[0] - a[0]) * dbu;
  const dy = (b[1] - a[1]) * dbu;
  return { dx, dy, dist: Math.hypot(dx, dy) };
}

export function um(n: number): string {
  const a = Math.abs(n);
  return a >= 100 ? n.toFixed(1) : a >= 1 ? n.toFixed(3) : n.toFixed(4);
}

export function formatMeasure(m: Measure): string {
  return `${um(m.dist)} um  (dx ${um(m.dx)}, dy ${um(m.dy)})`;
}

// ---- markers ----------------------------------------------------------------------------

export function markerBoxDbu(bboxUm: Rect, dbu: number): Rect {
  return [bboxUm[0] / dbu, bboxUm[1] / dbu, bboxUm[2] / dbu, bboxUm[3] / dbu];
}

export function categoryBBox(cat: MarkerCategory): Rect | null {
  if (cat.items.length === 0) return null;
  const out: Rect = [Infinity, Infinity, -Infinity, -Infinity];
  for (const it of cat.items) {
    out[0] = Math.min(out[0], it.bbox[0]);
    out[1] = Math.min(out[1], it.bbox[1]);
    out[2] = Math.max(out[2], it.bbox[2]);
    out[3] = Math.max(out[3], it.bbox[3]);
  }
  return out;
}

export type MarkerHit = { category: string; index: number };

/** The marker item (in visible categories) whose box, grown by `tolUm`, contains the point; the smallest wins. */
export function hitMarker(set: MarkerSet, hidden: ReadonlySet<string>, xUm: number, yUm: number, tolUm: number): MarkerHit | null {
  let best: MarkerHit | null = null;
  let bestArea = Infinity;
  for (const cat of set.categories) {
    if (hidden.has(cat.name)) continue;
    for (let index = 0; index < cat.items.length; index++) {
      const b = cat.items[index]!.bbox;
      if (xUm < b[0] - tolUm || xUm > b[2] + tolUm || yUm < b[1] - tolUm || yUm > b[3] + tolUm) continue;
      const area = (b[2] - b[0] + 2 * tolUm) * (b[3] - b[1] + 2 * tolUm);
      if (area < bestArea) {
        bestArea = area;
        best = { category: cat.name, index };
      }
    }
  }
  return best;
}

// ---- nets and colours --------------------------------------------------------------------

const NET_COLORS = ["#ff6b6b", "#4dabf7", "#51cf66", "#fcc419", "#cc5de8", "#22b8cf", "#ff922b", "#94d82d", "#f06595", "#748ffc"];

export function netColor(index: number): string {
  return NET_COLORS[((index % NET_COLORS.length) + NET_COLORS.length) % NET_COLORS.length]!;
}

/** Stable net -> colour assignment in first-seen order of the wires, then vias. */
export function netColors(nets: NetData | null | undefined): Map<string, string> {
  const out = new Map<string, string>();
  if (!nets) return out;
  for (const n of [...nets.wires.map((w) => w.net), ...nets.vias.map((v) => v.net)]) {
    if (!out.has(n)) out.set(n, netColor(out.size));
  }
  return out;
}

/** The viewer layer of a routing layer name ("Metal1" matches "Metal1.drawing", else "Metal1", else a prefix). */
export function layerKeyForName(layers: Pick<ViewLayer, "key" | "name">[], name: string): string | null {
  const lower = name.toLowerCase();
  const names = layers.map((l) => ({ key: l.key, n: l.name.toLowerCase() }));
  const hit =
    names.find((l) => l.n === lower) ??
    names.find((l) => l.n === `${lower}.drawing`) ??
    names.find((l) => l.n.startsWith(`${lower}.`));
  return hit?.key ?? null;
}

// ---- swatches -----------------------------------------------------------------------------

/** CSS for a layer swatch that mimics the canvas fill pattern. */
export function swatchStyle(l: Pick<ViewLayer, "color" | "frame" | "pattern">): Record<string, string> {
  const c = l.color;
  const base: Record<string, string> = { borderColor: l.frame, borderStyle: "solid", borderWidth: "1px" };
  switch (l.pattern) {
    case "hollow": return { ...base, background: "transparent" };
    case "hatch-l": return { ...base, backgroundImage: `repeating-linear-gradient(135deg, ${c} 0 1.5px, transparent 1.5px 4px)` };
    case "hatch-r": return { ...base, backgroundImage: `repeating-linear-gradient(45deg, ${c} 0 1.5px, transparent 1.5px 4px)` };
    case "cross":
      return { ...base, backgroundImage: `repeating-linear-gradient(45deg, ${c} 0 1px, transparent 1px 4px), repeating-linear-gradient(135deg, ${c} 0 1px, transparent 1px 4px)` };
    case "dots": return { ...base, backgroundImage: `radial-gradient(${c} 1px, transparent 1.4px)`, backgroundSize: "4px 4px" };
    default: return { ...base, background: c };
  }
}
