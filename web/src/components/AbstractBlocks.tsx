import { useEffect, useMemo, useState } from "react";
import { Pencil, Plus, ScanSearch, Trash2, X } from "lucide-react";
import { api } from "../store/settings";
import type { AbstractBlock, AbstractScan, Design } from "../api/types";
import {
  blockToForm, describeBinding, describePorts, describeScanCell, describeSource, describeTaps, emptyBlockForm, formToBlock, matchSubckt, netlistSubckts, portsDiff,
  sourceDesigns, subcktPorts, upsertBlock, type BlockForm, type SubcktChoice,
} from "../lib/abstracts";
import { ErrorBox, Section, ui } from "./ui";
import css from "./AbstractBlocks.module.css";

type Props = {
  design: Design;
  /** Called after the blocks were saved (the design changed). */
  onSaved: () => void;
};

/**
 * Abstract blocks of a design: GDS cells made elsewhere that a backend places and routes as fixed cells.
 * Every change (add, edit, remove) is saved at once with PUT /designs/{name}/abstracts: the blocks live on the design
 * (server), never in component state, so cycling the flow rail (a remount) cannot lose one.
 */
export function AbstractBlocks({ design, onSaved }: Props) {
  const saved = design.abstracts ?? [];
  const draft = saved;
  const [editing, setEditing] = useState<{ index: number | null; form: BlockForm } | null>(null);
  const [designs, setDesigns] = useState<Design[]>([]);
  const [err, setErr] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  // the subcircuits of this design's netlist: what a block can replace
  const [choices, setChoices] = useState<SubcktChoice[] | null>(null);
  const [nlErr, setNlErr] = useState<unknown>(null);
  useEffect(() => {
    let alive = true;
    setNlErr(null);
    Promise.resolve().then(() => api.netlist(design.name)).then(
      (n) => { if (alive) setChoices(netlistSubckts(n.text, design.top)); },
      (e) => { if (alive) { setChoices(null); setNlErr(e); } },
    );
    return () => { alive = false; };
  }, [design.name, design.top, design.updated_at]);

  useEffect(() => {
    let alive = true;
    api.designs().then((d) => alive && setDesigns(d), () => undefined);
    return () => { alive = false; };
  }, [design.name]);

  /** Save `list` as the design's blocks; true when the server took it. */
  const save = async (list: AbstractBlock[]): Promise<boolean> => {
    setBusy(true); setErr(null);
    try { await api.setAbstracts(design.name, list); onSaved(); return true; } catch (e) { setErr(e); return false; } finally { setBusy(false); }
  };

  return (
    <Section title="Abstract blocks" aside={<span>{saved.length} block{saved.length === 1 ? "" : "s"}</span>}>
      <div className={css["panel"]} data-testid="abstract-blocks">
        <small className={`${ui["muted"]} ${css["note"]}`}>
          GDS cells made elsewhere, bound to a netlist subcircuit; the backend places and routes them as fixed cells.
          Shown for the backends that take abstract blocks: the others ignore them (their result carries a warning).
        </small>

        {draft.length === 0 ? <div className={ui["muted"]}>No abstract blocks.</div> : (
          <div className={css["tableWrap"]}>
            <table className={css["table"]} aria-label="abstract blocks">
              <thead><tr><th>Cell</th><th>Binding</th><th>Source</th><th>Port map</th><th>Taps</th><th>Replace</th><th /></tr></thead>
              <tbody>
                {draft.map((b, i) => (
                  <tr key={b.cell} data-testid={`abstract-${b.cell}`}>
                    <td><b>{b.cell}</b>{b.design ? <div className={ui["muted"]}>as {b.design}</div> : null}</td>
                    <td data-label="Binding">{(() => { const d = describeBinding(b, choices); return <span className={d.ok ? undefined : css["bad"]} data-testid={`binding-${b.cell}`}>{d.text}</span>; })()}</td>
                    <td data-label="Source" className={ui["mono"]}>{describeSource(b)}</td>
                    <td data-label="Port map" className={ui["mono"]}>{describePorts(b) || <span className={ui["muted"]}>-</span>}</td>
                    <td data-label="Taps">{describeTaps(b)}</td>
                    <td data-label="Replace">{b.replace ? "yes" : "no"}</td>
                    <td>
                      <span className={css["actions"]}>
                        <button type="button" aria-label={`edit ${b.cell}`} onClick={() => setEditing({ index: i, form: blockToForm(b) })}><Pencil size={13} /></button>
                        <button type="button" className="danger" aria-label={`remove ${b.cell}`} disabled={busy} onClick={() => { setEditing(null); void save(draft.filter((_, j) => j !== i)); }}><Trash2 size={13} /></button>
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {editing && (
          <BlockEditor
            key={editing.index ?? "new"} design={design.name} designs={designs} choices={choices} initial={editing.form}
            onCancel={() => setEditing(null)}
            onApply={async (b) => {
              const r = upsertBlock(draft, editing.index, b);
              if (r.error || !r.list) return r.error ?? "invalid";
              if (await save(r.list)) setEditing(null);
              return null;
            }}
          />
        )}

        <div className={css["row"]}>
          {!editing && <button type="button" onClick={() => setEditing({ index: null, form: emptyBlockForm })}><Plus size={14} /> Add block</button>}
          <small className={ui["muted"]}>Changes are saved at once (the cell stage and later go stale).</small>
        </div>
        <ErrorBox error={err} />
        {nlErr != null && <ErrorBox error={nlErr} />}
      </div>
    </Section>
  );
}

function BlockEditor({ design, designs, choices, initial, onApply, onCancel }: {
  design: string; designs: Design[]; choices: SubcktChoice[] | null; initial: BlockForm; onApply: (b: AbstractBlock) => Promise<string | null>; onCancel: () => void;
}) {
  const [f, setF] = useState<BlockForm>(initial);
  const [error, setError] = useState<string | null>(null);
  const [scan, setScan] = useState<AbstractScan | null>(null);
  const [scanErr, setScanErr] = useState<unknown>(null);
  const [scanning, setScanning] = useState(false);
  const sources = useMemo(() => sourceDesigns(designs, design), [designs, design]);
  const set = (p: Partial<BlockForm>) => setF((x) => ({ ...x, ...p }));

  // the source design's own ports (its top subcircuit), to match against the subcircuits of this netlist
  const [srcPorts, setSrcPorts] = useState<string[] | null>(null);
  const [srcNote, setSrcNote] = useState<string | null>(null);
  const pick = (name: string) => {
    const d = sources.find((x) => x.name === name);
    set({ fromDesign: name });
    setSrcPorts(null); setSrcNote(null);
    if (!d) return;
    Promise.resolve().then(() => api.netlist(name)).then((n) => {
      const ports = subcktPorts(n.text, d.top);
      setSrcPorts(ports);
      if (!choices) return;
      const m = matchSubckt(choices, ports, [d.name, d.top ?? "", d.layout?.cell ?? ""]);
      if (m) { set({ subckt: m.name }); setSrcNote(m.how === "ports" ? `${m.name} has the same ports as ${d.top}` : `${m.name} chosen by name; check the ports`); }
      else setSrcNote("No subcircuit of this netlist matches; pick the one the block replaces.");
    }, (e) => setSrcNote(`Could not read the netlist of ${name}: ${e instanceof Error ? e.message : String(e)}`));
  };
  const chosen = choices?.find((c) => c.name === f.subckt) ?? null;
  // the subcircuit's ports as the block's pins after the port map: they must be the block's ports
  const mapped = chosen ? chosen.ports.map((p) => f.ports.find((r) => r.port.trim().toLowerCase() === p.toLowerCase() && r.pin.trim())?.pin.trim() ?? p) : [];
  const diff = chosen && srcPorts && srcPorts.length > 0 ? portsDiff(mapped, srcPorts) : null;
  const mismatch = diff && (diff.missing.length > 0 || diff.extra.length > 0) ? diff : null;
  const doScan = async () => {
    setScanning(true); setScanErr(null); setScan(null);
    try {
      setScan(await api.scanAbstracts(design, { gds_path: f.gdsPath.trim(), ...(f.netlistPath.trim() ? { netlist_path: f.netlistPath.trim() } : {}) }));
    } catch (e) { setScanErr(e); } finally { setScanning(false); }
  };
  const apply = async () => {
    const r = formToBlock(f);
    if (!r.block) { setError(r.error ?? "invalid"); return; }
    if (f.source === "design" && choices && !chosen) { setError(`The netlist of ${design} has no subcircuit ${f.subckt}.`); return; }
    if (f.source === "design" && mismatch) {
      setError(`The ports differ: the subcircuit lacks ${mismatch.missing.join(", ") || "none"}, the block lacks ${mismatch.extra.join(", ") || "none"}. Map them in the port map or pick another subcircuit.`);
      return;
    }
    setError(await onApply(r.block));
  };
  const setPort = (i: number, p: Partial<{ port: string; pin: string }>) => set({ ports: f.ports.map((r, j) => (j === i ? { ...r, ...p } : r)) });

  return (
    <div className={css["editor"]} role="group" aria-label="abstract block editor">
      <div className={css["row"]}>
        <label className={css["inline"]}><input type="radio" name="abstract-source" checked={f.source === "design"} onChange={() => set({ source: "design" })} /> From a design</label>
        <label className={css["inline"]}><input type="radio" name="abstract-source" checked={f.source === "files"} onChange={() => set({ source: "files" })} /> From GDS + netlist files</label>
      </div>

      {f.source === "design" ? (
        <label>Design
          <select aria-label="source design" value={f.fromDesign} onChange={(e) => pick(e.target.value)}>
            <option value="">select a design with a GDS layout</option>
            {sources.map((d) => <option key={d.name} value={d.name}>{d.name}{d.top ? ` (top ${d.top})` : ""}</option>)}
          </select>
          {sources.length === 0 && <small className={ui["muted"]}>No other design has a GDS layout yet; run its cell or generation stage with a GDS export first.</small>}
        </label>
      ) : (
        <>
          <div className={css["fields"]}>
            <label>GDS file<input aria-label="gds path" value={f.gdsPath} onChange={(e) => set({ gdsPath: e.target.value })} placeholder="/path/cells.gds" /></label>
            <label>Netlist (SPICE/CDL)<input aria-label="netlist path" value={f.netlistPath} onChange={(e) => set({ netlistPath: e.target.value })} placeholder="/path/cells.cdl (optional)" /></label>
          </div>
          <div className={css["row"]}>
            <button type="button" disabled={!f.gdsPath.trim() || scanning} onClick={() => void doScan()}><ScanSearch size={14} /> {scanning ? "Scanning..." : "Scan"}</button>
            <small className={ui["muted"]}>Lists the GDS top cells (asks a backend that scans GDS files); nothing is imported.</small>
          </div>
          <ErrorBox error={scanErr} />
          {scan && <ScanResult scan={scan} hasNetlist={Boolean(f.netlistPath.trim())} onUse={(c) => set({ cell: c.cell, subckt: "" })} />}
        </>
      )}

      <div className={css["fields"]}>
        {f.source === "design" ? (
          <label>Replaces subcircuit
            {choices ? (
              <select aria-label="replaces subckt" value={f.subckt} onChange={(e) => set({ subckt: e.target.value })}>
                <option value="">select the subcircuit of this netlist</option>
                {choices.map((c) => <option key={c.name} value={c.name}>{c.name} ({c.instances === 0 ? "not instanced" : `${c.instances} instance${c.instances === 1 ? "" : "s"}`}; {c.ports.join(" ")})</option>)}
              </select>
            ) : <input aria-label="replaces subckt" value={f.subckt} onChange={(e) => set({ subckt: e.target.value })} placeholder="subcircuit name" />}
            {srcNote && <small className={ui["muted"]} data-testid="subckt-match">{srcNote}</small>}
            {choices && choices.length === 0 && <small className={css["bad"]}>This design's netlist has no subcircuit to replace.</small>}
            {mismatch && <small className={css["bad"]} role="alert">Ports differ: the subcircuit lacks {mismatch.missing.join(", ") || "none"}; the block lacks {mismatch.extra.join(", ") || "none"}.</small>}
          </label>
        ) : (
          <>
            <label>Cell (GDS cell name)<input aria-label="cell" value={f.cell} onChange={(e) => set({ cell: e.target.value })} /></label>
            <label>Subcircuit (if the name differs)<input aria-label="subckt" value={f.subckt} onChange={(e) => set({ subckt: e.target.value })} placeholder={f.cell || "same as cell"} /></label>
          </>
        )}
        <label>Editor design name (optional)<input aria-label="editor design name" value={f.design} onChange={(e) => set({ design: e.target.value })} placeholder="default from the backend's naming pattern" /></label>
        <label>Taps
          <select aria-label="taps" value={f.taps} onChange={(e) => set({ taps: e.target.value as BlockForm["taps"] })}>
            <option value="unknown">unknown</option>
            <option value="yes">has taps</option>
            <option value="no">no taps</option>
          </select>
        </label>
      </div>
      <label className={css["inline"]}><input type="checkbox" aria-label="replace" checked={f.replace} onChange={(e) => set({ replace: e.target.checked })} /> Replace an abstract of the same name (a regenerated cell)</label>

      <div className={css["ports"]}>
        <span>Port map <small className={ui["muted"]}>subcircuit port = GDS pin label, only for names that differ</small></span>
        {f.ports.map((r, i) => (
          <div key={i} className={css["portRow"]}>
            <input aria-label={`port ${i + 1}`} value={r.port} placeholder="subckt port" onChange={(e) => setPort(i, { port: e.target.value })} />
            <span>=</span>
            <input aria-label={`pin ${i + 1}`} value={r.pin} placeholder="GDS pin" onChange={(e) => setPort(i, { pin: e.target.value })} />
            <button type="button" aria-label={`remove port ${i + 1}`} onClick={() => set({ ports: f.ports.filter((_, j) => j !== i) })}><X size={13} /></button>
          </div>
        ))}
        <div><button type="button" onClick={() => set({ ports: [...f.ports, { port: "", pin: "" }] })}><Plus size={13} /> Add port</button></div>
      </div>

      {error && <div className={ui["error"]} role="alert">{error}</div>}
      <div className={css["row"]}>
        <button type="button" className="primary" onClick={() => void apply()}>Apply</button>
        <button type="button" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

function ScanResult({ scan, hasNetlist, onUse }: { scan: AbstractScan; hasNetlist: boolean; onUse: (c: AbstractScan["cells"][number]) => void }) {
  return (
    <div className={css["scan"]} data-testid="abstract-scan">
      <div>{scan.cells.length} top cell(s){hasNetlist ? `, ${scan.cells.filter((c) => c.has_subckt).length} with a matching .subckt` : ""}.</div>
      <div className={css["tableWrap"]}>
        <table className={css["table"]} aria-label="scanned cells">
          <thead><tr><th>Cell</th><th>Netlist</th><th /></tr></thead>
          <tbody>
            {scan.cells.map((c) => (
              <tr key={c.cell} data-testid={`scan-${c.cell}`}>
                <td><b>{c.cell}</b></td>
                <td className={c.has_subckt === false ? css["bad"] : c.has_subckt ? css["ok"] : ui["muted"]}>{describeScanCell(c)}</td>
                <td><button type="button" aria-label={`use ${c.cell}`} onClick={() => onUse(c)}>Use</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {scan.messages.map((m, i) => <div key={i} className={m.startsWith("warning") ? css["bad"] : ui["muted"]}>{m}</div>)}
      <small className={ui["muted"]}>GDS pins are checked against the subcircuit's ports when the cell stage runs; list renamed ports in the port map.</small>
    </div>
  );
}
