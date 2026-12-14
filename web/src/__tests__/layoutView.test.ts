import {
  allVisible, categoryBBox, decimationNote, fitViewport, formatMeasure, hitMarker, hitTest, layerKeyForName, lodClass, measure, mergeVisibility,
  netColors, nextMaxShapes, panBy, pointInPolygon, scaleLimits, screenToWorld, setAllLayers, soloLayer, swatchStyle, toggleLayer, visibleCount,
  viewWorldRect, worldToScreen, zoomAt, zoomToBox,
  type MarkerSet, type ViewLayer, type Viewport,
} from "../lib/layoutView";

const SIZE = { w: 800, h: 600 };

const layer = (key: string, over: Partial<ViewLayer> = {}): ViewLayer => ({
  key, layer: Number(key.split("/")[0]), datatype: 0, name: key, color: "#f00", frame: "#f00", pattern: "solid", boxes: [], polys: [], count: 0, ...over,
});

describe("viewport transforms", () => {
  const v: Viewport = { x0: 100, y0: 500, scale: 0.5 };
  it("maps world to screen with y flipped and back", () => {
    expect(worldToScreen(v, 100, 500)).toEqual([0, 0]);
    expect(worldToScreen(v, 300, 100)).toEqual([100, 200]);
    const [wx, wy] = screenToWorld(v, 100, 200);
    expect([wx, wy]).toEqual([300, 100]);
    for (const [x, y] of [[-40, 7], [1234, -999]] as const) {
      const [sx, sy] = worldToScreen(v, x, y);
      const [bx, by] = screenToWorld(v, sx, sy);
      expect(bx).toBeCloseTo(x); expect(by).toBeCloseTo(y);
    }
  });
  it("computes the visible world rectangle", () => {
    expect(viewWorldRect({ x0: 0, y0: 600, scale: 1 }, SIZE)).toEqual([0, 0, 800, 600]);
  });
  it("pans by pixels (drag right moves the content right)", () => {
    const p = panBy(v, 10, -4);
    expect(p.x0).toBeCloseTo(100 - 20); expect(p.y0).toBeCloseTo(500 - 8); expect(p.scale).toBe(0.5);
    const [sx, sy] = worldToScreen(p, 300, 100);
    expect([sx, sy]).toEqual([110, 196]);
  });
});

describe("zoom", () => {
  it("keeps the world point under the cursor fixed", () => {
    const v: Viewport = { x0: -50, y0: 200, scale: 2 };
    const before = screenToWorld(v, 321, 123);
    const z = zoomAt(v, 321, 123, 1.7);
    expect(z.scale).toBeCloseTo(3.4);
    const after = screenToWorld(z, 321, 123);
    expect(after[0]).toBeCloseTo(before[0]); expect(after[1]).toBeCloseTo(before[1]);
    // and the point stays at the same pixel
    const [sx, sy] = worldToScreen(z, before[0], before[1]);
    expect(sx).toBeCloseTo(321); expect(sy).toBeCloseTo(123);
  });
  it("clamps to the scale limits", () => {
    const v: Viewport = { x0: 0, y0: 0, scale: 10 };
    expect(zoomAt(v, 0, 0, 100, { min: 1, max: 20 }).scale).toBe(20);
    expect(zoomAt(v, 0, 0, 0.001, { min: 1, max: 20 }).scale).toBe(1);
    expect(zoomAt({ x0: 0, y0: 0, scale: 20 }, 5, 5, 2, { min: 1, max: 20 })).toEqual({ x0: 0, y0: 0, scale: 20 });
  });
  it("derives limits from the fit scale", () => {
    const bbox: [number, number, number, number] = [0, 0, 1000, 500];
    const lim = scaleLimits(bbox, SIZE);
    expect(lim.min).toBeCloseTo(fitViewport(bbox, SIZE, 0).scale / 8);
    expect(lim.max).toBe(64);
  });
});

