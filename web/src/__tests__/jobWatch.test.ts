import type { JobActivity, JobState } from "../api/types";
import { concerns, diffActivity } from "../lib/jobWatch";

const row = (id: string, state: JobState, design: string | null = "d1"): JobActivity =>
  ({ id, op: "x", backend: "b", state, design, stage: null, action: null, created_at: "", finished_at: null });

describe("diffActivity", () => {
  it("treats the first read as the baseline, not as news", () => {
    expect(diffActivity(null, [row("a", "running"), row("b", "succeeded")])).toEqual({ changed: [], finished: [] });
  });
  it("reports a new job, a state change and a final state once", () => {
    const prev = new Map<string, JobState>([["a", "queued"], ["b", "running"], ["c", "succeeded"]]);
    const d = diffActivity(prev, [row("a", "running"), row("b", "failed"), row("c", "succeeded"), row("d", "succeeded")]);
    expect(d.changed.map((r) => r.id)).toEqual(["a", "b", "d"]);
    expect(d.finished.map((r) => r.id)).toEqual(["b", "d"]); // a job first seen already final counts as ended too
  });
  it("counts jobs of no design as concerning every design", () => {
    expect(concerns(row("a", "running", null), "d1")).toBe(true);
    expect(concerns(row("a", "running", "d2"), "d1")).toBe(false);
  });
});
