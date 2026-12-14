/**
 * Schematic edits: what a pointer action on the drawn schematic means for the netlist text. Hit testing of pins,
 * wires, rails, ports and symbols; splitting a net at a wire segment; connecting a pin to a net (merging the nets);
 * adding a device with unconnected terminals. Everything ends in a text edit from netlistEdit.ts, so the netlist stays the
 * source of truth and the device table and text editor follow. Pure functions, no React.
 */
import type { Pin, Placed, PortPlaced, Rect, Schematic, WireSeg } from "./schematic";
import type { NetLabel } from "./schematicLabels";
import { GRID, isBottomName, isTopName } from "./schematic";
import { netKey, type ParsedSpice, type Subckt } from "./spice";
import { isNcNode, ncNode } from "./noconnect";
import { addDevice, editDevice, formatCard, renameNet, uniqueDeviceName, uniqueNetName, type Dialect } from "./netlistEdit";

export type Hit =
  | { kind: "pin"; pin: Pin; dev: Placed | null; port: PortPlaced | null }
  | { kind: "seg"; net: string; index: number }
  | { kind: "rail"; net: string }
  | { kind: "port"; port: PortPlaced }
  | { kind: "dev"; dev: Placed };

export type EditCtx = {
  text: string;
  parsed: ParsedSpice;
  /** Subckt name, "" for the top level. */
  scope: string;
  schematic: Schematic;
  dialect: Dialect;
};

export function scopeSub(parsed: ParsedSpice, scope: string): Subckt | undefined {
  return scope === "" ? parsed.top : parsed.subckts.find((s) => s.name.toLowerCase() === scope.toLowerCase());
}

/** Pins that take wires: every device pin except a bulk that is drawn tied to the source, plus the port pins. */
export function wirePins(s: Schematic): Array<{ pin: Pin; dev: Placed | null; port: PortPlaced | null }> {
  const out: Array<{ pin: Pin; dev: Placed | null; port: PortPlaced | null }> = [];
  for (const d of s.devices) for (const p of d.pins) if (!(d.bulkTied && p.term === "B")) out.push({ pin: p, dev: d, port: null });
  for (const q of s.ports) out.push({ pin: q.pin, dev: null, port: q });
  return out;
}

function segDist(w: WireSeg, x: number, y: number): number {
  const [x1, y1, x2, y2] = w;
  const lx = Math.min(x1, x2), hx = Math.max(x1, x2), ly = Math.min(y1, y2), hy = Math.max(y1, y2);
  const cx = Math.min(hx, Math.max(lx, x)), cy = Math.min(hy, Math.max(ly, y));
  return Math.hypot(x - cx, y - cy);
}

/** What lies under a point: the nearest pin first, then a wire segment, a rail, a port symbol, a device body. */
export function hitTest(s: Schematic, x: number, y: number, tol = 8): Hit | null {
  let best: { d: number; hit: Hit } | null = null;
  for (const e of wirePins(s)) {
    const d = Math.hypot(e.pin.x - x, e.pin.y - y);
    if (d <= tol && (!best || d < best.d)) best = { d, hit: { kind: "pin", pin: e.pin, dev: e.dev, port: e.port } };
  }
  if (best) return best.hit;
  let seg: { d: number; hit: Hit } | null = null;
  for (const [net, segs] of Object.entries(s.wires)) {
    for (let i = 0; i < segs.length; i++) {
      const d = segDist(segs[i]!, x, y);
      if (d <= tol && (!seg || d < seg.d)) seg = { d, hit: { kind: "seg", net, index: i } };
    }
  }
  if (seg) return seg.hit;
  for (const r of s.rails) if (Math.abs(r.y - y) <= tol && x >= r.x1 - tol && x <= r.x2 + tol) return { kind: "rail", net: r.net };
  for (const q of s.ports) if (x >= q.body.x && x <= q.body.x + q.body.w && y >= q.body.y && y <= q.body.y + q.body.h) return { kind: "port", port: q };
  for (const d of s.devices) {
    const b = d.body;
    if (x >= b.x - 6 && x <= b.x + b.w + 6 && y >= b.y - 4 && y <= b.y + b.h + 4) return { kind: "dev", dev: d };
  }
  return null;
}

