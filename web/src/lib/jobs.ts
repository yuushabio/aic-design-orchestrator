import type { Job } from "../api/types";

/** Design / stage / action a job ran for: the server stores it in the request as `_stage`. */
export type JobStage = { design: string; stage: string; action: string | null };

export function jobStage(job: Pick<Job, "request"> | null | undefined): JobStage | null {
  const s = job?.request?.["_stage"];
  if (!s || typeof s !== "object") return null;
  const o = s as Record<string, unknown>;
  if (typeof o["design"] !== "string" || typeof o["stage"] !== "string") return null;
  return { design: o["design"], stage: o["stage"], action: typeof o["action"] === "string" ? o["action"] : null };
}

/**
 * Jobs of one stage of one design, newest first (flow parents are not stage jobs and are left out).
 * `since` (the design's created_at) drops jobs of an earlier, deleted design with the same name.
 */
export function stageHistory(jobs: Job[], design: string, stage: string, since?: string): Job[] {
  const t0 = since ? Date.parse(since) : NaN;
  return jobs
    .filter((j) => { const s = jobStage(j); return s !== null && s.design === design && s.stage === stage; })
    .filter((j) => !Number.isFinite(t0) || Date.parse(j.created_at) >= t0)
    .sort((a, b) => b.created_at.localeCompare(a.created_at));
}

/**
 * The job the Results of a stage action show: the stage's own last job when it belongs to this action,
 * else the newest job of this action in the history (so DRC results stay visible after an LVS run).
 */
export function resultJobFor(opts: {
  action: string; stateAction?: string | null; lastJob?: string | null; history: Job[];
}): string | null {
  if (opts.stateAction === opts.action && opts.lastJob) return opts.lastJob;
  const hit = opts.history.find((j) => jobStage(j)?.action === opts.action);
  return hit?.id ?? null;
}

/** "1.2 s", "3 min 4 s", "-" for a job that has not finished (or started). */
export function jobDuration(job: Pick<Job, "started_at" | "finished_at">): string {
  if (!job.started_at || !job.finished_at) return "-";
  const ms = Date.parse(job.finished_at) - Date.parse(job.started_at);
  if (!Number.isFinite(ms) || ms < 0) return "-";
  if (ms < 1000) return `${ms} ms`;
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(1)} s`;
  const m = Math.floor(s / 60);
  return `${m} min ${Math.round(s - m * 60)} s`;
}

/** Short relative time ("just now", "5 min ago", "3 h ago", else the local date). */
export function timeAgo(iso: string | null | undefined, now: number = Date.now()): string {
  if (!iso) return "-";
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return "-";
  const s = Math.round((now - t) / 1000);
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.max(1, Math.round(s / 60))} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return new Date(t).toLocaleString();
}
