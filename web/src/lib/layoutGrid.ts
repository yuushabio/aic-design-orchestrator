/**
 * Layout viewer side of the canvas grid (see grid.ts). The layout viewport is in dbu with y pointing up;
 * the grid is laid out in um so the minor step is a "nice" number of um at every zoom level.
 */
import { gridAxis, gridSpacing, snap, type Background, type GridLine } from "./grid";
import { screenToWorld, viewWorldRect, worldToScreen, type Size, type Viewport } from "./layoutView";

export type LayoutGrid = {
  /** Minor step in um. */
  stepUm: number;
  majorEvery: number;
  /** Screen x positions (px) of vertical lines. */
  x: GridLine[];
  /** Screen y positions (px) of horizontal lines. */
  y: GridLine[];
};

/** Pixels per um of a viewport (scale is px per dbu, `dbu` is um per dbu). */
export function pxPerUm(v: Viewport, dbu: number): number {
  return v.scale / dbu;
}

/** Minor grid step in um for a zoom level: 1/2/5 x 10^n um, at least 16 px on screen. */
export function gridStepUm(v: Viewport, dbu: number): { stepUm: number; majorEvery: number } {
  const s = gridSpacing(pxPerUm(v, dbu), 1);
  return { stepUm: s.step, majorEvery: s.majorEvery };
}

/** Grid lines (screen positions) for the viewport; conversion world(dbu) <-> um uses `dbu`. */
export function layoutGrid(v: Viewport, size: Size, dbu: number): LayoutGrid {
  const { stepUm, majorEvery } = gridStepUm(v, dbu);
  const [x0, y0, x1, y1] = viewWorldRect(v, size);
  const toScreenX = (um: number) => worldToScreen(v, um / dbu, 0)[0];
  const toScreenY = (um: number) => worldToScreen(v, 0, um / dbu)[1];
  return {
    stepUm,
    majorEvery,
    x: gridAxis(x0 * dbu, x1 * dbu, stepUm, majorEvery).map((l) => ({ pos: toScreenX(l.pos), major: l.major })),
    y: gridAxis(y0 * dbu, y1 * dbu, stepUm, majorEvery).map((l) => ({ pos: toScreenY(l.pos), major: l.major })),
  };
}

/** "0.5 µm" / "20 nm" for the status line. */
export function formatStep(stepUm: number): string {
  if (stepUm < 0.01 - 1e-12) return `${trim(stepUm * 1000)} nm`;
  return `${trim(stepUm)} µm`;
}

function trim(n: number): string {
  return String(Number(n.toPrecision(6)));
}

/** Snap a world point (dbu) to the um grid with step `stepUm`. */
export function snapWorld(p: [number, number], stepUm: number, dbu: number): [number, number] {
  return [snap(p[0] * dbu, stepUm) / dbu, snap(p[1] * dbu, stepUm) / dbu];
}

/** Screen point -> world point (dbu), optionally snapped to the grid. */
export function pointerWorld(v: Viewport, sx: number, sy: number, dbu: number, snapOn: boolean): [number, number] {
  const w = screenToWorld(v, sx, sy);
  return snapOn ? snapWorld(w, gridStepUm(v, dbu).stepUm, dbu) : w;
}

// ---- colours that work on both backgrounds ------------------------------------------------

export type LayoutPalette = {
  bg: string;
  /** Fill alpha of solid layers; patterned layers use `patternAlpha`. */
  fillAlpha: number;
  patternAlpha: number;
  strokeAlpha: number;
  strokeWidth: number;
  text: string;
  textHalo: string;
  ruler: string;
  rulerBg: string;
  marker: string;
  markerFill: string;
  hot: string;
  hotFill: string;
  viaEdge: string;
  gridMinor: string;
  gridMajor: string;
};

const DARK_PALETTE: LayoutPalette = {
  bg: "#0d1117", fillAlpha: 0.5, patternAlpha: 0.9, strokeAlpha: 0.95, strokeWidth: 1,
  text: "#e6edf3", textHalo: "#0d1117", ruler: "#ffd43b", rulerBg: "rgba(13,17,23,0.85)",
  marker: "#ff2d55", markerFill: "rgba(255,45,85,0.25)", hot: "#ffd43b", hotFill: "rgba(255,212,59,0.3)",
  viaEdge: "#0d1117", gridMinor: "rgba(160,174,192,0.16)", gridMajor: "rgba(160,174,192,0.34)",
};

const WHITE_PALETTE: LayoutPalette = {
  bg: "#ffffff", fillAlpha: 0.38, patternAlpha: 0.75, strokeAlpha: 1, strokeWidth: 1.25,
  text: "#1f2933", textHalo: "#ffffff", ruler: "#b45309", rulerBg: "rgba(255,255,255,0.9)",
  marker: "#d6002f", markerFill: "rgba(214,0,47,0.18)", hot: "#0b57d0", hotFill: "rgba(11,87,208,0.2)",
  viaEdge: "#ffffff", gridMinor: "rgba(60,72,88,0.14)", gridMajor: "rgba(60,72,88,0.32)",
};

export function layoutPalette(bg: Background): LayoutPalette {
  return bg === "white" ? WHITE_PALETTE : DARK_PALETTE;
}

function parseHex(c: string): [number, number, number] | null {
  const m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(c.trim());
  if (!m) return null;
  let h = m[1]!;
  if (h.length === 3) h = h.split("").map((x) => x + x).join("");
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
}

/** Relative luminance (0 black .. 1 white). */
export function luminance(c: string): number {
  const rgb = parseHex(c);
  if (!rgb) return 0.5;
  const [r, g, b] = rgb.map((v) => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  }) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

const hex2 = (n: number) => Math.round(Math.max(0, Math.min(255, n))).toString(16).padStart(2, "0");

function mix(c: string, target: number, t: number): string {
  const rgb = parseHex(c);
  if (!rgb) return c;
  return "#" + rgb.map((v) => hex2(v + (target - v) * t)).join("");
}

/**
 * A colour readable on the background: pale colours are darkened on white, very dark colours lightened
 * on dark. Colours that already contrast are returned unchanged.
 */
export function readableOn(color: string, bg: Background): string {
  if (!parseHex(color)) return color;
  const lum = luminance(color);
  if (bg === "white") {
    if (lum <= 0.45) return color;
    for (let t = 0.1; t <= 0.9; t += 0.1) { const c = mix(color, 0, t); if (luminance(c) <= 0.4) return c; }
    return mix(color, 0, 0.9);
  }
  if (lum >= 0.06) return color;
  for (let t = 0.1; t <= 0.9; t += 0.1) { const c = mix(color, 255, t); if (luminance(c) >= 0.1) return c; }
  return mix(color, 255, 0.9);
}
