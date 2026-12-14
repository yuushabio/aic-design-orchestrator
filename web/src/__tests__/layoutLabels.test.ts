import { beforeEach, describe, expect, it } from "vitest";
import {
  DEFAULT_LABEL_PREFS, describeLabel, hitLabel, labelCounts, labelMode, labelOfShape, loadLabelPrefs, pinLayers, placeLabels, sanitizeLabelPrefs, saveLabelPrefs,
  selectLabels, MAX_CANDIDATES,
} from "../lib/layoutLabels";
import type { ViewLabel, ViewLayer } from "../lib/layoutView";

const lb = (text: string, x: number, y: number, over: Partial<ViewLabel> = {}): ViewLabel => ({ text, layer: 8, datatype: 2, x, y, depth: 0, ...over });
const view = { x0: 0, y0: 100, scale: 1 };
const size = { w: 200, h: 100 };
const measure = (t: string) => t.length * 6;

describe("selectLabels", () => {
  const labels = [lb("A", 1, 1), lb("B", 2, 2, { depth: 1, cell: "SUB" }), lb("C", 3, 3, { layer: 9, datatype: 0 }), lb("D", 4, 4, { depth: undefined })];
  it("off shows nothing, top the shown cell's labels, all also the sub-cells'", () => {
    expect(selectLabels(labels, "off", {})).toEqual([]);
    expect(selectLabels(labels, "top", {}).map((l) => l.text)).toEqual(["A", "C", "D"]);
    expect(selectLabels(labels, "all", {}).map((l) => l.text)).toEqual(["A", "B", "C", "D"]);
  });
  it("respects layer visibility", () => {
    expect(selectLabels(labels, "all", { "8/2": false }).map((l) => l.text)).toEqual(["C"]);
  });
});

describe("placeLabels", () => {
  it("puts labels at constant pixel size independent of zoom, y flipped", () => {
    const a = placeLabels([lb("A", 10, 40)], view, size, measure);
    const b = placeLabels([lb("A", 10, 40)], { x0: 0, y0: 100, scale: 4 }, { w: 800, h: 400 }, measure);
    expect(a.placed[0]).toMatchObject({ sx: 10, sy: 60, w: 12 });
    expect(b.placed[0]).toMatchObject({ sx: 40, sy: 240, w: 12 });
  });
  it("skips labels off screen", () => {
    expect(placeLabels([lb("A", 500, 40), lb("B", 10, -300)], view, size, measure).placed).toEqual([]);
  });
  it("drops overlapping labels, top-level first", () => {
    const r = placeLabels([lb("SUBPIN", 10, 50, { depth: 1 }), lb("TOP", 12, 50)], view, size, measure);
    expect(r.placed.map((p) => p.label.text)).toEqual(["TOP"]);
    expect(r.hidden).toBe(1);
  });
  it("keeps labels that do not overlap", () => {
    const r = placeLabels([lb("A", 10, 50), lb("B", 10, 70), lb("C", 100, 50)], view, size, measure);
    expect(r.placed).toHaveLength(3);
  });
  it("hides everything when too dense, and caps what is drawn", () => {
    const many = Array.from({ length: MAX_CANDIDATES + 1 }, (_, i) => lb(`n${i}`, i % 200, 1 + (i % 90)));
    expect(placeLabels(many, view, size, measure)).toMatchObject({ placed: [], tooDense: true });
    const row = Array.from({ length: 30 }, (_, i) => lb("x", i * 7, 50));
    expect(placeLabels(row, { x0: 0, y0: 100, scale: 1 }, { w: 1000, h: 100 }, () => 1, 5).placed).toHaveLength(5);
  });
});

