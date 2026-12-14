import { describe, expect, it } from "vitest";
import type { RenderInfo } from "../api/renders";
import { stageDefault } from "../lib/renderSource";

describe("stageDefault", () => {
  const r = (job: string, current = false, viewable = true) =>
    ({ job, current, viewable, backend: "b", op: "layout.place", action: "place", created_at: "", metrics: {}, badges: [] }) as unknown as RenderInfo;
  const src = (renders: RenderInfo[]) => [{ backend: "b", ok: true, reason: "", renders }];
  it("shows the stage's own newest layout when the current layout came from a later stage", () => {
    expect(stageDefault(src([r("00003-a"), r("00007-b"), r("00009-c", false, false)]))).toEqual({ job: "00007-b" });
  });
  it("shows the current layout when it is this stage's, or when the stage made none", () => {
    expect(stageDefault(src([r("00003-a"), r("00007-b", true)]))).toEqual({ job: null });
    expect(stageDefault(src([]))).toEqual({ job: null });
  });
  it("keeps the cell creation preview ahead of newer comparison runs", () => {
    const own = { ...r("00003-a"), preview: true };
    const comparison = { ...r("00007-b"), preview: true, render_only: true };
    expect(stageDefault(src([own, comparison]), "cell")).toEqual({
      job: own.job, preview: true,
    });
  });
});
