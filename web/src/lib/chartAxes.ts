/** Axis helpers of the plots: outlier-robust autoscale and unit-aware labels. */

/**
 * Value range of `arrs` that ignores a few outliers: the 0.5 % / 99.5 % quantiles, padded, unless the full range is
 * not much wider than that. Non-finite values are skipped. Returns [Infinity, -Infinity] when there is no value.
 */
export function robustExtent(arrs: readonly (readonly number[])[], trim = 0.005): [number, number] {
  const vals: number[] = [];
  for (const a of arrs) for (const v of a) if (Number.isFinite(v)) vals.push(v);
  if (vals.length === 0) return [Infinity, -Infinity];
  vals.sort((a, b) => a - b);
  const lo = vals[0]!, hi = vals[vals.length - 1]!;
  const q = (p: number) => vals[Math.min(vals.length - 1, Math.max(0, Math.round(p * (vals.length - 1))))]!;
  const qlo = q(trim), qhi = q(1 - trim);
  const span = qhi - qlo;
  if (vals.length < 20 || hi - lo <= 4 * span) return [lo, hi];
  const pad = span * 0.05;
  return [Math.max(lo, qlo - pad), Math.min(hi, qhi + pad)];
}

const QUANTITY: Record<string, string> = { dB: "magnitude", deg: "phase", V: "voltage", A: "current" };

/** Axis label of a quantity with its unit: "magnitude (dB)", "voltage (V)"; the bare unit for an unknown quantity. */
export function quantityLabel(unit: string): string {
  const q = QUANTITY[unit];
  return q ? `${q} (${unit})` : unit;
}

const X_UNIT: Record<string, string> = { frequency: "Hz", freq: "Hz", time: "s" };

/** x axis label with its unit: "frequency" -> "frequency (Hz)". */
export function xAxisLabel(label: string): string {
  const u = X_UNIT[label.toLowerCase()];
  return u ? `${label} (${u})` : label;
}
