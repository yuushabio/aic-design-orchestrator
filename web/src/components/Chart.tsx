import { useId, useMemo, useState } from "react";
import type { Trace } from "../api/types";
import { extent, formatSi, logTicks, makeScale, nearestIndex, niceTicks, wantsLogX, type Scale, type Ticks } from "../lib/chart";
import { quantityLabel, robustExtent, xAxisLabel } from "../lib/chartAxes";
import { traceUnit } from "../lib/sim";
import { ColorSwatch } from "./ColorSwatch";
import css from "./Chart.module.css";

const W = 640;
const SERIES = 6;

/** How one trace is drawn: its colour (a CSS colour), dash pattern, and the key of the signal it is of (for the colour picker). */
export type TraceLook = { color: string; dash?: string; key?: string };

export type ChartOptions = {
  /** Manual y range of the (left) axis; an absent side stays automatic. */
  yMin?: number;
  yMax?: number;
  /** Log y axis (only when every value is positive). */
  yLog?: boolean;
  /** Force the x axis log (true) or linear (false); absent: log for AC sweeps. */
  xLog?: boolean;
};

type Axis = { unit: string; idx: number[]; ticks: Ticks; sy: Scale; log: boolean };

const isNum = (v: number | undefined): v is number => v !== undefined && Number.isFinite(v);

function makeAxis(traces: Trace[], idx: number[], unit: string, opts: ChartOptions | null, top: number, bottom: number): Axis {
  const ys = idx.map((i) => traces[i]!.y);
  const positive = ys.every((a) => a.every((v) => !Number.isFinite(v) || v > 0));
  const log = !!opts?.yLog && positive;
  let [lo, hi] = robustExtent(ys);
  if (!Number.isFinite(lo)) { lo = 0; hi = 1; }
  const manualLo = isNum(opts?.yMin), manualHi = isNum(opts?.yMax);
  if (manualLo) lo = opts!.yMin!;
  if (manualHi) hi = opts!.yMax!;
  if (hi < lo) [lo, hi] = [hi, lo];
  const ticks = log ? logTicks(lo, hi) : niceTicks(lo, hi, 5);
  // a manual bound is shown exactly; an automatic one snaps to the ticks
  const d0 = !log && manualLo ? lo : ticks.min;
  const d1 = !log && manualHi && hi > lo ? hi : ticks.max;
  const t: Ticks = log ? ticks : { ticks: ticks.ticks.filter((v) => v >= d0 && v <= d1), min: d0, max: d1 };
  return { unit, idx, ticks: t, sy: makeScale(t.min, t.max, bottom, top, log), log };
}

/**
 * Line chart of one plot: its own autoscaled y axis (robust to outliers), unit-aware labels and SI tick prefixes. A plot that
 * mixes volts and amperes gets a second y axis on the right. `hideX` leaves the x axis out (the top panel of a Bode pair).
 */
