import { Plus, X } from "lucide-react";
import { useCallback, useEffect, useId, useState, type Dispatch, type SetStateAction } from "react";
import { useDraftState } from "../store/drafts";
import { fetchSimReadiness, type SimReadiness, type SimSources, type TbWiring } from "../api/sim";
import { describeError } from "../lib/consoleLog";
import { ELEMENT_KINDS, blankAnalysis, type AnalysisRow, type ElementRow, type MeasureRow, type SimForm, type SourceRow } from "../lib/sim";
import { Disclosure, Field, Fields } from "./ui";
import { SimSourcePicker } from "./SimSourcePicker";
import { SimBlock, SimTestbench } from "./SimTestbench";
import { SimReadiness as SimReadinessLine } from "./SimReadiness";
import { TbWiringView } from "./TbWiringView";
import css from "./SimEditor.module.css";
import setup from "./SimSetup.module.css";

const upd = <T,>(arr: T[], i: number, patch: Partial<T>): T[] => arr.map((x, j) => (j === i ? { ...x, ...patch } : x));

export function SimEditor({ value, onChange, design, version, hasLayout, nodes, backendTestbench, suggested, onSources, onProblem }: {
  value: SimForm; onChange: Dispatch<SetStateAction<SimForm>>; design: string; version: string | undefined; hasLayout: boolean;
  nodes: string[]; backendTestbench: boolean;
  /** Metadata of the template or design that suggests a testbench. */
  suggested?: unknown;
  onSources?: (s: SimSources | null) => void;
  onProblem?: (why: string | null) => void;
}) {
  const nodeList = useId();
  // open while nothing generates the rows (custom); a picked class collapses them, unless the user opened them
  const [userOpen, setOpen] = useDraftState<boolean | null>(`${design}/sim/generated-open`, null);
  const open = userOpen ?? value.tb.kind === "";
  const [wiring, setWiring] = useState<{ wiring: TbWiring; top: string | null } | null>(null);
  const [ready, setReady] = useState<SimReadiness | null>(null);
  const [readyErr, setReadyErr] = useState("");
  const set = (p: Partial<SimForm>) => onChange((f) => ({ ...f, ...p }));
  const layoutJob = value.source.kind === "layout" ? value.source.job : undefined;
  const onWiring = useCallback((w: TbWiring | null, top: string | null) => setWiring(w ? { wiring: w, top } : null), []);

  // the simulator, the PDK's models (with its corners) and the extraction, checked again when the design or layout changes
  useEffect(() => {
    let alive = true;
    setReadyErr("");
    fetchSimReadiness(design, layoutJob ?? null).then((r) => { if (alive) setReady(r); }, (e: unknown) => { if (alive) setReadyErr(describeError(e)); });
    return () => { alive = false; };
  }, [design, layoutJob, version]);

  return (
    <Fields label="simulation setup">
      {!backendTestbench && <>
      <SimBlock title="Simulate">
        <SimSourcePicker design={design} version={version} hasLayout={hasLayout} value={value.source}
          onChange={(source) => set({ source })} {...(onSources ? { onSources } : {})} />
        <SimReadinessLine readiness={ready} error={readyErr} layout={value.source.kind === "layout"} />
      </SimBlock>
      <SimTestbench design={design} version={version} source={value.source} form={value} onChange={onChange} suggested={suggested} onWiring={onWiring} {...(onProblem ? { onProblem } : {})} />
      <SimBlock title="Options" note="Empty = the PDK's default">
        <div className={setup["optionsGrid"]}>
          <label htmlFor="sim-corner"><span>Corner</span>

          {ready && ready.corners.length > 0 ? (
            <select id="sim-corner" aria-label="corner" value={value.corner} onChange={(e) => set({ corner: e.target.value })}>
              <option value="">{ready.default_corner ? `default (${ready.default_corner})` : "default"}</option>
              {ready.corners.map((c) => <option key={c} value={c}>{c}</option>)}
            </select>
          ) : <input id="sim-corner" aria-label="corner" value={value.corner} placeholder="tt" onChange={(e) => set({ corner: e.target.value })} />}</label>
          <label htmlFor="sim-temp"><span>Temperature (°C)</span>
            <input id="sim-temp" aria-label="Temperature (°C)" value={value.temperature} placeholder="27" onChange={(e) => set({ temperature: e.target.value })} /></label>
        </div>
        {value.source.kind === "layout" && <div className={setup["hint"]}>A layout is extracted first ({value.source.mode === "parasitics" ? "devices and parasitics" : "devices only"}); compare its run with a run of the netlist in the results.</div>}
      </SimBlock>

      <Disclosure summary="Show generated testbench" count={` ${value.analyses.length} analys${value.analyses.length === 1 ? "is" : "es"}, ${value.sources.length} source${value.sources.length === 1 ? "" : "s"}, ${value.measures.length} measure${value.measures.length === 1 ? "" : "s"}`}
        open={open} onToggle={(o) => { if (o !== open) setOpen(o); }} testId="sim-advanced">
      {wiring && <TbWiringView wiring={wiring.wiring} top={wiring.top ?? "circuit"} />}
      {value.tb.kind !== "" && <p className={css["hint"]}>Generated from the testbench above. Edit anything here for this run. Changing the testbench above generates the rows again.</p>}
      <datalist id={nodeList}>{nodes.map((node) => <option key={node} value={node} />)}</datalist>
      <Field label="Analyses" required help="Run in order; each adds traces to the results.">
        {value.analyses.map((a, i) => (
          <div className={css["row"]} key={i}>
            <select aria-label={`analysis ${i} type`} value={a.type}
              onChange={(e) => set({ analyses: value.analyses.map((x, j) => (j === i ? blankAnalysis(e.target.value as AnalysisRow["type"]) : x)) })}>
              <option value="op">Operating point</option><option value="dc">DC sweep</option><option value="ac">AC sweep</option><option value="tran">Transient</option>
            </select>
            <AnalysisFields a={a} i={i} onChange={(na) => set({ analyses: value.analyses.map((x, j) => (j === i ? na : x)) })} />
            <button className="small icon" aria-label={`remove analysis ${i}`} onClick={() => set({ analyses: value.analyses.filter((_, j) => j !== i) })}><X size={13} /></button>
          </div>
        ))}
        <div><button className="small" onClick={() => set({ analyses: [...value.analyses, blankAnalysis("tran")] })}><Plus size={13} /> analysis</button></div>
      </Field>

      <Field label="Sources" help="Connect each source between a circuit node and a reference (0 is SPICE ground). Enter a DC value, AC amplitude or transient waveform. A current source drives its current from the node through the source to the reference.">
        {value.sources.map((s, i) => (
          <div className={css["row"]} key={i}>
            <label className={css["f"]}><span>type</span>
              <select aria-label={`source ${i} type`} value={s.kind ?? "v"} onChange={(e) => set({ sources: upd<SourceRow>(value.sources, i, { kind: e.target.value as "v" | "i" }) })}>
                <option value="v">voltage</option><option value="i">current</option>
              </select></label>
            <F label="name" v={s.name} w="s" onChange={(v) => set({ sources: upd<SourceRow>(value.sources, i, { name: v }) })} />
            <F label="node" list={nodeList} v={s.node} w="m" onChange={(v) => set({ sources: upd<SourceRow>(value.sources, i, { node: v }) })} />
            <F label="ref" list={nodeList} v={s.ref} w="s" onChange={(v) => set({ sources: upd<SourceRow>(value.sources, i, { ref: v }) })} />
            <F label="dc" v={s.dc} w="s" onChange={(v) => set({ sources: upd<SourceRow>(value.sources, i, { dc: v }) })} />
            <F label="ac" v={s.ac} w="s" onChange={(v) => set({ sources: upd<SourceRow>(value.sources, i, { ac: v }) })} />
            <F label="wave" v={s.wave} w="l" placeholder="pulse(0 1.2 0 1n 1n 5n 10n)" onChange={(v) => set({ sources: upd<SourceRow>(value.sources, i, { wave: v }) })} />
            <button className="small icon" aria-label={`remove source ${i}`} onClick={() => set({ sources: value.sources.filter((_, j) => j !== i) })}><X size={13} /></button>
          </div>
        ))}
        <div><button className="small" onClick={() => set({ sources: [...value.sources, { name: "", node: "", ref: "0", dc: "", ac: "", wave: "" }] })}><Plus size={13} /> source</button></div>
      </Field>
      <Field label="Elements" help="Loads and DC feedback added to the deck: a capacitor, resistor, inductor or voltage-controlled voltage source (VCVS). For VCVS, node/ref are the output and value is ctrl+ ctrl- gain.">
        {value.elements.map((e, i) => (
          <div className={css["row"]} key={i}>
            <label className={css["f"]}><span>type</span>
              <select aria-label={`element ${i} type`} value={e.kind} onChange={(ev) => set({ elements: upd<ElementRow>(value.elements, i, { kind: ev.target.value as ElementRow["kind"] }) })}>
                {!ELEMENT_KINDS.some((k) => k.kind === e.kind) && <option value={e.kind}>Unknown ({e.kind || "empty"})</option>}
                {ELEMENT_KINDS.map((k) => <option key={k.kind} value={k.kind}>{k.label}</option>)}
              </select></label>
            <F label="name" v={e.name} w="s" aria={`element ${i} name`} onChange={(v) => set({ elements: upd<ElementRow>(value.elements, i, { name: v }) })} />
            <F label="node" list={nodeList} v={e.node} w="m" aria={`element ${i} node`} onChange={(v) => set({ elements: upd<ElementRow>(value.elements, i, { node: v }) })} />
            <F label="ref" list={nodeList} v={e.ref} w="s" aria={`element ${i} ref`} onChange={(v) => set({ elements: upd<ElementRow>(value.elements, i, { ref: v }) })} />
            <F label={e.kind === "e" ? "ctrl+ ctrl- gain" : "value"} v={e.value} w={e.kind === "e" ? "m" : "s"} placeholder={e.kind === "e" ? "outp outn 1" : ""} aria={`element ${i} value`} onChange={(v) => set({ elements: upd<ElementRow>(value.elements, i, { value: v }) })} />
            <button className="small icon" aria-label={`remove element ${i}`} onClick={() => set({ elements: value.elements.filter((_, j) => j !== i) })}><X size={13} /></button>
          </div>
        ))}
        <div><button className="small" onClick={() => set({ elements: [...value.elements, { kind: "c", name: "", node: "", ref: "0", value: "" }] })}><Plus size={13} /> element</button></div>
      </Field>
      <Field label="Record signals" htmlFor="sim-record" help="Separate node names or vectors such as i(VDD) with spaces. Leave empty to record all available signals.">
        <input id="sim-record" value={value.save ?? ""} onChange={(e) => set({ save: e.target.value })} />
      </Field>
      <Field label="Measures" help="Named .measure expressions, reported in the results.">
        {value.measures.map((m, i) => (
          <div className={css["row"]} key={i}>
            <F label="name" v={m.name} w="m" onChange={(v) => set({ measures: upd<MeasureRow>(value.measures, i, { name: v }) })} />
            <label className={css["f"]}><span>analysis</span>
              <select value={m.analysis} onChange={(e) => set({ measures: upd<MeasureRow>(value.measures, i, { analysis: e.target.value as MeasureRow["analysis"] }) })}>
                <option value="">(auto)</option><option>dc</option><option>ac</option><option>tran</option>
              </select></label>
            {m.variant !== undefined && <F label="variant" v={m.variant} w="m" onChange={(v) => set({ measures: upd<MeasureRow>(value.measures, i, { variant: v }) })} />}
            <F label="expr" v={m.expr} w="l" placeholder="max v(out)" onChange={(v) => set({ measures: upd<MeasureRow>(value.measures, i, { expr: v }) })} />
            <button className="small icon" aria-label={`remove measure ${i}`} onClick={() => set({ measures: value.measures.filter((_, j) => j !== i) })}><X size={13} /></button>
          </div>
        ))}
        <div><button className="small" onClick={() => set({ measures: [...value.measures, { name: "", analysis: "", expr: "" }] })}><Plus size={13} /> measure</button></div>
      </Field>
      </Disclosure>
      </>}
      {backendTestbench && <Field label="Conditions" help="Process corner (empty = the default).">
        <div className={css["row"]}>
          <F label="corner" v={value.corner} w="m" placeholder="tt" onChange={(v) => set({ corner: v })} />
        </div>
      </Field>}
    </Fields>
  );
}

