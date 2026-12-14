import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState, type ReactNode } from "react";
import type { Design, OpInfo, PluginInfo, StageStatus } from "../api/types";

const op: OpInfo = {
  name: "layout.place", domain: "layout", summary: "Place",
  result: {},
  request: {
    type: "object",
    required: ["layout"],
    properties: {
      layout: { type: "object" },
      cell: { type: "string" },
      placer: { type: "string", description: "which placer" },
      options: { type: "object" },
    },
  },
};

const plugin = (name: string, extra: Partial<PluginInfo> = {}): PluginInfo => ({
  name, kind: "placer", origin: "entry_point", version: "1", description: `${name} placer`,
  options_schema: { type: "object", properties: {} }, error: null, source: null, ...extra,
});
const rows = plugin("rows", {
  options_schema: { type: "object", properties: { gap: { type: "integer", title: "gap", default: 2 } } },
});
const broken = plugin("broken", { error: "ImportError: no module foo" });

const mocks = vi.hoisted(() => ({
  job: vi.fn(), artifacts: vi.fn(), eventsUrl: vi.fn(), cancel: vi.fn(), netlist: vi.fn().mockResolvedValue({ text: "", diagnostics: [], devices: [] }),
  plugins: vi.fn(), reloadPlugins: vi.fn(), op: vi.fn(), runStage: vi.fn(), layoutView: vi.fn(), layoutMarkers: vi.fn(),
}));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));

import { DesignContext, type DesignCtx } from "../lib/designContext";
import { StagePage } from "../pages/StagePage";
import { PluginPicker } from "../components/PluginPicker";
import { MetricsTable } from "../components/OutputPanel";

const stages: StageStatus[] = [
  {
    id: "placing", label: "Placing", default_action: "place", state: { status: "idle" },
    actions: [{
      id: "place", label: "Place", op: "layout.place", reads: ["layout"], writes: ["layout"], missing_inputs: [],
      default_backend: "native",
      backends: [{ backend: "native", ok: true, reason: "available", needs_export: false }],
    }],
  },
];
const design: Design = {
  name: "d1", pdk: "ihp", top: "inv", netlist: "netlist.sp",
  layout: { kind: "native", run_dir: "/x/native", backend: "native", cell: "inv" }, stages: {}, created_at: "", updated_at: "",
};

function wrap(children: ReactNode) {
  const ctx: DesignCtx = {
    name: "d1", design, stages, error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn(),
  };
  return <DesignContext.Provider value={ctx}>{children}</DesignContext.Provider>;
}

describe("Placing stage plugin picker", () => {
  beforeEach(() => {
    mocks.plugins.mockReset().mockResolvedValue([rows, broken]);
    mocks.reloadPlugins.mockReset().mockResolvedValue([]);
    mocks.op.mockReset().mockResolvedValue(op);
    mocks.runStage.mockReset().mockResolvedValue({ id: "job1" });
    mocks.job.mockReset().mockResolvedValue({
      id: "job1", op: "layout.place", backend: "native", state: "succeeded", events: [], run_dir: "",
      result: { ok: true, metrics: { hpwl_um: 3.5 }, messages: [] },
    });
    mocks.artifacts.mockReset().mockResolvedValue([]);
    mocks.eventsUrl.mockReset().mockReturnValue("ws://localhost/none");
    vi.stubGlobal("WebSocket", class { onmessage = null; onclose = null; onerror = null; close() {} });
    mocks.layoutView.mockReset().mockRejectedValue(new Error("no viewer in tests"));
    HTMLCanvasElement.prototype.getContext = (() => null) as never;
  });

  it("lists plugins, disables broken ones with the error and shows the options form", async () => {
    render(wrap(<StagePage design="d1" stage="placing" action={null} />));
    const select = await screen.findByRole("combobox", { name: "placer" });
    expect(mocks.plugins).toHaveBeenCalledWith("placer");
    const bad = screen.getByRole("option", { name: /broken - failed to load: ImportError/ }) as HTMLOptionElement;
    expect(bad.disabled).toBe(true);
    expect(screen.queryByTestId("field-placer")).toBeNull(); // replaced by the picker
    expect(screen.queryByTestId("field-options")).toBeNull();
    await userEvent.selectOptions(select, "rows");
    expect(await screen.findByTestId("field-gap")).toBeInTheDocument();
  });

  it("sends the chosen placer and its options", async () => {
    render(wrap(<StagePage design="d1" stage="placing" action={null} />));
    await userEvent.selectOptions(await screen.findByRole("combobox", { name: "placer" }), "rows");
    const gap = await screen.findByTestId("field-gap");
    const input = gap.querySelector("input") as HTMLInputElement;
    await userEvent.clear(input);
    await userEvent.type(input, "5");
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    const body = mocks.runStage.mock.calls[0]![2] as { params: Record<string, unknown> };
    expect(body.params).toEqual({ placer: "rows", options: { gap: 5 } });
    expect(await screen.findByRole("table", { name: "metrics" })).toHaveTextContent("hpwl_um");
  });

  it("reloads the plugins", async () => {
    render(wrap(<StagePage design="d1" stage="placing" action={null} />));
    await screen.findByRole("combobox", { name: "placer" });
    mocks.plugins.mockResolvedValue([rows, broken, plugin("fresh")]);
    await userEvent.click(screen.getByRole("button", { name: /Reload plugins/ }));
    expect(mocks.reloadPlugins).toHaveBeenCalled();
    expect(await screen.findByRole("option", { name: "fresh" })).toBeInTheDocument();
  });

  it("falls back to the generic fields when no plugin is listed", async () => {
    mocks.plugins.mockResolvedValue([]);
    render(wrap(<StagePage design="d1" stage="placing" action={null} />));
    expect(await screen.findByTestId("field-placer")).toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "placer" })).toBeNull();
  });
});

describe("PluginPicker alone", () => {
  function Harness() {
    const [params, setParams] = useState<Record<string, unknown>>({ placer: "rows", options: { gap: 1 } });
    return (
      <>
        <PluginPicker field="placer" plugins={[rows, plugin("anneal")]} params={params} onChange={setParams} onReload={() => undefined} />
        <output data-testid="params">{JSON.stringify(params)}</output>
      </>
    );
  }
  it("drops the options when another plugin is chosen", async () => {
    render(<Harness />);
    expect(screen.getByTestId("params")).toHaveTextContent('"gap":1');
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "placer" }), "anneal");
    expect(screen.getByTestId("params")).toHaveTextContent('{"placer":"anneal"}');
  });
});

describe("MetricsTable", () => {
  it("renders one row per metric", () => {
    render(<MetricsTable metrics={{ hpwl_um: 12.34567, shorts: 0, solver: "maze" }} />);
    const table = screen.getByRole("table", { name: "metrics" });
    expect(table).toHaveTextContent("hpwl_um");
    expect(table).toHaveTextContent("12.3457");
    expect(table).toHaveTextContent("maze");
    expect(screen.getAllByRole("row")).toHaveLength(4);
  });
});