export function Chart({ traces, title, unit, options, hideX, height = 280, looks, onColor }: {
  traces: Trace[]; title?: string; unit?: string; options?: ChartOptions; hideX?: boolean; height?: number;
  /** Per-trace colour and dash (aligned with `traces`); absent: the series colours in order. */
  looks?: TraceLook[];
  /** Called with a signal key and a palette index when the user picks a colour in the legend. */
  onColor?: (key: string, idx: number) => void;
}) {
  const colorOf = (i: number): string => looks?.[i]?.color ?? `var(--c${(i % SERIES) + 1})`;
  const [hover, setHover] = useState<number | null>(null);
  const clipId = useId();
  const H = height;
  const M = { l: 66, t: 12, b: hideX ? 10 : 38 };
  const analysis = traces[0]?.analysis ?? "";
  const xLabel = traces[0]?.x_label || "x";

  const geo = useMemo(() => {
    const xs = traces.map((t) => t.x);
    const [x0, x1] = extent(xs);
    const wantLog = options?.xLog ?? wantsLogX(analysis, xs.flat());
    const xlog = wantLog && xs.every((a) => a.every((v) => v > 0));
    const xt = xlog ? logTicks(x0, x1) : niceTicks(x0, x1, 6);
    const units = traces.map((t) => traceUnit(t.name));
    const distinct = [...new Set(units)];
    const dual = distinct.length === 2 && distinct.includes("V") && distinct.includes("A");
    const left = dual ? "V" : (distinct.length === 1 ? distinct[0]! : unit ?? "");
    const all = traces.map((_, i) => i);
    const r = dual ? 56 : 14;
    const axes: Axis[] = [makeAxis(traces, all.filter((i) => !dual || units[i] === "V"), left, options ?? null, M.t, H - M.b)];
    if (dual) axes.push(makeAxis(traces, all.filter((i) => units[i] === "A"), "A", null, M.t, H - M.b));
    return { log: xlog, xt, sx: makeScale(xt.min, xt.max, M.l, W - r, xlog), axes, r };
  }, [traces, analysis, options, unit, H, M.b, M.t]);
  const axisOf = (i: number): Axis => geo.axes.find((a) => a.idx.includes(i)) ?? geo.axes[0]!;

  if (traces.every((t) => t.x.length === 0)) return <div className={css["empty"]}>no data</div>;

  // The crosshair snaps to the x of the first trace; others read their nearest point.
  const ref = traces[0]!;
  const R = W - geo.r;
  const onMove = (e: React.MouseEvent<SVGSVGElement>) => {
    const rc = e.currentTarget.getBoundingClientRect();
    const px = ((e.clientX - rc.left) / rc.width) * W;
    if (px < M.l || px > R) { setHover(null); return; }
    const { xt, log } = geo;
    const f = (px - M.l) / (R - M.l);
    const x = log ? 10 ** (Math.log10(xt.min) + f * (Math.log10(xt.max) - Math.log10(xt.min))) : xt.min + f * (xt.max - xt.min);
    setHover(nearestIndex(ref.x, x));
  };
  const hx = hover !== null && ref.x[hover] !== undefined ? geo.sx(ref.x[hover]!) : null;
  const readout = hover !== null && ref.x[hover] !== undefined
    ? traces.map((t, i) => {
        const j = nearestIndex(t.x, ref.x[hover]!);
        const py = axisOf(i).sy(t.y[j] ?? 0);
        return { name: t.name, i, y: t.y[j] ?? NaN, py: Math.min(H - M.b, Math.max(M.t, py)), px: geo.sx(t.x[j] ?? 0), unit: traceUnit(t.name) };
      })
    : [];
  const boxW = 170, boxH = 18 + readout.length * 14;
  const boxX = hx !== null && hx > W / 2 ? hx - boxW - 8 : (hx ?? 0) + 8;
  const main = geo.axes[0]!;
  const side = geo.axes[1];

  return (
    <figure className={css["chart"]}>
      {title && <figcaption className={css["title"]}>{title}</figcaption>}
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={title ?? "plot"} onMouseMove={onMove} onMouseLeave={() => setHover(null)}>
        <defs><clipPath id={clipId}><rect x={M.l} y={M.t} width={R - M.l} height={H - M.t - M.b} /></clipPath></defs>
        {main.ticks.ticks.map((t) => (
          <g key={`y${t}`}>
            <line x1={M.l} x2={R} y1={main.sy(t)} y2={main.sy(t)} className={css["grid"]} />
            <text x={M.l - 6} y={main.sy(t)} dy="0.32em" textAnchor="end" className={css["tick"]}>{formatSi(t)}</text>
          </g>
        ))}
        {side?.ticks.ticks.map((t) => (
          <text key={`y2${t}`} x={R + 6} y={side.sy(t)} dy="0.32em" textAnchor="start" className={css["tick"]}>{formatSi(t)}</text>
        ))}
        {geo.xt.ticks.map((t) => (
          <g key={`x${t}`}>
            <line x1={geo.sx(t)} x2={geo.sx(t)} y1={M.t} y2={H - M.b} className={css["grid"]} />
            {!hideX && <text x={geo.sx(t)} y={H - M.b + 14} textAnchor="middle" className={css["tick"]}>{formatSi(t)}</text>}
          </g>
        ))}
        <rect x={M.l} y={M.t} width={R - M.l} height={H - M.t - M.b} className={css["frame"]} />
        {main.unit && <text transform={`translate(12 ${(M.t + H - M.b) / 2}) rotate(-90)`} textAnchor="middle" className={css["axis"]}>{quantityLabel(main.unit)}{main.log ? " log" : ""}</text>}
        {side && <text transform={`translate(${W - 12} ${(M.t + H - M.b) / 2}) rotate(90)`} textAnchor="middle" className={css["axis"]}>{quantityLabel(side.unit)}</text>}
        {!hideX && <text x={(M.l + R) / 2} y={H - 4} textAnchor="middle" className={css["axis"]}>{xAxisLabel(xLabel)}{geo.log ? " (log)" : ""}</text>}
        <g clipPath={`url(#${clipId})`}>
          {traces.map((t, i) => {
            const ax = axisOf(i);
            return (
              <polyline key={t.name + i} className={css["line"]} style={{ stroke: colorOf(i) }} strokeDasharray={looks?.[i]?.dash || undefined}
                points={t.x.map((x, k) => ({ x, y: t.y[k] ?? NaN })).filter((p) => Number.isFinite(p.y)).map((p) => `${geo.sx(p.x).toFixed(1)},${ax.sy(p.y).toFixed(1)}`).join(" ")} />
            );
          })}
        </g>
        {hx !== null && (
          <g pointerEvents="none">
            <line x1={hx} x2={hx} y1={M.t} y2={H - M.b} className={css["cross"]} />
            {readout.map((r) => <circle key={r.i} cx={r.px} cy={r.py} r={3.5} style={{ fill: colorOf(r.i) }} className={css["dot"]} />)}
            <rect x={boxX} y={M.t + 4} width={boxW} height={boxH} rx={4} className={css["box"]} />
            <text x={boxX + 8} y={M.t + 17} className={css["boxHead"]}>{xLabel} = {formatSi(ref.x[hover!]!, 4)}</text>
            {readout.map((r, k) => (
              <text key={r.i} x={boxX + 8} y={M.t + 31 + k * 14} className={css["boxRow"]}>
                <tspan style={{ fill: colorOf(r.i) }}>{"●"} </tspan>{r.name}: {formatSi(r.y, 4)}{r.unit ? ` ${r.unit}` : ""}
              </text>
            ))}
          </g>
        )}
      </svg>
      {(traces.length > 1 || onColor) && (
        <ul className={css["legend"]}>
          {traces.map((t, i) => {
            const key = looks?.[i]?.key;
            return (
              <li key={t.name + i}>
                {onColor && key !== undefined
                  ? <ColorSwatch color={colorOf(i)} dash={looks?.[i]?.dash} label={t.name} onPick={(idx) => onColor(key, idx)} />
                  : <span className={css["swatch"]} style={{ background: colorOf(i) }} />}
                {t.name}
              </li>
            );
          })}
        </ul>
      )}
    </figure>
  );
}
