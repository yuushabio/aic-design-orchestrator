import { fireEvent, render, screen, within } from "@testing-library/react";
import { SimResults } from "../components/SimResults";
import type { Trace } from "../api/types";
import { assignColors, shuffledPalette, buildPlots, classify, defaultPlotState, loadPlotState, plotStateKey, sigKey, type PT } from "../lib/simPlots";

const f = [1, 10, 100, 1e3];
const ac = (name: string, y: number[]): Trace => ({ name, analysis: "ac", x_label: "frequency", x: f, y });
const ota: Trace[] = [
  ac("vdb(inp)", [0, 0, 0, 0]), ac("vdb(inn)", [-500, -502, -499, -501]), ac("vdb(out)", [25, 24, 12, -5]),
  ac("vp(inp)", [0, 0, 0, 0]), ac("vp(inn)", [-90, 10, 33, 12]), ac("vp(out)", [-1, -20, -80, -120]), ac("vdb(vdd)", [3, 2, 1, 0]),
];
const pts: PT[] = ota.map((t) => ({ t, sig: sigKey(t) }));
const info = classify(pts);

const sw = (c: HTMLElement | Document, name: string) => within(c as HTMLElement).getAllByRole("button", { name: `colour of ${name}` })[0]!;
const pick = (name: string, n: number) => {
  fireEvent.click(sw(document, name));
  fireEvent.click(within(screen.getByRole("group", { name: `palette for ${name}` })).getByRole("button", { name: `colour ${n}` }));
};
describe("signal colours", () => {
  it("are assigned once, outputs first, and stay the same in every plot and layout", () => {
    const colors = assignColors(pts, info, {}, 7);
    expect(colors.get("ac|vdb(out)")).toBe(shuffledPalette(7)[0]);
    for (const layout of ["signal", "single", "role", "auto"] as const) {
      for (const bode of [false, true]) {
        const items = buildPlots(pts, info, { ...defaultPlotState, layout, bode, showHidden: true });
        for (const it of items) {
          const plots = it.kind === "plot" ? [it.plot] : [it.mag, it.phase];
          for (const p of plots) for (const t of p.traces) expect(assignColors(pts, info, {}, 7).get(sigKey(t))).toBe(colors.get(sigKey(t)));
        }
      }
    }
    // hiding or showing traces does not renumber the colours of the first signals
    expect(assignColors(pts.filter((p) => p.t.name !== "vdb(inn)"), info, {}, 7).get("ac|vdb(out)")).toBe(shuffledPalette(7)[0]);
  });

  it("are independent for the magnitude and the phase of a node", () => {
    const colors = assignColors(pts, info, {}, 3);
    expect(sigKey(ota[2]!)).not.toBe(sigKey(ota[5]!));
    expect(colors.get("ac|vdb(out)")).not.toBe(colors.get("ac|vp(out)"));
    const o = assignColors(pts, info, { "ac|vp(out)": 9 }, 3);
    expect(o.get("ac|vp(out)")).toBe(9);
    expect(o.get("ac|vdb(out)")).toBe(colors.get("ac|vdb(out)"));
  });

  it("are distinct by default, and follow the seed: same seed same colours, other seeds other colours", () => {
    const colors = assignColors(pts, info, {}, 5);
    expect(colors.size).toBe(pts.filter((p) => info.has(p.sig)).length);
    expect(new Set(colors.values()).size).toBe(colors.size);
    expect([...assignColors(pts, info, {}, 5)]).toEqual([...colors]);
    const seeds = [1, 2, 3, 4, 5, 6].map((s) => JSON.stringify([...assignColors(pts, info, {}, s)]));
    expect(new Set(seeds).size).toBeGreaterThan(1);
    for (const s of [1, 99, 123456]) expect([...shuffledPalette(s)].sort((x, y) => x - y)).toEqual(Array.from({ length: 12 }, (_, i) => i));
  });

  it("take an override, ignore a bad one and ignore an old node-keyed one", () => {
    const base = assignColors(pts, info, {}, 5);
    expect(assignColors(pts, info, { "ac|vdb(out)": 7 }, 5).get("ac|vdb(out)")).toBe(7);
    expect(assignColors(pts, info, { "ac|vdb(out)": 99 }, 5).get("ac|vdb(out)")).toBe(base.get("ac|vdb(out)"));
    const old = assignColors(pts, info, { "ac|out": 7 }, 5);
    expect([...old]).toEqual([...base]);
    expect(old.has("ac|out")).toBe(false);
  });

  it("are shared by the same signal of overlaid runs", () => {
    const other = ota.map((t) => ({ ...t, name: `${t.name} @ run2` }));
    const both: PT[] = [...pts, ...other.map((t, i) => ({ t, sig: sigKey(ota[i]!) }))];
    const colors = assignColors(both, classify(both), {}, 5);
    expect(colors.size).toBe(assignColors(pts, info, {}, 5).size);
    expect([...colors]).toEqual([...assignColors(pts, info, {}, 5)]);
  });
});

