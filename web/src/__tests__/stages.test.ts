import ampDifferential from "./fixtures/amp-differential.json";
import type { StageStatus } from "../api/types";
import { fromHereStages, hideFields, previewBlocker, sidebarStatuses, statusDot, describeLayout } from "../lib/stages";
import { buildSimParams, emptySim, groupTraces, simFormFromParams, traceUnit } from "../lib/sim";
import { deviceKind } from "../lib/devices";
import { flowEntries } from "../components/FlowDialog";

const stage = (id: string, status: string): StageStatus => ({
  id, label: id, default_action: "x", actions: [], state: { status: status as "idle" },
});

describe("sidebar status mapping", () => {
  it("maps each state to a dot", () => {
    for (const s of ["idle", "running", "done", "failed", "stale"]) expect(statusDot(s).css).toBe(s);
    expect(statusDot("weird").state).toBe("idle");
    expect(statusDot(undefined).state).toBe("idle");
  });
  it("lists the 7 stages in order, idle before the first load", () => {
    expect(sidebarStatuses(null).map((r) => r.id)).toEqual(["netlist", "cell", "placing", "routing", "verification", "simulation", "generation"]);
    expect(sidebarStatuses(null).every((r) => r.dot.state === "idle")).toBe(true);
    const rows = sidebarStatuses([stage("netlist", "done"), stage("routing", "stale"), stage("cell", "failed")]);
    expect(rows.find((r) => r.id === "netlist")!.dot.state).toBe("done");
    expect(rows.find((r) => r.id === "routing")!.dot.label).toMatch(/stale/);
    expect(rows.find((r) => r.id === "cell")!.dot.state).toBe("failed");
    expect(rows.find((r) => r.id === "placing")!.dot.state).toBe("idle");
  });
});

describe("stage helpers", () => {
  it("hides design-filled fields and their required entries", () => {
    const out = hideFields({ type: "object", required: ["layout", "placer"], properties: { layout: {}, cell: {}, placer: {}, options: {} } },
      ["layout", "cell"]);
    expect(Object.keys(out.properties!)).toEqual(["placer", "options"]);
    expect(out.required).toEqual(["placer"]);
  });
  it("from-here covers this and later layout stages", () => {
    expect(fromHereStages("placing", "place", "place")).toEqual(["placing", "routing", "verification"]);
    expect(fromHereStages("verification", "lvs", "drc")).toEqual(["verification:lvs"]);
    expect(fromHereStages("simulation", "run", "run")).toEqual(["simulation"]);
  });
  it("describes layout refs and preview eligibility", () => {
    expect(describeLayout({ kind: "session", canvas: "aicdo_ota5", backend: "aicl-copilot-studio" })).toBe("canvas aicdo_ota5 (aicl-copilot-studio)");
    expect(describeLayout({ kind: "gds", path: "/a/b/x.gds", cell: "Y" })).toBe("gds file x.gds (cell Y)");
    expect(previewBlocker({ kind: "gds", path: "/a.gds" })).toBeNull();
    expect(previewBlocker({ kind: "session", canvas: "c", backend: "aicl-copilot-studio" })).toBeNull();
    expect(previewBlocker({ kind: "align_run", run_dir: "/r" })).toMatch(/ALIGN/);
  });
  it("flow entries keep stage order and non-default actions", () => {
    const stages = [{ ...stage("verification", "idle"), default_action: "drc" }, { ...stage("cell", "idle"), default_action: "from_netlist" }];
    expect(flowEntries({ verification: true, cell: true }, { verification: "lvs" }, stages)).toEqual(["cell", "verification:lvs"]);
  });
});

