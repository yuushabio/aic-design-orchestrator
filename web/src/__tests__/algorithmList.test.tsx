import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Design, JsonSchema, OpInfo, StageStatus } from "../api/types";
import type { AlgorithmEntry, StageAlgorithms } from "../api/algorithms";
import { chooseEntry, entryFor, entryOfProvider, entryRequest, providerLabel, providerPickable, routerLabel, runsIn } from "../lib/algorithmList";

const mocks = vi.hoisted(() => ({
  plugins: vi.fn(), reloadPlugins: vi.fn(), op: vi.fn(), runStage: vi.fn(), fetchRenders: vi.fn(), getJson: vi.fn(),
  fetchAlgorithms: vi.fn(), designs: vi.fn().mockResolvedValue([]), eventsUrl: vi.fn().mockReturnValue("ws://localhost/events"),
  job: vi.fn(), artifacts: vi.fn().mockResolvedValue([]), pdks: vi.fn().mockResolvedValue([]), stageBackends: vi.fn().mockResolvedValue([]),
  netlist: vi.fn().mockResolvedValue({ text: "", diagnostics: [], devices: [] }), layoutView: vi.fn(), layoutMarkers: vi.fn(),
  stageAlgorithms: vi.fn(),
}));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../api/renders", () => ({ fetchRenders: mocks.fetchRenders, fetchRenderView: vi.fn() }));
vi.mock("../api/http", () => ({ getJson: mocks.getJson }));
vi.mock("../api/algorithms", async (orig) => ({ ...(await orig<typeof import("../api/algorithms")>()), fetchAlgorithms: mocks.fetchAlgorithms }));

import { DesignContext, type DesignCtx } from "../lib/designContext";
import { StagePage } from "../pages/StagePage";
import { draftKey, resetDrafts, saveDraft, type StageDraft } from "../store/drafts";
import { emptySim } from "../lib/sim";

const schema = (props: Record<string, JsonSchema> = {}): JsonSchema => ({ type: "object", properties: props });
const entry = (id: string, over: Partial<AlgorithmEntry>): AlgorithmEntry => ({
  id, name: id.split("@")[0]!, title: id, group: "G", kind: "plugin", field: "router", backend: "host", host: "Native layout engine (KLayout)",
  provider: "aicdo", provider_title: "aicdo", description: "", available: true, reason: "", compatible: true, compat_reason: "available",
  default: false, backend_default: false, options_schema: schema(), ...over,
});
const MAZE = entry("maze", { title: "maze: Maze router", group: "Reference (AICDO)", default: true, backend_default: true, description: "Grid maze router", options_schema: schema({ layers: { type: "integer", description: "layers" } }) });
const ANAROUTE_PLUGIN = entry("magical.anaroute", { group: "MAGICAL", provider: "magical", provider_title: "MAGICAL" });
const ANAROUTE = entry("anaroute@magical", { name: "anaroute", title: "anaroute (MAGICAL)", kind: "engine", backend: "magical", host: null, group: "MAGICAL", provider: "magical", provider_title: "MAGICAL", backend_default: true, compatible: false, compat_reason: "routes only its own placement" });
const ATLAS = entry("ATLAS_ROUTER@analace-kernel", { name: "ATLAS_ROUTER", title: "ATLAS (ANALACE Kernel)", kind: "engine", backend: "analace-kernel", host: null, group: "ANALACE Kernel", provider: "analace-kernel", provider_title: "ANALACE Kernel", backend_default: true, options_schema: schema({ "constraints.symmetric_nets": { type: "string", description: "nets" } }) });
const DIRECT = entry("DIRECT_ROUTER@analace-kernel", { name: "DIRECT_ROUTER", title: "DIRECT (ANALACE Kernel)", kind: "engine", backend: "analace-kernel", host: null, group: "ANALACE Kernel", provider: "analace-kernel", provider_title: "ANALACE Kernel" });
const BROKEN = entry("zeta", { group: "Project plugins", provider: "project-plugins", provider_title: "Project plugins", available: false, reason: "SyntaxError in zeta.py" });
const ENTRIES = [MAZE, BROKEN, ANAROUTE_PLUGIN, ATLAS, DIRECT, ANAROUTE];
const PROVIDERS: StageAlgorithms["providers"] = [
  { id: "aicdo", title: "aicdo", count: 1, available: true, compatible: true, default: true },
  { id: "project-plugins", title: "Project plugins", count: 1, available: false, reason: "SyntaxError in zeta.py", compatible: false, default: false },
  { id: "magical", title: "MAGICAL", count: 2, available: true, compatible: true, default: false },
  { id: "analace-kernel", title: "ANALACE Kernel", count: 2, available: true, compatible: true, default: false },
];

