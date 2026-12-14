import { render, screen, waitFor, act, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { LayoutViewData, MarkerSet } from "../lib/layoutView";
import { clampDim, dimAlpha, DIM_MAX } from "../lib/dim";
import { filterRules, flatViolations, stepViolation, violationSize } from "../lib/drcRules";

const mocks = vi.hoisted(() => ({ layoutView: vi.fn(), artifactView: vi.fn(), layoutMarkers: vi.fn(), renderView: vi.fn() }));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../api/renders", () => ({ fetchRenderView: mocks.renderView, fetchRenders: vi.fn() }));

import { DrcResults } from "../components/DrcResults";
import { LayoutViewer } from "../components/LayoutViewer";
import { useMarkers } from "../lib/useMarkers";
import { getViewerState } from "../store/viewState";

const box = (x: number, y: number, w = 0.2, h = 1) => ({ cell: "TOP", shapes: [{ kind: "box", points: [[x, y], [x + w, y], [x + w, y + h], [x, y + h]] }], bbox: [x, y, x + w, y + h] as [number, number, number, number] });
const markers: MarkerSet = {
  job: "j1", file: "r.lyrdb", top_cell: "TOP", truncated: false,
  categories: [
    { name: "M2.b", description: "5.17. M2.b: Min. Metal2 space or notch: 0.21 um.", title: "Min. Metal2 space or notch", limit: "0.21 um", count: 2, items: [box(1, 1), box(2, 2)] },
    { name: "M1.a", description: "5.16. M1.a: Min. Metal1 width: 0.16 um.", title: "Min. Metal1 width", limit: "0.16 um", count: 1, items: [box(3, 1)] },
  ],
};

describe("drc rule helpers", () => {
  it("filters rules by name and description, walks violations with wrap-around", () => {
    expect(filterRules(markers, "metal1").map((c) => c.name)).toEqual(["M1.a"]);
    expect(filterRules(markers, "m2.b").map((c) => c.name)).toEqual(["M2.b"]);
    expect(filterRules(markers, "0.21").map((c) => c.name)).toEqual(["M2.b"]);
    const flat = flatViolations(markers.categories);
    expect(flat).toHaveLength(3);
    expect(stepViolation(flat, null, 1)).toEqual({ category: "M2.b", index: 0 });
    expect(stepViolation(flat, null, -1)).toEqual({ category: "M1.a", index: 0 });
    expect(stepViolation(flat, { category: "M1.a", index: 0 }, 1)).toEqual({ category: "M2.b", index: 0 });
    expect(stepViolation(flat, { category: "M2.b", index: 0 }, -1)).toEqual({ category: "M1.a", index: 0 });
    expect(stepViolation([], null, 1)).toBeNull();
    expect(violationSize([0, 0, 0.2, 1])).toBe("0.2 x 1 um");
  });
});

describe("DrcResults", () => {
  it("lists the rules with description, limit and count; a rule opens into its violations; picking one reports it", async () => {
    const onSelect = vi.fn();
    render(<DrcResults markers={markers} selected={null} onSelect={onSelect} />);
    expect(screen.getByText(/3 violations in 2 rules/)).toBeInTheDocument();
    const rule = screen.getByTestId("rule-M2.b");
    expect(rule).toHaveTextContent("Min. Metal2 space or notch");
    expect(rule).toHaveTextContent("0.21 um");
    expect(rule).toHaveTextContent("2");
    expect(screen.queryByText("#1")).not.toBeInTheDocument();
    await userEvent.click(rule.querySelector("button")!);
    await userEvent.click(screen.getByText("#2"));
    expect(onSelect).toHaveBeenCalledWith({ category: "M2.b", index: 1 });
  });

  it("next / previous walk the violations and open their rule; the rule filter narrows the walk", async () => {
    const onSelect = vi.fn();
    render(<DrcResults markers={markers} selected={{ category: "M2.b", index: 1 }} onSelect={onSelect} />);
    expect(screen.getByTestId("drc-pos")).toHaveTextContent("2 / 3");
    await userEvent.click(screen.getByRole("button", { name: "next violation" }));
    expect(onSelect).toHaveBeenLastCalledWith({ category: "M1.a", index: 0 });
    await userEvent.click(screen.getByRole("button", { name: "previous violation" }));
    expect(onSelect).toHaveBeenLastCalledWith({ category: "M2.b", index: 0 });
    await userEvent.type(screen.getByLabelText("filter rules"), "metal1");
    expect(screen.queryByTestId("rule-M2.b")).not.toBeInTheDocument();
    expect(screen.getByTestId("drc-pos")).toHaveTextContent("- / 1");
  });

  it("says why there is no list", () => {
    render(<DrcResults markers={null} note="job j has no .lyrdb" selected={null} onSelect={() => undefined} />);
    expect(screen.getByText(/job j has no .lyrdb/)).toBeInTheDocument();
  });
});

const data: LayoutViewData = {
  dbu: 0.001, cell: "TOP", tops: ["TOP"], cells: [{ name: "TOP", children: [] }],
  bbox: [0, 0, 4000, 2000], total_shapes: 1, shown_shapes: 1, truncated: false, labels: [],
  layers: [{ key: "8/0", layer: 8, datatype: 0, name: "Metal1.drawing", color: "#39bfff", frame: "#39bfff", pattern: "solid", boxes: [0, 0, 4000, 500], polys: [], count: 1 }],
};

describe("the viewer follows the DRC panel and dims the layout", () => {
  beforeEach(() => {
    HTMLCanvasElement.prototype.getContext = (() => null) as never;
    Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => 800 });
    Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, get: () => 500 });
    mocks.layoutView.mockReset().mockResolvedValue(data);
    mocks.layoutMarkers.mockReset().mockResolvedValue(markers);
  });
  const zoomLabel = () => screen.getByText(/px\/um|px\/mm|µm\/px/).textContent;

  it("a focus request selects the violation and zooms to it", async () => {
    const src = { kind: "design", design: "d1" } as const;
    const view = (focus: { category: string; index: number; seq: number } | null) => (
      <LayoutViewer source={src} drcJob="j1" markers={markers} focus={focus} />
    );
    const { rerender } = render(view(null));
    await screen.findByText(/px\/um|px\/mm|µm\/px/);
    await waitFor(() => expect(zoomLabel()).toBeTruthy());
    const fitted = zoomLabel();
    rerender(view({ category: "M2.b", index: 1, seq: 1 }));
    await waitFor(() => expect(zoomLabel()).not.toBe(fitted));
    expect(screen.getByRole("button", { name: /#2/ }).className).toMatch(/on/);
    expect(mocks.layoutMarkers).not.toHaveBeenCalled(); // the page's markers are used, not fetched again
  });

  it("reports a violation picked in the viewer's own list", async () => {
    const onSelect = vi.fn();
    render(<LayoutViewer source={{ kind: "design", design: "d1" }} drcJob="j1" markers={markers} onMarkerSelect={onSelect} />);
    await screen.findByText(/px\/um|px\/mm|µm\/px/);
    await userEvent.click(await screen.findByText("M1.a"));
    await userEvent.click(screen.getByRole("button", { name: /#1/ }));
    expect(onSelect).toHaveBeenCalledWith({ category: "M1.a", index: 0 });
  });

  it("the dim toggle and slider are remembered per viewer", async () => {
    const src = { kind: "design", design: "dd" } as const;
    const first = render(<LayoutViewer source={src} stateKey="dd|verification" />);
    await screen.findByLabelText("layer Metal1.drawing");
    expect(screen.queryByLabelText("dim level")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "dim layout" }));
    const slider = screen.getByLabelText("dim level") as HTMLInputElement;
    expect(slider.value).toBe("60");
    fireEvent.change(slider, { target: { value: "70" } });
    expect(Number((screen.getByLabelText("dim level") as HTMLInputElement).value)).toBe(70);
    expect(getViewerState("dd|verification", "d:dd", "")?.dim).toEqual({ on: true, level: 0.7 });
    first.unmount();
    render(<LayoutViewer source={src} stateKey="dd|verification" />);
    await screen.findByLabelText("layer Metal1.drawing");
    expect(screen.getByRole("button", { name: "dim layout" })).toHaveAttribute("aria-pressed", "true");
    expect((screen.getByLabelText("dim level") as HTMLInputElement).value).toBe("70");
  });

  it("dim levels are clamped and off means no veil", () => {
    expect(clampDim(5)).toBe(DIM_MAX);
    expect(clampDim(-1)).toBe(0);
    expect(dimAlpha({ on: false, level: 0.5 })).toBe(0);
    expect(dimAlpha({ on: true, level: 0.5 })).toBe(0.5);
  });
});

describe("useMarkers", () => {
  function Probe({ job }: { job: string | null }) {
    const m = useMarkers("d1", job);
    return <div data-testid="m">{m.markers ? `${m.markers.categories.length} rules` : m.note ?? "none"}</div>;
  }
  it("reads the markers of a job as soon as it is given, and tries again after a failed read", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      mocks.layoutMarkers.mockReset().mockRejectedValueOnce(new Error("not yet")).mockResolvedValue(markers);
      const { rerender } = render(<Probe job={null} />);
      expect(screen.getByTestId("m")).toHaveTextContent("none");
      rerender(<Probe job="j1" />);
      await act(async () => { await vi.advanceTimersByTimeAsync(1100); });
      await waitFor(() => expect(screen.getByTestId("m")).toHaveTextContent("2 rules"));
      expect(mocks.layoutMarkers).toHaveBeenCalledTimes(2);
      expect(mocks.layoutMarkers).toHaveBeenCalledWith("d1", "j1");
    } finally { vi.useRealTimers(); }
  });
});
