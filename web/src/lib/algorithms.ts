/** Pure logic of the backend algorithm picker (placers / routers of a backend). */
import type { AlgorithmInfo } from "../api/algorithms";
import type { ActionStatus, JsonSchema } from "../api/types";
import { pruneValue } from "./schemaForm";

/** More properties than this are grouped into collapsible sections. */
export const GROUP_THRESHOLD = 8;

export function optionKeys(schema: JsonSchema | undefined): string[] {
  return Object.keys(schema?.properties ?? {});
}

/** The algorithm shown when none is chosen: the available default, else the first available one. */
export function defaultAlgorithm(list: AlgorithmInfo[]): AlgorithmInfo | undefined {
  return list.find((a) => a.default && a.available) ?? list.find((a) => a.available);
}

/** The algorithm a request would use: the named one, or the default. */
export function selectedAlgorithm(list: AlgorithmInfo[], name: unknown): AlgorithmInfo | undefined {
  return (typeof name === "string" && name ? list.find((a) => a.name === name) : undefined) ?? defaultAlgorithm(list);
}

/** Backend whose algorithms to list: the chosen one, else the action's default, else the first usable one. */
export function effectiveBackend(act: Pick<ActionStatus, "default_backend" | "backends">, chosen: string): string {
  return chosen || act.default_backend || act.backends.find((b) => b.ok)?.backend || "";
}

export function optionLabel(a: AlgorithmInfo): string {
  return `${a.label || a.name}${a.default ? " (default)" : ""}${a.available ? "" : " - unavailable"}`;
}

/** Algorithms grouped by origin, (reference, project, then first-seen; an algorithm without a group goes under "Other"). */
export function groupAlgorithms<T extends { group?: string | null }>(items: T[]): { group: string; items: T[] }[] {
  const out: { group: string; items: T[] }[] = [];
  for (const a of items) {
    const g = a.group || "Other";
    const hit = out.find((o) => o.group === g);
    if (hit) hit.items.push(a); else out.push({ group: g, items: [a] });
  }
  const rank = (g: string) => (g.startsWith("Reference") ? 0 : g === "Project plugins" ? 1 : 2);
  return out.sort((x, y) => rank(x.group) - rank(y.group)); // reference first, then project, the rest in first-seen order
}

/** "Reference (AICDO)" -> "reference plugin", "Project plugins" -> "project plugin", "MAGICAL" -> "MAGICAL plugin". */
export function originNoun(group: string | undefined | null): string {
  if (!group) return "plugin";
  if (group.startsWith("Reference")) return "reference plugin";
  if (group.endsWith(" plugins")) return `${group.slice(0, -" plugins".length).toLowerCase()} plugin`;
  return `${group} plugin`;
}

// ---- grouping ---------------------------------------------------------------------------------

export type OptionGroup = { id: string; title: string; keys: string[]; open: boolean };

/** The standard groups, in display order. */
const STANDARD_GROUPS: { id: string; title: string }[] = [
  { id: "general", title: "General" },
  { id: "power", title: "Power rails" },
  { id: "symmetry", title: "Symmetry" },
  { id: "vias", title: "Vias" },
  { id: "metals", title: "Metals" },
  { id: "advanced", title: "Advanced" },
];

/** Editor sections (`x-section`) that hold expert knobs; "Power" and "Symmetry" have their own groups. */
const ADVANCED_SECTIONS = new Set(["spacing", "padding", "hierarchy", "standard cells", "pin access", "trunks"]);

function explicitGroup(s: JsonSchema | undefined): string | null {
  const g = s?.["x-group"] ?? s?.["group"];
  return typeof g === "string" && g ? g : null;
}

function sectionOf(s: JsonSchema | undefined): string {
  const g = s?.["x-section"];
  return typeof g === "string" ? g.trim().toLowerCase() : "";
}

/**
 * The standard group of an option: General / Power rails / Symmetry / Vias / Metals / Advanced.
 * Decided by the option's key and its editor section (`x-section`), first match wins:
 * vias (`via_*`), power (section Power, `power_*`), symmetry (section Symmetry, `*sym*`), metals (the
 * metal budget keys), advanced (rarely changed knobs, expert sections), else general.
 */
export function standardGroup(key: string, schema?: JsonSchema): string {
  const section = sectionOf(schema);
  if (/via/i.test(key)) return "vias";
  if (section === "power" || /^(power|rail|mesh|ring|vdd|vss|gnd)/i.test(key)) return "power";
  if (section === "symmetry" || /(sym|mirror|centroid)/i.test(key)) return "symmetry";
  if (/^(reserve_top_metals|max_metal_index|on_shortfall|wire_width_policy)$|metal/i.test(key)) return "metals";
  if (/^(keep|strict_|overlap_|device_keepout)/i.test(key) || ADVANCED_SECTIONS.has(section)) return "advanced";
  return "general";
}

