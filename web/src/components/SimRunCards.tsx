import { Trash2, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import type { Testbenches } from "../api/sim";
import type { ArtifactFile, Job } from "../api/types";
import { describeError } from "../lib/consoleLog";
import { metricTable } from "../lib/simMetrics";
import { runLabel, runSource } from "../lib/simSource";
import { meetsTarget } from "../lib/simTargets";
import { loadTestbenchKinds } from "../lib/tbKinds";
import { api } from "../store/settings";
import { SimResults } from "./SimResults";
import { initialStream, reduceEvent } from "../lib/jobEvents";
import { Badge, Bar, Empty, ui } from "./ui";
import css from "./SimSetup.module.css";

type Measures = Record<string, number | string>;
const measuresOf = (job: Job): Measures => ((job.result as { measures?: Measures } | null)?.measures ?? {});

/** The testbench a run was generated from: its class id and the targets its metrics are checked against (request key `testbench`). */
export function runTestbench(job: Pick<Job, "request">): { kind: string; targets: Record<string, string> } | null {
  const t = job.request["testbench"];
  if (!t || typeof t !== "object") return null;
  const o = t as { kind?: unknown; targets?: unknown };
  const targets = o.targets && typeof o.targets === "object" ? Object.fromEntries(Object.entries(o.targets as Record<string, unknown>).map(([k, v]) => [k, String(v)])) : {};
  return { kind: typeof o.kind === "string" ? o.kind : "", targets };
}

const when = (iso: string): string => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: "short", timeStyle: "medium" });
};

/** Waveforms of one run: fetched when the card is opened (the CSV links need the run's artifacts). */
function Plots({ job, design, others }: { job: Job; design: string; others: Job[] }) {
  const [artifacts, setArtifacts] = useState<ArtifactFile[] | null>(null);
  useEffect(() => {
    let alive = true;
    api.artifacts(job.id).then((a) => alive && setArtifacts(a), () => alive && setArtifacts([]));
    return () => { alive = false; };
  }, [job.id]);
  if (!artifacts) return <div className={ui["muted"]}>Loading the plots...</div>;
  return (
    <SimResults plotsOnly design={design} kind={runTestbench(job)?.kind ?? ""} result={job.result ?? {}} jobId={job.id} artifacts={artifacts} label={runLabel(job)}
      runs={others.filter((j) => j.state === "succeeded" && j.id !== job.id).map((j) => ({ id: j.id, label: runLabel(j) }))} />
  );
}

/** How far a run still going is: its progress bar and the step it reports (from the job's events). */
function RunProgress({ job }: { job: Job }) {
  const s = job.events.reduce(reduceEvent, initialStream);
  return (
    <div data-testid="run-progress" style={{ display: "flex", gap: "var(--sp-2)", alignItems: "center" }}>
      <Bar fraction={s.fraction} /><span className={ui["muted"]}>{s.message || (job.state === "queued" ? "waiting for a free slot..." : "running...")}</span>
    </div>
  );
}

/** One run: what was simulated and when, ok / failed, its metrics with units (and pass / fail against targets), plots on demand. */
function RunCard({ job, design, classes, selected, compare, onCompare, onRemove, others }: {
  job: Job; design: string; classes: Testbenches | null; selected: boolean; compare: boolean;
  onCompare: (on: boolean) => void; onRemove: () => void; others: Job[];
}) {
  const [open, setOpen] = useState(selected);
  const tb = runTestbench(job);
  const kind = classes?.kinds.find((k) => k.id === tb?.kind);
  const measures = measuresOf(job);
  const rows = metricTable([{ measures }]);
  const targets = tb?.targets ?? {};
  const checked = rows.map((r) => meetsTarget(measures[r.name], targets[r.name]));
  const given = checked.filter((c) => c !== null);
  const met = given.filter(Boolean).length;
  const hasTargets = Object.values(targets).some((t) => t.trim() !== "");
  const ok = job.state === "succeeded";
  const live = job.state === "queued" || job.state === "running";
  const messages = (job.result as { messages?: string[] } | null)?.messages ?? [];
  const hasPlots = ((job.result as { vectors?: unknown[] } | null)?.vectors?.length ?? 0) > 0;
  return (
    <article className={css["rcard"]} data-selected={selected} data-job={job.id} aria-label={`run ${job.id}`}>
      <div className={css["rhead"]}>
        <span className={css["rtitle"]}>{kind?.label ?? (tb?.kind ? tb.kind : "Custom setup")}</span>
        {live ? <Badge tone="info">{job.state}</Badge> : ok ? <Badge tone="ok">ok</Badge> : <Badge tone="err">{job.state === "cancelled" ? "cancelled" : "failed"}</Badge>}
        {ok && hasTargets && given.length > 0 && <Badge tone={met === given.length ? "ok" : "err"} title="Metrics that meet their target">{met}/{given.length} targets met</Badge>}
        <span className={css["rmeta"]}>{runSource(job)} · {job.backend} · {when(job.created_at)}</span>
        <span className={css["grow"]}>
          <label className={css["rmeta"]}><input type="checkbox" checked={compare} disabled={!ok} aria-label={`compare run ${job.id}`} onChange={(e) => onCompare(e.target.checked)} /> compare</label>
          {hasPlots && <button className="small" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "Hide plots" : "Plots"}</button>}
          <button className="small icon" aria-label={`remove run ${job.id}`} title="Delete this run" disabled={live} onClick={onRemove}><X size={13} /></button>
        </span>
      </div>
      {live && <RunProgress job={job} />}
      {!ok && !live && <div className={ui["error"]} role="alert">{job.error ?? (messages.length ? messages.join("\n") : "The run did not finish.")}</div>}
      {ok && rows.length > 0 && (
        <table aria-label="measures" className={css["rtable"]}>
          <thead><tr><th>Metric</th><th>Value</th>{hasTargets && <><th>Target</th><th /></>}</tr></thead>
          <tbody>{rows.map((r, i) => {
            const c = checked[i];
            return (
              <tr key={r.name}>
                <td title={r.name}>{r.label}</td>
                <td className={css["num"]} style={r.failed[0] ? { color: "var(--err)" } : undefined}>{r.values[0] || "-"}</td>
                {hasTargets && <>
                  <td className={css["num"]}>{targets[r.name] ?? ""}</td>
                  <td className={css["verdict"]}>{c === null ? "" : c ? <span className={css["pass"]}>✓ pass</span> : <span className={css["fail"]}>✗ fail</span>}</td>
                </>}
              </tr>
            );
          })}</tbody>
        </table>
      )}
      {ok && rows.length === 0 && <div className={ui["muted"]}>This run reports no metrics{hasPlots ? "; open the plots." : "."}</div>}
      {open && hasPlots && <Plots job={job} design={design} others={others} />}
    </article>
  );
}

