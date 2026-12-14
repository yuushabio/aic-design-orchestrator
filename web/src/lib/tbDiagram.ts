/**
 * Layout of the testbench wiring diagram: the circuit under test as a box, its ports as pins, the sources and loads
 * the generated bench puts on them as chips in a chain to ground (or to an internal node), feedback elements as a
 * route between two pins. Pure geometry from `TbWiring` (the server describes the bench, this draws it).
 */
import type { TbPart, TbPin, TbWiring } from "../api/sim";

export type Pt = [number, number];
export type Chip = { x: number; y: number; w: number; h: number; kind: string; text: string; note: string };
export type Pin = { port: string; role: string; side: string; x: number; y: number };
export type Label = { x: number; y: number; text: string; anchor: "start" | "middle" | "end"; dim?: boolean };
export type Scene = {
  w: number; h: number;
  dut: { x: number; y: number; w: number; h: number; label: string };
  pins: Pin[]; chips: Chip[]; wires: Pt[][]; grounds: { x: number; y: number }[]; labels: Label[];
  /** Probe elements (VCVS helper nodes) in words, and parts the drawing leaves to the list. */
  probes: string[];
};

const ROW = 32, CHIP_H = 22, GAP = 14, MARGIN = 14, CHAR = 6.1, PAD = 10;
const SIDE_ORDER = ["input+", "input", "input-", "bias_v", "bias_i", "clock", "enable", "output", "output-", "extra", "net", "supply", "ground"];
const chipW = (text: string): number => Math.round(PAD * 2 + 12 + text.length * CHAR);

type Branch = { parts: TbPart[]; end: string };

/** Everything hanging on `port`: each part starts a branch that follows internal nodes until ground (or a dead end). */
function branches(port: string, parts: TbPart[], ports: Set<string>): Branch[] {
  const other = (p: TbPart, n: string): string => (p.a === n ? p.b : p.a);
  const touching = (n: string, used: Set<TbPart>): TbPart[] => parts.filter((p) => p.kind !== "e" && !used.has(p) && (p.a === n || p.b === n));
  const out: Branch[] = [];
  for (const first of touching(port, new Set())) {
    if (ports.has(other(first, port))) continue; // a link between two ports
    const used = new Set<TbPart>([first]);
    const chain = [first];
    let cur = other(first, port);
    while (cur !== "0" && !ports.has(cur)) {
      const next = touching(cur, used).find((p) => !ports.has(other(p, cur)) || other(p, cur) === "0");
      if (!next) break;
      used.add(next); chain.push(next); cur = other(next, cur);
    }
    out.push({ parts: chain, end: cur === "0" ? "" : cur });
  }
  return out;
}

/** Passives carry their kind in the label ("C 100f"); sources get a V / I in front of their values. */
const chipText = (p: TbPart): string => (p.kind === "v" || p.kind === "i" ? `${p.kind.toUpperCase()} ${p.label}` : p.label);

