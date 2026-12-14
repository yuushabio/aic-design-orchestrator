import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import type { Design, OpInfo, PluginInfo, StageStatus } from "../api/types";
import type { AlgorithmInfo } from "../api/algorithms";
import { ApiError } from "../api/client";
import { AICL_PLACERS, AICL_ROUTERS, ARC_PLACER, ATLAS_ROUTER, RCA_PLACER } from "./aiclFixture";
import {
  chooseAlgorithm, chooseCell, fixedOptions, selectedCell, currentOptions, defaultAlgorithm, prefixedOptions, effectiveBackend, groupOptions, mergeGroup, standardGroup, optionLabel, pickProperties, selectedAlgorithm, setAlgorithmOptions,
} from "../lib/algorithms";

const mocks = vi.hoisted(() => ({
  plugins: vi.fn(), reloadPlugins: vi.fn(), op: vi.fn(), runStage: vi.fn(), layoutView: vi.fn(), layoutMarkers: vi.fn(),
  fetchAlgorithms: vi.fn(), fetchRenders: vi.fn(), getJson: vi.fn(), designs: vi.fn().mockResolvedValue([]),
  eventsUrl: vi.fn().mockReturnValue("ws://localhost/events"), job: vi.fn(), artifacts: vi.fn().mockResolvedValue([]),
  pdks: vi.fn().mockResolvedValue([]), netlist: vi.fn().mockResolvedValue({ text: "", diagnostics: [], devices: [] }), stageBackends: vi.fn(),
}));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../api/renders", () => ({ fetchRenders: mocks.fetchRenders, fetchRenderView: vi.fn() }));
vi.mock("../api/http", () => ({ getJson: mocks.getJson }));
vi.mock("../api/algorithms", async (orig) => ({ ...(await orig<typeof import("../api/algorithms")>()), fetchAlgorithms: mocks.fetchAlgorithms }));

import { DesignContext, type DesignCtx } from "../lib/designContext";
import { StagePage } from "../pages/StagePage";

const realAlgorithms = (await vi.importActual<typeof import("../api/algorithms")>("../api/algorithms")).fetchAlgorithms;

const routeOp: OpInfo = {
  name: "layout.route", domain: "layout", summary: "Route", result: {},
  request: {
    type: "object", required: ["layout"],
    properties: {
      layout: { type: "object" }, cell: { type: "string" }, name: { type: "string" },
      router: { type: "string", description: "which router" }, options: { type: "object" }, nets: { type: "array", items: { type: "string" } },
    },
  },
};
const { router: _router, ...placeProps } = routeOp.request.properties!;
const placeOp: OpInfo = { ...routeOp, name: "layout.place", request: { ...routeOp.request, properties: { ...placeProps, placer: { type: "string" } } } };

