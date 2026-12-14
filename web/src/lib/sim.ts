import type { Trace } from "../api/types";
import { DESIGN_SOURCE, netlistSourceParams, type SimSource } from "./simSource";
import { emptyTb, extraBodies, type TbState } from "./testbench";

export type AnalysisRow =
  | { type: "op" }
  | { type: "dc"; source: string; start: string; stop: string; step: string }
  | { type: "ac"; sweep: "dec" | "oct" | "lin"; points: string; fstart: string; fstop: string }
  | { type: "tran"; tstep: string; tstop: string; tstart: string; uic: boolean };

/** `kind` "i" is a current source (flows from node through the source to ref); absent means a voltage source. */
export type SourceRow = { name: string; node: string; ref: string; dc: string; ac: string; wave: string; kind?: "v" | "i" };
/** Keep in sync with SimElement.kind in src/aicdo/ops/catalogue.py. */
export const ELEMENT_KINDS = [
  { kind: "c", label: "capacitor" },
  { kind: "r", label: "resistor" },
  { kind: "l", label: "inductor" },
  { kind: "e", label: "VCVS" },
] as const;
export type ElementKind = typeof ELEMENT_KINDS[number]["kind"];
/** Preserve future/unknown kinds when loading requests instead of changing their circuit. */
export type ElementRow = { kind: ElementKind | (string & {}); name: string; node: string; ref: string; value: string };
/** `variant` names the request variant (see `variants`) whose run the measure reads; absent for the base run. */
export type MeasureRow = { name: string; analysis: "" | "dc" | "ac" | "tran"; expr: string; variant?: string };

/** A request variant (CMRR, PSRR): the base run with some sources overridden and its own analyses. The editor keeps it as generated; it is sent back unchanged. */
export type VariantRow = Record<string, unknown> & { name: string };

export type SimForm = {
  /** What is simulated: the design netlist, a SPICE file, or an extracted layout. */
  source: SimSource;
  /** The testbench builder (kind, port roles, parameters); the rows below are what it generated, editable. */
  tb: TbState;
  analyses: AnalysisRow[];
  sources: SourceRow[];
  elements: ElementRow[];
  corner: string;
  temperature: string;
  measures: MeasureRow[];
  /** Extra runs of the generated testbench (CMRR/PSRR), kept as generated and sent with the request. */
  variants?: VariantRow[];
  save?: string;
  /** Internal nets of the netlist the generated rows attach to (`expose` of the request); the engine makes them ports of the top subcircuit. */
  expose?: string[];
  /** Key of the testbench request the rows were last generated from (`lib/tbCache`): the same request is not generated into the rows again. */
  tbKey?: string;
};

export const emptySim: SimForm = { source: DESIGN_SOURCE, tb: emptyTb, analyses: [{ type: "op" }], sources: [], elements: [], corner: "", temperature: "", measures: [] };

/** The rows a generated testbench (the `sim.run` pieces from POST /sim/testbench) puts into the form. */
export function applyGenerated(form: SimForm, req: Record<string, unknown>, from?: string): SimForm {
  const rows = simFormFromParams({ ...req, corner: form.corner, temperature: form.temperature });
  const expose = Array.isArray(req["expose"]) ? req["expose"].map(String) : [];
  return { ...form, analyses: rows.analyses, sources: rows.sources, elements: rows.elements, measures: rows.measures, variants: rows.variants, save: rows.save, expose, ...(from ? { tbKey: from } : {}) };
}

export function simSetupError(form: SimForm): string | null {
  if (!form.analyses.length) return "Add an analysis before running.";
  if (form.sources.some((s) => !s.name.trim() || !s.node.trim())) {
    return "Set the name and node for every source, or remove the unused source.";
  }
  if (form.elements.some((e) => !e.name.trim() || !e.node.trim() || !e.value.trim())) {
    return "Set the name, node and value for every element, or remove the unused element.";
  }
  return null;
}

