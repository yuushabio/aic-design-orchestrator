import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { LayoutViewData, MarkerSet } from "../lib/layoutView";

const mocks = vi.hoisted(() => ({ layoutView: vi.fn(), artifactView: vi.fn(), layoutMarkers: vi.fn(), renderView: vi.fn() }));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../api/renders", () => ({ fetchRenderView: mocks.renderView, fetchRenders: vi.fn() }));

import { LayoutPanel, LayoutViewer } from "../components/LayoutViewer";

const data: LayoutViewData = {
  dbu: 0.001, cell: "TOP", tops: ["TOP"], cells: [{ name: "SUB", children: [] }, { name: "TOP", children: ["SUB"] }],
  bbox: [0, 0, 4000, 2000], total_shapes: 300000, shown_shapes: 200000, truncated: true, labels: [],
  layers: [
    { key: "8/0", layer: 8, datatype: 0, name: "Metal1.drawing", color: "#39bfff", frame: "#39bfff", pattern: "solid", boxes: [0, 0, 4000, 500], polys: [], count: 1 },
    { key: "10/0", layer: 10, datatype: 0, name: "Metal2.drawing", color: "#ccccd9", frame: "#ccccd9", pattern: "hatch-l", boxes: [], polys: [[0, 0, 0, 10, 10, 10]], count: 1 },
  ],
  nets: { wires: [{ net: "vdd", layer: "Metal1", width: 100, points: [0, 0, 100, 0] }], vias: [], unrouted: ["out"] },
};
const markers: MarkerSet = {
  job: "j1", file: "x.lyrdb", top_cell: "TOP", truncated: false,
  categories: [{ name: "M1.a", description: "min width", count: 2, items: [{ cell: "TOP", shapes: [], bbox: [0, 0, 1, 1] }, { cell: "TOP", shapes: [], bbox: [5, 0, 6, 1] }] }],
};

beforeEach(() => {
  HTMLCanvasElement.prototype.getContext = (() => null) as never;
  mocks.layoutView.mockReset().mockResolvedValue(data);
  mocks.artifactView.mockReset().mockResolvedValue({ ...data, truncated: false, nets: null });
  mocks.layoutMarkers.mockReset().mockResolvedValue(markers);
  mocks.renderView.mockReset();
});

