/**
 * Schematic placement for the netlist viewer: rail detection, row assignment (distance from the supply
 * rails through the drain-source path), symmetric pair detection, column placement and device geometry.
 * Wire routing lives in schematicRoute.ts. Everything here is deterministic and free of React.
 */
import { classify, hasBodyPin, netKey, unwrap, type DevType, type ParsedSpice, type PortDir, type SpiceDevice, type Subckt } from "./spice";
import { routeAll, type RouteInput } from "./schematicRoute";
import { isNcNode } from "./noconnect";
import type { DevPos, PortPos, Rotation, ScopeLayout } from "./schematicLayout";

export const GRID = 10;
/** `net<digits>` nets (older editor versions made these when disconnecting a pin; now it gives a no-connect placeholder): open terminals, not ports. A new device gets no net: see noconnect.ts. */
const EDITOR_OPEN_NET = /^net\d+$/i;
export type Dir = "u" | "d" | "l" | "r";

export type Pin = {
  id: string;
  dev: string | null;
  term: string;
  net: string;
  x: number;
  y: number;
  dir: Dir;
  routed: boolean;
  flag: boolean;
  /** An unconnected terminal (`__nc_` placeholder node, see noconnect.ts): drawn open with a no-connect mark, never a net. */
  nc?: boolean;
  /** Index of the net in the device's netlist card (after seeing through wrapper subckts); -1 for a port pin. */
  node: number;
};
export type Rect = { x: number; y: number; w: number; h: number };

export type Placed = {
  id: string;
  dev: SpiceDevice;
  type: DevType;
  /** Symbol body (pins sit on its border). */
  body: Rect;
  /** Text label rectangle (may be empty for boxes with inside labels). */
  labelBox: Rect | null;
  mirror: boolean;
  /** 2-terminal / bjt vertical flip. */
  flip: boolean;
  /** Rotation of the symbol about its body centre (stored layout only; 0 for auto-placed devices). */
  rot: Rotation;
  /** True when the position comes from the layout sidecar rather than the auto-placer. */
  pinned: boolean;
  pins: Pin[];
  label: { x: number; y: number; anchor: "start" | "end" | "middle"; lines: string[] };
  /** Sub/box devices: pin captions per pin id. */
  boxPins?: Array<{ pin: Pin; text: string; side: Dir }>;
  bulkTied: boolean;
  row: number;
  pair: string | null;
  anchor: number;
};

export type PortPlaced = {
  name: string;
  net: string;
  side: "l" | "r";
  body: Rect;
  pin: Pin;
  /** Input, output or bidirectional (see portDirections). */
  dir: PortDir;
  /** True when the direction was inferred from the connections rather than declared in the netlist. */
  inferred: boolean;
  /** True when the position comes from the layout sidecar. */
  pinned: boolean;
};
export type PortDirInfo = { dir: PortDir; inferred: boolean };
export type RailInfo = { net: string; side: "top" | "bottom"; y: number; x1: number; x2: number };
export type WireSeg = [number, number, number, number];

export type Schematic = {
  title: string;
  devices: Placed[];
  ports: PortPlaced[];
  rails: RailInfo[];
  wires: Record<string, WireSeg[]>;
  dots: Array<{ net: string; x: number; y: number }>;
  flags: Array<{ net: string; x: number; y: number; dir: Dir }>;
  netNames: Record<string, string>;
  nets: Record<string, string[]>;
  topRails: string[];
  bottomRails: string[];
  pairs: Array<{ a: string; b: string; kind: "mirror" | "diff" }>;
  rows: string[][];
  bounds: Rect;
  notes: string[];
};

const TOP_RE = /^(vdd|vcc|avdd|dvdd|vddd|vdda|vpwr|vpos|avcc|vccd|vccq|vddio|vdde|vdd\d+[a-z]*|vcc\d+[a-z]*|vdd_.*|vcc_.*)$/;
const BOT_RE = /^(0|vss|gnd|agnd|dgnd|vssa|gnda|vssd|gndd|avss|dvss|vgnd|vneg|vee|vssq|vssio|vss\d+[a-z]*|gnd\d+[a-z]*|gnd_.*|vss_.*)$/;
const baseName = (n: string) => n.toLowerCase().replace(/!$/, "");
export const isTopName = (n: string) => TOP_RE.test(baseName(n));
export const isBottomName = (n: string) => BOT_RE.test(baseName(n));

type Term = { term: string; net: string; chan: boolean; /** index into the (unwrapped) device's nodes */ idx: number };
type Node = {
  d: SpiceDevice;
  id: string;
  type: DevType;
  i: number;
  terms: Term[];
  group: "top" | "mid" | "bot";
  level: number;
  bridge: boolean;
  textW: number;
  lines: string[];
  specKey: string;
};

const short = (s: string, n = 18) => (s.length > n ? s.slice(0, n - 1) + "…" : s);

function paramText(p: Record<string, string>, keys: string[]): string {
  return keys.filter((k) => p[k] !== undefined).map((k) => `${k}=${p[k]}`).join(" ");
}

function makeLines(d: SpiceDevice, type: DevType, bulkNote: string): string[] {
  const p = d.params;
  const name = short(d.name, 14);
  if (type === "nmos" || type === "pmos") {
    const lines = [name];
    if (p["w"] !== undefined && p["l"] !== undefined) lines.push(short(`${p["w"]}/${p["l"]}`));
    else if (p["w"] !== undefined) lines.push(short(`w=${p["w"]}`));
    const extra = paramText(p, ["nf", "ng", "nfin", "m", "mult"]);
    if (extra) lines.push(short(extra));
    if (lines.length === 1 && d.model) lines.push(short(d.model));
    if (bulkNote) lines.push(bulkNote);
    return lines;
  }
  if (type === "sub" || type === "box") return [name, short(d.model ?? d.letter, 16)];
  if (d.letter === "X") { // a PDK primitive called as a subckt: model name, then its size
    const size = p["w"] !== undefined && p["l"] !== undefined ? `${p["w"]}/${p["l"]}` : paramText(p, ["r", "c", "l", "w", "m"]);
    return [name, short(d.model ?? ""), short(size)].filter((s) => s !== "");
  }
  let v = d.value ?? "";
  if (!v) v = paramText(p, ["r", "c", "l", "dc", "w", "m"]) || (d.model ?? "");
  return [name, short(v)].filter((s) => s !== "");
}

function specOf(d: SpiceDevice, type: DevType): string {
  const ps = Object.keys(d.params).sort().map((k) => `${k}=${d.params[k]!.toLowerCase()}`).join(",");
  return `${type}|${(d.model ?? "").toLowerCase()}|${(d.value ?? "").toLowerCase()}|${ps}`;
}