/** Devices and ports whose body intersects a rectangle (box selection). */
export function inBox(s: Schematic, x0: number, y0: number, x1: number, y1: number): { devs: Placed[]; ports: PortPlaced[] } {
  const lx = Math.min(x0, x1), hx = Math.max(x0, x1), ly = Math.min(y0, y1), hy = Math.max(y0, y1);
  const inter = (b: { x: number; y: number; w: number; h: number }) => b.x < hx && lx < b.x + b.w && b.y < hy && ly < b.y + b.h;
  return { devs: s.devices.filter((d) => inter(d.body)), ports: s.ports.filter((q) => inter(q.body)) };
}

// ---- net split ---------------------------------------------------------------------------------

const EPS = 0.5;
const onSeg = (w: WireSeg, x: number, y: number) => segDist(w, x, y) <= EPS;
const touch = (a: WireSeg, b: WireSeg) => onSeg(b, a[0], a[1]) || onSeg(b, a[2], a[3]) || onSeg(a, b[0], b[1]) || onSeg(a, b[2], b[3]);

class UF {
  private p: number[] = [];
  make(): number { this.p.push(this.p.length); return this.p.length - 1; }
  find(i: number): number { while (this.p[i] !== i) { this.p[i] = this.p[this.p[i]!]!; i = this.p[i]!; } return i; }
  union(a: number, b: number) { this.p[this.find(a)] = this.find(b); }
}

/**
 * The two sides of a net when one wire segment is cut: `detach` are the device pins on the side that loses the net
 * (the side without the rail or the port, else the smaller one); null when cutting the segment splits nothing.
 */
export function splitNet(s: Schematic, net: string, segIndex: number): { detach: Pin[]; keep: Pin[] } | null {
  const segs = s.wires[net] ?? [];
  const cut = segs[segIndex];
  if (!cut) return null;
  const uf = new UF();
  const segNode = segs.map(() => uf.make());
  const rails = s.rails.filter((r) => r.net === net);
  const railNode = rails.map(() => uf.make());
  const pins = wirePins(s).filter((e) => e.pin.net === net);
  const pinNode = pins.map(() => uf.make());
  const live = (i: number) => i !== segIndex;
  for (let i = 0; i < segs.length; i++) {
    if (!live(i)) continue;
    for (let j = i + 1; j < segs.length; j++) if (live(j) && touch(segs[i]!, segs[j]!)) uf.union(segNode[i]!, segNode[j]!);
    rails.forEach((r, k) => {
      const w = segs[i]!;
      const onRail = (x: number, y: number) => Math.abs(y - r.y) <= EPS && x >= r.x1 - EPS && x <= r.x2 + EPS;
      if (onRail(w[0], w[1]) || onRail(w[2], w[3])) uf.union(segNode[i]!, railNode[k]!);
    });
    pins.forEach((e, k) => { if (onSeg(segs[i]!, e.pin.x, e.pin.y)) uf.union(segNode[i]!, pinNode[k]!); });
  }
  // a pin sitting directly on a rail counts as attached to it
  pins.forEach((e, k) => rails.forEach((r, j) => { if (Math.abs(e.pin.y - r.y) <= EPS) uf.union(pinNode[k]!, railNode[j]!); }));
  const sideOf = (x: number, y: number): number | null => {
    for (let i = 0; i < segs.length; i++) if (live(i) && onSeg(segs[i]!, x, y)) return uf.find(segNode[i]!);
    for (let k = 0; k < rails.length; k++) if (Math.abs(y - rails[k]!.y) <= EPS) return uf.find(railNode[k]!);
    for (let k = 0; k < pins.length; k++) if (Math.abs(pins[k]!.pin.x - x) <= EPS && Math.abs(pins[k]!.pin.y - y) <= EPS) return uf.find(pinNode[k]!);
    return null;
  };
  const a = sideOf(cut[0], cut[1]), b = sideOf(cut[2], cut[3]);
  if (a === null || b === null || a === b) return null;
  const side = (root: number) => pins.filter((_, k) => uf.find(pinNode[k]!) === root);
  const A = side(a), B = side(b);
  const hasRail = (root: number) => railNode.some((n) => uf.find(n) === root);
  const score = (root: number, list: typeof pins) => (hasRail(root) ? 1e6 : 0) + list.filter((e) => e.port).length * 1e3 + list.length;
  const [main, other] = score(a, A) >= score(b, B) ? [A, B] : [B, A];
  const detach = other.filter((e) => e.dev).map((e) => e.pin);
  if (detach.length === 0) return null;
  return { detach, keep: main.map((e) => e.pin) };
}

// ---- edits ---------------------------------------------------------------------------------------

