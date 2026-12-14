import type { JobActivity, JobState } from "../api/types";
import { TERMINAL_STATES } from "../api/types";

/**
 * The one job-events mechanism of the UI. The design provider (`lib/designContext.tsx`) polls `GET /jobs/activity` (a slim
 * row per job) and diffs it: a job that appeared or changed state bumps `jobsRev`; a job of this design that reached a
 * final state bumps `doneRev`, and again after each of `DONE_DELAYS`, because the job writes its last files (design log,
 * lyrdb, report, renders) just after the state flips. It sees every job whoever started it (another stage, the CLI, a
 * flow), without a stage page being mounted for it. Every view that shows what a job wrote re-reads on a change of these
 * counters (`useJobRevs`).
 */
export const DONE_DELAYS = [700, 2000];
export const ACTIVITY_FAST_MS = 1000;
export const ACTIVITY_IDLE_MS = 2000;

export type ActivityDiff = { changed: JobActivity[]; finished: JobActivity[] };

/** Compare the previous states (id -> state; null = first read, nothing is news) with the new rows. */
export function diffActivity(prev: Map<string, JobState> | null, rows: JobActivity[]): ActivityDiff {
  if (!prev) return { changed: [], finished: [] };
  const changed: JobActivity[] = [];
  const finished: JobActivity[] = [];
  for (const r of rows) {
    const was = prev.get(r.id);
    if (was === r.state) continue;
    changed.push(r);
    if (TERMINAL_STATES.includes(r.state) && !(was !== undefined && TERMINAL_STATES.includes(was))) finished.push(r);
  }
  return { changed, finished };
}

/** Whether a row concerns the design (jobs of no design, such as flow parents and free ops, count: they may touch any). */
export const concerns = (r: JobActivity, design: string | null): boolean => r.design === null || r.design === design;

export const isLive = (r: Pick<JobActivity, "state">): boolean => r.state === "queued" || r.state === "running";
