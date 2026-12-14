import { fireEvent, render, screen } from "@testing-library/react";
import { SimResults } from "../components/SimResults";
import type { Trace } from "../api/types";
import { robustExtent } from "../lib/chartAxes";
import {
  buildPlots, classify, defaultPlotState, hiddenNote, loadPlotState, plotStateKey, savePlotState, sigKey, type PlotState, type PT,
} from "../lib/simPlots";

const f = [1, 10, 100, 1e3];
const ac = (name: string, y: number[]): Trace => ({ name, analysis: "ac", x_label: "frequency", x: f, y });
// the 5T OTA AC run: the output gain, the stimulus at 0 dB and the DC-servo node at AC ground
const ota: Trace[] = [
  ac("vdb(inp)", [0, 0, 0, 0]), ac("vdb(inn)", [-500, -502, -499, -501]), ac("vdb(out)", [25, 24, 12, -5]),
  ac("vp(inp)", [0, 0, 0, 0]), ac("vp(inn)", [-90, 10, 33, 12]), ac("vp(out)", [-1, -20, -80, -120]),
];
const pts = (ts: Trace[]): PT[] => ts.map((t) => ({ t, sig: sigKey(t) }));
const state = (over: Partial<PlotState> = {}): PlotState => ({ ...defaultPlotState, ...over });
const titles = (items: ReturnType<typeof buildPlots>) => items.map((i) => (i.kind === "plot" ? i.plot.title : i.title));

describe("default hiding", () => {
  it("hides numerically-zero (AC ground) and stimulus traces, and the phase of a hidden node", () => {
    const info = classify(pts(ota));
    expect(info.get("ac|vdb(inn)")?.hidden).toBe("AC ground");
    expect(info.get("ac|vp(inn)")?.hidden).toBe("AC ground");
    expect(info.get("ac|vdb(inp)")?.hidden).toBe("stimulus (0 dB)");
    expect(info.get("ac|vdb(out)")?.hidden).toBeNull();
    expect(hiddenNote(pts(ota), info)).toMatch(/vdb\(inn\), vp\(inn\), AC ground/);
  });

  it("hides AC voltages that are numerically zero, and constant non-output signals", () => {
    const tran = (name: string, y: number[]): Trace => ({ name, analysis: "tran", x_label: "time", x: [0, 1, 2, 3], y });
    const ts = [ac("vdb(out)", [1, 2, 3, 4]), ac("vm(x)", [1e-20, 2e-20, 0, 0]), tran("v(vdd)", [1.2, 1.2, 1.2, 1.2]), tran("v(out)", [0, 1, 0, 1]), tran("v(flat)", [0.6, 0.6, 0.6, 0.6])];
    const info = classify(pts(ts));
    expect(info.get("ac|vm(x)")?.hidden).toBe("AC ground");
    expect(info.get("tran|v(vdd)")?.hidden).toBe("constant");
    expect(info.get("tran|v(flat)")?.hidden).toBe("constant");
    expect(info.get("tran|v(out)")?.hidden).toBeNull();
  });

  it("keeps a constant output, and never hides every signal of an analysis", () => {
    const tran = (name: string, y: number[]): Trace => ({ name, analysis: "tran", x_label: "time", x: [0, 1], y });
    expect(classify(pts([tran("v(out)", [1, 1]), tran("v(x)", [2, 2])])).get("tran|v(out)")?.hidden).toBeNull();
    expect(classify(pts([tran("v(vdd)", [1, 1])])).get("tran|v(vdd)")?.hidden).toBeNull();
  });

  it("plots the class's gain quantity (tb_od) instead of every leg of a differential output", () => {
    const ts = [ac("vdb(outp)", [10, 9, 8, 7]), ac("vdb(outn)", [10, 9, 8, 7]), ac("vdb(tb_od)", [40, 39, 20, 0])];
    const info = classify(pts(ts), "amp_open");
    expect(info.get("ac|vdb(outp)")?.hidden).toBe("not the gain quantity");
    expect(info.get("ac|vdb(tb_od)")?.hidden).toBeNull();
  });

  it("builds plots without the hidden traces, and with them on request", () => {
    const info = classify(pts(ota));
    const shown = buildPlots(pts(ota), info, state());
    expect(shown.flatMap((i) => (i.kind === "plot" ? i.plot.traces.map((t) => t.name) : []))).toEqual(["vdb(out)", "vp(out)"]);
    const all = buildPlots(pts(ota), info, state({ showHidden: true, layout: "single" }));
    expect(all.flatMap((i) => (i.kind === "plot" ? i.plot.traces.length : 0))).toEqual([3, 3]);
  });
});