/**
 * The results of a design's simulations as cards, newest first: each run one card (class, source, time, ok / failed, metrics with
 * pass / fail against its targets, plots on demand, remove), "Delete all", and a side-by-side table of two runs ticked "compare"
 * (each card's plots can also be overlaid on another run).
 */
export function SimRunCards({ design, jobs, selectedId, onChanged }: {
  design: string;
  /** The finished and running `sim.run` jobs of the design, newest first. */
  jobs: Job[];
  /** The run the page is showing (its plots start open). */
  selectedId?: string | null;
  /** A run was deleted: reload the lists. */
  onChanged?: () => void;
}) {
  const [classes, setClasses] = useState<Testbenches | null>(null);
  const [picked, setPicked] = useState<string[]>([]);
  const [err, setErr] = useState("");
  const [confirmAll, setConfirmAll] = useState(false);
  useEffect(() => {
    let alive = true;
    loadTestbenchKinds().then((m) => alive && setClasses(m), () => undefined);
    return () => { alive = false; };
  }, []);
  const ids = useMemo(() => new Set(jobs.map((j) => j.id)), [jobs]);
  const chosen = picked.filter((id) => ids.has(id)).slice(-2);
  const [a, b] = chosen.map((id) => jobs.find((j) => j.id === id) as Job);

  const remove = async (id: string) => {
    setErr("");
    try { await api.deleteJob(id); setPicked((p) => p.filter((x) => x !== id)); onChanged?.(); } catch (e) { setErr(describeError(e)); }
  };
  const removeAll = async () => {
    setErr(""); setConfirmAll(false);
    try {
      const done = jobs.filter((j) => j.state !== "queued" && j.state !== "running").map((j) => j.id);
      const r = await api.clearJobs({ ids: done });
      if (r.skipped.length) setErr(`Kept ${r.skipped.length} run${r.skipped.length === 1 ? "" : "s"}: ${r.skipped[0]!.reason}`);
      setPicked([]); onChanged?.();
    } catch (e) { setErr(describeError(e)); }
  };

  if (jobs.length === 0) return <Empty>No simulation yet. Set up the testbench and press Run stage.</Empty>;
  const compared = a && b ? metricTable([{ measures: measuresOf(a) }, { measures: measuresOf(b) }]) : [];
  return (
    <div className={css["cards"]} data-testid="sim-cards">
      <div className={css["cardsBar"]}>
        <span>{jobs.length} run{jobs.length === 1 ? "" : "s"}, newest first. Tick two to compare them side by side.</span>
        <span className={css["grow"]}>
          {confirmAll ? <>
            <span>Delete {jobs.filter((j) => j.state !== "running" && j.state !== "queued").length} runs?</span>
            <button className="small danger" onClick={() => void removeAll()}>Yes, delete</button>
            <button className="small" onClick={() => setConfirmAll(false)}>Cancel</button>
          </> : <button className="small danger" onClick={() => setConfirmAll(true)} title="Delete every finished simulation run of this design"><Trash2 size={13} /> Delete all</button>}
        </span>
      </div>
      {err && <div className={ui["error"]} role="alert">{err}</div>}
      {a && b && (
        <article className={css["rcard"]} aria-label="comparison">
          <div className={css["rhead"]}><span className={css["rtitle"]}>Comparison</span><span className={css["rmeta"]}>{a.id} against {b.id}</span></div>
          <table aria-label="comparison table" className={css["rtable"]}>
            <thead><tr><th>Metric</th><th title={runLabel(a)}>{a.id} ({runSource(a)})</th><th title={runLabel(b)}>{b.id} ({runSource(b)})</th><th>Change</th></tr></thead>
            <tbody>{compared.map((r) => (
              <tr key={r.name}><td title={r.name}>{r.label}</td><td className={css["num"]}>{r.values[0] || "-"}</td><td className={css["num"]}>{r.values[1] || "-"}</td><td className={css["num"]}>{r.delta || "-"}</td></tr>
            ))}</tbody>
          </table>
        </article>
      )}
      {jobs.map((j) => (
        <RunCard key={j.id} job={j} design={design} classes={classes} selected={j.id === selectedId} compare={chosen.includes(j.id)}
          onCompare={(on) => setPicked((p) => (on ? [...p.filter((x) => x !== j.id), j.id] : p.filter((x) => x !== j.id)))}
          onRemove={() => void remove(j.id)} others={jobs} />
      ))}
    </div>
  );
}
