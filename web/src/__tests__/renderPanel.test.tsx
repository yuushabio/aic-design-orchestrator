import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ActionStatus, Design } from "../api/types";
import type { DesignRenders, RenderInfo } from "../api/renders";
import type { LayoutViewData } from "../lib/layoutView";
import {
  CURRENT, INITIAL_COMPARE, metricRows, setSide, sourceBackends, toggleCompare, unionLayers, allRenders, findRender, renderLabel, choiceSource,
} from "../lib/renderSource";

const mocks = vi.hoisted(() => ({ fetchRenders: vi.fn(), createCellRenders: vi.fn(), job: vi.fn() }));
vi.mock("../api/renders", () => ({ fetchRenders: mocks.fetchRenders, fetchRenderView: vi.fn(), createCellRenders: mocks.createCellRenders }));
vi.mock("../store/settings", () => ({ api: { job: mocks.job }, useSettings: () => ({ token: "" }) }));

// A stand-in viewer that exposes the link and the source, so the test can check what is shared.
vi.mock("../components/LayoutViewer", async () => {
  const React = await import("react");
  const fake = (layers: string[]) => ({ layers: layers.map((n, i) => ({ key: `${i + 1}/0`, layer: i + 1, datatype: 0, name: n })) });
  return {
    LayoutPanel: ({ design, stateKey }: { design: { name: string }; stateKey?: string }) => <div data-testid="panel-current" data-statekey={stateKey ?? ""}>current layout of {design.name}</div>,
    LayoutViewer: ({ source, link, onData, stateKey }: { source: Record<string, string>; stateKey?: string; link?: { id: string; view: { x0Um: number; pxPerUm: number } | null; setView: (v: unknown) => void; vis: Record<string, boolean>; setVis: (f: (p: Record<string, boolean>) => Record<string, boolean>) => void }; onData?: (d: unknown) => void }) => {
      React.useEffect(() => { onData?.(fake(source["job"] === "00002-b" ? ["Metal1", "Metal3"] : ["Metal1", "Metal2"])); }, [source["job"], onData]);
      const id = link?.id ?? "solo";
      return (
        <div data-testid={`viewer-${id}`} data-source={source["kind"] === "render" ? source["job"] : source["kind"]} data-preview={String((source as Record<string, unknown>)["preview"] === true)} data-statekey={stateKey ?? ""}>
          view={link?.view ? `${link.view.x0Um}@${link.view.pxPerUm}` : "none"} vis1={String(link?.vis["1/0"] !== false)}
          <button onClick={() => link?.setView({ x0Um: 5, y0Um: 1, pxPerUm: 20, from: id })}>pan {id}</button>
        </div>
      );
    },
  };
});

import { CompareView, GridView, RenderPanel } from "../components/RenderPanel";

const render1 = (over: Partial<RenderInfo>): RenderInfo => ({
  job: "00001-a", backend: "native", op: "layout.place", action: "place", stage: "placing", created_at: "2026-11-08T10:00:00Z", finished_at: null,
  layout: null, gds: "placed.gds", cell: "ota5", viewable: true, reason: null, snapshot: true, current: false, gallery: false, preview: false, metrics: {}, drc: null, badges: [], render_only: false, placement: false, ...over,
});
const rows = render1({ job: "00001-a", metrics: { hpwl_um: 120.5, bbox_area_um2: 900, vias: 12, unrouted: 0 }, drc: 3 });
const anneal = render1({ job: "00002-b", created_at: "2026-11-08T10:05:00Z", current: true, metrics: { hpwl_um: 98.25, bbox_area_um2: 1000, vias: 12, unrouted: 1 } });
const broken = render1({ job: "00003-c", backend: "aicl-copilot-studio", viewable: false, reason: "aicl canvas c1: no GDS exported yet", snapshot: false, gds: null });
const renders: DesignRenders = {
  design: "d1", stage: "placing",
  backends: [{ backend: "native", renders: [anneal, rows] }, { backend: "aicl-copilot-studio", renders: [broken] }],
};

const act: ActionStatus = {
  id: "place", label: "Place", op: "layout.place", reads: ["layout"], writes: ["layout"], missing_inputs: [], default_backend: "native",
  backends: [
    { backend: "native", ok: true, reason: "uses the native layout", needs_export: false },
    { backend: "aicl-copilot-studio", ok: true, reason: "AICL canvas", needs_export: false },
    { backend: "align", ok: false, reason: "layout is a native run: only native can continue it", needs_export: false },
  ],
};
const design: Design = {
  name: "d1", pdk: "ihp", top: "ota5", netlist: "n.sp", layout: { kind: "native", run_dir: "/r", cell: "ota5", backend: "native" },
  stages: { placing: { status: "done", last_job: "00002-b" } }, created_at: "", updated_at: "u1",
};

