import type { RenderInfo } from "../api/renders";
import type { SourceBackend } from "../lib/renderSource";
import {
  GRID_MAX, gridColumns, gridMetricRows, gridReady, gridRenders, INITIAL_GRID, latestPerBackend, presetLatest, toggleGrid, toggleGridJob, unionFit,
} from "../lib/renderGrid";

const r = (job: string, backend: string, over: Partial<RenderInfo> = {}): RenderInfo => ({
  job, backend, op: "layout.create_from_netlist", action: "from_netlist", stage: "cell", created_at: `2026-11-08T10:00:${job.slice(0, 2)}Z`, finished_at: null,
  layout: null, gds: "gallery.gds", cell: "AICDO_GALLERY", viewable: true, reason: null, snapshot: true, current: false, metrics: {}, drc: null,
  badges: [], render_only: true, gallery: true, preview: false, placement: false, ...over,
});

const sources: SourceBackend[] = [
  { backend: "native", ok: true, reason: "", renders: [r("05-b", "native"), r("01-a", "native")] },
  { backend: "aicl-copilot-studio", ok: true, reason: "", renders: [r("04-x", "aicl-copilot-studio", { badges: [] })] },
  { backend: "align", ok: true, reason: "", renders: [r("06-q", "align", { viewable: false, reason: "no gds" }), r("03-p", "align", { badges: ["widths adjusted"] })] },
  { backend: "magical", ok: true, reason: "", renders: [r("02-m", "magical", { badges: ["mock PDK"] })] },
  { backend: "bag", ok: true, reason: "", renders: [] },
];

describe("grid state", () => {
  it("adapts the columns to the panel count", () => {
    expect([1, 2, 3, 4, 5, 6].map(gridColumns)).toEqual([1, 2, 3, 2, 3, 3]);
  });

  it("the preset picks the newest viewable render of each backend", () => {
    expect(latestPerBackend(sources).map((x) => [x.backend, x.job])).toEqual([
      ["aicl-copilot-studio", "04-x"], ["align", "03-p"], ["magical", "02-m"], ["native", "05-b"],
    ]);
    expect(presetLatest(INITIAL_GRID, sources).jobs).toEqual(["04-x", "03-p", "02-m", "05-b"]);
    expect(presetLatest(INITIAL_GRID, [])).toEqual(INITIAL_GRID);
  });

  it("turning the grid on without a selection uses the preset; a valid selection is kept", () => {
    const on = toggleGrid(INITIAL_GRID, sources);
    expect(on.on).toBe(true);
    expect(on.jobs).toHaveLength(4);
    expect(toggleGrid(on, sources)).toEqual({ on: false, jobs: on.jobs });
    const kept = toggleGrid({ on: false, jobs: ["01-a", "02-m"] }, sources);
    expect(kept).toEqual({ on: true, jobs: ["01-a", "02-m"] });
    // jobs that vanished or cannot be viewed drop out; with fewer than two left the preset applies
    expect(toggleGrid({ on: false, jobs: ["gone", "06-q"] }, sources).jobs).toHaveLength(4);
  });

  it("holds 2 to 6 renders: the seventh is ignored and removing works", () => {
    let st = INITIAL_GRID;
    for (let i = 0; i < 8; i++) st = toggleGridJob(st, `j${i}`);
    expect(st.jobs).toEqual(["j0", "j1", "j2", "j3", "j4", "j5"]);
    expect(st.jobs).toHaveLength(GRID_MAX);
    st = toggleGridJob(st, "j2");
    expect(st.jobs).toEqual(["j0", "j1", "j3", "j4", "j5"]);
    st = toggleGridJob(st, "j9");
    expect(st.jobs.at(-1)).toBe("j9");
  });

  it("shows only renders that exist and can be viewed, in selection order", () => {
    const st = { on: true, jobs: ["02-m", "06-q", "nope", "01-a"] };
    expect(gridRenders(st, sources).map((x) => x.job)).toEqual(["02-m", "01-a"]);
    expect(gridReady(gridRenders(st, sources))).toBe(true);
    expect(gridReady(gridRenders({ on: true, jobs: ["02-m"] }, sources))).toBe(false);
  });

  it("builds a metrics table with one column per render", () => {
    const a = r("a", "native", { metrics: { devices: 5, cell_bbox_um2: 222.7, device_area_um2: 69.3, runtime_s: 2.5 } });
    const b = r("b", "aicl-copilot-studio", { metrics: { devices: 5, cell_bbox_um2: 31.5, runtime_s: 1.3 } });
    const c = r("c", "bag", { metrics: { devices: 1 } });
    const rows = gridMetricRows([a, b, c]);
    expect(rows.map((x) => x.key)).toEqual(["devices", "cell_bbox_um2", "device_area_um2", "runtime_s"]);
    expect(rows.find((x) => x.key === "devices")!.values).toEqual(["5", "5", "1"]);
    expect(rows.find((x) => x.key === "device_area_um2")!.values).toEqual(["69.3", null, null]);
    expect(rows.find((x) => x.key === "runtime_s")!.values).toEqual(["2.5", "1.3", null]);
    expect(gridMetricRows([])).toHaveLength(4);
  });
});

describe("shared starting view", () => {
  it("fits the union of all extents, in um, so every panel has the same scale", () => {
    const small = { dbu: 0.001, bbox: [0, 0, 6680, 4710] as [number, number, number, number] }; // 6.7 x 4.7 um
    const big = { dbu: 0.005, bbox: [0, 0, 16000, 8000] as [number, number, number, number] }; // 80 x 40 um, another grid
    const v = unionFit([small, big], { w: 400, h: 300 })!;
    expect(v.from).toBe("grid");
    // 80 um wide into 400 - 2 * 24 px
    expect(v.pxPerUm).toBeCloseTo((400 - 48) / 80, 6);
    expect(unionFit([small], { w: 400, h: 300 })!.pxPerUm).toBeGreaterThan(v.pxPerUm);
    // the union is centred in the panel
    expect(v.x0Um + 400 / 2 / v.pxPerUm).toBeCloseTo(40, 6);
  });

  it("waits for something to fit and for a panel size", () => {
    expect(unionFit([], { w: 400, h: 300 })).toBeNull();
    expect(unionFit([{ dbu: 0.001, bbox: [0, 0, 1000, 1000] }], { w: 0, h: 0 })).toBeNull();
  });
});
