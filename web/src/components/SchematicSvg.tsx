import type { ReactNode } from "react";
import { symbolFrame, type Dir, type Placed, type Pin, type PortPlaced, type Rect, type Schematic } from "../lib/schematic";
import { wirePins } from "../lib/schematicEdit";
import { NET_LABEL_FONT, type NetLabel } from "../lib/schematicLabels";

export type Palette = { bg: string; ink: string; dim: string; wire: string; rail: string; hot: string; sel: string; flag: string; net: string; netAuto: string; fill: string; gridMinor: string; gridMajor: string };
/** "white" and "dark" canvas themes: symbols, wires and grid colours. `net`/`netAuto` are the net labels (named / auto-generated nets). */
export const LIGHT: Palette = { bg: "#ffffff", ink: "#1b2230", dim: "#5b6577", wire: "#1a7f4b", rail: "#2a5bd7", hot: "#e8590c", sel: "#2a5bd7", flag: "#8a45c9", net: "#6741d9", netAuto: "#7b74a6", fill: "#f4f6fb", gridMinor: "#d5dae3", gridMajor: "#aab3c2" };
export const DARK: Palette = { bg: "#12151b", ink: "#e4e8ef", dim: "#9aa5b8", wire: "#4fd1a1", rail: "#6b97ff", hot: "#ffa94d", sel: "#6b97ff", flag: "#c39bff", net: "#b7a3ff", netAuto: "#8a86ad", fill: "#232a36", gridMinor: "#2b3340", gridMajor: "#434e60" };

const FONT = "ui-monospace, Menlo, Consolas, monospace";

/** Selection keys of the edit mode: `dev:<id>`, `port:<name>`, `net:<net>`, `seg:<net>:<index>`, `pin:<pin id>`. */
export type SelKey = string;
export const selKey = {
  dev: (id: string) => `dev:${id}`,
  port: (name: string) => `port:${name}`,
  net: (net: string) => `net:${net}`,
  seg: (net: string, i: number) => `seg:${net}:${i}`,
  pin: (id: string) => `pin:${id}`,
};

/** What the edit mode overlays on the drawing. */
export type EditOverlay = {
  selected: Set<SelKey>;
  /** Devices / ports being dragged, drawn displaced by (dx, dy) until the drop. */
  ghost: { dx: number; dy: number; devs: Set<string>; ports: Set<string> } | null;
  /** Rubber-band wire from a pin to the pointer, and the net it would connect to. */
  wire: { x1: number; y1: number; x2: number; y2: number; target: string | null } | null;
  box: Rect | null;
};

function arrowAt(p0: [number, number], p1: [number, number], t: number, forward: boolean, color: string): ReactNode {
  const dx = p1[0] - p0[0], dy = p1[1] - p0[1];
  const len = Math.hypot(dx, dy);
  const ux = (forward ? dx : -dx) / len, uy = (forward ? dy : -dy) / len;
  const cx = p0[0] + dx * t, cy = p0[1] + dy * t;
  const tip = [cx + ux * 4, cy + uy * 4], bx = cx - ux * 4, by = cy - uy * 4;
  const nx = -uy * 3.5, ny = ux * 3.5;
  return <polygon points={`${tip[0]},${tip[1]} ${bx + nx},${by + ny} ${bx - nx},${by - ny}`} fill={color} stroke="none" />;
}

function MosSymbol({ p, c }: { p: Placed; c: Palette }) {
  const pmos = p.type === "pmos";
  return (
    <g fill="none" stroke={c.ink} strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round">
      <path d={pmos ? "M0 40H12" : "M0 40H18"} />
      {pmos && <circle cx={15} cy={40} r={3} fill={c.bg} />}
      <path d="M18 18V62" />
      <path d="M25 18V28M25 34V46M25 52V62" />
      <path d="M25 23H50V0M25 57H50V80" />
      {p.bulkTied ? <path d={pmos ? "M25 40H50M50 40V23" : "M25 40H50M50 40V57"} /> : <path d="M25 40H60" />}
      {pmos ? arrowAt([25, 40], [60, 40], 0.18, true, c.ink) : arrowAt([25, 40], [60, 40], 0.18, false, c.ink)}
    </g>
  );
}

function BjtSymbol({ p, c }: { p: Placed; c: Palette }) {
  const pnp = p.type === "pnp";
  return (
    <g fill="none" stroke={c.ink} strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round" transform={pnp ? "translate(0,80) scale(1,-1)" : undefined}>
      <path d="M0 40H22M22 18V62" />
      <path d="M22 30L50 14V0" />
      <path d="M22 50L50 66V80" />
      {arrowAt([22, 50], [50, 66], 0.72, !pnp, c.ink)}
    </g>
  );
}

