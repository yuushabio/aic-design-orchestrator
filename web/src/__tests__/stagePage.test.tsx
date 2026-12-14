import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import type { BackendCompat, Design, OpInfo, StageStatus } from "../api/types";
import type { AlgorithmInfo } from "../api/algorithms";

const op: OpInfo = {
  name: "layout.place", domain: "layout", summary: "Place",
  result: {},
  request: {
    type: "object",
    required: ["layout"],
    properties: {
      layout: { type: "object" },
      netlist_path: { type: "string" },
      cell: { type: "string" },
      name: { type: "string" },
      top: { type: "string" },
      pdk: { type: "string" },
      placer: { type: "string", description: "which placer" },
      options: { type: "object" },
    },
  },
};

const mocks = vi.hoisted(() => ({ liveJob: null as Record<string, unknown> | null, plugins: vi.fn(), reloadPlugins: vi.fn(), op: vi.fn(), runStage: vi.fn(), layoutView: vi.fn(), layoutMarkers: vi.fn(), designs: vi.fn().mockResolvedValue([]), stageBackends: vi.fn(), deviceLibrary: vi.fn(), pdks: vi.fn().mockResolvedValue([]), netlist: vi.fn().mockResolvedValue({ detected_pdk: null, text: "" }), jobs: vi.fn().mockResolvedValue([]), clearJobs: vi.fn(), fetchAlgorithms: vi.fn().mockResolvedValue([]), fetchTemplates: vi.fn().mockResolvedValue({ ok: true, messages: [], templates: [] }) }));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../api/algorithms", async (orig) => ({ ...(await orig<typeof import("../api/algorithms")>()), fetchAlgorithms: mocks.fetchAlgorithms }));
vi.mock("../api/templates", async (orig) => ({ ...(await orig<typeof import("../api/templates")>()), fetchTemplates: mocks.fetchTemplates }));
vi.mock("../lib/useJobData", () => ({ useJobData: (jobId: string | null) => ({ jobId, job: mocks.liveJob && mocks.liveJob["id"] === jobId ? mocks.liveJob : null, error: null, stream: { logs: [], logTimes: [], state: null, fraction: 0, message: "", lastSeq: -1, done: false }, artifacts: [], state: "queued", live: true }) }));
vi.mock("../components/OutputPanel", () => ({ OutputPanel: ({ jobId, title }: { jobId: string; title?: string }) => <div data-testid="results-job">{title}:{jobId}</div> }));

import { DesignContext, type DesignCtx } from "../lib/designContext";
import { StagePage } from "../pages/StagePage";

const stages: StageStatus[] = [
  {
    id: "placing", label: "Placing", default_action: "place", state: { status: "idle" },
    actions: [{
      id: "place", label: "Place", op: "layout.place", reads: ["layout"], writes: ["layout"], missing_inputs: [],
      default_backend: "fake",
      backends: [
        { backend: "fake", ok: true, reason: "available", needs_export: false },
        { backend: "align", ok: false, reason: "layout is an AICL session and AICL cannot export it", needs_export: false },
        { backend: "magic", ok: true, reason: "layout is a aicl session: GDS is exported from aicl first", needs_export: true },
        { backend: "native", ok: true, reason: "rebuilds the cell with native from the netlist first", needs_export: false, recreates_cell: true },
        { backend: "aicl-copilot-studio", ok: true, reason: "places the native device library", needs_export: false, uses_library: true },
      ],
    }],
  },
];
const design: Design = {
  name: "d1", pdk: "ihp", top: "inv", netlist: "netlist.sp",
  layout: { kind: "session", canvas: "aicdo_d1", backend: "aicl-copilot-studio" }, stages: {}, created_at: "", updated_at: "",
};

function wrap(children: ReactNode) {
  const ctx: DesignCtx = {
    name: "d1", design, stages, error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn(),
  };
  return <DesignContext.Provider value={ctx}>{children}</DesignContext.Provider>;
}

