/** Form model of the abstract blocks panel (AICL abstract cells, see aicdo.ir.abstract.AbstractBlock). */
import type { AbstractBlock, AbstractScanCell, Design } from "../api/types";
import { parseSpice } from "./spice";

export type PortRow = { port: string; pin: string };
export type TapsChoice = "unknown" | "yes" | "no";

export type BlockForm = {
  cell: string;
  subckt: string;
  source: "design" | "files";
  fromDesign: string;
  gdsPath: string;
  netlistPath: string;
  ports: PortRow[];
  taps: TapsChoice;
  replace: boolean;
  design: string;
};

export const emptyBlockForm: BlockForm = {
  cell: "", subckt: "", source: "design", fromDesign: "", gdsPath: "", netlistPath: "", ports: [], taps: "unknown", replace: false, design: "",
};

export function blockToForm(b: AbstractBlock): BlockForm {
  return {
    cell: b.cell,
    subckt: b.subckt ?? (b.from_design ? b.cell : ""),
    source: b.from_design ? "design" : "files",
    fromDesign: b.from_design ?? "",
    gdsPath: b.gds_path ?? "",
    netlistPath: b.netlist_path ?? "",
    ports: Object.entries(b.ports ?? {}).map(([port, pin]) => ({ port, pin })),
    taps: b.taps === true ? "yes" : b.taps === false ? "no" : "unknown",
    replace: Boolean(b.replace),
    design: b.design ?? "",
  };
}

/** The API block of a form; an error text when the form is not valid. Empty optional fields are left out. */
export function formToBlock(f: BlockForm): { block?: AbstractBlock; error?: string } {
  // a block from a design is keyed by the subcircuit it replaces (its GDS cell is the source design's own)
  const cell = f.source === "design" ? f.subckt.trim() : f.cell.trim();
  if (!cell) return { error: f.source === "design" ? "Pick the subcircuit of this netlist the block replaces." : "The cell name is required." };
  const block: AbstractBlock = { cell };
  if (f.source === "design") {
    if (!f.fromDesign) return { error: "Pick the design the block comes from." };
    block.from_design = f.fromDesign;
  } else {
    if (!f.gdsPath.trim()) return { error: "The GDS file path is required." };
    block.gds_path = f.gdsPath.trim();
    if (f.netlistPath.trim()) block.netlist_path = f.netlistPath.trim();
  }
  if (f.subckt.trim()) block.subckt = f.subckt.trim();
  const ports: Record<string, string> = {};
  for (const r of f.ports) {
    const port = r.port.trim(), pin = r.pin.trim();
    if (!port && !pin) continue;
    if (!port || !pin) return { error: "Each port mapping needs both a subcircuit port and a GDS pin." };
    if (port in ports) return { error: `Port ${port} is mapped twice.` };
    ports[port] = pin;
  }
  if (Object.keys(ports).length) block.ports = ports;
  if (f.taps !== "unknown") block.taps = f.taps === "yes";
  if (f.replace) block.replace = true;
  if (f.design.trim()) block.design = f.design.trim();
  return { block };
}

/** Insert (index null) or replace a block; rejects a second block of the same cell. */
export function upsertBlock(list: AbstractBlock[], index: number | null, b: AbstractBlock): { list?: AbstractBlock[]; error?: string } {
  if (list.some((x, i) => i !== index && x.cell === b.cell)) return { error: `Abstract cell ${b.cell} is declared twice.` };
  const next = list.slice();
  if (index === null) next.push(b); else next[index] = b;
  return { list: next };
}

/** Where a block's layout comes from: "from design X" or the GDS (and netlist) path. */
export function describeSource(b: AbstractBlock): string {
  if (b.from_design) return `from design ${b.from_design}`;
  return [b.gds_path, b.netlist_path].filter(Boolean).join(" + ") || "-";
}

export const describePorts = (b: AbstractBlock): string =>
  Object.entries(b.ports ?? {}).map(([p, v]) => `${p}=${v}`).join(", ");

export const describeTaps = (b: AbstractBlock): string => (b.taps === true ? "has taps" : b.taps === false ? "no taps" : "unknown");

/** Designs a block can come from: those with a GDS layout, not the design itself. */
export function sourceDesigns(designs: Design[], current: string): Design[] {
  return designs.filter((d) => d.name !== current && d.layout?.kind === "gds");
}

/** Cell and subcircuit pre-filled when a block is taken from another design (its layout cell, its top). */
export function prefillFromDesign(d: Design): { cell: string; subckt: string } {
  const cell = d.layout?.cell ?? d.top ?? d.name;
  const subckt = d.top && d.top !== cell ? d.top : "";
  return { cell, subckt };
}

