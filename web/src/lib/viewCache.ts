/**
 * Layout-view data (the JSON of the layout view API) cached per source, so returning to a stage (the flow rail remounts
 * the stage page and its viewer) paints at once instead of waiting for a fetch and a parse. A module-level LRU capped by
 * entry count and by an estimate of the shapes' memory.
 *
 * The key names the data: source (design / render job / artifact), cell, shape limit and, for the design's current layout
 * (which changes in place), the design version. A render or an artifact is a finished job's own copy, so its key needs no
 * version; a new job is a new key.
 */
import type { LayoutViewData } from "./layoutView";

export const MAX_ENTRIES = 6;
/** About 50 MB of shapes (8 bytes per coordinate, as the viewer holds them). */
export const MAX_BYTES = 50 * 1024 * 1024;

type Entry = { data: LayoutViewData; bytes: number };
const entries = new Map<string, Entry>(); // insertion order = least recently used first

/** Rough memory of a dump: its coordinates (8 bytes each) plus a flat allowance per label, wire and via. */
export function estimateBytes(d: LayoutViewData): number {
  let n = 0;
  for (const l of d.layers) {
    n += l.boxes.length * 8;
    for (const p of l.polys) n += p.length * 8 + 16;
  }
  n += d.labels.length * 64;
  if (d.nets) {
    for (const w of d.nets.wires) n += w.points.length * 8 + 48;
    n += d.nets.vias.length * 40;
  }
  return n + 1024;
}

export function viewKey(srcKey: string, cell: string | null, maxShapes: number, version: string): string {
  return `${srcKey}|${cell ?? ""}|${maxShapes}|${version}`;
}

export function cacheGet(key: string): LayoutViewData | null {
  const e = entries.get(key);
  if (!e) return null;
  entries.delete(key);
  entries.set(key, e); // most recently used
  return e.data;
}

export function cachePut(key: string, data: LayoutViewData): void {
  entries.delete(key);
  entries.set(key, { data, bytes: estimateBytes(data) });
  let total = 0;
  for (const e of entries.values()) total += e.bytes;
  for (const k of [...entries.keys()]) {
    if (entries.size <= MAX_ENTRIES && total <= MAX_BYTES) break;
    if (entries.size === 1) break; // a single huge dump stays: it is the one on screen
    total -= entries.get(k)!.bytes;
    entries.delete(k);
  }
}

/** Drop every entry of a source (any cell, limit and version). */
export function cacheDropSource(srcKey: string): void {
  for (const k of [...entries.keys()]) if (k.startsWith(`${srcKey}|`)) entries.delete(k);
}

export function cacheClear(): void { entries.clear(); }
export function cacheKeys(): string[] { return [...entries.keys()]; }

/** Cheap identity of a dump, to tell whether a background refresh brought anything new. */
export function dataSignature(d: LayoutViewData): string {
  return `${d.cell}|${d.bbox.join(",")}|${d.shown_shapes}|${d.total_shapes}|${d.layers.map((l) => `${l.key}:${l.count}`).join(",")}|${d.nets ? d.nets.wires.length + "/" + d.nets.vias.length : ""}`;
}
