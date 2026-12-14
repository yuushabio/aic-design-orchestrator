import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { LayoutViewData } from "../lib/layoutView";

const mocks = vi.hoisted(() => ({ layoutView: vi.fn(), artifactView: vi.fn(), layoutMarkers: vi.fn(), renderView: vi.fn() }));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../api/renders", () => ({ fetchRenderView: mocks.renderView, fetchRenders: vi.fn() }));

import { LayoutViewer } from "../components/LayoutViewer";
import { getViewerState } from "../store/viewState";

const data: LayoutViewData = {
  dbu: 0.001, cell: "TOP", tops: ["TOP"], cells: [{ name: "SUB", children: [] }, { name: "TOP", children: ["SUB"] }],
  bbox: [0, 0, 4000, 2000], total_shapes: 2, shown_shapes: 2, truncated: false, labels: [],
  layers: [
    { key: "8/0", layer: 8, datatype: 0, name: "Metal1.drawing", color: "#39bfff", frame: "#39bfff", pattern: "solid", boxes: [0, 0, 4000, 500], polys: [], count: 1 },
    { key: "10/0", layer: 10, datatype: 0, name: "Metal2.drawing", color: "#ccccd9", frame: "#ccccd9", pattern: "hatch-l", boxes: [0, 0, 10, 10], polys: [], count: 1 },
  ],
};

let sizes: { w: number; h: number };
beforeEach(() => {
  HTMLCanvasElement.prototype.getContext = (() => null) as never;
  sizes = { w: 800, h: 500 };
  Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => sizes.w });
  Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, get: () => sizes.h });
  for (const m of [mocks.layoutView, mocks.artifactView, mocks.renderView]) m.mockReset().mockResolvedValue(data);
  mocks.layoutMarkers.mockReset().mockResolvedValue({ job: "j", file: "x", top_cell: "TOP", truncated: false, categories: [] });
});

const render1 = { kind: "render", design: "d1", job: "00001-a" } as const;
const zoomLabel = () => screen.getByText(/px\/um|px\/mm|µm\/px/);

describe("a stage viewer remounted by the flow rail", () => {
  it("restores the pan/zoom, the cell and the layer visibility, and does not refetch", async () => {
    const first = render(<LayoutViewer source={render1} stateKey="d1|cell" />);
    await screen.findByLabelText("layer Metal1.drawing");
    await waitFor(() => expect(zoomLabel()).toBeInTheDocument());
    const fitted = zoomLabel().textContent;
    await userEvent.click(screen.getByRole("button", { name: "zoom in" }));
    await userEvent.click(screen.getByRole("button", { name: "zoom in" }));
    const zoomed = zoomLabel().textContent;
    expect(zoomed).not.toBe(fitted);
    await userEvent.click(screen.getByLabelText("layer Metal2.drawing")); // hide Metal2
    await userEvent.selectOptions(screen.getByLabelText("cell"), "SUB");
    await waitFor(() => expect(mocks.renderView).toHaveBeenLastCalledWith("d1", "00001-a", "SUB", 200000));
    const calls = mocks.renderView.mock.calls.length;
    first.unmount();

    render(<LayoutViewer source={render1} stateKey="d1|cell" />);
    await screen.findByLabelText("layer Metal1.drawing"); // from the cache, no "Loading"
    expect(zoomLabel().textContent).toBe(zoomed); // not the centred fit again
    expect(screen.getByLabelText("layer Metal2.drawing")).not.toBeChecked();
    expect(screen.getByLabelText("layer Metal1.drawing")).toBeChecked();
    expect(screen.getByLabelText("cell")).toHaveValue("TOP"); // the dump (mock) is TOP; the requested cell is the restored one
    expect(mocks.renderView).toHaveBeenCalledTimes(calls); // nothing fetched again
    expect(mocks.renderView).toHaveBeenLastCalledWith("d1", "00001-a", "SUB", 200000);
  });

  it("paints from the cache at once: no loading overlay on the remount", async () => {
    const first = render(<LayoutViewer source={render1} stateKey="d1|cell" />);
    await screen.findByLabelText("layer Metal1.drawing");
    first.unmount();
    render(<LayoutViewer source={render1} stateKey="d1|cell" />);
    expect(screen.queryByText("Loading layout...")).toBeNull();
    expect(screen.getByLabelText("layer Metal1.drawing")).toBeInTheDocument(); // present in the first render
  });

  it("starts from its own fit for another stage, another source or another job", async () => {
    const first = render(<LayoutViewer source={render1} stateKey="d1|cell" />);
    await screen.findByLabelText("layer Metal1.drawing");
    await userEvent.click(screen.getByLabelText("layer Metal2.drawing"));
    first.unmount();
    render(<LayoutViewer source={{ ...render1, job: "00002-b" }} stateKey="d1|cell" />);
    expect(await screen.findByLabelText("layer Metal2.drawing")).toBeChecked();
    expect(mocks.renderView).toHaveBeenLastCalledWith("d1", "00002-b", null, 200000); // a new job is fetched
  });

  it("keeps the design's own layout fresh: a new design version refetches; the same one shows the cache and refreshes behind it", async () => {
    const src = { kind: "design", design: "d1" } as const;
    const first = render(<LayoutViewer source={src} version="u1" stateKey="d1|verification" />);
    await screen.findByLabelText("layer Metal1.drawing");
    first.unmount();
    expect(mocks.layoutView).toHaveBeenCalledTimes(1);

    const same = render(<LayoutViewer source={src} version="u1" stateKey="d1|verification" />);
    expect(screen.queryByText("Loading layout...")).toBeNull();
    await waitFor(() => expect(mocks.layoutView).toHaveBeenCalledTimes(2)); // revalidated behind the cached picture
    same.unmount();

    // the design changed (a new run): its own key, shown after a fetch, and the saved view of the old version is not used
    mocks.layoutView.mockResolvedValue({ ...data, bbox: [0, 0, 9000, 9000], shown_shapes: 5 });
    render(<LayoutViewer source={src} version="u2" stateKey="d1|verification" />);
    expect(screen.getByText("Loading layout...")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText(/5 shapes/)).toBeInTheDocument());
    expect(getViewerState("d1|verification", "d:d1", "u1")).toBeNull(); // only the newest version of a source is kept
    expect(getViewerState("d1|verification", "d:d1", "u2")).not.toBeNull();
  });

  it("without a state key nothing is kept", async () => {
    const first = render(<LayoutViewer source={render1} />);
    await screen.findByLabelText("layer Metal1.drawing");
    await userEvent.click(screen.getByLabelText("layer Metal2.drawing"));
    first.unmount();
    render(<LayoutViewer source={render1} />);
    expect(await screen.findByLabelText("layer Metal2.drawing")).toBeChecked();
  });
});
