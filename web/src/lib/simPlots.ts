/**
 * Plot layout of simulation waveforms: which traces are shown by default (numerically-zero and stimulus traces are
 * hidden), and how the shown traces are split into plots (per signal, by role, all in one, custom). Magnitude (dB) and
 * phase (deg) never share a plot. Pure logic; `SimResults` renders it.
 */
import type { Trace } from "../api/types";
import { traceUnit } from "./sim";

export type Layout = "auto" | "signal" | "role" | "single" | "custom";
export const LAYOUTS: readonly (readonly [Layout, string])[] = [
  ["auto", "One plot per signal when magnitudes differ"],
  ["signal", "One plot per signal"],
  ["role", "Grouped by role (outputs / inputs / supplies)"],
  ["single", "All in one plot"],
  ["custom", "Custom"],
];
export type AnalysisFilter = "all" | "ac" | "tran" | "dc";

/** Manual axis settings of one plot (strings: the text of the inputs). */
export type AxisState = { yMin?: string; yMax?: string; yLog?: boolean; xLog?: boolean };

export type PlotState = {
  analysis: AnalysisFilter;
  layout: Layout;
  /** Combine the magnitude and the phase of an AC signal into one Bode panel. */
  bode: boolean;
  /** Show the traces hidden by default. */
  showHidden: boolean;
  /** Number of plots of the custom layout. */
  plots: number;
  /** Custom layout: the plot (1-based; 0 = not plotted) of each signal, by signal key. */
  assign: Record<string, number>;
  /** Manual axis settings by plot id. */
  axes: Record<string, AxisState>;
  /** Colour overrides: palette index (0-based) by signal key (see `sigKey`); the magnitude and the phase of a node are independent. */
  colors: Record<string, number>;
  /** Random seed of the default colours, drawn once per design and testbench class (0 = not drawn yet). */
  seed: number;
};

export const defaultPlotState: PlotState = { analysis: "all", layout: "auto", bode: false, showHidden: false, plots: 2, assign: {}, axes: {}, colors: {}, seed: 0 };

/** A new random colour seed (a positive 32-bit integer). */
export const newSeed = (): number => 1 + Math.floor(Math.random() * 0x7ffffffe);

/** A trace of the results (the legend name may carry the overlay tag) and the signal it is of (same across runs). */
export type PT = { t: Trace; sig: string };

/** Identity of a signal: the recorded vector, independent of the run (so it survives a new run). */
export const sigKey = (t: Trace): string => `${t.analysis}|${t.name}`;

export const PALETTE_SIZE = 12;
/** Dash pattern of the n-th run drawn in one plot (the first is solid). */
export const RUN_DASHES: readonly string[] = ["", "7 4", "2 3", "9 3 2 3"];

/** The palette indices in a deterministic random order for a seed (Fisher-Yates over a mulberry32 stream). */
export function shuffledPalette(seed: number): number[] {
  const order = Array.from({ length: PALETTE_SIZE }, (_, i) => i);
  let a = seed >>> 0;
  const rnd = () => { a = (a + 0x6d2b79f5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  for (let i = order.length - 1; i > 0; i--) { const j = Math.floor(rnd() * (i + 1)); [order[i], order[j]] = [order[j]!, order[i]!]; }
  return order;
}

/**
 * The palette index of each signal (by `sigKey`; every recorded vector has its own, the same signal of overlaid runs shares it) of
 * a result. The seed shuffles the palette; the indices are handed out in the order of the plots (outputs first, then inputs,
 * supplies, others; first appearance within a role), independent of the layout, the filter and of what is hidden, so signals
 * differ until the palette is used up. Overrides of keys that are not signals of the result (e.g. old node keys) are ignored.
 */
export function assignColors(pts: readonly PT[], info: Map<string, SigInfo>, overrides: Record<string, number> = {}, seed = 0): Map<string, number> {
  const order = shuffledPalette(seed);
  const rank = (p: PT) => ROLE_RANK[info.get(p.sig)?.role ?? roleOf(p.t.name)];
  const wave = pts.filter((p) => p.t.analysis !== "op").map((p, i) => [p, i] as const).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]);
  const out = new Map<string, number>();
  for (const [p] of wave) {
    if (!out.has(p.sig)) out.set(p.sig, order[out.size % PALETTE_SIZE]!);
  }
  for (const [k, v] of Object.entries(overrides)) if (out.has(k) && Number.isInteger(v) && v >= 0 && v < PALETTE_SIZE) out.set(k, v);
  return out;
}

export const paletteVar = (idx: number): string => `var(--s${(idx % PALETTE_SIZE) + 1})`;

export type Role = "output" | "input" | "supply" | "other";
export type Hidden = "AC ground" | "stimulus (0 dB)" | "constant" | "not the gain quantity";
export type SigInfo = { role: Role; hidden: Hidden | null };

