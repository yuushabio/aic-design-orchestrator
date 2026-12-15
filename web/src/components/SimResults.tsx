import { Download } from "lucide-react";
import { useEffect, useState } from "react";
import { api, useSettings } from "../store/settings";
import { useDraftState } from "../store/drafts";
import type { ArtifactFile, Trace } from "../api/types";
import { traceUnit } from "../lib/sim";
import { LAYOUTS, RUN_DASHES, assignColors, buildPlots, paletteVar, classify, hiddenNote, loadPlotState, newSeed, savePlotState, sigKey, type AnalysisFilter, type AxisState, type Layout, type PlotState, type PT } from "../lib/simPlots";
import { metricTable } from "../lib/simMetrics";
import { runLabel } from "../lib/simSource";
import { formatSi } from "../lib/chart";
import { SimPlot } from "./SimPlot";
import { ColorSwatch } from "./ColorSwatch";
import sp from "./SimPlot.module.css";
import { ui } from "./ui";

type SimResultShape = { measures?: Record<string, number | string>; vectors?: Trace[]; n_points?: number };

/** An earlier run the results can be laid over (same testbench on another source). */
export type CompareRun = { id: string; label: string };

export function SimResults(props: SimResultsProps) {
  // the plot state (layout, colours, seed) belongs to a design and testbench class: a change of either starts afresh
  return <SimResultsBody key={`${props.design ?? ""}\u0000${props.kind ?? ""}`} {...props} />;
}

type SimResultsProps = Parameters<typeof SimResultsBody>[0];