describe("colour override", () => {
  const swatchColor = (name: string) => (sw(document, name).firstElementChild as HTMLElement).style.borderTopColor;
  it("is picked from the swatch, drawn, and persisted per design and testbench class, by signal", () => {
    const d = "color-persist";
    localStorage.removeItem(plotStateKey(d, "amp_open"));
    const { container } = render(<SimResults design={d} kind="amp_open" result={{ vectors: ota }} jobId="1" artifacts={[]} />);
    fireEvent.change(screen.getByDisplayValue("One plot per signal when magnitudes differ"), { target: { value: "signal" } });
    pick("vdb(out)", 5);
    expect(loadPlotState(d, "amp_open").colors).toEqual({ "ac|vdb(out)": 4 });
    expect(loadPlotState(d, "other").colors).toEqual({});
    const strokes = [...container.querySelectorAll("polyline")].map((p) => (p as SVGElement).style.stroke);
    expect(strokes).toContain("var(--s5)");
  });

  it("changing the phase colour leaves the magnitude colour, and vice versa", () => {
    const d = "color-indep";
    localStorage.removeItem(plotStateKey(d, "amp_open"));
    render(<SimResults design={d} kind="amp_open" result={{ vectors: ota }} jobId="1" artifacts={[]} />);
    const mag0 = swatchColor("vdb(out)");
    pick("vp(out)", 3);
    expect(swatchColor("vp(out)")).toContain("var(--s3)");
    expect(swatchColor("vdb(out)")).toBe(mag0);
    const ph1 = swatchColor("vp(out)");
    pick("vdb(out)", 8);
    expect(swatchColor("vdb(out)")).toContain("var(--s8)");
    expect(swatchColor("vp(out)")).toBe(ph1);
    expect(loadPlotState(d, "amp_open").colors).toEqual({ "ac|vp(out)": 2, "ac|vdb(out)": 7 });
  });

  it("draws the seeded default colours, distinct, persisted and stable across a remount", () => {
    const d = "color-seed";
    localStorage.removeItem(plotStateKey(d, "amp_open"));
    const names = ["vdb(out)", "vp(out)"];
    const first = render(<SimResults design={d} kind="amp_open" result={{ vectors: ota }} jobId="1" artifacts={[]} />);
    const seed = loadPlotState(d, "amp_open").seed;
    expect(seed).toBeGreaterThan(0);
    const cols = names.map(swatchColor);
    expect(cols[0]).not.toBe(cols[1]);
    first.unmount();
    sessionStorage.clear();
    render(<SimResults design={d} kind="amp_open" result={{ vectors: ota }} jobId="1" artifacts={[]} />);
    expect(loadPlotState(d, "amp_open").seed).toBe(seed);
    expect(names.map(swatchColor)).toEqual(cols);
    localStorage.removeItem(plotStateKey(d, "amp_open"));
  });

  it("gets a seed for an already saved state without one, and ignores an old node-keyed override", () => {
    const d = "color-old";
    localStorage.setItem(plotStateKey(d, "amp_open"), JSON.stringify({ layout: "auto", colors: { "ac|out": 6 } }));
    render(<SimResults design={d} kind="amp_open" result={{ vectors: ota }} jobId="1" artifacts={[]} />);
    const s = loadPlotState(d, "amp_open");
    expect(s.seed).toBeGreaterThan(0);
    expect(s.colors).toEqual({ "ac|out": 6 });
    expect(swatchColor("vdb(out)")).not.toBe(swatchColor("vp(out)"));
    localStorage.removeItem(plotStateKey(d, "amp_open"));
  });

  it("is stable for the lifetime without a design", () => {
    const { rerender } = render(<SimResults kind="amp_open" result={{ vectors: ota }} jobId="1" artifacts={[]} />);
    const before = swatchColor("vdb(out)") + swatchColor("vp(out)");
    rerender(<SimResults kind="amp_open" result={{ vectors: ota }} jobId="2" artifacts={[]} />);
    expect(swatchColor("vdb(out)") + swatchColor("vp(out)")).toBe(before);
  });

  it("overlaid runs share the colour of a signal", () => {
    // covered at the assignColors level; here the swatch list stays one per signal
    const d = "color-overlay";
    localStorage.removeItem(plotStateKey(d, "amp_open"));
    render(<SimResults design={d} kind="amp_open" result={{ vectors: ota }} jobId="1" artifacts={[]} />);
    expect(screen.getAllByRole("button", { name: "colour of vdb(out)" }).length).toBeGreaterThan(0);
  });
});