beforeEach(() => { mocks.fetchRenders.mockReset().mockResolvedValue(renders); });

describe("render source logic", () => {
  const src = sourceBackends(act, renders);

  it("lists every backend that can run the action, plus ones with only past renders", () => {
    expect(src.map((s) => [s.backend, s.ok, s.renders.length])).toEqual([["native", true, 2], ["aicl-copilot-studio", true, 1], ["align", false, 0]]);
    const extra = sourceBackends(act, { ...renders, backends: [...renders.backends, { backend: "magic", renders: [render1({ job: "9", backend: "magic" })] }] });
    expect(extra.find((s) => s.backend === "magic")).toMatchObject({ ok: false });
    expect(sourceBackends(undefined, null)).toEqual([]);
  });

  it("orders renders newest first and finds the current one", () => {
    expect(allRenders(src).map((r) => r.job)).toEqual(["00003-c", "00002-b", "00001-a"]);
    expect(findRender(src, CURRENT)?.job).toBe("00002-b");
    expect(findRender(src, { job: "00001-a" })?.job).toBe("00001-a");
    expect(findRender(src, { job: "nope" })).toBeNull();
    expect(renderLabel(anneal)).toBe("place · 11-08 10:05 · hpwl 98.25");
  });

  it("maps a choice to a viewer source", () => {
    expect(choiceSource("d1", CURRENT)).toEqual({ kind: "design", design: "d1" });
    expect(choiceSource("d1", { job: "00001-a" })).toEqual({ kind: "render", design: "d1", job: "00001-a" });
  });

  it("compare state: B defaults to the newest other viewable render and each side changes alone", () => {
    const on = toggleCompare(INITIAL_COMPARE, src);
    expect(on).toEqual({ on: true, a: CURRENT, b: { job: "00001-a" } }); // A is the current (00002-b); 00003-c is not viewable
    const b = setSide(on, "b", { job: "00002-b" });
    expect(b.a).toEqual(CURRENT);
    expect(b.b).toEqual({ job: "00002-b" });
    expect(toggleCompare(b, src)).toMatchObject({ on: false, b: { job: "00002-b" } });
    expect(toggleCompare(INITIAL_COMPARE, [])).toMatchObject({ on: true, b: CURRENT }); // nothing to compare with
  });

  it("builds the metrics table and marks the lower value", () => {
    const t = metricRows([anneal, rows]);
    expect(t.map((r) => r.key)).toEqual(["bbox_area_um2", "hpwl_um", "vias", "unrouted", "drc"]);
    const hpwl = t.find((r) => r.key === "hpwl_um")!;
    expect(hpwl.values).toEqual(["98.25", "120.5"]);
    expect(hpwl.best).toBe(0);
    expect(t.find((r) => r.key === "bbox_area_um2")!.best).toBe(1);
    expect(t.find((r) => r.key === "vias")!.best).toBeNull(); // equal
    expect(t.find((r) => r.key === "drc")!.values).toEqual([null, "3"]);
    expect(metricRows([null, null])).toEqual([]);
  });

  it("merges the layers of both sides once", () => {
    const l = (key: string, layer: number, name: string) => ({ key, layer, datatype: 0, name }) as LayoutViewData["layers"][number];
    expect(unionLayers([l("1/0", 1, "1/0")], [l("1/0", 1, "Activ.drawing")]).map((x) => x.name)).toEqual(["Activ.drawing"]);
    expect(unionLayers([l("1/0", 1, "Activ.drawing")], [l("1/0", 1, "1/0")]).map((x) => x.name)).toEqual(["Activ.drawing"]);
    expect(unionLayers([l("2/0", 2, "M2"), l("1/0", 1, "M1")], [l("1/0", 1, "other"), l("3/0", 3, "M3")], undefined).map((x) => x.name)).toEqual(["M1", "M2", "M3"]);
  });
});

