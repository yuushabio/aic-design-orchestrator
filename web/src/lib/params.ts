import type { FieldKind } from "./schemaForm";

/**
 * The one parameter-layout rule of every stage, the ops console and algorithm options:
 *  - required fields first, then the optional ones, both in schema order;
 *  - an optional field is "Advanced" (collapsed under one disclosure at the end) when it is
 *    plumbing (output dirs, debug dumps, raw engine control), free-form JSON / a nested object,
 *    or the schema marks it `x-advanced: true`; `x-advanced: false` (or a widget, `x-widget`) keeps it visible.
 */
export const PLUMBING = new Set([
  "out_dir", "options", "dump_problem", "load_solution", "control", "save", "work_dir", "run_dir", "keep_files", "timeout_s", "extra_args",
]);

export type ParamLike = { name: string; required: boolean; kind: FieldKind; schema: Record<string, unknown> };

export function isAdvanced(p: ParamLike): boolean {
  if (p.required) return false;
  const flag = p.schema["x-advanced"];
  if (flag === true) return true;
  if (flag === false) return false;
  if (typeof p.schema["x-widget"] === "string") return false; // a field the schema gives its own editor is meant to be used
  return PLUMBING.has(p.name) || p.kind === "json" || p.kind === "object";
}

/** Split fields into the visible list (required first) and the Advanced list, keeping schema order otherwise. */
export function splitParams<T extends ParamLike>(params: T[]): { basic: T[]; advanced: T[] } {
  const basic = params.filter((p) => !isAdvanced(p));
  const advanced = params.filter((p) => isAdvanced(p));
  return { basic: [...basic.filter((p) => p.required), ...basic.filter((p) => !p.required)], advanced };
}

/** How many of `names` carry a value in `value` (for the "n set" count of a collapsed block). */
export function countSet(value: Record<string, unknown>, names: string[]): number {
  return names.filter((n) => value[n] !== undefined && value[n] !== null && value[n] !== "").length;
}

/** Words kept upper-case when a key is turned into a label (`lvs_drawn_w` -> "LVS drawn W"). */
const ACRONYMS = new Set(["lvs", "drc", "pdk", "gds", "oas", "lef", "def", "cdl", "io", "id", "url", "api", "json", "yaml", "spice", "w", "l", "m", "nf", "ng", "dc", "ac", "rc", "aicl", "bag", "align", "pex", "pvs", "svg", "png", "dbu", "um", "nm"]);

/** A readable label for a request key: words split on `_`/`-`, first word capitalised, acronyms upper-case. */
export function humanize(key: string): string {
  const words = key.split(/[_\-\s]+/).filter(Boolean);
  if (words.length === 0) return key;
  return words
    .map((w, i) => (ACRONYMS.has(w.toLowerCase()) ? w.toUpperCase() : i === 0 ? w.charAt(0).toUpperCase() + w.slice(1) : w.toLowerCase()))
    .join(" ");
}

/** The label of a schema property: its `title` (the backend's wording), else the humanised key. */
export function fieldLabel(name: string, schema: { title?: string } | undefined): string {
  const t = schema?.title?.trim();
  return t && t !== name ? t : humanize(name);
}

/** Default value as shown under a field (strings quoted, objects as JSON), or undefined when there is none. */
export function formatDefault(v: unknown): string | undefined {
  if (v === undefined || v === null) return undefined;
  if (typeof v === "object") return JSON.stringify(v);
  return typeof v === "string" ? (v === "" ? '""' : v) : String(v);
}