function termsOf(d: SpiceDevice, type: DevType, portNames: string[] | null, models: Record<string, string> = {}): Term[] | null {
  const n = d.nodes.map(netKey);
  const T = (term: string, i: number, chan: boolean): Term => ({ term, net: n[i]!, chan, idx: i });
  if (type === "nmos" || type === "pmos") {
    if (n.length < 3) return null;
    return [T("D", 0, true), T("G", 1, false), T("S", 2, true), T("B", n[3] !== undefined ? 3 : 2, false)];
  }
  if (type === "npn" || type === "pnp") return n.length < 3 ? null : [T("C", 0, true), T("B", 1, false), T("E", 2, true)];
  if (type === "res" || type === "cap" || type === "ind" || type === "vsrc" || type === "isrc" || type === "diode") {
    if (n.length < 2) return null;
    const names = type === "diode" ? ["A", "K"] : type === "vsrc" || type === "isrc" ? ["+", "-"] : ["1", "2"];
    const terms = [T(names[0]!, 0, true), T(names[1]!, 1, true)];
    // PDK resistors / capacitors with a substrate (body) terminal: a third pin, like the MOS bulk
    if ((type === "res" || type === "cap") && n[2] !== undefined && hasBodyPin(d, models)) terms.push(T("B", 2, false));
    return terms;
  }
  if (n.length === 0) return null;
  return n.map((_, i) => T(portNames?.[i] ?? `p${i + 1}`, i, true));
}

export function emptySchematic(title: string, note: string): Schematic {
  return {
    title, devices: [], ports: [], rails: [], wires: {}, dots: [], flags: [], netNames: {}, nets: {}, topRails: [], bottomRails: [],
    pairs: [], rows: [], bounds: { x: 0, y: 0, w: 200, h: 100 }, notes: [note],
  };
}

type Unit = { devs: Node[]; kind: "mirror" | "diff" | null };
type Row = { seq: Unit[]; pairIdx: number; group: Node["group"]; level: number };

export type BuildOptions = {
  route?: boolean;
  /** Hand-placed positions of this scope (see schematicLayout.ts); devices without one are placed automatically. */
  layout?: ScopeLayout;
};

const findKeyCI = <T,>(rec: Record<string, T>, name: string): T | undefined => {
  if (name in rec) return rec[name];
  const k = name.toLowerCase();
  const hit = Object.keys(rec).find((x) => x.toLowerCase() === k);
  return hit === undefined ? undefined : rec[hit];
};

/** Rotate a pin direction clockwise by `rot`. */
export function rotateDir(dir: Dir, rot: Rotation): Dir {
  const order: Dir[] = ["u", "r", "d", "l"];
  return order[(order.indexOf(dir) + rot / 90) % 4]!;
}

/** Rotate a point clockwise about (cx, cy) by `rot`. */
export function rotatePoint(x: number, y: number, cx: number, cy: number, rot: Rotation): [number, number] {
  const dx = x - cx, dy = y - cy;
  switch (rot) {
    case 90: return [cx - dy, cy + dx];
    case 180: return [cx - dx, cy - dy];
    case 270: return [cx + dy, cy - dx];
    default: return [x, y];
  }
}

/** The unrotated symbol rectangle of a placed device (what the symbol path is drawn in before `rot` is applied). */
export function symbolFrame(p: Pick<Placed, "body" | "rot">): Rect {
  const b = p.body;
  if (p.rot === 90 || p.rot === 270) return { x: b.x + b.w / 2 - b.h / 2, y: b.y + b.h / 2 - b.w / 2, w: b.h, h: b.w };
  return b;
}

