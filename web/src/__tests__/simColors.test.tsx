import { fireEvent, render, screen, within } from "@testing-library/react";
import { SimResults } from "../components/SimResults";
import type { Trace } from "../api/types";
import { assignColors, buildPlots, classify, colorKey, defaultPlotState, loadPlotState, plotStateKey, sigKey, type PT } from "../lib/simPlots";

const f = [1, 10, 100, 1e3];
const ac = (name: string, y: number[]): Trace => ({ name, analysis: "ac", x_label: "frequency", x: f, y });
const ota: Trace[] = [
  ac("vdb(inp)", [0, 0, 0, 0]), ac("vdb(inn)", [-500, -502, -499, -501]), ac("vdb(out)", [25, 24, 12, -5]),
  ac("vp(inp)", [0, 0, 0, 0]), ac("vp(inn)", [-90, 10, 33, 12]), ac("vp(out)", [-1, -20, -80, -120]), ac("vdb(vdd)", [3, 2, 1, 0]),
];
const pts: PT[] = ota.map((t) => ({ t, sig: sigKey(t) }));
const info = classify(pts);

describe("signal colours", () => {
  it("are assigned once, outputs first, and stay the same in every plot and layout", () => {
    const colors = assignColors(pts, info);
    expect(colors.get("ac|out")).toBe(0);
    for (const layout of ["signal", "single", "role", "auto"] as const) {
      for (const bode of [false, true]) {
        const items = buildPlots(pts, info, { ...defaultPlotState, layout, bode, showHidden: true });
        for (const it of items) {
          const plots = it.kind === "plot" ? [it.plot] : [it.mag, it.phase];
          for (const p of plots) for (const t of p.traces) expect(assignColors(pts, info).get(colorKey(t))).toBe(colors.get(colorKey(t)));
        }
      }
    }
    // hiding or showing traces does not renumber the colours
    expect(assignColors(pts.filter((p) => p.t.name !== "vdb(inn)"), info).get("ac|out")).toBe(0);
  });

  it("are the same for the magnitude and the phase of a node", () => {
    const colors = assignColors(pts, info);
    expect(colorKey(ota[2]!)).toBe(colorKey(ota[5]!));
    expect(colors.get(colorKey(ota[2]!))).toBe(colors.get(colorKey(ota[5]!)));
  });

  it("differ between signals", () => {
    const colors = assignColors(pts, info);
    expect(new Set(colors.values()).size).toBe(colors.size);
    expect(colors.size).toBe(4);
  });

  it("take an override, and ignore a bad one", () => {
    expect(assignColors(pts, info, { "ac|out": 7 }).get("ac|out")).toBe(7);
    expect(assignColors(pts, info, { "ac|out": 99 }).get("ac|out")).toBe(0);
  });
});

describe("colour override", () => {
  it("is picked from the swatch, drawn, and persisted per design and testbench class", () => {
    const d = "color-persist";
    localStorage.removeItem(plotStateKey(d, "amp_open"));
    const { container } = render(<SimResults design={d} kind="amp_open" result={{ vectors: ota }} jobId="1" artifacts={[]} />);
    fireEvent.change(screen.getByDisplayValue("One plot per signal when magnitudes differ"), { target: { value: "signal" } });
    fireEvent.click(screen.getAllByRole("button", { name: "colour of vdb(out)" })[0]!);
    const pal = screen.getByRole("group", { name: "palette for vdb(out)" });
    fireEvent.click(within(pal).getByRole("button", { name: "colour 5" }));
    expect(loadPlotState(d, "amp_open").colors).toEqual({ "ac|out": 4 });
    expect(loadPlotState(d, "other").colors).toEqual({});
    const strokes = [...container.querySelectorAll("polyline")].map((p) => (p as SVGElement).style.stroke);
    expect(strokes).toContain("var(--s5)");
  });
});