function anchoredNets(ctx: EditCtx): Set<string> {
  const out = new Set<string>();
  for (const q of ctx.schematic.ports) out.add(q.net);
  for (const r of ctx.schematic.rails) out.add(r.net);
  for (const p of scopeSub(ctx.parsed, ctx.scope)?.ports ?? []) out.add(netKey(p));
  return out;
}

const netName = (ctx: EditCtx, net: string) => ctx.schematic.netNames[net] ?? net;
const devOfPin = (ctx: EditCtx, pin: Pin): Placed | undefined => ctx.schematic.devices.find((d) => d.id === pin.dev);

export type EditResult = { text: string; note: string };

/**
 * Connect a pin to a net. The nets merge: the one without a port or rail name takes the other's name (two
 * internal nets: the dragged pin's net gives way). With `pinOnly`, or when both nets are ports / rails, only this
 * pin moves to the target net. A port pin dragged onto another port or rail cannot merge (null, with a note).
 */
export function connect(ctx: EditCtx, from: Pin, toNet: string, opts: { pinOnly?: boolean } = {}): EditResult | { text: null; note: string } {
  const a = from.net, b = toNet;
  if (a === b) return { text: null, note: "already on the same net" };
  const anchored = anchoredNets(ctx);
  const nameA = netName(ctx, a), nameB = netName(ctx, b);
  if (isNcNode(b)) {
    // dropped on an unconnected terminal: it joins the dragged pin's net, or both get a fresh net
    const sub = scopeSub(ctx.parsed, ctx.scope);
    const target = ctx.schematic.devices.flatMap((d) => d.pins.map((p) => ({ d, p }))).find((e) => e.p.net === b && e.p.node >= 0);
    if (!sub || !target) return { text: null, note: "unknown pin" };
    const join = isNcNode(a) ? uniqueNetName(sub, "net") : nameA;
    let text = editDevice(ctx.text, ctx.scope, target.d.dev.name, { nodeAt: { [target.p.node]: join } });
    const dev = from.dev === null ? undefined : devOfPin(ctx, from);
    if (isNcNode(a) && dev) text = editDevice(text, ctx.scope, dev.dev.name, { nodeAt: { [from.node]: join } });
    return { text, note: `${target.d.dev.name}.${target.p.term} -> ${join}` };
  }
  if (from.dev === null) {
    if (anchored.has(b)) return { text: null, note: `cannot merge ${nameA} with ${nameB}: both are ports or rails (rename or remove one first)` };
    return { text: renameNet(ctx.text, ctx.scope, nameB, nameA), note: `${nameB} merged into ${nameA}` };
  }
  const dev = devOfPin(ctx, from);
  if (!dev) return { text: null, note: "unknown pin" };
  const pinsOnA = ctx.schematic.nets[a]?.length ?? 0;
  if (opts.pinOnly || pinsOnA <= 1 || (anchored.has(a) && anchored.has(b))) {
    return { text: editDevice(ctx.text, ctx.scope, dev.dev.name, { nodeAt: { [from.node]: nameB } }), note: `${dev.dev.name}.${from.term} -> ${nameB}` };
  }
  if (anchored.has(a)) return { text: renameNet(ctx.text, ctx.scope, nameB, nameA), note: `${nameB} merged into ${nameA}` };
  return { text: renameNet(ctx.text, ctx.scope, nameA, nameB), note: `${nameA} merged into ${nameB}` };
}

/**
 * Disconnect device pins: each one becomes unconnected (its own `__nc_<device>_<terminal>` placeholder, see
 * noconnect.ts), never a shared fresh net, so several pins cut off together do not stay joined. One card edit per
 * device. The note warns about the unconnected terminals like `addedNote`.
 */
export function detachPins(ctx: EditCtx, pins: Pin[]): EditResult | { text: null; note: string } {
  if (!scopeSub(ctx.parsed, ctx.scope) || pins.length === 0) return { text: null, note: "nothing to disconnect" };
  let text = ctx.text;
  const byDev = new Map<string, Record<number, string>>();
  const open: string[] = [];
  for (const p of pins) {
    const dev = devOfPin(ctx, p);
    if (!dev || p.node < 0 || isNcNode(p.net)) continue;
    const m = byDev.get(dev.dev.name) ?? {};
    m[p.node] = ncNode(dev.dev.name, p.term);
    byDev.set(dev.dev.name, m);
    open.push(`${dev.dev.name}.${p.term}`);
  }
  if (open.length === 0) return { text: null, note: "already unconnected" };
  for (const [name, nodeAt] of byDev) text = editDevice(text, ctx.scope, name, { nodeAt });
  return { text, note: disconnectedNote(open) };
}