export type Cls = "mag" | "phase" | "sig";
export const classOf = (t: Trace): Cls => { const u = traceUnit(t.name); return u === "dB" ? "mag" : u === "deg" ? "phase" : "sig"; };

/** The node or branch a vector is of: "vdb(out)" -> "out". */
export const nodeOf = (name: string): string => /\(([^)]*)\)/.exec(name)?.[1]?.toLowerCase() ?? name.toLowerCase();

export function roleOf(name: string): Role {
  const n = nodeOf(name);
  if (/^(avdd|dvdd|vdd|vss|avss|dvss|vcc|vee|gnd|vbulk)/.test(n)) return "supply";
  if (/out|^tb_od$|^tb_oc$|^vo[pn]?$|^o[pn]$/.test(n)) return "output";
  if (/^(v?in|tb_acin|tb_in|tb_cm|tb_dm|ip$|vi[pn]?$)/.test(n)) return "input";
  return "other";
}
const ROLE_RANK: Record<Role, number> = { output: 0, input: 1, supply: 2, other: 3 };

/** The node of each testbench class that carries its metric quantity (e.g. the differential gain of `amp_open`). */
const PREFERRED: Record<string, string[]> = { amp_open: ["tb_od"], amp_buffer: ["tb_od"], cmrr: ["tb_od", "tb_oc"], psrr: ["tb_od"] };
const PREFERRED_ANY = ["tb_od"];

const GROUND_DB = -200;
const span = (ys: readonly number[]): [number, number] => {
  let lo = Infinity, hi = -Infinity;
  for (const v of ys) if (Number.isFinite(v)) { if (v < lo) lo = v; if (v > hi) hi = v; }
  return [lo, hi];
};

function hiddenReason(t: Trace, role: Role): Hidden | null {
  const [lo, hi] = span(t.y);
  if (!Number.isFinite(lo)) return null;
  const unit = traceUnit(t.name);
  if (t.analysis === "ac") {
    if (unit === "dB" && hi < GROUND_DB) return "AC ground";
    if ((unit === "V" || unit === "A") && Math.max(Math.abs(lo), Math.abs(hi)) < 1e-12) return "AC ground";
    if (unit === "dB" && Math.max(Math.abs(lo), Math.abs(hi)) < 1e-3) return "stimulus (0 dB)";
  }
  const constant = hi - lo <= 1e-9 * Math.max(Math.abs(lo), Math.abs(hi), 1e-12);
  if (constant && role !== "output") return t.analysis === "ac" && unit === "dB" ? null : "constant";
  return null;
}

/**
 * Which signals are shown by default and what role each has. Hidden: AC magnitudes below -200 dB (a node at AC ground),
 * stimulus (constant 0 dB) and constant non-output signals; the phase of a hidden signal; in AC the output legs when the class's
 * metric node (`tb_od`) is there. An analysis whose signals would all be hidden shows all of them.
 */
export function classify(pts: readonly PT[], kind = ""): Map<string, SigInfo> {
  const info = new Map<string, SigInfo>();
  for (const { t, sig } of pts) {
    if (t.analysis === "op" || info.has(sig)) continue;
    const role = roleOf(t.name);
    info.set(sig, { role, hidden: hiddenReason(t, role) });
  }
  // the phase follows its magnitude: a node at AC ground has no phase worth showing
  const magOf = new Map<string, string>();
  for (const { t, sig } of pts) if (classOf(t) === "mag" && t.analysis === "ac") magOf.set(nodeOf(t.name), sig);
  for (const { t, sig } of pts) {
    if (t.analysis !== "ac" || classOf(t) !== "phase") continue;
    const m = info.get(magOf.get(nodeOf(t.name)) ?? "");
    const me = info.get(sig);
    if (m?.hidden && me && !me.hidden) me.hidden = m.hidden;
  }
  // the metric quantity of the class stands for the legs of the output
  const want = PREFERRED[kind] ?? PREFERRED_ANY;
  const acNodes = new Set(pts.filter((p) => p.t.analysis === "ac").map((p) => nodeOf(p.t.name)));
  const preferred = want.filter((n) => acNodes.has(n));
  if (preferred.length > 0) {
    for (const { t, sig } of pts) {
      const me = info.get(sig);
      if (t.analysis === "ac" && me && !me.hidden && me.role === "output" && !preferred.includes(nodeOf(t.name))) me.hidden = "not the gain quantity";
    }
  }
  // never hide everything of an analysis
  const byAnalysis = new Map<string, string[]>();
  for (const { t, sig } of pts) {
    if (t.analysis === "op") continue;
    const l = byAnalysis.get(t.analysis) ?? [];
    if (!l.includes(sig)) l.push(sig);
    byAnalysis.set(t.analysis, l);
  }
  for (const sigs of byAnalysis.values()) {
    if (sigs.every((s) => info.get(s)?.hidden)) for (const s of sigs) info.get(s)!.hidden = null;
  }
  return info;
}

