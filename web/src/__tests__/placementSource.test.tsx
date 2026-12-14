import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import type { Design, OpInfo, StageStatus } from "../api/types";
import type { DesignRenders, RenderInfo } from "../api/renders";

const op: OpInfo = {
  name: "layout.route", domain: "layout", summary: "Route", result: {},
  request: {
    type: "object", required: ["layout"],
    properties: {
      layout: { type: "object" }, netlist_path: { type: "string" }, placement_path: { type: "string" },
      name: { type: "string" }, top: { type: "string" }, router: { type: "string" }, options: { type: "object" },
    },
  },
};

const mocks = vi.hoisted(() => ({
  plugins: vi.fn(), reloadPlugins: vi.fn(), op: vi.fn(), runStage: vi.fn(), layoutView: vi.fn(), layoutMarkers: vi.fn(),
  stageBackends: vi.fn(), algorithms: vi.fn(), fetchRenders: vi.fn(), netlist: vi.fn().mockResolvedValue({ text: "", diagnostics: [], devices: [] }),
}));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../api/renders", () => ({ fetchRenders: mocks.fetchRenders, fetchRenderView: vi.fn(), createCellRenders: vi.fn() }));

import { DesignContext, type DesignCtx } from "../lib/designContext";
import { StagePage } from "../pages/StagePage";

const stages: StageStatus[] = [
  {
    id: "routing", label: "Routing", default_action: "route", state: { status: "idle" },
    actions: [{
      id: "route", label: "Route", op: "layout.route", reads: ["layout"], writes: ["layout"], missing_inputs: [],
      default_backend: "native",
      backends: [
        { backend: "native", ok: true, reason: "available", needs_export: false },
        { backend: "aicl-copilot-studio", ok: false, reason: "layout is a native run: only native can continue it", needs_export: false },
      ],
    }],
  },
];
const design: Design = {
  name: "d1", pdk: "ihp", top: "ota", netlist: "netlist.sp",
  layout: { kind: "native", run_dir: "/r", backend: "native", cell: "ota" }, stages: {}, created_at: "", updated_at: "u1",
};
const r = (over: Partial<RenderInfo>): RenderInfo => ({
  job: "00002-a", backend: "native", op: "layout.place", action: "place", stage: "placing", created_at: "2026-11-08T10:00:00",
  finished_at: null, layout: null, gds: null, cell: null, viewable: false, reason: null, snapshot: false, current: false,
  gallery: false, preview: false, metrics: {}, drc: null, badges: [], render_only: false, placement: true, ...over,
});
const renders: DesignRenders = {
  design: "d1", stage: "placing",
  backends: [
    { backend: "native", renders: [r({ job: "00002-a" })] },
    { backend: "magical", renders: [r({ job: "00001-m", backend: "magical", placement: false })] },
  ],
};

function wrap(children: ReactNode) {
  const ctx: DesignCtx = {
    name: "d1", design, stages, error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn(),
  };
  return <DesignContext.Provider value={ctx}>{children}</DesignContext.Provider>;
}

describe("Routing: placement source", () => {
  beforeEach(() => {
    mocks.plugins.mockReset().mockResolvedValue([]);
    mocks.algorithms.mockReset().mockResolvedValue([]);
    mocks.op.mockReset().mockResolvedValue(op);
    mocks.runStage.mockReset().mockRejectedValue(new Error("stop after the request"));
    mocks.layoutView.mockReset().mockRejectedValue(new Error("no viewer in tests"));
    mocks.fetchRenders.mockReset().mockResolvedValue(renders);
    mocks.stageBackends.mockReset().mockResolvedValue([
      { backend: "native", ok: true, reason: "routes the aicl placement on native IHP devices rebuilt from the netlist (job 00002-a)", needs_export: false },
      { backend: "aicl-copilot-studio", ok: true, reason: "routes the aicl placement on a fresh AICL canvas (job 00002-a)", needs_export: false },
    ]);
    HTMLCanvasElement.prototype.getContext = (() => null) as never;
  });

  it("lists the placing jobs and disables those without a placement", async () => {
    render(wrap(<StagePage design="d1" stage="routing" action={null} />));
    const sel = (await screen.findByLabelText("placement source")) as HTMLSelectElement;
    await waitFor(() => expect(screen.getByRole("option", { name: /00001-m/ })).toBeInTheDocument());
    expect(screen.getByRole("option", { name: /00001-m.*no placement/ })).toBeDisabled();
    expect(screen.getByRole("option", { name: /00002-a/ })).not.toBeDisabled();
    expect(sel.value).toBe("");
    expect(mocks.stageBackends).not.toHaveBeenCalled();
  });

  it("asks which backends can route the chosen placement and sends placement_from", async () => {
    render(wrap(<StagePage design="d1" stage="routing" action={null} />));
    const sel = await screen.findByLabelText("placement source");
    await waitFor(() => expect(screen.getByRole("option", { name: /00002-a/ })).toBeInTheDocument());
    await userEvent.selectOptions(sel, "00002-a");
    await waitFor(() => expect(mocks.stageBackends).toHaveBeenCalledWith("d1", "routing", { action: "route", placement_from: "00002-a" }));
    const aicl = await screen.findByRole("option", { name: /^aicl-copilot-studio$/ });
    expect(aicl).not.toBeDisabled();
    expect(aicl).toHaveAttribute("title", expect.stringContaining("fresh AICL canvas"));
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage.mock.calls[0]?.[2].params).toMatchObject({ placement_from: "00002-a" });
  });
});
