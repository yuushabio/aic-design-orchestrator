import { backendTitle } from "../lib/backendTitle";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, Columns2, Grid2x2, Layers } from "lucide-react";
import type { ActionStatus, Design } from "../api/types";
import { api } from "../store/settings";
import { createCellRenders, fetchRenders, type DesignRenders, type RenderInfo, type RenderStage } from "../api/renders";
import {
  choiceSource, CURRENT, findRender, INITIAL_COMPARE, stageDefault, isVisible, metricRows, renderLabel, setSide, sourceBackends,
  toggleCompare, unionLayers, type CompareState, type SourceBackend, type SourceChoice,
} from "../lib/renderSource";
import {
  gridColumns, gridMetricRows, gridReady, gridRenders, GRID_MAX, GRID_MIN, INITIAL_GRID, latestPerBackend, presetLatest, toggleGrid, toggleGridJob, unionFit, type GridState,
} from "../lib/renderGrid";
import type { LayerVisibility, LayoutViewData } from "../lib/layoutView";
import { fromLinked, type LayoutLink, type LinkedView } from "../lib/layoutLink";
import { LayoutPanel, LayoutViewer } from "./LayoutViewer";
import { getStageState, rendersSeen, saveStageState, stageStateKey } from "../store/viewState";
import { useJobRevs } from "../lib/designContext";
import { usePanelFill } from "./PanelSize";
import { SharedLegend } from "./SharedLegend";
import { ErrorBox, ui } from "./ui";
import css from "./RenderPanel.module.css";

/** How long to wait before asking again for a run that is recorded on the design but not finished yet. */
export const RENDER_POLL_MS = 1000;
const RENDER_POLL_MAX = 900;

/**
 * Renders of one design/stage; reloads when the design changes (a new run finished).
 * The list is shown at once from the last load of this design + stage (a remount by the flow rail) and refreshed behind it.
 *
 * `lastJob` is the stage's last job on the design. The server records a run on the design (updated_at, last_job) inside the
 * job, before the job counts as succeeded, and the list only holds succeeded jobs: the fetch made when the design changed can
 * lack that job, and nothing changes afterwards. So while `lastJob` is missing from the list and still queued or running, ask again.
 */
export function useRenders(design: string, stage: RenderStage, version: string | undefined, lastJob?: string | null) {
  const [data, setData] = useState<DesignRenders | null>(() => rendersSeen.get(`${design}|${stage}`) ?? null);
  const [error, setError] = useState<unknown>(null);
  const { doneRev } = useJobRevs();
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const has = (d: DesignRenders, id: string) => d.backends.some((b) => b.renders.some((r) => r.job === id));
    const load = async (attempt: number, afterDone = false): Promise<void> => {
      try {
        const d = await fetchRenders(design, stage);
        if (!alive) return;
        const prev = rendersSeen.get(`${design}|${stage}`);
        rendersSeen.set(`${design}|${stage}`, d);
        setData((cur) => (cur && prev && JSON.stringify(prev) === JSON.stringify(d) ? cur : d));
        setError(null);
        if (!lastJob || afterDone || has(d, lastJob) || attempt >= RENDER_POLL_MAX) return;
        const j = await api.job(lastJob).catch(() => null);
        if (!alive || !j) return;
        // finished since the list was read: read it again at once; still going: wait; failed or cancelled: nothing to show
        if (j.state === "succeeded") void load(attempt + 1, true); // once: a succeeded job that is no render stays out
        else if (j.state === "queued" || j.state === "running") timer = setTimeout(() => void load(attempt + 1), RENDER_POLL_MS);
      } catch (e) { if (alive) setError(e); }
    };
    void load(0);
    return () => { alive = false; clearTimeout(timer); };
  }, [design, stage, version, lastJob, doneRev]);
  return { data, error };
}