/** The hidden signals, for the note "hidden: vdb(inn), AC ground". */
export function hiddenNote(pts: readonly PT[], info: Map<string, SigInfo>): string {
  const byReason = new Map<string, string[]>();
  const seen = new Set<string>();
  for (const { t, sig } of pts) {
    const h = info.get(sig)?.hidden;
    if (!h || seen.has(sig)) continue;
    seen.add(sig);
    byReason.set(h, [...(byReason.get(h) ?? []), t.name.replace(/ @ .*$/, "")]);
  }
  return [...byReason.entries()].map(([reason, names]) => `${names.join(", ")}, ${reason}`).join("; ");
}

export type PlotDesc = { id: string; title: string; analysis: string; xLabel: string; cls: Cls; traces: Trace[]; sigs: string[] };
export type PlotItem =
  | { kind: "plot"; plot: PlotDesc }
  | { kind: "bode"; id: string; title: string; mag: PlotDesc; phase: PlotDesc };

const CLS_NAME: Record<Cls, string> = { mag: " magnitude", phase: " phase", sig: "" };

/** Do the signals sit in separate bands (so one shared y axis would flatten them)? Different units always do. */
export function mixedMagnitudes(group: readonly Trace[]): boolean {
  const units = new Set(group.map((t) => traceUnit(t.name)));
  if (units.size > 1) return true;
  const ext = group.map((t) => span(t.y)).filter(([lo]) => Number.isFinite(lo));
  if (ext.length < 2) return false;
  const total = Math.max(...ext.map((e) => e[1])) - Math.min(...ext.map((e) => e[0]));
  const widest = Math.max(...ext.map((e) => e[1] - e[0]));
  if (total === 0) return false;
  return total > 2.5 * Math.max(widest, 1e-300);
}

/** Split the traces into plots following the layout; hidden traces are left out unless `state.showHidden`. */
export function buildPlots(pts: readonly PT[], info: Map<string, SigInfo>, state: PlotState): PlotItem[] {
  const wave = pts.filter(({ t }) => t.analysis !== "op" && t.x.length > 0 && (state.analysis === "all" || t.analysis === state.analysis));
  const hidden = (sig: string) => info.get(sig)?.hidden != null;
  const rank = (p: PT) => ROLE_RANK[info.get(p.sig)?.role ?? "other"];
  const order = (l: PT[]) => l.map((p, i) => [p, i] as const).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]).map(([p]) => p);

  const plotNo = (sig: string): number => {
    const n = state.assign[sig];
    if (n !== undefined) return Math.min(Math.max(0, Math.round(n)), state.plots);
    return hidden(sig) && !state.showHidden ? 0 : 1;
  };
  const custom = state.layout === "custom";
  const shown = order(wave.filter((p) => custom ? plotNo(p.sig) > 0 : state.showHidden || !hidden(p.sig)));

  const items: PlotItem[] = [];
  const bodeNodes = new Map<string, { mag: PT[]; phase: PT[] }>();
  const rest: PT[] = [];
  for (const p of shown) {
    const c = classOf(p.t);
    if (state.bode && !custom && p.t.analysis === "ac" && c !== "sig") {
      const n = nodeOf(p.t.name);
      const e = bodeNodes.get(n) ?? { mag: [], phase: [] };
      e[c].push(p);
      bodeNodes.set(n, e);
    } else rest.push(p);
  }

  const desc = (ps: PT[], key: string, label: string): PlotDesc => {
    const t0 = ps[0]!.t;
    const c = classOf(t0);
    return {
      id: `${t0.analysis}|${t0.x_label}|${c}|${key}`, analysis: t0.analysis, xLabel: t0.x_label, cls: c,
      title: `${t0.analysis}${CLS_NAME[c]}${label ? ` - ${label}` : ""}`, traces: ps.map((p) => p.t), sigs: [...new Set(ps.map((p) => p.sig))],
    };
  };

  // bode panels first when the magnitude of an output is there: they keep the order of the nodes
  const bodeItems: PlotItem[] = [];
  for (const [node, e] of bodeNodes) {
    if (e.mag.length > 0 && e.phase.length > 0) {
      bodeItems.push({ kind: "bode", id: `bode|${node}`, title: `ac bode - ${node}`, mag: desc(e.mag, `bode:${node}`, ""), phase: desc(e.phase, `bode:${node}`, "") });
    } else rest.push(...e.mag, ...e.phase);
  }

  const baseKey = (p: PT) => `${p.t.analysis}|${p.t.x_label}|${classOf(p.t)}`;
  const groups = new Map<string, { label: string; key: string; ps: PT[] }>();
  const add = (gk: string, label: string, key: string, p: PT) => {
    const g = groups.get(gk) ?? { label, key, ps: [] };
    g.ps.push(p);
    groups.set(gk, g);
  };
  const perSignal = (p: PT) => add(`${baseKey(p)}|${p.sig}`, p.t.name.replace(/ @ .*$/, ""), p.sig, p);
  const single = (p: PT) => add(baseKey(p), "", "*", p);
  for (const p of rest) {
    switch (state.layout) {
      case "signal": perSignal(p); break;
      case "single": single(p); break;
      case "role": { const r = info.get(p.sig)?.role ?? "other"; add(`${baseKey(p)}|${r}`, r === "other" ? "other" : `${r}s`, r, p); break; }
      case "custom": { const n = plotNo(p.sig); add(`${baseKey(p)}|${n}`, `plot ${n}`, `n${n}`, p); break; }
      default: single(p);
    }
  }
  if (state.layout === "auto") {
    // a group whose signals sit in separate bands is split into one plot per signal
    const split = new Map<string, { label: string; key: string; ps: PT[] }>();
    for (const [gk, g] of groups) {
      if (mixedMagnitudes(g.ps.map((p) => p.t))) {
        for (const p of g.ps) {
          const k = `${gk}|${p.sig}`;
          const e = split.get(k) ?? { label: p.t.name.replace(/ @ .*$/, ""), key: p.sig, ps: [] };
          e.ps.push(p);
          split.set(k, e);
        }
      } else split.set(gk, g);
    }
    groups.clear();
    for (const [k, v] of split) groups.set(k, v);
  }
  const plotItems = [...groups.values()].map((g): PlotItem => ({ kind: "plot", plot: desc(g.ps, g.key, g.label) }));
  items.push(...bodeItems, ...plotItems);
  return items;
}