export function blankAnalysis(type: AnalysisRow["type"]): AnalysisRow {
  switch (type) {
    case "op": return { type };
    case "dc": return { type, source: "", start: "0", stop: "1", step: "0.1" };
    case "ac": return { type, sweep: "dec", points: "10", fstart: "1", fstop: "1meg" };
    case "tran": return { type, tstep: "1n", tstop: "100n", tstart: "0", uic: false };
  }
}

/** Plain numbers become numbers; SPICE-suffixed values ("1meg") stay strings. */
export function numOrStr(s: string): number | string {
  const t = s.trim();
  return t !== "" && Number.isFinite(Number(t)) ? Number(t) : t;
}

const nonEmpty = <T extends Record<string, unknown>>(o: T): Partial<T> =>
  Object.fromEntries(Object.entries(o).filter(([, v]) => v !== "" && v !== undefined)) as Partial<T>;

/** Build the `sim.run` params object from the editor state. */
export function buildSimParams(f: SimForm): Record<string, unknown> {
  const p: Record<string, unknown> = {};
  Object.assign(p, netlistSourceParams(f.source));
  p["analyses"] = f.analyses.map((a) => {
    switch (a.type) {
      case "op": return { type: "op" };
      case "dc": return { type: "dc", source: a.source, start: numOrStr(a.start), stop: numOrStr(a.stop), step: numOrStr(a.step) };
      case "ac": return { type: "ac", sweep: a.sweep, points: Math.max(1, Math.round(Number(a.points) || 10)), fstart: numOrStr(a.fstart), fstop: numOrStr(a.fstop) };
      case "tran": return { type: "tran", tstep: numOrStr(a.tstep), tstop: numOrStr(a.tstop), tstart: numOrStr(a.tstart || "0"), uic: a.uic };
    }
  });
  const sources = f.sources.filter((s) => s.name && s.node).map((s) => {
    const o = nonEmpty({ name: s.name, node: s.node, ref: s.ref, wave: s.wave }) as Record<string, unknown>;
    if (s.kind === "i") o["kind"] = "i";
    if (s.dc !== "") o["dc"] = numOrStr(s.dc);
    if (s.ac !== "") o["ac"] = numOrStr(s.ac);
    return o;
  });
  if (sources.length) p["sources"] = sources;
  const elements = f.elements.filter((e) => e.name && e.node && e.value.trim()).map((e) => ({ kind: e.kind, name: e.name, node: e.node, ref: e.ref || "0", value: numOrStr(e.value) }));
  if (elements.length) p["elements"] = elements;
  if (f.tb.kind) {
    // the class the rows were generated from and the targets of its metrics: the run's result card shows both
    const targets = Object.fromEntries(Object.entries(f.tb.targets ?? {}).filter(([, v]) => v.trim() !== ""));
    const extra = extraBodies(f.tb.extra);
    p["testbench"] = { kind: f.tb.kind, ...(Object.keys(targets).length ? { targets } : {}), ...(extra.length ? { extra } : {}) };
    if (f.expose?.length) p["expose"] = f.expose;
  }
  if (f.corner.trim()) p["corner"] = f.corner.trim();
  if (f.temperature.trim() !== "" && Number.isFinite(Number(f.temperature))) p["temperature"] = Number(f.temperature);
  const measures = f.measures.filter((m) => m.name && m.expr).map((m) => nonEmpty({ name: m.name, analysis: m.analysis, expr: m.expr, variant: m.variant }));
  if (measures.length) p["measures"] = measures;
  if (f.variants?.length) p["variants"] = f.variants;
  const save = f.save?.trim().split(/\s+/).filter(Boolean);
  if (save?.length) p["save"] = save;
  return p;
}

