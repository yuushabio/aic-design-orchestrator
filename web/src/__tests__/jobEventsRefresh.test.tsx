import { act, fireEvent, render, screen } from "@testing-library/react";

import type { Design, Job, JobActivity, OpInfo, StageStatus } from "../api/types";

/**
 * The shared job events: a job of the design that starts and ends (started from the CLI or another stage: nothing on this
 * page submitted it) shows up in the stage page's results, history, status and outputs without leaving the stage, and the
 * files it writes after its state flipped are picked up too.
 */

const S = vi.hoisted(() => ({
  activity: [] as unknown[], jobs: [] as unknown[], artifacts: [] as unknown[], stage: {} as Record<string, unknown>, job: null as unknown,
}));
const mocks = vi.hoisted(() => ({
  artifactUrl: (j: string, n: string) => `/a/${j}/${n}`, design: vi.fn(), designStages: vi.fn(), jobsActivity: vi.fn(), jobs: vi.fn(), job: vi.fn(), artifacts: vi.fn(),
  runStage: vi.fn(), op: vi.fn(), plugins: vi.fn(), layoutView: vi.fn(), layoutMarkers: vi.fn(), designs: vi.fn().mockResolvedValue([]),
  stageBackends: vi.fn().mockResolvedValue([]), deviceLibrary: vi.fn().mockRejectedValue(new Error("none")), pdks: vi.fn().mockResolvedValue([]),
  netlist: vi.fn().mockResolvedValue({ detected_pdk: null, text: "", diagnostics: [], devices: [] }),
  fetchAlgorithms: vi.fn().mockResolvedValue([]), fetchTemplates: vi.fn().mockResolvedValue({ ok: true, messages: [], templates: [] }),
}));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../api/algorithms", async (orig) => ({ ...(await orig<typeof import("../api/algorithms")>()), fetchAlgorithms: mocks.fetchAlgorithms }));
vi.mock("../api/templates", async (orig) => ({ ...(await orig<typeof import("../api/templates")>()), fetchTemplates: mocks.fetchTemplates }));
vi.mock("../lib/useJobStream", () => ({ useJobStream: () => ({ stream: { logs: [], logTimes: [], state: null, fraction: 0, message: "", lastSeq: -1, done: false }, error: null }) }));

import { DesignProvider } from "../lib/designContext";
import { StagePage } from "../pages/StagePage";

const op: OpInfo = { name: "layout.place", domain: "layout", summary: "Place", result: {}, request: { type: "object", properties: { tolerance: { type: "string" } } } };
const design: Design = { name: "d1", pdk: "ihp", top: "inv", netlist: "netlist.sp", layout: null, stages: {}, created_at: "2020-01-01T00:00:00Z", updated_at: "1" };
const stage = (state: StageStatus["state"]): StageStatus[] => [{
  id: "placing", label: "Placing", default_action: "place", state,
  actions: [{ id: "place", label: "Place", op: "layout.place", reads: [], writes: [], missing_inputs: [], default_backend: "fake", backends: [{ backend: "fake", ok: true, reason: "available", needs_export: false }] }],
}];
const job = (state: Job["state"], extra: Partial<Job> = {}): Job => ({
  id: "j9", op: "layout.place", backend: "fake", state, run_dir: "/r", events: [], result: null, error: null,
  request: { _stage: { design: "d1", stage: "placing", action: "place" } }, created_at: "2030-01-01T00:00:00Z", started_at: "2030-01-01T00:00:01Z", finished_at: null, ...extra,
});
const row = (state: Job["state"]): JobActivity => ({ id: "j9", op: "layout.place", backend: "fake", state, design: "d1", stage: "placing", action: "place", created_at: "2030-01-01T00:00:00Z", finished_at: null });

/** Set what the server says now. */
function server(state: Job["state"], artifacts: { name: string; size: number }[], result: Record<string, unknown> | null = null) {
  S.activity = [row(state)];
  S.jobs = [job(state, { result, finished_at: state === "running" ? null : "2030-01-01T00:00:05Z" })];
  S.job = S.jobs[0];
  S.artifacts = artifacts;
  S.stage = { status: state === "running" ? "running" : "done", action: "place", backend: "fake", last_job: "j9", params: {}, summary: state === "running" ? "" : "placed 4 devices" };
}

const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

