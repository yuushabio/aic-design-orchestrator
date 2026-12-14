/** Targets of a testbench's metrics: a spec per metric (`>=40`, `<1n`, `20..30`, or a number) and whether a value meets it. */

const SUFFIX: Record<string, number> = { t: 1e12, g: 1e9, meg: 1e6, k: 1e3, m: 1e-3, u: 1e-6, n: 1e-9, p: 1e-12, f: 1e-15 };

/** A number with an optional SPICE suffix ("10meg", "100f"), or null. */
export function spiceNumber(text: string): number | null {
  const m = /^([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)\s*([a-z]*)$/i.exec(text.trim());
  if (!m) return null;
  const n = Number(m[1]);
  const unit = (m[2] ?? "").toLowerCase();
  if (unit === "") return n;
  if (unit.startsWith("meg")) return n * 1e6;
  const scale = SUFFIX[unit[0] as string];
  return scale === undefined ? null : n * scale;
}

export type Target = { op: ">=" | "<=" | ">" | "<" | "=" | "range"; lo: number; hi?: number };

/** Parse a target spec; null for an empty or malformed one (see `targetError`). */
export function parseTarget(spec: string | undefined): Target | null {
  const t = (spec ?? "").trim();
  if (!t) return null;
  const range = /^(.+?)\s*\.\.\s*(.+)$/.exec(t);
  if (range) {
    const lo = spiceNumber(range[1] as string), hi = spiceNumber(range[2] as string);
    return lo === null || hi === null ? null : { op: "range", lo, hi };
  }
  const m = /^(>=|<=|>|<|=)?\s*(\S+)$/.exec(t);
  if (!m) return null;
  const lo = spiceNumber(m[2] as string);
  return lo === null ? null : { op: (m[1] as Target["op"] | undefined) ?? "=", lo };
}

/** Why a non-empty spec cannot be used, or null. */
export const targetError = (spec: string | undefined): string | null =>
  (spec ?? "").trim() === "" || parseTarget(spec) ? null : "Use >=40, <1n, 20..30 or a number.";

/** Whether `value` meets the spec: null when there is no usable target or no numeric value. */
export function meetsTarget(value: number | string | undefined, spec: string | undefined): boolean | null {
  const t = parseTarget(spec);
  if (!t || typeof value !== "number" || !Number.isFinite(value)) return null;
  switch (t.op) {
    case ">=": return value >= t.lo;
    case "<=": return value <= t.lo;
    case ">": return value > t.lo;
    case "<": return value < t.lo;
    case "range": return value >= t.lo && value <= (t.hi as number);
    case "=": return t.lo === 0 ? value === 0 : Math.abs(value - t.lo) <= Math.abs(t.lo) * 0.01;
  }
}
