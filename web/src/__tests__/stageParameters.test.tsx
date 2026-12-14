import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { BackendCompat, Constraints, Design, JsonSchema, OpInfo, StageStatus } from "../api/types";
import type { AlgorithmInfo } from "../api/algorithms";
import { lastFor } from "../pages/StagePage";
import { onlyOptionsIn, onlyOptionsOf } from "../lib/algorithms";
import { notAsked } from "../lib/stages";

/**
 * Configuration > Parameters holds what the selected backend (or algorithm, or plugin) declares for the action, and
 * nothing else. The schemas below are shaped as the server sends them; the page knows no backend.
 */

// the request schema of the ops as the server sends it: the constraints of the request are filled from the design
// (`x-filled-by`), and two fields are taken by some backends only (`x-feature`)
const constraintsField: JsonSchema = {
  "x-filled-by": "design", anyOf: [{ type: "object", properties: {
    symmetry_pairs: { type: "array", items: { type: "object" }, title: "Symmetry Pairs" },
    ordering: { type: "array", items: { type: "object" }, title: "Ordering" },
    matching_groups: { type: "array", items: { type: "object" }, title: "Matching Groups" },
  } }, { type: "null" }],
};
const cellOp: OpInfo = { name: "layout.create_from_netlist", domain: "layout", summary: "Create", result: {}, request: { type: "object", properties: {
  name: { type: "string" }, constraints: constraintsField, out_dir: { type: "string" }, options: { type: "object" },
} } };
const placeOp: OpInfo = { name: "layout.place", domain: "layout", summary: "Place", result: {}, request: { type: "object", properties: {
  placer: { type: "string" }, constraints: constraintsField,
  dump_problem: { type: "boolean", title: "Dump Problem", "x-feature": "dump_problem" },
  fallback_placement: { type: "string", "x-filled-by": "engine" },
  options: { type: "object" },
} } };

const mocks = vi.hoisted(() => ({
  op: vi.fn(), runStage: vi.fn(), fetchAlgorithms: vi.fn(), designs: vi.fn().mockResolvedValue([]), pdks: vi.fn().mockResolvedValue([]), stageBackends: vi.fn(), jobs: vi.fn().mockResolvedValue([]),
  netlist: vi.fn(), plugins: vi.fn().mockResolvedValue([]), layoutView: vi.fn(), deviceLibrary: vi.fn().mockResolvedValue(null), setConstraints: vi.fn(), stageAlgorithms: vi.fn(),
  fetchTemplates: vi.fn().mockResolvedValue({ ok: true, messages: [], templates: [] }),
}));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../api/algorithms", async (orig) => ({ ...(await orig<typeof import("../api/algorithms")>()), fetchAlgorithms: mocks.fetchAlgorithms }));
vi.mock("../api/templates", async (orig) => ({ ...(await orig<typeof import("../api/templates")>()), fetchTemplates: mocks.fetchTemplates }));
vi.mock("../lib/useJobData", () => ({ useJobData: (jobId: string | null) => ({ jobId, job: null, error: null, stream: { logs: [], logTimes: [], state: null, fraction: 0, message: "", lastSeq: -1, done: false }, artifacts: [], state: "queued", live: true }) }));

import { DesignContext, type DesignCtx } from "../lib/designContext";
import { StagePage } from "../pages/StagePage";

const devs = (min: number): JsonSchema => ({ type: "array", items: { type: "string" }, minItems: min, title: "Devices", "x-widget": "names", "x-names": "devices" });
const dev = (title: string): JsonSchema => ({ type: "string", title, "x-widget": "names", "x-names": "devices" });
/** What `constraint_fields(["matching_groups"], styles=..., path=...)` emits. */
const groupsField = (styles: string[], path: boolean): JsonSchema => ({
  type: "array", title: "Device groups", "x-widget": "rows", "x-bind": "constraints.matching_groups", "x-advanced": false,
  items: { type: "object", required: ["devices"], properties: {
    name: { type: "string", title: "Name", "x-unique": true },
    style: { type: "string", title: "Composer", enum: styles, default: styles[0] },
    devices: { ...devs(2), "x-exclusive": true },
    ...(path ? { path: { type: "string", title: "Instance path", "x-widget": "instance-path" } } : {}),
  } },
});
const pairsField: JsonSchema = {
  type: "array", title: "Symmetry pairs", "x-widget": "rows", "x-bind": "constraints.symmetry_pairs", "x-advanced": false,
  items: { type: "object", required: ["a", "b"], properties: { a: dev("Device A"), b: dev("Device B"), axis: { type: "string", title: "Axis", enum: ["vertical", "horizontal"], default: "vertical" } } },
};