function AnalysisFields({ a, i, onChange }: { a: AnalysisRow; i: number; onChange: (a: AnalysisRow) => void }) {
  const p = `analysis ${i} `;
  switch (a.type) {
    case "op": return <span className={css["hint"]}>DC operating point</span>;
    case "dc": return (<>
      <F label="source" v={a.source} w="m" onChange={(v) => onChange({ ...a, source: v })} aria={p + "source"} />
      <F label="start" v={a.start} w="s" onChange={(v) => onChange({ ...a, start: v })} aria={p + "start"} />
      <F label="stop" v={a.stop} w="s" onChange={(v) => onChange({ ...a, stop: v })} aria={p + "stop"} />
      <F label="step" v={a.step} w="s" onChange={(v) => onChange({ ...a, step: v })} aria={p + "step"} />
    </>);
    case "ac": return (<>
      <label className={css["f"]}><span>sweep</span>
        <select value={a.sweep} onChange={(e) => onChange({ ...a, sweep: e.target.value as "dec" | "oct" | "lin" })}><option>dec</option><option>oct</option><option>lin</option></select></label>
      <F label="points" v={a.points} w="s" onChange={(v) => onChange({ ...a, points: v })} aria={p + "points"} />
      <F label="fstart" v={a.fstart} w="m" onChange={(v) => onChange({ ...a, fstart: v })} aria={p + "fstart"} />
      <F label="fstop" v={a.fstop} w="m" onChange={(v) => onChange({ ...a, fstop: v })} aria={p + "fstop"} />
    </>);
    case "tran": return (<>
      <F label="tstep" v={a.tstep} w="s" onChange={(v) => onChange({ ...a, tstep: v })} aria={p + "tstep"} />
      <F label="tstop" v={a.tstop} w="s" onChange={(v) => onChange({ ...a, tstop: v })} aria={p + "tstop"} />
      <F label="tstart" v={a.tstart} w="s" onChange={(v) => onChange({ ...a, tstart: v })} aria={p + "tstart"} />
      <label className={css["f"]}><span>uic</span><input type="checkbox" checked={a.uic} onChange={(e) => onChange({ ...a, uic: e.target.checked })} /></label>
    </>);
  }
}

/** One small labelled input of a row; width class s / m / l (l grows). */
function F({ label, v, onChange, w, placeholder, aria, list }: { label: string; v: string; onChange: (v: string) => void; w: "s" | "m" | "l"; placeholder?: string; aria?: string; list?: string }) {
  return (
    <label className={`${css["f"]} ${css[w]}`}><span>{label}</span>
      <input value={v} list={list} placeholder={placeholder} aria-label={aria ?? label} onChange={(e) => onChange(e.target.value)} /></label>
  );
}
