/**
 * Options vs constraints of an algorithm's schema (presentation only; the request keeps the schema's own keys).
 *
 * A backend marks a property `x-kind: "constraint"` for what the engine is asked to achieve (as opposed to how it
 * runs); the form keeps those in their own collapsed "Constraints" section, grouped by `x-group`. A constraint that
 * is set per name (a net, a block) carries `x-per: "<collection>"` and `x-field: "<path below the name>"`: the form
 * shows them as a table with one row per name and one column per field. A schema key is the dotted path with `*`
 * for the name: `constraints.nets.*.top_wire.width`.
 */
import type { JsonSchema } from "../api/types";

export const CONSTRAINT_KIND = "constraint";
/** A name (net, block) cannot hold a dot: the key is a dotted path. */
export const NAME_RE = /^[^.\s*]+$/;

type Props = Record<string, Record<string, unknown>>;
const propsOf = (schema: JsonSchema | undefined): Props => (schema?.properties ?? {}) as Props;

export function isConstraint(prop: Record<string, unknown> | undefined): boolean {
  return prop?.["x-kind"] === CONSTRAINT_KIND;
}

export function perScope(prop: Record<string, unknown> | undefined): string | null {
  const v = prop?.["x-per"];
  return typeof v === "string" && v ? v : null;
}

/** The option keys and the constraint keys of a schema, each in schema order. */
export function splitKinds(schema: JsonSchema | undefined): { options: string[]; constraints: string[] } {
  const options: string[] = [];
  const constraints: string[] = [];
  for (const [k, p] of Object.entries(propsOf(schema))) (isConstraint(p) ? constraints : options).push(k);
  return { options, constraints };
}

/** The constraint keys that are plain fields (the per-name ones are in `perTables`). */
export function plainConstraints(schema: JsonSchema | undefined, keys: readonly string[]): string[] {
  const p = propsOf(schema);
  return keys.filter((k) => perScope(p[k]) === null);
}

export type PerColumn = { key: string; field: string; title: string; schema: Record<string, unknown> };
export type PerTable = { scope: string; title: string; columns: PerColumn[] };

/** One table per collection (`nets`, `blocks`), its columns in schema order. */
export function perTables(schema: JsonSchema | undefined, keys: readonly string[]): PerTable[] {
  const p = propsOf(schema);
  const out = new Map<string, PerTable>();
  for (const key of keys) {
    const prop = p[key];
    const scope = perScope(prop);
    if (!prop || scope === null) continue;
    let t = out.get(scope);
    if (!t) { t = { scope, title: `Per ${scope.replace(/_/g, " ")}`, columns: [] }; out.set(scope, t); }
    const field = typeof prop["x-field"] === "string" ? (prop["x-field"] as string) : key;
    t.columns.push({ key, field, title: typeof prop["title"] === "string" ? (prop["title"] as string) : field, schema: prop });
  }
  return [...out.values()];
}

/** The form key of one cell: the column's pattern key with `*` replaced by the name. */
export function cellKey(column: PerColumn, name: string): string {
  return column.key.replace(".*", `.${name}`);
}

/** The names that have a value in any column of the table, in order of first appearance. */
export function rowNames(table: PerTable, value: Record<string, unknown>): string[] {
  const names: string[] = [];
  const seen = new Set<string>();
  for (const col of table.columns) {
    const star = col.key.split(".").indexOf("*");
    const pre = col.key.split(".").slice(0, star).join(".") + ".";
    const post = col.key.split(".").slice(star + 1);
    for (const k of Object.keys(value)) {
      if (!k.startsWith(pre)) continue;
      const parts = k.split(".");
      const name = parts[star];
      if (name === undefined || parts.length !== star + 1 + post.length || parts.slice(star + 1).join(".") !== post.join(".")) continue;
      if (!seen.has(name)) { seen.add(name); names.push(name); }
    }
  }
  return names;
}

/** `value` with one cell set (an empty value removes it). */
export function setCell(value: Record<string, unknown>, column: PerColumn, name: string, v: unknown): Record<string, unknown> {
  const next = { ...value };
  const k = cellKey(column, name);
  if (v === undefined || v === "" || v === null) delete next[k]; else next[k] = v;
  return next;
}

/** `value` without any cell of one row. */
export function removeRow(table: PerTable, value: Record<string, unknown>, name: string): Record<string, unknown> {
  const next = { ...value };
  for (const col of table.columns) delete next[cellKey(col, name)];
  return next;
}

/** How many constraint keys (or per-name cells) carry a value. */
export function constraintsSet(value: Record<string, unknown>, schema: JsonSchema | undefined, keys: readonly string[]): number {
  const p = propsOf(schema);
  const patterns = keys.filter((k) => perScope(p[k]) !== null);
  const plain = keys.filter((k) => perScope(p[k]) === null);
  let n = plain.filter((k) => value[k] !== undefined).length;
  if (patterns.length) {
    const tables = perTables(schema, patterns);
    n += tables.reduce((s, t) => s + rowNames(t, value).reduce((c, name) => c + t.columns.filter((col) => value[cellKey(col, name)] !== undefined).length, 0), 0);
  }
  return n;
}
