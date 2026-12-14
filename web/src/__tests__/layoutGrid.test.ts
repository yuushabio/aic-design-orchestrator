import { formatStep, gridStepUm, layoutGrid, layoutPalette, luminance, pointerWorld, pxPerUm, readableOn, snapWorld } from "../lib/layoutGrid";
import { fromLinked, toLinked } from "../lib/layoutLink";
import type { Viewport } from "../lib/layoutView";

// dbu 0.001 um: 1 dbu = 1 nm. scale 0.05 px/dbu = 50 px/um.
const DBU = 0.001;
const view: Viewport = { x0: 0, y0: 2000, scale: 0.05 };
const size = { w: 400, h: 200 };

describe("layout grid in um", () => {
  it("converts px per dbu to px per um with the dbu from the view data", () => {
    expect(pxPerUm(view, DBU)).toBeCloseTo(50, 9);
    expect(pxPerUm(view, 0.005)).toBeCloseTo(10, 9);
  });

  it("picks a nice minor step whose spacing is at least 16 px", () => {
    // 50 px/um -> 16/50 = 0.32 um -> next nice step 0.5 um (25 px)
    const { stepUm, majorEvery } = gridStepUm(view, DBU);
    expect(stepUm).toBe(0.5);
    expect(majorEvery).toBe(10);
    expect(stepUm * pxPerUm(view, DBU)).toBeGreaterThanOrEqual(16);
    expect(gridStepUm({ ...view, scale: 0.0005 }, DBU).stepUm).toBe(50); // 0.5 px/um
    expect(gridStepUm({ ...view, scale: 2 }, DBU).stepUm).toBe(0.01); // 2000 px/um
    // the same screen scale on a layout with a coarser dbu is a different um zoom
    expect(gridStepUm(view, 0.005).stepUm).toBe(2);
  });

  it("formats the step for the status line", () => {
    expect(formatStep(0.5)).toBe("0.5 µm");
    expect(formatStep(2)).toBe("2 µm");
    expect(formatStep(0.01)).toBe("0.01 µm");
    expect(formatStep(0.005)).toBe("5 nm");
  });

  it("places lines on multiples of the step in um, in screen space", () => {
    const g = layoutGrid(view, size, DBU);
    expect(g.stepUm).toBe(0.5);
    // x: 0..8 um visible (400 px / 50) -> lines at 0, 0.5, ... 8 um = 0, 25, ... 400 px
    expect(g.x[0]!.pos).toBeCloseTo(0, 6);
    expect(g.x[0]!.major).toBe(true);
    expect(g.x[1]!.pos).toBeCloseTo(25, 6);
    expect(g.x.at(-1)!.pos).toBeCloseTo(400, 6);
    // a major line every 10 minor steps = every 5 um = 250 px
    expect(g.x.filter((l) => l.major).map((l) => Math.round(l.pos) || 0)).toEqual([0, 250]);
    // y points up in the layout: world y 2000 dbu (2 um) sits at the top (0 px), 0 um at 100 px
    const y0 = g.y.find((l) => l.major && Math.abs(l.pos - 100) < 1e-6);
    expect(y0).toBeDefined();
    expect(g.y.length).toBe(Math.floor(200 / 25) + 1);
  });

  it("snaps world points (dbu) to the um grid", () => {
    // 0.5 um = 500 dbu
    const near = (p: [number, number], e: [number, number]) => { expect(p[0]).toBeCloseTo(e[0], 6); expect(p[1]).toBeCloseTo(e[1], 6); };
    near(snapWorld([1240, 760], 0.5, DBU), [1000, 1000]);
    near(snapWorld([1260, -260], 0.5, DBU), [1500, -500]);
    near(snapWorld([10, 10], 0.5, DBU), [0, 0]);
    // dbu of 5 nm: 2 um steps are 400 dbu
    near(snapWorld([610, 190], 2, 0.005), [800, 0]);
  });

  it("pointerWorld snaps only when asked", () => {
    // pixel (74, 37) -> world x 1480 dbu, y 2000 - 740 = 1260 dbu
    const raw = pointerWorld(view, 74, 37, DBU, false);
    expect(raw[0]).toBeCloseTo(1480, 6);
    expect(raw[1]).toBeCloseTo(1260, 6);
    const snapped = pointerWorld(view, 74, 37, DBU, true);
    expect(snapped[0]).toBeCloseTo(1500, 6);
    expect(snapped[1]).toBeCloseTo(1500, 6);
  });

  it("links two viewers in um, also across different dbu", () => {
    const l = toLinked(view, DBU, "a");
    expect(l).toEqual({ x0Um: 0, y0Um: 2, pxPerUm: 50, from: "a" });
    const same = fromLinked(l, DBU);
    expect(same.scale).toBeCloseTo(view.scale, 12);
    expect(same.y0).toBeCloseTo(view.y0, 9);
    // another layout with 5 nm dbu shows the same um window: 1 dbu = 5 nm
    const other = fromLinked(l, 0.005);
    expect(other.scale).toBeCloseTo(0.25, 12); // 0.25 px per dbu = 50 px/um
    expect(other.y0).toBeCloseTo(400, 9);
    expect(pxPerUm(other, 0.005)).toBeCloseTo(50, 9);
  });
});

describe("colours on both backgrounds", () => {
  it("has a distinct palette per background", () => {
    const d = layoutPalette("dark"), w = layoutPalette("white");
    expect(d.bg).not.toBe(w.bg);
    expect(luminance(w.bg)).toBeGreaterThan(0.9);
    expect(luminance(d.bg)).toBeLessThan(0.05);
    // DRC markers and net highlights stay visible on white
    expect(luminance(w.marker)).toBeLessThan(0.3);
    expect(luminance(w.ruler)).toBeLessThan(0.3);
    expect(luminance(d.marker)).toBeGreaterThan(0.1);
    // dark lines on white, light lines on dark
    expect(w.gridMinor).toMatch(/rgba\(60,72,88/);
    expect(d.gridMinor).toMatch(/rgba\(160,174,192/);
  });

  it("darkens pale layer colours on white and lightens black ones on dark", () => {
    expect(luminance(readableOn("#ccccd9", "white"))).toBeLessThanOrEqual(0.4);
    expect(readableOn("#ccccd9", "dark")).toBe("#ccccd9");
    expect(readableOn("#1d3a8a", "white")).toBe("#1d3a8a");
    expect(luminance(readableOn("#050510", "dark"))).toBeGreaterThanOrEqual(0.1);
    expect(readableOn("not-a-colour", "white")).toBe("not-a-colour");
  });

  it("lowers the solid fill alpha on white so stacked layers stay readable", () => {
    expect(layoutPalette("white").fillAlpha).toBeLessThan(layoutPalette("dark").fillAlpha);
    expect(layoutPalette("white").strokeWidth).toBeGreaterThan(layoutPalette("dark").strokeWidth);
  });
});
