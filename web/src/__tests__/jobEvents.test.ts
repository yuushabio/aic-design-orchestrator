import { initialStream, reduceEvent, reduceEvents, streamFromJob } from "../lib/jobEvents";
import type { Job, JobEvent } from "../api/types";

const ev = (seq: number, kind: string, data: Record<string, unknown>): JobEvent => ({ seq, ts: "", kind, data });

describe("job event reducer", () => {
  it("tracks state, progress and logs", () => {
    const s = reduceEvents(initialStream, [
      ev(0, "state", { state: "running" }),
      ev(1, "progress", { fraction: 0.4, message: "half" }),
      ev(2, "log", { line: "hello" }),
      ev(3, "log", { line: "world" }),
    ]);
    expect(s).toMatchObject({ state: "running", fraction: 0.4, message: "half", logs: ["hello", "world"], lastSeq: 3, done: false });
  });

  it("marks done on terminal state and sets fraction on success", () => {
    const s = reduceEvent(initialStream, ev(0, "state", { state: "succeeded" }));
    expect(s.done).toBe(true);
    expect(s.fraction).toBe(1);
    expect(reduceEvent(initialStream, ev(0, "state", { state: "failed" })).done).toBe(true);
  });

  it("ignores replayed (duplicate or older) events", () => {
    const a = reduceEvent(initialStream, ev(5, "log", { line: "x" }));
    expect(reduceEvent(a, ev(5, "log", { line: "x" }))).toBe(a);
    expect(reduceEvent(a, ev(2, "log", { line: "old" }))).toBe(a);
  });

  it("clamps progress and ignores unknown kinds", () => {
    const a = reduceEvent(initialStream, ev(0, "progress", { fraction: 7 }));
    expect(a.fraction).toBe(1);
    expect(reduceEvent(a, ev(1, "wat", {})).lastSeq).toBe(1);
  });

  it("caps log length", () => {
    let s = initialStream;
    for (let i = 0; i < 5100; i++) s = reduceEvent(s, ev(i, "log", { line: String(i) }));
    expect(s.logs.length).toBe(5000);
    expect(s.logs.at(-1)).toBe("5099");
  });

  it("rebuilds from a job snapshot", () => {
    const job = { state: "running", events: [ev(0, "log", { line: "a" })] } as unknown as Job;
    expect(streamFromJob(job)).toMatchObject({ state: "running", logs: ["a"], done: false });
  });
});
