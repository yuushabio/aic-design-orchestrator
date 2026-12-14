import { useState } from "react";
import type { CleanupReport } from "../api/types";
import { api } from "../store/settings";
import { formatSize } from "../lib/format";
import { Modal } from "./Modal";
import { CheckField, ErrorBox, ui } from "./ui";

/**
 * Confirm deleting a design. Its jobs would be orphans, so "also delete its jobs" is on by default; jobs another
 * design still uses are kept either way. Reports what went and calls `onDeleted`.
 */
export function DeleteDesignDialog({ name, onClose, onDeleted }: {
  name: string; onClose: () => void; onDeleted: (jobs: CleanupReport | null) => void;
}) {
  const [jobs, setJobs] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [done, setDone] = useState<CleanupReport | null | undefined>(undefined);

  const del = async () => {
    setBusy(true); setErr(null);
    try {
      const r = await api.deleteDesign(name, { jobs });
      const report = r.jobs ?? null;
      setDone(report);
      onDeleted(report);
      if (!report || report.skipped.length === 0) onClose();
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };

  return (
    <Modal title={`Delete design ${name}`} onClose={onClose} footer={done !== undefined ? (
      <button className="primary" onClick={onClose}>Done</button>
    ) : (
      <>
        <button onClick={onClose}>Cancel</button>
        <button className="danger" disabled={busy} onClick={() => void del()} data-testid="delete-design-confirm">Delete</button>
      </>
    )}>
      {done === undefined ? (
        <>
          <p>This removes the design, its netlist and files. This cannot be undone.</p>
          <CheckField id="dd-jobs" label="Also delete its jobs and their run directories" checked={jobs} onChange={setJobs}
            help="Without the design its jobs are orphans. Jobs another design still uses are kept." />
          <ErrorBox error={err} />
        </>
      ) : (
        <div role="status">
          <p>Deleted design <b>{name}</b>{done ? <>, {done.deleted.length} job{done.deleted.length === 1 ? "" : "s"} ({formatSize(done.bytes)})</> : null}.</p>
          {done && done.skipped.length > 0 && (
            <>
              <p className={ui["muted"]}>{done.skipped.length} job{done.skipped.length === 1 ? "" : "s"} kept because another design uses them:</p>
              <ul className={ui["muted"]} style={{ margin: 0, paddingLeft: "1.2em" }}>
                {done.skipped.slice(0, 8).map((s) => <li key={s.id}><span className={ui["mono"]}>{s.id}</span>: {s.reason}</li>)}
              </ul>
            </>
          )}
        </div>
      )}
    </Modal>
  );
}
