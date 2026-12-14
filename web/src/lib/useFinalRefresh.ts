import { useEffect, useRef } from "react";

/** Waits (ms) after a job reached a final state before the extra reads of what it wrote at its very end. */
export const FINAL_REFRESH_DELAYS = [700, 2000];

/**
 * Run `refresh` when the job reaches a final state: the one shared way for the views of what a job produces (output
 * files, renders, markers...) to pick up the last files. The server flips the state, and updates the design, before the
 * job's artifacts are all on disk, so a read made at the flip can miss the last ones and nothing changes afterwards.
 * `refresh` runs at the flip and again after each of `delays`; a cancelled timer (new job, unmount) never runs.
 * It is not called while the job runs or when there is none.
 */
export function useFinalRefresh(jobId: string | null, final: boolean, refresh: () => void, delays: number[] = FINAL_REFRESH_DELAYS): void {
  const cb = useRef(refresh);
  cb.current = refresh;
  useEffect(() => {
    if (!jobId || !final) return;
    cb.current();
    const timers = delays.map((ms) => setTimeout(() => cb.current(), ms));
    return () => timers.forEach(clearTimeout);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobId, final]);
}
