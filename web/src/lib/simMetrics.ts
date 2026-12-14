/** The measures of simulation runs as a metrics table: labels, units and a column per run. */
import { formatSi } from "./chart";

export type MetricMeta = { label: string; unit: string };

/** Measures the testbench kinds name (see `sim/testbench.py`); any other measure shows under its own name. */
const KNOWN: Record<string, MetricMeta> = {
  gain_db: { label: "DC gain", unit: "dB" },
  ugbw_hz: { label: "Unity-gain frequency", unit: "Hz" },
  pm_deg: { label: "Phase margin", unit: "°" },
  bw3db_hz: { label: "Closed-loop -3 dB bandwidth", unit: "Hz" },
  peak_db: { label: "Closed-loop peaking (max gain)", unit: "dB" },
  vout_cm: { label: "Output common mode", unit: "V" },
  cmrr_db: { label: "CMRR", unit: "dB" },
  psrr_db: { label: "PSRR", unit: "dB" },
  ph_dc_rad: { label: "Phase at DC", unit: "rad" },
  ph_ugbw_rad: { label: "Phase at unity gain", unit: "rad" },
  vsw: { label: "Switching point", unit: "V" },
  voh: { label: "Output high", unit: "V" },
  vol: { label: "Output low", unit: "V" },
  tpd_hl: { label: "Delay, output falling", unit: "s" },
  tpd_lh: { label: "Delay, output rising", unit: "s" },
  t_rise: { label: "Rise time (10-90%)", unit: "s" },
  t_fall: { label: "Fall time (90-10%)", unit: "s" },
  iout: { label: "Output current at nominal voltage", unit: "A" },
  iout_max: { label: "Largest output current", unit: "A" },
  iout_min: { label: "Smallest output current", unit: "A" },
  tdec: { label: "Decision time", unit: "s" },
  vout_final: { label: "Output at the end", unit: "V" },
  period_s: { label: "Period", unit: "s" },
  freq_hz: { label: "Frequency", unit: "Hz" },
};
const ORDER = Object.keys(KNOWN);
const SUFFIX: [RegExp, string][] = [[/_db$/, "dB"], [/_hz$/, "Hz"], [/_deg$/, "°"], [/_s$/, "s"], [/_v$/, "V"], [/_a$/, "A"]];

export function metricMeta(name: string): MetricMeta {
  const known = KNOWN[name];
  if (known) return known;
  return { label: name, unit: SUFFIX.find(([re]) => re.test(name))?.[1] ?? "" };
}

/** A measure value with its unit. Numbers get SI prefixes (159k Hz); dB, degrees and radians stay plain. */
export function formatMetric(value: number | string | undefined, unit: string): string {
  if (value === undefined) return "";
  if (typeof value !== "number") return String(value);
  if (unit === "dB" || unit === "°" || unit === "rad" || unit === "") return `${Number(value.toPrecision(5))}${unit ? ` ${unit}` : ""}`;
  return `${formatSi(value, 4)}${unit}`;
}

export type MetricRow = {
  name: string; label: string; unit: string;
  /** Formatted value of each run ("" when that run has no such measure). */
  values: string[];
  /** The run's value is not a number (the simulator reported a failed measure). */
  failed: boolean[];
  /** With two runs: the change of the second against the first, in percent ("" when not defined). */
  delta: string;
};

/** One row per measure, known measures first in their usual order, the rest alphabetically. */
export function metricTable(runs: { measures: Record<string, number | string> }[]): MetricRow[] {
  const names = [...new Set(runs.flatMap((r) => Object.keys(r.measures)))];
  names.sort((a, b) => {
    const ia = ORDER.indexOf(a), ib = ORDER.indexOf(b);
    return (ia < 0 ? 1e6 : ia) - (ib < 0 ? 1e6 : ib) || a.localeCompare(b);
  });
  return names.map((name) => {
    const { label, unit } = metricMeta(name);
    const raw = runs.map((r) => r.measures[name]);
    const nums = raw.map((v) => (typeof v === "number" && Number.isFinite(v) ? v : null));
    let delta = "";
    const [first, second] = nums;
    if (raw.length === 2 && first != null && second != null && first !== 0) {
      const pct = ((second - first) / Math.abs(first)) * 100;
      delta = `${pct > 0 ? "+" : ""}${Number(pct.toPrecision(3))}%`;
    }
    return {
      name, label, unit, delta,
      values: raw.map((v) => formatMetric(v, unit)),
      failed: raw.map((v) => v !== undefined && typeof v !== "number"),
    };
  });
}