describe("StagePage", () => {
  beforeEach(() => {
    mocks.plugins.mockReset().mockResolvedValue([]);
    mocks.op.mockReset().mockResolvedValue(op);
    mocks.layoutView.mockReset().mockRejectedValue(new Error("no viewer in tests"));
    HTMLCanvasElement.prototype.getContext = (() => null) as never;
  });

  it("hides the fields the design fills and shows the rest", async () => {
    render(wrap(<StagePage design="d1" stage="placing" action={null} />));
    expect(await screen.findByTestId("field-placer")).toBeInTheDocument();
    expect(screen.getByTestId("field-options")).toBeInTheDocument();
    for (const f of ["layout", "netlist_path", "cell", "name", "top", "pdk"]) {
      expect(screen.queryByTestId(`field-${f}`)).toBeNull();
    }
  });

  it("lists every backend, disabling unusable ones with the reason", async () => {
    render(wrap(<StagePage design="d1" stage="placing" action={null} />));
    await screen.findByTestId("field-placer");
    const align = screen.getByRole("option", { name: /align - unavailable/ }) as HTMLOptionElement;
    expect(align.disabled).toBe(true);
    expect(align.title).toMatch(/cannot export/);
    expect(screen.getByRole("option", { name: /magic \(exports first\)/ })).not.toBeDisabled();
    expect(screen.getByRole("option", { name: /native \(rebuilds cell first\)/ })).not.toBeDisabled();
    expect(screen.getByRole("list", { name: "unavailable backends" })).toHaveTextContent("cannot export it");
    expect(screen.getByRole("option", { name: /^default: fake/ })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: /aicl-copilot-studio \(uses device library\)/ })).not.toBeDisabled();
  });

  it("offers the rebuild checkbox only for a backend that rebuilds, and sends foreign_cell=error when unchecked", async () => {
    mocks.runStage.mockReset().mockResolvedValue({ id: "j1" });
    render(wrap(<StagePage design="d1" stage="placing" action={null} />));
    await screen.findByTestId("field-placer");
    expect(screen.queryByRole("checkbox", { name: /Rebuild the cell/ })).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("backend"), "aicl-copilot-studio");
    expect(screen.queryByRole("checkbox", { name: /Rebuild the cell/ })).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("backend"), "native");
    const box = screen.getByRole("checkbox", { name: "Rebuild the cell with native" });
    expect(box).toBeChecked();
    await userEvent.click(box);
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    expect(mocks.runStage).toHaveBeenCalledTimes(1);
    expect(mocks.runStage.mock.calls[0]![2]).toMatchObject({ backend: "native", params: { foreign_cell: "error" } });
  });

  it("shows the device library on the Cell stage", async () => {
    mocks.deviceLibrary.mockReset().mockResolvedValue({
      producer: "native", pdk: "ihp-sg13g2", cell: "inv", device_cells: 2, instances: 5, labelled: true,
      devices: [{ cell: "nmos_a", model: "sg13_lv_nmos", pins: ["D", "G", "S"], count: 3 }, { cell: "pmos_a", model: "sg13_lv_pmos", pins: ["D", "G", "S"], count: 2 }],
    });
    const cellStages: StageStatus[] = [{
      id: "cell", label: "Cell creation", default_action: "from_netlist", state: { status: "done" },
      actions: [{ id: "from_netlist", label: "From netlist", op: "layout.create_from_netlist", reads: ["netlist"], writes: ["layout"], missing_inputs: [], default_backend: "native", backends: [] }],
    }];
    const lib: Design = { ...design, layout: { kind: "native", run_dir: "/r/native", backend: "native", device_lib: "/r/native/device_lib.json" } };
    const ctx: DesignCtx = { name: "d1", design: lib, stages: cellStages, error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
    render(<DesignContext.Provider value={ctx}><StagePage design="d1" stage="cell" action={null} /></DesignContext.Provider>);
    const el = await screen.findByTestId("device-library");
    expect(el).toHaveTextContent("2 device cells, 5 instances, made by native");
    expect(el).toHaveTextContent("3x nmos_a");
  });

  it("sends no foreign_cell while the rebuild stays checked", async () => {
    mocks.runStage.mockReset().mockResolvedValue({ id: "j2" });
    render(wrap(<StagePage design="d1" stage="placing" action={null} />));
    await screen.findByTestId("field-placer");
    await userEvent.selectOptions(screen.getByLabelText("backend"), "native");
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    expect(mocks.runStage.mock.calls[0]![2].params).not.toHaveProperty("foreign_cell");
  });

  it("shows the layout reference and offers run buttons, and a preview for sessions", async () => {
    render(wrap(<StagePage design="d1" stage="placing" action={null} />));
    await screen.findByTestId("field-placer");
    expect(screen.getByText("canvas aicdo_d1 (aicl-copilot-studio)")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Viewer" })).toHaveAttribute("aria-selected", "true");
    await userEvent.click(screen.getByRole("tab", { name: "Snapshot" }));
    expect(screen.getByRole("button", { name: /Preview/ })).toBeEnabled();
    expect(screen.getByRole("button", { name: /Run stage/ })).toBeEnabled();
    expect(screen.getByRole("button", { name: /Run from here/ })).toBeEnabled();
    expect(screen.getByRole("button", { name: /Run flow/ })).toBeEnabled();
  });
});

