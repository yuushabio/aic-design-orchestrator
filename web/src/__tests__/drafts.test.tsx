import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import type { Design, OpInfo, StageStatus } from "../api/types";
import type { AlgorithmInfo } from "../api/algorithms";

const op: OpInfo = {
  name: "layout.place", domain: "layout", summary: "Place", result: {},
  request: { type: "object", required: ["layout"], properties: { layout: { type: "object" }, placer: { type: "string" }, options: { type: "object" }, deck: { type: "string" } } },
};
const state = { text: "R1 a b 10k\n", diagnostics: [], devices: [] };

const mocks = vi.hoisted(() => ({
  plugins: vi.fn(), reloadPlugins: vi.fn(), op: vi.fn(), runStage: vi.fn(), layoutView: vi.fn(), layoutMarkers: vi.fn(), designs: vi.fn().mockResolvedValue([]),
  stageBackends: vi.fn(), deviceLibrary: vi.fn(), pdks: vi.fn().mockResolvedValue([]), netlist: vi.fn(), putNetlist: vi.fn(), patchDevice: vi.fn(),
  jobs: vi.fn().mockResolvedValue([]), fetchAlgorithms: vi.fn(), fetchTemplates: vi.fn().mockResolvedValue({ ok: true, messages: [], templates: [] }),
}));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../api/algorithms", async (orig) => ({ ...(await orig<typeof import("../api/algorithms")>()), fetchAlgorithms: mocks.fetchAlgorithms }));
vi.mock("../api/templates", async (orig) => ({ ...(await orig<typeof import("../api/templates")>()), fetchTemplates: mocks.fetchTemplates }));
vi.mock("../lib/useJobData", () => ({ useJobData: (jobId: string | null) => ({ jobId, job: null, error: null, stream: { logs: [], logTimes: [], state: null, fraction: 0, message: "", lastSeq: -1, done: false }, artifacts: [], state: "queued", live: true }) }));
vi.mock("../components/OutputPanel", () => ({ OutputPanel: ({ jobId }: { jobId: string }) => <div data-testid="results-job">{jobId}</div> }));

import { emptySim } from "../lib/sim";
import { DesignContext, type DesignCtx } from "../lib/designContext";
import { StagePage } from "../pages/StagePage";
import { clearDesignDrafts, draftKey, getDraft, getNetlistDraft, saveDraft, type StageDraft } from "../store/drafts";
import { forgetDesign, rememberDesign } from "../lib/lastDesign";
import { NetlistTextPanel, useNetlistModel } from "../components/NetlistEditor";

// ALIGN's cell generator (its `quantize` is "Snap devices to the grid"); native has none
const alignCell: AlgorithmInfo[] = [{
  name: "primitives", label: "ALIGN primitives", description: "", default: true, available: true,
  options_schema: { type: "object", properties: { quantize: { type: "boolean", title: "Snap devices to the grid", default: false } } },
}];
const backends = [
  { backend: "native", ok: true, reason: "places the native device library", needs_export: false, uses_library: true },
  { backend: "align", ok: true, reason: "rebuilds the cell with align from the netlist first", needs_export: false, recreates_cell: true },
  { backend: "fake", ok: true, reason: "available", needs_export: false },
];
const stages: StageStatus[] = [
  { id: "placing", label: "Placing", default_action: "place", state: { status: "idle" },
    actions: [{ id: "place", label: "Place", op: "layout.place", reads: ["layout"], writes: ["layout"], missing_inputs: [], default_backend: "native", backends }] },
  { id: "routing", label: "Routing", default_action: "route", state: { status: "idle" },
    actions: [{ id: "route", label: "Route", op: "layout.route", reads: ["layout"], writes: ["layout"], missing_inputs: [], default_backend: "native", backends }] },
  { id: "verification", label: "Verification", default_action: "drc", state: { status: "idle" },
    actions: ["drc", "lvs"].map((a) => ({ id: a, label: a.toUpperCase(), op: `verify.${a}`, reads: ["layout"], writes: [], missing_inputs: [], default_backend: "fake", backends: [backends[2]!] })) },
];
const design: Design = { name: "d1", pdk: "ihp", top: "inv", netlist: "netlist.sp", layout: { kind: "native", run_dir: "/r/native", backend: "native" }, stages: {}, created_at: "", updated_at: "" };

