import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Design, OpInfo, StageStatus } from "../api/types";

/**
 * Rails and tabs keep what was set: for every stage, a value typed into its form and the backend picked survive leaving the
 * stage (the page unmounts) and coming back, and a run recorded on the server is restored when nothing was edited.
 */

const mocks = vi.hoisted(() => ({
  op: vi.fn(), runStage: vi.fn(), layoutView: vi.fn(), layoutMarkers: vi.fn(), plugins: vi.fn(),
  designs: vi.fn().mockResolvedValue([]), stageBackends: vi.fn().mockResolvedValue([]), deviceLibrary: vi.fn().mockRejectedValue(new Error("none")),
  pdks: vi.fn().mockResolvedValue([]), netlist: vi.fn().mockResolvedValue({ detected_pdk: null, text: "", diagnostics: [], devices: [] }),
  jobs: vi.fn().mockResolvedValue([]), job: vi.fn().mockRejectedValue(new Error("none")), artifacts: vi.fn().mockResolvedValue([]),
  netlistTemplates: vi.fn().mockResolvedValue([]),
  fetchAlgorithms: vi.fn().mockResolvedValue([]), fetchTemplates: vi.fn().mockResolvedValue({ ok: true, messages: [], templates: [] }),
}));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../api/algorithms", async (orig) => ({ ...(await orig<typeof import("../api/algorithms")>()), fetchAlgorithms: mocks.fetchAlgorithms }));
vi.mock("../api/templates", async (orig) => ({ ...(await orig<typeof import("../api/templates")>()), fetchTemplates: mocks.fetchTemplates }));
vi.mock("../lib/useJobStream", () => ({ useJobStream: () => ({ stream: { logs: [], logTimes: [], state: null, fraction: 0, message: "", lastSeq: -1, done: false }, error: null }) }));

import { DesignContext, type DesignCtx } from "../lib/designContext";
import { StagePage } from "../pages/StagePage";

const STAGES: { id: string; label: string; action: string; op: string }[] = [
  { id: "netlist", label: "Netlist", action: "import", op: "netlist.import" },
  { id: "cell", label: "Cell creation", action: "from_netlist", op: "layout.create_from_netlist" },
  { id: "placing", label: "Placing", action: "place", op: "layout.place" },
  { id: "routing", label: "Routing", action: "route", op: "layout.route" },
  { id: "verification", label: "Verification", action: "drc", op: "layout.drc" },
  { id: "generation", label: "Generation", action: "generate", op: "generator.generate" },
  { id: "simulation", label: "Simulation", action: "run", op: "sim.run" },
];

const opFor = (name: string): OpInfo => ({
  name, domain: "x", summary: name, result: {},
  request: { type: "object", properties: { tolerance: { type: "string", description: "a knob" } } },
});

const backends = [
  { backend: "fake", ok: true, reason: "available", needs_export: false },
  { backend: "other", ok: true, reason: "available", needs_export: false },
];

function stagesFor(s: (typeof STAGES)[number], state: StageStatus["state"]): StageStatus[] {
  return [{
    id: s.id, label: s.label, default_action: s.action, state,
    actions: [{ id: s.action, label: s.action, op: s.op, reads: [], writes: [], missing_inputs: [], default_backend: "fake", backends }],
  }];
}
const design: Design = { name: "d1", pdk: "ihp", top: "inv", netlist: "netlist.sp", layout: null, stages: {}, created_at: "", updated_at: "" };

function page(s: (typeof STAGES)[number], state: StageStatus["state"] = { status: "idle" }) {
  const ctx: DesignCtx = { name: "d1", design, stages: stagesFor(s, state), error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
  return <DesignContext.Provider value={ctx}><StagePage design="d1" stage={s.id} action={s.id === "netlist" ? s.action : null} /></DesignContext.Provider>;
}

const knob = async () => within(await screen.findByTestId("field-tolerance")).getByRole("textbox") as HTMLInputElement;

describe.each(STAGES)("$label rail", (s) => {
  beforeEach(() => {
    mocks.op.mockReset().mockResolvedValue(opFor(s.op));
    mocks.layoutView.mockReset().mockRejectedValue(new Error("no viewer in tests"));
    mocks.plugins.mockReset().mockResolvedValue([]);
    HTMLCanvasElement.prototype.getContext = (() => null) as never;
  });

  it("keeps a typed parameter and the backend across leaving the stage and coming back", async () => {
    const first = render(page(s));
    await userEvent.type(await knob(), "0.25");
    await userEvent.selectOptions(await screen.findByLabelText("backend"), "other");
    first.unmount(); // the flow rail moved to another stage
    render(page(s));
    expect((await knob()).value).toBe("0.25");
    expect((screen.getByLabelText("backend") as HTMLSelectElement).value).toBe("other");
  });

  it("restores the last run's params and backend from the server when nothing was edited", async () => {
    const state: StageStatus["state"] = { status: "done", action: s.action, backend: "other", last_job: "j1", params: { tolerance: "7" } };
    render(page(s, state));
    expect((await knob()).value).toBe("7");
    expect((screen.getByLabelText("backend") as HTMLSelectElement).value).toBe("other");
  });

  it("keeps an unsaved edit over the last run, and drops it on Reset", async () => {
    const state: StageStatus["state"] = { status: "done", action: s.action, backend: "fake", last_job: "j1", params: { tolerance: "7" } };
    const first = render(page(s, state));
    const k = await knob();
    await userEvent.clear(k);
    await userEvent.type(k, "9");
    first.unmount();
    render(page(s, state));
    expect((await knob()).value).toBe("9");
    await userEvent.click(screen.getByTestId("reset-form"));
    expect((await knob()).value).toBe("7");
  });

  it("follows a newer run made elsewhere when the form was only run from here (not edited since)", async () => {
    mocks.runStage.mockReset().mockResolvedValue({ id: "j2", backend: "fake" });
    const first = render(page(s, { status: "done", action: s.action, backend: "fake", last_job: "j1", params: { tolerance: "1" } }));
    const k = await knob();
    await userEvent.clear(k);
    await userEvent.type(k, "2");
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    expect(mocks.runStage).toHaveBeenCalled();
    first.unmount();
    // back to the stage while the server still says j1: the run's own values stay
    const again = render(page(s, { status: "running", action: s.action, backend: "fake", last_job: "j1", params: { tolerance: "1" } }));
    expect((await knob()).value).toBe("2");
    again.unmount();
    // the CLI ran the action again with other values: the server's params win
    render(page(s, { status: "done", action: s.action, backend: "fake", last_job: "j3", params: { tolerance: "5" } }));
    expect((await knob()).value).toBe("5");
  });
});
