import { backendTitle } from "../lib/backendTitle";
import { useState } from "react";
import { api } from "../store/settings";
import type { StageStatus } from "../api/types";
import { STAGE_ORDER } from "../lib/stages";
import { Modal } from "./Modal";
import { ErrorBox } from "./ui";
import css from "./FlowDialog.module.css";

export const DEFAULT_FLOW = ["cell", "placing", "routing", "verification"];

/** Stage entries in flow order. Entries are "stage" or "stage:action". */
export function flowEntries(checked: Record<string, boolean>, actions: Record<string, string>, stages: StageStatus[]): string[] {
  return STAGE_ORDER.filter((id) => checked[id]).map((id) => {
    const def = stages.find((s) => s.id === id)?.default_action;
    return actions[id] && actions[id] !== def ? `${id}:${actions[id]}` : id;
  });
}

/**
 * Whether the stage's backend choice is only known when the flow reaches it: an earlier stage of the flow writes
 * what this one reads (the layout), so the availability the server computed on the current design says nothing yet.
 */
export function decidedLater(id: string, checked: Record<string, boolean>, actions: Record<string, string>, stages: StageStatus[]): boolean {
  const pick = (sid: string) => { const st = stages.find((s) => s.id === sid); return st?.actions.find((a) => a.id === (actions[sid] ?? st.default_action)); };
  const reads = pick(id)?.reads ?? [];
  const at = (STAGE_ORDER as readonly string[]).indexOf(id);
  return STAGE_ORDER.slice(0, Math.max(at, 0)).some((sid) => checked[sid] && (pick(sid)?.writes ?? []).some((w) => reads.includes(w)));
}

export function FlowDialog({ design, stages, initial = DEFAULT_FLOW, backends: initBackends = {}, params = {}, onClose, onStarted }: {
  design: string; stages: StageStatus[]; initial?: string[]; backends?: Record<string, string>;
  params?: Record<string, Record<string, unknown>>;
  onClose: () => void; onStarted: (jobId: string) => void;
}) {
  const actions: Record<string, string> = {};
  const startChecked: Record<string, boolean> = {};
  for (const e of initial) {
    const [id = "", act] = e.split(":");
    startChecked[id] = true;
    if (act) actions[id] = act;
  }
  const [checked, setChecked] = useState(startChecked);
  const [backends, setBackends] = useState<Record<string, string>>(initBackends);
  const [err, setErr] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const entries = flowEntries(checked, actions, stages);

  const start = async () => {
    setBusy(true); setErr(null);
    const sel = Object.fromEntries(Object.entries(backends).filter(([id, b]) => b && checked[id]));
    const prm = Object.fromEntries(Object.entries(params).filter(([id, p]) => checked[id] && Object.keys(p).length));
    try {
      const job = await api.runFlow(design, { stages: entries, backends: sel, ...(Object.keys(prm).length ? { params: prm } : {}) });
      onStarted(job.id);
      onClose();
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };

  return (
    <Modal title="Run flow" onClose={onClose} footer={
      <>
        <button onClick={onClose}>Cancel</button>
        <button className="primary" disabled={busy || entries.length === 0} onClick={() => void start()}>Run {entries.length} stage{entries.length === 1 ? "" : "s"}</button>
      </>
    }>
      <p className={css["hint"]}>Stages run in order; the flow stops at the first failure.</p>
      <ol className={css["list"]}>
        {STAGE_ORDER.map((id, i) => {
          const st = stages.find((s) => s.id === id);
          const act = st?.actions.find((a) => a.id === (actions[id] ?? st.default_action));
          const ok = (act?.backends ?? []).filter((b) => b.ok);
          const later = Boolean(checked[id]) && ok.length === 0 && decidedLater(id, checked, actions, stages);
          return (
            <li key={id} className={css["item"]}>
              <label className={css["check"]}>
                <input type="checkbox" checked={Boolean(checked[id])} onChange={(e) => setChecked({ ...checked, [id]: e.target.checked })} />
                <span className={css["n"]}>{i + 1}</span>{st?.label ?? id}
                {actions[id] ? <span className={css["act"]}>:{actions[id]}</span> : null}
              </label>
              <select aria-label={`backend for ${id}`} value={backends[id] ?? ""} disabled={!checked[id]}
                onChange={(e) => setBackends({ ...backends, [id]: e.target.value })}>
                <option value="">auto{act?.default_backend ? ` (${act.default_backend})` : ""}</option>
                {(act?.backends ?? []).map((b) => (
                  <option key={b.backend} value={b.backend} disabled={!b.ok && !later} title={b.reason}>{backendTitle(b.backend)}{b.ok || later ? "" : " (unavailable)"}</option>
                ))}
              </select>
              {later && act?.op && <small className={css["hint"]}>decided when the flow reaches it</small>}
              {checked[id] && ok.length === 0 && !later && act?.op && <small className={css["warn"]}>no usable backend</small>}
            </li>
          );
        })}
      </ol>
      <ErrorBox error={err} />
    </Modal>
  );
}