const stages = (backend: string): StageStatus[] => [
  {
    id: "routing", label: "Routing", default_action: "route", state: { status: "idle" },
    actions: [{
      id: "route", label: "Route", op: "layout.route", reads: ["layout"], writes: ["layout"], missing_inputs: [], default_backend: backend,
      backends: [
        { backend: "aicl-copilot-studio", ok: true, reason: "AICL canvas", needs_export: false },
        { backend: "native", ok: true, reason: "native run", needs_export: false },
      ],
    }],
  },
  {
    id: "placing", label: "Placing", default_action: "place", state: { status: "idle" },
    actions: [{
      id: "place", label: "Place", op: "layout.place", reads: ["layout"], writes: ["layout"], missing_inputs: [], default_backend: backend,
      backends: [{ backend: "aicl-copilot-studio", ok: true, reason: "AICL canvas", needs_export: false }, { backend: "native", ok: true, reason: "native run", needs_export: false }],
    }],
  },
];
const design: Design = {
  name: "d1", pdk: "ihp", top: "ota5", netlist: "n.sp", layout: { kind: "gds", path: "/x.gds", cell: "ota5" }, stages: {}, created_at: "", updated_at: "",
};
const wrap = (children: ReactNode, backend = "aicl-copilot-studio") => {
  const ctx: DesignCtx = { name: "d1", design, stages: stages(backend), error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
  return <DesignContext.Provider value={ctx}>{children}</DesignContext.Provider>;
};
const byKind = (kind: string, backend: string) => (backend !== "aicl-copilot-studio" ? [] : kind === "placer" ? AICL_PLACERS : AICL_ROUTERS);

beforeEach(() => {
  mocks.op.mockReset().mockImplementation((n: string) => Promise.resolve(n === "layout.place" ? placeOp : routeOp));
  mocks.plugins.mockReset().mockResolvedValue([]);
  mocks.reloadPlugins.mockReset();
  mocks.runStage.mockReset().mockResolvedValue({ id: "j1", state: "queued" });
  mocks.layoutView.mockReset().mockRejectedValue(new Error("no viewer in tests"));
  mocks.fetchRenders.mockReset().mockResolvedValue({ design: "d1", stage: "routing", backends: [] });
  mocks.fetchAlgorithms.mockReset().mockImplementation((backend: string, kind: string) => Promise.resolve(byKind(kind, backend)));
  HTMLCanvasElement.prototype.getContext = (() => null) as never;
  mocks.job.mockReset().mockResolvedValue({ id: "j1", op: "layout.route", backend: "aicl-copilot-studio", request: {}, state: "queued", run_dir: "/r", events: [], result: null, error: null, created_at: "", started_at: null, finished_at: null });
  vi.stubGlobal("WebSocket", class { onmessage = null; onclose = null; onerror = null; close() { /* no socket in tests */ } });
});
afterEach(() => { vi.unstubAllGlobals(); });

describe("algorithm logic", () => {
  it("picks the available default, else the first available", () => {
    expect(defaultAlgorithm(AICL_ROUTERS)?.name).toBe("ATLAS_ROUTER");
    expect(defaultAlgorithm([{ ...ATLAS_ROUTER, available: false }, ARC_PLACER])?.name).toBe("ARC_PLACER");
    expect(defaultAlgorithm([{ ...ATLAS_ROUTER, available: false }])).toBeUndefined();
    expect(selectedAlgorithm(AICL_PLACERS, "ARC_PLACER")?.name).toBe("ARC_PLACER");
    expect(selectedAlgorithm(AICL_PLACERS, "")?.name).toBe("RCA_PLACER");
    expect(selectedAlgorithm(AICL_PLACERS, "gone")?.name).toBe("RCA_PLACER");
  });

  it("labels defaults and unavailable algorithms", () => {
    expect(optionLabel(RCA_PLACER)).toBe("RCA_PLACER (default)");
    expect(optionLabel({ ...ARC_PLACER, available: false, reason: "no licence" })).toBe("ARC_PLACER - unavailable");
  });

  it("resolves the backend whose algorithms to list", () => {
    const act = stages("aicl-copilot-studio")[0]!.actions[0]!;
    expect(effectiveBackend(act, "native")).toBe("native");
    expect(effectiveBackend(act, "")).toBe("aicl-copilot-studio");
    expect(effectiveBackend({ default_backend: null, backends: [{ backend: "x", ok: false, reason: "", needs_export: false }, { backend: "y", ok: true, reason: "", needs_export: false }] }, "")).toBe("y");
    expect(effectiveBackend({ default_backend: null, backends: [] }, "")).toBe("");
  });

  it("groups the real ATLAS_ROUTER keys into General / Power rails / Symmetry / Vias / Metals / Advanced", () => {
    expect(groupOptions(ARC_PLACER.options_schema)).toBeNull();
    const groups = groupOptions(ATLAS_ROUTER.options_schema)!;
    expect(groups.map((g) => g.title)).toEqual(["General", "Power rails", "Symmetry", "Vias", "Metals", "Advanced"]);
    const keys = (id: string) => groups.find((g) => g.id === id)!.keys;
    expect(keys("general")).toEqual(["flatten", "route_search"]);
    expect(keys("power")).toEqual(["power_mode", "power_route", "layers", "adapt"]);
    expect(keys("symmetry")).toEqual(["symmetric_nets", "matched_symmetric_nets"]);
    expect(keys("vias")).toEqual(["via_enclosure_mode"]);
    expect(keys("metals")).toEqual(["wire_width_policy", "max_metal_index"]);
    expect(keys("advanced")).toEqual(["keep"]);
    expect(groups.filter((g) => g.open).map((g) => g.id)).toEqual(["general"]);
    expect(groups.flatMap((g) => g.keys).sort()).toEqual(Object.keys(ATLAS_ROUTER.options_schema.properties!).sort());
    // every real option of every AICL algorithm lands in exactly one group
    for (const a of [...AICL_ROUTERS, ...AICL_PLACERS]) {
      const gs = groupOptions(a.options_schema);
      if (gs) expect(gs.flatMap((g) => g.keys).sort()).toEqual(Object.keys(a.options_schema.properties!).sort());
    }
    // the placer's editor sections map onto the same groups
    const rca = groupOptions(RCA_PLACER.options_schema)!;
    expect(rca.map((g) => g.id)).toEqual(["general", "advanced"]);
    // an explicit x-group wins over the name
    const own = { type: "object", properties: Object.fromEntries(Array.from({ length: 9 }, (_, i) => [`o${i}`, i < 3 ? { type: "integer", "x-group": "Tuning" } : { type: "integer" }])) };
    expect(groupOptions(own)!.map((g) => [g.title, g.keys.length])).toEqual([["General", 6], ["Tuning", 3]]);
    expect(standardGroup("power_mode")).toBe("power");
    expect(standardGroup("anything", { "x-section": "Symmetry" })).toBe("symmetry");
  });

  it("restricts a schema to a group and merges the group's values back", () => {
    expect(Object.keys(pickProperties(ATLAS_ROUTER.options_schema, ["power_mode", "nope"]).properties!)).toEqual(["power_mode"]);
    expect(mergeGroup({ seed: 1, power_mode: "mesh", via_cost: 2 }, ["power_mode", "power_route"], { power_route: true })).toEqual({ seed: 1, via_cost: 2, power_route: true });
  });

  it("maps the selection into placer/router plus options", () => {
    const p1 = chooseAlgorithm({ options: { a: 1 }, nets: ["x"] }, "router", "ATLAS_ROUTER");
    expect(p1).toEqual({ router: "ATLAS_ROUTER", nets: ["x"] });
    expect(setAlgorithmOptions(p1, { power_mode: "ring" })).toEqual({ router: "ATLAS_ROUTER", nets: ["x"], options: { power_mode: "ring" } });
    expect(setAlgorithmOptions({ router: "R", options: { a: 1 } }, {})).toEqual({ router: "R" });
    // AICL-style backends prefix option keys with the field; native takes plain keys
    const pref = setAlgorithmOptions({ router: "ATLAS_ROUTER" }, { power_mode: "rail", seed: 2 }, "router", true);
    expect(pref).toEqual({ router: "ATLAS_ROUTER", options: { "router.power_mode": "rail", "router.seed": 2 } });
    expect(currentOptions({ options: { "router.power_mode": "rail", "placer.x": 1 } }, "router", true)).toEqual({ power_mode: "rail" });
    expect(currentOptions(pref, "router", true)).toEqual({ power_mode: "rail", seed: 2 });
    expect(prefixedOptions([ARC_PLACER])).toBe(true); // the catalogue declares it
    expect(prefixedOptions([{ ...ARC_PLACER, options_schema: { type: "object", properties: {} } }])).toBe(false);
    expect(prefixedOptions([])).toBe(false);
    expect(chooseAlgorithm({ placer: "A", options: { a: 1 } }, "placer", "")).toEqual({});
  });
});

describe("cell generators", () => {
  const info = (name: string, extra: Partial<AlgorithmInfo> = {}): AlgorithmInfo => ({ name, label: name, description: "", options_schema: { type: "object", properties: {} }, default: false, available: true, ...extra });
  const bag = (name: string, specs: string, d = false) => info(name, { default: d, options_schema: { type: "object", properties: {}, "x-request": { specs_file: specs } } });
  const list = [bag("data/inv.yaml", "/bag/ws/data/inv.yaml", true), bag("data/nand.yaml", "/bag/ws/data/nand.yaml"), info("data/sch.yaml", { available: false, reason: "schematic-only generator: no layout class" })];

  it("a BAG template sets the spec file as a fixed request option", () => {
    expect(fixedOptions(list[1])).toEqual({ specs_file: "/bag/ws/data/nand.yaml" });
    expect(fixedOptions(undefined)).toEqual({});
    expect(selectedCell(list, {})?.name).toBe("data/inv.yaml");
    const p = chooseCell({ keep: 1 }, list[1]);
    expect(p).toEqual({ keep: 1, options: { specs_file: "/bag/ws/data/nand.yaml" } });
    expect(selectedCell(list, p)?.name).toBe("data/nand.yaml");
    expect(chooseCell(p, info("ihp_pcells"))).toEqual({ keep: 1 });
  });

  it("Cell creation shows the backend's cell generators and sends the chosen template", async () => {
    const cellStages: StageStatus[] = [{
      id: "cell", label: "Cell creation", default_action: "from_netlist", state: { status: "idle" },
      actions: [{ id: "from_netlist", label: "From netlist", op: "layout.create_from_netlist", reads: ["netlist"], writes: ["layout"], missing_inputs: [], default_backend: "bag", backends: [{ backend: "bag", ok: true, reason: "template", needs_export: false }] }],
    }];
    mocks.fetchAlgorithms.mockImplementation((_b: string, kind: string) => Promise.resolve(kind === "cell" ? list : []));
    mocks.op.mockResolvedValue({ name: "layout.create_from_netlist", domain: "layout", summary: "Create", result: {}, request: { type: "object", properties: { name: { type: "string" }, options: { type: "object" } } } });
    const ctx: DesignCtx = { name: "d1", design: { ...design, layout: null }, stages: cellStages, error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
    render(<DesignContext.Provider value={ctx}><StagePage design="d1" stage="cell" action={null} /></DesignContext.Provider>);
    const select = (await screen.findByLabelText("cell")) as HTMLSelectElement;
    expect(mocks.fetchAlgorithms).toHaveBeenCalledWith("bag", "cell", "ihp");
    expect(select.value).toBe("data/inv.yaml");
    expect(within(select).getByRole("option", { name: "data/sch.yaml - unavailable" })).toBeDisabled();
    await userEvent.selectOptions(select, "data/nand.yaml");
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage).toHaveBeenCalledWith("d1", "cell", { action: "from_netlist", params: { options: { specs_file: "/bag/ws/data/nand.yaml" } } });
  });

  it("Cell creation refetches the cell generators for the process picked, and the mock one forces pdk=mock", async () => {
    const cellStages: StageStatus[] = [{
      id: "cell", label: "Cell creation", default_action: "from_netlist", state: { status: "idle" },
      actions: [{ id: "from_netlist", label: "From netlist", op: "layout.create_from_netlist", reads: ["netlist"], writes: ["layout"], missing_inputs: [], default_backend: "magical", backends: [{ backend: "magical", ok: true, reason: "", needs_export: false }] }],
    }];
    const a = (name: string, label: string, dflt: boolean, x?: Record<string, unknown>): AlgorithmInfo => ({ name, label, description: "", options_schema: { type: "object", properties: {}, ...(x ? { "x-request": x } : {}) }, default: dflt, available: true });
    mocks.fetchAlgorithms.mockImplementation((_b: string, kind: string, pdk?: string) => Promise.resolve(kind !== "cell" ? [] : pdk === "sky130A"
      ? [a("native_pcell", "Native PCell devices (SKY130A)", true), a("device_generator", "Device_generator (mock PDK)", false, { pdk: "mock" })]
      : [a("native_pcell", "Native PCell devices (IHP SG13G2)", true), a("device_generator", "Device_generator (mock PDK)", false, { pdk: "mock" })]));
    mocks.stageBackends.mockResolvedValue([{ backend: "magical", ok: true, reason: "", needs_export: false }]);
    mocks.pdks.mockResolvedValue([{ name: "ihp-sg13g2", description: "", root: "/p", installed: true, default: true, drc_variants: [] }, { name: "sky130A", description: "", root: "/q", installed: true, default: false, drc_variants: [] }]);
    mocks.op.mockResolvedValue({ name: "layout.create_from_netlist", domain: "layout", summary: "Create", result: {}, request: { type: "object", properties: { name: { type: "string" }, options: { type: "object" } } } });
    const ctx: DesignCtx = { name: "d1", design: { ...design, layout: null }, stages: cellStages, error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
    render(<DesignContext.Provider value={ctx}><StagePage design="d1" stage="cell" action={null} /></DesignContext.Provider>);
    const select = (await screen.findByLabelText("cell")) as HTMLSelectElement;
    expect(select.value).toBe("native_pcell");
    await userEvent.selectOptions(await screen.findByLabelText("process"), "sky130A");
    await waitFor(() => expect(mocks.fetchAlgorithms).toHaveBeenCalledWith("magical", "cell", "sky130A"));
    await waitFor(() => expect(within(screen.getByLabelText("cell")).getByRole("option", { name: /Native PCell devices \(SKY130A\)/ })).toBeTruthy());
    await userEvent.selectOptions(screen.getByLabelText("cell"), "device_generator");
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage).toHaveBeenCalledWith("d1", "cell", { action: "from_netlist", params: { options: { pdk: "mock" }, pdk: "sky130A" } });
  });
});

describe("fetchAlgorithms", () => {
  it("asks for one kind and treats 404 as no algorithms", async () => {
    mocks.getJson.mockReset().mockResolvedValueOnce(AICL_ROUTERS);
    expect(await realAlgorithms("aicl-copilot-studio", "router")).toEqual(AICL_ROUTERS);
    expect(mocks.getJson).toHaveBeenCalledWith("backends/aicl-copilot-studio/algorithms", { kind: "router" });
    mocks.getJson.mockRejectedValueOnce(new ApiError(404, "unknown route"));
    expect(await realAlgorithms("native", "placer")).toEqual([]);
    mocks.getJson.mockRejectedValueOnce(new ApiError(500, "boom"));
    await expect(realAlgorithms("aicl-copilot-studio", "placer")).rejects.toThrow("boom");
  });
});

describe("Routing stage with an AICL-like backend", () => {
  it("shows the router select with the default marked and its description", async () => {
    render(wrap(<StagePage design="d1" stage="routing" action={null} />));
    const select = (await screen.findByLabelText("router")) as HTMLSelectElement;
    expect(mocks.fetchAlgorithms).toHaveBeenCalledWith("aicl-copilot-studio", "router");
    expect(select.value).toBe("ATLAS_ROUTER");
    expect(within(select).getByRole("option", { name: "ATLAS_ROUTER (default)" })).toBeInTheDocument();
    expect(within(select).getByRole("option", { name: "DIRECT_ROUTER" })).toBeInTheDocument();
    expect(screen.getByTestId("algorithm-description")).toHaveTextContent("power structure");
    // the plain request fields for the plugin are replaced by the picker
    expect(screen.queryByTestId("field-router")).toBeNull();
    expect(screen.queryByTestId("plugin-router")).toBeNull();
    expect(mocks.plugins).not.toHaveBeenCalled();
  });

  it("groups plugin algorithms by origin and names the engine + plugin", async () => {
    const mk = (name: string, label: string, group: string, def = false): AlgorithmInfo => ({
      name, label, description: `${name} description`, options_schema: { type: "object", properties: {} }, group, default: def, available: true,
    });
    mocks.fetchAlgorithms.mockImplementation((_b: string, kind: string) => Promise.resolve(kind === "router" ? [
      mk("maze", "maze: Grid maze router", "Reference (AICDO)", true), mk("mine", "mine: Star router", "Project plugins"), mk("magical.anaroute", "magical.anaroute: Anaroute analog router", "MAGICAL"),
    ] : []));
    render(wrap(<StagePage design="d1" stage="routing" action={null} />, "native"));
    const select = (await screen.findByLabelText("router")) as HTMLSelectElement;
    expect(Array.from(select.querySelectorAll("optgroup")).map((g) => g.label)).toEqual(["Reference (AICDO)", "Project plugins", "MAGICAL"]);
    expect(within(select).getByRole("option", { name: "maze: Grid maze router (default)" })).toBeInTheDocument();
    expect(screen.getByTestId("engine-line")).toHaveTextContent("native + maze router (reference plugin)");
    await userEvent.selectOptions(select, "mine");
    expect(screen.getByTestId("engine-line")).toHaveTextContent("native + mine router (project plugin)");
  });

  it("renders the real ATLAS_ROUTER options in collapsible sections, power options included", async () => {
    render(wrap(<StagePage design="d1" stage="routing" action={null} />));
    const power = await screen.findByTestId("optgroup-power");
    expect(power.tagName).toBe("DETAILS");
    expect(power).not.toHaveAttribute("open");
    expect(screen.getByTestId("optgroup-general")).toHaveAttribute("open");
    expect(power).toHaveTextContent("Power rails (4)");
    const mode = within(power).getByLabelText("Power structure") as HTMLSelectElement;
    expect([...mode.options].map((o) => o.text).filter((t) => /^[a-z]+$/.test(t))).toEqual(["none", "mesh", "rail", "ring"]);
    // booleans are checkboxes, lists add/remove rows, pairs are one text field, on|off|observe a select
    expect((within(power).getByLabelText("How supplies are routed") as HTMLSelectElement).tagName).toBe("SELECT");
    expect(within(power).getByLabelText("Move the mesh down to fit")).toHaveAttribute("type", "checkbox");
    expect(within(screen.getByTestId("optgroup-general")).getByLabelText(/^Flatten/)).toHaveAttribute("type", "checkbox");
    expect(within(power).getByTestId("field-layers")).toHaveTextContent("add");
    const sym = screen.getByTestId("optgroup-symmetry");
    expect(within(sym).getByLabelText("Symmetric net pairs")).toHaveAttribute("placeholder", "a,b; c,d");
    expect((within(sym).getByLabelText("Match the pairs") as HTMLSelectElement).tagName).toBe("SELECT");
    expect(screen.getByTestId("optgroup-vias")).toHaveTextContent("Vias (1)");
    expect(screen.getByTestId("optgroup-metals")).toHaveTextContent("Metals (2)");
    expect(screen.getByTestId("optgroup-advanced")).toHaveTextContent("Advanced (1)");
  });

  it("sends list, pair, enum and boolean values as router.<key> options", async () => {
    render(wrap(<StagePage design="d1" stage="routing" action={null} />));
    const power = await screen.findByTestId("optgroup-power");
    await userEvent.selectOptions(within(power).getByLabelText("Power structure"), "rail");
    await userEvent.click(within(power).getByLabelText("Move the mesh down to fit")); // default on -> off
    await userEvent.click(within(within(power).getByTestId("field-layers")).getByRole("button", { name: /add/ }));
    await userEvent.type(within(power).getByLabelText("item 0"), "Metal4");
    const sym = screen.getByTestId("optgroup-symmetry");
    await userEvent.type(within(sym).getByLabelText("Symmetric net pairs"), "inp,inn; out,n1");
    await userEvent.selectOptions(within(sym).getByLabelText("Match the pairs"), "observe");
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage).toHaveBeenCalledWith("d1", "routing", {
      action: "route",
      params: { options: {
        "router.power_mode": "rail", "router.adapt": false, "router.layers": ["Metal4"],
        "router.symmetric_nets": "inp,inn; out,n1", "router.matched_symmetric_nets": "observe",
      } },
    });
  });

  it("sends router and options in the request", async () => {
    render(wrap(<StagePage design="d1" stage="routing" action={null} />));
    const select = await screen.findByLabelText("router");
    await userEvent.selectOptions(select, "DIRECT_ROUTER");
    await userEvent.selectOptions(select, "ATLAS_ROUTER");
    await userEvent.selectOptions(within(screen.getByTestId("optgroup-power")).getByLabelText("Power structure"), "ring");
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage).toHaveBeenCalledWith("d1", "routing", { action: "route", params: { router: "ATLAS_ROUTER", options: { "router.power_mode": "ring" } } });
  });

  it("changing the router resets the options", async () => {
    render(wrap(<StagePage design="d1" stage="routing" action={null} />));
    await userEvent.selectOptions(await screen.findByLabelText("router"), "DIRECT_ROUTER");
    expect(screen.queryByTestId("optgroup-power")).not.toBeInTheDocument(); // DIRECT_ROUTER has no power options
    expect(screen.getByTestId("optgroup-metals")).toHaveTextContent("Metals (2)");
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage).toHaveBeenCalledWith("d1", "routing", { action: "route", params: { router: "DIRECT_ROUTER" } });
  });

  it("lists the placers: default marked, an option-less one says so", async () => {
    render(wrap(<StagePage design="d1" stage="placing" action={null} />));
    const select = (await screen.findByLabelText("placer")) as HTMLSelectElement;
    expect(select.value).toBe("RCA_PLACER");
    expect(screen.getByLabelText("Annealing steps")).toBeInTheDocument();
    await userEvent.selectOptions(select, "ARC_PLACER");
    expect(screen.getByTestId("algorithm-no-options")).toHaveTextContent("ARC_PLACER has no options");
    expect(screen.getByTestId("algorithm-description")).toHaveTextContent("one cell at a time");
  });

  it("disables unavailable algorithms and shows the reason", async () => {
    mocks.fetchAlgorithms.mockImplementation((_b: string, kind: string) => Promise.resolve(
      kind === "router" ? [ATLAS_ROUTER, { ...AICL_ROUTERS[1]!, available: false, reason: "needs the AICL licence" }] : AICL_PLACERS));
    render(wrap(<StagePage design="d1" stage="routing" action={null} />));
    const select = await screen.findByLabelText("router");
    const off = within(select).getByRole("option", { name: "DIRECT_ROUTER - unavailable" }) as HTMLOptionElement;
    expect(off.disabled).toBe(true);
    expect(off.title).toBe("needs the AICL licence");
    expect(screen.getByRole("list", { name: "unavailable routers" })).toHaveTextContent("needs the AICL licence");
  });

  it("follows the chosen backend", async () => {
    render(wrap(<StagePage design="d1" stage="routing" action={null} />));
    await screen.findByLabelText("router");
    await userEvent.selectOptions(screen.getByLabelText("backend"), "native");
    await waitFor(() => expect(mocks.fetchAlgorithms).toHaveBeenCalledWith("native", "router"));
  });
});