describe("layouts", () => {
  const info = classify(pts(ota));
  const all = (layout: PlotState["layout"], extra: Partial<PlotState> = {}) => buildPlots(pts(ota), info, state({ layout, showHidden: true, ...extra }));

  it("keeps magnitude and phase apart in every layout", () => {
    for (const l of ["single", "role", "signal", "auto"] as const) {
      for (const it of all(l)) {
        if (it.kind !== "plot") continue;
        expect(new Set(it.plot.traces.map((t) => t.name.slice(0, 2) === "vp")).size).toBe(1);
      }
    }
  });

  it("single: one magnitude and one phase plot", () => {
    expect(titles(all("single"))).toEqual(["ac magnitude", "ac phase"]);
  });

  it("signal: one plot per signal, outputs first", () => {
    expect(titles(all("signal"))).toEqual([
      "ac magnitude - vdb(out)", "ac phase - vp(out)", "ac magnitude - vdb(inp)", "ac magnitude - vdb(inn)", "ac phase - vp(inp)", "ac phase - vp(inn)",
    ]);
  });

  it("role: outputs and inputs apart", () => {
    expect(titles(all("role"))).toEqual(["ac magnitude - outputs", "ac phase - outputs", "ac magnitude - inputs", "ac phase - inputs"]);
  });

  it("auto: splits a magnitude plot whose signals sit in separate bands", () => {
    expect(titles(all("auto")).filter((t) => t.startsWith("ac magnitude")).length).toBe(3);
    const close = [ac("vdb(a)", [10, 9, 8, 7]), ac("vdb(b)", [9, 8, 7, 6])];
    expect(titles(buildPlots(pts(close), classify(pts(close)), state()))).toEqual(["ac magnitude"]);
  });

  it("bode: one panel per node with magnitude and phase over each other", () => {
    const items = all("signal", { bode: true });
    const bodes = items.filter((i) => i.kind === "bode");
    expect(bodes.map((b) => b.kind === "bode" && b.title)).toEqual(["ac bode - out", "ac bode - inp", "ac bode - inn"]);
    const out = bodes.find((b) => b.kind === "bode" && b.id === "bode|out");
    expect(out?.kind === "bode" && [out.mag.cls, out.phase.cls]).toEqual(["mag", "phase"]);
  });

  it("custom: signals go to the plot they are assigned to; 0 is not plotted; unassigned hidden ones stay out", () => {
    const items = buildPlots(pts(ota), info, state({ layout: "custom", plots: 2, assign: { "ac|vdb(out)": 2, "ac|vp(out)": 0, "ac|vdb(inp)": 2, "ac|vdb(inn)": 1 } }));
    const by = Object.fromEntries(items.map((i) => [i.kind === "plot" ? i.plot.title : "", i.kind === "plot" ? i.plot.traces.map((t) => t.name) : []]));
    expect(by["ac magnitude - plot 2"]).toEqual(["vdb(out)", "vdb(inp)"]);
    expect(by["ac magnitude - plot 1"]).toEqual(["vdb(inn)"]);
    expect(Object.keys(by).some((k) => k.startsWith("ac phase"))).toBe(false);
    // an assignment beyond the plot count falls back to the last plot
    const clamp = buildPlots(pts(ota), info, state({ layout: "custom", plots: 1, assign: { "ac|vdb(out)": 5 } }));
    expect(titles(clamp)[0]).toBe("ac magnitude - plot 1");
  });

  it("overlaid runs share the plot of their signal", () => {
    const tagged = [...ota, { ...ota[2]!, name: "vdb(out) @ other" }].map((t) => ({ t, sig: sigKey({ ...t, name: t.name.replace(/ @ .*$/, "") }) }));
    const items = buildPlots(tagged, classify(tagged), state({ layout: "signal" }));
    const mag = items.find((i) => i.kind === "plot" && i.plot.title === "ac magnitude - vdb(out)");
    expect(mag?.kind === "plot" && mag.plot.traces.length).toBe(2);
  });
});

