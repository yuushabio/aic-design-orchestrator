/**
 * Pure logic of the schema widgets (`x-widget`), which any backend or plugin may ask for in an options schema:
 *  - `names`: pick names of the netlist (`x-names`: the list, e.g. `devices` or `nets`); a string is one name, an
 *    array several.
 *  - `rows`: a list of records, one column per property of `items` (a pair table, a group editor). A column is a name
 *    picker, several names, a choice (`enum`), a number, text, or an `instance-path` (a subcircuit instance path: the
 *    name pickers of that row then offer the subcircuits' names instead of the top level's).
 * Rules a schema can state: `required`, `minItems` (names), `pattern` (text), `minimum` / `exclusiveMinimum` (number),
 * `x-unique` (a value used by one row only), `x-exclusive` (a name in one row only, per instance path).
 */
import type { JsonSchema } from "../api/types";
import type { NameRow } from "./formContext";

export type WidgetKind = "names" | "rows";

export function widgetOf(schema: JsonSchema | undefined): WidgetKind | null {
  const w = schema?.["x-widget"];
  return w === "names" || w === "rows" ? w : null;
}

export function bindOf(schema: JsonSchema | undefined): string | null {
  const b = schema?.["x-bind"];
  return typeof b === "string" && b ? b : null;
}

export const namesSource = (schema: JsonSchema | undefined): string => (typeof schema?.["x-names"] === "string" ? (schema["x-names"] as string) : "devices");

export type ColumnKind = "name" | "names" | "enum" | "number" | "path" | "text";
export type Column = {
  key: string; title: string; kind: ColumnKind; schema: JsonSchema; required: boolean;
  /** `name` / `names`: the list picked from. */
  source: string;
  /** `enum`: the allowed values, and what each is called. */
  values: unknown[];
};
export type Row = Record<string, unknown>;

const humanize = (k: string) => k.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

/** The columns of a `rows` field, in the order of the item schema's properties. */
export function columnsOf(schema: JsonSchema): Column[] {
  const item = schema.items ?? {};
  const req = new Set(item.required ?? []);
  return Object.entries(item.properties ?? {}).map(([key, s]) => {
    const w = s["x-widget"];
    const kind: ColumnKind = w === "names" ? (s.type === "array" ? "names" : "name")
      : w === "instance-path" ? "path"
      : Array.isArray(s.enum) ? "enum"
      : s.type === "number" || s.type === "integer" ? "number" : "text";
    return { key, title: s.title ?? humanize(key), kind, schema: s, required: req.has(key), source: namesSource(s), values: s.enum ?? [] };
  });
}

/** What a value of a choice is called: the schema's `x-enum-titles`, else the value. */
export function enumTitle(schema: JsonSchema, value: unknown): string {
  const t = schema["x-enum-titles"];
  const hit = t && typeof t === "object" ? (t as Record<string, unknown>)[String(value)] : undefined;
  return typeof hit === "string" ? hit : String(value);
}

/** A new row: the defaults of the schema; names start empty. */
export function emptyRow(cols: readonly Column[]): Row {
  const row: Row = {};
  for (const c of cols) {
    if (c.kind === "names") row[c.key] = [];
    else if (c.schema.default !== undefined) row[c.key] = c.schema.default;
  }
  return row;
}

export const cleanPath = (p: unknown): string => (typeof p === "string" ? p.trim().replace(/^\/+|\/+$/g, "") : "");

/** The instance path of a row (the value of its `instance-path` column), "" for the top level. */
export function rowPath(cols: readonly Column[], row: Row): string {
  const c = cols.find((x) => x.kind === "path");
  return c ? cleanPath(row[c.key]) : "";
}

/**
 * The names a picker of a row offers: the top level's, or (the row names an instance path) those of the subcircuits.
 * Names the row already holds stay listed even when the netlist no longer has them, so they can be removed.
 */
export function candidates(all: readonly NameRow[], topScope: string, path: string, held: readonly string[] = []): string[] {
  const pool = all.filter((r) => (path ? r.scope !== topScope : r.scope === topScope)).map((r) => r.name);
  return [...new Set([...pool, ...held])];
}

const blank = (v: unknown) => v === undefined || v === null || v === "" || (Array.isArray(v) && v.length === 0);