export function buildSchematic(parsed: ParsedSpice, subName: string, opts: BuildOptions = {}): Schematic {
  const sub: Subckt | undefined = subName === "" ? parsed.top : parsed.subckts.find((s) => s.name === subName);
  const title = subName === "" ? "(top level)" : subName;
  if (!sub || sub.devices.length === 0) return emptySchematic(title, "No devices in this scope.");
  const notes: string[] = [];
  const layoutDevs = opts.layout?.devices ?? {};
  const layoutPorts = opts.layout?.ports ?? {};
  const storedDev = (name: string): DevPos | undefined => findKeyCI(layoutDevs, name);
  const storedPort = (name: string): PortPos | undefined => findKeyCI(layoutPorts, name);

  // ---- nodes ---------------------------------------------------------------------------------
  const nodes: Node[] = [];
  const netNames: Record<string, string> = {};
  const seen = new Set<string>();
  for (const raw of sub.devices) {
    const d = unwrap(raw, parsed); // a one-device wrapper chain is drawn as its primitive
    const type = classify(d, parsed);
    const def = type === "sub" && d.model ? parsed.subckts.find((s) => s.name.toLowerCase() === d.model!.toLowerCase()) : undefined;
    const terms = termsOf(d, type, def?.ports ?? null, parsed.models);
    if (!terms) { notes.push(`skipped ${d.name}: too few nodes`); continue; }
    let id = d.name;
    while (seen.has(id.toLowerCase())) id += "'";
    seen.add(id.toLowerCase());
    d.nodes.forEach((n) => { if (!(netKey(n) in netNames)) netNames[netKey(n)] = n; });
    const bulkDiff = (type === "nmos" || type === "pmos") && terms[3]!.net !== terms[2]!.net;
    const lines = makeLines(d, type, bulkDiff ? `B=${short(d.nodes[3] ?? "", 12)}` : "");
    nodes.push({
      d, id, type, i: nodes.length, terms, group: "mid", level: 1, bridge: false,
      textW: Math.max(...lines.map((l) => l.length)) * 6 + 2, lines, specKey: specOf(d, type),
    });
  }
  for (const p of sub.ports) if (!(netKey(p) in netNames)) netNames[netKey(p)] = p;
  const isMos = (n: Node) => n.type === "nmos" || n.type === "pmos";

  // ---- rails ---------------------------------------------------------------------------------
  const allNets = new Set<string>();
  for (const n of nodes) for (const t of n.terms) allNets.add(t.net);
  const sorted = [...allNets].sort();
  let topRails = sorted.filter((n) => TOP_RE.test(baseName(n)));
  let botRails = sorted.filter((n) => BOT_RE.test(baseName(n)));
  const count = (pred: (n: Node) => boolean, term: string[]) => {
    const c = new Map<string, number>();
    for (const n of nodes) if (pred(n)) for (const t of n.terms) if (term.includes(t.term)) c.set(t.net, (c.get(t.net) ?? 0) + 1);
    return [...c.entries()].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1));
  };
  if (topRails.length === 0) {
    const c = count((n) => n.type === "pmos", ["S", "B"]).filter(([net]) => !botRails.includes(net));
    if (c.length > 0 && c[0]![1] >= 2) topRails = [c[0]![0]];
  }
  if (botRails.length === 0) {
    const c = count((n) => n.type === "nmos", ["S", "B"]).filter(([net]) => !topRails.includes(net));
    if (c.length > 0 && c[0]![1] >= 2) botRails = [c[0]![0]];
  }
  topRails = topRails.filter((n) => !botRails.includes(n));
  const railSide = new Map<string, "top" | "bottom">();
  topRails.forEach((n) => railSide.set(n, "top"));
  botRails.forEach((n) => railSide.set(n, "bottom"));
  const isRail = (n: string) => railSide.has(n);

  // ---- channel graph distances ---------------------------------------------------------------
  const netDevs = new Map<string, Node[]>();
  for (const n of nodes) for (const t of n.terms) if (t.chan && !isRail(t.net)) {
    const l = netDevs.get(t.net) ?? [];
    if (!l.includes(n)) l.push(n);
    netDevs.set(t.net, l);
  }
  const dist = (side: "top" | "bottom"): number[] => {
    const dd = nodes.map(() => Infinity);
    const q: Node[] = [];
    for (const n of nodes) if (n.terms.some((t) => t.chan && railSide.get(t.net) === side)) { dd[n.i] = 1; q.push(n); }
    for (let h = 0; h < q.length; h++) {
      const u = q[h]!;
      for (const t of u.terms) {
        if (!t.chan || isRail(t.net)) continue;
        for (const v of netDevs.get(t.net) ?? []) if (dd[v.i] === Infinity) { dd[v.i] = dd[u.i]! + 1; q.push(v); }
      }
    }
    return dd;
  };
  const dTop = dist("top"), dBot = dist("bottom");
  for (const n of nodes) {
    const a = dTop[n.i]!, b = dBot[n.i]!;
    const two = !isMos(n) && n.terms.length === 2 && n.type !== "sub" && n.type !== "box";
    if (two && n.terms.every((t) => isRail(t.net)) && n.terms[0]!.net !== n.terms[1]!.net) { n.bridge = true; continue; }
    if (n.type === "pmos") { n.group = "top"; n.level = Number.isFinite(a) ? a : 50; }
    else if (n.type === "nmos") { n.group = "bot"; n.level = Number.isFinite(b) ? b : 50; }
    else if (a < b) { n.group = "top"; n.level = a; }
    else if (b < a) { n.group = "bot"; n.level = b; }
    else { n.group = "mid"; n.level = Number.isFinite(a) ? a : 50; }
  }

  // ---- symmetric pairs -----------------------------------------------------------------------
  const lineOf = (n: Node) => n.d.line * 1000 + n.i;
  const gateNet = (n: Node) => (isMos(n) ? n.terms[1]!.net : null);
  const sharedScore = (a: Node, b: Node): { score: number; kind: "mirror" | "diff" } => {
    let score = 0;
    const ga = gateNet(a), gb = gateNet(b);
    const gateShared = ga !== null && ga === gb && !isRail(ga);
    if (gateShared) score += 3;
    let chanShared = false, railShared = false;
    for (const ta of a.terms) for (const tb of b.terms) if (ta.chan && tb.chan && ta.net === tb.net) {
      if (isRail(ta.net)) railShared = true; else chanShared = true;
    }
    if (chanShared) score += 3;
    if (gateShared && chanShared) score += 1;
    if (railShared) score += 1;
    return { score, kind: gateShared ? "mirror" : "diff" };
  };
  const groups = new Map<string, Node[]>();
  const loose = nodes.filter((n) => !n.bridge);
  for (const n of loose) {
    const k = `${n.group}/${n.level}`;
    groups.set(k, [...(groups.get(k) ?? []), n]);
  }
  const keyOrder = [...groups.keys()];
  const rowsMeta: Array<{ group: Node["group"]; level: number; units: Unit[] }> = [];
  const pairList: Schematic["pairs"] = [];
  for (const key of keyOrder) {
    const members = groups.get(key)!.sort((a, b) => lineOf(a) - lineOf(b));
    const used = new Set<Node>();
    const cands: Array<{ a: Node; b: Node; score: number; kind: "mirror" | "diff" }> = [];
    for (let i = 0; i < members.length; i++) for (let j = i + 1; j < members.length; j++) {
      const a = members[i]!, b = members[j]!;
      if (a.specKey !== b.specKey || a.type === "sub" || a.type === "box") continue;
      const s = sharedScore(a, b);
      const need = members.length === 2 ? 1 : 2;
      if (s.score >= need) cands.push({ a, b, ...s });
    }
    cands.sort((x, y) => y.score - x.score || lineOf(x.a) - lineOf(y.a) || lineOf(x.b) - lineOf(y.b));
    const units: Unit[] = [];
    for (const c of cands) {
      if (used.has(c.a) || used.has(c.b)) continue;
      used.add(c.a); used.add(c.b);
      const diode = (n: Node) => isMos(n) && n.terms.some((t) => t.chan && t.net === n.terms[1]!.net);
      let [l, r] = [c.a, c.b];
      if (c.kind === "mirror" && diode(c.b) && !diode(c.a)) [l, r] = [c.b, c.a];
      units.push({ devs: [l, r], kind: c.kind });
    }
    for (const m of members) if (!used.has(m)) units.push({ devs: [m], kind: null });
    units.sort((x, y) => lineOf(x.devs[0]!) - lineOf(y.devs[0]!));
    const [g, lv] = key.split("/") as [Node["group"], string];
    rowsMeta.push({ group: g, level: Number(lv), units });
  }
  // order: top (level asc), mid, bottom (level desc); wide rows are split into several
  const rank = (g: Node["group"]) => (g === "top" ? 0 : g === "mid" ? 1 : 2);
  rowsMeta.sort((a, b) => rank(a.group) - rank(b.group) || (a.group === "bot" ? b.level - a.level : a.level - b.level));
  const MAX_DEVS = 8;
  const rows: Row[] = [];
  for (const rm of rowsMeta) {
    let chunk: Unit[] = [], count = 0, hasPair = false;
    const flush = () => { if (chunk.length > 0) rows.push({ seq: chunk, pairIdx: -1, group: rm.group, level: rm.level }); chunk = []; count = 0; hasPair = false; };
    for (const u of rm.units) {
      // a row keeps at most one pair as its centre unit; further pairs are split into singles
      const parts: Unit[] = u.devs.length === 2 && hasPair ? u.devs.map((dv) => ({ devs: [dv], kind: null })) : [u];
      for (const q of parts) {
        if (count + q.devs.length > MAX_DEVS) flush();
        chunk.push(q); count += q.devs.length;
        if (q.devs.length === 2) hasPair = true;
      }
    }
    flush();
  }
  for (const r of rows) {
    const keep = r.seq.find((u) => u.devs.length === 2) ?? null;
    if (keep) {
      // the centre pair sits in the middle, remaining singles alternate around it
      const singles = r.seq.filter((u) => u !== keep);
      const left: Unit[] = [], right: Unit[] = [];
      singles.forEach((u, k) => (k % 2 === 0 ? right : left).push(u));
      r.seq = [...left, keep, ...right];
      r.pairIdx = left.length;
    }
  }
  for (const r of rows) for (const u of r.seq) if (u.devs.length === 2) pairList.push({ a: u.devs[0]!.id, b: u.devs[1]!.id, kind: u.kind! });

  const rowOf = new Map<Node, number>();
  rows.forEach((r, ri) => r.seq.forEach((u) => u.devs.forEach((dv) => rowOf.set(dv, ri))));

  // ---- geometry helpers ----------------------------------------------------------------------
  const x = new Map<Node, number>(); // anchor x (terminal column)
  const mirrorOf = (n: Node, ri: number): boolean => {
    const r = rows[ri]!;
    const ui = r.seq.findIndex((u) => u.devs.includes(n));
    const u = r.seq[ui]!;
    if (u.devs.length === 2) {
      const left = u.devs[0] === n;
      return u.kind === "mirror" ? left : !left;
    }
    return r.pairIdx >= 0 && ui > r.pairIdx;
  };
  const sizeOf = (n: Node): { w: number; h: number } => {
    if (isMos(n) || n.type === "npn" || n.type === "pnp") return { w: 60, h: 80 };
    if (n.type === "sub" || n.type === "box") return boxSize(n);
    return { w: 20, h: 60 };
  };
  // ---- ports and their directions ------------------------------------------------------------
  // a flat netlist (top level) also exposes its dangling nets (one device terminal, bulks aside) as pins. The editor
  // gives a disconnected pin a fresh `netN` net (an open terminal, never a port); unconnected terminals (`__nc_`) are no nets.
  const portList = [...sub.ports];
  if (sub === parsed.top) {
    const declared = new Set(portList.map(netKey));
    const cnt = new Map<string, number>();
    for (const n of nodes) for (const t of n.terms) if (!(t.term === "B" && (isMos(n) || n.type === "res" || n.type === "cap"))) cnt.set(t.net, (cnt.get(t.net) ?? 0) + 1);
    for (const [net, c] of cnt) if (c === 1 && !declared.has(net) && !isRail(net) && !isNcNode(net) && !EDITOR_OPEN_NET.test(net)) portList.push(netNames[net] ?? net);
  }
  const portDirs = portDirections(parsed, sub, isRail, portList.map(netKey), nodes);
  // inputs left, outputs right; a bidirectional net goes right when anything drives it, else left
  const portNetsInfo = new Map<string, "l" | "r">();
  for (const [net, info] of portDirs) {
    if (isRail(net)) continue;
    const any = nodes.some((n) => n.terms.some((t) => t.net === net));
    portNetsInfo.set(net, info.dir === "in" ? "l" : info.dir === "out" ? "r" : any ? "r" : "l");
  }
  function boxSides(n: Node): Record<Dir, Array<{ t: Term; i: number }>> {
    const s: Record<Dir, Array<{ t: Term; i: number }>> = { u: [], d: [], l: [], r: [] };
    const rest: Array<{ t: Term; i: number }> = [];
    n.terms.forEach((t, i) => {
      const side = railSide.get(t.net);
      if (side === "top") s.u.push({ t, i });
      else if (side === "bottom") s.d.push({ t, i });
      else rest.push({ t, i });
    });
    const half = Math.ceil(rest.length / 2);
    rest.forEach((e, k) => {
      const ps = portNetsInfo.get(e.t.net);
      (ps === "l" ? s.l : ps === "r" ? s.r : k < half ? s.l : s.r).push(e);
    });
    return s;
  }
  function boxSize(n: Node): { w: number; h: number } {
    const s = boxSides(n);
    const maxL = Math.max(0, ...s.l.map((e) => e.t.term.length)), maxR = Math.max(0, ...s.r.map((e) => e.t.term.length));
    const center = Math.max(...n.lines.map((l) => l.length)) * 6 + 20;
    const w = Math.ceil(Math.max(100, center, (maxL + maxR) * 5.6 + 40) / 20) * 20;
    const rowsN = Math.max(s.l.length, s.r.length, 1);
    return { w, h: 60 + 20 * rowsN };
  }
  const extents = (n: Node, mirror: boolean): { l: number; r: number } => {
    if (isMos(n) || n.type === "npn" || n.type === "pnp") {
      const text = 16 + n.textW + 10;
      const gnet = n.terms[1]!.net;
      const gate = 50 + ceil10(Math.min(120, Math.max(40, 22 + 5.8 * gnet.length)));
      return mirror ? { l: text, r: gate } : { l: gate, r: text };
    }
    if (n.type === "sub" || n.type === "box") { const w = sizeOf(n).w; return { l: w / 2 + 40, r: w / 2 + 40 }; }
    return { l: 12 + 30, r: 20 + n.textW + 10 };
  };
  const ceil10 = (v: number) => Math.ceil(v / GRID) * GRID;

  // ---- pair half-separation (unified) --------------------------------------------------------
  let H = 70;
  for (const r of rows) {
    const u = r.seq[r.pairIdx];
    if (!u || u.devs.length !== 2) continue;
    const ri = rows.indexOf(r);
    const a = extents(u.devs[0]!, mirrorOf(u.devs[0]!, ri)), b = extents(u.devs[1]!, mirrorOf(u.devs[1]!, ri));
    H = Math.max(H, ceil10((a.r + b.l) / 2));
  }

  // ---- initial packing -----------------------------------------------------------------------
  const sep = (a: Node, ai: number, b: Node, bi: number) => ceil10(extents(a, mirrorOf(a, ai)).r + extents(b, mirrorOf(b, bi)).l);
  const nodeOrderKey = new Map<Node, number>();
  const packRow = (ri: number) => {
    const r = rows[ri]!;
    // flat device sequence with fixed pair anchors
    if (r.pairIdx >= 0) {
      const pu = r.seq[r.pairIdx]!;
      x.set(pu.devs[0]!, -H); x.set(pu.devs[1]!, H);
      let cur = -H;
      for (let k = r.pairIdx - 1; k >= 0; k--) {
        const dv = r.seq[k]!.devs[0]!;
        const nxt = k === r.pairIdx - 1 ? pu.devs[0]! : r.seq[k + 1]!.devs[0]!;
        cur = cur - sep(dv, ri, nxt, ri);
        x.set(dv, cur);
      }
      cur = H;
      for (let k = r.pairIdx + 1; k < r.seq.length; k++) {
        const dv = r.seq[k]!.devs[0]!;
        const prev = k === r.pairIdx + 1 ? pu.devs[1]! : r.seq[k - 1]!.devs[0]!;
        cur = cur + sep(prev, ri, dv, ri);
        x.set(dv, cur);
      }
    } else {
      const devs = r.seq.map((u) => u.devs[0]!);
      let total = 0;
      for (let k = 1; k < devs.length; k++) total += sep(devs[k - 1]!, ri, devs[k]!, ri);
      let cur = -total / 2;
      devs.forEach((dv, k) => {
        if (k > 0) cur += sep(devs[k - 1]!, ri, dv, ri);
        x.set(dv, Math.round(cur / GRID) * GRID);
      });
    }
  };
  rows.forEach((_, ri) => packRow(ri));

  // nets for barycentres
  const netPins = new Map<string, Array<{ n: Node; chan: boolean }>>();
  for (const n of nodes) for (const t of n.terms) {
    if (isRail(t.net)) continue;
    const l = netPins.get(t.net) ?? [];
    l.push({ n, chan: t.chan });
    netPins.set(t.net, l);
  }
  const desire = (n: Node): number | null => {
    const me = rowOf.get(n);
    let sum = 0, wsum = 0;
    for (const t of n.terms) {
      if (isRail(t.net)) continue;
      for (const o of netPins.get(t.net) ?? []) {
        if (o.n === n || rowOf.get(o.n) === me || o.n.bridge || !x.has(o.n)) continue;
        const w = t.chan && o.chan ? 2 : 1;
        sum += w * x.get(o.n)!; wsum += w;
      }
    }
    return wsum > 0 ? sum / wsum : null;
  };

  const placeRow = (ri: number) => {
    const r = rows[ri]!;
    // 1. decide order of singles
    const des = new Map<Unit, number | null>();
    for (const u of r.seq) des.set(u, u.devs.length === 1 ? desire(u.devs[0]!) : null);
    if (r.pairIdx >= 0) {
      const pu = r.seq[r.pairIdx]!;
      const singles = r.seq.filter((u) => u !== pu);
      const cur = new Map(singles.map((u) => [u, x.get(u.devs[0]!)!]));
      const key = (u: Unit) => des.get(u) ?? cur.get(u)!;
      const left = singles.filter((u) => key(u) < 0 || (key(u) === 0 && cur.get(u)! < 0)).sort((a, b) => key(a) - key(b));
      const right = singles.filter((u) => !left.includes(u)).sort((a, b) => key(a) - key(b));
      r.seq = [...left, pu, ...right];
      r.pairIdx = left.length;
    } else {
      const cur = new Map(r.seq.map((u) => [u, x.get(u.devs[0]!)!]));
      r.seq = [...r.seq].sort((a, b) => (des.get(a) ?? cur.get(a)!) - (des.get(b) ?? cur.get(b)!));
    }
    // 2. positions: isotonic regression with minimum separations
    const items = r.seq.map((u, k) => ({ u, k, dv: u.devs[0]! })).filter((it) => it.u.devs.length === 1);
    const target = (dv: Node) => desire(dv) ?? x.get(dv)!;
    const place = (list: typeof items, ordered: Node[]) => {
      if (list.length === 0) return;
      const gaps: number[] = [0];
      for (let k = 1; k < ordered.length; k++) gaps.push(gaps[k - 1]! + sep(ordered[k - 1]!, ri, ordered[k]!, ri));
      const blocks: Array<{ sum: number; cnt: number; from: number }> = [];
      list.forEach((it, k) => {
        blocks.push({ sum: target(it.dv) - gaps[k]!, cnt: 1, from: k });
        while (blocks.length > 1) {
          const b = blocks[blocks.length - 1]!, a = blocks[blocks.length - 2]!;
          if (a.sum / a.cnt <= b.sum / b.cnt) break;
          a.sum += b.sum; a.cnt += b.cnt; blocks.pop();
        }
      });
      blocks.forEach((b, bi) => {
        const end = bi + 1 < blocks.length ? blocks[bi + 1]!.from : list.length;
        for (let k = b.from; k < end; k++) x.set(list[k]!.dv, Math.round((b.sum / b.cnt + gaps[k]!) / GRID) * GRID);
      });
    };
    if (r.pairIdx >= 0) {
      const pu = r.seq[r.pairIdx]!;
      const L = items.filter((it) => it.k < r.pairIdx), R = items.filter((it) => it.k > r.pairIdx);
      place(L, L.map((it) => it.dv));
      place(R, R.map((it) => it.dv));
      for (let k = L.length - 1; k >= 0; k--) {
        const nxt = k === L.length - 1 ? pu.devs[0]! : L[k + 1]!.dv;
        x.set(L[k]!.dv, Math.min(x.get(L[k]!.dv)!, x.get(nxt)! - sep(L[k]!.dv, ri, nxt, ri)));
      }
      for (let k = 0; k < R.length; k++) {
        const prev = k === 0 ? pu.devs[1]! : R[k - 1]!.dv;
        x.set(R[k]!.dv, Math.max(x.get(R[k]!.dv)!, x.get(prev)! + sep(prev, ri, R[k]!.dv, ri)));
      }
    } else place(items, items.map((it) => it.dv));
  };

  // pin x offset of a net's pin for the flip cost
  const pinX = (n: Node, t: Term, ri: number): number => {
    const ax = x.get(n)!;
    if ((isMos(n) || n.type === "npn" || n.type === "pnp") && t.term === (n.type === "npn" || n.type === "pnp" ? "B" : "G")) return mirrorOf(n, ri) ? ax + 50 : ax - 50;
    return ax;
  };
  const cost = (): number => {
    let c = 0;
    for (const [net, list] of netPins) {
      void net;
      if (list.length < 2) continue;
      let lo = Infinity, hi = -Infinity;
      for (const o of list) {
        const ri = rowOf.get(o.n);
        if (ri === undefined) continue;
        for (const t of o.n.terms) if (t.net === net) { const px = pinX(o.n, t, ri); lo = Math.min(lo, px); hi = Math.max(hi, px); }
      }
      if (hi > lo) c += hi - lo;
    }
    return c;
  };
  const flipPairs = () => {
    for (let pass = 0; pass < 3; pass++) {
      let changed = false;
      // asymmetric pairs flip first so that diode-connected mirror references stay on the left
      const order = [...rows].sort((a, b) => Number(a.seq[a.pairIdx]?.kind === "mirror") - Number(b.seq[b.pairIdx]?.kind === "mirror"));
      for (const r of order) {
        const pu = r.seq[r.pairIdx];
        if (!pu || pu.devs.length !== 2) continue;
        const before = cost();
        const [a, b] = pu.devs as [Node, Node];
        pu.devs = [b, a];
        x.set(b, -H); x.set(a, H);
        if (cost() < before) changed = true;
        else { pu.devs = [a, b]; x.set(a, -H); x.set(b, H); }
      }
      if (!changed) break;
    }
  };
  for (let it = 0; it < 3; it++) {
    for (let ri = 0; ri < rows.length; ri++) placeRow(ri);
    for (let ri = rows.length - 1; ri >= 0; ri--) placeRow(ri);
    flipPairs();
  }
  for (let ri = 0; ri < rows.length; ri++) placeRow(ri);
  void nodeOrderKey;

  // ---- vertical placement --------------------------------------------------------------------
  const rowIdxOfNet = new Map<string, [number, number]>();
  for (const [net, list] of netPins) {
    const rs = list.map((o) => rowOf.get(o.n)).filter((v): v is number => v !== undefined);
    if (rs.length > 1) rowIdxOfNet.set(net, [Math.min(...rs), Math.max(...rs)]);
  }
  const rowH = rows.map((r) => Math.max(...r.seq.flatMap((u) => u.devs.map((dv) => sizeOf(dv).h))));
  const nTop = topRails.length, nBot = botRails.length;
  const railGap = 30;
  const rowY: number[] = [];
  let yy = 70 + Math.max(0, nTop - 1) * railGap;
  rows.forEach((_, ri) => {
    rowY.push(yy);
    let cut = 0;
    for (const [lo, hi] of rowIdxOfNet.values()) if (lo <= ri && hi > ri) cut++;
    yy += rowH[ri]! + ceil10(Math.min(170, Math.max(70, 40 + 14 * cut)));
  });
  const lastBottom = rows.length > 0 ? rowY[rows.length - 1]! + rowH[rows.length - 1]! : 70;
  let bottomRailY = ceil10(lastBottom + 70 + Math.max(0, nBot - 1) * railGap);

  // ---- device geometry -----------------------------------------------------------------------
  const placed: Placed[] = [];
  const placedOf = new Map<Node, Placed>();
  const pinSeq = { n: 0 };
  // the pin's node index is the index in the instance card (a wrapper chain maps the leaf's terminal back to it)
  const mkPin = (dev: Node | null, term: string, net: string, px: number, py: number, dir: Dir, routed: boolean, idx = -1): Pin =>
    ({ id: `p${pinSeq.n++}`, dev: dev ? dev.id : null, term, net, x: px, y: py, dir, routed, flag: false, nc: isNcNode(net), node: dev && idx >= 0 ? dev.d.nodeIdx?.[idx] ?? idx : -1 });
  const termOf = (n: Node, term: string) => n.terms.find((t) => t.term === term)!;
  const termNet = (n: Node, term: string) => termOf(n, term).net;
  const termPin = (n: Node, term: string, px: number, py: number, dir: Dir, routed: boolean) => { const t = termOf(n, term); return mkPin(n, term, t.net, px, py, dir, routed, t.idx); };

  /** Apply a stored rotation to a finished symbol: body, pins (positions and directions) and the label beside it. */
  const rotate = (p: Placed, rot: Rotation) => {
    if (rot === 0) return;
    const b = p.body, cx = b.x + b.w / 2, cy = b.y + b.h / 2;
    p.rot = rot;
    p.body = rot === 180 ? b : { x: cx - b.h / 2, y: cy - b.w / 2, w: b.h, h: b.w };
    for (const q of p.pins) { [q.x, q.y] = rotatePoint(q.x, q.y, cx, cy, rot); q.dir = rotateDir(q.dir, rot); }
    if (p.boxPins) for (const bp of p.boxPins) bp.side = rotateDir(bp.side, rot);
    if (p.labelBox) {
      const th = p.label.lines.length * 12;
      const ty = Math.round((cy - th / 2) / GRID) * GRID;
      const tx = p.body.x + p.body.w + 16;
      p.labelBox = { x: tx - 6, y: ty, w: p.labelBox.w, h: p.labelBox.h };
      p.label = { ...p.label, x: tx, y: ty + 10, anchor: "start" };
    } else if (p.type === "sub" || p.type === "box") p.label = { ...p.label, x: cx, y: cy - 10 };
  };

  const topOfTwo = (n: Node, ri: number): boolean => {
    // true if terminal 0 should be the upper pin
    const t0 = n.terms[0]!.net, t1 = n.terms[1]!.net;
    const rail = (net: string) => (railSide.get(net) === "top" ? -1 : railSide.get(net) === "bottom" ? 1e6 : null);
    const score = (net: string) => {
      const r = rail(net);
      if (r !== null) return r;
      let s = 0, c = 0;
      for (const o of netPins.get(net) ?? []) { const orow = rowOf.get(o.n); if (o.n !== n && orow !== undefined) { s += orow; c++; } }
      return c > 0 ? s / c : ri;
    };
    return score(t0) <= score(t1);
  };

  const place = (n: Node, ri: number) => {
    const stored = storedDev(n.id);
    const ax = stored ? stored.x : x.get(n)!;
    const sz = sizeOf(n);
    const mirror = stored?.mirror ?? mirrorOf(n, ri);
    const y0 = stored ? stored.y : rowY[ri]! + Math.round((rowH[ri]! - sz.h) / 2 / GRID) * GRID;
    let body: Rect;
    let pins: Pin[] = [];
    let flip = false;
    let labelBox: Rect | null = null;
    let label: Placed["label"];
    let boxPins: Placed["boxPins"];
    const textTop = (cy: number) => Math.round((cy - n.lines.length * 6) / GRID) * GRID;
    let bulkTied = false;
    let drawMirror = mirror;
    if (isMos(n) || n.type === "npn" || n.type === "pnp") {
      const ox = mirror ? ax - 10 : ax - 50;
      body = { x: ox, y: y0, w: 60, h: 80 };
      const gx = mirror ? ox + 60 : ox, bx = mirror ? ox : ox + 60;
      const gdir: Dir = mirror ? "r" : "l", bdir: Dir = mirror ? "l" : "r";
      const pnp = n.type === "pmos" || n.type === "pnp";
      const bjt = n.type === "npn" || n.type === "pnp";
      const topTerm = bjt ? (pnp ? "E" : "C") : pnp ? "S" : "D";
      const botTerm = bjt ? (pnp ? "C" : "E") : pnp ? "D" : "S";
      pins = [
        termPin(n, topTerm, ax, y0, "u", true),
        termPin(n, bjt ? "B" : "G", gx, y0 + 40, gdir, true),
        termPin(n, botTerm, ax, y0 + 80, "d", true),
      ];
      if (!bjt) {
        bulkTied = termNet(n, "B") === termNet(n, "S");
        pins.push(termPin(n, "B", bx, y0 + 40, bdir, false));
      }
      const tx = mirror ? ax - 16 : ax + 16;
      const th = n.lines.length * 12;
      const ty = textTop(y0 + 40);
      labelBox = { x: mirror ? tx - ceil10(n.textW) : tx - 6, y: ty, w: ceil10(n.textW) + 6, h: ceil10(th) };
      label = { x: tx, y: ty + 10, anchor: mirror ? "end" : "start", lines: n.lines };
    } else if (n.type === "sub" || n.type === "box") {
      body = { x: ax - sz.w / 2, y: y0, w: sz.w, h: sz.h };
      const s = boxSides(n);
      boxPins = [];
      (["u", "d"] as const).forEach((dir) => {
        const list = s[dir];
        list.forEach((e, k) => {
          const off = (k - (list.length - 1) / 2) * 20;
          const p = mkPin(n, e.t.term, e.t.net, ax + off, dir === "u" ? y0 : y0 + sz.h, dir, true, e.t.idx);
          pins.push(p); boxPins!.push({ pin: p, text: e.t.term, side: dir });
        });
      });
      (["l", "r"] as const).forEach((dir) => {
        s[dir].forEach((e, k) => {
          const p = mkPin(n, e.t.term, e.t.net, dir === "l" ? body.x : body.x + body.w, y0 + 60 + 20 * k, dir, true, e.t.idx);
          pins.push(p); boxPins!.push({ pin: p, text: e.t.term, side: dir });
        });
      });
      label = { x: ax, y: y0 + 30, anchor: "middle", lines: n.lines };
    } else {
      flip = stored?.flip ?? !topOfTwo(n, ri);
      body = { x: ax - 10, y: y0, w: 20, h: 60 };
      const [tA, tB] = flip ? [n.terms[1]!, n.terms[0]!] : [n.terms[0]!, n.terms[1]!];
      pins = [mkPin(n, tA.term, tA.net, ax, y0, "u", true, tA.idx), mkPin(n, tB.term, tB.net, ax, y0 + 60, "d", true, tB.idx)];
      // the body (substrate) pin of a PDK resistor / capacitor: a stub on the left border (the label is on the right), routed like any pin;
      // two-terminal symbols are never drawn mirrored (they are symmetric, and the stub must stay away from the label)
      drawMirror = false;
      const bodyT = n.terms.find((t) => t.term === "B");
      if (bodyT) pins.push(mkPin(n, "B", bodyT.net, ax - 10, y0 + 30, "l", true, bodyT.idx));
      const th = n.lines.length * 12;
      const ty = textTop(y0 + 30);
      labelBox = { x: ax + 14, y: ty, w: ceil10(n.textW) + 6, h: ceil10(th) };
      label = { x: ax + 18, y: ty + 10, anchor: "start", lines: n.lines };
    }
    const u = rows[ri]!.seq.find((q) => q.devs.includes(n))!;
    const partner = u.devs.length === 2 ? u.devs.find((o) => o !== n)!.id : null;
    const p: Placed = { id: n.id, dev: n.d, type: n.type, body, labelBox, mirror: drawMirror, flip, rot: 0, pinned: !!stored, pins, label, boxPins, bulkTied, row: ri, pair: partner, anchor: ax };
    rotate(p, stored?.rot ?? 0);
    placed.push(p);
    placedOf.set(n, p);
  };
  rows.forEach((r, ri) => r.seq.forEach((u) => u.devs.forEach((dv) => place(dv, ri))));
  // symbols dragged below the last row push the bottom rail down with them
  for (const p of placed) bottomRailY = Math.max(bottomRailY, ceil10(p.body.y + p.body.h + 70 + Math.max(0, nBot - 1) * railGap));

  // ---- bridge devices (sources between rails) in a left column --------------------------------
  let minX = Infinity, maxX = -Infinity;
  for (const p of placed) {
    minX = Math.min(minX, p.body.x, p.labelBox?.x ?? Infinity);
    maxX = Math.max(maxX, p.body.x + p.body.w, p.labelBox ? p.labelBox.x + p.labelBox.w : -Infinity);
  }
  if (!Number.isFinite(minX)) { minX = -60; maxX = 60; }
  const midY = ceil10((70 + bottomRailY) / 2 - 30);
  let bx = Math.floor(minX / GRID) * GRID - 120;
  for (const n of nodes.filter((q) => q.bridge)) {
    const sz = sizeOf(n);
    n.textW = Math.max(...n.lines.map((l) => l.length)) * 6 + 2;
    const stored = storedDev(n.id);
    const ax = stored ? stored.x : bx;
    x.set(n, ax);
    rowOf.set(n, -1);
    const topFirst = railSide.get(n.terms[0]!.net) === "top";
    const flip = stored?.flip ?? !topFirst;
    const y0 = stored ? stored.y : midY;
    const [tA, tB] = flip ? [n.terms[1]!, n.terms[0]!] : [n.terms[0]!, n.terms[1]!];
    const th = n.lines.length * 12;
    const ty = Math.round((y0 + 30 - th / 2) / GRID) * GRID;
    const p: Placed = {
      id: n.id, dev: n.d, type: n.type, body: { x: ax - 10, y: y0, w: 20, h: sz.h }, mirror: false, flip, rot: 0, pinned: !!stored,
      labelBox: { x: ax + 14, y: ty, w: ceil10(n.textW) + 6, h: ceil10(th) },
      pins: [mkPin(n, tA.term, tA.net, ax, y0, "u", true, tA.idx), mkPin(n, tB.term, tB.net, ax, y0 + 60, "d", true, tB.idx)],
      label: { x: ax + 18, y: ty + 10, anchor: "start", lines: n.lines }, bulkTied: false, row: -1, pair: null, anchor: ax,
    };
    rotate(p, stored?.rot ?? 0);
    placed.push(p);
    if (!stored) { bx -= 20 + 20 + ceil10(n.textW) + 30; minX = Math.min(minX, bx); }
    else { minX = Math.min(minX, p.body.x); maxX = Math.max(maxX, p.labelBox!.x + p.labelBox!.w); }
  }

  // ---- ports ---------------------------------------------------------------------------------
  const ports: PortPlaced[] = [];
  const pinsByNet = new Map<string, Pin[]>();
  for (const p of placed) for (const pin of p.pins) {
    const l = pinsByNet.get(pin.net) ?? [];
    l.push(pin);
    pinsByNet.set(pin.net, l);
  }
  type PortReq = { name: string; net: string; y: number; px: number; dir: PortDir; inferred: boolean };
  const leftPorts: PortReq[] = [];
  const rightPorts: PortReq[] = [];
  const portSeen = new Set<string>();
  for (const pn of portList) {
    const net = netKey(pn);
    if (isRail(net) || portSeen.has(net)) continue;
    portSeen.add(net);
    const ps = (pinsByNet.get(net) ?? []).filter((q) => q.routed || q.term !== "B");
    const y = ps.length > 0 ? Math.round(ps.reduce((a, q) => a + q.y, 0) / ps.length / GRID) * GRID : 0;
    const px = ps.length > 0 ? ps.reduce((a, q) => a + q.x, 0) / ps.length : 0;
    const info = portDirs.get(net) ?? { dir: "inout" as const, inferred: true };
    // inputs go left unless every gate it drives faces right (mirrored half of a symmetric pair); outputs go right
    const faceRight = ps.length > 0 && ps.every((q) => q.dir === "r");
    const side = portNetsInfo.get(net) ?? "l";
    (side === "r" || (info.dir !== "out" && faceRight) ? rightPorts : leftPorts).push({ name: pn, net, y, px, ...info });
  }
  // a port with a stored position keeps it (and the side it was stored with); the others stack beside the circuit
  const stuck: Array<PortReq & { pos: PortPos }> = [];
  const unstuck = (list: PortReq[]) => list.filter((q) => { const pos = storedPort(q.name); if (pos) { stuck.push({ ...q, pos }); return false; } return true; });
  const placePorts = (list: PortReq[], side: "l" | "r") => {
    list.sort((a, b) => a.y - b.y || (side === "l" ? a.px - b.px : b.px - a.px) || (a.name < b.name ? -1 : 1));
    let lastY = -Infinity;
    const width = Math.max(40, ...list.map((q) => ceil10(q.name.length * 6.5 + 28)));
    for (const q of list) {
      const py = Math.max(q.y, lastY + 30);
      lastY = py;
      const body: Rect = side === "l" ? { x: ceil10(minX - 60 - width), y: py - 10, w: width, h: 20 } : { x: ceil10(maxX + 60), y: py - 10, w: width, h: 20 };
      const pin = mkPin(null, "port", q.net, side === "l" ? body.x + body.w : body.x, py, side === "l" ? "r" : "l", true);
      ports.push({ name: q.name, net: q.net, side, body, pin, dir: q.dir, inferred: q.inferred, pinned: false });
    }
  };
  placePorts(unstuck(leftPorts), "l");
  placePorts(unstuck(rightPorts), "r");
  for (const q of stuck) {
    const side = q.pos.side;
    const body: Rect = { x: q.pos.x, y: q.pos.y, w: Math.max(40, ceil10(q.name.length * 6.5 + 28)), h: 20 };
    const pin = mkPin(null, "port", q.net, side === "l" ? body.x + body.w : body.x, body.y + 10, side === "l" ? "r" : "l", true);
    ports.push({ name: q.name, net: q.net, side, body, pin, dir: q.dir, inferred: q.inferred, pinned: true });
  }

  // ---- rails and routing ---------------------------------------------------------------------
  let bx0 = Infinity, bx1 = -Infinity;
  for (const p of placed) { bx0 = Math.min(bx0, p.body.x, p.labelBox?.x ?? Infinity); bx1 = Math.max(bx1, p.body.x + p.body.w, p.labelBox ? p.labelBox.x + p.labelBox.w : -Infinity); }
  for (const q of ports) { bx0 = Math.min(bx0, q.body.x); bx1 = Math.max(bx1, q.body.x + q.body.w); }
  bx0 = ceil10(bx0) - 40; bx1 = ceil10(bx1) + 40;
  const rails: RailInfo[] = [];
  topRails.forEach((net, k) => rails.push({ net, side: "top", y: 20 + k * railGap, x1: bx0, x2: bx1 }));
  botRails.forEach((net, k) => rails.push({ net, side: "bottom", y: bottomRailY - k * railGap, x1: bx0, x2: bx1 }));
  const used = new Set(rails.map((r) => r.net));
  // rails that are not connected to anything are not drawn
  const liveRails = rails.filter((r) => (pinsByNet.get(r.net)?.length ?? 0) > 0);
  void used;

  // symbols dragged above the top rail extend the canvas (and the router's area) upwards
  let topY = -20;
  for (const p of placed) topY = Math.min(topY, Math.floor((p.body.y - 60) / GRID) * GRID);
  for (const q of ports) topY = Math.min(topY, Math.floor((q.body.y - 40) / GRID) * GRID);
  const allPins = [...pinsByNet.values()].flat();
  const nets: Record<string, string[]> = {};
  for (const [net, list] of pinsByNet) nets[net] = list.map((q) => q.id);
  for (const q of ports) { nets[q.net] = [...(nets[q.net] ?? []), q.pin.id]; }
  const input: RouteInput = {
    pins: [...allPins, ...ports.map((q) => q.pin)],
    obstacles: [
      ...placed.flatMap((p) => [p.body, ...(p.labelBox ? [p.labelBox] : [])]),
      ...ports.map((q) => q.body),
    ],
    rails: liveRails.map((r) => ({ net: r.net, y: r.y, x1: r.x1, x2: r.x2, side: r.side })),
    bounds: { x: bx0 - 40, y: topY, w: bx1 - bx0 + 80, h: bottomRailY + 60 - topY },
    ignoreRoute: opts.route === false || nodes.length > 160,
  };
  const routed = routeAll(input);
  if (nodes.length > 160) notes.push("large netlist: wiring replaced by net labels");

  const bounds: Rect = { x: bx0 - 40, y: topY - 10, w: bx1 - bx0 + 80, h: bottomRailY + 100 - topY };
  return {
    title, devices: placed, ports, rails: liveRails, wires: routed.wires, dots: routed.dots, flags: routed.flags, netNames, nets,
    topRails, bottomRails: botRails, pairs: pairList, rows: rows.map((r) => r.seq.flatMap((u) => u.devs.map((dv) => dv.id))), bounds, notes,
  };
}