describe("PDK awareness", () => {
  const cellOp: OpInfo = { name: "layout.create_from_netlist", domain: "layout", summary: "Create", result: {}, request: { type: "object", properties: { name: { type: "string" }, options: { type: "object" } } } };
  const cellStages = (backends: BackendCompat[]): StageStatus[] => [{
    id: "cell", label: "Cell creation", default_action: "from_netlist", state: { status: "idle" },
    actions: [{ id: "from_netlist", label: "From netlist", op: "layout.create_from_netlist", reads: ["netlist"], writes: ["layout"], missing_inputs: [], default_backend: "fake", backends }],
  }];
  const ok = { backend: "fake", ok: true, reason: "available", needs_export: false };
  const noSky = { backend: "ihponly", ok: false, reason: "does not support sky130A", needs_export: false };
  const pdkInfos = [
    { name: "ihp-sg13g2", description: "", root: "/p", installed: true, default: true, drc_variants: [] },
    { name: "sky130A", description: "", root: "/s", installed: true, default: false, drc_variants: [] },
  ];
  const wrapCell = (backends: BackendCompat[], d: Design = { ...design, layout: null, netlist_name: "amp.cir" }) => {
    const ctx: DesignCtx = { name: "d1", design: d, stages: cellStages(backends), error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
    return <DesignContext.Provider value={ctx}><StagePage design="d1" stage="cell" action={null} /></DesignContext.Provider>;
  };
  beforeEach(() => {
    mocks.op.mockReset().mockResolvedValue(cellOp);
    mocks.pdks.mockReset().mockResolvedValue(pdkInfos);
    mocks.netlist.mockReset().mockResolvedValue({ text: "", diagnostics: [], devices: [], detected_pdk: "sky130A" });
    mocks.stageBackends.mockReset().mockResolvedValue([ok, { ...noSky, reason: "does not support ihp-sg13g2" }]);
    mocks.runStage.mockReset().mockResolvedValue({ id: "j9", state: "queued" });
  });

  it("disables a backend that does not support the process and says why, in the list too", async () => {
    render(wrapCell([ok, noSky]));
    const opt = (await screen.findByRole("option", { name: /ihponly - unavailable: does not support sky130A/ })) as HTMLOptionElement;
    expect(opt.disabled).toBe(true);
    expect(opt.title).toBe("does not support sky130A");
    const li = screen.getByRole("list", { name: "unavailable backends" }).querySelector("li") as HTMLElement;
    expect(li).toHaveTextContent("ihponly: does not support sky130A");
    expect(li.dataset["reason"]).toBe("pdk");
  });

  it("shows the original name of the uploaded netlist in the Inputs card", async () => {
    render(wrapCell([ok]));
    expect(await screen.findByText("amp.cir")).toBeInTheDocument();
    expect(screen.queryByText("netlist.sp")).toBeNull();
  });

  it("defaults the process to the netlist's, re-asks the backends for a picked one and sends it", async () => {
    render(wrapCell([ok, noSky]));
    expect(await screen.findByRole("option", { name: "default (sky130A, from netlist)" })).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("process"), "ihp-sg13g2");
    await waitFor(() => expect(mocks.stageBackends).toHaveBeenCalledWith("d1", "cell", { action: "from_netlist", pdk: "ihp-sg13g2" }));
    expect(await screen.findByRole("option", { name: /ihponly - unavailable: does not support ihp-sg13g2/ })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage.mock.calls[0]![2]).toMatchObject({ action: "from_netlist", params: { pdk: "ihp-sg13g2" } });
  });

  it("sends no pdk when the default is kept, and labels the design PDK when the netlist names none", async () => {
    mocks.netlist.mockResolvedValue({ text: "", diagnostics: [], devices: [], detected_pdk: null });
    render(wrapCell([ok]));
    expect(await screen.findByRole("option", { name: "default (ihp, design PDK)" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage.mock.calls[0]![2].params).not.toHaveProperty("pdk");
  });
});

describe("Cell rebuild options", () => {
  // what GET /backends/{align,native}/algorithms?kind=cell answer (ALIGN's `quantize` is "Snap devices to the grid")
  const alignCell: AlgorithmInfo[] = [{
    name: "primitives", label: "ALIGN primitives", description: "ALIGN builds the primitives of the netlist", default: true, available: true,
    options_schema: { type: "object", properties: { quantize: { type: "boolean", title: "Snap devices to the grid", description: "snap w and nf to the grid", default: false }, pdk_dir: { type: "string", description: "PDK directory" } } },
  }];
  const nativeCell: AlgorithmInfo[] = [{
    name: "ihp_pcells", label: "IHP PCells", description: "IHP SG13G2 PCells", default: true, available: true,
    options_schema: { type: "object", properties: { lvs_drawn_w: { type: "boolean", title: "IHP PCells: LVS uses the drawn W", default: false } } },
  }];
  const byBackend = (backend: string, kind: string) => Promise.resolve(kind !== "cell" ? [] : backend === "align" ? alignCell : backend === "native" ? nativeCell : []);
  const placeStages: StageStatus[] = [{
    id: "placing", label: "Placing", default_action: "place", state: { status: "idle" },
    actions: [{
      id: "place", label: "Place", op: "layout.place", reads: ["layout"], writes: ["layout"], missing_inputs: [], default_backend: "native",
      backends: [
        { backend: "native", ok: true, reason: "places the native device library", needs_export: false, uses_library: true },
        { backend: "align", ok: true, reason: "rebuilds the cell with align from the netlist first", needs_export: false, recreates_cell: true },
      ],
    }],
  }];
  const nativeLib: Design = { ...design, layout: { kind: "native", run_dir: "/r/native", backend: "native", device_lib: "/r/native/device_lib.json" } };
  const wrapWith = (stages: StageStatus[], stage: string, d: Design = nativeLib, last?: Record<string, unknown>) => {
    const withLast = last ? stages.map((s) => ({ ...s, state: { ...s.state, action: s.default_action, params: last } })) : stages;
    const ctx: DesignCtx = { name: "d1", design: d, stages: withLast, error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
    return <DesignContext.Provider value={ctx}><StagePage design="d1" stage={stage} action={null} /></DesignContext.Provider>;
  };
  beforeEach(() => {
    mocks.plugins.mockReset().mockResolvedValue([]);
    mocks.op.mockReset().mockResolvedValue(op);
    mocks.layoutView.mockReset().mockRejectedValue(new Error("no viewer in tests"));
    mocks.fetchAlgorithms.mockReset().mockImplementation(byBackend);
    mocks.fetchTemplates.mockReset().mockResolvedValue({ ok: true, messages: [], templates: [] });
    mocks.runStage.mockReset().mockResolvedValue({ id: "j3", state: "queued" });
    HTMLCanvasElement.prototype.getContext = (() => null) as never;
  });

  it("shows the rebuilding backend's cell options only while the rebuild is on, and sends them as cell_options", async () => {
    render(wrapWith(placeStages, "placing"));
    await screen.findByTestId("field-placer");
    // native places the library: no rebuild, no rebuild options
    expect(screen.queryByTestId("group-cell-rebuild")).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("backend"), "align");
    const group = await screen.findByTestId("group-cell-rebuild");
    expect(group).toHaveTextContent("Cell rebuild options (align)");
    expect(mocks.fetchAlgorithms).toHaveBeenCalledWith("align", "cell", "ihp");
    // the checkbox sits under the rebuild checkbox, with the schema default (off)
    const rebuildBox = screen.getByRole("checkbox", { name: "Rebuild the cell with align" });
    const snap = within(group).getByRole("checkbox", { name: "Snap devices to the grid" });
    expect(rebuildBox.compareDocumentPosition(snap) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(snap).not.toBeChecked();
    expect(within(group).getByRole("option", { name: "ALIGN primitives (default)" })).toBeInTheDocument();
    // nothing set: no cell_options in the request
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalledTimes(1));
    expect(mocks.runStage.mock.calls[0]![2].params).not.toHaveProperty("cell_options");
    expect(mocks.runStage.mock.calls[0]![2].params).not.toHaveProperty("foreign_cell");
    // snapping on: the rebuild's options travel as the stage param cell_options, not as the placer's options
    await userEvent.click(snap);
    expect(snap).toBeChecked();
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalledTimes(2));
    expect(mocks.runStage.mock.calls[1]![2]).toMatchObject({ backend: "align", params: { cell_options: { quantize: true } } });
    expect(mocks.runStage.mock.calls[1]![2].params).not.toHaveProperty("options");
    // rebuild off: the options go away and the run refuses the rebuild instead
    await userEvent.click(rebuildBox);
    expect(screen.queryByTestId("group-cell-rebuild")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalledTimes(3));
    expect(mocks.runStage.mock.calls[2]![2].params).toMatchObject({ foreign_cell: "error" });
    expect(mocks.runStage.mock.calls[2]![2].params).not.toHaveProperty("cell_options");
  });

  it("starts from the cell_options of the last run and keeps them out of the placer's parameters", async () => {
    render(wrapWith(placeStages, "placing", nativeLib, { placer: "rows", cell_options: { quantize: true }, foreign_cell: "rebuild" }));
    await screen.findByTestId("field-placer");
    await userEvent.selectOptions(screen.getByLabelText("backend"), "align");
    const group = await screen.findByTestId("group-cell-rebuild");
    expect(within(group).getByRole("checkbox", { name: "Snap devices to the grid" })).toBeChecked();
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage.mock.calls[0]![2].params).toEqual({ placer: "rows", cell_options: { quantize: true } });
  });

  it("Cell creation switches to ALIGN's cell options (Snap devices to the grid) when align is picked", async () => {
    const cellOp: OpInfo = { name: "layout.create_from_netlist", domain: "layout", summary: "Create", result: {}, request: { type: "object", properties: { name: { type: "string" }, options: { type: "object" } } } };
    mocks.op.mockResolvedValue(cellOp);
    const cellStages: StageStatus[] = [{
      id: "cell", label: "Cell creation", default_action: "from_netlist", state: { status: "idle" },
      actions: [{
        id: "from_netlist", label: "From netlist", op: "layout.create_from_netlist", reads: ["netlist"], writes: ["layout"], missing_inputs: [], default_backend: "native",
        backends: [{ backend: "native", ok: true, reason: "IHP PCells", needs_export: false }, { backend: "align", ok: true, reason: "ALIGN primitives", needs_export: false }],
      }],
    }];
    // ALIGN lists its examples as templates (generator.list_templates), but its cell creation runs from the netlist:
    // Cell creation must show its cell generators, not a template picker
    mocks.fetchTemplates.mockImplementation((backend: string) => Promise.resolve(backend === "align"
      ? { ok: true, messages: ["3 examples"], templates: [{ name: "integrating_amp_ihp", description: "ALIGN example", pdks: ["ihpsg13g2"] }] }
      : { ok: true, messages: [], templates: [] }));
    render(wrapWith(cellStages, "cell", { ...design, layout: null }));
    // the project default (native) shows native's options
    expect(await screen.findByRole("checkbox", { name: "IHP PCells: LVS uses the drawn W" })).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: "Snap devices to the grid" })).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("backend"), "align");
    await waitFor(() => expect(mocks.fetchAlgorithms).toHaveBeenCalledWith("align", "cell", "ihp"));
    const snap = await screen.findByRole("checkbox", { name: "Snap devices to the grid" });
    expect(screen.queryByRole("checkbox", { name: "IHP PCells: LVS uses the drawn W" })).toBeNull();
    expect(screen.getByTestId("group-picker")).toHaveTextContent("Cell generator");
    expect(screen.queryByLabelText("template")).toBeNull();
    expect(screen.getByLabelText("cell")).toHaveValue("primitives");
    expect(screen.queryByTestId("group-cell-rebuild")).toBeNull(); // Cell creation itself has no rebuild
    await userEvent.click(snap);
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage).toHaveBeenCalledWith("d1", "cell", { action: "from_netlist", backend: "align", params: { options: { quantize: true } } });
  });

  it("Cell creation keeps the template picker for a template-driven backend (bag), not the cell generators", async () => {
    const cellOp: OpInfo = { name: "layout.create_from_netlist", domain: "layout", summary: "Create", result: {}, request: { type: "object", properties: { name: { type: "string" }, options: { type: "object" } } } };
    mocks.op.mockResolvedValue(cellOp);
    const bagTpl = { name: "data/inv.yaml", description: "inverter", pdks: ["ihp-sg13g2"] };
    mocks.fetchTemplates.mockImplementation((backend: string) => Promise.resolve(backend === "bag"
      ? { ok: true, messages: ["1 template"], templates: [bagTpl], template_driven: true, template_files: [".yaml"] }
      : { ok: true, messages: [], templates: [] }));
    const bagCell: AlgorithmInfo[] = [{ name: "data/inv.yaml", label: "data/inv.yaml", description: "", options_schema: { type: "object", properties: {}, "x-request": { specs_file: "/ws/data/inv.yaml" } }, default: true, available: true }];
    mocks.fetchAlgorithms.mockImplementation((backend: string, kind: string) => Promise.resolve(kind !== "cell" ? [] : backend === "bag" ? bagCell : backend === "align" ? alignCell : []));
    const cellStages: StageStatus[] = [{
      id: "cell", label: "Cell creation", default_action: "from_netlist", state: { status: "idle" },
      actions: [{
        id: "from_netlist", label: "From netlist", op: "layout.create_from_netlist", reads: ["netlist"], writes: ["layout"], missing_inputs: [], default_backend: "bag",
        backends: [{ backend: "bag", ok: true, reason: "BAG template", needs_export: false, template_driven: true }, { backend: "align", ok: true, reason: "ALIGN primitives", needs_export: false }],
      }],
    }];
    render(wrapWith(cellStages, "cell", { ...design, layout: null }));
    const tplSelect = await screen.findByLabelText("template");
    await waitFor(() => expect(tplSelect).toHaveValue("data/inv.yaml"));
    expect(screen.queryByLabelText("cell")).toBeNull();
    expect(screen.queryByRole("checkbox", { name: "Snap devices to the grid" })).toBeNull();
    // and back to align: generators again, no template
    await userEvent.selectOptions(screen.getByLabelText("backend"), "align");
    expect(await screen.findByRole("checkbox", { name: "Snap devices to the grid" })).toBeInTheDocument();
    expect(screen.queryByLabelText("template")).toBeNull();
  });

  describe("Cell creation from the Netlist stage's template", () => {
    const bagTpl = { name: "/ws/specs/ota_5t/gen.yaml", label: "ota_5t", package: "aicdo_bag_analog", description: "ota", pdks: ["ihp-sg13g2"] };
    const origin = { op: "netlist.from_template", backend: "bag", template: "/ws/specs/ota_5t/gen.yaml", params: { seg_in: 6 }, job: "j9", sha256: "ab" };
    const setup = () => {
      const cellOp: OpInfo = { name: "layout.create_from_netlist", domain: "layout", summary: "Create", result: {}, request: { type: "object", properties: { name: { type: "string" }, options: { type: "object" } } } };
      mocks.op.mockResolvedValue(cellOp);
      mocks.fetchTemplates.mockImplementation(() => Promise.resolve({ ok: true, messages: ["1 template"], templates: [bagTpl], template_driven: true, template_files: [".yaml"] }));
      mocks.fetchAlgorithms.mockImplementation(() => Promise.resolve([]));
      const cellStages: StageStatus[] = [{
        id: "cell", label: "Cell creation", default_action: "from_netlist", state: { status: "idle" },
        actions: [{
          id: "from_netlist", label: "From netlist", op: "layout.create_from_netlist", reads: ["netlist"], writes: ["layout"], missing_inputs: [], default_backend: "bag",
          backends: [{ backend: "bag", ok: true, reason: "BAG template", needs_export: false, template_driven: true }],
        }],
      }];
      return cellStages;
    };

    it("shows the template as a read-only line, sends none, and reveals the picker on override", async () => {
      const cellStages = setup();
      render(wrapWith(cellStages, "cell", { ...design, layout: null, netlist_origin: origin }));
      const line = await screen.findByTestId("cell-template-origin");
      expect(line).toHaveTextContent("Template: ota_5t with 1 parameter, from the Netlist stage (job j9)");
      expect(screen.queryByLabelText("template")).toBeNull();
      await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
      await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
      const sent = mocks.runStage.mock.calls.at(-1)![2].params.options ?? {};
      expect(sent.specs_file).toBeUndefined();
      expect(sent.params).toBeUndefined();
      // the override: the picker appears, with a warning
      await userEvent.click(screen.getByTestId("cell-template-override"));
      expect(await screen.findByLabelText("template")).toBeInTheDocument();
      expect(screen.getByTestId("cell-template-override-note")).toHaveTextContent("overrides the template of the Netlist stage");
      expect(screen.queryByTestId("cell-template-origin")).toBeNull();
    });

    it("shows the picker as before when the netlist did not come from a template", async () => {
      const cellStages = setup();
      render(wrapWith(cellStages, "cell", { ...design, layout: null, netlist_origin: null }));
      expect(await screen.findByLabelText("template")).toBeInTheDocument();
      expect(screen.queryByTestId("cell-template-origin")).toBeNull();
      expect(screen.queryByTestId("cell-template-override-note")).toBeNull();
    });
  });
  it("offers a mode select: a template, or a generator that needs none (one cell per device)", async () => {
    const cellOp: OpInfo = { name: "layout.create_from_netlist", domain: "layout", summary: "Create", result: {}, request: { type: "object", properties: { name: { type: "string" }, options: { type: "object" } } } };
    mocks.op.mockResolvedValue(cellOp);
    const tplInfo = { name: "data/inv.yaml", description: "inverter", pdks: ["ihp-sg13g2"] };
    mocks.fetchTemplates.mockImplementation(() => Promise.resolve({ ok: true, messages: [], templates: [tplInfo], template_driven: true, template_files: [".yaml"] }));
    const algs: AlgorithmInfo[] = [
      { name: "data/inv.yaml", label: "data/inv.yaml", description: "", options_schema: { type: "object", properties: {}, "x-request": { specs_file: "/ws/data/inv.yaml" } }, default: true, available: true },
      { name: "devices", label: "Devices (one cell per device)", description: "one cell per device", options_schema: { type: "object", properties: { snap_l: { type: "boolean", default: false, title: "Snap the gate length" } }, "x-request": { mode: "devices" } }, default: false, available: true },
    ];
    mocks.fetchAlgorithms.mockImplementation((_b: string, kind: string) => Promise.resolve(kind === "cell" ? algs : []));
    const cellStages: StageStatus[] = [{
      id: "cell", label: "Cell creation", default_action: "from_netlist", state: { status: "idle" },
      actions: [{
        id: "from_netlist", label: "From netlist", op: "layout.create_from_netlist", reads: ["netlist"], writes: ["layout"], missing_inputs: [], default_backend: "tpl",
        backends: [{ backend: "tpl", ok: true, reason: "template", needs_export: false, template_driven: true }],
      }],
    }];
    render(wrapWith(cellStages, "cell", { ...design, layout: null }));
    const mode = await screen.findByLabelText("cell mode");
    expect(mode).toHaveValue("");
    expect(await screen.findByLabelText("template")).toBeInTheDocument();
    await userEvent.selectOptions(mode, "devices");
    await waitFor(() => expect(screen.queryByLabelText("template")).toBeNull());
    await userEvent.click(await screen.findByRole("checkbox", { name: "Snap the gate length" }));
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    const call = mocks.runStage.mock.calls.at(-1)!;
    expect(call[2].params.options).toEqual({ mode: "devices", snap_l: true });
  });
});