/** One scanned GDS top cell: whether the netlist has a subcircuit of that name. */
export function describeScanCell(c: AbstractScanCell): string {
  if (c.has_subckt === null) return "no netlist given";
  return c.has_subckt ? `.subckt ${c.ports.join(" ")}` : "no matching .subckt";
}

// ---- the subcircuit a block replaces ---------------------------------------------------------------

/** A subcircuit of the design's netlist an abstract block can replace. */
export type SubcktChoice = { name: string; ports: string[]; instances: number };

/**
 * The subcircuits a netlist defines (the top cell excluded), with their ports and how many X cards instance each.
 * Subcircuits that are only defined (0 instances) stay in the list: the top may be built from them too.
 */
export function netlistSubckts(text: string, top?: string | null): SubcktChoice[] {
  const p = parseSpice(text);
  const count = new Map<string, number>();
  for (const s of [p.top, ...p.subckts]) {
    for (const d of s.devices) {
      if (d.letter === "X" && d.model) count.set(d.model.toLowerCase(), (count.get(d.model.toLowerCase()) ?? 0) + 1);
    }
  }
  const t = (top ?? "").toLowerCase();
  return p.subckts
    .filter((s) => s.name.toLowerCase() !== t)
    .map((s) => ({ name: s.name, ports: s.ports, instances: count.get(s.name.toLowerCase()) ?? 0 }));
}

/** The ports of subcircuit `name` in a netlist (null when it has no such subcircuit). */
export function subcktPorts(text: string, name: string | null | undefined): string[] | null {
  if (!name) return null;
  const s = parseSpice(text).subckts.find((x) => x.name.toLowerCase() === name.toLowerCase());
  return s ? s.ports : null;
}

/** Ports of `want` missing from `have` and the extra ones (case-insensitive); both empty when they are the same set. */
export function portsDiff(have: string[], want: string[]): { missing: string[]; extra: string[] } {
  const h = new Set(have.map((p) => p.toLowerCase())), w = new Set(want.map((p) => p.toLowerCase()));
  return { missing: want.filter((p) => !h.has(p.toLowerCase())), extra: have.filter((p) => !w.has(p.toLowerCase())) };
}

/** Words of a name (`aicdo_inv_analog_ihp` -> aicdo, inv, analog, ihp). */
const words = (n: string): string[] => n.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);

/**
 * Which subcircuit a block from another design most likely replaces: the one with the same set of ports (case-insensitive;
 * several: the instanced one, then the one whose name shares a word with the source's names), else the one whose name is
 * contained in a source name or shares a word. `how` says why; null when nothing fits.
 */
export function matchSubckt(choices: SubcktChoice[], srcPorts: string[] | null, srcNames: string[]): { name: string; how: "ports" | "name" } | null {
  const srcWords = new Set(srcNames.flatMap(words));
  const share = (c: SubcktChoice) => words(c.name).filter((w) => srcWords.has(w)).length;
  const rank = (a: SubcktChoice, b: SubcktChoice) => Number(b.instances > 0) - Number(a.instances > 0) || share(b) - share(a);
  if (srcPorts && srcPorts.length > 0) {
    const same = choices.filter((c) => { const d = portsDiff(c.ports, srcPorts); return d.missing.length === 0 && d.extra.length === 0; }).sort(rank);
    if (same[0]) return { name: same[0].name, how: "ports" };
  }
  const named = choices.filter((c) => share(c) > 0 || srcNames.some((n) => n.toLowerCase().includes(c.name.toLowerCase()))).sort(rank);
  return named[0] ? { name: named[0].name, how: "name" } : null;
}

/** How a block is bound in the list: "replaces subckt inv (4 instances)" or the reason it replaces nothing. */
export function describeBinding(b: AbstractBlock, choices: SubcktChoice[] | null): { text: string; ok: boolean } {
  const name = b.subckt ?? b.cell;
  if (!choices) return { text: `replaces subckt ${name}`, ok: true };
  const c = choices.find((x) => x.name.toLowerCase() === name.toLowerCase());
  if (!c) return { text: `subckt ${name} is not in the netlist (the cell stage will refuse)`, ok: false };
  if (c.instances === 0) return { text: `replaces subckt ${name} (not instanced)`, ok: true };
  return { text: `replaces subckt ${name} (${c.instances} instance${c.instances === 1 ? "" : "s"})`, ok: true };
}
