import { clampRatio, DEFAULT_RATIO, loadRatio, ratioFromKey, ratioFromPointer, saveRatio } from "../lib/splitter";

describe("splitter logic", () => {
  it("clamps to 10..90 % when the width is unknown", () => {
    expect(clampRatio(0.5, 0)).toBe(0.5);
    expect(clampRatio(0, 0)).toBe(0.1);
    expect(clampRatio(2, 0)).toBe(0.9);
    expect(clampRatio(Number.NaN, 0)).toBe(DEFAULT_RATIO);
  });

  it("keeps both columns at the minimum width", () => {
    // 1000 px wide, 240 px minimum: 24..76 %
    expect(clampRatio(0.05, 1000, 240)).toBeCloseTo(0.24);
    expect(clampRatio(0.95, 1000, 240)).toBeCloseTo(0.76);
    expect(clampRatio(0.5, 1000, 240)).toBe(0.5);
    // too narrow for two minimum columns: split evenly
    expect(clampRatio(0.2, 400, 240)).toBe(0.5);
  });

  it("turns a pointer position into a ratio inside the container", () => {
    expect(ratioFromPointer(600, 100, 1000)).toBe(0.5);
    expect(ratioFromPointer(0, 100, 1000)).toBeCloseTo(0.24);
    expect(ratioFromPointer(5000, 100, 1000)).toBeCloseTo(0.76);
    expect(ratioFromPointer(5, 0, 0)).toBe(DEFAULT_RATIO);
  });

  it("maps arrow, Home and End keys, ignores the rest", () => {
    expect(ratioFromKey("ArrowLeft", 0.5, 0)).toBeCloseTo(0.47);
    expect(ratioFromKey("ArrowRight", 0.5, 0)).toBeCloseTo(0.53);
    expect(ratioFromKey("Home", 0.5, 1000)).toBeCloseTo(0.24);
    expect(ratioFromKey("End", 0.5, 1000)).toBeCloseTo(0.76);
    expect(ratioFromKey("ArrowLeft", 0.1, 0)).toBe(0.1);
    expect(ratioFromKey("a", 0.5, 0)).toBeNull();
  });

  it("stores the ratio and survives a broken storage", () => {
    window.localStorage.clear();
    expect(loadRatio("k")).toBeNull();
    saveRatio("k", 0.4321);
    expect(loadRatio("k")).toBe(0.432);
    window.localStorage.setItem("k", "7");
    expect(loadRatio("k")).toBeNull();
    const get = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("blocked"); });
    const set = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("blocked"); });
    expect(loadRatio("k")).toBeNull();
    expect(() => saveRatio("k", 0.5)).not.toThrow();
    get.mockRestore(); set.mockRestore();
    window.localStorage.clear();
  });
});