describe("fit", () => {
  it("centres the bbox and leaves the margin", () => {
    const v = fitViewport([0, 0, 1000, 500], SIZE, 20);
    expect(v.scale).toBeCloseTo(760 / 1000); // width limited
    const [cx, cy] = worldToScreen(v, 500, 250);
    expect(cx).toBeCloseTo(400); expect(cy).toBeCloseTo(300);
    const [x1] = worldToScreen(v, 0, 0);
    expect(x1).toBeCloseTo(20);
  });
  it("is height limited for tall layouts and survives an empty box", () => {
    expect(fitViewport([0, 0, 100, 1000], SIZE, 0).scale).toBeCloseTo(0.6);
    const v = fitViewport([5, 5, 5, 5], SIZE, 24);
    expect(Number.isFinite(v.scale) && v.scale > 0).toBe(true);
  });
  it("zooms to a point-like box with a minimum span", () => {
    const v = zoomToBox([100, 100, 100, 100], SIZE, 40, 60);
    const [sx, sy] = worldToScreen(v, 100, 100);
    expect(sx).toBeCloseTo(400); expect(sy).toBeCloseTo(300);
    expect(v.scale).toBeCloseTo(Math.min(680 / 40, 480 / 40));
  });
});

describe("hit testing", () => {
  const top = layer("8/0", { boxes: [0, 0, 100, 100], polys: [[200, 0, 200, 100, 300, 100, 300, 50, 250, 50, 250, 0]] });
  const bottom = layer("1/0", { boxes: [50, 50, 400, 400] });
  const layers = [top, bottom]; // panel order: first is drawn on top
  it("finds the topmost visible layer", () => {
    expect(hitTest(layers, {}, 60, 60)?.layer.key).toBe("8/0");
    expect(hitTest(layers, { "8/0": false }, 60, 60)?.layer.key).toBe("1/0");
    expect(hitTest(layers, {}, 450, 450)).toBeNull();
  });
  it("tests polygons exactly, not by bbox", () => {
    expect(hitTest(layers, { "1/0": false }, 220, 80)?.kind).toBe("poly");
    expect(hitTest(layers, { "1/0": false }, 280, 20)).toBeNull(); // in the L's notch
    expect(pointInPolygon(top.polys[0]!, 280, 20)).toBe(false);
  });
  it("uses a tolerance", () => {
    expect(hitTest(layers, { "1/0": false }, 103, 50, 0)).toBeNull();
    expect(hitTest(layers, { "1/0": false }, 103, 50, 5)?.layer.key).toBe("8/0");
  });
});

describe("level of detail", () => {
  it("skips specks, dots tiny shapes, draws the rest", () => {
    expect(lodClass(0.05, 0.05)).toBe("skip");
    expect(lodClass(0.5, 0.4)).toBe("dot");
    expect(lodClass(0.5, 20)).toBe("full");
    expect(lodClass(30, 0.1)).toBe("full");
  });
});

describe("layer visibility", () => {
  const layers = [{ key: "a" }, { key: "b" }, { key: "c" }];
  it("starts all visible and toggles one layer", () => {
    const v = allVisible(layers);
    expect(visibleCount(v, layers)).toBe(3);
    const t = toggleLayer(v, "b");
    expect(t).toEqual({ a: true, b: false, c: true });
    expect(toggleLayer(t, "b")).toEqual(v);
    expect(v["b"]).toBe(true); // immutable
  });
  it("all / none", () => {
    expect(visibleCount(setAllLayers(layers, false), layers)).toBe(0);
    expect(visibleCount(setAllLayers(layers, true), layers)).toBe(3);
  });
  it("solo shows one layer, and soloing it again restores all", () => {
    const s = soloLayer(allVisible(layers), layers, "c");
    expect(s).toEqual({ a: false, b: false, c: true });
    expect(soloLayer(s, layers, "c")).toEqual(allVisible(layers));
    expect(soloLayer(s, layers, "a")).toEqual({ a: true, b: false, c: false });
  });
  it("keeps choices across reloads, new layers start visible", () => {
    expect(mergeVisibility({ a: false, z: false }, layers)).toEqual({ a: false, b: true, c: true });
  });
});