describe("router list logic", () => {
  it("maps old params (backend + router name) to the entry", () => {
    expect(entryFor(ENTRIES, "host", "maze")?.id).toBe("maze");
    expect(entryFor(ENTRIES, "analace-kernel", "ATLAS_ROUTER")?.id).toBe("ATLAS_ROUTER@analace-kernel");
    expect(entryFor(ENTRIES, "", "maze")?.id).toBe("maze");
    expect(entryFor(ENTRIES, "analace-kernel", "atlas_router")?.id).toBe("ATLAS_ROUTER@analace-kernel");
    expect(entryFor(ENTRIES, "analace-kernel", "")?.id).toBe("ATLAS_ROUTER@analace-kernel"); // the backend's default
    expect(entryFor(ENTRIES, "", "")?.id).toBe("maze"); // the stage default
    expect(entryFor(ENTRIES, "host", "ATLAS_ROUTER")).toBeUndefined(); // an engine of another backend
    expect(entryFor(ENTRIES, "host", "gone")).toBeUndefined();
  });

  it("starts a provider on its default / first pickable router", () => {
    expect(entryOfProvider(ENTRIES, "analace-kernel")?.id).toBe("ATLAS_ROUTER@analace-kernel");
    expect(entryOfProvider(ENTRIES, "magical")?.id).toBe("magical.anaroute"); // the engine cannot take this layout
    expect(entryOfProvider(ENTRIES, "nope")).toBeUndefined();
  });

  it("labels providers and routers with their state, and says where a plugin runs", () => {
    expect(providerLabel(PROVIDERS[0]!)).toBe("aicdo (default)");
    expect(providerLabel(PROVIDERS[1]!)).toBe("Project plugins - unavailable");
    expect(providerLabel({ ...PROVIDERS[3]!, compatible: false })).toBe("ANALACE Kernel - cannot take this layout");
    expect(providerPickable(PROVIDERS[3]!)).toBe(true);
    expect(routerLabel(ATLAS)).toBe("ATLAS");
    expect(routerLabel(ANAROUTE)).toBe("anaroute - cannot take this layout");
    expect(routerLabel(BROKEN)).toBe("zeta - unavailable");
    expect(runsIn(MAZE)).toBe("runs in: Native layout engine (KLayout)");
    expect(runsIn(ATLAS)).toBeNull();
  });

  it("a pick resets the options and names the router; the request goes to its backend", () => {
    expect(chooseEntry({ router: "maze", options: { layers: 2 }, placement_from: "current" }, ATLAS)).toEqual({ router: "ATLAS_ROUTER", placement_from: "current" });
    expect(entryRequest({ options: { a: 1 } }, MAZE)).toEqual({ backend: "host", params: { options: { a: 1 }, router: "maze" } });
    expect(entryRequest({ router: "x" }, entry("@single", { name: "", backend: "single", kind: "engine" }))).toEqual({ backend: "single", params: {} });
  });
});

