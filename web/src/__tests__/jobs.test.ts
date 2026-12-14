import type { Job } from "../api/types";
import { jobDuration, jobStage, resultJobFor, stageHistory, timeAgo } from "../lib/jobs";

const job = (id: string, created: string, stage?: { design: string; stage: string; action: string }): Job => ({
  id, op: "x", backend: "b", request: stage ? { _stage: stage } : {}, state: "succeeded", run_dir: "", events: [], result: null, error: null,
  created_at: created, started_at: created, finished_at: null,
});

describe("job helpers", () => {
  const jobs = [
    job("1", "2026-01-01T00:00:01Z", { design: "d", stage: "verification", action: "drc" }),
    job("2", "2026-01-01T00:00:02Z", { design: "d", stage: "verification", action: "lvs" }),
    job("3", "2026-01-01T00:00:03Z", { design: "e", stage: "verification", action: "drc" }),
    job("4", "2026-01-01T00:00:04Z"),
  ];

  it("reads the design / stage of a job from its request", () => {
    expect(jobStage(jobs[0])).toEqual({ design: "d", stage: "verification", action: "drc" });
    expect(jobStage(jobs[3])).toBeNull();
  });

  it("lists the jobs of one stage, newest first", () => {
    expect(stageHistory(jobs, "d", "verification").map((j) => j.id)).toEqual(["2", "1"]);
  });

  it("leaves out jobs from before the design was (re)created", () => {
    const newest = stageHistory(jobs, "d", "verification")[0]!;
    expect(stageHistory(jobs, "d", "verification", newest.created_at).map((j) => j.id)).toEqual([newest.id]);
  });

  it("shows the newest run of the action even when another action ran last", () => {
    const history = stageHistory(jobs, "d", "verification");
    expect(resultJobFor({ action: "drc", stateAction: "lvs", lastJob: "2", history })).toBe("1");
    expect(resultJobFor({ action: "lvs", stateAction: "lvs", lastJob: "2", history })).toBe("2");
    expect(resultJobFor({ action: "check", stateAction: "lvs", lastJob: "2", history })).toBeNull();
  });

  it("formats run time and age", () => {
    expect(jobDuration({ started_at: "2026-01-01T00:00:00Z", finished_at: "2026-01-01T00:00:01.5Z" })).toBe("1.5 s");
    expect(jobDuration({ started_at: "2026-01-01T00:00:00Z", finished_at: "2026-01-01T00:02:05Z" })).toBe("2 min 5 s");
    expect(jobDuration({ started_at: null, finished_at: null })).toBe("-");
    const now = Date.parse("2026-01-01T01:00:00Z");
    expect(timeAgo("2026-01-01T00:59:50Z", now)).toBe("just now");
    expect(timeAgo("2026-01-01T00:50:00Z", now)).toBe("10 min ago");
    expect(timeAgo("2025-12-31T22:00:00Z", now)).toBe("3 h ago");
  });
});
