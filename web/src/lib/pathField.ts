/** Pure logic of the path field: accept filters, the main file of an upload batch, recent paths. */
import type { JsonSchema } from "../api/types";

export type PathSpec = { kind: "file" | "dir"; accept: string[] };

/** The `x-path` marker of a schema property, or null when the field is a plain string. */
export function pathSpec(schema: JsonSchema | undefined): PathSpec | null {
  const x = schema?.["x-path"];
  if (!x || typeof x !== "object") return null;
  const o = x as Record<string, unknown>;
  const kind = o["kind"] === "dir" ? "dir" : "file";
  const accept = Array.isArray(o["accept"]) ? o["accept"].map((a) => String(a).toLowerCase()) : [];
  return { kind, accept };
}

/** Whether a file name matches the accept list (an empty list accepts everything). */
export function acceptsName(name: string, accept: readonly string[]): boolean {
  if (accept.length === 0) return true;
  const lower = name.toLowerCase();
  return accept.some((a) => lower.endsWith(a.toLowerCase()));
}

/** The file of an upload batch that goes into the field: the first accepted one, else the first. */
export function mainUpload<T extends { name: string }>(files: readonly T[], accept: readonly string[]): T | undefined {
  return files.find((f) => acceptsName(f.name, accept)) ?? files[0];
}

export function joinRel(path: string, name: string): string {
  return path ? `${path}/${name}` : name;
}

export function joinAbs(dir: string, name: string): string {
  return dir.endsWith("/") ? `${dir}${name}` : `${dir}/${name}`;
}

/** Breadcrumb segments of a relative path: [{label, path}] from the root down. */
export function crumbs(rootLabel: string, path: string): { label: string; path: string }[] {
  const out = [{ label: rootLabel, path: "" }];
  let acc = "";
  for (const part of path.split("/").filter(Boolean)) {
    acc = joinRel(acc, part);
    out.push({ label: part, path: acc });
  }
  return out;
}

export function formatSize(n: number | null): string {
  if (n === null) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} kB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

export const RECENT_MAX = 8;
export const recentKey = (field: string): string => `aicdo.recent.${field}`;

/** Recently used paths of a field, newest first. */
export function loadRecent(field: string, storage: Pick<Storage, "getItem"> | null = safeStorage()): string[] {
  try {
    const raw = storage?.getItem(recentKey(field));
    const v: unknown = raw ? JSON.parse(raw) : [];
    return Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
  } catch { return []; }
}

/** The recent list with `path` moved to the front (at most RECENT_MAX entries), also stored. */
export function pushRecent(field: string, path: string, storage: Pick<Storage, "getItem" | "setItem"> | null = safeStorage()): string[] {
  const next = [path, ...loadRecent(field, storage).filter((p) => p !== path)].slice(0, RECENT_MAX);
  try { storage?.setItem(recentKey(field), JSON.stringify(next)); } catch { /* per-session only */ }
  return next;
}

function safeStorage(): Storage | null {
  try { return typeof window !== "undefined" ? window.localStorage : null; } catch { return null; }
}
