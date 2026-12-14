import { useEffect, useRef, useState } from "react";
import { api } from "../store/settings";
import type { Job } from "../api/types";
import { TERMINAL_STATES } from "../api/types";

/** Fetch a job and keep it fresh (1 s) until it reaches a terminal state. `onDone` fires once. */
export function useJob(id: string | null, onDone?: (j: Job) => void): { job: Job | null; error: unknown } {
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<unknown>(null);
  const cb = useRef(onDone);
  cb.current = onDone;
  useEffect(() => {
    setJob(null); setError(null);
    if (!id) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      let terminal = false;
      try {
        const j = await api.job(id);
        if (!alive) return;
        setJob(j); setError(null);
        terminal = TERMINAL_STATES.includes(j.state);
        if (terminal) cb.current?.(j);
      } catch (e) { if (alive) setError(e); }
      if (alive && !terminal) timer = setTimeout(() => void tick(), 1000);
    };
    void tick();
    return () => { alive = false; clearTimeout(timer); };
  }, [id]);
  return { job, error };
}

export type FlowChild = { job: string; stage: string; action?: string; role?: string };

/** `child` events of a flow parent job, deduplicated by job id. */
export function flowChildren(job: Job | null): FlowChild[] {
  const out = new Map<string, FlowChild>();
  for (const ev of job?.events ?? []) {
    if (ev.kind !== "child") continue;
    const d = ev.data as Partial<FlowChild>;
    if (d.job) out.set(d.job, { job: d.job, stage: String(d.stage ?? ""), action: d.action, role: d.role });
  }
  return [...out.values()];
}