/** The status note after disconnecting terminals (`Dev.term` each), warning that they are unconnected. */
export function disconnectedNote(open: string[]): string {
  return `${open.join(", ")} disconnected: unconnected (no-connect) - connect ${open.length === 1 ? "it" : "them"} in Nets or by wiring`;
}

/** Cut a wire segment: the device pins on the far side become unconnected (one placeholder each). */
export function disconnectSegment(ctx: EditCtx, net: string, segIndex: number): EditResult | { text: null; note: string } {
  const split = splitNet(ctx.schematic, net, segIndex);
  if (!split) return { text: null, note: "cutting this wire would not split the net (cut a segment that leads to a pin)" };
  return detachPins(ctx, split.detach);
}

export type DeviceSpec = {
  kind: string;
  model: string | null;
  letter: string;
  /** Terminal names in card order (the PDK's, or a subckt's ports). */
  pins: string[];
  params: Record<string, string>;
  value?: string;
};

const PREFIX: Record<string, string> = { nmos: "M", pmos: "M", res: "R", cap: "C", ind: "L", diode: "D", npn: "Q", pnp: "Q" };

/**
 * Add a device with every terminal unconnected (a `__nc_<device>_<terminal>` placeholder, see noconnect.ts): the
 * device creates no net, the user wires it afterwards. A MOS bulk and a resistor / capacitor body go to the nearest
 * rail when the schematic has one (NMOS and bodies to the ground rail, PMOS to the supply). `open` lists the
 * terminals left unconnected.
 */
export function addDeviceCard(ctx: EditCtx, spec: DeviceSpec): { text: string; name: string; open: string[] } {
  const sub = scopeSub(ctx.parsed, ctx.scope);
  if (!sub) throw new Error(`no subckt ${ctx.scope}`);
  const letter = spec.letter.toUpperCase();
  const prefix = letter === "X" ? "X" + (PREFIX[spec.kind] ?? "") : letter;
  const name = uniqueDeviceName(sub, prefix);
  const top = ctx.schematic.topRails[0] ?? sub.ports.find((p) => isTopName(p));
  const bot = ctx.schematic.bottomRails[0] ?? sub.ports.find((p) => isBottomName(p));
  const railName = (n: string | undefined) => (n ? netName(ctx, netKey(n)) : undefined);
  const open: string[] = [];
  const nodes = spec.pins.map((pin) => {
    const isBulk = pin.toUpperCase() === "B" && (spec.kind === "nmos" || spec.kind === "pmos" || spec.kind === "res" || spec.kind === "cap");
    if (isBulk) { const r = railName(spec.kind === "pmos" ? top : bot); if (r) return r; }
    open.push(pin);
    return ncNode(name, pin);
  });
  const card = formatCard({ name, letter, nodes, model: spec.model, value: spec.value, params: spec.params }, ctx.dialect);
  return { text: addDevice(ctx.text, ctx.scope, card), name, open };
}

/** The status note after adding a device, warning about its unconnected terminals. */
export function addedNote(name: string, open: string[]): string {
  return open.length > 0 ? `${name} added unconnected: ${open.join(", ")} - connect them in Nets or by wiring` : `added ${name}`;
}

/** The spec for an instance of a subckt defined in the netlist. */
export function subcktSpec(sub: Subckt): DeviceSpec {
  return { kind: "sub", model: sub.name, letter: "X", pins: [...sub.ports], params: {} };
}

// ---- placement of a new device -------------------------------------------------------------------

/** Footprint (symbol, terminal stubs and text) a new device is given room for, around its anchor column. */
export function footprint(spec: Pick<DeviceSpec, "kind" | "pins">): { w: number; h: number } {
  if (spec.kind === "sub") return { w: 200, h: 80 + 20 * Math.ceil(spec.pins.length / 2) };
  if (spec.kind === "nmos" || spec.kind === "pmos" || spec.kind === "npn" || spec.kind === "pnp") return { w: 200, h: 120 };
  return { w: 160, h: 100 };
}

const inflate = (r: Rect, m: number): Rect => ({ x: r.x - m, y: r.y - m, w: r.w + 2 * m, h: r.h + 2 * m });
const meets = (a: Rect, b: Rect) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