// ---- port directions ---------------------------------------------------------------------------
/** What a device terminal looks like from its net: high-impedance, a driven drain, a diode-connected drain, or anything else. */
type TermClass = "hiz" | "drain" | "diode" | "other";
type DevTerms = { type: DevType; terms: Term[]; d: SpiceDevice };

const findSub = (parsed: ParsedSpice, name: string): Subckt | undefined => parsed.subckts.find((s) => s.name.toLowerCase() === name.toLowerCase());
const nameRail = (n: string) => isTopName(n) || isBottomName(n);

/** The device terminals of a subckt as the direction heuristic sees them (buildSchematic hands over its own nodes instead). */
function devTerms(parsed: ParsedSpice, sub: Subckt): DevTerms[] {
  const out: DevTerms[] = [];
  for (const raw of sub.devices) {
    const d = unwrap(raw, parsed);
    const type = classify(d, parsed);
    const def = type === "sub" && d.model ? findSub(parsed, d.model) : undefined;
    const terms = termsOf(d, type, def?.ports ?? null, parsed.models);
    if (terms) out.push({ type, terms, d });
  }
  return out;
}

/**
 * Direction of each of `nets` (net keys; default: the ports of `sub`), with where it came from.
 *
 * Declared directions win: the subckt's `*.PININFO` or xschem `*.ipin` / `*.opin` / `*.iopin` comments. A
 * declaration that marks every pin bidirectional (BAG primitives, aicdo's own SPICE-to-CDL conversion write
 * `:B` for everything) carries no information and is ignored. The rest is inferred from the terminals on the net:
 *   - a supply or ground rail -> inout;
 *   - only high-impedance terminals (MOS gates, BJT bases, capacitor plates, resistor ends whose other end sees
 *     only high-impedance terminals, `in` pins of instantiated subckts) -> in;
 *   - any driven MOS drain / BJT collector (gate elsewhere) or `out` pin of an instance -> out;
 *   - drains that are all diode-connected (the gate sits on this same net) next to high-impedance terminals only
 *     -> in: a bias input, the node takes its current from outside (a current-mirror reference);
 *   - anything else (sources, emitters, diodes, passives into low impedance, instance pins of unknown direction, a
 *     mix of the above) or nothing connected -> inout.
 * Instance pins take the directions of the instantiated subckt's own ports, declared or inferred the same way.
 */