const routeOp: OpInfo = {
  name: "layout.route", domain: "layout", summary: "Route", result: {},
  request: { type: "object", required: ["layout"], properties: { layout: { type: "object" }, router: { type: "string" }, options: { type: "object" }, placement_from: { type: "string" } } },
};
const placeOp: OpInfo = { ...routeOp, name: "layout.place", request: { type: "object", properties: { layout: { type: "object" }, placer: { type: "string" }, options: { type: "object" } } } };
const act = (id: string, op: string) => ({ id, label: id, op, reads: ["layout"], writes: ["layout"], missing_inputs: [], default_backend: null, backends: [{ backend: "host", ok: true, reason: "", needs_export: false }] });
const stages = (routingState: StageStatus["state"] = { status: "idle" }): StageStatus[] => [
  { id: "routing", label: "Routing", default_action: "route", state: routingState, actions: [act("route", "layout.route")] },
  { id: "placing", label: "Placing", default_action: "place", state: { status: "idle" }, actions: [act("place", "layout.place")] },
];
const design: Design = { name: "d1", pdk: "ihp", top: "ota5", netlist: "n.sp", layout: { kind: "gds", path: "/x.gds", cell: "ota5" }, stages: {}, created_at: "", updated_at: "" };
const show = (stage: string, st = stages()) => {
  const ctx: DesignCtx = { name: "d1", design, stages: st, error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
  return render(<DesignContext.Provider value={ctx}><StagePage design="d1" stage={stage} action={null} /></DesignContext.Provider>);
};

beforeEach(() => {
  resetDrafts();
  mocks.op.mockReset().mockImplementation((n: string) => Promise.resolve(n === "layout.place" ? placeOp : routeOp));
  mocks.plugins.mockReset().mockResolvedValue([]);
  mocks.runStage.mockReset().mockResolvedValue({ id: "j1", state: "queued" });
  mocks.fetchRenders.mockReset().mockResolvedValue({ design: "d1", stage: "routing", backends: [] });
  mocks.fetchAlgorithms.mockReset().mockResolvedValue([]);
  mocks.layoutView.mockReset().mockRejectedValue(new Error("no viewer in tests"));
  mocks.stageAlgorithms.mockReset().mockImplementation((_d: string, stage: string) => Promise.resolve(stage === "placing"
    ? { providers: [{ id: "aicdo", title: "aicdo", count: 2, available: true, compatible: true, default: true }], entries: [entry("rows", { field: "placer", default: true, backend_default: true, title: "rows: Row placer", group: "Reference (AICDO)" }), entry("anneal", { field: "placer" })] }
    : { providers: PROVIDERS, entries: ENTRIES }));
  HTMLCanvasElement.prototype.getContext = (() => null) as never;
  mocks.job.mockReset().mockResolvedValue({ id: "j1", op: "layout.route", backend: "host", request: {}, state: "queued", run_dir: "/r", events: [], result: null, error: null, created_at: "", started_at: null, finished_at: null });
  vi.stubGlobal("WebSocket", class { onmessage = null; onclose = null; onerror = null; close() { /* no socket in tests */ } });
});
afterEach(() => { vi.unstubAllGlobals(); });

describe("Routing stage: Backend select, then Router select", () => {
  it("lists the providers, then the routers of the picked one, with where a plugin runs", async () => {
    show("routing");
    const backend = (await screen.findByLabelText("backend")) as HTMLSelectElement;
    const options = within(backend).getAllByRole("option").map((o) => o.textContent);
    expect(options).toEqual(["aicdo (default)", "Project plugins - unavailable", "MAGICAL", "ANALACE Kernel"]);
    expect(backend.value).toBe("aicdo");
    expect((screen.getByLabelText("router") as HTMLSelectElement).value).toBe("maze");
    expect(screen.getByTestId("runs-in")).toHaveTextContent("runs in: Native layout engine (KLayout)");
    expect(screen.queryByText(/default: Native layout engine/)).toBeNull();
    expect(screen.getByTestId("algorithm-description")).toHaveTextContent("Grid maze router");
    const unavailable = screen.getByRole("list", { name: "unavailable routers" });
    expect(unavailable).toHaveTextContent("SyntaxError in zeta.py");
    expect(unavailable).toHaveTextContent("routes only its own placement");
    // the options of the router come from its own schema
    expect(screen.getByLabelText("maze options")).toBeInTheDocument();
  });

  it("picking a backend lists its routers; a plugin of MAGICAL merges with its engines", async () => {
    show("routing");
    await userEvent.selectOptions(await screen.findByLabelText("backend"), "magical");
    const router = screen.getByLabelText("router") as HTMLSelectElement;
    expect(within(router).getAllByRole("option").map((o) => o.textContent)).toEqual(["magical.anaroute", "anaroute - cannot take this layout"]);
    expect(within(router).getByRole("option", { name: /cannot take this layout/ })).toBeDisabled();
    await userEvent.selectOptions(screen.getByLabelText("backend"), "analace-kernel");
    expect((screen.getByLabelText("router") as HTMLSelectElement).value).toBe("ATLAS_ROUTER@analace-kernel");
    expect(screen.queryByTestId("runs-in")).toBeNull(); // an engine is its own backend: nothing to say about a host
  });

  it("running a plugin goes to its host with the router name; an engine to its own backend", async () => {
    show("routing");
    await screen.findByLabelText("backend");
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage).toHaveBeenLastCalledWith("d1", "routing", { action: "route", backend: "host", params: { router: "maze" } });
    await userEvent.selectOptions(screen.getByLabelText("backend"), "analace-kernel");
    await userEvent.selectOptions(screen.getByLabelText("router"), "DIRECT_ROUTER@analace-kernel");
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalledTimes(2));
    expect(mocks.runStage).toHaveBeenLastCalledWith("d1", "routing", { action: "route", backend: "analace-kernel", params: { router: "DIRECT_ROUTER" } });
  });

  it("an old stage run (backend + router) selects its entry", async () => {
    show("routing", stages({ status: "done", action: "route", backend: "analace-kernel", params: { router: "ATLAS_ROUTER" }, last_job: "j0" } as never));
    await waitFor(() => expect((screen.getByLabelText("router") as HTMLSelectElement).value).toBe("ATLAS_ROUTER@analace-kernel"));
    expect((screen.getByLabelText("backend") as HTMLSelectElement).value).toBe("analace-kernel");
  });

  it("an old draft (backend=host, router=maze) selects the maze entry and one naming a gone router warns", async () => {
    const draft = (router: string): StageDraft => ({ backend: "host", pdk: "", params: { router }, sim: { ...emptySim, analyses: [] }, gen: { template: "", params: "", outputs: ["gds"] }, tpl: { template: "", params: "" }, rebuild: true, cellRebuild: {}, perBackend: {} });
    saveDraft(draftKey("d1", "routing", "route"), draft("maze"));
    const first = show("routing");
    await screen.findByLabelText("backend");
    expect((screen.getByLabelText("router") as HTMLSelectElement).value).toBe("maze");
    expect((screen.getByLabelText("backend") as HTMLSelectElement).value).toBe("aicdo");
    first.unmount();
    saveDraft(draftKey("d1", "routing", "route"), draft("gone"));
    show("routing");
    expect(await screen.findByTestId("algorithm-unknown")).toHaveTextContent('"gone"');
    // nothing is run until a router is picked
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    expect(mocks.runStage).not.toHaveBeenCalled();
  });

  it("a list that cannot be loaded shows the error and keeps the plain backend select", async () => {
    mocks.stageAlgorithms.mockReset().mockRejectedValue(new Error("boom"));
    show("routing");
    expect(await screen.findByTestId("algorithm-list-error")).toHaveTextContent("boom");
    expect(screen.getByLabelText("backend")).toBeInTheDocument();
  });
});

describe("Placing stage", () => {
  it("offers placers by backend the same way", async () => {
    show("placing");
    const backend = (await screen.findByLabelText("backend")) as HTMLSelectElement;
    expect(backend.value).toBe("aicdo");
    const placer = screen.getByLabelText("placer") as HTMLSelectElement;
    expect(placer.value).toBe("rows");
    expect(screen.getByTestId("runs-in")).toHaveTextContent("runs in: Native layout engine (KLayout)");
    await userEvent.selectOptions(placer, "anneal");
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage).toHaveBeenLastCalledWith("d1", "placing", { action: "place", backend: "host", params: { placer: "anneal" } });
  });
});
