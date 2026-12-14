/**
 * Orthogonal maze router for the schematic viewer. Grid of 10 px; every net is a tree built pin by pin with
 * A* (bends and crossings cost extra). Different nets never share a grid edge, they may only cross at right
 * angles. Nets that cannot be routed, or would be long, are dropped and drawn as net-name flags instead.
 */
import type { Dir, Pin, Rect, WireSeg } from "./schematic";

const G = 10;
export type RouteInput = {
  pins: Pin[];
  obstacles: Rect[];
  rails: Array<{ net: string; y: number; x1: number; x2: number; side: "top" | "bottom" }>;
  bounds: Rect;
  ignoreRoute: boolean;
};
export type RouteOutput = {
  wires: Record<string, WireSeg[]>;
  dots: Array<{ net: string; x: number; y: number }>;
  flags: Array<{ net: string; x: number; y: number; dir: Dir }>;
};

const DX = [1, 0, -1, 0];
const DY = [0, 1, 0, -1];
const DIR_OF: Record<Dir, number> = { r: 0, d: 1, l: 2, u: 3 };
const BEND = 6, CROSS = 14;

class Heap {
  private k: number[] = [];
  private v: number[] = [];
  get size() { return this.k.length; }
  push(key: number, val: number) {
    let i = this.k.length;
    this.k.push(key); this.v.push(val);
    while (i > 0) {
      const p = (i - 1) >> 1;
      if (this.k[p]! <= this.k[i]!) break;
      [this.k[p], this.k[i]] = [this.k[i]!, this.k[p]!];
      [this.v[p], this.v[i]] = [this.v[i]!, this.v[p]!];
      i = p;
    }
  }
  pop(): number {
    const top = this.v[0]!;
    const lk = this.k.pop()!, lv = this.v.pop()!;
    if (this.k.length > 0) {
      this.k[0] = lk; this.v[0] = lv;
      let i = 0;
      for (;;) {
        const l = 2 * i + 1, r = l + 1;
        let m = i;
        if (l < this.k.length && this.k[l]! < this.k[m]!) m = l;
        if (r < this.k.length && this.k[r]! < this.k[m]!) m = r;
        if (m === i) break;
        [this.k[m], this.k[i]] = [this.k[i]!, this.k[m]!];
        [this.v[m], this.v[i]] = [this.v[i]!, this.v[m]!];
        i = m;
      }
    }
    return top;
  }
}

type NetState = { name: string; id: number; pins: Pin[]; tree: Set<number>; edges: Map<number, [number, number]>; cross: number; rail: boolean };