/**
 * Collapsible sections for a long option list, or null when it is short enough for one flat form.
 * A property's own `x-group` / `group` wins; otherwise `standardGroup` decides. General starts open.
 */
export function groupOptions(schema: JsonSchema | undefined, threshold = GROUP_THRESHOLD): OptionGroup[] | null {
  const keys = optionKeys(schema);
  if (keys.length <= threshold) return null;
  // `x-main` options (the few settings an engine with a long list is mostly run with) form the open first group; the others
  // fold away
  const main: OptionGroup = { id: "main", title: "Main", keys: [], open: true };
  const hasMain = keys.some((k) => schema?.properties?.[k]?.["x-main"] === true);
  const standard = new Map<string, OptionGroup>(STANDARD_GROUPS.map((g) => [g.id, { ...g, keys: [], open: g.id === "general" && !hasMain }]));
  const custom = new Map<string, OptionGroup>();
  for (const k of keys) {
    const prop = schema?.properties?.[k];
    const own = explicitGroup(prop);
    if (prop?.["x-main"] === true) {
      main.keys.push(k);
    } else if (own) {
      const id = `g:${own}`;
      let g = custom.get(id);
      if (!g) { g = { id, title: own, keys: [], open: false }; custom.set(id, g); }
      g.keys.push(k);
    } else {
      standard.get(standardGroup(k, prop))!.keys.push(k);
    }
  }
  return [main, ...standard.values(), ...custom.values()].filter((g) => g.keys.length > 0);
}

/** The schema restricted to some properties (definitions stay for $refs). */
export function pickProperties(schema: JsonSchema, keys: readonly string[]): JsonSchema {
  const props = schema.properties ?? {};
  const out: JsonSchema = { ...schema, properties: Object.fromEntries(keys.filter((k) => k in props).map((k) => [k, props[k]!])) };
  if (schema.required) out.required = schema.required.filter((r) => keys.includes(r));
  return out;
}

/** Replace the values of `keys` in `whole` by those of `part` (keys missing from `part` are removed). */
export function mergeGroup(whole: Record<string, unknown>, keys: readonly string[], part: Record<string, unknown>): Record<string, unknown> {
  const next = { ...whole };
  for (const k of keys) delete next[k];
  return { ...next, ...part };
}

/** How many options of a group differ from unset (shown in the section header). */
export function setCount(value: Record<string, unknown>, keys: readonly string[]): number {
  return keys.filter((k) => value[k] !== undefined).length;
}

// ---- request mapping ----------------------------------------------------------------------------

/** Request params after choosing an algorithm: `placer`/`router` is set, its options reset. */
export function chooseAlgorithm(params: Record<string, unknown>, field: string, name: string): Record<string, unknown> {
  const next = { ...params };
  if (name) next[field] = name; else delete next[field];
  delete next["options"];
  return next;
}

/** Whether the backend's algorithm options travel as `<field>.<key>` request options: its catalogue says so with `x-prefixed` in the options schema (other backends take plain keys). */
export function prefixedOptions(algorithms: readonly AlgorithmInfo[]): boolean {
  return algorithms.some((a) => a.options_schema?.["x-prefixed"] === true);
}

/** Form values -> request options: `{power_mode: "rail"}` becomes `{"router.power_mode": "rail"}`. */
export function toRequestOptions(field: string, options: Record<string, unknown>, prefixed: boolean): Record<string, unknown> {
  return prefixed ? Object.fromEntries(Object.entries(options).map(([k, v]) => [`${field}.${k}`, v])) : options;
}

/** Request options -> form values (keys of other prefixes are ignored). */
export function fromRequestOptions(field: string, options: Record<string, unknown>, prefixed: boolean): Record<string, unknown> {
  if (!prefixed) return options;
  const pre = `${field}.`;
  return Object.fromEntries(Object.entries(options).filter(([k]) => k.startsWith(pre)).map(([k, v]) => [k.slice(pre.length), v]));
}

/** Request params after editing the options of the chosen algorithm (empty options are dropped). */
export function setAlgorithmOptions(params: Record<string, unknown>, options: Record<string, unknown>, field = "router", prefixed = false): Record<string, unknown> {
  const next = { ...params };
  const pruned = pruneValue(options) as Record<string, unknown> | undefined;
  if (pruned && Object.keys(pruned).length) next["options"] = toRequestOptions(field, options, prefixed); else delete next["options"];
  return next;
}