beforeEach(() => {
  vi.useFakeTimers();
  server("succeeded", []);
  S.activity = []; S.jobs = []; S.job = null; S.stage = { status: "idle" };
  mocks.design.mockReset().mockImplementation(async () => design);
  mocks.designStages.mockReset().mockImplementation(async () => stage(S.stage as StageStatus["state"]));
  mocks.jobsActivity.mockReset().mockImplementation(async () => S.activity);
  mocks.jobs.mockReset().mockImplementation(async () => S.jobs);
  mocks.job.mockReset().mockImplementation(async () => S.job);
  mocks.artifacts.mockReset().mockImplementation(async () => S.artifacts);
  mocks.op.mockReset().mockResolvedValue(op);
  mocks.plugins.mockReset().mockResolvedValue([]);
  mocks.layoutView.mockReset().mockRejectedValue(new Error("no viewer in tests"));
  HTMLCanvasElement.prototype.getContext = (() => null) as never;
});
afterEach(() => { vi.useRealTimers(); });

describe("job events drive the stage page without a remount", () => {
  it("shows a job started elsewhere, its end, and the files written after the state flipped", async () => {
    render(<DesignProvider name="d1"><StagePage design="d1" stage="placing" action={null} /></DesignProvider>);
    await tick(50);
    expect(screen.getByText(/No run of place yet/)).toBeInTheDocument();

    // the CLI starts a run: the page picks it up (status, results and history) with nothing mounted or clicked
    server("running", []);
    await tick(2500);
    expect(screen.getByTestId("results")).toHaveTextContent("job j9");
    expect(screen.getByTestId("results")).toHaveTextContent(/running/i);
    expect(screen.getByRole("table", { name: "stage history" })).toHaveTextContent("j9");

    // it ends; only the job log is on disk at the flip
    server("succeeded", [{ name: "job.log", size: 1 }], { ok: true, messages: ["placed 4 devices"] });
    await tick(1500);
    expect(screen.getByTestId("results")).toHaveTextContent(/succeeded/i);
    expect(screen.getByTestId("results")).toHaveTextContent("placed 4 devices");
    expect(screen.getByTestId("results")).toHaveTextContent("job.log");
    expect(screen.getByTestId("results")).not.toHaveTextContent("placed.def");

    // the late file lands a moment after: the delayed re-read shows it
    S.artifacts = [{ name: "job.log", size: 1 }, { name: "placed.def", size: 9 }];
    await tick(2500);
    expect(screen.getByTestId("results")).toHaveTextContent("placed.def");
    expect(screen.getByTestId("last-run")).toHaveTextContent(/succeeded/i);
  });

  it("follows a newer run of the stage over the one the page was showing", async () => {
    server("succeeded", [], { ok: true, messages: ["first run"] });
    render(<DesignProvider name="d1"><StagePage design="d1" stage="placing" action={null} /></DesignProvider>);
    await tick(2500);
    expect(screen.getByTestId("results")).toHaveTextContent("first run");
    // a second run, started from the CLI
    const second = job("succeeded", { id: "j10", created_at: "2030-02-01T00:00:00Z", result: { ok: true, messages: ["second run"] }, finished_at: "2030-02-01T00:00:05Z" });
    S.jobs = [second, ...S.jobs];
    S.activity = [...S.activity, { ...row("running"), id: "j10", created_at: "2030-02-01T00:00:00Z" }];
    S.job = second;
    S.stage = { status: "running", action: "place", backend: "fake", last_job: "j10", params: {} };
    await tick(1500);
    S.activity = [row("succeeded"), { ...row("succeeded"), id: "j10", created_at: "2030-02-01T00:00:00Z" }];
    S.stage = { status: "done", action: "place", backend: "fake", last_job: "j10", params: {} };
    await tick(2500);
    expect(screen.getByTestId("results")).toHaveTextContent("job j10");
    expect(screen.getByTestId("results")).toHaveTextContent("second run");
  });

  it("a run submitted from this page does not pin the page: a newer run elsewhere replaces it", async () => {
    mocks.runStage.mockReset().mockResolvedValue({ id: "j9", backend: "fake" });
    render(<DesignProvider name="d1"><StagePage design="d1" stage="placing" action={null} /></DesignProvider>);
    await tick(50);
    server("running", []);
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: /Run stage/ })); });
    await tick(2500);
    expect(screen.getByTestId("results")).toHaveTextContent("job j9");
    const second = job("running", { id: "j10", created_at: "2030-02-01T00:00:00Z" });
    S.jobs = [second, ...S.jobs];
    S.activity = [...S.activity, { ...row("running"), id: "j10", created_at: "2030-02-01T00:00:00Z" }];
    S.job = second;
    S.stage = { status: "running", action: "place", backend: "fake", last_job: "j10", params: {} };
    await tick(2500);
    expect(screen.getByTestId("results")).toHaveTextContent("job j10");
  });
});