export function routeAll(inp: RouteInput): RouteOutput {
  const out: RouteOutput = { wires: {}, dots: [], flags: [] };
  const gx0 = Math.floor(inp.bounds.x / G) * G, gy0 = Math.floor(inp.bounds.y / G) * G;
  const W = Math.ceil(inp.bounds.w / G) + 2, H = Math.ceil(inp.bounds.h / G) + 2;
  const N = W * H;
  const idxOf = (x: number, y: number) => ((y - gy0) / G) * W + (x - gx0) / G;
  const inb = (x: number, y: number) => x >= gx0 && y >= gy0 && (x - gx0) / G < W && (y - gy0) / G < H;
  const xOf = (i: number) => gx0 + (i % W) * G, yOf = (i: number) => gy0 + Math.floor(i / W) * G;

  const nets = new Map<string, NetState>();
  const getNet = (name: string, rail = false): NetState => {
    let n = nets.get(name);
    if (!n) { n = { name, id: nets.size, pins: [], tree: new Set(), edges: new Map(), cross: 0, rail }; nets.set(name, n); }
    return n;
  };
  for (const r of inp.rails) getNet(r.net, true);
  for (const p of inp.pins) getNet(p.net).pins.push(p);

  if (inp.ignoreRoute) {
    for (const n of nets.values()) if (n.pins.filter((p) => p.routed).length >= 2 || n.rail) flagNet(n, out);
    return out;
  }

  const blocked = new Uint8Array(N);
  const reserved = new Int32Array(N).fill(-1);
  const ax = [new Int32Array(N).fill(-1), new Int32Array(N).fill(-1)];
  for (const o of inp.obstacles) {
    const x0 = Math.floor(o.x / G) * G, x1 = Math.ceil((o.x + o.w) / G) * G, y0 = Math.floor(o.y / G) * G, y1 = Math.ceil((o.y + o.h) / G) * G;
    for (let y = y0; y <= y1; y += G) for (let x = x0; x <= x1; x += G) if (inb(x, y)) blocked[idxOf(x, y)] = 1;
  }
  const access = new Map<Pin, number>();
  for (const p of inp.pins) {
    const n = nets.get(p.net)!;
    if (!inb(p.x, p.y) || (p.x - gx0) % G !== 0 || (p.y - gy0) % G !== 0) continue;
    const pi = idxOf(p.x, p.y);
    const d = DIR_OF[p.dir];
    const ax1 = p.x + DX[d]! * G, ay1 = p.y + DY[d]! * G;
    blocked[pi] = 0; reserved[pi] = n.id;
    if (inb(ax1, ay1)) { const ai = idxOf(ax1, ay1); blocked[ai] = 0; reserved[ai] = n.id; access.set(p, ai); }
  }
  for (const r of inp.rails) {
    const n = nets.get(r.net)!;
    const y = Math.round(r.y / G) * G;
    for (let x = Math.ceil(r.x1 / G) * G; x <= r.x2; x += G) {
      if (!inb(x, y)) continue;
      const i = idxOf(x, y);
      n.tree.add(i); reserved[i] = n.id; ax[0]![i] = n.id; blocked[i] = 0;
    }
  }

  const stamp = new Int32Array(N * 4).fill(0);
  const best = new Int32Array(N * 4);
  const parent = new Int32Array(N * 4);
  let cur = 0;

  const search = (n: NetState, start: number, startDir: number, goals: Set<number>, maxCost: number, maxExp: number): number[] | null => {
    cur++;
    let gx1 = Infinity, gx2 = -Infinity, gy1 = Infinity, gy2 = -Infinity;
    for (const g of goals) { const x = g % W, y = Math.floor(g / W); gx1 = Math.min(gx1, x); gx2 = Math.max(gx2, x); gy1 = Math.min(gy1, y); gy2 = Math.max(gy2, y); }
    const hOf = (i: number) => {
      const x = i % W, y = Math.floor(i / W);
      return Math.max(gx1 - x, 0, x - gx2) + Math.max(gy1 - y, 0, y - gy2);
    };
    const heap = new Heap();
    const s0 = start * 4 + startDir;
    stamp[s0] = cur; best[s0] = 0; parent[s0] = -1;
    heap.push(hOf(start), s0);
    let exp = 0;
    while (heap.size > 0) {
      const s = heap.pop();
      const i = s >> 2, d = s & 3;
      const g = best[s]!;
      if (i !== start && goals.has(i)) {
        const path: number[] = [];
        for (let q = s, guard = 0; q !== -1; q = parent[q]!) { path.push(q >> 2); if (++guard > N * 4) return null; }
        return path.reverse();
      }
      if (++exp > maxExp) return null;
      const x = i % W, y = Math.floor(i / W);
      for (let d2 = 0; d2 < 4; d2++) {
        if (d2 === ((d + 2) & 3)) continue;
        if (i === start && d2 !== startDir) continue;
        const nx = x + DX[d2]!, ny = y + DY[d2]!;
        if (nx < 0 || ny < 0 || nx >= W || ny >= H) continue;
        const m = ny * W + nx;
        if (blocked[m] || (reserved[m]! >= 0 && reserved[m] !== n.id)) continue;
        const a2 = d2 & 1 ? 1 : 0;
        const u = ax[a2]!;
        if ((u[i]! >= 0 && u[i] !== n.id) || (u[m]! >= 0 && u[m] !== n.id)) continue;
        let c = 1 + (d2 !== d ? BEND : 0);
        const o = ax[1 - a2]![m]!;
        if (o >= 0 && o !== n.id) c += CROSS;
        // keep clear of foreign wires and symbols
        let near = 0;
        for (let k = 0; k < 4 && near < 2; k++) {
          const qx = nx + DX[k]!, qy = ny + DY[k]!;
          if (qx < 0 || qy < 0 || qx >= W || qy >= H) continue;
          const q = qy * W + qx;
          if (blocked[q] || (ax[0]![q]! >= 0 && ax[0]![q] !== n.id) || (ax[1]![q]! >= 0 && ax[1]![q] !== n.id)) near++;
        }
        c += near;
        const ng = g + c;
        if (ng > maxCost) continue;
        const ns = m * 4 + d2;
        if (stamp[ns] === cur && best[ns]! <= ng) continue;
        stamp[ns] = cur; best[ns] = ng; parent[ns] = s;
        heap.push(ng + hOf(m), ns);
      }
    }
    return null;
  };

  const commit = (n: NetState, path: number[]) => {
    for (let k = 0; k + 1 < path.length; k++) {
      const a = path[k]!, b = path[k + 1]!;
      const horiz = Math.floor(a / W) === Math.floor(b / W);
      const axis = horiz ? 0 : 1;
      if (ax[1 - axis]![b]! >= 0 && ax[1 - axis]![b] !== n.id) n.cross++;
      ax[axis]![a] = n.id; ax[axis]![b] = n.id;
      const lo = Math.min(a, b), hi = Math.max(a, b);
      n.edges.set(lo * N + hi, [lo, hi]);
      n.tree.add(a); n.tree.add(b);
    }
  };
  const rip = (n: NetState) => {
    for (const [a, b] of n.edges.values()) {
      for (const q of [a, b]) { if (ax[0]![q] === n.id && !n.rail) ax[0]![q] = -1; if (ax[1]![q] === n.id) ax[1]![q] = -1; }
    }
    n.edges.clear(); n.tree.clear(); n.cross = 0;
  };

  const routable = (n: NetState) => n.pins.filter((p) => p.routed && access.has(p));
  const hpwl = (n: NetState) => {
    const ps = routable(n);
    if (ps.length === 0) return 0;
    return Math.max(...ps.map((p) => p.x)) - Math.min(...ps.map((p) => p.x)) + Math.max(...ps.map((p) => p.y)) - Math.min(...ps.map((p) => p.y));
  };
  const connectPin = (n: NetState, p: Pin, maxCost: number, maxExp: number): boolean => {
    const pi = idxOf(p.x, p.y);
    const path = search(n, pi, DIR_OF[p.dir], n.tree, maxCost, maxExp);
    if (!path) return false;
    commit(n, path);
    return true;
  };

  const railNets = [...nets.values()].filter((n) => n.rail);
  const sigNets = [...nets.values()].filter((n) => !n.rail && routable(n).length >= 2).sort((a, b) => hpwl(a) - hpwl(b) || (a.name < b.name ? -1 : 1));
  const failed: NetState[] = [];

  for (const n of railNets) {
    for (const p of [...routable(n)].sort((a, b) => a.x - b.x || a.y - b.y)) {
      const rail = inp.rails.find((r) => r.net === n.name)!;
      const stubOk = (rail.side === "top" ? p.dir === "u" : p.dir === "d");
      if (!stubOk && p.dir !== "l" && p.dir !== "r") { p.flag = true; continue; }
      const before = new Set(n.tree);
      if (!connectPin(n, p, 34, 4000)) { p.flag = true; for (const t of n.tree) if (!before.has(t)) n.tree.delete(t); }
    }
  }
  for (const n of sigNets) {
    const ps = routable(n);
    const todo = [...ps].sort((a, b) => a.x - b.x || a.y - b.y);
    const root = todo.shift()!;
    const ri = idxOf(root.x, root.y), ra = access.get(root)!;
    commit(n, [ri, ra]);
    let ok = true;
    while (todo.length > 0 && ok) {
      // nearest remaining pin to the tree (manhattan, via access nodes)
      let bi = 0, bd = Infinity;
      todo.forEach((p, k) => {
        const ai = access.get(p)!;
        let d = Infinity;
        for (const t of n.tree) d = Math.min(d, Math.abs((t % W) - (ai % W)) + Math.abs(Math.floor(t / W) - Math.floor(ai / W)));
        if (d < bd) { bd = d; bi = k; }
      });
      const p = todo.splice(bi, 1)[0]!;
      ok = connectPin(n, p, 400, 60000);
    }
    const len = n.edges.size * G;
    const limit = 900 + Math.max(0, ps.length - 3) * 150;
    if (!ok || len > limit || n.cross > 3) { rip(n); failed.push(n); }
  }

  // ---- results -------------------------------------------------------------------------------
  const flagPins = (n: NetState, pins: Pin[]) => {
    for (const p of pins) { p.flag = true; p.routed = false; out.flags.push({ net: n.name, x: p.x, y: p.y, dir: p.dir }); }
  };
  for (const n of failed) flagPins(n, routable(n).filter((p) => p.dev !== null));
  for (const n of nets.values()) {
    if (failed.includes(n)) continue;
    if (n.rail) {
      for (const p of n.pins) if (p.flag) flagPins(n, [p]);
      for (const p of routable(n)) if (!p.flag) p.routed = n.edges.size > 0;
    } else if (n.edges.size > 0) for (const p of routable(n)) p.routed = true;
    if (n.edges.size === 0) continue;
    const segs: WireSeg[] = [];
    const hor = new Map<number, Array<[number, number]>>(), ver = new Map<number, Array<[number, number]>>();
    const deg = new Map<number, number>();
    for (const [a, b] of n.edges.values()) {
      deg.set(a, (deg.get(a) ?? 0) + 1); deg.set(b, (deg.get(b) ?? 0) + 1);
      if (Math.floor(a / W) === Math.floor(b / W)) { const y = yOf(a); hor.set(y, [...(hor.get(y) ?? []), [xOf(a), xOf(b)]]); }
      else { const x = xOf(a); ver.set(x, [...(ver.get(x) ?? []), [yOf(a), yOf(b)]]); }
    }
    const merge = (m: Map<number, Array<[number, number]>>, horiz: boolean) => {
      for (const k of [...m.keys()].sort((a, b) => a - b)) {
        const l = m.get(k)!.sort((a, b) => a[0] - b[0]);
        let [s, e] = l[0]!;
        for (let q = 1; q < l.length; q++) {
          const [s2, e2] = l[q]!;
          if (s2 <= e) e = Math.max(e, e2);
          else { segs.push(horiz ? [s, k, e, k] : [k, s, k, e]); [s, e] = [s2, e2]; }
        }
        segs.push(horiz ? [s, k, e, k] : [k, s, k, e]);
      }
    };
    merge(hor, true); merge(ver, false);
    out.wires[n.name] = segs;
    for (const [i, d] of [...deg.entries()].sort((a, b) => a[0] - b[0])) if (d >= 3) out.dots.push({ net: n.name, x: xOf(i), y: yOf(i) });
  }
  return out;
}

function flagNet(n: NetState, out: RouteOutput) {
  for (const p of n.pins) if (p.routed && p.dev !== null) { p.flag = true; p.routed = false; out.flags.push({ net: n.name, x: p.x, y: p.y, dir: p.dir }); }
}