/** Unit of a trace inferred from its SPICE vector name: dB, deg, V or A ("" when unknown). */
export function traceUnit(name: string): string {
  const n = name.toLowerCase();
  if (/^[vi]?db\(/.test(n) || /_db$/.test(n)) return "dB";
  if (/^[vi]?p\(/.test(n) || /^ph(ase)?\(/.test(n) || /_ph$/.test(n)) return "deg";
  if (/^v[mri]?\(/.test(n)) return "V";
  if (/^i[mri]?\(/.test(n) || /^@.*\[i/.test(n)) return "A";
  return "";
}

export type TraceGroup = { key: string; analysis: string; xLabel: string; unit: string; traces: Trace[] };

/** Group traces that share an analysis, x axis and unit, so phase (deg) never shares an axis with magnitude (dB). */
export function groupTraces(traces: Trace[]): TraceGroup[] {
  const groups = new Map<string, TraceGroup>();
  for (const t of traces) {
    const unit = traceUnit(t.name);
    const key = `${t.analysis}|${t.x_label}|${unit}`;
    let g = groups.get(key);
    if (!g) { g = { key, analysis: t.analysis, xLabel: t.x_label, unit, traces: [] }; groups.set(key, g); }
    g.traces.push(t);
  }
  return [...groups.values()];
}

/** Rebuild the editor state from the `sim.run` params of the last run (the inverse of buildSimParams). */
export function simFormFromParams(p: Record<string, unknown> | undefined | null): SimForm {
  if (!p) return emptySim;
  const s = (v: unknown): string => (v === undefined || v === null ? "" : String(v));
  const rec = (v: unknown): Record<string, unknown> => (v && typeof v === "object" ? (v as Record<string, unknown>) : {});
  const list = (v: unknown): Record<string, unknown>[] => (Array.isArray(v) ? v.map(rec) : []);
  const analyses = list(p["analyses"]).map((a): AnalysisRow => {
    const base = blankAnalysis((["op", "dc", "ac", "tran"].includes(s(a["type"])) ? s(a["type"]) : "op") as AnalysisRow["type"]);
    switch (base.type) {
      case "op": return base;
      case "dc": return { ...base, source: s(a["source"]), start: s(a["start"] ?? base.start), stop: s(a["stop"] ?? base.stop), step: s(a["step"] ?? base.step) };
      case "ac": return { ...base, sweep: (["dec", "oct", "lin"].includes(s(a["sweep"])) ? s(a["sweep"]) : "dec") as "dec", points: s(a["points"] ?? base.points), fstart: s(a["fstart"] ?? base.fstart), fstop: s(a["fstop"] ?? base.fstop) };
      case "tran": return { ...base, tstep: s(a["tstep"] ?? base.tstep), tstop: s(a["tstop"] ?? base.tstop), tstart: s(a["tstart"] ?? base.tstart), uic: a["uic"] === true };
    }
  });
  return {
    analyses: analyses.length ? analyses : emptySim.analyses,
    source: p["netlist_path"] ? { kind: "file", path: s(p["netlist_path"]), top: s(p["top"]) } : DESIGN_SOURCE,
    tb: emptyTb,
    sources: list(p["sources"]).map((o): SourceRow => ({ name: s(o["name"]), node: s(o["node"]), ref: s(o["ref"] ?? "0"), dc: s(o["dc"]), ac: s(o["ac"]), wave: s(o["wave"]), ...(o["kind"] === "i" ? { kind: "i" as const } : {}) })),
    elements: list(p["elements"]).map((o): ElementRow => ({ kind: s(o["kind"]), name: s(o["name"]), node: s(o["node"]), ref: s(o["ref"] ?? "0"), value: s(o["value"]) })),
    corner: s(p["corner"]),
    temperature: s(p["temperature"]),
    save: Array.isArray(p["save"]) ? p["save"].map(s).join(" ") : "",
    measures: list(p["measures"]).map((o) => ({ name: s(o["name"]), analysis: (["dc", "ac", "tran"].includes(s(o["analysis"])) ? s(o["analysis"]) : "") as MeasureRow["analysis"], expr: s(o["expr"]), ...(s(o["variant"]) ? { variant: s(o["variant"]) } : {}) })),
    ...(list(p["variants"]).length ? { variants: list(p["variants"]) as VariantRow[] } : {}),
  };
}
