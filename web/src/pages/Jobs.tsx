import { backendTitle } from "../lib/backendTitle";
import { useEffect, useRef, useState } from "react";
import { Trash2 } from "lucide-react";
import { api } from "../store/settings";
import { usePoll } from "../lib/usePoll";
import { navigate } from "../lib/route";
import { formatSize } from "../lib/format";
import { jobDuration, jobStage, timeAgo } from "../lib/jobs";
import { ClearJobsDialog, DeleteJobsDialog } from "../components/ClearJobsDialog";
import { ErrorBox, PageHeader, Section, StateChip, TableWrap, ui } from "../components/ui";
import type { Job } from "../api/types";

/** Table of jobs (newest first); the same columns as a stage page's History plus the design. */
export function JobsPage() {
  const [nonce, setNonce] = useState(0);
  const { data, error } = usePoll(() => api.jobs(), 2000, true, nonce);
  const { data: inUse } = usePoll(() => api.jobsInUse(), 5000, true, nonce);
  const [clearing, setClearing] = useState(false);
  const [deleting, setDeleting] = useState<string[] | null>(null);
  const [checked, setChecked] = useState<Set<string>>(() => new Set());
  const [err, setErr] = useState<unknown>(null);
  const jobs = [...(data ?? [])].sort((a, b) => b.created_at.localeCompare(a.created_at));
  const running = jobs.filter((j) => j.state === "running" || j.state === "queued").length;
  const refresh = () => setNonce((n) => n + 1);
  const del = async (job: Job) => {
    if (!window.confirm(`Delete job ${job.id}? This removes its run directory.`)) return;
    setErr(null);
    try { await api.deleteJob(job.id); refresh(); } catch (e) { setErr(e); }
  };

  // The selection survives the polling refresh; ids that left the list (deleted elsewhere) are dropped.
  const ids = data ? jobs.map((j) => j.id).join("\n") : null;
  useEffect(() => {
    if (ids === null) return;
    const live = new Set(ids.split("\n"));
    setChecked((prev) => {
      const next = new Set([...prev].filter((id) => live.has(id)));
      return next.size === prev.size ? prev : next;
    });
  }, [ids]);
  const size = useSelectionSize(checked);
  const selected = jobs.filter((j) => checked.has(j.id)).map((j) => j.id);
  const n = selected.length;

  return (
    <div>
      <PageHeader title="Jobs"
        meta={data && <span>{jobs.length} job{jobs.length === 1 ? "" : "s"}{running ? `, ${running} running` : ""}</span>}
        actions={<button disabled={!data || jobs.length === 0} onClick={() => setClearing(true)} title="Delete finished jobs and their run directories"><Trash2 size={14} /> Clear...</button>} />
      <ErrorBox error={error} />
      <ErrorBox error={err} />
      <Section title="All jobs">
        {n > 0 && (
          <div className={ui["selBar"]} role="group" aria-label="selection" data-testid="selection-bar">
            <span><b>{n}</b> selected{size !== null && <span className={ui["muted"]}> ({formatSize(size)})</span>}</span>
            <button className="danger" onClick={() => setDeleting(selected)}><Trash2 size={13} /> Delete selected</button>
            <button className="ghost" onClick={() => setChecked(new Set())}>Clear selection</button>
          </div>
        )}
        <JobTable jobs={jobs} showDesign empty={data ? "No jobs yet." : "Loading..."} inUse={inUse ?? {}} onDelete={(j) => void del(j)}
          checked={checked} onCheck={setChecked} />
      </Section>
      {clearing && <ClearJobsDialog onClose={() => { setClearing(false); refresh(); }} onDone={refresh} />}
      {deleting && (
        <DeleteJobsDialog ids={deleting} onClose={() => { setDeleting(null); refresh(); }}
          onDone={() => { setChecked(new Set()); refresh(); }} />
      )}
    </div>
  );
}

/** The size of the selected jobs' run directories (a debounced dry run), or null while unknown. */
function useSelectionSize(checked: Set<string>): number | null {
  const [size, setSize] = useState<number | null>(null);
  const key = [...checked].sort().join("\n");
  useEffect(() => {
    setSize(null);
    if (!key) return;
    let alive = true;
    const t = setTimeout(() => {
      api.clearJobs({ ids: key.split("\n"), dry_run: true }).then((r) => { if (alive) setSize(r.bytes); }, () => undefined);
    }, 300);
    return () => { alive = false; clearTimeout(t); };
  }, [key]);
  return size;
}

/** Why a row's delete button is disabled: the job still runs, or a design still uses it. */
export function deleteBlock(job: Job, inUse?: Record<string, string>): string | null {
  if (job.state === "running" || job.state === "queued") return `still ${job.state}`;
  return inUse?.[job.id] ?? null;
}

/** Header checkbox of the selection column: all / none of the selectable rows, indeterminate in between. */
function SelectAll({ total, selected, onChange }: { total: number; selected: number; onChange: (all: boolean) => void }) {
  const ref = useRef<HTMLInputElement>(null);
  const all = total > 0 && selected === total;
  const some = selected > 0 && !all;
  useEffect(() => { if (ref.current) ref.current.indeterminate = some; }, [some]);
  return (
    <input ref={ref} type="checkbox" aria-label="Select all jobs" checked={all} disabled={total === 0}
      title={total === 0 ? "No job can be deleted" : all ? "Select none" : "Select all deletable jobs"}
      onChange={() => onChange(!all)} onClick={(e) => e.stopPropagation()} />
  );
}

