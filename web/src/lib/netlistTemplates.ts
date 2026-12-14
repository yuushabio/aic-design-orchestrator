/** Helpers of the netlist template picker (aicdo.templates, GET /netlist-templates). */
import type { Design, NetlistTemplateInfo, NetlistTemplatePort } from "../api/types";

/** Display order of the categories the catalogue knows; others follow alphabetically. */
const CATEGORY_ORDER = ["logic", "amplifier", "bias", "comparator", "hierarchical"];
const CATEGORY_LABEL: Record<string, string> = {
  logic: "Digital and logic", amplifier: "Amplifiers", bias: "Bias", comparator: "Comparators", hierarchical: "Hierarchical (with subcircuits)",
};

export function categoryLabel(category: string): string {
  return CATEGORY_LABEL[category] ?? category.charAt(0).toUpperCase() + category.slice(1);
}

export type TemplateGroup = { category: string; label: string; templates: NetlistTemplateInfo[] };

/** Templates grouped by category in the display order; the order inside a group is kept. */
export function groupNetlistTemplates(list: NetlistTemplateInfo[]): TemplateGroup[] {
  const by = new Map<string, NetlistTemplateInfo[]>();
  for (const t of list) by.set(t.category, [...(by.get(t.category) ?? []), t]);
  const rank = (c: string) => { const i = CATEGORY_ORDER.indexOf(c); return i < 0 ? CATEGORY_ORDER.length : i; };
  return [...by.keys()]
    .sort((a, b) => rank(a) - rank(b) || a.localeCompare(b))
    .map((category) => ({ category, label: categoryLabel(category), templates: by.get(category) ?? [] }));
}

/** "inp, inn (input) · out (output) · ..." grouped by role. */
export function describePortRoles(ports: NetlistTemplatePort[]): string {
  const by = new Map<string, string[]>();
  for (const p of ports) by.set(p.role, [...(by.get(p.role) ?? []), p.name]);
  return [...by].map(([role, names]) => `${names.join(", ")} (${role})`).join(" · ");
}

/** The warning when a template does not support the design's PDK; null when it does or no PDK is set. */
export function unsupportedPdkNote(t: NetlistTemplateInfo, pdk: string | null | undefined): string | null {
  if (!pdk || t.supported !== false) return null;
  return `The template ${t.name} does not support the PDK ${pdk} (it supports ${t.pdks.join(", ")}). Pick another template or change the design's PDK.`;
}

/** Subcircuits of a netlist other than the design's top: the cells that can be split off as abstract blocks. */
export function splittableSubckts(subckts: string[], top: string | null | undefined): string[] {
  return subckts.filter((s) => s.toLowerCase() !== (top ?? "").toLowerCase());
}

/** The default name of the design a subcircuit is split into. */
export function splitDesignName(design: string, subckt: string): string {
  return `${design}_${subckt}`;
}

/** Abstract blocks of a design that are taken from another design (the result of a split). */
export function designAbstracts(design: Design): { cell: string; from: string }[] {
  return (design.abstracts ?? []).filter((b) => b.from_design).map((b) => ({ cell: b.cell, from: String(b.from_design) }));
}