/** The form values of the options in the request params. */
export function currentOptions(params: Record<string, unknown>, field = "router", prefixed = false): Record<string, unknown> {
  const o = params["options"];
  return fromRequestOptions(field, o && typeof o === "object" ? (o as Record<string, unknown>) : {}, prefixed);
}

// ---- cell generators (kind=cell) -----------------------------------------------------------------

/** Fixed request options an algorithm needs (BAG: the spec file of its template), from `x-request`. */
export function fixedOptions(a: AlgorithmInfo | undefined): Record<string, unknown> {
  const x = a?.options_schema["x-request"];
  return x && typeof x === "object" ? (x as Record<string, unknown>) : {};
}

/** Whether a cell generator (a mode) also needs a template: its `x-needs-template` flag (BAG "one cell per row" draws the rows of the template picked next to it). */
export function needsTemplate(a: AlgorithmInfo | undefined): boolean {
  return a?.options_schema["x-needs-template"] === true;
}

/** The cell generator the request options name: the one whose fixed options match, else the default. */
export function selectedCell(list: AlgorithmInfo[], params: Record<string, unknown>): AlgorithmInfo | undefined {
  const o = currentOptions(params, "cell", false);
  return list.find((a) => { const f = Object.entries(fixedOptions(a)); return f.length > 0 && f.every(([k, v]) => o[k] === v); }) ?? defaultAlgorithm(list);
}

/** Choose a cell generator: its fixed options replace the options. */
export function chooseCell(params: Record<string, unknown>, a: AlgorithmInfo | undefined): Record<string, unknown> {
  const next = { ...params };
  const fixed = fixedOptions(a);
  if (Object.keys(fixed).length) next["options"] = fixed; else delete next["options"];
  return next;
}

/**
 * The request params with the fixed options of the cell generator the picker shows. The picker displays the
 * default generator before the user touches the select, so without this a run would carry none of its fixed
 * options (BAG: no template, magical's mock generator: no pdk). Options already set are kept.
 */
export function cellRequestParams(params: Record<string, unknown>, list: AlgorithmInfo[]): Record<string, unknown> {
  const fixed = fixedOptions(selectedCell(list, params));
  if (!Object.keys(fixed).length) return params;
  const o = currentOptions(params, "cell", false);
  if (Object.entries(fixed).every(([k, v]) => o[k] === v)) return params;
  return { ...params, options: { ...o, ...fixed } };
}

/** Why a run with the cell generator the picker shows cannot start (none is available), or null when it can. */
export function cellGeneratorBlocker(list: AlgorithmInfo[], params: Record<string, unknown>): string | null {
  if (list.length === 0) return null;
  const alg = selectedCell(list, params);
  if (!alg) return `no usable cell generator: ${list.map((a) => `${a.label || a.name}: ${a.reason || "unavailable"}`).join("; ")}`;
  if (!alg.available) return `${alg.label || alg.name} is unavailable: ${alg.reason || "no reason given"}`;
  return null;
}

// ---- options that belong to the selected backend ---------------------------------------------------

/** `params` with `options` cut to the keys the schema declares (a key of another backend's schema is dropped; no options left: none). */
export function onlyOptionsIn(params: Record<string, unknown>, schema: { properties?: unknown } | undefined | null, extra: readonly string[] = []): Record<string, unknown> {
  const o = params["options"];
  if (!o || typeof o !== "object") return params;
  const own = new Set([...Object.keys((schema?.properties ?? {}) as object), ...extra]);
  const kept = Object.fromEntries(Object.entries(o as Record<string, unknown>).filter(([k]) => own.has(k)));
  if (Object.keys(kept).length === Object.keys(o as object).length) return params;
  const next = { ...params };
  if (Object.keys(kept).length > 0) next["options"] = kept; else delete next["options"];
  return next;
}

/** The same for a backend's list of cell generators: the keys of every one of them (and the fixed options of a mode) are its own. */
export function onlyOptionsOf(params: Record<string, unknown>, list: readonly AlgorithmInfo[]): Record<string, unknown> {
  if (list.length === 0 || prefixedOptions(list)) return params;
  const props = Object.assign({}, ...list.map((a) => a.options_schema?.properties ?? {}));
  return onlyOptionsIn(params, { properties: props }, list.flatMap((a) => Object.keys(fixedOptions(a))));
}
