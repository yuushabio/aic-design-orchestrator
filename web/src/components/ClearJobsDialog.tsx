import { useEffect, useState } from "react";
import type { CleanupReport, ClearJobsBody } from "../api/types";
import { api } from "../store/settings";
import { formatSize } from "../lib/format";
import { STAGE_LABELS } from "../lib/stages";
import { Modal } from "./Modal";
import mcss from "./Modal.module.css";
import { CheckField, ErrorBox, Notice, ui } from "./ui";

export type ClearScope = "failed" | "all";

/** The clear request the dialog's choices stand for. */
export function clearBody(o: { scope: ClearScope; olderDays: number | null; design?: string | null; stage?: string | null; now?: number }): ClearJobsBody {
  const body: ClearJobsBody = {};
  if (o.scope === "failed") body.states = ["failed", "cancelled"];
  if (o.olderDays !== null && Number.isFinite(o.olderDays) && o.olderDays >= 0) {
    body.older_than = new Date((o.now ?? Date.now()) - o.olderDays * 86400_000).toISOString();
  }
  if (o.design) body.design = o.design;
  if (o.design && o.stage) body.stage = o.stage;
  return body;
}

const SHOWN_SKIPS = 8;

/**
 * What a clear would do (the dry run) or did (the result): the count and size, and the jobs kept with their
 * reasons. `nothing` is the message when the dry run selects no job.
 */
export function ClearReport({ preview, result, err, nothing = "Nothing to delete with these filters." }: {
  preview: CleanupReport | null; result: CleanupReport | null; err: unknown; nothing?: string;
}) {
  const shown = result ?? preview;
  const n = preview?.deleted.length ?? 0;
  const skipped = shown?.skipped ?? [];
  return (
    <>
      <ErrorBox error={err} />
      {!shown && !err && <p className={ui["muted"]} data-testid="clear-preview">Checking...</p>}
      {shown && (
        <div data-testid="clear-preview">
          <Notice tone={result ? "ok" : n > 0 ? "warn" : "info"} role="status">
            {result
              ? <>Deleted <b>{result.deleted.length}</b> job{result.deleted.length === 1 ? "" : "s"}, freed {formatSize(result.bytes)}.</>
              : n > 0
                ? <><b>{n}</b> job{n === 1 ? "" : "s"} ({formatSize(shown.bytes)}) will be deleted with their run directories. This cannot be undone.</>
                : <>{nothing}</>}
            {skipped.length > 0 && <> <b>{skipped.length}</b> kept because still in use.</>}
          </Notice>
          {skipped.length > 0 && (
            <ul className={ui["muted"]} aria-label="kept jobs" style={{ margin: "var(--sp-2) 0 0", paddingLeft: "1.2em" }}>
              {skipped.slice(0, SHOWN_SKIPS).map((s) => <li key={s.id}><span className={ui["mono"]}>{s.id}</span>: {s.reason}</li>)}
              {skipped.length > SHOWN_SKIPS && <li>and {skipped.length - SHOWN_SKIPS} more</li>}
            </ul>
          )}
        </div>
      )}
    </>
  );
}