function TwoTerm({ p, c }: { p: Placed; c: Palette }) {
  const t = p.type;
  const common = { fill: "none", stroke: c.ink, strokeWidth: 1.5, strokeLinecap: "round", strokeLinejoin: "round" } as const;
  // the body (substrate) stub of a 3-terminal PDK resistor / capacitor: from the left border (the pin) into the symbol
  const body = p.pins.some((q) => q.term === "B");
  if (t === "res") return <g {...common}><path d="M10 0V12L16 15L4 21L16 27L4 33L16 39L4 45L10 48V60" />{body && <path d="M0 30H10" />}</g>;
  if (t === "cap") return <g {...common}><path d="M10 0V26M0 26H20M0 34H20M10 34V60" />{body && <path d="M0 30H5V34" />}</g>;
  if (t === "ind") return <g {...common}><path d="M10 0V12a5 4.5 0 0 1 0 9a5 4.5 0 0 1 0 9a5 4.5 0 0 1 0 9a5 4.5 0 0 1 0 9V60" /></g>;
  if (t === "diode") return <g {...common} transform={p.flip ? "rotate(180 10 30)" : undefined}><path d="M10 0V22M3 22H17L10 38Z M3 38H17M10 38V60" /></g>;
  // sources
  return (
    <g {...common}>
      <path d="M10 0V20M10 40V60" />
      <circle cx={10} cy={30} r={10} fill={c.bg} />
      {t === "vsrc" ? (
        <g strokeWidth={1}><path d={p.flip ? "M7 36H13" : "M7 24H13M10 21V27"} /><path d={p.flip ? "M7 24H13M10 21V27" : "M7 36H13"} /></g>
      ) : (
        <g><path d="M10 36V24" />{arrowAt([10, 36], [10, 24], 0.5, !p.flip, c.ink)}</g>
      )}
    </g>
  );
}

const PORT_TIP = 8;
export const PORT_DIR_WORD: Record<PortPlaced["dir"], string> = { in: "input", out: "output", inout: "inout" };

/**
 * Port symbol, after xschem's ipin / opin / iopin: a pentagon whose point goes into the circuit for an input and
 * away from it for an output, a double-ended hexagon for a bidirectional pin. The pin (wire end) sits on the border
 * that faces the circuit. Returns the outline and where the name goes.
 */
export function portShape(q: Pick<PortPlaced, "body" | "side" | "dir">): { d: string; tx: number; anchor: "start" | "middle" } {
  const b = q.body, cy = b.y + b.h / 2, x0 = b.x, x1 = b.x + b.w, t = PORT_TIP;
  if (q.dir === "inout") return { d: `M${x0} ${cy}L${x0 + t} ${b.y}H${x1 - t}L${x1} ${cy}L${x1 - t} ${b.y + b.h}H${x0 + t}Z`, tx: (x0 + x1) / 2, anchor: "middle" };
  const pointRight = (q.side === "l") === (q.dir === "in");
  return pointRight
    ? { d: `M${x0} ${b.y}H${x1 - t}L${x1} ${cy}L${x1 - t} ${b.y + b.h}H${x0}Z`, tx: x0 + 6, anchor: "start" }
    : { d: `M${x1} ${b.y}H${x0 + t}L${x0} ${cy}L${x0 + t} ${b.y + b.h}H${x1}Z`, tx: x0 + t + 4, anchor: "start" };
}

export function portTitle(q: Pick<PortPlaced, "name" | "dir" | "inferred">): string {
  return `${q.name}: ${PORT_DIR_WORD[q.dir]}${q.inferred ? " (inferred from the connections)" : " (declared)"}`;
}

function pinLabelPos(side: Dir, pin: Pin): { x: number; y: number; anchor: "start" | "end" | "middle" } {
  if (side === "l") return { x: pin.x + 5, y: pin.y + 3, anchor: "start" };
  if (side === "r") return { x: pin.x - 5, y: pin.y + 3, anchor: "end" };
  return { x: pin.x, y: side === "u" ? pin.y + 12 : pin.y - 6, anchor: "middle" };
}