// what GET /backends/{name}/algorithms?kind=cell answers: each backend's own options and the constraint kinds it consumes
const kernel: AlgorithmInfo[] = [{
  name: "build", label: "Kernel build", description: "design.from_netlist", default: true, available: true,
  options_schema: { type: "object", properties: {
    canvas: { type: "string", title: "Design name" },
    split_structures: { type: "boolean", title: "One cell per device", default: false },
    size_scale: { type: "number", title: "Size scale", default: 1 },
    import_digital_cells: { type: "boolean", title: "Import digital cells", default: false },
    matching_groups: groupsField(["linear", "interdigitated", "common_centroid"], true),
  } },
}];
const pcells: AlgorithmInfo[] = [{
  name: "ihp_pcells", label: "IHP PCells", description: "IHP SG13G2 PCells", default: true, available: true,
  options_schema: { type: "object", properties: { lvs_drawn_w: { type: "boolean", title: "LVS uses the drawn W", default: false } } },
}];
const symmetric: AlgorithmInfo[] = [{
  name: "prims", label: "Primitives", description: "reads its constraints at create time", default: true, available: true,
  options_schema: { type: "object", properties: { quantize: { type: "boolean", title: "Snap devices to the grid", default: false }, symmetry_pairs: pairsField, matching_groups: groupsField(["none", "common_centroid"], false) } },
}];
const algs = (backend: string, kind: string) => Promise.resolve(kind !== "cell" ? [] : backend === "kernel" ? kernel : backend === "pcells" ? pcells : backend === "symmetric" ? symmetric : []);
const bk = (backend: string, over: Partial<BackendCompat> = {}): BackendCompat => ({ backend, ok: true, reason: "available", needs_export: false, ...over });
const baseDesign: Design = { name: "d1", pdk: "ihp", top: "ota", netlist: "netlist.sp", layout: null, stages: {}, created_at: "", updated_at: "" };
const NETLIST = { text: ".subckt ota inp inn out\nM1 a inp t 0 n\nM2 out inn t 0 n\nM3 a a v v p\nM4 out a v v p\n.ends\n", diagnostics: [], detected_pdk: null, subckts: ["ota"],
  devices: ["M1", "M2", "M3", "M4"].map((name) => ({ name, kind: "mos", scope: "ota", terminals: [], model: "n", params: {}, line: null })) };