describe("decimation", () => {
  it("notes only truncated dumps", () => {
    expect(decimationNote({ truncated: false, shown_shapes: 5, total_shapes: 5 })).toBeNull();
    expect(decimationNote({ truncated: true, shown_shapes: 200000, total_shapes: 1234567 })).toBe(
      "Showing the 200,000 largest of 1,234,567 shapes; the smallest were dropped.");
  });
  it("offers the next larger limit until the top", () => {
    const d = { truncated: true, total_shapes: 9_000_000 };
    expect(nextMaxShapes(d, 200_000)).toBe(1_000_000);
    expect(nextMaxShapes(d, 1_000_000)).toBe(5_000_000);
    expect(nextMaxShapes(d, 5_000_000)).toBeNull();
    expect(nextMaxShapes({ truncated: false, total_shapes: 10 }, 200_000)).toBeNull();
  });
});

describe("ruler", () => {
  it("measures in um using the database unit", () => {
    const m = measure([0, 0], [3000, 4000], 0.001);
    expect(m.dx).toBeCloseTo(3); expect(m.dy).toBeCloseTo(4); expect(m.dist).toBeCloseTo(5);
    expect(formatMeasure(m)).toBe("5.000 um  (dx 3.000, dy 4.000)");
  });
});

describe("markers", () => {
  const set: MarkerSet = {
    job: "j", file: "x.lyrdb", top_cell: "TOP", truncated: false,
    categories: [
      { name: "M1.a", description: "", count: 2, items: [{ cell: "TOP", shapes: [], bbox: [0, 0, 1, 1] }, { cell: "TOP", shapes: [], bbox: [5, 0, 6, 1] }] },
      { name: "M1.b", description: "", count: 1, items: [{ cell: "TOP", shapes: [], bbox: [0.2, 0.2, 0.4, 0.4] }] },
    ],
  };
  it("unions the boxes of a category", () => {
    expect(categoryBBox(set.categories[0]!)).toEqual([0, 0, 6, 1]);
    expect(categoryBBox({ name: "e", description: "", count: 0, items: [] })).toBeNull();
  });
  it("hits the smallest marker under the cursor and respects hidden categories", () => {
    expect(hitMarker(set, new Set(), 0.3, 0.3, 0)).toEqual({ category: "M1.b", index: 0 });
    expect(hitMarker(set, new Set(["M1.b"]), 0.3, 0.3, 0)).toEqual({ category: "M1.a", index: 0 });
    expect(hitMarker(set, new Set(), 5.5, 0.5, 0)).toEqual({ category: "M1.a", index: 1 });
    expect(hitMarker(set, new Set(), 3, 3, 0.1)).toBeNull();
    expect(hitMarker(set, new Set(), 6.2, 0.5, 0.3)).toEqual({ category: "M1.a", index: 1 });
  });
});

describe("nets and layers", () => {
  it("assigns net colours in first-seen order", () => {
    const m = netColors({
      wires: [{ net: "vdd", layer: "M1", width: 1, points: [] }, { net: "out", layer: "M1", width: 1, points: [] }, { net: "vdd", layer: "M2", width: 1, points: [] }],
      vias: [{ net: "gnd", via: "V1", x: 0, y: 0 }], unrouted: [],
    });
    expect([...m.keys()]).toEqual(["vdd", "out", "gnd"]);
    expect(new Set(m.values()).size).toBe(3);
    expect(netColors(null).size).toBe(0);
  });
  it("maps a routing layer name onto a viewer layer", () => {
    const ls = [{ key: "8/0", name: "Metal1.drawing" }, { key: "8/2", name: "Metal1.pin" }, { key: "10/0", name: "Metal2" }];
    expect(layerKeyForName(ls, "Metal1")).toBe("8/0");
    expect(layerKeyForName(ls, "metal2")).toBe("10/0");
    expect(layerKeyForName(ls, "Metal9")).toBeNull();
  });
});

describe("swatches", () => {
  it("mimics the fill pattern", () => {
    expect(swatchStyle(layer("1/0")).background).toBe("#f00");
    expect(swatchStyle(layer("1/0", { pattern: "hollow" })).background).toBe("transparent");
    expect(swatchStyle(layer("1/0", { pattern: "cross" }))["backgroundImage"]).toMatch(/repeating-linear-gradient.*repeating-linear-gradient/);
  });
});
