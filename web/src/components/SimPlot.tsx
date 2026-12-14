import type { Trace } from "../api/types";
import type { AxisState, PlotDesc } from "../lib/simPlots";
import { Chart, type ChartOptions, type TraceLook } from "./Chart";
import css from "./SimPlot.module.css";

const num = (s: string | undefined): number | undefined => {
  if (s === undefined || s.trim() === "") return undefined;
  const v = Number(s);
  return Number.isFinite(v) ? v : undefined;
};

export function chartOptions(a: AxisState | undefined): ChartOptions | undefined {
  if (!a) return undefined;
  const o: ChartOptions = {};
  const lo = num(a.yMin), hi = num(a.yMax);
  if (lo !== undefined) o.yMin = lo;
  if (hi !== undefined) o.yMax = hi;
  if (a.yLog) o.yLog = true;
  if (a.xLog !== undefined) o.xLog = a.xLog;
  return Object.keys(o).length ? o : undefined;
}

/** One plot of the results with its own axes: manual y range, log / linear toggles. */
export function SimPlot({ plot, axis, onAxis, hideX, height, label, looks, onColor }: {
  plot: PlotDesc; /** Replaces the title (a Bode panel names its two plots by quantity). */ label?: string; axis: AxisState | undefined; onAxis: (next: AxisState) => void; hideX?: boolean; height?: number;
  /** Colour and dash of a trace, and the colour override handler (legend swatches). */
  looks?: (t: Trace) => TraceLook; onColor?: (key: string, idx: number) => void;
}) {
  const a = axis ?? {};
  const set = (patch: Partial<AxisState>) => onAxis({ ...a, ...patch });
  const n = plot.traces.length;
  const traces: Trace[] = plot.traces;
  return (
    <div className={css["plot"]}>
      <Chart traces={traces} options={chartOptions(axis)} hideX={hideX} height={height} looks={looks ? traces.map(looks) : undefined} onColor={onColor}
        title={label ?? `${plot.title} (${n} trace${n === 1 ? "" : "s"})`} />
      <details className={css["axes"]}>
        <summary>Axes</summary>
        <div className={css["row"]}>
          <label>y min <input aria-label={`y min of ${plot.title}`} size={7} value={a.yMin ?? ""} onChange={(e) => set({ yMin: e.target.value })} /></label>
          <label>y max <input aria-label={`y max of ${plot.title}`} size={7} value={a.yMax ?? ""} onChange={(e) => set({ yMax: e.target.value })} /></label>
          <label><input type="checkbox" aria-label={`log y of ${plot.title}`} checked={!!a.yLog} onChange={(e) => set({ yLog: e.target.checked })} /> log y</label>
          <label><input type="checkbox" aria-label={`log x of ${plot.title}`} checked={a.xLog ?? plot.analysis === "ac"} onChange={(e) => set({ xLog: e.target.checked })} /> log x</label>
          <button type="button" onClick={() => onAxis({})}>Reset axes</button>
        </div>
      </details>
    </div>
  );
}