describe("simulation params", () => {
  it("builds analyses with numbers and SPICE strings", () => {
    const p = buildSimParams({
      ...emptySim,
      analyses: [{ type: "ac", sweep: "dec", points: "10", fstart: "1", fstop: "1meg" }, { type: "tran", tstep: "1n", tstop: "100n", tstart: "0", uic: false }],
      sources: [{ name: "in", node: "in", ref: "0", dc: "0.6", ac: "1", wave: "" }, { name: "", node: "", ref: "0", dc: "", ac: "", wave: "" }],
      corner: "tt", temperature: "27", measures: [{ name: "g", analysis: "", expr: "max v(out)" }],
    });
    expect(p["analyses"]).toEqual([
      { type: "ac", sweep: "dec", points: 10, fstart: 1, fstop: "1meg" },
      { type: "tran", tstep: "1n", tstop: "100n", tstart: 0, uic: false },
    ]);
    expect(p["sources"]).toEqual([{ name: "in", node: "in", ref: "0", dc: 0.6, ac: 1 }]);
    expect(p["corner"]).toBe("tt");
    expect(p["temperature"]).toBe(27);
    expect(p["measures"]).toEqual([{ name: "g", expr: "max v(out)" }]);
  });
  it("round-trips a generated differential-output amplifier request including VCVS probes", () => {
    const form = simFormFromParams(ampDifferential);
    expect(form.elements.some((e) => e.kind === "e" && e.value === "outp outn 1")).toBe(true);
    expect(buildSimParams(form)["elements"]).toEqual(ampDifferential.elements);
  });
  it.each(["future_kind", "", "E"])("preserves unrecognized element kind %j", (kind) => {
    const elements = [{ kind, name: "probe", node: "out", ref: "0", value: "inp inn 2" }];
    const form = simFormFromParams({ elements });
    expect(form.elements[0]?.kind).toBe(kind);
    expect(buildSimParams(form)["elements"]).toEqual(elements);
  });
  it("groups traces by analysis and axis", () => {
    const t = (name: string, analysis: string) => ({ name, analysis, x_label: "x", x: [1], y: [1] });
    const g = groupTraces([t("a", "ac"), t("b", "tran"), t("c", "ac")]);
    expect(g.map((x) => x.traces.length)).toEqual([2, 1]);
  });
});

describe("polish helpers", () => {
  it("infers units and keeps phase off the magnitude chart", () => {
    expect(["vdb(out)", "vp(out)", "v(out)", "i(vdd)"].map(traceUnit)).toEqual(["dB", "deg", "V", "A"]);
    const t = (name: string) => ({ name, analysis: "ac", x_label: "frequency", x: [1], y: [1] });
    const g = groupTraces([t("vdb(out)"), t("vp(out)"), t("vdb(x)")]);
    expect(g.map((x) => [x.unit, x.traces.length])).toEqual([["dB", 2], ["deg", 1]]);
  });
  it("round-trips sim params into the editor form", () => {
    const form = simFormFromParams({
      analyses: [{ type: "ac", sweep: "dec", points: 20, fstart: 1, fstop: "1meg" }],
      sources: [{ name: "in", node: "in", ref: "0", dc: 0.6, ac: 1 }],
      corner: "tt", temperature: 27, measures: [{ name: "g", expr: "max v(out)" }],
    });
    expect(form.analyses[0]).toMatchObject({ type: "ac", points: "20", fstop: "1meg" });
    expect(form.sources[0]).toMatchObject({ dc: "0.6", ac: "1" });
    expect(form.temperature).toBe("27");
    const back = buildSimParams(form);
    expect(back["analyses"]).toEqual([{ type: "ac", sweep: "dec", points: 20, fstart: 1, fstop: "1meg" }]);
    expect(simFormFromParams(undefined)).toEqual(emptySim);
  });
  it("keeps request variants and the variant of a measure through the editor form", () => {
    const variants = [{ name: "cmrr", overrides: [{ source: "tb_cm", ac: 1 }], analyses: [{ type: "ac", sweep: "dec", points: 20, fstart: 1, fstop: "10g" }] }];
    const req = {
      analyses: [{ type: "ac", sweep: "dec", points: 20, fstart: 1, fstop: "10g" }],
      measures: [
        { name: "gain_db", analysis: "ac", expr: "FIND vdb(out) AT=1" },
        { name: "cm_gain_db", analysis: "ac", expr: "FIND vdb(out) AT=1", variant: "cmrr" },
        { name: "cmrr_db", analysis: "ac", expr: "PARAM='gain_db-cm_gain_db'" },
      ],
      variants,
    };
    const form = simFormFromParams(req);
    expect(form.variants).toEqual(variants);
    expect(form.measures.map((m) => m.variant)).toEqual([undefined, "cmrr", undefined]);
    const back = buildSimParams(form);
    expect(back["variants"]).toEqual(variants);
    expect(back["measures"]).toEqual(req.measures);
    expect(buildSimParams(simFormFromParams({ analyses: [{ type: "op" }] }))["variants"]).toBeUndefined();
  });
  it("shows friendly device kinds", () => {
    expect(deviceKind({ kind: "X", model: "sg13_lv_nmos" })).toBe("subckt (sg13_lv_nmos)");
    expect(deviceKind({ kind: "R", model: null })).toBe("resistor");
  });
});
