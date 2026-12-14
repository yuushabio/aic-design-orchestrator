import { useMemo } from "react";
import type { TbWiring } from "../api/sim";
import { buildScene } from "../lib/tbDiagram";
import { roleLabel } from "../lib/testbench";
import css from "./TbWiringView.module.css";

const KIND_NAME: Record<string, string> = { v: "voltage source", i: "current source", c: "capacitor", r: "resistor", l: "inductor", e: "probe (VCVS)" };

/**
 * What will be simulated: the circuit's ports with the sources and loads the generated testbench puts on them (a diagram),
 * what each measure computes (its quantity and the expression run in the simulator), and notes on the setup.
 * Updates with every change of roles and parameters because it describes the generated request.
 */
export function TbWiringView({ wiring, top }: { wiring: TbWiring; top: string }) {
  const scene = useMemo(() => buildScene(wiring, top), [wiring, top]);
  const cfg = wiring.config;
  return (
    <div className={css["wiring"]} data-testid="tb-wiring">
      <svg role="img" aria-label="testbench wiring" viewBox={`0 0 ${scene.w} ${scene.h}`} width={scene.w} style={{ maxWidth: "100%" }} className={css["svg"]}>
        {scene.wires.map((w, i) => <polyline key={i} points={w.map((p) => p.join(",")).join(" ")} className={css["wire"]} />)}
        <rect x={scene.dut.x} y={scene.dut.y} width={scene.dut.w} height={scene.dut.h} rx={6} className={css["dut"]} />
        <text x={scene.dut.x + scene.dut.w / 2} y={scene.dut.y + 15} textAnchor="middle" className={css["dutName"]}>{scene.dut.label}</text>
        {scene.pins.map((p) => {
          const vert = p.side === "top" || p.side === "bottom";
          const inside = p.side === "left" ? 8 : p.side === "right" ? -8 : 6;
          const anchor = p.side === "right" ? "end" : "start";
          const dy = p.side === "top" ? -6 : p.side === "bottom" ? 14 : 4;
          return (
            <g key={p.port} data-pin={p.port}>
              <circle cx={p.x} cy={p.y} r={3} className={css["pin"]} />
              <text x={p.x + inside} y={p.y + dy} textAnchor={anchor} className={css["pinName"]}>{p.port}</text>
              <text x={p.x + inside} y={p.y + dy + 11} textAnchor={anchor} className={css["pinRole"]} display={vert ? "none" : undefined}>{roleLabel(p.role, cfg)}</text>
            </g>
          );
        })}
        {scene.chips.map((c, i) => (
          <g key={i} data-chip={c.kind}>
            <title>{c.note || KIND_NAME[c.kind] || c.kind}</title>
            <rect x={c.x} y={c.y} width={c.w} height={c.h} rx={4} className={css[c.kind === "v" || c.kind === "i" ? "src" : "part"]} />
            <text x={c.x + c.w / 2} y={c.y + c.h / 2 + 4} textAnchor="middle" className={css["chipText"]}>{c.text}</text>
          </g>
        ))}
        {scene.grounds.map((g, i) => (
          <g key={i} className={css["gnd"]}>
            <line x1={g.x} y1={g.y} x2={g.x} y2={g.y + 4} /><line x1={g.x - 7} y1={g.y + 4} x2={g.x + 7} y2={g.y + 4} />
            <line x1={g.x - 4.5} y1={g.y + 7} x2={g.x + 4.5} y2={g.y + 7} /><line x1={g.x - 2} y1={g.y + 10} x2={g.x + 2} y2={g.y + 10} />
          </g>
        ))}
        {scene.labels.map((l, i) => <text key={i} x={l.x} y={l.y} textAnchor={l.anchor} className={css["pinRole"]}>{l.text}</text>)}
      </svg>

      {wiring.notes.map((n) => <p className={css["note"]} key={n}>{n}</p>)}
      {scene.probes.length > 0 && <p className={css["note"]}>Probe nodes: {scene.probes.join("; ")}.</p>}

      {wiring.measures.length > 0 && (
        <table className={css["measures"]} aria-label="measures">
          <thead><tr><th>Measure</th><th>Quantity</th><th>Expression</th></tr></thead>
          <tbody>
            {wiring.measures.filter((m) => m.what).map((m) => (
              <tr key={m.name}>
                <td>{m.label}{m.unit ? ` (${m.unit})` : ""}</td>
                <td>{m.what}</td>
                <td className={css["expr"]}>{m.expr}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <details className={css["parts"]}>
        <summary>All {wiring.parts.length} elements of the bench</summary>
        <ul>
          {wiring.parts.map((p) => (
            <li key={p.name}><code>{p.name}</code> {KIND_NAME[p.kind] ?? p.kind} <code>{p.a}</code> to <code>{p.b}</code>: {p.label}{p.note ? ` (${p.note})` : ""}</li>
          ))}
        </ul>
      </details>
    </div>
  );
}
