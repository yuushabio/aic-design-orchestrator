import { meetsTarget, parseTarget, spiceNumber, targetError } from "../lib/simTargets";

describe("metric targets", () => {
  it("reads SPICE numbers", () => {
    expect(spiceNumber("10meg")).toBe(1e7);
    expect(spiceNumber("100f")).toBeCloseTo(1e-13);
    expect(spiceNumber("-2.5")).toBe(-2.5);
    expect(spiceNumber("1e-9")).toBe(1e-9);
    expect(spiceNumber("lots")).toBeNull();
  });

  it("parses comparisons, ranges and a plain number", () => {
    expect(parseTarget(">=40")).toEqual({ op: ">=", lo: 40 });
    expect(parseTarget(" < 1n ")).toEqual({ op: "<", lo: 1e-9 });
    expect(parseTarget("20..30")).toEqual({ op: "range", lo: 20, hi: 30 });
    expect(parseTarget("1.2")).toEqual({ op: "=", lo: 1.2 });
    expect(parseTarget("")).toBeNull();
    expect(parseTarget(">=x")).toBeNull();
  });

  it("says why a spec is unusable, and nothing for an empty one", () => {
    expect(targetError("")).toBeNull();
    expect(targetError(">=40")).toBeNull();
    expect(targetError("about 40")).toMatch(/Use >=40/);
  });

  it("checks a value against a target", () => {
    expect(meetsTarget(42, ">=40")).toBe(true);
    expect(meetsTarget(38, ">=40")).toBe(false);
    expect(meetsTarget(5e-10, "<1n")).toBe(true);
    expect(meetsTarget(25, "20..30")).toBe(true);
    expect(meetsTarget(31, "20..30")).toBe(false);
    expect(meetsTarget(1.2, "1.2")).toBe(true);
    expect(meetsTarget(1.5, "1.2")).toBe(false);
    // no target or no number: no verdict
    expect(meetsTarget(42, "")).toBeNull();
    expect(meetsTarget("failed", ">=1")).toBeNull();
    expect(meetsTarget(undefined, ">=1")).toBeNull();
  });
});