export function portDirections(parsed: ParsedSpice, sub: Subckt, isRail: (net: string) => boolean, nets: string[] = sub.ports.map(netKey), devs: DevTerms[] = devTerms(parsed, sub)): Map<string, PortDirInfo> {
  return inferDirs(parsed, sub, isRail, nets, devs, new Map());
}

function inferDirs(parsed: ParsedSpice, sub: Subckt, isRail: (net: string) => boolean, nets: string[], devs: DevTerms[], memo: Map<string, Map<string, PortDirInfo>>): Map<string, PortDirInfo> {
  const declared: Record<string, PortDir> = Object.values(sub.dirs).some((d) => d !== "inout") ? sub.dirs : {};
  const dirsOf = (def: Subckt): Map<string, PortDirInfo> => {
    const k = def.name.toLowerCase();
    const hit = memo.get(k);
    if (hit) return hit;
    memo.set(k, new Map()); // cycle guard: the pins of a recursive instance count as inout
    const m = inferDirs(parsed, def, nameRail, def.ports.map(netKey), devTerms(parsed, def), memo);
    memo.set(k, m);
    return m;
  };
  const classes = new Map<string, TermClass[]>();
  const add = (net: string, c: TermClass) => classes.set(net, [...(classes.get(net) ?? []), c]);
  const resistors: DevTerms[] = [];
  for (const dv of devs) {
    const t = dv.type, ts = dv.terms;
    if (t === "nmos" || t === "pmos" || t === "npn" || t === "pnp") {
      const [drain, gate, source] = ts as [Term, Term, Term];
      add(gate.net, "hiz");
      add(drain.net, drain.net === gate.net ? "diode" : "drain");
      add(source.net, "other");
    } else if (t === "cap") {
      add(ts[0]!.net, "hiz");
      add(ts[1]!.net, "hiz");
    } else if (t === "res") {
      resistors.push(dv);
    } else if (t === "sub") {
      const def = dv.d.model ? findSub(parsed, dv.d.model) : undefined;
      const pd = def ? dirsOf(def) : null;
      ts.forEach((term, i) => {
        const dir = pd && def ? pd.get(netKey(def.ports[i] ?? ""))?.dir : undefined;
        add(term.net, dir === "in" ? "hiz" : dir === "out" ? "drain" : "other");
      });
    } else for (const term of ts) add(term.net, "other");
  }
  // a resistor end is high-impedance when the far end sees only high-impedance terminals (a gate resistor), one level deep
  const hizNet = (net: string) => { const c = classes.get(net); return c !== undefined && c.length > 0 && c.every((k) => k === "hiz"); };
  const resEnds = resistors.map((dv) => [dv.terms[0]!.net, dv.terms[1]!.net, hizNet(dv.terms[1]!.net), hizNet(dv.terms[0]!.net)] as const);
  for (const [a, b, aHiz, bHiz] of resEnds) { add(a, aHiz ? "hiz" : "other"); add(b, bHiz ? "hiz" : "other"); }

  const out = new Map<string, PortDirInfo>();
  for (const net of nets) {
    const decl = declared[net];
    if (decl) { out.set(net, { dir: decl, inferred: false }); continue; }
    const cls = classes.get(net) ?? [];
    let dir: PortDir;
    if (isRail(net) || cls.length === 0) dir = "inout";
    else if (cls.every((c) => c === "hiz")) dir = "in";
    else if (cls.some((c) => c === "drain")) dir = "out";
    else if (cls.every((c) => c === "hiz" || c === "diode")) dir = "in";
    else dir = "inout";
    out.set(net, { dir, inferred: true });
  }
  return out;
}

export function rectsOverlap(a: Rect, b: Rect): boolean {
  return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
}
