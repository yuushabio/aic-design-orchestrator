/**
 * The schematic layout sidecar: hand-placed symbol positions per design and subckt, kept beside the netlist
 * (`GET/PUT /designs/{name}/data/schematic_layout`). The netlist stays the source of truth for the circuit; this
 * file only says where the auto-placer's choice was overridden. Devices without an entry are placed automatically.
 * Keys are device / port names as written in the netlist; lookups are case-insensitive like net names.
 */
import { GRID } from "./schematic";

export const LAYOUT_KEY = "schematic_layout";
export const LAYOUT_VERSION = 1;

export type Rotation = 0 | 90 | 180 | 270;

export type DevPos = {
  /** Anchor x (the terminal column, see `Placed.anchor`) and the symbol body's top y, both on the grid. */
  x: number;
  y: number;
  rot?: Rotation;
  /** Transistor / BJT mirror about the vertical axis (gate side); overrides the placer's choice. */
  mirror?: boolean;
  /** Two-terminal symbols: swap the terminals top / bottom. */
  flip?: boolean;
};
export type PortPos = { x: number; y: number; side: "l" | "r" };
export type ScopeLayout = { devices: Record<string, DevPos>; ports: Record<string, PortPos> };
export type SchematicLayout = { version: number; scopes: Record<string, ScopeLayout> };

export const emptyLayout = (): SchematicLayout => ({ version: LAYOUT_VERSION, scopes: {} });
export const emptyScope = (): ScopeLayout => ({ devices: {}, ports: {} });

/** A valid layout from whatever the server (or an older file) holds; anything unusable is dropped. */
export function normalizeLayout(raw: unknown): SchematicLayout {
  const out = emptyLayout();
  if (!raw || typeof raw !== "object") return out;
  const scopes = (raw as { scopes?: unknown }).scopes;
  if (!scopes || typeof scopes !== "object") return out;
  for (const [scope, v] of Object.entries(scopes as Record<string, unknown>)) {
    if (!v || typeof v !== "object") continue;
    const sl = emptyScope();
    const devs = (v as { devices?: unknown }).devices;
    if (devs && typeof devs === "object") {
      for (const [name, p] of Object.entries(devs as Record<string, unknown>)) {
        const q = p as Partial<DevPos> | null;
        if (!q || typeof q.x !== "number" || typeof q.y !== "number" || !Number.isFinite(q.x) || !Number.isFinite(q.y)) continue;
        const d: DevPos = { x: snap(q.x), y: snap(q.y) };
        if (q.rot === 90 || q.rot === 180 || q.rot === 270) d.rot = q.rot;
        if (typeof q.mirror === "boolean") d.mirror = q.mirror;
        if (typeof q.flip === "boolean") d.flip = q.flip;
        sl.devices[name] = d;
      }
    }
    const ports = (v as { ports?: unknown }).ports;
    if (ports && typeof ports === "object") {
      for (const [name, p] of Object.entries(ports as Record<string, unknown>)) {
        const q = p as Partial<PortPos> | null;
        if (!q || typeof q.x !== "number" || typeof q.y !== "number" || (q.side !== "l" && q.side !== "r")) continue;
        sl.ports[name] = { x: snap(q.x), y: snap(q.y), side: q.side };
      }
    }
    out.scopes[scope] = sl;
  }
  return out;
}

export const snap = (v: number): number => Math.round(v / GRID) * GRID;

export function scopeOf(layout: SchematicLayout, scope: string): ScopeLayout {
  return layout.scopes[scope] ?? emptyScope();
}

function findKey(rec: Record<string, unknown>, name: string): string | undefined {
  if (name in rec) return name;
  const k = name.toLowerCase();
  return Object.keys(rec).find((x) => x.toLowerCase() === k);
}

export function devPos(sl: ScopeLayout | undefined, name: string): DevPos | undefined {
  if (!sl) return undefined;
  const k = findKey(sl.devices, name);
  return k === undefined ? undefined : sl.devices[k];
}