/** Everything drawn that a new symbol must keep clear of: symbols with their text, ports, rails, wires, net labels. */
export function occupied(s: Schematic, labels: NetLabel[] = []): Rect[] {
  const out: Rect[] = [];
  for (const d of s.devices) { out.push(d.body); if (d.labelBox) out.push(d.labelBox); for (const p of d.pins) out.push({ x: p.x - 2, y: p.y - 2, w: 4, h: 4 }); }
  for (const q of s.ports) out.push(q.body);
  for (const r of s.rails) out.push({ x: r.x1, y: r.y - 6, w: r.x2 - r.x1, h: 12 });
  for (const segs of Object.values(s.wires)) for (const [x1, y1, x2, y2] of segs) out.push({ x: Math.min(x1, x2) - 2, y: Math.min(y1, y2) - 2, w: Math.abs(x2 - x1) + 4, h: Math.abs(y2 - y1) + 4 });
  for (const l of labels) { out.push(l.box); if (l.stub) { const [x1, y1, x2, y2] = l.stub; out.push({ x: Math.min(x1, x2) - 2, y: Math.min(y1, y2) - 2, w: Math.abs(x2 - x1) + 4, h: Math.abs(y2 - y1) + 4 }); } }
  return out;
}

/**
 * Where a new device goes: the free spot nearest the view centre `(cx, cy)` (anchor x, symbol top y, both on the
 * grid) whose footprint touches nothing drawn, kept between the supply rails when the drawing has them. Past the
 * right edge of the drawing everything is free, so there is always an answer.
 */
export function freeSpot(s: Schematic, spec: Pick<DeviceSpec, "kind" | "pins">, cx: number, cy: number, labels: NetLabel[] = []): { x: number; y: number } {
  const { w, h } = footprint(spec);
  const obstacles = occupied(s, labels).map((r) => inflate(r, 10));
  const step = 2 * GRID;
  const rail = [...s.rails.map((r) => r.y)];
  const yMin = rail.length > 0 ? Math.min(...rail) + 20 : -Infinity;
  const yMax = rail.length > 1 ? Math.max(...rail) - h - 20 : Infinity;
  const b = s.bounds;
  const snapTo = (v: number) => Math.round(v / step) * step;
  const x0 = snapTo(Math.min(cx, b.x) - w), x1 = snapTo(Math.max(cx, b.x + b.w) + w + 40);
  const yLo = Math.max(yMin, snapTo(Math.min(cy, b.y) - h)), yHi = Math.min(yMax, snapTo(Math.max(cy, b.y + b.h) + h));
  const free = (x: number, y: number) => { const r = { x: x - w / 2, y, w, h }; return obstacles.every((o) => !meets(r, o)); };
  let best: { x: number; y: number; d: number } | null = null;
  for (let x = x0; x <= x1; x += step) {
    for (let y = yLo; y <= yHi; y += step) {
      const d = Math.hypot(x - cx, y + h / 2 - cy);
      if (best && d >= best.d) continue;
      if (free(x, y)) best = { x, y, d };
    }
  }
  if (best) return { x: best.x, y: best.y };
  // no gap between the rails: beside the drawing, level with its middle
  return { x: snapTo(b.x + b.w + w / 2 + 40), y: snapTo(b.y + b.h / 2 - h / 2) };
}

// ---- nets of a scope -----------------------------------------------------------------------------

export type NetTerm = { dev: string; term: string; node: number; pinId: string };
export type NetInfo = { key: string; name: string; port: boolean; rail: boolean; terms: NetTerm[] };

/** Every net of the scope (device terminals, header ports, rails) with the device terminals on it, by key. */
export function scopeNets(ctx: EditCtx): Map<string, NetInfo> {
  const s = ctx.schematic;
  const sub = scopeSub(ctx.parsed, ctx.scope);
  const out = new Map<string, NetInfo>();
  const get = (key: string, name?: string): NetInfo => {
    let n = out.get(key);
    if (!n) { n = { key, name: name ?? s.netNames[key] ?? key, port: false, rail: false, terms: [] }; out.set(key, n); }
    return n;
  };
  for (const d of s.devices) for (const p of d.pins) if (p.node >= 0 && !p.nc) get(p.net).terms.push({ dev: d.dev.name, term: p.term, node: p.node, pinId: p.id });
  for (const q of sub?.ports ?? []) get(netKey(q), q).port = true;
  for (const r of s.rails) get(r.net).rail = true;
  return out;
}