export function buildScene(w: TbWiring, top: string): Scene {
  const ports = new Set(w.pins.map((p) => p.port));
  const bySide = (side: string): TbPin[] => w.pins.filter((p) => p.side === side).sort((a, b) => SIDE_ORDER.indexOf(a.role) - SIDE_ORDER.indexOf(b.role));
  const left = bySide("left"), right = bySide("right"), tops = bySide("top"), bottoms = bySide("bottom");
  const bs = new Map(w.pins.map((p) => [p.port, branches(p.port, w.parts, ports)] as const));
  const rowsOf = (p: TbPin): number => Math.max(1, bs.get(p.port)?.length ?? 0);
  const sideW = (pins: TbPin[]): number => Math.max(0, ...pins.flatMap((p) => (bs.get(p.port) ?? []).map((b) => b.parts.reduce((s, c) => s + GAP + chipW(chipText(c)), 0) + GAP + (b.end ? b.end.length * CHAR : 14))));
  const leftW = sideW(left), rightW = sideW(right);
  const links = w.parts.filter((p) => p.kind !== "e" && ports.has(p.a) && ports.has(p.b));
  const probes = w.parts.filter((p) => p.kind === "e").map((p) => (p.note ? p.note.replace(/^probe: /, "") : p.label));

  const vertical = (pins: TbPin[]): number => pins.reduce((s, p) => s + Math.max(...(bs.get(p.port) ?? []).map((b) => chipW(b.parts.map(chipText).join(" "))), 80) + GAP, 0);
  const dutW = Math.max(210, vertical(tops), vertical(bottoms));
  const rowsL = left.reduce((s, p) => s + rowsOf(p), 0), rowsR = right.reduce((s, p) => s + rowsOf(p), 0);
  const dutH = Math.max(rowsL, rowsR, 2) * ROW + 34;
  const topH = tops.length ? 74 : 20, botH = bottoms.length ? 74 : 20;
  const x0 = MARGIN + leftW + 20, y0 = MARGIN + topH;
  const sc: Scene = { w: 0, h: 0, dut: { x: x0, y: y0, w: dutW, h: dutH, label: top }, pins: [], chips: [], wires: [], grounds: [], labels: [], probes };

  const side = (pins: TbPin[], dir: -1 | 1) => {
    let row = 0;
    for (const p of pins) {
      const bl = bs.get(p.port) ?? [];
      const n = Math.max(1, bl.length);
      const ys = Array.from({ length: n }, (_, k) => y0 + 22 + (row + k) * ROW + ROW / 2);
      const py = (ys[0]! + ys[n - 1]!) / 2;
      const tipX = dir < 0 ? x0 : x0 + dutW;
      const busX = tipX + dir * 18;
      sc.pins.push({ port: p.port, role: p.role, side: p.side, x: tipX, y: py });
      sc.wires.push([[tipX, py], [busX, py]]);
      if (n > 1) sc.wires.push([[busX, ys[0]!], [busX, ys[n - 1]!]]);
      bl.forEach((b, k) => {
        const y = ys[k]!;
        let cx = busX;
        sc.wires.push([[busX, py], [busX, y]]);
        for (const c of b.parts) {
          const t = chipText(c), cw = chipW(t);
          const start = cx + dir * GAP;
          const x = dir < 0 ? start - cw : start;
          sc.wires.push([[cx, y], [start, y]]);
          sc.chips.push({ x, y: y - CHIP_H / 2, w: cw, h: CHIP_H, kind: c.kind, text: t, note: c.note });
          cx = dir < 0 ? x : x + cw;
        }
        const endX = cx + dir * GAP;
        sc.wires.push([[cx, y], [endX, y]]);
        if (b.end) sc.labels.push({ x: endX + dir * 4, y: y + 4, text: b.end, anchor: dir < 0 ? "end" : "start", dim: true });
        else sc.grounds.push({ x: endX, y });
      });
      row += n;
    }
  };
  side(left, -1);
  side(right, 1);

  const vside = (pins: TbPin[], up: boolean) => {
    const widths = pins.map((p) => Math.max(...(bs.get(p.port) ?? []).map((b) => chipW(b.parts.map(chipText).join(" "))), 80));
    const total = widths.reduce((s, v) => s + v + GAP, -GAP);
    let cx = x0 + (dutW - total) / 2;
    pins.forEach((p, i) => {
      const px = cx + widths[i]! / 2;
      cx += widths[i]! + GAP;
      const edgeY = up ? y0 : y0 + dutH;
      sc.pins.push({ port: p.port, role: p.role, side: p.side, x: px, y: edgeY });
      const b = (bs.get(p.port) ?? [])[0];
      const dir = up ? -1 : 1;
      const chipY = edgeY + dir * 18;
      sc.wires.push([[px, edgeY], [px, chipY]]);
      if (b) {
        const t = b.parts.map(chipText).join(" | "), cw = chipW(t);
        sc.chips.push({ x: px - cw / 2, y: up ? chipY - CHIP_H : chipY, w: cw, h: CHIP_H, kind: b.parts[0]!.kind, text: t, note: b.parts.map((c) => c.note).filter(Boolean).join("; ") });
        const gy = chipY + dir * (CHIP_H + 14);
        sc.wires.push([[px, chipY + dir * CHIP_H], [px, gy]]);
        if (b.end) sc.labels.push({ x: px, y: gy + (up ? -4 : 12), text: b.end, anchor: "middle", dim: true });
        else sc.grounds.push({ x: px, y: gy });
      }
    });
  };
  vside(tops, true);
  vside(bottoms, false);

  // routes of the elements joining two ports, below the box
  let ry = y0 + dutH + (bottoms.length ? 74 : 8) + 14;
  const pinOf = (port: string): Pin | undefined => sc.pins.find((q) => q.port === port);
  for (const l of links) {
    const a = pinOf(l.a), b = pinOf(l.b);
    if (!a || !b) continue;
    const xa = a.side === "right" ? a.x + 18 + 24 : a.x - 18 - 24, xb = b.side === "right" ? b.x + 18 + 24 : b.x - 18 - 24;
    sc.wires.push([[a.x, a.y], [xa, a.y], [xa, ry], [xb, ry], [xb, b.y], [b.x, b.y]]);
    const t = chipText(l), cw = chipW(t), mid = (xa + xb) / 2;
    sc.chips.push({ x: mid - cw / 2, y: ry - CHIP_H / 2, w: cw, h: CHIP_H, kind: l.kind, text: t, note: l.note });
    ry += ROW;
  }
  const maxX = Math.max(x0 + dutW + rightW + 20, ...sc.chips.map((c) => c.x + c.w), ...sc.wires.flat().map((p) => p[0]));
  const minX = Math.min(x0 - leftW - 20, ...sc.chips.map((c) => c.x), ...sc.wires.flat().map((p) => p[0]));
  const dx = MARGIN - minX; // everything moves right when chips or routes reach beyond the margin
  if (dx !== 0) {
    sc.dut.x += dx;
    for (const o of [...sc.pins, ...sc.chips, ...sc.grounds, ...sc.labels]) o.x += dx;
    sc.wires = sc.wires.map((w) => w.map(([x, y]): Pt => [x + dx, y]));
  }
  sc.w = Math.ceil(maxX + dx + MARGIN);
  sc.h = Math.ceil(Math.max(ry, y0 + dutH + botH) + MARGIN);
  return sc;
}
