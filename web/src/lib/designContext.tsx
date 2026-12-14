import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { api } from "../store/settings";
import type { Design, JobState, StageStatus } from "../api/types";
import { ACTIVITY_FAST_MS, ACTIVITY_IDLE_MS, concerns, DONE_DELAYS, diffActivity, isLive } from "./jobWatch";

export type DesignCtx = {
  name: string | null;
  design: Design | null;
  stages: StageStatus[] | null;
  error: unknown;
  /** Re-fetch the design and stage statuses now (e.g. after a job event). */
  refresh: () => void;
  /** Id of the flow (parent) job started from this UI, shown in the banner. */
  flowJob: string | null;
  setFlowJob: (id: string | null) => void;
  /** Bumped when the design list changes (create/delete). */
  designsVersion: number;
  bumpDesigns: () => void;
  /** Bumped when a job of this design appeared or changed state (see lib/jobWatch.ts); re-read job lists on it. */
  jobsRev?: number;
  /** Bumped when a job of this design reached a final state, and again after the delays for its late files; re-read what jobs wrote on it. */
  doneRev?: number;
};

export const DesignContext = createContext<DesignCtx | null>(null);

/** The job-event counters of the nearest design provider (0 and 0 without one, e.g. a test that renders a panel alone). */
export function useJobRevs(): { jobsRev: number; doneRev: number } {
  const c = useContext(DesignContext);
  return { jobsRev: c?.jobsRev ?? 0, doneRev: c?.doneRev ?? 0 };
}

export function useDesignCtx(): DesignCtx {
  const c = useContext(DesignContext);
  if (!c) throw new Error("useDesignCtx outside DesignProvider");
  return c;
}

export function DesignProvider({ name, children }: { name: string | null; children: ReactNode }) {
  const [design, setDesign] = useState<Design | null>(null);
  const [stages, setStages] = useState<StageStatus[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [flowJob, setFlowJob] = useState<string | null>(null);
  const [designsVersion, setVersion] = useState(0);
  const [nonce, setNonce] = useState(0);
  const anyRunning = useRef(false);
  const [jobsRev, setJobsRev] = useState(0);
  const [doneRev, setDoneRev] = useState(0);
  const poke = useRef<() => void>(() => undefined);

  useEffect(() => {
    setDesign(null); setStages(null); setError(null); setFlowJob(null);
  }, [name]);

  useEffect(() => {
    if (!name) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      try {
        const [d, s] = await Promise.all([api.design(name), api.designStages(name)]);
        if (!alive) return;
        setDesign(d); setStages(s); setError(null);
        anyRunning.current = s.some((x) => x.state?.status === "running");
      } catch (e) {
        if (alive) setError(e);
      }
      if (alive) timer = setTimeout(() => void tick(), anyRunning.current ? 1000 : 3000);
    };
    void tick();
    return () => { alive = false; clearTimeout(timer); };
  }, [name, nonce]);

  // the shared job events: a slim poll of all jobs, diffed. A final state re-reads the design (stages, layout, outputs)
  // now and after the delays, and bumps the counters every panel re-reads on.
  useEffect(() => {
    if (!name) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const late: ReturnType<typeof setTimeout>[] = [];
    let prev: Map<string, JobState> | null = null;
    let busy = false;
    const tick = async () => {
      if (busy) return;
      busy = true;
      let live = false;
      try {
        const rows = await api.jobsActivity();
        if (!alive) return;
        const diff = diffActivity(prev, rows);
        prev = new Map(rows.map((r) => [r.id, r.state]));
        live = rows.some((r) => isLive(r) && concerns(r, name));
        if (diff.changed.some((r) => concerns(r, name))) { setJobsRev((n) => n + 1); setNonce((n) => n + 1); }
        if (diff.finished.some((r) => concerns(r, name))) {
          setDoneRev((n) => n + 1);
          for (const ms of DONE_DELAYS) late.push(setTimeout(() => { if (alive) { setDoneRev((n) => n + 1); setNonce((n) => n + 1); } }, ms));
        }
      } catch { /* an old server or a blip: the design poll still runs */ }
      busy = false;
      if (alive) timer = setTimeout(() => void tick(), live ? ACTIVITY_FAST_MS : ACTIVITY_IDLE_MS);
    };
    poke.current = () => { clearTimeout(timer); void tick(); };
    void tick();
    return () => { alive = false; poke.current = () => undefined; clearTimeout(timer); late.forEach(clearTimeout); };
  }, [name]);

  // `refresh` re-reads at once and also asks the job watch to look now (a run was just submitted)
  const refresh = useCallback(() => { setNonce((n) => n + 1); poke.current(); }, []);
  const bumpDesigns = useCallback(() => setVersion((v) => v + 1), []);
  return (
    <DesignContext.Provider value={{ name, design, stages, error, refresh, flowJob, setFlowJob, designsVersion, bumpDesigns, jobsRev, doneRev }}>
      {children}
    </DesignContext.Provider>
  );
}