describe("fallback to the plugin picker", () => {
  const plugin: PluginInfo = {
    name: "maze", kind: "router", origin: "entry_point", version: "1", description: "maze router",
    options_schema: { type: "object", properties: { order: { type: "string", title: "order" } } }, error: null, source: null,
  };

  it("uses the plugin list when the backend lists no algorithms (native)", async () => {
    mocks.plugins.mockResolvedValue([plugin]);
    render(wrap(<StagePage design="d1" stage="routing" action={null} />, "native"));
    expect(await screen.findByTestId("plugin-router")).toBeInTheDocument();
    expect(mocks.plugins).toHaveBeenCalledWith("router");
    expect(screen.queryByTestId("algorithm-router")).toBeNull();
  });

  it("uses the plugin list when the endpoint fails", async () => {
    mocks.fetchAlgorithms.mockRejectedValue(new ApiError(404, "not found"));
    mocks.plugins.mockResolvedValue([plugin]);
    render(wrap(<StagePage design="d1" stage="routing" action={null} />));
    expect(await screen.findByTestId("plugin-router")).toBeInTheDocument();
  });

  it("falls back to the plain request fields when there are neither", async () => {
    render(wrap(<StagePage design="d1" stage="routing" action={null} />, "native"));
    expect(await screen.findByTestId("field-router")).toBeInTheDocument();
  });
});
