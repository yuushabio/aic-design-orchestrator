import type { MarkerCategory, MarkerSet, Rect } from "./layoutView";

/** A violation address: the rule (category) and the index of the violation inside it. */
export type DrcRef = { category: string; index: number };

/** The rule's own wording: the server's split `title`, else the raw description. */
export function ruleTitle(c: MarkerCategory): string {
  return c.title || c.description || "";
}

/** Rules matching the filter (name, description, limit), in report order. */
export function filterRules(set: MarkerSet, query: string): MarkerCategory[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length === 0) return set.categories;
  return set.categories.filter((c) => {
    const hay = `${c.name} ${c.description} ${c.limit ?? ""}`.toLowerCase();
    return words.every((w) => hay.includes(w));
  });
}

/** Every listed violation of the given rules, flat, in report order (the order next / previous walks). */
export function flatViolations(rules: MarkerCategory[]): DrcRef[] {
  return rules.flatMap((c) => c.items.map((_, index) => ({ category: c.name, index })));
}

/** The reference `step` away from `cur` (wraps around); with no current one, the first (step > 0) or the last. */
export function stepViolation(list: DrcRef[], cur: DrcRef | null, step: 1 | -1): DrcRef | null {
  if (list.length === 0) return null;
  const at = cur ? list.findIndex((r) => r.category === cur.category && r.index === cur.index) : -1;
  if (at < 0) return step > 0 ? list[0]! : list[list.length - 1]!;
  return list[(at + step + list.length) % list.length]!;
}

/** Position (1-based) of `cur` in `list`, or 0. */
export function violationPosition(list: DrcRef[], cur: DrcRef | null): number {
  return cur ? list.findIndex((r) => r.category === cur.category && r.index === cur.index) + 1 : 0;
}

/** Size of a violation's marker box in um, as "0.12 x 3.4 um" (the measured extent, where the report gives geometry). */
export function violationSize(bbox: Rect): string {
  const f = (v: number) => String(Math.round(v * 1000) / 1000);
  return `${f(bbox[2] - bbox[0])} x ${f(bbox[3] - bbox[1])} um`;
}

/** Total listed violations, and the number of rules that have any. */
export function totals(set: MarkerSet): { violations: number; rules: number } {
  return { violations: set.categories.reduce((n, c) => n + c.count, 0), rules: set.categories.filter((c) => c.count > 0).length };
}