function SimResultsBody({ result, jobId, artifacts, design, label, runs, plotsOnly, kind = "" }: {
  result: SimResultShape; jobId: string; artifacts: ArtifactFile[]; design?: string;
  /** What this run simulated (shown as the legend of the overlay). */
  label?: string;
  /** Other finished runs of the design: the user may overlay one on this run. */
  runs?: CompareRun[];
  /** Leave the metrics table out (a result card shows its own): the operating point, plots and downloads only. */
  plotsOnly?: boolean;
  /** The testbench class the run was made with (its metric quantities decide which traces are shown by default). */
  kind?: string;
}) {
  // the plot choice and the overlaid run outlive a stage switch (the page remounts): kept per design
  const scope = `${design ?? ""}/sim-results`;
  const [otherId, setOtherId] = useDraftState<string>(`${scope}/overlay`, "");
  const [other, setOther] = useState<{ label: string; result: SimResultShape } | null>(null);
  const [otherError, setOtherError] = useState("");
  useEffect(() => {
    setOther(null); setOtherError("");
    if (!otherId) return;
    let alive = true;
    api.job(otherId).then((j) => {
      if (!alive) return;
      if (j.state === "succeeded" && j.result) setOther({ label: runLabel(j), result: j.result as SimResultShape });
      else setOtherError(`Run ${otherId} has no results to compare.`);
    }, (e: unknown) => alive && setOtherError(e instanceof Error ? e.message : String(e)));
    return () => { alive = false; };
  }, [otherId]);
  // the layout is kept per design and testbench class (session draft + local storage), by signal name, so a new run keeps it
  const [plot, setPlot] = useDraftState<PlotState>(`${scope}/layout/${kind || "-"}`, loadPlotState(design ?? "", kind));
  const update = (next: PlotState) => {
    setPlot(next);
    if (design) savePlotState(design, kind, next);
  };
  // the default colours' seed: drawn once, kept in the plot state (so it persists); stable for the lifetime without a design
  const [fallbackSeed] = useState(newSeed);
  const seed = plot.seed || fallbackSeed;
  useEffect(() => { if (!plot.seed) update({ ...plot, seed: fallbackSeed }); }, []);
  const setAxis = (id: string, a: AxisState) => update({ ...plot, axes: { ...plot.axes, [id]: a } });
  const token = useSettings((s) => s.token);
  const here = label ?? "this run";
  const compare = other !== null;
  const tag = (t: Trace, who: string): Trace => (compare && t.analysis !== "op" ? { ...t, name: `${t.name} @ ${who}` } : t);
  const metrics = metricTable([{ measures: result.measures ?? {} }, ...(other ? [{ measures: other.result.measures ?? {} }] : [])]);
  const runOf = new WeakMap<Trace, number>();
  const sigOf = new WeakMap<Trace, string>(); // the (run-tagged) trace -> its untagged signal key
  const mk = (t: Trace, who: string, run: number): PT => { const tt = tag(t, who); runOf.set(tt, run); sigOf.set(tt, sigKey(t)); return { t: tt, sig: sigKey(t) }; };
  const keyed: PT[] = [
    ...(result.vectors ?? []).map((t) => mk(t, here, 0)),
    ...(other ? (other.result.vectors ?? []).filter((t) => t.analysis !== "op").map((t) => mk(t, other.label, 1)) : []),
  ];
  const vectors = keyed.map((k) => k.t);
  const opPoints = vectors.filter((t) => t.analysis === "op");
  const waveforms = keyed.filter((k) => k.t.analysis !== "op" && k.t.x.length > 0);
  const info = classify(waveforms, kind);
  const items = buildPlots(waveforms, info, plot);
  const colors = assignColors(waveforms, info, plot.colors, seed);
  const looks = (t: Trace) => { const sig = sigOf.get(t) ?? sigKey(t); return { color: paletteVar(colors.get(sig) ?? 0), dash: RUN_DASHES[(runOf.get(t) ?? 0) % RUN_DASHES.length], key: sig }; };
  const setColor = (key: string, idx: number) => update({ ...plot, colors: { ...plot.colors, [key]: idx } });
  const note = hiddenNote(waveforms, info);
  const signals = [...new Map(waveforms.map((k) => [k.sig, k.t] as const)).entries()];
  const analyses = new Set(waveforms.map((k) => k.t.analysis));
  const plotNo = (sig: string) => Math.min(plot.assign[sig] ?? (info.get(sig)?.hidden && !plot.showHidden ? 0 : 1), plot.plots);
  const csv = artifacts.filter((a) => /\.csv$/i.test(a.name));

  const download = async (e: React.MouseEvent, name: string) => {
    if (!token) return;
    e.preventDefault();
    const b = await api.artifactBlob(jobId, name);
    const u = URL.createObjectURL(b);
    const a = document.createElement("a");
    a.href = u; a.download = name.split("/").pop() ?? name; a.click();
    URL.revokeObjectURL(u);
  };

  return (
    <div>
      {runs && runs.length > 0 && (
        <div>
          <label>Overlay another run{" "}
            <select aria-label="overlay run" value={otherId} onChange={(e) => setOtherId(e.target.value)}>
              <option value="">none</option>
              {runs.map((r) => <option value={r.id} key={r.id}>{r.label}</option>)}
            </select>
          </label>
          {otherError && <div className={ui["error"]} role="alert">{otherError}</div>}
        </div>
      )}
      {design && waveforms.length > 0 && (
        <div>
          <div className={sp["opts"]}>
            <label>Plot template{" "}
              <select value={plot.analysis} onChange={(e) => update({ ...plot, analysis: e.target.value as AnalysisFilter })}>
                <option value="all">All analyses</option>
                {analyses.has("ac") && <option value="ac">AC response</option>}
                {analyses.has("tran") && <option value="tran">Transient waveforms</option>}
                {analyses.has("dc") && <option value="dc">DC sweep</option>}
              </select>
            </label>
            <label>Layout{" "}
              <select value={plot.layout} onChange={(e) => update({ ...plot, layout: e.target.value as Layout })}>
                {LAYOUTS.map(([id, text]) => <option value={id} key={id}>{text}</option>)}
              </select>
            </label>
            {analyses.has("ac") && (
              <label title="Magnitude on top, phase below, one panel per AC signal">
                <input type="checkbox" checked={plot.bode && plot.layout !== "custom"} disabled={plot.layout === "custom"}
                  onChange={(e) => update({ ...plot, bode: e.target.checked })} /> Bode panels
              </label>
            )}
            {note && (
              <label>
                <input type="checkbox" checked={plot.showHidden} onChange={(e) => update({ ...plot, showHidden: e.target.checked })} /> Show hidden traces
              </label>
            )}
          </div>
          {note && !plot.showHidden && <div className={sp["note"]}>hidden: {note}</div>}
          {plot.layout === "custom" && (
            <fieldset>
              <legend>Plot of each signal</legend>
              <div className={sp["row"]}>
                <button type="button" onClick={() => update({ ...plot, plots: Math.min(12, plot.plots + 1) })}>Add plot</button>
                <button type="button" disabled={plot.plots <= 1} onClick={() => update({ ...plot, plots: plot.plots - 1 })}>Remove plot</button>
                <span className={sp["note"]}>{plot.plots} plot{plot.plots === 1 ? "" : "s"}; magnitude and phase are always plotted apart</span>
              </div>
              {signals.map(([sig, trace]) => (
                <label key={sig} style={{ display: "block" }}>
                  <select aria-label={`plot of ${trace.name.replace(/ @ .*$/, "")} (${trace.analysis})`} value={plotNo(sig)}
                    onChange={(e) => update({ ...plot, assign: { ...plot.assign, [sig]: Number(e.target.value) } })}>
                    <option value={0}>not plotted</option>
                    {Array.from({ length: plot.plots }, (_, i) => <option value={i + 1} key={i}>plot {i + 1}</option>)}
                  </select>{" "}
                  <ColorSwatch color={paletteVar(colors.get(sig) ?? 0)} label={trace.name.replace(/ @ .*$/, "")} onPick={(i) => setColor(sig, i)} />{" "}
                  {trace.name.replace(/ @ .*$/, "")} ({trace.analysis})
                </label>
              ))}
            </fieldset>
          )}
          {items.length === 0 && <div className={ui["muted"]}>No recorded waveforms match this plot.</div>}
        </div>
      )}
      {!plotsOnly && metrics.length > 0 && (
        <table aria-label="measures" style={{ maxWidth: compare ? 900 : 620, marginBottom: 12 }}>
          <thead><tr>
            <th>Metric</th><th>{compare ? here : "Value"}</th>
            {compare && <><th>{other.label}</th><th>Change</th></>}
          </tr></thead>
          <tbody>{metrics.map((m) => (
            <tr key={m.name}>
              <td title={m.name}>{m.label}{m.label !== m.name && <span className={ui["muted"]}> ({m.name})</span>}</td>
              {m.values.map((v, i) => <td key={i} className={ui["mono"]} style={m.failed[i] ? { color: "var(--err)" } : undefined}>{v || "-"}</td>)}
              {compare && <td className={ui["mono"]}>{m.delta || "-"}</td>}
            </tr>
          ))}</tbody>
        </table>
      )}
      {opPoints.length > 0 && (
        <table aria-label="operating point" style={{ maxWidth: 520, marginBottom: 12 }}>
          <thead><tr><th>Node / branch</th><th>Value</th></tr></thead>
          <tbody>{opPoints.map((t) => {
            const u = traceUnit(t.name);
            return <tr key={t.name}><td className={ui["mono"]}>{t.name}</td><td className={ui["mono"]}>{t.y[0] === undefined ? "-" : `${formatSi(t.y[0], 5)}${u ? ` ${u}` : ""}`}</td></tr>;
          })}</tbody>
        </table>
      )}
      {items.map((it) => it.kind === "bode" ? (
        <div className={sp["bode"]} key={it.id}>
          <div className={ui["muted"]} style={{ fontWeight: 600 }}>{it.title}</div>
          <SimPlot plot={it.mag} label="magnitude" axis={plot.axes[it.mag.id]} onAxis={(a) => setAxis(it.mag.id, a)} hideX height={190} looks={looks} onColor={setColor} />
          <SimPlot plot={it.phase} label="phase" axis={plot.axes[it.phase.id]} onAxis={(a) => setAxis(it.phase.id, a)} height={230} looks={looks} onColor={setColor} />
        </div>
      ) : (
        <SimPlot key={it.plot.id} plot={it.plot} axis={plot.axes[it.plot.id]} onAxis={(a) => setAxis(it.plot.id, a)} looks={looks} onColor={setColor} />
      ))}
      {(plotsOnly || metrics.length === 0) && waveforms.length === 0 && opPoints.length === 0 && <div className={ui["muted"]}>{plotsOnly ? "No waveforms in the result." : "No measures or traces in the result."}</div>}
      {csv.map((a) => (
        <div key={a.name}>
          <a href={api.artifactUrl(jobId, a.name)} download onClick={(e) => void download(e, a.name)}>
            <Download size={14} /> {a.name} (CSV{result.n_points ? `, ${result.n_points} points` : ""})
          </a>
        </div>
      ))}
    </div>
  );
}