describe("RenderPanel", () => {
  it("shows the design's current layout by default and lists backends in the open selector", async () => {
    render(<RenderPanel design={design} stage="placing" act={act} />);
    expect(screen.getByTestId("panel-current")).toBeInTheDocument();
    await waitFor(() => expect(mocks.fetchRenders).toHaveBeenCalledWith("d1", "placing"));
    await userEvent.click(await screen.findByRole("button", { name: "render source" }));
    const list = screen.getByRole("listbox", { name: "render source options" });
    const native = within(within(list).getByTestId("source-native"));
    expect(native.getAllByRole("option")).toHaveLength(2);
    expect(native.getByText(/available/)).toBeInTheDocument();
    const align = within(list).getByTestId("source-align");
    expect(align).toHaveTextContent("unavailable");
    expect(align).toHaveTextContent("only native can continue it");
    expect(within(align).getByText("no layouts produced yet")).toBeInTheDocument();
    const off = within(within(list).getByTestId("source-aicl-copilot-studio")).getByRole("option");
    expect(off).toHaveAttribute("aria-disabled", "true");
    expect(off).toHaveTextContent("no GDS exported yet");
  });

  it("does not say 'available' twice when the backend's reason is just that", async () => {
    const plain: ActionStatus = { ...act, backends: [{ backend: "native", ok: true, reason: "available", needs_export: false }] };
    render(<RenderPanel design={design} stage="placing" act={plain} />);
    await userEvent.click(await screen.findByRole("button", { name: "render source" }));
    const header = screen.getByTestId("source-native").firstElementChild as HTMLElement;
    expect(header.textContent?.match(/available/g)).toHaveLength(1);
  });

  it("selecting a render shows it in the viewer through the renders route", async () => {
    render(<RenderPanel design={design} stage="placing" act={act} />);
    await userEvent.click(await screen.findByRole("button", { name: "render source" }));
    await userEvent.click(within(screen.getByTestId("source-native")).getByText(/11-08 10:00/));
    expect(screen.getByTestId("viewer-solo")).toHaveAttribute("data-source", "00001-a");
    expect(screen.queryByTestId("panel-current")).toBeNull();
    expect(screen.queryByRole("listbox")).toBeNull(); // closes on pick
    // a render that cannot be viewed is not selectable
    await userEvent.click(screen.getByRole("button", { name: "render source" }));
    await userEvent.click(within(screen.getByTestId("source-aicl-copilot-studio")).getByRole("option"));
    expect(screen.getByTestId("viewer-solo")).toHaveAttribute("data-source", "00001-a");
    // back to the current layout
    await userEvent.click(screen.getByText("Current layout"));
    expect(screen.getByTestId("panel-current")).toBeInTheDocument();
  });

  it("compare: two viewers share zoom/pan in um and layer toggles, with a metrics table", async () => {
    render(<RenderPanel design={design} stage="placing" act={act} />);
    const toggle = await screen.findByRole("button", { name: /Compare/ });
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    const a = screen.getByTestId("viewer-a"), b = screen.getByTestId("viewer-b");
    expect(a).toHaveAttribute("data-source", "design");
    expect(b).toHaveAttribute("data-source", "00001-a");
    // pan in A is seen by B in the same um coordinates
    expect(b).toHaveTextContent("view=none");
    await userEvent.click(within(a).getByRole("button", { name: "pan a" }));
    expect(screen.getByTestId("viewer-b")).toHaveTextContent("view=5@20");
    expect(screen.getByTestId("compare-view")).toHaveAttribute("data-linked-scale", "20");
    // layers of both sides appear once and toggle in both
    expect(screen.getAllByLabelText(/shared layer/).map((e) => e.getAttribute("aria-label"))).toEqual(["shared layer Metal1", "shared layer Metal2"]);
    await userEvent.click(screen.getByLabelText("shared layer Metal1"));
    expect(screen.getByTestId("viewer-a")).toHaveTextContent("vis1=false");
    expect(screen.getByTestId("viewer-b")).toHaveTextContent("vis1=false");
    // one legend for the comparison, on the right of the canvases (after them in the layout)
    const legend = screen.getByTestId("shared-legend");
    expect(legend).toHaveAttribute("data-side", "right");
    expect(screen.getByTestId("viewer-b").compareDocumentPosition(legend) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(legend.parentElement?.firstElementChild).not.toBe(legend);
    await userEvent.click(within(legend).getByRole("button", { name: "collapse legend" }));
    expect(legend).toHaveAttribute("data-collapsed", "true");
    expect(within(legend).getAllByLabelText(/shared layer/)).toHaveLength(2); // swatch strip keeps the toggles
    await userEvent.click(within(legend).getByRole("button", { name: "show layer names" }));
    expect(legend).toHaveAttribute("data-collapsed", "false");
    // metrics
    const table = screen.getByRole("table", { name: "metrics comparison" });
    expect(within(table).getByTestId("metric-hpwl_um")).toHaveTextContent("HPWL (µm)98.25120.5");
    expect(within(table).getByTestId("metric-drc")).toHaveTextContent("DRC violations-3");
    // each side has its own source select
    await userEvent.click(screen.getByRole("button", { name: "source B" }));
    await userEvent.click(within(screen.getByRole("listbox", { name: "source B options" })).getByText("Current layout"));
    expect(screen.getByTestId("viewer-b")).toHaveAttribute("data-source", "design");
    expect(screen.getByTestId("viewer-a")).toHaveAttribute("data-source", "design");
    // and compare turns off again
    await userEvent.click(toggle);
    expect(screen.queryByTestId("compare-view")).toBeNull();
  });

  it("disables Compare when there is nothing to compare", async () => {
    mocks.fetchRenders.mockResolvedValue({ design: "d1", stage: "placing", backends: [] });
    render(<RenderPanel design={design} stage="placing" act={act} />);
    await screen.findByRole("button", { name: "render source" });
    expect(screen.getByRole("button", { name: /Compare/ })).toBeDisabled();
  });

  it("Cell creation: creates on all backends without applying, then lists the renders with their badges", async () => {
    const cellAct: ActionStatus = { ...act, id: "from_netlist", op: "layout.create_from_netlist" };
    const magical = render1({ job: "00009-m", backend: "magical", stage: "cell", action: "from_netlist", render_only: true, badges: ["mock PDK"], metrics: {} });
    mocks.fetchRenders.mockResolvedValueOnce({ design: "d1", stage: "cell", backends: [] }).mockResolvedValue({ design: "d1", stage: "cell", backends: [{ backend: "magical", renders: [magical] }] });
    mocks.createCellRenders.mockResolvedValue({ id: "00008-p" });
    mocks.job.mockResolvedValue({ id: "00008-p", state: "succeeded" });
    render(<RenderPanel design={design} stage="cell" act={cellAct} />);
    await userEvent.click(await screen.findByRole("button", { name: /Create with all backends/ }));
    expect(mocks.createCellRenders).toHaveBeenCalledWith("d1");
    await waitFor(() => expect(mocks.fetchRenders).toHaveBeenCalledTimes(2));
    await userEvent.click(await screen.findByRole("button", { name: "render source" }));
    const opt = await within(await screen.findByTestId("source-magical")).findByRole("option");
    expect(opt).toHaveTextContent("[mock PDK]");
    expect(opt).toHaveTextContent("(not applied)");
  });

  it("only the Cell creation stage offers Create with all backends", async () => {
    render(<RenderPanel design={design} stage="placing" act={act} />);
    await screen.findByRole("button", { name: "render source" });
    expect(screen.queryByRole("button", { name: /Create with all backends/ })).toBeNull();
  });

  it("grid: all selected renders at once, linked zoom, shared layers and one metrics column each", async () => {
    const cellAct: ActionStatus = { ...act, id: "from_netlist", op: "layout.create_from_netlist" };
    const mk = (job: string, backend: string, metrics: RenderInfo["metrics"], badges: string[] = []) =>
      render1({ job, backend, stage: "cell", render_only: true, gallery: true, badges, metrics, created_at: `2026-11-08T10:0${job.slice(1, 2)}:00Z` });
    const cell: DesignRenders = {
      design: "d1", stage: "cell",
      backends: [
        { backend: "native", renders: [mk("05-n", "native", { devices: 5, cell_bbox_um2: 222.7, device_area_um2: 69.3, runtime_s: 2.6 }), mk("01-o", "native", { devices: 5 })] },
        { backend: "aicl-copilot-studio", renders: [mk("04-a", "aicl-copilot-studio", { devices: 5, cell_bbox_um2: 31.5, runtime_s: 1.3 })] },
        { backend: "align", renders: [mk("03-l", "align", { devices: 3, runtime_s: 41 }, ["widths adjusted"])] },
        { backend: "magical", renders: [mk("02-m", "magical", { devices: 5 }, ["mock PDK"])] },
        { backend: "bag", renders: [mk("06-b", "bag", { devices: 1 }, ["template cell"])] },
      ],
    };
    mocks.fetchRenders.mockResolvedValue(cell);
    render(<RenderPanel design={design} stage="cell" act={cellAct} />);
    const gridBtn = await screen.findByRole("button", { name: /Grid/ });
    await waitFor(() => expect(gridBtn).toBeEnabled());
    await userEvent.click(gridBtn);
    // the preset: the newest render of each backend, five panels in three columns
    const grid = await screen.findByTestId("grid-view");
    expect(grid).toHaveAttribute("data-panels", "5");
    expect(grid).toHaveAttribute("data-columns", "3");
    for (const job of ["04-a", "03-l", "06-b", "02-m", "05-n"]) expect(screen.getByTestId(`grid-panel-${job}`)).toBeInTheDocument();
    expect(screen.queryByTestId("grid-panel-01-o")).toBeNull();
    // each panel names its backend and shows its badges
    expect(screen.getByTestId("grid-panel-03-l")).toHaveTextContent("align");
    expect(screen.getByTestId("grid-panel-03-l")).toHaveTextContent("widths adjusted");
    expect(screen.getByTestId("grid-panel-02-m")).toHaveTextContent("mock PDK");
    expect(screen.getByTestId("grid-panel-06-b")).toHaveTextContent("template cell");
    // zoom and pan are linked across all panels, in um
    await userEvent.click(within(screen.getByTestId("viewer-05-n")).getByRole("button", { name: "pan 05-n" }));
    for (const job of ["04-a", "03-l", "06-b", "02-m"]) expect(screen.getByTestId(`viewer-${job}`)).toHaveTextContent("view=5@20");
    expect(grid).toHaveAttribute("data-linked-scale", "20");
    // one shared layer list, on the right of the panels
    const legend = screen.getByTestId("shared-legend");
    expect(legend).toHaveAttribute("data-side", "right");
    expect(screen.getAllByTestId("shared-legend")).toHaveLength(1);
    expect(screen.getByTestId("grid-panel-05-n").compareDocumentPosition(legend) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    await userEvent.click(screen.getByLabelText("shared layer Metal1"));
    for (const job of ["04-a", "03-l", "06-b", "02-m", "05-n"]) expect(screen.getByTestId(`viewer-${job}`)).toHaveTextContent("vis1=false");
    // a metrics table with one column per render
    const table = screen.getByRole("table", { name: "grid metrics" });
    expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Metric", "aicl-copilot-studio", "alignwidths adjusted", "bag" + "template cell", "magicalmock PDK", "native"]);
    expect(within(table).getByTestId("gridmetric-devices")).toHaveTextContent("Devices53155");
    expect(within(table).getByTestId("gridmetric-cell_bbox_um2")).toHaveTextContent("Cell bbox area (µm²)31.5---222.7");
    expect(within(table).getByTestId("gridmetric-runtime_s")).toHaveTextContent("Runtime (s)1.341--2.6");
    // pick the renders by hand: 2 are enough, the seventh does not exist
    await userEvent.click(screen.getByRole("button", { name: "grid renders" }));
    await userEvent.click(screen.getByLabelText("grid native 05-n"));
    await userEvent.click(screen.getByLabelText("grid bag 06-b"));
    await userEvent.click(screen.getByLabelText("grid magical 02-m"));
    expect(screen.getByTestId("grid-view")).toHaveAttribute("data-panels", "2");
    expect(screen.getByTestId("grid-view")).toHaveAttribute("data-columns", "2");
    await userEvent.click(screen.getByLabelText("grid align 03-l"));
    expect(screen.getByTestId("grid-empty")).toHaveTextContent("Select 2 to 6 renders");
    await userEvent.click(screen.getByTestId("preset-latest"));
    expect(screen.getByTestId("grid-view")).toHaveAttribute("data-panels", "5");
    // Compare and Grid exclude each other
    await userEvent.click(screen.getByRole("button", { name: /Compare/ }));
    expect(screen.queryByTestId("grid-view")).toBeNull();
    expect(screen.getByTestId("compare-view")).toBeInTheDocument();
  });

  it("GridView alone renders the renders it is given", () => {
    const src = sourceBackends(act, renders);
    render(<GridView design="d1" sources={src} state={{ on: true, jobs: ["00001-a", "00002-b"] }} onChange={() => {}} />);
    expect(screen.getByTestId("viewer-00001-a")).toHaveAttribute("data-source", "00001-a");
    expect(screen.getByTestId("viewer-00002-b")).toHaveAttribute("data-source", "00002-b");
  });

  it("CompareView alone renders the sources it is given", () => {
    const src = sourceBackends(act, renders);
    render(<CompareView design="d1" sources={src} state={{ on: true, a: { job: "00001-a" }, b: { job: "00002-b" } }} onChange={() => {}} />);
    expect(screen.getByTestId("viewer-a")).toHaveAttribute("data-source", "00001-a");
    expect(screen.getByTestId("viewer-b")).toHaveAttribute("data-source", "00002-b");
  });
});
