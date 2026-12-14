import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Job } from "../api/types";
import type { LayoutViewData, MarkerSet } from "../lib/layoutView";

const mocks = vi.hoisted(() => ({ layoutView: vi.fn(), artifactView: vi.fn(), layoutMarkers: vi.fn(), renderView: vi.fn() }));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../api/renders", () => ({ fetchRenderView: mocks.renderView, fetchRenders: vi.fn() }));

import { checkVerdict, failureReason, jobFailed, latestPerBackend, resultVerdict } from "../lib/verdict";
import { CheckResults } from "../components/CheckResults";
import { LayoutViewer } from "../components/LayoutViewer";

const NO_CANVAS = "'open aicdo_ota_ho': no canvas aicdo_ota_ho (ls canvases)";

function job(o: Partial<Job> & { id: string; op: string; backend: string; action?: string }): Job {
  const { action = o.op.split(".")[1], ...rest } = o;
  return {
    request: { _stage: { design: "ota", stage: "verification", action } }, state: "succeeded", run_dir: "", events: [], result: null, error: null,
    created_at: "2026-11-11T12:00:00Z", started_at: "2026-11-11T12:00:01Z", finished_at: "2026-11-11T12:00:02Z", ...rest,
  };
}

// the user's real runs: a clean DRC on a GDS checker (job 52), then DRC and LVS on a session backend whose canvas was gone (53-55)
const clean = job({ id: "00052", op: "verify.drc", backend: "gdschk", created_at: "2026-11-11T12:44:34Z", result: { ok: true, messages: ["DRC (deck variant default): 0 violation(s) in 0 categor(ies)"], violations: 0, categories: {}, deck_variant: "default" } });
const failedDrc = job({ id: "00054", op: "verify.drc", backend: "session", state: "failed", created_at: "2026-11-11T12:48:55Z", result: { ok: false, messages: [NO_CANVAS], violations: null, categories: {}, deck_variant: null } });
const olderFailedDrc = job({ id: "00053", op: "verify.drc", backend: "session", state: "failed", created_at: "2026-11-11T12:47:33Z", result: { ok: false, messages: [NO_CANVAS], violations: null } });
const failedLvs = job({ id: "00055", op: "verify.lvs", backend: "session", state: "failed", created_at: "2026-11-11T12:49:46Z", result: { ok: false, messages: [NO_CANVAS], match: null, mismatches: [] } });