describe("hit testing", () => {
  const labels = [lb("VDD", 100, 100), lb("GND", 110, 100, { depth: 1, cell: "SUB" })];
  it("finds the nearest label within the tolerance", () => {
    expect(hitLabel(labels, "all", {}, 108, 100, 5)?.text).toBe("GND");
    expect(hitLabel(labels, "all", {}, 300, 100, 5)).toBeNull();
  });
  it("ignores labels the mode or visibility hides", () => {
    expect(hitLabel(labels, "top", {}, 110, 100, 3)).toBeNull();
    expect(hitLabel(labels, "off", {}, 100, 100, 3)).toBeNull();
    expect(hitLabel(labels, "all", { "8/2": false }, 100, 100, 3)).toBeNull();
  });
  const layer = (over: Partial<ViewLayer>): ViewLayer => ({ key: "8/2", layer: 8, datatype: 2, name: "Metal1.pin", color: "#f00", frame: "#f00", pattern: "solid", boxes: [], polys: [], count: 1, pin: true, ...over });
  it("names a pin shape by the label inside it", () => {
    const l = layer({ boxes: [0, 0, 50, 50, 90, 90, 120, 120] });
    expect(labelOfShape(labels, { layer: l, kind: "box", index: 1 })?.text).toBe("VDD");
    expect(labelOfShape(labels, { layer: l, kind: "box", index: 0 })).toBeNull();
    const p = layer({ boxes: [], polys: [[90, 90, 90, 120, 130, 120, 130, 90]] });
    expect(labelOfShape(labels, { layer: p, kind: "poly", index: 0 })?.text).toBe("VDD");
  });
  it("lists visible pin layers and describes labels", () => {
    const ls = [layer({}), layer({ key: "8/0", datatype: 0, pin: false }), layer({ key: "9/2", layer: 9, pin: true })];
    expect(pinLayers(ls, { "9/2": false }).map((l) => l.key)).toEqual(["8/2"]);
    expect(describeLabel(labels[0]!, "Metal1.pin")).toBe("VDD (Metal1.pin)");
    expect(describeLabel(labels[1]!)).toBe("GND in SUB");
  });
});

describe("label prefs", () => {
  beforeEach(() => window.localStorage.clear());
  it("round-trips through localStorage and sanitizes junk", () => {
    expect(loadLabelPrefs()).toEqual(DEFAULT_LABEL_PREFS);
    saveLabelPrefs({ show: false, scope: "all", pins: true });
    expect(loadLabelPrefs()).toEqual({ show: false, scope: "all", pins: true });
    expect(sanitizeLabelPrefs({ show: "x", scope: "bogus", pins: 3 })).toEqual(DEFAULT_LABEL_PREFS);
    window.localStorage.setItem("aicdo.layout.labels", "{not json");
    expect(loadLabelPrefs()).toEqual(DEFAULT_LABEL_PREFS);
  });
  it("migrates the old {mode, pins} value", () => {
    expect(sanitizeLabelPrefs({ mode: "off", pins: true })).toEqual({ show: false, scope: "top", pins: true });
    expect(sanitizeLabelPrefs({ mode: "all", pins: false })).toEqual({ show: true, scope: "all", pins: false });
    expect(sanitizeLabelPrefs({ mode: "top" })).toEqual({ show: true, scope: "top", pins: false });
    window.localStorage.setItem("aicdo.layout.labels", JSON.stringify({ mode: "all", pins: true }));
    expect(loadLabelPrefs()).toEqual({ show: true, scope: "all", pins: true });
  });
  it("derives the mode and counts labels per layer by scope", () => {
    expect(labelMode({ show: false, scope: "all", pins: false })).toBe("off");
    expect(labelMode({ show: true, scope: "all", pins: false })).toBe("all");
    const ls = [lb("A", 1, 1), lb("B", 2, 2, { depth: 1 }), lb("C", 3, 3, { layer: 9, datatype: 0 })];
    expect([...labelCounts(ls, "top")]).toEqual([["8/2", 1], ["9/0", 1]]);
    expect(labelCounts(ls, "all").get("8/2")).toBe(2);
  });
});
