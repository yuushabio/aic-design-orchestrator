import type { Job } from "../api/types";
import { jobStage } from "./jobs";

/*
 * The verdict of a check job (DRC, LVS, ...): one short line with a tone, read from the job's state and result.
 * Used by the Verification stage's verdict banner, the per-backend result list and the Results card.
 */

export type VerdictKind = "clean" | "violations" | "match" | "mismatch" | "failed" | "running" | "unknown" | "ok";
export type VerdictTone = "ok" | "err" | "warn" | "info";
export type Verdict = { kind: VerdictKind; tone: VerdictTone; text: string };

export type CheckJob = Pick<Job, "op" | "backend" | "state" | "result" | "error">;

/** First error message of a job: its error, else the first message of its result, else its state. */
export function failureReason(job: Pick<Job, "state" | "result" | "error">): string {
  if (job.error) return job.error;
  const msgs = (job.result?.["messages"] as unknown[] | undefined) ?? [];
  const first = msgs.find((m) => typeof m === "string" && m.trim());
  if (typeof first === "string") return first;
  return job.state === "cancelled" ? "cancelled" : "failed";
}

/** A job that did not run to a result: failed / cancelled, or a result that says `ok: false`. */
export function jobFailed(job: Pick<Job, "state" | "result">): boolean {
  return job.state === "failed" || job.state === "cancelled" || job.result?.["ok"] === false;
}

/** "LVS: no verdict (reason)": the reason is the tool's own message when it gave one. */
function noVerdictText(result: Record<string, unknown>): string {
  const msgs = (result["messages"] as unknown[] | undefined) ?? [];
  const m = msgs.find((x): x is string => typeof x === "string" && /no verdict/i.test(x));
  if (m) return m.startsWith("LVS") ? m : `LVS: ${m}`;
  return "LVS: no verdict (the tool did not report a match or a mismatch)";
}

const plural =(n: number, w: string) => `${n} ${w}${n === 1 ? "" : "s"}`;

/** Verdict of a finished (or running) check job. */
export function checkVerdict(job: CheckJob): Verdict {
  if (job.state === "queued" || job.state === "running") return { kind: "running", tone: "info", text: `${job.state === "queued" ? "Queued" : "Running"} on ${job.backend}...` };
  if (jobFailed(job)) return { kind: "failed", tone: "err", text: `Failed: ${failureReason(job)}` };
  const v = resultVerdict(job.op, job.result ?? {}, job.backend);
  return v ?? { kind: "ok", tone: "ok", text: "Succeeded" };
}

/**
 * Verdict of a result of an op, or null when the op has none (then the caller shows the stage summary).
 * A result that says `ok: false` is a failure whatever else it carries: the reason, never "not reported".
 */
export function resultVerdict(op: string, result: Record<string, unknown>, backend?: string): Verdict | null {
  if (result["ok"] === false) return { kind: "failed", tone: "err", text: `Failed: ${failureReason({ state: "failed", result, error: null })}` };
  if (op === "verify.drc") {
    const n = result["violations"];
    if (typeof n !== "number") return { kind: "unknown", tone: "warn", text: "DRC finished (violation count not reported)" };
    if (n === 0) {
      const deck = result["deck_variant"];
      const where = [backend, typeof deck === "string" && deck ? `deck ${deck}` : null].filter(Boolean).join(", ");
      return { kind: "clean", tone: "ok", text: `DRC clean: 0 violations${where ? ` (${where})` : ""}` };
    }
    const cats = result["categories"];
    const rules = cats && typeof cats === "object" && !Array.isArray(cats) ? Object.keys(cats).length : 0;
    return { kind: "violations", tone: "err", text: `DRC: ${plural(n, "violation")}${rules ? ` in ${plural(rules, "rule")}` : ""}` };
  }
  if (op === "verify.lvs") {
    const m = result["match"];
    if (typeof m !== "boolean") return { kind: "unknown", tone: "warn", text: noVerdictText(result) };
    if (m) return { kind: "match", tone: "ok", text: "LVS match" };
    const mm = Array.isArray(result["mismatches"]) ? (result["mismatches"] as unknown[]).length : 0;
    return { kind: "mismatch", tone: "err", text: `LVS: netlists do not match${mm ? ` (${mm} mismatch${mm === 1 ? "" : "es"})` : ""}` };
  }
  if (op === "netlist.check") {
    const errors = Number(result["errors"] ?? 0);
    return { kind: errors === 0 ? "ok" : "violations", tone: errors === 0 ? "ok" : "err", text: `${String(result["errors"] ?? 0)} errors, ${String(result["warnings"] ?? 0)} warnings in ${String(result["devices"] ?? 0)} devices` };
  }
  if (typeof result["violations"] === "number") {
    const n = result["violations"];
    return { kind: n === 0 ? "clean" : "violations", tone: n === 0 ? "ok" : "err", text: plural(n, "violation") };
  }
  return null;
}

/** The newest job of a stage action on each backend, newest first (so a run on one backend never hides another's). */
export function latestPerBackend(history: Job[], action: string): Job[] {
  const seen = new Set<string>();
  return [...history]
    .sort((a, b) => b.created_at.localeCompare(a.created_at))
    .filter((j) => {
      if (jobStage(j)?.action !== action || seen.has(j.backend)) return false;
      seen.add(j.backend);
      return true;
    });
}