function page(stage: string, action: string | null = null, key = 0) {
  const ctx: DesignCtx = { name: "d1", design, stages, error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
  return <DesignContext.Provider value={ctx}><div key={key}><StagePage design="d1" stage={stage} action={action} /></div></DesignContext.Provider>;
}

const sample = (over: Partial<StageDraft> = {}): StageDraft => ({ backend: "align", pdk: "", params: { placer: "rows" }, sim: { ...emptySim, analyses: [] }, gen: { template: "", params: "", outputs: ["gds"] }, tpl: { template: "", params: "" }, rebuild: true, cellRebuild: {}, perBackend: {}, ...over });

beforeEach(() => {
  mocks.plugins.mockReset().mockResolvedValue([]);
  mocks.op.mockReset().mockResolvedValue(op);
  mocks.layoutView.mockReset().mockRejectedValue(new Error("no viewer in tests"));
  mocks.fetchAlgorithms.mockReset().mockImplementation((backend: string, kind: string) => Promise.resolve(kind === "cell" && backend === "align" ? alignCell : []));
  mocks.netlist.mockReset().mockResolvedValue(state);
  mocks.putNetlist.mockReset().mockImplementation(async (_n: string, text: string) => ({ ...state, text }));
  mocks.runStage.mockReset().mockResolvedValue({ id: "j1" });
  HTMLCanvasElement.prototype.getContext = (() => null) as never;
});

describe("draft store", () => {
  it("keeps drafts per design/stage/action in sessionStorage and drops a design's drafts together", async () => {
    saveDraft(draftKey("d1", "placing", "place"), sample());
    saveDraft(draftKey("d2", "placing", "place"), sample({ backend: "fake" }));
    expect(JSON.parse(sessionStorage.getItem("aicdo.drafts")!).stages["d1/placing/place"].backend).toBe("align");
    // a fresh module (a page reload) reads them back
    vi.resetModules();
    const fresh = await import("../store/drafts");
    expect(fresh.getDraft("d1/placing/place")?.params).toEqual({ placer: "rows" });
    clearDesignDrafts("d1");
    expect(getDraft("d1/placing/place")).toBeUndefined();
    expect(getDraft("d2/placing/place")?.backend).toBe("fake");
  });

  it("is cleared when the design is deleted or gone (forgetDesign), remembered or not", () => {
    saveDraft(draftKey("d1", "placing", "place"), sample());
    saveDraft(draftKey("d2", "routing", "route"), sample());
    rememberDesign("d2");
    forgetDesign("d1"); // not the remembered one: its drafts still go
    expect(getDraft("d1/placing/place")).toBeUndefined();
    expect(getDraft("d2/routing/route")).toBeDefined();
    forgetDesign("d2");
    expect(getDraft("d2/routing/route")).toBeUndefined();
  });
});

describe("stage form drafts", () => {
  const placerField = () => within(screen.getByTestId("field-placer")).getByRole("textbox");

  it("keeps backend, a backend option and a param across a stage switch and back", async () => {
    const { rerender } = render(page("placing"));
    await screen.findByTestId("field-placer");
    expect(screen.queryByTestId("reset-form")).toBeNull(); // nothing edited: nothing to reset
    await userEvent.selectOptions(screen.getByLabelText("backend"), "align");
    const snap = await screen.findByRole("checkbox", { name: "Snap devices to the grid" });
    await userEvent.click(snap);
    await userEvent.type(placerField(), "rows");
    expect(screen.getByTestId("reset-form")).toBeInTheDocument();
    // to Routing (its own, untouched form) and back
    rerender(page("routing"));
    await screen.findByTestId("field-placer");
    expect(screen.getByLabelText("backend")).toHaveValue("");
    expect(placerField()).toHaveValue("");
    rerender(page("placing"));
    await screen.findByTestId("field-placer");
    expect(screen.getByLabelText("backend")).toHaveValue("align");
    expect(placerField()).toHaveValue("rows");
    expect(await screen.findByRole("checkbox", { name: "Snap devices to the grid" })).toBeChecked();
    // and the run sends exactly that
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage.mock.calls[0]![2]).toMatchObject({ backend: "align", params: { placer: "rows", cell_options: { quantize: true } } });
  });

  it("keeps each action tab's form on its own", async () => {
    const deck = () => within(screen.getByTestId("field-deck")).getByRole("textbox");
    const { rerender } = render(page("verification", "drc"));
    await screen.findByTestId("field-deck");
    await userEvent.type(deck(), "strict");
    rerender(page("verification", "lvs"));
    await screen.findByTestId("field-deck");
    expect(deck()).toHaveValue("");
    await userEvent.type(deck(), "lvs-deck");
    rerender(page("verification", "drc"));
    await screen.findByTestId("field-deck");
    expect(deck()).toHaveValue("strict");
    rerender(page("verification", "lvs"));
    await screen.findByTestId("field-deck");
    expect(deck()).toHaveValue("lvs-deck");
  });

  it("Reset drops the draft and goes back to the last run's values", async () => {
    const withLast = stages.map((s) => (s.id === "placing" ? { ...s, state: { status: "done" as const, action: "place", params: { placer: "grid" } } } : s));
    const ctx: DesignCtx = { name: "d1", design, stages: withLast, error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
    render(<DesignContext.Provider value={ctx}><StagePage design="d1" stage="placing" action={null} /></DesignContext.Provider>);
    await screen.findByTestId("field-placer");
    expect(placerField()).toHaveValue("grid");
    await userEvent.clear(placerField());
    await userEvent.type(placerField(), "rows");
    await userEvent.selectOptions(screen.getByLabelText("backend"), "fake");
    expect(getDraft("d1/placing/place")?.backend).toBe("fake");
    await userEvent.click(screen.getByTestId("reset-form"));
    expect(getDraft("d1/placing/place")).toBeUndefined();
    expect(screen.queryByTestId("reset-form")).toBeNull();
    expect(screen.getByLabelText("backend")).toHaveValue("");
    expect(placerField()).toHaveValue("grid");
  });

  it("remembers the backend-specific options per backend: back to a backend restores them, a new backend starts clean", async () => {
    render(page("placing"));
    await screen.findByTestId("field-placer");
    await userEvent.selectOptions(screen.getByLabelText("backend"), "align");
    await userEvent.click(await screen.findByRole("checkbox", { name: "Snap devices to the grid" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Rebuild the cell with align" })); // off
    await userEvent.type(placerField(), "a-placer");
    // native: nothing of align's shows or is kept for it
    await userEvent.selectOptions(screen.getByLabelText("backend"), "");
    expect(screen.queryByTestId("group-cell-rebuild")).toBeNull();
    expect(placerField()).toHaveValue("");
    await userEvent.type(placerField(), "n-placer");
    // fake: unvisited, starts clean too (align's placer does not leak)
    await userEvent.selectOptions(screen.getByLabelText("backend"), "fake");
    expect(placerField()).toHaveValue("");
    // back to align: its placer, its rebuild choice and its options come back
    await userEvent.selectOptions(screen.getByLabelText("backend"), "align");
    expect(placerField()).toHaveValue("a-placer");
    expect(screen.getByRole("checkbox", { name: "Rebuild the cell with align" })).not.toBeChecked();
    await userEvent.click(screen.getByRole("checkbox", { name: "Rebuild the cell with align" }));
    expect(await screen.findByRole("checkbox", { name: "Snap devices to the grid" })).toBeChecked();
    await userEvent.selectOptions(screen.getByLabelText("backend"), "");
    expect(placerField()).toHaveValue("n-placer");
    expect(getDraft("d1/placing/place")?.perBackend["align"]).toMatchObject({ params: { placer: "a-placer" }, cellRebuild: { options: { quantize: true } } });
  });

  it("survives a remount of the page (config hot reload epoch)", async () => {
    const { rerender } = render(page("placing", null, 0));
    await screen.findByTestId("field-placer");
    await userEvent.selectOptions(screen.getByLabelText("backend"), "fake");
    await userEvent.type(placerField(), "rows");
    rerender(page("placing", null, 1));
    await screen.findByTestId("field-placer");
    expect(screen.getByLabelText("backend")).toHaveValue("fake");
    expect(placerField()).toHaveValue("rows");
  });

  it("is cleared with the design", async () => {
    render(page("placing"));
    await screen.findByTestId("field-placer");
    await userEvent.type(placerField(), "rows");
    expect(getDraft("d1/placing/place")).toBeDefined();
    forgetDesign("d1");
    expect(getDraft("d1/placing/place")).toBeUndefined();
  });
});

describe("netlist text draft", () => {
  function Harness({ children }: { children?: ReactNode }) {
    const model = useNetlistModel("d1", { editable: true });
    return <><NetlistTextPanel model={model} />{children}</>;
  }

  it("saves an edit at once when the editor unmounts inside the debounce, and keeps it until saved", async () => {
    const { unmount } = render(<Harness />);
    const area = await screen.findByLabelText("SPICE netlist");
    fireEvent.change(area, { target: { value: "R1 a b 1k\n" } });
    expect(getNetlistDraft("d1")).toBe("R1 a b 1k\n");
    expect(mocks.putNetlist).not.toHaveBeenCalled();
    unmount();
    expect(mocks.putNetlist).toHaveBeenCalledWith("d1", "R1 a b 1k\n");
    await waitFor(() => expect(getNetlistDraft("d1")).toBeUndefined());
  });

  it("shows the unsaved text again after a remount when the save did not land (reload inside the debounce)", async () => {
    mocks.putNetlist.mockImplementation(() => new Promise(() => undefined)); // never answers
    const { unmount } = render(<Harness />);
    fireEvent.change(await screen.findByLabelText("SPICE netlist"), { target: { value: "R1 a b 2k\n" } });
    unmount();
    render(<Harness />);
    const area = await screen.findByLabelText("SPICE netlist");
    await waitFor(() => expect(area).toHaveValue("R1 a b 2k\n"));
    mocks.putNetlist.mockImplementation(async (_n: string, text: string) => ({ ...state, text }));
    await waitFor(() => expect(mocks.putNetlist).toHaveBeenLastCalledWith("d1", "R1 a b 2k\n"), { timeout: 2000 });
    await waitFor(() => expect(getNetlistDraft("d1")).toBeUndefined());
  });
});
