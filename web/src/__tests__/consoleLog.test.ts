import { classifyLine, filterEntries, formatEntry, jobEntries, mergeEntries, type ConsoleEntry, type Level } from "../lib/consoleLog";

describe("console log model", () => {
  it("classifies lines by level", () => {
    expect(classifyLine("ERROR: drc failed")).toBe("error");
    expect(classifyLine("Traceback (most recent call last)")).toBe("error");
    expect(classifyLine("warning: grid snapped")).toBe("warn");
    expect(classifyLine("placing 12 devices")).toBe("info");
  });

  it("gives lines without a time the one before, and merges UI messages in time order", () => {
    const job = jobEntries("j1", ["a", "b", "c"], [1000, 0, 3000]);
    expect(job.map((e) => e.ts)).toEqual([1000, 1000, 3000]);
    const ui: ConsoleEntry[] = [{ id: "ui:1", ts: 2000, level: "info", source: "ui", text: "submitted" }];
    expect(mergeEntries(job, ui).map((e) => e.text)).toEqual(["a", "b", "submitted", "c"]);
  });

  it("filters by level and formats a line", () => {
    const all = [...jobEntries("j", ["fine", "error: bad"], undefined, 5000)];
    expect(filterEntries(all, new Set<Level>(["error"])).map((e) => e.text)).toEqual(["error: bad"]);
    expect(formatEntry({ id: "x", ts: 0, level: "warn", source: "ui", text: "hm" })).toBe("--:--:-- WARN  hm");
  });
});
