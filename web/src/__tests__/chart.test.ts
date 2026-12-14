import { formatSi, logTicks, makeScale, nearestIndex, niceNum, niceTicks, wantsLogX } from "../lib/chart";

describe("chart helpers", () => {
  it("niceNum rounds to 1/2/5", () => {
    expect(niceNum(0.8, true)).toBe(1);
    expect(niceNum(23, true)).toBe(20);
    expect(niceNum(46, true)).toBe(50);
    expect(niceNum(46, false)).toBe(50);
  });
  it("niceTicks covers the data with round steps", () => {
    const t = niceTicks(0.13, 9.4, 5);
    expect(t.min).toBeLessThanOrEqual(0.13);
    expect(t.max).toBeGreaterThanOrEqual(9.4);
    expect(t.ticks).toEqual([0, 2, 4, 6, 8, 10]);
    expect(niceTicks(-1, 1).ticks).toContain(0);
  });
  it("niceTicks handles a flat series and float noise", () => {
    const flat = niceTicks(5, 5);
    expect(flat.min).toBeLessThan(5);
    expect(flat.max).toBeGreaterThan(5);
    expect(niceTicks(0, 0.3, 4).ticks.every((v) => Number.isFinite(v) && String(v).length < 8)).toBe(true);
  });
  it("logTicks snaps to decades", () => {
    expect(logTicks(3, 2e5)).toEqual({ ticks: [1, 10, 100, 1000, 1e4, 1e5, 1e6], min: 1, max: 1e6 });
    expect(logTicks(10, 10).ticks).toEqual([10, 100]);
    expect(logTicks(-1, 5).ticks).toEqual([1, 10]);
  });
  it("makeScale linear and log", () => {
    const lin = makeScale(0, 10, 0, 100);
    expect(lin(5)).toBe(50);
    const log = makeScale(1, 1000, 0, 300, true);
    expect(log(10)).toBeCloseTo(100);
    expect(log(1000)).toBeCloseTo(300);
    expect(makeScale(0, 1, 100, 0)(0.25)).toBe(75); // inverted y range
  });
  it("log x only for positive AC sweeps", () => {
    expect(wantsLogX("ac", [1, 10, 100])).toBe(true);
    expect(wantsLogX("ac", [0, 10])).toBe(false);
    expect(wantsLogX("tran", [1, 2])).toBe(false);
  });
  it("nearestIndex finds the closest sample", () => {
    const xs = [0, 1, 2, 4, 8];
    expect(nearestIndex(xs, -3)).toBe(0);
    expect(nearestIndex(xs, 2.9)).toBe(2);
    expect(nearestIndex(xs, 3.1)).toBe(3);
    expect(nearestIndex(xs, 100)).toBe(4);
    expect(nearestIndex([], 1)).toBe(-1);
  });
  it("formatSi uses SI prefixes", () => {
    expect(formatSi(0.0012)).toBe("1.2m");
    expect(formatSi(1e6)).toBe("1M");
    expect(formatSi(1500)).toBe("1.5k");
    expect(formatSi(0)).toBe("0");
    expect(formatSi(-2.5e-9)).toBe("-2.5n");
  });
});
