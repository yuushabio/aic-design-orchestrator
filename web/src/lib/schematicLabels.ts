/**
 * Net labels for the schematic viewer: one label per net whose name is not already drawn (ports and rails carry
 * their names, flags carry the name of the net they stand for). Pure geometry, no React.
 *
 * A wired net gets its name beside a wire segment: a horizontal one that is long enough for the text, with the
 * text just above it, else below, else beside a vertical segment, else at a pin. The first candidate that overlaps
 * nothing (device bodies and labels, port symbols, rail and flag names, other wires, labels placed before) wins;
 * when every candidate collides, the one with the smallest overlap is used. A net without a wire and without a flag
 * (a single pin, e.g. an undeclared input of a flat netlist) is labelled at its pin with a short stub.
 */
import { rectsOverlap, type Dir, type Pin, type Rect, type Schematic, type WireSeg } from "./schematic";

export const NET_LABEL_FONT = 9.5;
/** Approximate glyph width of the monospace label font at NET_LABEL_FONT px, and the label line height. */
const CH = 5.9;
const H = 10;
/** Distance between a wire (or pin) and the label box. */
const GAP = 3;
/** Length of the stub drawn from a pin to a pin-attached label. */
const STUB = 10;

export type NetLabel = {
  net: string;
  text: string;
  x: number;
  y: number;
  anchor: "start" | "middle" | "end";
  /** The text's footprint (for tests and to keep later labels away). */
  box: Rect;
  /** Auto-generated name (net1, N001, 12): drawn muted. */
  auto: boolean;
  /** Pin-attached label (net without a wire): a short line from the pin to the text. */
  stub: WireSeg | null;
  /** True when the label overlaps nothing on the drawing. */
  clean: boolean;
};

/** Names a netlister or schematic tool made up: net1, _net3, N001, node7, plain numbers. */
export const isAutoNetName = (n: string): boolean => /^(net|_net|n|node|_n)?\d+$/i.test(n);

type Cand = { x: number; y: number; anchor: NetLabel["anchor"]; box: Rect; stub: WireSeg | null };

const pad = (r: Rect, p: number): Rect => ({ x: r.x - p, y: r.y - p, w: r.w + 2 * p, h: r.h + 2 * p });
const segRect = (w: WireSeg): Rect => w[1] === w[3]
  ? { x: Math.min(w[0], w[2]), y: w[1] - 0.5, w: Math.abs(w[2] - w[0]), h: 1 }
  : { x: w[0] - 0.5, y: Math.min(w[1], w[3]), w: 1, h: Math.abs(w[3] - w[1]) };
const overlapArea = (a: Rect, b: Rect): number => {
  if (!rectsOverlap(a, b)) return 0;
  return (Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x)) * (Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y));
};
const textBox = (x: number, baseline: number, anchor: NetLabel["anchor"], w: number, h: number): Rect => ({
  x: anchor === "start" ? x : anchor === "end" ? x - w : x - w / 2, y: baseline - h + 2, w, h,
});

/** Footprint of a rail name as SchematicSvg draws it (11 px bold, at the left end of the rail). */
function railNameBox(r: Schematic["rails"][number], name: string): Rect {
  return textBox(r.x1, r.side === "top" ? r.y - 7 : r.y + 15, "start", name.length * 6.8 + 2, 11);
}
/** Footprint of a flag name as SchematicSvg draws it (9.5 px, STUB-like offsets per direction). */
function flagNameBox(f: Schematic["flags"][number], name: string): Rect {
  const w = name.length * 5.9 + 2;
  if (f.dir === "u") return textBox(f.x, f.y - 16, "middle", w, 10);
  if (f.dir === "d") return textBox(f.x, f.y + 22, "middle", w, 10);
  if (f.dir === "l") return textBox(f.x - 16, f.y + 3, "end", w, 10);
  return textBox(f.x + 16, f.y + 3, "start", w, 10);
}

/** Candidate at a pin, outward in the pin's direction, with a stub. */
function pinCand(p: Pin, w: number): Cand {
  const d: Dir = p.dir;
  if (d === "u") { const by = p.y - STUB; return { x: p.x, y: by - GAP - 2, anchor: "middle", box: textBox(p.x, by - GAP - 2, "middle", w, H), stub: [p.x, p.y, p.x, by] }; }
  if (d === "d") { const by = p.y + STUB; return { x: p.x, y: by + GAP + H - 2, anchor: "middle", box: textBox(p.x, by + GAP + H - 2, "middle", w, H), stub: [p.x, p.y, p.x, by] }; }
  if (d === "l") { const bx = p.x - STUB; return { x: bx - GAP, y: p.y + 3, anchor: "end", box: textBox(bx - GAP, p.y + 3, "end", w, H), stub: [p.x, p.y, bx, p.y] }; }
  const bx = p.x + STUB;
  return { x: bx + GAP, y: p.y + 3, anchor: "start", box: textBox(bx + GAP, p.y + 3, "start", w, H), stub: [p.x, p.y, bx, p.y] };
}

