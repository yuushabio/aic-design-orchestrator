/**
 * Canvas grid logic shared by the viewers (schematic now, layout viewer later). Pure functions only.
 * World coordinates are whatever the viewer uses; `unit` is the size of one grid unit in world coordinates
 * (schematic: 10, layout: 1 um or the dbu equivalent).
 */

export type GridType = "none" | "lines" | "dots" | "crosses";
export type Background = "dark" | "white";
export type GridSettings = { background: Background; type: GridType; major: boolean };

export const GRID_TYPES: readonly GridType[] = ["none", "lines", "dots", "crosses"];
export const BACKGROUNDS: readonly Background[] = ["dark", "white"];
export const DEFAULT_GRID: GridSettings = { background: "dark", type: "lines", major: true };

/** Target on-screen spacing of minor grid lines, in px. The chosen spacing lies in [MIN_PX, MAX_PX]. */
export const MIN_PX = 16;
export const MAX_PX = 64;

export type Viewport = { k: number; tx: number; ty: number };
/** [x0, y0, x1, y1] in world coordinates. */
export type WorldRect = [number, number, number, number];

/** Smallest "nice" number 1/2/5 x 10^n that is >= raw (raw > 0). */
export function niceStep(raw: number): number {
  if (!(raw > 0) || !Number.isFinite(raw)) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(raw)));
  const m = raw / p;
  const f = m <= 1 + 1e-9 ? 1 : m <= 2 + 1e-9 ? 2 : m <= 5 + 1e-9 ? 5 : 10;
  return f * p;
}

export type Spacing = {
  /** Minor spacing in world coordinates. */
  step: number;
  /** A major line every this many minor lines (5 or 10). */
  majorEvery: number;
  /** Minor spacing on screen in px. */
  px: number;
};

/** Adaptive spacing for a zoom level: `scale` is px per world unit, `unit` the base grid unit in world units. */
export function gridSpacing(scale: number, unit = 1, minPx = MIN_PX): Spacing {
  const stepUnits = niceStep(minPx / (scale * unit));
  const step = stepUnits * unit;
  const mant = Math.round(stepUnits / Math.pow(10, Math.floor(Math.log10(stepUnits)) ));
  // 2 x 10^n steps get a major line every 5 (-> 10 x 10^n), 1 and 5 every 10
  const majorEvery = mant === 2 ? 5 : 10;
  return { step, majorEvery, px: step * scale };
}

/** World rectangle visible in a viewport of `w` x `h` px under the transform screen = world * k + t. */
export function viewWorldRect(v: Viewport, w: number, h: number): WorldRect {
  return [-v.tx / v.k, -v.ty / v.k, (w - v.tx) / v.k, (h - v.ty) / v.k];
}

export type GridLine = { pos: number; major: boolean };
const MAX_LINES = 4000;

/** Grid positions along one axis within [lo, hi]: multiples of `step`, flagged major every `majorEvery`. */
export function gridAxis(lo: number, hi: number, step: number, majorEvery: number): GridLine[] {
  const out: GridLine[] = [];
  if (!(step > 0) || hi < lo) return out;
  const first = Math.ceil(lo / step - 1e-9);
  const last = Math.floor(hi / step + 1e-9);
  if (last - first + 1 > MAX_LINES) return out;
  for (let i = first; i <= last; i++) out.push({ pos: i * step, major: ((i % majorEvery) + majorEvery) % majorEvery === 0 });
  return out;
}

export type GridGeometry = { xs: GridLine[]; ys: GridLine[]; spacing: Spacing };

/** Everything needed to draw the grid for the given viewport (in world coordinates). */
export function gridGeometry(v: Viewport, w: number, h: number, unit = 1): GridGeometry {
  const spacing = gridSpacing(v.k, unit);
  const [x0, y0, x1, y1] = viewWorldRect(v, w, h);
  return { xs: gridAxis(x0, x1, spacing.step, spacing.majorEvery), ys: gridAxis(y0, y1, spacing.step, spacing.majorEvery), spacing };
}

/** Screen positions (px) of the grid lines, for canvas drawing. */
export function gridScreenLines(v: Viewport, w: number, h: number, unit = 1): { x: GridLine[]; y: GridLine[] } {
  const g = gridGeometry(v, w, h, unit);
  return { x: g.xs.map((l) => ({ pos: l.pos * v.k + v.tx, major: l.major })), y: g.ys.map((l) => ({ pos: l.pos * v.k + v.ty, major: l.major })) };
}

/** Snap a coordinate to the grid. */
export function snap(value: number, step: number): number {
  if (!(step > 0)) return value;
  const r = Math.round(value / step) * step;
  return r === 0 ? 0 : r;
}

export function snapPoint(p: [number, number], step: number): [number, number] {
  return [snap(p[0], step), snap(p[1], step)];
}

// ---- persistence ------------------------------------------------------------------------------

const PREFIX = "aicdo.grid.";

export function sanitizeGrid(v: unknown, fallback: GridSettings): GridSettings {
  const o = (typeof v === "object" && v !== null ? v : {}) as Record<string, unknown>;
  return {
    background: BACKGROUNDS.includes(o["background"] as Background) ? (o["background"] as Background) : fallback.background,
    type: GRID_TYPES.includes(o["type"] as GridType) ? (o["type"] as GridType) : fallback.type,
    major: typeof o["major"] === "boolean" ? o["major"] : fallback.major,
  };
}

/** Load the settings stored for a viewer key; every failure yields `fallback`. */
export function loadGrid(key: string, fallback: GridSettings = DEFAULT_GRID): GridSettings {
  try {
    const raw = window.localStorage.getItem(PREFIX + key);
    return raw ? sanitizeGrid(JSON.parse(raw), fallback) : fallback;
  } catch {
    return fallback;
  }
}

export function saveGrid(key: string, s: GridSettings): void {
  try {
    window.localStorage.setItem(PREFIX + key, JSON.stringify(s));
  } catch {
    /* storage unavailable: settings last for the session only */
  }
}