describe("LayoutViewer", () => {
  it("lists layers with counts, toggles and solos them", async () => {
    render(<LayoutViewer source={{ kind: "design", design: "d1" }} />);
    const m1 = await screen.findByLabelText("layer Metal1.drawing");
    const m2 = screen.getByLabelText("layer Metal2.drawing");
    expect(m1).toBeChecked(); expect(m2).toBeChecked();
    expect(mocks.layoutView).toHaveBeenCalledWith("d1", null, 200000);
    await userEvent.click(m1);
    expect(m1).not.toBeChecked();
    await userEvent.click(screen.getByRole("button", { name: "None" }));
    expect(m2).not.toBeChecked();
    await userEvent.click(screen.getByRole("button", { name: "All" }));
    expect(m1).toBeChecked();
    await userEvent.click(screen.getByRole("button", { name: "solo Metal2.drawing" }));
    expect(m1).not.toBeChecked(); expect(m2).toBeChecked();
    fireEvent.click(screen.getByTestId("layer-8/0"), { altKey: true }); // alt-click solos
    expect(m1).toBeChecked(); expect(m2).not.toBeChecked();
  });

  it("warns about decimation and asks for more shapes", async () => {
    render(<LayoutViewer source={{ kind: "design", design: "d1" }} />);
    expect(await screen.findByRole("status")).toHaveTextContent("Showing the 200,000 largest of 300,000 shapes");
    await userEvent.click(screen.getByRole("button", { name: /Load up to 1,000,000/ }));
    await waitFor(() => expect(mocks.layoutView).toHaveBeenLastCalledWith("d1", null, 1_000_000));
  });

  it("picks another cell", async () => {
    render(<LayoutViewer source={{ kind: "design", design: "d1" }} />);
    const pick = await screen.findByLabelText("cell");
    await waitFor(() => expect(pick).toHaveValue("TOP"));
    await userEvent.selectOptions(pick, "SUB");
    await waitFor(() => expect(mocks.layoutView).toHaveBeenLastCalledWith("d1", "SUB", 200000));
  });

  it("shows DRC categories with counts and opens the item list", async () => {
    render(<LayoutViewer source={{ kind: "design", design: "d1" }} drcJob="j1" />);
    expect(await screen.findByRole("tab", { name: "DRC (2)" })).toBeInTheDocument();
    expect(mocks.layoutMarkers).toHaveBeenCalledWith("d1", "j1");
    const row = await screen.findByTestId("cat-M1.a");
    expect(row).toHaveTextContent("2");
    await userEvent.click(screen.getByRole("button", { name: "M1.a" }));
    expect(screen.getByRole("button", { name: /#2 \(5\.000, 0\.0000\)/ })).toBeInTheDocument();
  });

  it("offers a net list when routed nets are present", async () => {
    render(<LayoutViewer source={{ kind: "design", design: "d1" }} />);
    await userEvent.click(await screen.findByRole("tab", { name: "Nets (1)" }));
    expect(screen.getByRole("button", { name: "vdd" })).toBeInTheDocument();
    expect(screen.getByText(/Unrouted: out/)).toBeInTheDocument();
  });

  it("loads a job artifact", async () => {
    render(<LayoutViewer source={{ kind: "artifact", job: "j9", name: "out/a.gds" }} />);
    await screen.findByLabelText("layer Metal1.drawing");
    expect(mocks.artifactView).toHaveBeenCalledWith("j9", "out/a.gds", null, 200000);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("shows a load error", async () => {
    mocks.layoutView.mockReset().mockRejectedValue(new Error("layout dump failed"));
    render(<LayoutViewer source={{ kind: "design", design: "d1" }} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("layout dump failed");
  });
});

describe("LayoutViewer labels", () => {
  beforeEach(() => window.localStorage.clear());
  it("keeps labels and pins in the Layers legend, not the toolbar, and remembers them", async () => {
    window.localStorage.setItem("aicdo.layout.labels", JSON.stringify({ mode: "off", pins: false }));
    const { unmount } = render(<LayoutViewer source={{ kind: "design", design: "d1" }} />);
    const show = await screen.findByLabelText("show labels");
    expect(show).not.toBeChecked(); // migrated old "off"
    expect(screen.getByTestId("legend-labels")).toBeInTheDocument();
    expect(screen.getByTestId("legend-pins")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "label settings" })).toBeNull();
    expect(screen.getByLabelText("label scope")).toBeDisabled();
    await userEvent.click(show);
    await userEvent.selectOptions(screen.getByLabelText("label scope"), "all");
    await userEvent.click(screen.getByLabelText("highlight pins"));
    // All / None act on layers only
    await userEvent.click(screen.getByRole("button", { name: "None" }));
    expect(screen.getByLabelText("show labels")).toBeChecked();
    unmount();
    render(<LayoutViewer source={{ kind: "design", design: "d1" }} />);
    expect(await screen.findByLabelText("show labels")).toBeChecked();
    expect(screen.getByLabelText("label scope")).toHaveValue("all");
    expect(screen.getByLabelText("highlight pins")).toBeChecked();
  });
});

describe("LayoutViewer grid", () => {
  beforeEach(() => { try { window.localStorage.clear(); } catch { /* ignore */ } });

  it("shows the minor step in um, from the dbu of the view data", async () => {
    render(<LayoutViewer source={{ kind: "design", design: "d1" }} />);
    // the jsdom canvas has no size, so the viewport stays at 1 px per dbu = 1000 px/um: 16 px -> 0.02 um
    expect(await screen.findByTestId("grid-step")).toHaveTextContent("grid 0.02 µm");
  });

  it("the same screen scale is a coarser step when the dbu is larger", async () => {
    mocks.layoutView.mockResolvedValue({ ...data, dbu: 0.1 });
    render(<LayoutViewer source={{ kind: "design", design: "d1" }} />);
    // 1 px per dbu with 0.1 um dbu = 10 px/um -> 16 px needs 2 um
    expect(await screen.findByTestId("grid-step")).toHaveTextContent("grid 2 µm");
  });

  it("offers background, grid type and major lines, and remembers them", async () => {
    const { unmount } = render(<LayoutViewer source={{ kind: "design", design: "d1" }} />);
    await screen.findByLabelText("layer Metal1.drawing");
    expect(screen.getByLabelText("background")).toHaveValue("dark");
    await userEvent.selectOptions(screen.getByLabelText("background"), "white");
    await userEvent.selectOptions(screen.getByLabelText("grid"), "dots");
    expect(screen.getByLabelText("layout canvas")).toHaveAttribute("data-bg", "white");
    await userEvent.selectOptions(screen.getByLabelText("grid"), "none");
    expect(screen.getByTestId("grid-step")).toHaveTextContent(/^grid off \(/);
    expect(screen.getByLabelText("major lines")).toBeDisabled();
    unmount();
    render(<LayoutViewer source={{ kind: "design", design: "d1" }} />);
    await screen.findByLabelText("layer Metal1.drawing");
    expect(screen.getByLabelText("background")).toHaveValue("white");
    expect(screen.getByLabelText("grid")).toHaveValue("none");
  });

  it("has a snap-ruler toggle", async () => {
    render(<LayoutViewer source={{ kind: "design", design: "d1" }} />);
    const snap = await screen.findByRole("button", { name: "snap ruler to grid" });
    await waitFor(() => expect(snap).toBeEnabled());
    expect(snap).toHaveAttribute("aria-pressed", "false");
    await userEvent.click(snap);
    expect(snap).toHaveAttribute("aria-pressed", "true");
  });

  it("loads a render of the design through the renders endpoint", async () => {
    mocks.renderView.mockResolvedValue(data);
    render(<LayoutViewer source={{ kind: "render", design: "d1", job: "00007-ab" }} />);
    await screen.findByLabelText("layer Metal1.drawing");
    expect(mocks.renderView).toHaveBeenCalledWith("d1", "00007-ab", null, 200000);
  });
});

describe("LayoutPanel", () => {
  it("explains why a run directory layout has no view yet", () => {
    render(<LayoutPanel design="d1" layout={{ kind: "align_run", run_dir: "/r" }} />);
    expect(screen.getByText(/No layout view/)).toBeInTheDocument();
    expect(mocks.layoutView).not.toHaveBeenCalled();
  });

  const design = (layout: Record<string, unknown> | null, updated: string) =>
    ({ name: "d1", pdk: null, top: null, netlist: null, layout, stages: {}, created_at: "t0", updated_at: updated }) as never;

  it("labels the unplaced-devices preview and reloads when the layout changes", async () => {
    const created = { kind: "native", run_dir: "/r", cell: "ota", preview_path: "/r/devices_preview.gds", preview_cell: "ota_devices" };
    const { rerender } = render(<LayoutPanel design={design(null, "t1")} layout={null} />);
    expect(screen.getByText(/No layout view/)).toBeInTheDocument();
    rerender(<LayoutPanel design={design(created, "t2")} layout={created as never} />);
    await screen.findByLabelText("layer Metal1.drawing");
    expect(screen.getByTestId("preview-note")).toHaveTextContent("Preview: unplaced devices");
    expect(mocks.layoutView).toHaveBeenCalledTimes(1);
    const placed = { ...created, preview_path: "/r/placed.gds", preview_cell: undefined };
    rerender(<LayoutPanel design={design(placed, "t3")} layout={placed as never} />);
    await waitFor(() => expect(mocks.layoutView).toHaveBeenCalledTimes(2));
    expect(screen.getByTestId("preview-note")).toHaveTextContent("Placement preview");
  });
});
