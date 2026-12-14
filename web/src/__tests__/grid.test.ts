import { DEFAULT_GRID, gridAxis, gridGeometry, gridScreenLines, gridSpacing, loadGrid, MAX_PX, MIN_PX, niceStep, saveGrid, snap, snapPoint, viewWorldRect } from "../lib/grid";

describe("grid spacing", () => {
  it("rounds up to 1/2/5 x 10^n", () => {
    expect(niceStep(0.9)).toBe(1);
    expect(niceStep(1.1)).toBe(2);
    expect(niceStep(2.1)).toBe(5);
    expect(niceStep(5.1)).toBe(10);
    expect(niceStep(0.03)).toBeCloseTo(0.05);
    expect(niceStep(130)).toBe(200);
    expect(niceStep(0)).toBe(1);
  });

  it("keeps the on-screen spacing within 16-64 px at every zoom level", () => {
    for (let e = -4; e <= 4; e += 0.137) {
      const scale = Math.pow(10, e);
      const sp = gridSpacing(scale);
      expect(sp.px).toBeGreaterThanOrEqual(MIN_PX - 1e-6);
      expect(sp.px).toBeLessThanOrEqual(MAX_PX);
      expect([5, 10]).toContain(sp.majorEvery);
      const u = gridSpacing(scale, 10);
      expect(u.px).toBeGreaterThanOrEqual(MIN_PX - 1e-6);
      expect(u.px).toBeLessThanOrEqual(MAX_PX);
    }
  });

  it("scales the step with the zoom and the base unit", () => {
    expect(gridSpacing(1, 10).step).toBe(20);
    expect(gridSpacing(4, 10).step).toBe(5);
    expect(gridSpacing(0.1, 10).step).toBe(200);
    expect(gridSpacing(100).step).toBeCloseTo(0.2);
  });
});

describe("grid positions", () => {
  it("generates positions inside the viewport with major flags", () => {
    const xs = gridAxis(-25, 47, 10, 5);
    expect(xs.map((l) => l.pos)).toEqual([-20, -10, 0, 10, 20, 30, 40]);
    expect(xs.filter((l) => l.major).map((l) => l.pos)).toEqual([0]);
    expect(gridAxis(0, 100, 0, 5)).toEqual([]);
    expect(gridAxis(0, 1e9, 1, 5)).toEqual([]); // refuses absurd counts
    expect(gridAxis(-50, -10, 10, 5).find((l) => l.pos === -50)!.major).toBe(true);
  });

  it("maps the viewport to world and back to screen", () => {
    const v = { k: 2, tx: 100, ty: 50 };
    expect(viewWorldRect(v, 800, 400)).toEqual([-50, -25, 350, 175]);
    const g = gridGeometry(v, 800, 400, 10);
    for (const l of g.xs) { expect(l.pos).toBeGreaterThanOrEqual(-50); expect(l.pos).toBeLessThanOrEqual(350); }
    const s = gridScreenLines(v, 800, 400, 10);
    for (const l of s.x) { expect(l.pos).toBeGreaterThanOrEqual(-1e-6); expect(l.pos).toBeLessThanOrEqual(800 + 1e-6); }
    for (const l of s.y) { expect(l.pos).toBeGreaterThanOrEqual(-1e-6); expect(l.pos).toBeLessThanOrEqual(400 + 1e-6); }
    expect(s.x.length).toBeGreaterThan(2);
  });
});

describe("snap", () => {
  it("snaps to the nearest multiple", () => {
    expect(snap(14, 10)).toBe(10);
    expect(snap(15, 10)).toBe(20);
    expect(snap(-14, 10)).toBe(-10);
    expect(snap(-0.2, 10)).toBe(0);
    expect(snap(7, 0)).toBe(7);
    expect(snapPoint([13, 28], 5)).toEqual([15, 30]);
  });
});

describe("persistence", () => {
  afterEach(() => { vi.restoreAllMocks(); window.localStorage.clear(); });

  it("round-trips and sanitises stored settings", () => {
    expect(loadGrid("a")).toEqual(DEFAULT_GRID);
    saveGrid("a", { background: "white", type: "dots", major: false });
    expect(loadGrid("a")).toEqual({ background: "white", type: "dots", major: false });
    window.localStorage.setItem("aicdo.grid.b", JSON.stringify({ type: "bogus", major: 3, background: "white" }));
    expect(loadGrid("b")).toEqual({ ...DEFAULT_GRID, background: "white" });
    window.localStorage.setItem("aicdo.grid.c", "{not json");
    expect(loadGrid("c")).toEqual(DEFAULT_GRID);
  });

  it("falls back to defaults when storage throws", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("blocked"); });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("blocked"); });
    expect(loadGrid("a", { background: "white", type: "none", major: true })).toEqual({ background: "white", type: "none", major: true });
    expect(() => saveGrid("a", DEFAULT_GRID)).not.toThrow();
  });
});