/** Custom select (a listbox popover) so the options can carry per-backend availability and reasons. */
export function SourceSelect({ label, sources, value, onChange }: {
  label: string; sources: SourceBackend[]; value: SourceChoice; onChange: (c: SourceChoice) => void;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  const sel = findRender(sources, value);
  const text = value.job === null ? `current layout${sel ? ` (${backendTitle(sel.backend)} ${renderLabel(sel)})` : ""}` : sel ? `${backendTitle(sel.backend)}: ${renderLabel(sel)}` : `job ${value.job}`;
  const pick = (c: SourceChoice) => { onChange(c); setOpen(false); };

  return (
    <div className={css["select"]} ref={ref}>
      <button type="button" className={css["selectBtn"]} aria-haspopup="listbox" aria-expanded={open} aria-label={label} onClick={() => setOpen((o) => !o)} title={text}>
        <span className={css["selectText"]}>{text}</span><ChevronDown size={14} />
      </button>
      {open && (
        <div className={css["pop"]} role="listbox" aria-label={`${label} options`}>
          <div role="option" aria-selected={value.job === null} className={`${css["opt"]} ${value.job === null ? css["optOn"] : ""}`} onClick={() => pick(CURRENT)}>
            <b>Current layout</b> <span className={ui["muted"]}>the design's layout, as the next stage will use it</span>
          </div>
          {sources.map((s) => (
            <div key={s.backend} role="group" aria-label={s.backend} data-testid={`source-${s.backend}`}>
              <div className={`${css["group"]} ${s.ok ? "" : css["off"]}`} title={s.reason}>
                <span className={s.ok ? css["dotOk"] : css["dotOff"]} aria-hidden />
                <b>{backendTitle(s.backend)}</b> <span>{s.ok ? "available" : "unavailable"}</span>
                {s.reason && s.reason.trim().toLowerCase() !== (s.ok ? "available" : "unavailable") && <span className={css["why"]}>{s.reason}</span>}
              </div>
              {s.renders.length === 0 && <div className={`${css["opt"]} ${css["none"]}`} aria-disabled>no layouts produced yet</div>}
              {s.renders.map((r) => (
                <div
                  key={r.job} role="option" aria-selected={value.job === r.job} aria-disabled={!r.viewable} title={r.reason ?? r.gds ?? undefined}
                  className={`${css["opt"]} ${value.job === r.job ? css["optOn"] : ""} ${r.viewable ? "" : css["optOff"]}`}
                  onClick={() => { if (r.viewable) pick(r.stage === "cell" && r.preview ? { job: r.job, preview: true } : { job: r.job }); }}
                >
                  {renderLabel(r)}{r.current ? " (current)" : ""}{r.render_only ? " (not applied)" : ""}{r.viewable ? "" : ` - ${r.reason ?? "not viewable"}`}
                  <span className={css["job"]}>{r.job}</span>
                </div>
              ))}
            </div>
          ))}
          {sources.length === 0 && <div className={`${css["opt"]} ${css["none"]}`}>no backend provides this action</div>}
        </div>
      )}
    </div>
  );
}

export function RenderPanel({ design, stage, act, drcJob }: { design: Design; stage: RenderStage; act: ActionStatus | undefined; drcJob?: string | null }) {
  const [reload, setReload] = useState(0);
  const [creating, setCreating] = useState<string | null>(null);
  const [createErr, setCreateErr] = useState<unknown>(null);
  const version = `${design.updated_at}|${JSON.stringify(design.layout)}|${design.stages[stage]?.last_job ?? ""}|${reload}`;

  // run the create on every backend that can, one after the other, then reload the list
  const createAll = async () => {
    setCreateErr(null);
    try {
      const job = await createCellRenders(design.name);
      setCreating(job.id);
      for (let i = 0; i < 1800; i++) {
        const j = await api.job(job.id);
        if (["succeeded", "failed", "cancelled"].includes(j.state)) break;
        if (i % 3 === 2) setReload((n) => n + 1); // show finished ones while the rest run
        await new Promise((r) => setTimeout(r, 2000));
      }
    } catch (e) { setCreateErr(e); } finally { setCreating(null); setReload((n) => n + 1); }
  };
  const { data, error } = useRenders(design.name, stage, version, design.stages[stage]?.last_job);
  const sources = useMemo(() => sourceBackends(act, data), [act, data]);
  // the source pick, compare and grid survive a remount (the flow rail), per design + stage
  const sk = stageStateKey(design.name, stage);
  const [picked, setCmp] = useState<CompareState | null>(() => getStageState(sk)?.picked ?? null);
  const [grid, setGrid] = useState<GridState>(() => getStageState(sk)?.grid ?? INITIAL_GRID);
  useEffect(() => { saveStageState(sk, { picked, grid }); }, [sk, picked, grid]);
  // until the user picks, side A is the stage's own newest layout (see stageDefault); a pick whose render is gone falls back to it
  const cmp = useMemo<CompareState>(() => {
    const gone = (c: SourceChoice) => data !== null && c.job !== null && !sources.some((s) => s.renders.some((r) => r.job === c.job));
    return picked && !gone(picked.a) && !(picked.on && gone(picked.b)) ? picked : { ...INITIAL_COMPARE, a: stageDefault(sources, stage) };
  }, [picked, sources, data, stage]);
  const hasAny = sources.some((s) => s.renders.length > 0);
  const fillPanel = usePanelFill();

  return (
    <div className={`${css["panel"]} ${fillPanel ? css["panelFill"] : ""}`} data-testid="render-panel">
      <div className={css["bar"]}>
        <span className={css["lbl"]}>Source</span>
        <SourceSelect label="render source" sources={sources} value={cmp.a} onChange={(c) => setCmp(setSide(cmp, "a", c))} />
        {stage === "cell" && (
          <button type="button" onClick={() => void createAll()} disabled={creating !== null} title="Create the cell on every available backend, one after the other; the design's layout stays as it is">
            <Layers size={14} /> {creating ? "Creating on all backends..." : "Create with all backends"}
          </button>
        )}
        <button type="button" className={cmp.on ? css["on"] : ""} aria-pressed={cmp.on} disabled={!hasAny && !cmp.on} onClick={() => { setGrid((g) => ({ ...g, on: false })); setCmp(toggleCompare(cmp, sources)); }} title="Show two renders side by side">
          <Columns2 size={14} /> Compare
        </button>
        <button type="button" className={grid.on ? css["on"] : ""} aria-pressed={grid.on} disabled={!hasAny && !grid.on} onClick={() => { setCmp({ ...cmp, on: false }); setGrid((g) => toggleGrid(g, sources)); }} title="Show 2 to 6 renders at once, with linked zoom and a metrics table">
          <Grid2x2 size={14} /> Grid
        </button>
        {grid.on && <GridPicker sources={sources} state={grid} onChange={setGrid} />}
      </div>
      <ErrorBox error={error} />
      <ErrorBox error={createErr} />
      {grid.on ? (
        <GridView design={design.name} sources={sources} state={grid} onChange={setGrid} version={version} />
      ) : cmp.on ? (
        <CompareView design={design.name} sources={sources} state={cmp} onChange={setCmp} version={version} />
      ) : cmp.a.job === null ? (
        <LayoutPanel design={design} layout={design.layout} drcJob={drcJob} stateKey={sk} />
      ) : (
        <LayoutViewer source={choiceSource(design.name, cmp.a)} version={version} stateKey={sk} />
      )}
    </div>
  );
}

/** Link state shared by the two viewers of a compare: zoom/pan (in um) and layer toggles. */
export function useLink(): { view: LinkedView | null; vis: LayerVisibility; setVis: LayoutLink["setVis"]; setView: (l: LinkedView) => void } {
  const [view, setView] = useState<LinkedView | null>(null);
  const [vis, setVis] = useState<LayerVisibility>({});
  return useMemo(() => ({ view, vis, setVis, setView }), [view, vis]);
}

export function CompareView({ design, sources, state, onChange, version }: {
  design: string; sources: SourceBackend[]; state: CompareState; onChange: (s: CompareState) => void; version?: string;
}) {
  const shared = useLink();
  const [da, setDa] = useState<LayoutViewData | null>(null);
  const [db, setDb] = useState<LayoutViewData | null>(null);
  const linkA = useMemo<LayoutLink>(() => ({ id: "a", ...shared }), [shared]);
  const linkB = useMemo<LayoutLink>(() => ({ id: "b", ...shared }), [shared]);
  const onA = useCallback((d: LayoutViewData | null) => setDa(d), []);
  const onB = useCallback((d: LayoutViewData | null) => setDb(d), []);
  const layers = useMemo(() => unionLayers(da?.layers, db?.layers), [da, db]);
  const ra = findRender(sources, state.a), rb = findRender(sources, state.b);
  const rows = metricRows([ra, rb]);
  const zoom = shared.view ? fromLinked(shared.view, 1) : null;

  return (
    <div className={css["compare"]} data-testid="compare-view" data-linked-scale={zoom ? zoom.scale : ""}>
     <div className={css["withLegend"]}>
      <div className={css["main"]}>
      <div className={css["cols"]}>
        {(["a", "b"] as const).map((side) => (
          <div key={side} className={css["col"]}>
            <div className={css["side"]}>
              <b>{side.toUpperCase()}</b>
              <SourceSelect label={`source ${side.toUpperCase()}`} sources={sources} value={state[side]} onChange={(c) => onChange(setSide(state, side, c))} />
            </div>
            <LayoutViewer
              source={choiceSource(design, state[side])} version={version} link={side === "a" ? linkA : linkB} compact
              onData={side === "a" ? onA : onB} gridKey="layout-compare"
            />
          </div>
        ))}
      </div>
      <div className={css["tableWrap"]}><table className={css["metrics"]} aria-label="metrics comparison">
        <thead>
          <tr><th>Metric</th><th>A {ra ? `(${backendTitle(ra.backend)})` : ""} {ra?.badges.map((b) => <span key={b} className={css["badge"]}>{b}</span>)}</th><th>B {rb ? `(${backendTitle(rb.backend)})` : ""} {rb?.badges.map((b) => <span key={b} className={css["badge"]}>{b}</span>)}</th></tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.key} data-testid={`metric-${r.key}`}>
              <td>{r.label}{r.unit ? ` (${r.unit})` : ""}</td>
              {r.values.map((v, i) => <td key={i} className={r.best === i ? css["best"] : ""}>{v ?? "-"}</td>)}
            </tr>
          ))}
          {rows.length === 0 && <tr><td colSpan={3} className={ui["muted"]}>No metrics recorded for these renders.</td></tr>}
        </tbody>
      </table></div>
      </div>
      <SharedLegend title="both sides" layers={layers} vis={shared.vis} onToggle={(k) => shared.setVis((v) => ({ ...v, [k]: !isVisible(v, k) }))} />
     </div>
    </div>
  );
}