export function portPos(sl: ScopeLayout | undefined, name: string): PortPos | undefined {
  if (!sl) return undefined;
  const k = findKey(sl.ports, name);
  return k === undefined ? undefined : sl.ports[k];
}

/** A copy of the layout with `fn` applied to the scope (created when missing); an emptied scope is removed. */
export function updateScope(layout: SchematicLayout, scope: string, fn: (sl: ScopeLayout) => void): SchematicLayout {
  const cur = layout.scopes[scope] ?? emptyScope();
  const sl: ScopeLayout = { devices: { ...cur.devices }, ports: { ...cur.ports } };
  fn(sl);
  const scopes = { ...layout.scopes };
  if (Object.keys(sl.devices).length === 0 && Object.keys(sl.ports).length === 0) delete scopes[scope];
  else scopes[scope] = sl;
  return { version: LAYOUT_VERSION, scopes };
}

export function setDevPos(layout: SchematicLayout, scope: string, name: string, pos: DevPos): SchematicLayout {
  return updateScope(layout, scope, (sl) => {
    const k = findKey(sl.devices, name) ?? name;
    delete sl.devices[k];
    sl.devices[name] = { ...pos, x: snap(pos.x), y: snap(pos.y) };
  });
}

/** Change part of a device's stored position (rotation, mirror, flip); `base` is used when it has none yet. */
export function patchDevPos(layout: SchematicLayout, scope: string, name: string, base: DevPos, patch: Partial<DevPos>): SchematicLayout {
  const cur = devPos(layout.scopes[scope], name) ?? base;
  return setDevPos(layout, scope, name, { ...cur, ...patch });
}

export function setPortPos(layout: SchematicLayout, scope: string, name: string, pos: PortPos): SchematicLayout {
  return updateScope(layout, scope, (sl) => {
    const k = findKey(sl.ports, name) ?? name;
    delete sl.ports[k];
    sl.ports[name] = { ...pos, x: snap(pos.x), y: snap(pos.y) };
  });
}

export function removeDev(layout: SchematicLayout, scope: string, name: string): SchematicLayout {
  return updateScope(layout, scope, (sl) => { const k = findKey(sl.devices, name); if (k !== undefined) delete sl.devices[k]; });
}

export function removePort(layout: SchematicLayout, scope: string, name: string): SchematicLayout {
  return updateScope(layout, scope, (sl) => { const k = findKey(sl.ports, name); if (k !== undefined) delete sl.ports[k]; });
}

export function renameDev(layout: SchematicLayout, scope: string, from: string, to: string): SchematicLayout {
  return updateScope(layout, scope, (sl) => {
    const k = findKey(sl.devices, from);
    if (k === undefined) return;
    const p = sl.devices[k]!;
    delete sl.devices[k];
    sl.devices[to] = p;
  });
}

export function renamePort(layout: SchematicLayout, scope: string, from: string, to: string): SchematicLayout {
  return updateScope(layout, scope, (sl) => {
    const k = findKey(sl.ports, from);
    if (k === undefined) return;
    const p = sl.ports[k]!;
    delete sl.ports[k];
    sl.ports[to] = p;
  });
}

/** Drop every stored position of a scope (back to the auto-placer). */
export function resetScope(layout: SchematicLayout, scope: string): SchematicLayout {
  const scopes = { ...layout.scopes };
  delete scopes[scope];
  return { version: LAYOUT_VERSION, scopes };
}

/** Number of hand-placed symbols in a scope. */
export function placedCount(layout: SchematicLayout, scope: string): number {
  const sl = layout.scopes[scope];
  return sl ? Object.keys(sl.devices).length + Object.keys(sl.ports).length : 0;
}

export const nextRotation = (r: Rotation | undefined, by: 90 | -90 = 90): Rotation => ((((r ?? 0) + by) % 360 + 360) % 360) as Rotation;