describe("checkVerdict", () => {
  it("names a clean DRC with the backend and deck variant", () => {
    expect(checkVerdict(clean)).toEqual({ kind: "clean", tone: "ok", text: "DRC clean: 0 violations (gdschk, deck default)" });
  });

  it("counts violations and rules", () => {
    const v = checkVerdict(job({ id: "j", op: "verify.drc", backend: "b", result: { ok: true, violations: 7, categories: { "M1.a": 5, "M1.b": 2 } } }));
    expect(v).toEqual({ kind: "violations", tone: "err", text: "DRC: 7 violations in 2 rules" });
    expect(checkVerdict(job({ id: "j", op: "verify.drc", backend: "b", result: { ok: true, violations: 1 } })).text).toBe("DRC: 1 violation");
  });

  it("says LVS match / mismatch", () => {
    expect(checkVerdict(job({ id: "j", op: "verify.lvs", backend: "b", result: { ok: true, match: true } })).text).toBe("LVS match");
    const mm = checkVerdict(job({ id: "j", op: "verify.lvs", backend: "b", result: { ok: true, match: false, mismatches: ["net a", "net b"] } }));
    expect(mm).toEqual({ kind: "mismatch", tone: "err", text: "LVS: netlists do not match (2 mismatches)" });
  });

  it("shows the failure reason of a failed job, never 'not reported'", () => {
    for (const j of [failedDrc, failedLvs]) {
      const v = checkVerdict(j);
      expect(v.kind).toBe("failed");
      expect(v.tone).toBe("err");
      expect(v.text).toBe(`Failed: ${NO_CANVAS}`);
      expect(v.text).not.toMatch(/not reported/);
    }
    // the job's error wins over the result messages; a result that says ok:false is a failure even when the state says succeeded
    expect(checkVerdict({ ...failedDrc, error: "worker died" }).text).toBe("Failed: worker died");
    expect(checkVerdict({ ...failedDrc, state: "succeeded" }).text).toBe(`Failed: ${NO_CANVAS}`);
    expect(failureReason({ state: "cancelled", result: null, error: null })).toBe("cancelled");
    // the Results card goes through the same logic
    expect(resultVerdict("verify.drc", failedDrc.result!)?.text).toBe(`Failed: ${NO_CANVAS}`);
    expect(resultVerdict("verify.lvs", failedLvs.result!)?.text).not.toMatch(/not reported/);
  });

  it("still says 'not reported' only for a run that succeeded without a count", () => {
    expect(checkVerdict(job({ id: "j", op: "verify.drc", backend: "b", result: { ok: true, violations: null } }))).toEqual({ kind: "unknown", tone: "warn", text: "DRC finished (violation count not reported)" });
  });

  it("shows violations and a mismatch of a succeeded job as red verdicts, not as failures", () => {
    const drc = job({ id: "j", op: "verify.drc", backend: "klayout", state: "succeeded", result: { ok: true, violations: 5, categories: { "M1.a": 3, "M1.b": 2 } } });
    expect(jobFailed(drc)).toBe(false);
    expect(checkVerdict(drc)).toEqual({ kind: "violations", tone: "err", text: "DRC: 5 violations in 2 rules" });
    const lvs = job({ id: "j", op: "verify.lvs", backend: "klayout", state: "succeeded", result: { ok: true, match: false, mismatches: [] } });
    expect(checkVerdict(lvs)).toEqual({ kind: "mismatch", tone: "err", text: "LVS: netlists do not match" });
  });

  it("says 'no verdict' (amber), neither match nor mismatch, when LVS gave none", () => {
    const none = checkVerdict(job({ id: "j", op: "verify.lvs", backend: "aicl-copilot-studio", result: { ok: true, match: null, messages: ["LVS: no verdict (editor verdict 'unknown'; klayout on runner)"] } }));
    expect(none).toEqual({ kind: "unknown", tone: "warn", text: "LVS: no verdict (editor verdict 'unknown'; klayout on runner)" });
    expect(checkVerdict(job({ id: "j", op: "verify.lvs", backend: "b", result: { ok: true, match: null } })).text).toMatch(/^LVS: no verdict \(/);
  });

  it("reports a queued or running job as such", () => {
    expect(checkVerdict({ ...failedDrc, state: "running" })).toEqual({ kind: "running", tone: "info", text: "Running on session..." });
  });
});

describe("latestPerBackend", () => {
  it("keeps the newest run of the action on each backend, newest first", () => {
    const rows = latestPerBackend([clean, olderFailedDrc, failedLvs, failedDrc], "drc");
    expect(rows.map((j) => j.id)).toEqual(["00054", "00052"]);
    expect(latestPerBackend([clean, failedLvs], "lvs").map((j) => j.id)).toEqual(["00055"]);
  });
});

describe("CheckResults", () => {
  it("shows the verdict of the shown run and the latest run per backend, with the older clean run kept", async () => {
    const onSelect = vi.fn();
    render(<CheckResults label="DRC" action="drc" history={[failedLvs, failedDrc, olderFailedDrc, clean]} job={failedDrc} selected="00054" onSelect={onSelect} />);
    const banner = screen.getByTestId("verdict-banner");
    expect(banner).toHaveTextContent(`Failed: ${NO_CANVAS}`);
    expect(banner).not.toHaveTextContent(/not reported/);
    const table = screen.getByRole("table", { name: "DRC results per backend" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("session");
    expect(rows[0]).toHaveTextContent(`Failed: ${NO_CANVAS}`);
    expect(rows[0]).toHaveAttribute("aria-selected", "true");
    expect(rows[1]).toHaveTextContent("gdschk");
    expect(rows[1]).toHaveTextContent("DRC clean: 0 violations (gdschk, deck default)");
    expect(within(rows[1]!).getByRole("link", { name: "00052" })).toHaveAttribute("href", "#/jobs/00052");
    expect(screen.queryByText("00053")).toBeNull(); // the older run of the same backend
    await userEvent.click(rows[1]!);
    expect(onSelect).toHaveBeenCalledWith("00052");
  });

  it("says when there is no run yet and shows the live state of a running one", () => {
    const { rerender } = render(<CheckResults label="LVS" action="lvs" history={[]} job={null} selected={null} onSelect={vi.fn()} />);
    expect(screen.getByTestId("verdict-banner")).toHaveTextContent("No LVS run yet.");
    rerender(<CheckResults label="LVS" action="lvs" history={[failedLvs]} job={{ ...failedLvs, state: "running", result: null }} selected="00055" onSelect={vi.fn()} />);
    expect(screen.getByTestId("verdict-banner")).toHaveTextContent("Running on session...");
    expect(screen.queryByRole("table")).toBeNull(); // one backend: the banner is enough
  });
});

describe("LayoutViewer DRC overlay", () => {
  const data: LayoutViewData = {
    dbu: 0.001, cell: "TOP", tops: ["TOP"], cells: [{ name: "TOP", children: [] }], bbox: [0, 0, 4000, 2000],
    total_shapes: 1, shown_shapes: 1, truncated: false, labels: [], nets: null,
    layers: [{ key: "8/0", layer: 8, datatype: 0, name: "Metal1.drawing", color: "#39bfff", frame: "#39bfff", pattern: "solid", boxes: [0, 0, 4000, 500], polys: [], count: 1 }],
  };
  const none: MarkerSet = { job: "j1", file: "x.lyrdb", top_cell: "TOP", truncated: false, categories: [] };
  const some: MarkerSet = { ...none, categories: [{ name: "M1.a", description: "min width", count: 1, items: [{ cell: "TOP", shapes: [], bbox: [0, 0, 1, 1] }] }] };

  beforeEach(() => {
    HTMLCanvasElement.prototype.getContext = (() => null) as never;
    mocks.layoutView.mockReset().mockResolvedValue(data);
  });

  it("says 'DRC clean' on the canvas when the DRC run is clean", async () => {
    mocks.layoutMarkers.mockReset().mockResolvedValue(none);
    render(<LayoutViewer source={{ kind: "design", design: "d1" }} drcJob="j1" drcClean />);
    expect(await screen.findByTestId("drc-clean")).toHaveTextContent("DRC clean — no markers");
  });

  it("says so from the marker file alone, and keeps the markers when there are violations", async () => {
    mocks.layoutMarkers.mockReset().mockResolvedValue(none);
    const { unmount } = render(<LayoutViewer source={{ kind: "design", design: "d1" }} drcJob="j1" />);
    expect(await screen.findByTestId("drc-clean")).toBeInTheDocument();
    unmount();
    mocks.layoutMarkers.mockReset().mockResolvedValue(some);
    render(<LayoutViewer source={{ kind: "design", design: "d1" }} drcJob="j1" drcClean />);
    expect(await screen.findByRole("tab", { name: "DRC (1)" })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByTestId("drc-clean")).toBeNull());
  });

  it("shows nothing without a DRC job", async () => {
    mocks.layoutMarkers.mockReset().mockResolvedValue(none);
    render(<LayoutViewer source={{ kind: "design", design: "d1" }} drcClean />);
    await screen.findByLabelText("layer Metal1.drawing");
    expect(screen.queryByTestId("drc-clean")).toBeNull();
    expect(mocks.layoutMarkers).not.toHaveBeenCalled();
  });
});