describe("Stage template on the stage page", () => {
  beforeEach(() => {
    mocks.plugins.mockReset().mockResolvedValue([]);
    mocks.op.mockReset().mockResolvedValue(op);
    mocks.layoutView.mockReset().mockRejectedValue(new Error("no viewer in tests"));
    HTMLCanvasElement.prototype.getContext = (() => null) as never;
  });

  it("renders header, inputs, configuration, run bar and results in that order, backend first in configuration", async () => {
    render(wrap(<StagePage design="d1" stage="placing" action={null} />));
    await screen.findByTestId("field-placer");
    const slots = [...screen.getByTestId("stage-template").querySelectorAll(":scope > [data-slot]")].map((e) => e.getAttribute("data-slot"));
    expect(slots).toEqual(["header", "inputs", "configuration", "run", "results"]);
    const conf = screen.getByTestId("configuration");
    const backend = conf.querySelector("#stage-backend")!;
    const placer = screen.getByTestId("field-placer");
    expect(backend.compareDocumentPosition(placer) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByTestId("advanced")).toContainElement(screen.getByTestId("field-options"));
    expect(screen.getByRole("group", { name: "run" })).toHaveTextContent("Place on fake");
    expect(screen.getByTestId("results")).toHaveTextContent("No run of place yet");
  });

  it("shows the newest run of this action from the history, and lists the stage history", async () => {
    const vStages: StageStatus[] = [{
      id: "verification", label: "Verification", default_action: "drc", state: { status: "failed", action: "lvs", last_job: "j-lvs", backend: "klayout" },
      actions: ["drc", "lvs"].map((a) => ({ id: a, label: a.toUpperCase(), op: `verify.${a}`, reads: ["layout"], writes: [], missing_inputs: [], default_backend: "klayout", backends: [{ backend: "klayout", ok: true, reason: "available", needs_export: false }] })),
    }];
    const mk = (id: string, action: string, t: string) => ({ id, op: `verify.${action}`, backend: "klayout", state: "succeeded", request: { _stage: { design: "d1", stage: "verification", action } }, run_dir: "", events: [], result: null, error: null, created_at: t, started_at: t, finished_at: t });
    mocks.jobs.mockReset().mockResolvedValue([mk("j-drc", "drc", "2026-01-01T00:00:01Z"), mk("j-lvs", "lvs", "2026-01-01T00:00:02Z"), { ...mk("j-x", "drc", "2026-01-01T00:00:03Z"), request: { _stage: { design: "other", stage: "verification", action: "drc" } } }]);
    mocks.op.mockReset().mockResolvedValue({ name: "verify.drc", domain: "verify", summary: "DRC", result: {}, request: { type: "object", properties: { deck: { type: "string" } } } });
    const ctx: DesignCtx = { name: "d1", design: { ...design, layout: null }, stages: vStages, error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
    render(<DesignContext.Provider value={ctx}><StagePage design="d1" stage="verification" action={null} /></DesignContext.Provider>);
    expect(await screen.findByText("Results:j-drc")).toBeInTheDocument();
    const hist = screen.getByRole("table", { name: "stage history" });
    expect(hist.querySelectorAll("tbody tr")).toHaveLength(2);
    expect(screen.getByTestId("last-run")).toHaveTextContent("lvs on klayout");
    await userEvent.click(within(hist).getByRole("link", { name: "j-lvs" }));
    expect(await screen.findByText("Results (lvs):j-lvs")).toBeInTheDocument();
  });

  it("lists the DRC violations as soon as the run finishes, even when the history list still says it is running", async () => {
    const vStages: StageStatus[] = [{
      id: "verification", label: "Verification", default_action: "drc", state: { status: "done", action: "drc", last_job: "j-drc", backend: "klayout" },
      actions: [{ id: "drc", label: "DRC", op: "verify.drc", reads: ["layout"], writes: [], missing_inputs: [], default_backend: "klayout", backends: [{ backend: "klayout", ok: true, reason: "available", needs_export: false }] }],
    }];
    const stamp = "2026-01-01T00:00:01Z";
    const job = (state: string) => ({ id: "j-drc", op: "verify.drc", backend: "klayout", state, request: { _stage: { design: "d1", stage: "verification", action: "drc" } }, run_dir: "", events: [], result: state === "succeeded" ? { ok: true, violations: 3, categories: { "M2.b": 3 } } : null, error: null, created_at: stamp, started_at: stamp, finished_at: state === "succeeded" ? stamp : null });
    mocks.jobs.mockReset().mockResolvedValue([job("running")]); // the list was read before the job was recorded as done
    mocks.liveJob = job("succeeded");
    mocks.layoutView.mockReset().mockRejectedValue(new Error("no viewer"));
    mocks.layoutMarkers.mockReset().mockResolvedValue({
      job: "j-drc", file: "r.lyrdb", top_cell: "TOP", truncated: false,
      categories: [{ name: "M2.b", description: "5.17. M2.b: Min. Metal2 space: 0.21 um.", title: "Min. Metal2 space", limit: "0.21 um", count: 3, items: [] }],
    });
    mocks.op.mockReset().mockResolvedValue({ name: "verify.drc", domain: "verify", summary: "DRC", result: {}, request: { type: "object", properties: {} } });
    const ctx: DesignCtx = { name: "d1", design, stages: vStages, error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
    try {
      render(<DesignContext.Provider value={ctx}><StagePage design="d1" stage="verification" action={null} /></DesignContext.Provider>);
      const panel = await screen.findByTestId("drc-results");
      await waitFor(() => expect(within(panel).getByTestId("rule-M2.b")).toHaveTextContent("Min. Metal2 space"));
      expect(mocks.layoutMarkers).toHaveBeenCalledWith("d1", "j-drc");
    } finally { mocks.liveJob = null; }
  });

  it("History has a Clear history action scoped to this design and stage, previewed before it deletes", async () => {
    const vStages: StageStatus[] = [{
      id: "verification", label: "Verification", default_action: "drc", state: { status: "done", action: "drc", last_job: "j-drc", backend: "klayout" },
      actions: [{ id: "drc", label: "DRC", op: "verify.drc", reads: ["layout"], writes: [], missing_inputs: [], default_backend: "klayout", backends: [{ backend: "klayout", ok: true, reason: "available", needs_export: false }] }],
    }];
    const mk = (id: string, t: string) => ({ id, op: "verify.drc", backend: "klayout", state: "succeeded", request: { _stage: { design: "d1", stage: "verification", action: "drc" } }, run_dir: "", events: [], result: null, error: null, created_at: t, started_at: t, finished_at: t });
    mocks.jobs.mockReset().mockResolvedValue([mk("j-old", "2026-01-01T00:00:01Z"), mk("j-drc", "2026-01-01T00:00:02Z")]);
    mocks.op.mockReset().mockResolvedValue({ name: "verify.drc", domain: "verify", summary: "DRC", result: {}, request: { type: "object", properties: {} } });
    mocks.clearJobs.mockReset().mockImplementation((body: { dry_run?: boolean }) => Promise.resolve({
      dry_run: Boolean(body.dry_run), deleted: ["j-old"], skipped: [{ id: "j-drc", reason: "in use by design d1: last verification job" }], bytes: 512,
    }));
    const refresh = vi.fn();
    const ctx: DesignCtx = { name: "d1", design: { ...design, layout: null }, stages: vStages, error: null, refresh, flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
    render(<DesignContext.Provider value={ctx}><StagePage design="d1" stage="verification" action={null} /></DesignContext.Provider>);
    const hist = await screen.findByRole("region", { name: "History" });
    await userEvent.click(within(hist).getByRole("button", { name: "Clear history" }));
    const dialog = screen.getByRole("dialog", { name: "Clear Verification history" });
    await waitFor(() => expect(mocks.clearJobs).toHaveBeenCalledWith({ design: "d1", stage: "verification", dry_run: true }));
    expect(await within(dialog).findByRole("status")).toHaveTextContent("1 job (512 B) will be deleted");
    expect(within(dialog).getByRole("list", { name: "kept jobs" })).toHaveTextContent("j-drc: in use by design d1: last verification job");
    await userEvent.click(within(dialog).getByTestId("clear-confirm"));
    await waitFor(() => expect(mocks.clearJobs).toHaveBeenLastCalledWith({ design: "d1", stage: "verification" }));
    await waitFor(() => expect(refresh).toHaveBeenCalled());
    expect(within(dialog).getByRole("status")).toHaveTextContent("Deleted 1 job");
  });

  it("Verification: a verdict card under the header names the shown run's outcome and keeps the latest run per backend", async () => {
    const why = "'open aicdo_d1': no canvas aicdo_d1 (ls canvases)";
    const vStages: StageStatus[] = [{
      id: "verification", label: "Verification", default_action: "drc", state: { status: "failed", action: "drc", last_job: "j-b", backend: "b" },
      actions: ["drc", "lvs"].map((a) => ({ id: a, label: a.toUpperCase(), op: `verify.${a}`, reads: ["layout"], writes: [], missing_inputs: [], default_backend: "a", backends: [{ backend: "a", ok: true, reason: "available", needs_export: false }] })),
    }];
    const mk = (id: string, backend: string, t: string, result: Record<string, unknown>, state = "succeeded") => ({ id, op: "verify.drc", backend, state, request: { _stage: { design: "d1", stage: "verification", action: "drc" } }, run_dir: "", events: [], result, error: null, created_at: t, started_at: t, finished_at: t });
    mocks.jobs.mockReset().mockResolvedValue([
      mk("j-a", "a", "2026-01-01T00:00:01Z", { ok: true, violations: 0, categories: {}, deck_variant: "default" }),
      mk("j-b", "b", "2026-01-01T00:00:02Z", { ok: false, messages: [why], violations: null }, "failed"),
    ]);
    mocks.op.mockReset().mockResolvedValue({ name: "verify.drc", domain: "verify", summary: "DRC", result: {}, request: { type: "object", properties: {} } });
    const ctx: DesignCtx = { name: "d1", design: { ...design, layout: null }, stages: vStages, error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
    render(<DesignContext.Provider value={ctx}><StagePage design="d1" stage="verification" action={null} /></DesignContext.Provider>);
    expect(await screen.findByText("Results:j-b")).toBeInTheDocument();
    const slots = [...screen.getByTestId("stage-template").querySelectorAll(":scope > [data-slot]")].map((e) => e.getAttribute("data-slot"));
    expect(slots.slice(0, 3)).toEqual(["header", "verdict", "inputs"]);
    const banner = screen.getByTestId("verdict-banner");
    await waitFor(() => expect(banner).toHaveTextContent(`Failed: ${why}`));
    expect(banner).not.toHaveTextContent(/not reported/);
    const table = screen.getByRole("table", { name: "DRC results per backend" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((r) => r.textContent)).toEqual([expect.stringContaining("Failed:"), expect.stringContaining("DRC clean: 0 violations (a, deck default)")]);
    await userEvent.click(rows[1]!);
    expect(await screen.findByText("Results:j-a")).toBeInTheDocument();
    expect(screen.getByTestId("verdict-banner")).toHaveTextContent("DRC clean: 0 violations (a, deck default)");
  });
});

describe("Verification form and banner", () => {
  const verification = (backends: BackendCompat[]): StageStatus[] => [{
    id: "verification", label: "Verification", default_action: "drc", state: { status: "idle" },
    actions: ["drc", "lvs"].map((a) => ({ id: a, label: a.toUpperCase(), op: `verify.${a}`, reads: ["layout"], writes: [], missing_inputs: [], default_backend: "klayout", backends })),
  }];
  const ctxFor = (st: StageStatus[]): DesignCtx => ({ name: "d1", design: { ...design, layout: null }, stages: st, error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() });
  const lvsOp: OpInfo = { name: "verify.lvs", domain: "verify", summary: "LVS", result: {}, request: { type: "object", properties: { options: { type: "object" } } } };
  beforeEach(() => {
    mocks.liveJob = null;
    mocks.plugins.mockReset().mockResolvedValue([]);
    mocks.layoutView.mockReset().mockRejectedValue(new Error("no viewer in tests"));
    mocks.jobs.mockReset().mockResolvedValue([]);
    HTMLCanvasElement.prototype.getContext = (() => null) as never;
  });

  it("offers a backend's declared boolean option as a checkbox and sends it in options", async () => {
    const strict = { type: "object", properties: { strict: { type: "boolean", title: "Strict LVS", description: "No implicit net joins" } } } as never;
    mocks.op.mockReset().mockResolvedValue(lvsOp);
    mocks.runStage.mockReset().mockResolvedValue({ id: "j1", backend: "klayout" });
    const st = verification([{ backend: "klayout", ok: true, reason: "available", needs_export: false, options_schema: strict }, { backend: "aicl-copilot-studio", ok: true, reason: "available", needs_export: false }]);
    render(<DesignContext.Provider value={ctxFor(st)}><StagePage design="d1" stage="verification" action="lvs" /></DesignContext.Provider>);
    const box = await screen.findByRole("checkbox", { name: /Strict LVS/ });
    expect(box).not.toBeChecked();
    await userEvent.click(box);
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    expect(mocks.runStage.mock.calls[0]![2]).toMatchObject({ params: { options: { strict: true } } });
    await userEvent.selectOptions(screen.getByLabelText("backend"), "aicl-copilot-studio");
    expect(screen.queryByRole("checkbox", { name: /Strict LVS/ })).toBeNull(); // aicl declares no such option
  });

  it("takes the banner's verdict from the check job, not from the flow job that started it", async () => {
    mocks.op.mockReset().mockResolvedValue(lvsOp);
    mocks.runStage.mockReset().mockResolvedValue({ id: "flow-1", backend: "" });
    const stamp = "2026-01-01T00:00:01Z";
    const check = { id: "j-lvs", op: "verify.lvs", backend: "klayout", state: "succeeded", request: { _stage: { design: "d1", stage: "verification", action: "lvs" } }, run_dir: "", events: [], result: { ok: true, match: false, mismatches: [] }, error: null, created_at: stamp, started_at: stamp, finished_at: stamp };
    mocks.jobs.mockResolvedValue([check]);
    mocks.liveJob = { id: "flow-1", op: "flow", backend: "", state: "succeeded", request: {}, run_dir: "", events: [], result: { ok: true }, error: null, created_at: stamp, started_at: stamp, finished_at: stamp };
    const st = verification([{ backend: "klayout", ok: true, reason: "available", needs_export: false }]);
    render(<DesignContext.Provider value={ctxFor(st)}><StagePage design="d1" stage="verification" action="lvs" /></DesignContext.Provider>);
    await screen.findByText("Results:j-lvs");
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    expect(await screen.findByText("Results:flow-1")).toBeInTheDocument(); // the flow is the shown job...
    const banner = screen.getByTestId("verdict-banner");
    expect(banner).toHaveTextContent("LVS: netlists do not match"); // ...but the verdict is the check job's
    expect(banner).not.toHaveTextContent(/Succeeded/);
  });
});