/** Dry-run `body` while it changes (until there is a result), then run it for real on `run()`. */
function useClear(body: ClearJobsBody, onDone?: (report: CleanupReport) => void) {
  const [preview, setPreview] = useState<CleanupReport | null>(null);
  const [result, setResult] = useState<CleanupReport | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const key = JSON.stringify(body);

  useEffect(() => {
    if (result) return;
    let alive = true;
    setPreview(null); setErr(null);
    api.clearJobs({ ...(JSON.parse(key) as ClearJobsBody), dry_run: true })
      .then((r) => { if (alive) setPreview(r); }, (e) => { if (alive) setErr(e); });
    return () => { alive = false; };
  }, [key, result]);

  const run = async () => {
    setBusy(true); setErr(null);
    try {
      const r = await api.clearJobs(JSON.parse(key) as ClearJobsBody);
      setResult(r);
      onDone?.(r);
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };
  return { preview, result, busy, err, run };
}

/** The dialog's buttons: Cancel + "Delete N jobs" until there is a result, then Done. */
function ClearFooter({ n, busy, ready, result, onClose, onRun }: {
  n: number; busy: boolean; ready: boolean; result: CleanupReport | null; onClose: () => void; onRun: () => void;
}) {
  if (result) return <button className="primary" onClick={onClose}>Done</button>;
  return (
    <>
      <button onClick={onClose}>Cancel</button>
      <button className="danger" disabled={busy || !ready || n === 0} onClick={onRun} data-testid="clear-confirm">
        Delete {n} job{n === 1 ? "" : "s"}
      </button>
    </>
  );
}

/**
 * Delete finished jobs: pick the filters, see what would go (a dry run: count, size, and the jobs kept
 * because a design still uses them, with the reason), then confirm. With `design` the dialog offers
 * "only this design"; with `design` and `stage` it is that stage's "Clear history" and the scope is fixed.
 */
export function ClearJobsDialog({ design, stage, onClose, onDone }: {
  design?: string | null; stage?: string | null; onClose: () => void; onDone?: (report: CleanupReport) => void;
}) {
  const fixed = Boolean(design && stage);
  const [scope, setScope] = useState<ClearScope>(fixed ? "all" : "failed");
  const [olderOn, setOlderOn] = useState(false);
  const [days, setDays] = useState(7);
  const [thisDesign, setThisDesign] = useState(Boolean(design));

  const body = clearBody({ scope, olderDays: olderOn ? days : null, design: fixed || thisDesign ? design : null, stage: fixed ? stage : null });
  const { preview, result, busy, err, run } = useClear(body, onDone);

  const title = fixed ? `Clear ${STAGE_LABELS[stage ?? ""] ?? stage} history` : "Clear jobs";
  const n = preview?.deleted.length ?? 0;

  return (
    <Modal title={title} onClose={onClose}
      footer={<ClearFooter n={n} busy={busy} ready={preview !== null} result={result} onClose={onClose} onRun={() => void run()} />}>
      {!result && (
        <form className={mcss["form"]} onSubmit={(e) => e.preventDefault()} aria-label="clear filters">
          {fixed ? (
            <p className={ui["muted"]}>Finished runs of {STAGE_LABELS[stage ?? ""] ?? stage} for design <b>{design}</b>, except the ones the design still uses.</p>
          ) : (
            <fieldset className={ui["fields"]} style={{ border: 0, padding: 0, margin: 0 }}>
              <legend className={ui["muted"]}>Which jobs</legend>
              <label className={ui["check"]}><input type="radio" name="clear-scope" checked={scope === "failed"} onChange={() => setScope("failed")} /> <span>Failed and cancelled only</span></label>
              <label className={ui["check"]}><input type="radio" name="clear-scope" checked={scope === "all"} onChange={() => setScope("all")} /> <span>All finished (succeeded too)</span></label>
            </fieldset>
          )}
          <div className={ui["fieldInline"]}>
            <label className={ui["check"]} htmlFor="clear-older"><input id="clear-older" type="checkbox" checked={olderOn} onChange={(e) => setOlderOn(e.target.checked)} /> <span>Older than</span></label>
            <input type="number" min={0} step={1} value={days} disabled={!olderOn} aria-label="days" style={{ width: "5em" }}
              onChange={(e) => setDays(Math.max(0, Math.floor(Number(e.target.value) || 0)))} />
            <span className={ui["muted"]}>days</span>
          </div>
          {design && !fixed && (
            <CheckField id="clear-design" label={<>Only this design (<b>{design}</b>)</>} checked={thisDesign} onChange={setThisDesign} />
          )}
        </form>
      )}
      <ClearReport preview={preview} result={result} err={err} />
    </Modal>
  );
}

/**
 * Delete the selected jobs (`ids`): a dry run first shows what will go and what is kept with the reason (the
 * state may have changed since they were ticked: a job may have been started again or taken into use), then
 * confirm and see the result.
 */
export function DeleteJobsDialog({ ids, onClose, onDone }: { ids: string[]; onClose: () => void; onDone?: (report: CleanupReport) => void }) {
  const { preview, result, busy, err, run } = useClear({ ids }, onDone);
  const n = preview?.deleted.length ?? 0;
  return (
    <Modal title={`Delete ${ids.length} selected job${ids.length === 1 ? "" : "s"}`} onClose={onClose}
      footer={<ClearFooter n={n} busy={busy} ready={preview !== null} result={result} onClose={onClose} onRun={() => void run()} />}>
      {!result && <p className={ui["muted"]}>The selected jobs and their run directories. Jobs that started again or that a design has taken into use since are kept.</p>}
      <ClearReport preview={preview} result={result} err={err} nothing="None of the selected jobs can be deleted." />
    </Modal>
  );
}