function page(state: StageStatus["state"], backends: BackendCompat[], dflt: string, o: { design?: Design; stage?: string; action?: string; op?: OpInfo; refresh?: () => void } = {}) {
  const stage = o.stage ?? "cell";
  const stages: StageStatus[] = [{
    id: stage, label: stage === "cell" ? "Cell creation" : "Placing", default_action: o.action ?? "from_netlist", state,
    actions: [{ id: o.action ?? "from_netlist", label: "Run", op: (o.op ?? cellOp).name, reads: ["netlist"], writes: ["layout"], missing_inputs: [], default_backend: dflt, backends }],
  }];
  const ctx: DesignCtx = { name: "d1", design: o.design ?? baseDesign, stages, error: null, refresh: o.refresh ?? vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
  return <DesignContext.Provider value={ctx}><StagePage design="d1" stage={stage} action={null} /></DesignContext.Provider>;
}
const cellPage = (state: StageStatus["state"], names = ["pcells", "kernel"], dflt = names[0]!, design?: Design) => page(state, names.map((n) => bk(n)), dflt, { design });
const parameters = async () => within(await screen.findByTestId("group-parameters"));

beforeEach(() => {
  sessionStorage.clear();
  mocks.op.mockReset().mockImplementation((name: string) => Promise.resolve(name === placeOp.name ? placeOp : cellOp));
  mocks.fetchAlgorithms.mockReset().mockImplementation(algs);
  mocks.netlist.mockReset().mockResolvedValue(NETLIST);
  mocks.stageBackends.mockReset().mockResolvedValue([]);
  mocks.stageAlgorithms.mockReset().mockRejectedValue(new Error("no list"));
  mocks.setConstraints.mockReset().mockImplementation((_n: string, c: Constraints) => Promise.resolve({ ...baseDesign, constraints: c }));
  mocks.runStage.mockReset().mockResolvedValue({ id: "j9", state: "queued" });
  HTMLCanvasElement.prototype.getContext = (() => null) as never;
});

describe("lib: what belongs to the selected backend", () => {
  it("the last run's backend options carry over only to that backend; options are cut to the schema's keys", () => {
    const last = { options: { lvs_drawn_w: true }, placer: "rows", other: 1 };
    expect(lastFor(last, "pcells", "pcells")).toBe(last);
    expect(lastFor(last, "pcells", "kernel")).toEqual({ other: 1 });
    expect(lastFor(last, null, "x")).toBe(last);
    expect(lastFor(undefined, "pcells", "x")).toBeUndefined();
    const p = { options: { size_scale: 2, lvs_drawn_w: true }, a: 1 };
    expect(onlyOptionsOf(p, kernel)).toEqual({ options: { size_scale: 2 }, a: 1 });
    expect(onlyOptionsOf({ options: { lvs_drawn_w: true } }, kernel)).toEqual({});
    expect(onlyOptionsIn(p, { properties: { size_scale: {} } }, ["lvs_drawn_w"])).toBe(p);
    expect(onlyOptionsOf(p, [])).toBe(p);
  });

  it("request fields the design or the engine fills are never asked; a feature field only for a backend that takes it", () => {
    expect(notAsked(placeOp.request, undefined)).toEqual(["constraints", "dump_problem", "fallback_placement"]);
    expect(notAsked(placeOp.request, ["dump_problem"])).toEqual(["constraints", "fallback_placement"]);
    expect(notAsked(null, [])).toEqual([]);
  });
});

describe("Cell rail: Parameters of the selected backend", () => {
  it("a backend that builds device groups shows its options and the groups widget, and no constraint it does not take", async () => {
    render(cellPage({ status: "idle" }, ["kernel"]));
    const params = await parameters();
    for (const t of ["Design name", "One cell per device", "Size scale", "Import digital cells"]) expect(await params.findByText(t)).toBeInTheDocument();
    const groups = params.getByRole("group", { name: "Device groups" });
    expect(groups).toBeInTheDocument();
    // the request's own `constraints` object (symmetry pairs, ordering, ...) is not a parameter of any backend
    for (const t of [/symmetry/i, /ordering/i, /matching groups/i, /^Constraints/]) expect(screen.queryByText(t)).toBeNull();
    expect(params.queryByText("LVS uses the drawn W")).toBeNull();
    // no section of its own: the groups live inside Parameters only
    expect(screen.queryByTestId("matching-groups")).toBeNull();
    expect(screen.getAllByRole("group", { name: "Device groups" })).toHaveLength(1);
    expect(screen.getByTestId("group-parameters")).toContainElement(groups);
    // the general inputs of the action are apart from the backend's parameters
    expect(within(screen.getByTestId("group-general")).getByTestId("field-out_dir")).toBeInTheDocument();
    expect(params.queryByTestId("field-out_dir")).toBeNull();
  });

  it("the groups widget offers the backend's styles and the netlist's devices, and saves the group on the design", async () => {
    const refresh = vi.fn();
    const design: Design = { ...baseDesign, constraints: { symmetry_pairs: [{ a: "M3", b: "M4", axis: "vertical" }], matching_groups: [] } as unknown as Constraints };
    render(page({ status: "idle" }, [bk("kernel")], "kernel", { design, refresh }));
    const params = await parameters();
    await userEvent.click(within(await params.findByRole("group", { name: "Device groups" })).getByRole("button", { name: /Add/ }));
    const style = screen.getByLabelText("Device groups 1 Composer") as HTMLSelectElement;
    expect([...style.options].map((o) => o.value)).toEqual(["linear", "interdigitated", "common_centroid"]);
    await userEvent.selectOptions(style, "interdigitated");
    await userEvent.click(await screen.findByLabelText("Device groups 1 Devices M1"));
    expect(mocks.setConstraints).not.toHaveBeenCalled(); // one device is not a group yet
    await userEvent.click(screen.getByLabelText("Device groups 1 Devices M2"));
    await waitFor(() => expect(mocks.setConstraints).toHaveBeenCalledTimes(1));
    // the shared constraints of the design, with the other kinds kept
    expect(mocks.setConstraints.mock.calls[0]).toEqual(["d1", {
      symmetry_pairs: [{ a: "M3", b: "M4", axis: "vertical" }],
      matching_groups: [{ style: "interdigitated", devices: ["M1", "M2"] }],
    }]);
    await waitFor(() => expect(refresh).toHaveBeenCalled());
    // the groups are not request options
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(JSON.stringify(mocks.runStage.mock.calls[0]![2].params)).not.toMatch(/matching_groups|M1/);
  });

  it("a backend that declares no constraint shows only its own options", async () => {
    render(cellPage({ status: "idle" }, ["pcells"]));
    const params = await parameters();
    expect(await params.findByText("LVS uses the drawn W")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Device groups" })).toBeNull();
    expect(screen.queryByRole("group", { name: "Symmetry pairs" })).toBeNull();
    expect(screen.queryByText(/ordering/i)).toBeNull();
  });

  it("a backend that declares symmetry pairs shows them, with the design's pairs and its own group styles", async () => {
    const design: Design = { ...baseDesign, constraints: { symmetry_pairs: [{ a: "M1", b: "M2", axis: "vertical" }], matching_groups: [{ name: "dp", devices: ["M1", "M2"], style: "interdigitated" }] } as unknown as Constraints };
    render(cellPage({ status: "idle" }, ["symmetric"], "symmetric", design));
    const params = await parameters();
    expect(await params.findByText("Snap devices to the grid")).toBeInTheDocument();
    expect(params.getByRole("group", { name: "Symmetry pairs" })).toBeInTheDocument();
    expect((await screen.findByLabelText("Symmetry pairs 1 Device A") as HTMLSelectElement).value).toBe("M1");
    // the shared group has a style this backend does not take: kept, and said so (the backend warns at run time)
    expect((screen.getByLabelText("Device groups 1 Composer") as HTMLSelectElement).value).toBe("interdigitated");
    expect(screen.getByText(/Composer interdigitated is not taken here/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Device groups 1 Instance path")).toBeNull(); // it takes no subcircuit path
  });

  it("switching the backend swaps the parameters and drops the values of the other backend", async () => {
    render(cellPage({ status: "done", action: "from_netlist", backend: "pcells", last_job: "j1", params: { options: { lvs_drawn_w: true } } }));
    expect(await (await parameters()).findByText("LVS uses the drawn W")).toBeInTheDocument();
    expect(screen.queryByText("Size scale")).toBeNull();
    expect(screen.queryByRole("group", { name: "Device groups" })).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("backend"), "kernel");
    expect(await screen.findByText("Size scale")).toBeInTheDocument();
    for (const t of ["One cell per device", "Import digital cells", "Design name"]) expect(screen.getByText(t)).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Device groups" })).toBeInTheDocument();
    expect(screen.queryByText("LVS uses the drawn W")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    const body = mocks.runStage.mock.calls[0]![2];
    expect(body.backend).toBe("kernel");
    expect(JSON.stringify(body.params)).not.toContain("lvs_drawn_w");
    // back to the first backend: its own values are restored, the other's widget is gone
    await userEvent.selectOptions(screen.getByLabelText("backend"), "");
    expect(await screen.findByText("LVS uses the drawn W")).toBeInTheDocument();
    expect(screen.queryByText("Size scale")).toBeNull();
    expect(screen.queryByRole("group", { name: "Device groups" })).toBeNull();
  });

  it("a form that starts on the default backend does not show the options of the last run of another one", async () => {
    render(cellPage({ status: "done", action: "from_netlist", backend: "gone", last_job: "j1", params: { options: { lvs_drawn_w: true, size_scale: 3 } } }, ["kernel"]));
    expect(await screen.findByText("Size scale")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(JSON.stringify(mocks.runStage.mock.calls[0]![2].params)).not.toMatch(/lvs_drawn_w|size_scale/);
  });
});

describe("every rail: the same rule", () => {
  const placing = (backends: BackendCompat[], dflt: string) => page({ status: "idle" }, backends, dflt, { stage: "placing", action: "place", op: placeOp });

  it("Placing: a request field only some backends take is a parameter of those backends, hidden for the others", async () => {
    render(placing([bk("solver", { takes: ["dump_problem"] }), bk("plain")], "solver"));
    expect(await (await parameters()).findByText("Dump Problem")).toBeInTheDocument();
    for (const t of [/symmetry/i, /ordering/i, /fallback/i]) expect(screen.queryByText(t)).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("backend"), "plain");
    await waitFor(() => expect(screen.queryByText("Dump Problem")).toBeNull());
    expect(screen.queryByTestId("group-parameters")).toBeNull(); // it declares nothing for the action
  });

  it("Placing: the options a backend declares for the action (capability options_schema) are its Parameters, widgets included", async () => {
    const options_schema: JsonSchema = { type: "object", properties: { effort: { type: "integer", title: "Effort" }, symmetry_pairs: pairsField } };
    render(placing([bk("declares", { options_schema }), bk("plain")], "declares"));
    const params = await parameters();
    expect(await params.findByText("Effort")).toBeInTheDocument();
    expect(params.getByRole("group", { name: "Symmetry pairs" })).toBeInTheDocument();
    expect(screen.queryByTestId("field-options")).toBeNull(); // no free-form options next to the declared ones
    await userEvent.selectOptions(screen.getByLabelText("backend"), "plain");
    await waitFor(() => expect(screen.queryByText("Effort")).toBeNull());
    expect(screen.queryByRole("group", { name: "Symmetry pairs" })).toBeNull();
  });
});

describe("the design's abstract blocks", () => {
  // the op marks the request field `abstracts` with `x-feature`; a backend that declares the feature takes it
  it("are edited only with a backend that takes them", async () => {
    render(page({ status: "idle" }, [bk("pcells", { takes: ["abstracts"] }), bk("kernel")], "pcells"));
    expect(await screen.findByTestId("abstract-blocks")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("backend"), "kernel");
    await waitFor(() => expect(screen.queryByTestId("abstract-blocks")).toBeNull());
  });
});