/** Why each row cannot be saved (index -> messages); empty when every row is valid. */
export function rowErrors(cols: readonly Column[], rows: readonly Row[]): Record<number, string[]> {
  const out: Record<number, string[]> = {};
  const add = (i: number, m: string) => { (out[i] ??= []).push(m); };
  const seenUnique = new Map<string, number>();
  const seenName = new Map<string, number>();
  rows.forEach((row, i) => {
    const path = rowPath(cols, row);
    for (const c of cols) {
      const v = row[c.key];
      if (c.kind === "names") {
        const names = [...new Set(Array.isArray(v) ? v.map(String) : [])];
        const min = typeof c.schema["minItems"] === "number" ? (c.schema["minItems"] as number) : c.required ? 1 : 0;
        if (names.length < min) add(i, `${c.title}: select at least ${min}.`);
        if (c.schema["x-exclusive"] === true) {
          for (const n of names) {
            const k = `${c.key}\u0000${path}\u0000${n}`;
            const first = seenName.get(k);
            if (first !== undefined && first !== i) add(i, `${n} is already in row ${first + 1}: it may be in one row only.`);
            else seenName.set(k, i);
          }
        }
        continue;
      }
      if (blank(v)) { if (c.required) add(i, `${c.title} is required.`); continue; }
      if (c.kind === "text" && typeof c.schema["pattern"] === "string" && !new RegExp(c.schema["pattern"] as string).test(String(v))) add(i, `${c.title}: ${String(v)} is not a valid value.`);
      if (c.kind === "number") {
        const n = Number(v);
        const lo = c.schema["exclusiveMinimum"];
        if (!Number.isFinite(n)) add(i, `${c.title} is not a number.`);
        else if (typeof lo === "number" && n <= lo) add(i, `${c.title} must be above ${lo}.`);
        else if (typeof c.schema.minimum === "number" && n < c.schema.minimum) add(i, `${c.title} must be at least ${c.schema.minimum}.`);
        else if (typeof c.schema.maximum === "number" && n > c.schema.maximum) add(i, `${c.title} must be at most ${c.schema.maximum}.`);
      }
      if (c.schema["x-unique"] === true) {
        const k = `${c.key}\u0000${String(v)}`;
        const first = seenUnique.get(k);
        if (first !== undefined) add(i, `${c.title} ${String(v)} is already used by row ${first + 1}.`);
        else seenUnique.set(k, i);
      }
    }
  });
  return out;
}

/**
 * What the selected backend does not take in a row, without making it unsavable: a choice outside the schema's list
 * (a value set for another backend). The backend reports it at run time; the row stays as it is until it is changed.
 */
export function rowNotes(cols: readonly Column[], row: Row): string[] {
  const out: string[] = [];
  for (const c of cols) {
    const v = row[c.key];
    if (c.kind === "enum" && !blank(v) && !c.values.includes(v)) out.push(`${c.title} ${String(v)} is not taken here (allowed: ${c.values.map(String).join(", ")}); it is reported when the stage runs.`);
  }
  return out;
}

/**
 * The rows as they are stored: names without repeats, empty optional values left out. A key the schema has no column
 * for is kept as it is: on a shared record it belongs to another backend (a path this one does not take).
 */
export function cleanRows(cols: readonly Column[], rows: readonly Row[]): Row[] {
  const known = new Set(cols.map((c) => c.key));
  return rows.map((row) => {
    const out: Row = Object.fromEntries(Object.entries(row).filter(([k, v]) => !known.has(k) && !blank(v)));
    for (const c of cols) {
      const v = row[c.key];
      if (c.kind === "names") out[c.key] = [...new Set(Array.isArray(v) ? v.map(String) : [])];
      else if (c.kind === "path") { const p = cleanPath(v); if (p) out[c.key] = p; }
      else if (c.kind === "number") { if (!blank(v)) out[c.key] = Number(v); }
      else if (!blank(v)) out[c.key] = typeof v === "string" ? v.trim() : v;
    }
    return out;
  });
}

export const asRows = (value: unknown): Row[] => (Array.isArray(value) ? value.filter((r): r is Row => Boolean(r) && typeof r === "object" && !Array.isArray(r)) : []);

/** Whether two stored values are the same (used to tell that a save arrived). */
export const sameValue = (a: unknown, b: unknown): boolean => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