// ---- N-up grid ------------------------------------------------------------------------------------

/** Pick the renders of the grid (2-6) from a checklist, or take the newest render of every backend. */
export function GridPicker({ sources, state, onChange }: { sources: SourceBackend[]; state: GridState; onChange: (s: GridState) => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);
  const latest = latestPerBackend(sources);
  return (
    <div className={css["select"]} ref={ref} data-testid="grid-picker">
      <button type="button" onClick={() => onChange(presetLatest(state, sources))} disabled={latest.length < GRID_MIN} title="The newest render of every backend" data-testid="preset-latest">
        All backends (latest)
      </button>{" "}
      <button type="button" className={css["selectBtn"]} aria-haspopup="listbox" aria-expanded={open} aria-label="grid renders" onClick={() => setOpen((o) => !o)}>
        <span className={css["selectText"]}>{state.jobs.length} of {GRID_MAX} renders</span><ChevronDown size={14} />
      </button>
      {open && (
        <div className={css["pop"]} role="group" aria-label="grid renders options">
          {sources.filter((s) => s.renders.length > 0).map((s) => (
            <div key={s.backend} role="group" aria-label={s.backend}>
              <div className={css["group"]}><b>{backendTitle(s.backend)}</b></div>
              {s.renders.map((r) => (
                <label key={r.job} className={`${css["opt"]} ${r.viewable ? "" : css["optOff"]}`} title={r.reason ?? undefined}>
                  <span>
                    <input
                      type="checkbox" aria-label={`grid ${s.backend} ${r.job}`} checked={state.jobs.includes(r.job)}
                      disabled={!r.viewable || (!state.jobs.includes(r.job) && state.jobs.length >= GRID_MAX)}
                      onChange={() => onChange(toggleGridJob(state, r.job))}
                    />{" "}
                    {renderLabel(r)}
                  </span>
                  <span className={css["job"]}>{r.job}</span>
                </label>
              ))}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function Badges({ r }: { r: RenderInfo }) {
  return <>{r.badges.map((b) => <span key={b} className={css["badge"]}>{b}</span>)}</>;
}

function GridPanel({ design, render, shared, version, onData, height }: {
  design: string; render: RenderInfo; shared: ReturnType<typeof useLink>; version?: string; onData: (job: string, d: LayoutViewData | null) => void; height: number;
}) {
  const link = useMemo<LayoutLink>(() => ({ id: render.job, ...shared, independentFit: true }), [render.job, shared]);
  const report = useCallback((d: LayoutViewData | null) => onData(render.job, d), [onData, render.job]);
  return (
    <div className={css["col"]} data-testid={`grid-panel-${render.job}`}>
      <div className={css["side"]}>
        <b>{backendTitle(render.backend)}</b><Badges r={render} />
        <span className={css["job"]}>{render.job}</span>
      </div>
      <LayoutViewer source={choiceSource(design, { job: render.job })} version={version} link={link} compact height={height} onData={report} gridKey="layout-compare" />
    </div>
  );
}

const GRID_KEYS = new Set(gridMetricRows([]).map((r) => r.key));

/** 2-6 renders in an adaptive grid: zoom and pan linked in um, one layer list, one metrics table. */
export function GridView({ design, sources, state, onChange, version }: {
  design: string; sources: SourceBackend[]; state: GridState; onChange: (s: GridState) => void; version?: string;
}) {
  const shared = useLink();
  const [datas, setDatas] = useState<Record<string, LayoutViewData | null>>({});
  const onData = useCallback((job: string, d: LayoutViewData | null) => setDatas((m) => (m[job] === d ? m : { ...m, [job]: d })), []);
  const renders = useMemo(() => gridRenders(state, sources), [state, sources]);
  const layers = useMemo(() => unionLayers(...renders.map((r) => datas[r.job]?.layers)), [renders, datas]);
  const rootRef = useRef<HTMLDivElement>(null);
  const { setView } = shared;
  // "Fit all": every panel at the same scale, the union of all the layouts' extents
  const fitAll = useCallback(() => {
    const canvas = rootRef.current?.querySelector<HTMLElement>('[aria-label="layout canvas"]');
    const size = { w: canvas?.clientWidth ?? 0, h: canvas?.clientHeight ?? 0 };
    const extents = renders.flatMap((r) => { const d = datas[r.job]; return d ? [{ dbu: d.dbu, bbox: d.bbox }] : []; });
    const v = extents.length === renders.length ? unionFit(extents, size) : null;
    if (v) setView(v);
    return v !== null;
  }, [renders, datas, setView]);
  if (!gridReady(renders)) {
    return <div className={ui["muted"]} data-testid="grid-empty">Select {GRID_MIN} to {GRID_MAX} renders (or use All backends (latest)) to fill the grid.</div>;
  }
  const rows = [...gridMetricRows(renders), ...metricRows(renders).filter((r) => !GRID_KEYS.has(r.key))];
  const zoom = shared.view ? fromLinked(shared.view, 1) : null;
  const cols = gridColumns(renders.length);
  return (
    <div ref={rootRef} className={css["compare"]} data-testid="grid-view" data-columns={cols} data-panels={renders.length} data-linked-scale={zoom ? zoom.scale : ""}>
     <div className={css["withLegend"]}>
      <div className={css["main"]}>
      <div className={css["cols"]} style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}>
        {renders.map((r) => <GridPanel key={r.job} design={design} render={r} shared={shared} version={version} onData={onData} height={renders.length > 3 ? 300 : 380} />)}
      </div>
      <div className={css["tools"]}>
        <button type="button" onClick={fitAll} title="Fit every panel to the union of all the layouts">Fit all</button>
        <button type="button" onClick={() => onChange(INITIAL_GRID)}>Clear</button>
      </div>
      <div className={css["tableWrap"]}><table className={css["metrics"]} aria-label="grid metrics">
        <thead>
          <tr><th>Metric</th>{renders.map((r) => <th key={r.job}>{backendTitle(r.backend)}<Badges r={r} /></th>)}</tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.key} data-testid={`gridmetric-${r.key}`}>
              <td>{r.label}{r.unit ? ` (${r.unit})` : ""}</td>
              {r.values.map((v, i) => <td key={i} className={r.best === i ? css["best"] : ""}>{v ?? "-"}</td>)}
            </tr>
          ))}
        </tbody>
      </table></div>
      </div>
      <SharedLegend title="all panels" layers={layers} vis={shared.vis} onToggle={(k) => shared.setVis((v) => ({ ...v, [k]: !isVisible(v, k) }))} />
     </div>
    </div>
  );
}