/** A saved plot state of unknown shape, made valid (missing or bad fields take the defaults). */
export function sanitizePlotState(raw: unknown): PlotState {
  const d = defaultPlotState;
  if (!raw || typeof raw !== "object") return d;
  const o = raw as Record<string, unknown>;
  const assign: Record<string, number> = {};
  if (o["assign"] && typeof o["assign"] === "object") {
    for (const [k, v] of Object.entries(o["assign"] as Record<string, unknown>)) if (typeof v === "number" && Number.isFinite(v)) assign[k] = v;
  }
  const axes: Record<string, AxisState> = {};
  if (o["axes"] && typeof o["axes"] === "object") {
    for (const [k, v] of Object.entries(o["axes"] as Record<string, unknown>)) {
      if (!v || typeof v !== "object") continue;
      const a = v as Record<string, unknown>;
      axes[k] = {
        ...(typeof a["yMin"] === "string" ? { yMin: a["yMin"] } : {}), ...(typeof a["yMax"] === "string" ? { yMax: a["yMax"] } : {}),
        ...(typeof a["yLog"] === "boolean" ? { yLog: a["yLog"] } : {}), ...(typeof a["xLog"] === "boolean" ? { xLog: a["xLog"] } : {}),
      };
    }
  }
  const colors: Record<string, number> = {};
  if (o["colors"] && typeof o["colors"] === "object") {
    for (const [k, v] of Object.entries(o["colors"] as Record<string, unknown>)) if (typeof v === "number" && Number.isInteger(v) && v >= 0 && v < PALETTE_SIZE) colors[k] = v;
  }
  const plots = typeof o["plots"] === "number" && o["plots"] >= 1 ? Math.min(12, Math.round(o["plots"])) : d.plots;
  return {
    analysis: (["all", "ac", "tran", "dc"] as const).find((a) => a === o["analysis"]) ?? d.analysis,
    layout: LAYOUTS.find(([l]) => l === o["layout"])?.[0] ?? d.layout,
    seed: typeof o["seed"] === "number" && Number.isInteger(o["seed"]) && o["seed"] > 0 ? o["seed"] : 0,
    bode: o["bode"] === true, showHidden: o["showHidden"] === true, plots, assign, axes, colors,
  };
}

/** The storage key of the saved plot layout: per design and testbench class. */
export const plotStateKey = (design: string, kind: string): string => `aicdo.sim-plot.${design}.${kind || "-"}`;

export function loadPlotState(design: string, kind: string): PlotState {
  try { return sanitizePlotState(JSON.parse(localStorage.getItem(plotStateKey(design, kind)) ?? "null")); } catch { return defaultPlotState; }
}

export function savePlotState(design: string, kind: string, state: PlotState): void {
  try { localStorage.setItem(plotStateKey(design, kind), JSON.stringify(state)); } catch { /* keep the session state */ }
}