/** Candidates along the wires of a net: horizontal segments (longest first, above then below), then vertical ones. */
function wireCands(segs: WireSeg[], w: number): Cand[] {
  const out: Cand[] = [];
  const hor = segs.filter((s) => s[1] === s[3] && s[0] !== s[2]).map((s) => ({ s, len: Math.abs(s[2] - s[0]) }));
  const ver = segs.filter((s) => s[0] === s[2] && s[1] !== s[3]).map((s) => ({ s, len: Math.abs(s[3] - s[1]) }));
  // segments that fit the whole text first, then by length
  hor.sort((a, b) => Number(b.len >= w + 4) - Number(a.len >= w + 4) || b.len - a.len);
  ver.sort((a, b) => b.len - a.len);
  for (const { s, len } of hor) {
    const x0 = Math.min(s[0], s[2]), x1 = Math.max(s[0], s[2]), y = s[1];
    const xs = len >= w + 4 ? [(x0 + x1) / 2, x0 + 2 + w / 2, x1 - 2 - w / 2] : [(x0 + x1) / 2];
    for (const above of [true, false]) for (const cx of xs) {
      const base = above ? y - GAP - 2 : y + GAP + H - 2;
      out.push({ x: cx, y: base, anchor: "middle", box: textBox(cx, base, "middle", w, H), stub: null });
    }
  }
  for (const { s, len } of ver) {
    const y0 = Math.min(s[1], s[3]), y1 = Math.max(s[1], s[3]), x = s[0];
    const ys = len >= 3 * H ? [(y0 + y1) / 2, y0 + H, y1 - H] : [(y0 + y1) / 2];
    for (const cy of ys) for (const right of [true, false]) {
      const tx = right ? x + GAP + 1 : x - GAP - 1, anchor = right ? "start" : "end";
      out.push({ x: tx, y: cy + 3, anchor, box: textBox(tx, cy + 3, anchor, w, H), stub: null });
    }
  }
  return out;
}

export type NetLabelOptions = {
  /** Also label nets that a port or rail already names. Default false. */
  named?: boolean;
};

export function placeNetLabels(s: Schematic, opts: NetLabelOptions = {}): NetLabel[] {
  const nameOf = (net: string) => s.netNames[net] ?? net;
  const named = new Set<string>();
  if (!opts.named) { for (const q of s.ports) named.add(q.net); for (const r of s.rails) named.add(r.net); }
  const flagged = new Set(s.flags.map((f) => f.net));

  const fixed: Rect[] = [];
  for (const d of s.devices) { fixed.push(pad(d.body, 2)); if (d.labelBox) fixed.push(d.labelBox); }
  for (const q of s.ports) fixed.push(pad(q.body, 2));
  for (const r of s.rails) { fixed.push(railNameBox(r, nameOf(r.net))); fixed.push(pad(segRect([r.x1, r.y, r.x2, r.y]), 1)); }
  for (const f of s.flags) fixed.push(flagNameBox(f, nameOf(f.net)));
  const wireRects: Rect[] = [];
  for (const segs of Object.values(s.wires)) for (const w of segs) wireRects.push(segRect(w));

  // pins per net, device pins only (port pins are named by the port); a tied bulk is not drawn
  const pinsOf = new Map<string, Pin[]>();
  for (const d of s.devices) for (const p of d.pins) {
    if (d.bulkTied && p.term === "B") continue;
    if (p.nc) continue; // an unconnected terminal has no net to name
    const l = pinsOf.get(p.net) ?? [];
    l.push(p);
    pinsOf.set(p.net, l);
  }

  const nets = new Set<string>([...Object.keys(s.wires), ...pinsOf.keys()]);
  const order = [...nets].filter((n) => !named.has(n)).sort((a, b) => {
    // wired nets first (they have the better places), longest wires first, then by name for determinism
    const la = (s.wires[a] ?? []).reduce((t, w) => t + Math.abs(w[2] - w[0]) + Math.abs(w[3] - w[1]), 0);
    const lb = (s.wires[b] ?? []).reduce((t, w) => t + Math.abs(w[2] - w[0]) + Math.abs(w[3] - w[1]), 0);
    return lb - la || (a < b ? -1 : a > b ? 1 : 0);
  });

  const placed: NetLabel[] = [];
  for (const net of order) {
    const segs = s.wires[net] ?? [];
    const pins = pinsOf.get(net) ?? [];
    if (segs.length === 0 && flagged.has(net)) continue; // every drawn pin carries a flag with the name
    const text = nameOf(net);
    const w = text.length * CH + 2;
    const cands: Cand[] = wireCands(segs, w);
    if (cands.length === 0) {
      // no wire: the pins that would have been routed first, then whatever else is on the net (a bulk)
      const ps = [...pins].sort((a, b) => Number(b.routed || b.flag) - Number(a.routed || a.flag) || a.x - b.x || a.y - b.y);
      for (const p of ps) cands.push(pinCand(p, w));
    } else {
      for (const p of pins.filter((q) => q.routed)) cands.push(pinCand(p, w));
    }
    if (cands.length === 0) continue;
    let best: Cand | null = null, bestArea = Infinity;
    for (const c of cands) {
      let area = 0;
      for (const r of fixed) { area += overlapArea(c.box, r); if (area >= bestArea) break; }
      if (area < bestArea) for (const r of wireRects) { area += overlapArea(c.box, r); if (area >= bestArea) break; }
      if (area < bestArea) for (const l of placed) { area += overlapArea(c.box, pad(l.box, 1)); if (area >= bestArea) break; }
      if (area < bestArea) { best = c; bestArea = area; }
      if (area === 0) break;
    }
    if (!best) continue;
    placed.push({ net, text, x: best.x, y: best.y, anchor: best.anchor, box: best.box, auto: isAutoNetName(text), stub: best.stub, clean: bestArea === 0 });
  }
  return placed;
}
