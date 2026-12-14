/** Dependency-free helpers for the SVG line chart. */

/** Round `range` to a "nice" number (1, 2, 5 x 10^n). */
export function niceNum(range: number, round: boolean): number {
  if (!(range > 0)) return 1;
  const exp = Math.floor(Math.log10(range));
  const f = range / 10 ** exp;
  let nf: number;
  if (round) nf = f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10;
  else nf = f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10;
  return nf * 10 ** exp;
}

export type Ticks = { ticks: number[]; min: number; max: number };

/** Linear axis: ticks at nice steps covering [min, max]; the axis range expands to the outer ticks. */
export function niceTicks(min: number, max: number, count = 5): Ticks {
  if (!Number.isFinite(min) || !Number.isFinite(max)) return { ticks: [0, 1], min: 0, max: 1 };
  if (min === max) { const d = min === 0 ? 1 : Math.abs(min) * 0.1; min -= d; max += d; }
  const step = niceNum(niceNum(max - min, false) / Math.max(1, count - 1), true);
  const lo = Math.floor(min / step) * step;
  const hi = Math.ceil(max / step) * step;
  const ticks: number[] = [];
  const n = Math.round((hi - lo) / step);
  for (let i = 0; i <= n; i++) ticks.push(clean(lo + i * step, step));
  return { ticks, min: ticks[0]!, max: ticks[ticks.length - 1]! };
}

/** Strip float noise (0.30000000000000004 -> 0.3) relative to the step. */
function clean(v: number, step: number): number {
  const digits = Math.max(0, 3 - Math.floor(Math.log10(step)));
  return Number(v.toFixed(Math.min(15, digits)));
}

/** Log axis: ticks at every decade (and 2, 5 within when few decades); min/max snap outward to decades. */
export function logTicks(min: number, max: number): Ticks {
  if (!(min > 0) || !(max > 0) || !Number.isFinite(min) || !Number.isFinite(max)) return { ticks: [1, 10], min: 1, max: 10 };
  let e0 = Math.floor(Math.log10(min));
  let e1 = Math.ceil(Math.log10(max));
  if (e1 === e0) e1 = e0 + 1;
  const ticks: number[] = [];
  for (let e = e0; e <= e1; e++) ticks.push(Number(`1e${e}`));
  return { ticks, min: ticks[0]!, max: ticks[ticks.length - 1]! };
}

export type Scale = (v: number) => number;

/** Map a data value to [r0, r1]. `log` scales by log10. */
export function makeScale(d0: number, d1: number, r0: number, r1: number, log = false): Scale {
  if (log) {
    const a = Math.log10(d0), b = Math.log10(d1);
    return (v) => r0 + ((Math.log10(Math.max(v, Number.MIN_VALUE)) - a) / (b - a || 1)) * (r1 - r0);
  }
  return (v) => r0 + ((v - d0) / (d1 - d0 || 1)) * (r1 - r0);
}

const SI: [number, string][] = [
  [1e12, "T"], [1e9, "G"], [1e6, "M"], [1e3, "k"], [1, ""], [1e-3, "m"], [1e-6, "u"], [1e-9, "n"], [1e-12, "p"], [1e-15, "f"],
];

/** Engineering notation with an SI prefix: 0.0012 -> "1.2m". */
export function formatSi(v: number, digits = 3): string {
  if (v === 0 || !Number.isFinite(v)) return String(v);
  const a = Math.abs(v);
  const [scale, prefix] = SI.find(([s]) => a >= s * 0.9995) ?? SI[SI.length - 1]!;
  const x = v / scale;
  return `${Number(x.toPrecision(digits))}${prefix}`;
}

/** Index of the entry in a sorted-ascending `xs` closest to `x` (binary search). */
export function nearestIndex(xs: readonly number[], x: number): number {
  if (xs.length === 0) return -1;
  let lo = 0, hi = xs.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (xs[mid]! < x) lo = mid + 1; else hi = mid;
  }
  if (lo > 0 && Math.abs(xs[lo - 1]! - x) <= Math.abs(xs[lo]! - x)) return lo - 1;
  return lo;
}

/** Use a log x axis for AC sweeps (and any strictly positive, multi-decade x). */
export function wantsLogX(analysis: string, xs: readonly number[]): boolean {
  if (!xs.length || xs.some((x) => !(x > 0))) return false;
  if (analysis === "ac") return true;
  return false;
}

export function extent(arrs: readonly (readonly number[])[]): [number, number] {
  let lo = Infinity, hi = -Infinity;
  for (const a of arrs) for (const v of a) { if (v < lo) lo = v; if (v > hi) hi = v; }
  return [lo, hi];
}
