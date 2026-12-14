import type { ParamLike } from "./params";
import { isAdvanced, splitParams } from "./params";

/**
 * Presentation-only grouping of a schema's top-level fields (the form state and the request keep the schema's own shape).
 *
 * A backend marks a field with `x-group: "<name>"` (or the older `x-section`) to put it in a collapsible group; `x-advanced: true`
 * (or the plumbing rule of lib/params.ts) puts it in the "Advanced" group. Ungrouped fields are the essentials and stay open.
 */
export const ADVANCED_GROUP = "Advanced";
/** More fields than this and the form shows a filter box. */
export const FILTER_MIN = 12;
/** More fields than this (or any group) and the form switches to the compact grid layout. */
export const COMPACT_MIN = 8;

export function groupName(schema: Record<string, unknown>): string | null {
  for (const k of ["x-group", "x-section"]) {
    const v = schema[k];
    if (typeof v === "string" && v.trim()) return v.trim();
  }
  return null;
}

export type ParamGroup<T> = { name: string; items: T[] };
export type ParamLayout<T> = { essential: T[]; groups: ParamGroup<T>[] };

/** Essentials (required first), then the named groups in order of first appearance, "Advanced" last. */
export function layoutParams<T extends ParamLike>(params: T[]): ParamLayout<T> {
  const { basic, advanced } = splitParams(params);
  const essential: T[] = [];
  const named = new Map<string, T[]>();
  const put = (name: string, p: T) => { const l = named.get(name); if (l) l.push(p); else named.set(name, [p]); };
  for (const p of [...basic, ...advanced]) {
    const g = p.required ? null : groupName(p.schema);
    if (g) put(g, p);
    else if (isAdvanced(p)) put(ADVANCED_GROUP, p);
    else essential.push(p);
  }
  const adv = named.get(ADVANCED_GROUP);
  named.delete(ADVANCED_GROUP);
  const groups = [...named].map(([name, items]) => ({ name, items }));
  if (adv) groups.push({ name: ADVANCED_GROUP, items: adv });
  return { essential, groups };
}

/** Fields whose name, title, description or group contain every word of `query` (case-insensitive). */
export function filterParams<T extends ParamLike>(items: T[], query: string): T[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length === 0) return items;
  return items.filter((p) => {
    const s = p.schema;
    const hay = [p.name, s["title"], s["description"], groupName(s)].filter((x) => typeof x === "string").join(" ").toLowerCase();
    return words.every((w) => hay.includes(w));
  });
}

/** The keys of `keys` whose schema property matches the filter (for forms that group by their own rules). */
export function filterKeys(schema: { properties?: Record<string, Record<string, unknown>> } | undefined, keys: readonly string[], query: string): string[] {
  const items = keys.map((name) => ({ name, required: false, kind: "string" as const, schema: schema?.properties?.[name] ?? {} }));
  return filterParams(items, query).map((p) => p.name);
}

/** Layout with the filter applied: groups with no match disappear. */
export function filterLayout<T extends ParamLike>(l: ParamLayout<T>, query: string): ParamLayout<T> {
  if (!query.trim()) return l;
  return {
    essential: filterParams(l.essential, query),
    groups: l.groups.map((g) => ({ ...g, items: filterParams(g.items, query) })).filter((g) => g.items.length > 0),
  };
}

/** A value that differs from the schema default (unset means "default", so it never counts as changed). */
export function isChanged(value: unknown, schema: Record<string, unknown>): boolean {
  if (value === undefined) return false;
  const def = schema["default"];
  if (def === undefined || def === null) return !(Array.isArray(value) && value.length === 0) && value !== "";
  return JSON.stringify(value) !== JSON.stringify(def);
}

export function countChanged(value: Record<string, unknown>, items: ParamLike[]): number {
  return items.filter((p) => isChanged(value[p.name], p.schema)).length;
}
