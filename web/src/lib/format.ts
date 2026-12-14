/** Small value formatters shared by the results block and the data panel. */

export function formatSize(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

/** A metric / property value as short text: numbers rounded to 4 decimals, objects as JSON. */
export function fmtValue(v: unknown): string {
  if (typeof v === "number") return Number.isInteger(v) ? String(v) : String(Math.round(v * 1e4) / 1e4);
  if (v === null || v === undefined) return "-";
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}

/** Result fields that are plain scalars (everything but the nested metrics / messages), as name / value pairs. */
export function scalarFields(obj: Record<string, unknown> | null | undefined, skip: readonly string[] = []): Array<[string, unknown]> {
  if (!obj) return [];
  return Object.entries(obj).filter(([k, v]) => !skip.includes(k) && (v === null || ["string", "number", "boolean"].includes(typeof v)));
}