/** The transform that puts a symbol drawn in its unrotated frame onto the placed body (mirror, then rotation). */
export function symbolTransform(p: Placed): string {
  const f = symbolFrame(p);
  const base = p.mirror ? `translate(${f.x + f.w},${f.y}) scale(-1,1)` : `translate(${f.x},${f.y})`;
  if (p.rot === 0) return base;
  const cx = p.body.x + p.body.w / 2, cy = p.body.y + p.body.h / 2;
  return `rotate(${p.rot} ${cx} ${cy}) ${base}`;
}

export function SchematicSvg({ s, c, hotNet, selected, onDevice, labels = [], edit }: {
  s: Schematic; c: Palette; hotNet: string | null; selected: string | null;
  onDevice?: { enter: (id: string) => void; leave: () => void; click: (id: string) => void; netEnter: (net: string) => void; netLeave: () => void };
  /** Net labels to draw (see placeNetLabels); none when the toggle is off. */
  labels?: NetLabel[];
  /** Edit-mode overlays: selection, pin handles, drag ghosts. */
  edit?: EditOverlay;
}) {
  const pinsOfNet = new Map<string, Pin[]>();
  const add = (p: Pin) => { const l = pinsOfNet.get(p.net) ?? []; l.push(p); pinsOfNet.set(p.net, l); };
  s.devices.forEach((d) => d.pins.forEach((p) => { if (!(d.bulkTied && p.term === "B")) add(p); }));
  s.ports.forEach((q) => add(q.pin));
  const dim = (net: string) => (hotNet !== null && hotNet !== net ? 0.3 : 1);
  const hot = (net: string) => hotNet === net;
  const nets = Object.keys(s.wires).sort();
  const sel = edit?.selected ?? new Set<string>();
  const isSel = (k: string) => sel.has(k);
  const netSel = (net: string) => isSel(selKey.net(net));
  const ghostOf = (devId: string | null, port: string | null): string | undefined => {
    const g = edit?.ghost;
    if (!g) return undefined;
    if ((devId && g.devs.has(devId)) || (port && g.ports.has(port))) return `translate(${g.dx},${g.dy})`;
    return undefined;
  };
  const wireTarget = edit?.wire?.target ?? null;
  return (
    <>
      {s.rails.map((r) => {
        const on = hot(r.net) || netSel(r.net) || wireTarget === r.net;
        return (
          <g key={`rail-${r.net}`} opacity={dim(r.net)} data-rail={r.net} onMouseEnter={() => onDevice?.netEnter(r.net)} onMouseLeave={() => onDevice?.netLeave()}>
            <line x1={r.x1} y1={r.y} x2={r.x2} y2={r.y} stroke={on ? c.hot : c.rail} strokeWidth={on ? 3.5 : 2.5} />
            <line x1={r.x1} y1={r.y} x2={r.x2} y2={r.y} stroke="transparent" strokeWidth={12} />
            <text x={r.x1} y={r.side === "top" ? r.y - 7 : r.y + 15} fontSize={11} fontWeight={700} fontFamily={FONT} fill={on ? c.hot : c.rail}>{s.netNames[r.net] ?? r.net}</text>
          </g>
        );
      })}
      {nets.map((net) => (
        <g key={`w-${net}`} data-net={net} opacity={dim(net)} onMouseEnter={() => onDevice?.netEnter(net)} onMouseLeave={() => onDevice?.netLeave()}>
          {s.wires[net]!.map((w, i) => {
            const on = hot(net) || netSel(net) || wireTarget === net;
            const segSel = isSel(selKey.seg(net, i));
            return (
              <g key={i} data-seg={`${net}:${i}`}>
                <line x1={w[0]} y1={w[1]} x2={w[2]} y2={w[3]} stroke={segSel ? c.sel : on ? c.hot : c.wire} strokeWidth={segSel ? 3.4 : on ? 2.6 : 1.4} strokeLinecap="round" />
                <line x1={w[0]} y1={w[1]} x2={w[2]} y2={w[3]} stroke="transparent" strokeWidth={9} />
              </g>
            );
          })}
        </g>
      ))}
      {s.dots.map((d, i) => <circle key={i} cx={d.x} cy={d.y} r={hot(d.net) ? 3.6 : 2.8} fill={hot(d.net) || netSel(d.net) ? c.hot : c.wire} opacity={dim(d.net)} pointerEvents="none" />)}
      {s.flags.map((f, i) => {
        const o = { u: [0, -12, 0, -16, "middle"], d: [0, 12, 0, 22, "middle"], l: [-12, 0, -16, 3, "end"], r: [12, 0, 16, 3, "start"] }[f.dir] as [number, number, number, number, "start" | "end" | "middle"];
        const col = hot(f.net) || netSel(f.net) ? c.hot : c.flag;
        return (
          <g key={i} opacity={dim(f.net)} data-flag={f.net} onMouseEnter={() => onDevice?.netEnter(f.net)} onMouseLeave={() => onDevice?.netLeave()}>
            <line x1={f.x} y1={f.y} x2={f.x + o[0]} y2={f.y + o[1]} stroke={col} strokeWidth={1.4} />
            <text x={f.x + o[2]} y={f.y + o[3]} textAnchor={o[4]} fontSize={9.5} fontFamily={FONT} fontWeight={600} fill={col}>{s.netNames[f.net] ?? f.net}</text>
          </g>
        );
      })}
      {s.devices.map((d) => d.pins.filter((p) => p.nc && !(d.bulkTied && p.term === "B")).map((p) => {
        // unconnected terminal: a short stub ending in a small cross (the no-connect mark)
        const o = { u: [0, -1], d: [0, 1], l: [-1, 0], r: [1, 0] }[p.dir];
        const mx = p.x + o[0]! * 11, my = p.y + o[1]! * 11, k = 3.5;
        return (
          <g key={p.id} data-nc={`${d.dev.name}.${p.term}`} transform={ghostOf(d.id, null)} pointerEvents="none" stroke={c.hot} strokeWidth={1.4} strokeLinecap="round">
            <line x1={p.x} y1={p.y} x2={p.x + o[0]! * 7} y2={p.y + o[1]! * 7} />
            <line x1={mx - k} y1={my - k} x2={mx + k} y2={my + k} />
            <line x1={mx - k} y1={my + k} x2={mx + k} y2={my - k} />
          </g>
        );
      }))}
      {s.ports.map((q) => {
        const b = q.body, cy = b.y + b.h / 2;
        const psel = isSel(selKey.port(q.name));
        const col = psel ? c.sel : hot(q.net) || wireTarget === q.net ? c.hot : c.ink;
        const shape = portShape(q);
        return (
          <g key={q.name} opacity={dim(q.net)} data-port={q.name} data-port-dir={q.dir} data-port-inferred={q.inferred ? "" : undefined} data-pinned={q.pinned ? "" : undefined}
            transform={ghostOf(null, q.name)} style={edit ? { cursor: "move" } : undefined}
            onMouseEnter={() => onDevice?.netEnter(q.net)} onMouseLeave={() => onDevice?.netLeave()}>
            <title>{portTitle(q)}</title>
            {psel && <rect x={b.x - 4} y={b.y - 4} width={b.w + 8} height={b.h + 8} rx={4} fill={c.sel} fillOpacity={0.1} stroke={c.sel} strokeWidth={1.2} strokeDasharray="4 3" />}
            <path d={shape.d} fill={c.fill} stroke={col} strokeWidth={psel || hot(q.net) ? 2 : 1.3} strokeLinejoin="round" />
            <text x={shape.tx} y={cy + 3.5} textAnchor={shape.anchor} fontSize={10} fontFamily={FONT} fill={c.ink}>{q.name}</text>
            {q.inferred && <circle cx={q.side === "l" ? b.x - 5 : b.x + b.w + 5} cy={cy} r={1.8} fill={c.dim} data-port-marker="" />}
          </g>
        );
      })}
      {s.devices.map((p) => {
        const dsel = selected === p.id || isSel(selKey.dev(p.id));
        return (
          <g key={p.id} data-dev={p.id} data-rot={p.rot || undefined} data-pinned={p.pinned ? "" : undefined} transform={ghostOf(p.id, null)}
            onMouseEnter={() => onDevice?.enter(p.id)} onMouseLeave={() => onDevice?.leave()} onClick={() => onDevice?.click(p.id)} style={{ cursor: edit ? "move" : "pointer" }}>
            <title>{p.dev.card}</title>
            <rect x={p.body.x - 6} y={p.body.y - 4} width={p.body.w + 12} height={p.body.h + 8} fill="transparent" />
            {dsel && <rect x={p.body.x - 6} y={p.body.y - 6} width={p.body.w + 12} height={p.body.h + 12} rx={6} fill={c.sel} fillOpacity={0.1} stroke={c.sel} strokeWidth={1.2} strokeDasharray="4 3" />}
            <g transform={symbolTransform(p)}>
              {(p.type === "nmos" || p.type === "pmos") && <MosSymbol p={p} c={c} />}
              {(p.type === "npn" || p.type === "pnp") && <BjtSymbol p={p} c={c} />}
              {["res", "cap", "ind", "vsrc", "isrc", "diode"].includes(p.type) && <TwoTerm p={p} c={c} />}
            </g>
            {(p.type === "res" || p.type === "cap") && p.pins.filter((q) => q.term === "B").map((q) => (
              <text key={q.id} x={q.x - 3} y={q.y + 11} textAnchor="end" fontSize={8.5} fontFamily={FONT} fill={c.dim} data-body-label={p.id}>B</text>
            ))}
            {(p.type === "sub" || p.type === "box") && (
              <g>
                <rect x={p.body.x} y={p.body.y} width={p.body.w} height={p.body.h} rx={3} fill={c.fill} stroke={c.ink} strokeWidth={1.5} />
                {(p.boxPins ?? []).map((bp) => {
                  const lp = pinLabelPos(bp.side, bp.pin);
                  return <text key={bp.pin.id} x={lp.x} y={lp.y} textAnchor={lp.anchor} fontSize={8.5} fontFamily={FONT} fill={c.dim}>{bp.text}</text>;
                })}
              </g>
            )}
            <text textAnchor={p.label.anchor} fontFamily={FONT} fontSize={10} fill={c.ink}>
              {p.label.lines.map((l, i) => (
                <tspan key={i} x={p.label.x} y={p.label.y + i * 12} fontWeight={i === 0 ? 700 : 400} fill={i === 0 ? c.ink : c.dim}>{l}</tspan>
              ))}
            </text>
          </g>
        );
      })}
      {labels.map((l) => {
        const col = hot(l.net) || netSel(l.net) ? c.hot : l.auto ? c.netAuto : c.net;
        return (
          <g key={`nl-${l.net}`} data-net-label={l.net} opacity={dim(l.net)} onMouseEnter={() => onDevice?.netEnter(l.net)} onMouseLeave={() => onDevice?.netLeave()}>
            {l.stub && <line x1={l.stub[0]} y1={l.stub[1]} x2={l.stub[2]} y2={l.stub[3]} stroke={col} strokeWidth={1.2} />}
            <text x={l.x} y={l.y} textAnchor={l.anchor} fontSize={NET_LABEL_FONT} fontFamily={FONT} fontWeight={hot(l.net) || netSel(l.net) ? 700 : 500} fontStyle={l.auto ? "italic" : undefined}
              fill={col} stroke={c.bg} strokeWidth={2.5} strokeLinejoin="round" paintOrder="stroke" style={{ cursor: edit ? "text" : "default" }}>{l.text}</text>
          </g>
        );
      })}
      {hotNet !== null && (pinsOfNet.get(hotNet) ?? []).filter((p) => p.routed || p.flag || (p.term === "B" && p.dev !== null)).map((p) => (
        <circle key={p.id} cx={p.x} cy={p.y} r={3.8} fill={c.hot} stroke={c.bg} strokeWidth={0.8} pointerEvents="none" />
      ))}
      {edit && (
        <g data-edit-overlay="">
          {wirePins(s).map(({ pin, dev, port }) => {
            const psel = isSel(selKey.pin(pin.id));
            const on = psel || (wireTarget !== null && wireTarget === pin.net);
            return (
              <circle key={pin.id} cx={pin.x} cy={pin.y} r={on ? 4.2 : 3} data-pin={pin.id} data-pin-dev={dev?.id ?? undefined} data-pin-port={port?.name ?? undefined}
                transform={ghostOf(dev?.id ?? null, port?.name ?? null)}
                fill={on ? c.hot : c.bg} stroke={psel ? c.sel : on ? c.hot : c.wire} strokeWidth={1.2} style={{ cursor: "crosshair" }} />
            );
          })}
          {edit.wire && (
            <line x1={edit.wire.x1} y1={edit.wire.y1} x2={edit.wire.x2} y2={edit.wire.y2} stroke={edit.wire.target ? c.hot : c.sel} strokeWidth={1.6} strokeDasharray="5 3" pointerEvents="none" data-wire-ghost="" />
          )}
          {edit.box && (
            <rect x={edit.box.x} y={edit.box.y} width={edit.box.w} height={edit.box.h} fill={c.sel} fillOpacity={0.08} stroke={c.sel} strokeWidth={1} strokeDasharray="4 3" pointerEvents="none" data-select-box="" />
          )}
        </g>
      )}
    </>
  );
}