/**
 * Job rows: id, (design), stage/action or op, backend, state, started, run time. Click opens the job (or calls
 * onSelect). With `onDelete` every row ends in a delete button, disabled (with the reason as tooltip) while the
 * job runs or a design uses it (`inUse`). With `checked`/`onCheck` every row starts with a checkbox (disabled with
 * the same reason), the header one selects all deletable rows or none, and shift-click selects a range.
 */
export function JobTable({ jobs, showDesign, empty, selected, onSelect, label = "jobs", inUse, onDelete, checked, onCheck }: {
  jobs: Job[]; showDesign?: boolean; empty: string; selected?: string | null; onSelect?: (id: string) => void; label?: string;
  inUse?: Record<string, string>; onDelete?: (job: Job) => void; checked?: Set<string>; onCheck?: (next: Set<string>) => void;
}) {
  const open = (id: string) => (onSelect ? onSelect(id) : navigate(`jobs/${id}`));
  const pick = Boolean(checked && onCheck);
  const cols = 6 + (showDesign ? 1 : 0) + (onDelete ? 1 : 0) + (pick ? 1 : 0);
  const anchor = useRef<number | null>(null);
  const blockOf = (j: Job) => (onDelete || pick ? deleteBlock(j, inUse) : null);
  const selectable = pick ? jobs.filter((j) => blockOf(j) === null) : [];
  const nSelected = selectable.filter((j) => checked!.has(j.id)).length;

  const toggle = (i: number, on: boolean, shift: boolean) => {
    const next = new Set(checked);
    const from = shift && anchor.current !== null ? anchor.current : i;
    const [lo, hi] = from < i ? [from, i] : [i, from];
    for (let k = lo; k <= hi; k++) {
      const j = jobs[k]!;
      if (blockOf(j) !== null) continue;
      if (on) next.add(j.id); else next.delete(j.id);
    }
    anchor.current = i;
    onCheck!(next);
  };
  const selectAll = (all: boolean) => {
    const next = new Set(checked);
    for (const j of selectable) { if (all) next.add(j.id); else next.delete(j.id); }
    onCheck!(next);
  };

  return (
    <TableWrap>
      <table aria-label={label}>
        <thead>
          <tr>
            {pick && <th className={ui["pickCol"]}><SelectAll total={selectable.length} selected={nSelected} onChange={selectAll} /></th>}
            <th>Job</th>{showDesign && <th>Design</th>}<th>What</th><th className={ui["hideSm"]}>Backend</th><th>State</th>
            <th className={ui["hideSm"]}>Started</th><th className={`${ui["hideSm"]} ${ui["num"]}`}>Run time</th>
            {onDelete && <th aria-label="Delete" />}
          </tr>
        </thead>
        <tbody>
          {jobs.map((j, i) => {
            const st = jobStage(j);
            const block = blockOf(j);
            const isChecked = pick && checked!.has(j.id);
            return (
              <tr key={j.id} className={`${ui["clickRow"]} ${selected === j.id || isChecked ? ui["selRow"] : ""}`} onClick={() => open(j.id)} aria-selected={selected === j.id || isChecked || undefined}>
                {pick && (
                  <td className={ui["pickCol"]} onClick={(e) => e.stopPropagation()}>
                    <input type="checkbox" aria-label={`Select job ${j.id}`} checked={isChecked} disabled={block !== null}
                      title={block ? `Cannot delete: ${block}` : undefined}
                      onChange={(e) => toggle(i, e.target.checked, (e.nativeEvent as MouseEvent).shiftKey === true)} />
                  </td>
                )}
                <td className={`${ui["mono"]} ${ui["jobId"]}`}><a href={`#/jobs/${j.id}`} onClick={(e) => { if (onSelect) { e.preventDefault(); onSelect(j.id); } else e.stopPropagation(); }}>{j.id}</a></td>
                {showDesign && <td>{st?.design ?? <span className={ui["muted"]}>-</span>}</td>}
                <td>{st ? <>{st.stage}{st.action ? <span className={ui["muted"]}>:{st.action}</span> : null}</> : <span className={ui["mono"]}>{j.op}</span>}</td>
                <td className={ui["hideSm"]}>{backendTitle(j.backend)}</td>
                <td><StateChip state={j.state} /></td>
                <td className={`${ui["hideSm"]} ${ui["muted"]}`} title={new Date(j.created_at).toLocaleString()}>{timeAgo(j.started_at ?? j.created_at)}</td>
                <td className={`${ui["hideSm"]} ${ui["num"]}`}>{jobDuration(j)}</td>
                {onDelete && (
                  <td className={ui["num"]}>
                    <button className="danger icon" aria-label={`Delete job ${j.id}`} disabled={block !== null}
                      title={block ? `Cannot delete: ${block}` : "Delete this job and its run directory"}
                      onClick={(e) => { e.stopPropagation(); onDelete(j); }}><Trash2 size={13} /></button>
                  </td>
                )}
              </tr>
            );
          })}
          {jobs.length === 0 && <tr><td colSpan={cols} className={ui["muted"]}>{empty}</td></tr>}
        </tbody>
      </table>
    </TableWrap>
  );
}
