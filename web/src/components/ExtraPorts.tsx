import { Plus, X } from "lucide-react";
import { EXTRA_KINDS, isSourceKind, newExtra, WAVE_HINT, type ExtraKind, type ExtraRow, type WaveKind } from "../lib/testbench";
import { SimBlock } from "./SimTestbench";
import css from "./SimSetup.module.css";

/** Why an internal net cannot be used when a layout is simulated. */
export const NET_LAYOUT_WHY = "Internal nets exist in the netlist only: an extracted layout names its nets differently";

/** The node options: every DUT port, then the internal nets of the netlist (greyed out for a layout, with the reason). */
function NodeSelect({ label, value, ports, nets, layout, ground, onChange }: {
  label: string; value: string; ports: string[]; nets: string[]; layout: boolean; ground?: boolean; onChange: (v: string) => void;
}) {
  const known = value === "" || ports.includes(value) || nets.includes(value);
  return (
    <select aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}>
      {ground ? <option value="">0 (ground)</option> : <option value="" disabled>choose a node</option>}
      <optgroup label="Ports">{ports.map((p) => <option key={p} value={p}>{p}</option>)}</optgroup>
      {nets.length > 0 && (
        <optgroup label={layout ? "Internal nets (netlist only)" : "Internal nets"}>
          {nets.map((n) => <option key={n} value={n} disabled={layout} title={layout ? NET_LAYOUT_WHY : undefined}>{n}{layout ? " (not for a layout)" : ""}</option>)}
        </optgroup>
      )}
      {!known && <option value={value}>{value} (not in the netlist)</option>}
    </select>
  );
}

/**
 * Extra ports, like the AICL Studio's "any extra bias inputs": a voltage or current source, a resistor, a capacitor or an inductor
 * from any port or internal net of the netlist to a reference node (ground by default). They are saved with the testbench,
 * added after the class's own bench, and shown in the wiring view and the generated rows.
 */
export function ExtraPorts({ rows, ports, nets, layout, onChange, problem }: {
  rows: ExtraRow[];
  ports: string[];
  /** Internal nets of the netlist (not ports). */
  nets: string[];
  /** A layout is simulated: its nets are not those of the netlist, so internal nets cannot be used. */
  layout: boolean;
  onChange: (next: ExtraRow[]) => void;
  problem?: string | null;
}) {
  const patch = (id: string, p: Partial<ExtraRow>) => onChange(rows.map((x) => (x.id === id ? { ...x, ...p } : x)));
  return (
    <SimBlock title="Extra ports" note="Sources and loads on any port or internal net, besides the roles: a bias on a node that is not a role, a second stimulus, an extra load.">
      {layout && nets.length > 0 && <div className={css["hint"]} data-testid="extra-nets-note">{NET_LAYOUT_WHY}; only ports can be used while a layout is simulated.</div>}
      {rows.length > 0 && (
        <div className={css["extra"]} role="group" aria-label="extra port rows">
          {rows.map((x, i) => {
            const n = i + 1;
            const src = isSourceKind(x.kind);
            const unit = EXTRA_KINDS.find((k) => k.id === x.kind)?.unit ?? "";
            return (
              <div key={x.id} className={css["extraRow"]} data-testid="extra-row">
                <label className={css["extraNode"]}><span>Node</span>
                  <NodeSelect label={`node of extra port ${n}`} value={x.node} ports={ports} nets={nets} layout={layout} onChange={(v) => patch(x.id, { node: v })} /></label>
                <label className={css["extraKind"]}><span>Kind</span>
                  <select aria-label={`kind of extra port ${n}`} value={x.kind} onChange={(e) => patch(x.id, { kind: e.target.value as ExtraKind })}>
                    {EXTRA_KINDS.map((k) => <option key={k.id} value={k.id}>{k.label}</option>)}
                  </select></label>
                {src ? (
                  <div className={css["extraVal"]}>
                    <label><span>DC ({unit})</span><input className={css["short"]} aria-label={`DC of extra port ${n}`} value={x.dc} placeholder={x.kind === "v" ? "0.6" : "10u"} onChange={(e) => patch(x.id, { dc: e.target.value })} /></label>
                    <label><span>AC ({unit})</span><input className={css["short"]} aria-label={`AC of extra port ${n}`} value={x.ac} placeholder="optional" onChange={(e) => patch(x.id, { ac: e.target.value })} /></label>
                    <label><span>Transient</span>
                      <select aria-label={`waveform of extra port ${n}`} value={x.wave} title="Transient waveform" onChange={(e) => patch(x.id, { wave: e.target.value as WaveKind })}>
                        <option value="">none</option><option value="pulse">pulse</option><option value="sin">sin</option><option value="pwl">pwl</option>
                      </select></label>
                    {x.wave && <label><span>{x.wave}( ... )</span><input className={css["wide"]} aria-label={`waveform arguments of extra port ${n}`} value={x.waveArgs} placeholder={WAVE_HINT[x.wave]} onChange={(e) => patch(x.id, { waveArgs: e.target.value })} /></label>}
                  </div>
                ) : (
                  <label><span>Value ({unit})</span>
                    <input className={css["short"]} aria-label={`value of extra port ${n}`} value={x.value} placeholder={x.kind === "c" ? "1p" : x.kind === "r" ? "10k" : "1n"} onChange={(e) => patch(x.id, { value: e.target.value })} /></label>
                )}
                <label className={css["extraRef"]}><span>Reference</span>
                  <NodeSelect label={`reference of extra port ${n}`} value={x.ref} ports={ports} nets={nets} layout={layout} ground onChange={(v) => patch(x.id, { ref: v })} /></label>
                <label className={css["extraName"]}><span>Name</span>
                  <input aria-label={`name of extra port ${n}`} value={x.name} placeholder="auto" onChange={(e) => patch(x.id, { name: e.target.value })} /></label>
                <button type="button" className="small icon" aria-label={`remove extra port ${n}`} onClick={() => onChange(rows.filter((r) => r.id !== x.id))}><X size={13} /></button>
              </div>
            );
          })}
        </div>
      )}
      {rows.length === 0 && <div className={css["hint"]}>None. Add one to bias a node that is no role, drive a second stimulus or load a net.</div>}
      {problem && <div className={css["problem"]} role="alert" data-testid="extra-problem">{problem}</div>}
      <div><button type="button" className="small" onClick={() => onChange([...rows, newExtra()])}><Plus size={13} /> Extra port</button></div>
    </SimBlock>
  );
}