describe("autoscale", () => {
  it("ignores hidden traces: the plot's data holds only the shown ones", () => {
    const items = buildPlots(pts(ota), classify(pts(ota)), state({ layout: "single" }));
    const mag = items[0]!;
    const ys = mag.kind === "plot" ? mag.plot.traces.flatMap((t) => t.y) : [];
    expect(Math.min(...ys)).toBeGreaterThan(-10);
  });

  it("is robust to a lone outlier", () => {
    const y = Array.from({ length: 200 }, (_, i) => Math.sin(i / 10));
    y[100] = 1e6;
    const [lo, hi] = robustExtent([y]);
    expect(hi).toBeLessThan(10);
    expect(lo).toBeGreaterThan(-10);
    expect(robustExtent([[1, 2, 3]])).toEqual([1, 3]);
  });

  it("renders the OTA AC result with the output only, axes in dB", () => {
    localStorage.removeItem(plotStateKey("auto-ota", "amp_open"));
    render(<SimResults design="auto-ota" kind="amp_open" result={{ vectors: ota }} jobId="1" artifacts={[]} />);
    expect(screen.getByRole("img", { name: /ac magnitude \(1 trace\)/ })).toBeInTheDocument();
    expect(screen.queryByRole("img", { name: /vdb\(inn\)/ })).toBeNull();
    expect(screen.getByText(/hidden: .*vdb\(inn\).*AC ground/)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Show hidden traces"));
    expect(screen.getAllByRole("img").length).toBeGreaterThan(2);
    localStorage.removeItem(plotStateKey("auto-ota", "amp_open"));
  });
});

describe("persistence", () => {
  it("saves per design and testbench class and reads defaults for bad data", () => {
    const s = state({ layout: "custom", bode: true, plots: 3, assign: { "ac|vdb(out)": 3 }, axes: { x: { yMin: "-10", yLog: false } } });
    savePlotState("persist-d", "amp_open", s);
    expect(loadPlotState("persist-d", "amp_open")).toEqual(s);
    expect(loadPlotState("persist-d", "other")).toEqual(defaultPlotState);
    expect(loadPlotState("persist-e", "amp_open")).toEqual(defaultPlotState);
    localStorage.setItem(plotStateKey("persist-d", "bad"), "{\"layout\":\"nope\",\"plots\":-1,\"assign\":{\"a\":\"x\"}}");
    expect(loadPlotState("persist-d", "bad")).toEqual(defaultPlotState);
    for (const k of ["amp_open", "other", "bad"]) localStorage.removeItem(plotStateKey("persist-d", k));
  });

  it("survives a new run with the same signal names", () => {
    const run = (extra: Trace[]) => <SimResults design="persist-run" kind="amp_open" result={{ vectors: [...ota, ...extra] }} jobId="1" artifacts={[]} />;
    const first = render(run([]));
    fireEvent.change(screen.getByLabelText("Layout"), { target: { value: "custom" } });
    fireEvent.change(screen.getByLabelText("plot of vdb(out) (ac)"), { target: { value: "2" } });
    first.unmount();
    render(run([ac("vdb(new)", [1, 2, 3, 4])]));
    expect(screen.getByLabelText("Layout")).toHaveValue("custom");
    expect(screen.getByLabelText("plot of vdb(out) (ac)")).toHaveValue("2");
    localStorage.removeItem(plotStateKey("persist-run", "amp_open"));
  });
});
