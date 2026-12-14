import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import type { RenderInfo, DesignRenders } from "../api/renders";
import type { SimSources, TbKind, Testbenches } from "../api/sim";
import type { NetlistTemplateDetail } from "../api/types";
import { withPdkSupply } from "../lib/useSimRun";

const amp: TbKind = {
  id: "amp_open", label: "Amplifier, open loop", group: "Amplifier", summary: "Gain, UGBW and phase margin.",
  slots: [
    { id: "input", label: "Input", roles: ["input", "input+"], required: true, help: "" },
    { id: "output", label: "Output", roles: ["output"], required: true, help: "" },
    { id: "supply", label: "Supply", roles: ["supply"], required: false, help: "" },
    { id: "ground", label: "Ground", roles: ["ground"], required: false, help: "" },
    { id: "bias_v", label: "Voltage bias", roles: ["bias_v"], required: false, help: "" },
  ],
  params: [
    { name: "vdd", label: "Supply", default: "1.2", unit: "V", help: "", choices: [] },
    { name: "cload", label: "Load capacitance", default: "100f", unit: "F", help: "", choices: [] },
  ],
  metrics: [{ name: "gain_db", label: "DC gain", unit: "dB" }],
};
const inv: TbKind = {
  id: "inv_vtc", label: "Voltage transfer curve", group: "Inverter / logic", summary: "Sweep the input.",
  slots: [
    { id: "input", label: "Input", roles: ["input", "input+"], required: true, help: "" },
    { id: "output", label: "Output", roles: ["output"], required: true, help: "" },
    { id: "supply", label: "Supply", roles: ["supply"], required: false, help: "" },
    { id: "bias_i", label: "Current bias", roles: ["bias_i"], required: false, help: "" },
    { id: "bias_v", label: "Voltage bias", roles: ["bias_v"], required: false, help: "" },
  ],
  params: [{ name: "vdd", label: "Supply", default: "1.2", unit: "V", help: "", choices: [] }],
  metrics: [],
};
const testbenches: Testbenches = {
  kinds: [amp, inv],
  roles: ["supply", "ground", "input", "input+", "input-", "output", "output-", "bias_v", "bias_i", "clock", "enable", "none"],
};
const guessed = { inp: "input+", inn: "input-", out: "output", vdd: "supply", vss: "ground", vb: "bias_v" };

const mocks = vi.hoisted(() => ({
  fetchTestbenches: vi.fn(), generateTestbench: vi.fn(), guessRoles: vi.fn(), fetchSimPorts: vi.fn(), fetchSimSources: vi.fn(),
  fetchRenders: vi.fn(), job: vi.fn(), fetchSimReadiness: vi.fn(),
}));
vi.mock("../api/sim", () => ({
  fetchTestbenches: mocks.fetchTestbenches, generateTestbench: mocks.generateTestbench, guessRoles: mocks.guessRoles,
  fetchSimPorts: mocks.fetchSimPorts, fetchSimSources: mocks.fetchSimSources, runLayoutSim: vi.fn(), fetchSimReadiness: mocks.fetchSimReadiness,
}));
vi.mock("../api/renders", () => ({ fetchRenders: mocks.fetchRenders, fetchRenderView: vi.fn(), createCellRenders: vi.fn() }));
vi.mock("../store/settings", () => ({ api: { job: mocks.job, artifacts: vi.fn().mockResolvedValue([]) }, useSettings: () => ({ token: "" }) }));

import { SimEditor } from "../components/SimEditor";
import { SimResults } from "../components/SimResults";
import { SimSourcePicker } from "../components/SimSourcePicker";
import { resetTestbenchKinds } from "../components/SimTestbench";
import { emptySim, type SimForm } from "../lib/sim";
import { layoutPicks, runLabel, sourceError, type SimSource } from "../lib/simSource";
import { metricTable } from "../lib/simMetrics";
import { applySuggestion, changeKind, defaultParams, emptyTb, missingSlots, resolveKindId, suggestedTestbench, tbError, withPorts } from "../lib/testbench";

const render1 = (over: Partial<RenderInfo>): RenderInfo => ({
  job: "00001-n", backend: "native", op: "layout.route", action: "route", stage: "routing", created_at: "2026-11-20T10:00:00",
  finished_at: null, layout: { kind: "gds", path: "/r/routed.gds", cell: "inv" }, gds: null, cell: null, viewable: true, reason: null,
  snapshot: false, current: false, gallery: false, preview: false, metrics: {}, drc: null, badges: [], render_only: false, placement: false, ...over,
});
const renders = (stage: string, list: RenderInfo[]): DesignRenders => ({ design: "d", stage, backends: list.length ? [{ backend: "native", renders: list }] : [] });
const ok = (mode: "devices" | "parasitics", why = "extracted by klayout") => ({ mode, label: mode, ok: true, reason: why, backends: [{ backend: "klayout", ok: true, reason: "x", via: "extract" as const }] });
const grey = (mode: "devices" | "parasitics", why: string) => ({ mode, label: mode, ok: false, reason: why, backends: [] });

beforeEach(() => {
  resetTestbenchKinds();
  localStorage.clear();
  mocks.fetchTestbenches.mockResolvedValue(testbenches);
  mocks.fetchSimReadiness.mockResolvedValue({
    simulator: { ok: true, label: "Simulator", detail: "ngspice" }, models: { ok: true, label: "Device models", detail: "ihp-sg13g2 (ngspice)" },
    extraction: { ok: false, label: "Extraction", detail: "no layout" }, pdk: "ihp-sg13g2", corners: ["tt", "ss"], default_corner: "tt",
  });
  mocks.guessRoles.mockResolvedValue(guessed);
  mocks.fetchSimPorts.mockResolvedValue({ subckts: ["amp"], top: "amp", ports: ["inp", "inn", "out", "vdd", "vss", "vb"] });
  mocks.generateTestbench.mockResolvedValue({ kind: "amp_open", warnings: [], request: { analyses: [{ type: "op" }, { type: "ac", sweep: "dec", points: 20, fstart: 1, fstop: "10g" }], sources: [{ name: "tb_vdd", node: "vdd", ref: "0", dc: "1.2" }], measures: [{ name: "gain_db", analysis: "ac", expr: "FIND vdb(out) AT=1" }], save: ["inp", "out"] } });
  mocks.fetchSimSources.mockResolvedValue({ design: "d", job: null, choices: [ok("devices"), grey("parasitics", "no available backend extracts parasitics (verify.pex)")] } satisfies SimSources);
  mocks.fetchRenders.mockImplementation(async (_d: string, stage: string) =>
    stage === "routing" ? renders("routing", [render1({ job: "00009-r" })])
      : stage === "placing" ? renders("placing", [render1({ job: "00005-p", stage: "placing", op: "layout.place", layout: null })])
        : renders("cell", []));
});

describe("testbench state", () => {
  it("keeps the roles and the parameters of the same name when the kind changes", () => {
    let s = changeKind(emptyTb, amp);
    expect(s.params).toEqual({});
    s = { ...s, roles: { out: "output" }, params: { ...s.params, vdd: "1.8", cload: "" } };
    const to = changeKind(s, inv);
    expect(to.kind).toBe("inv_vtc");
    expect(to.params).toEqual({ vdd: "1.8" });
    expect(to.roles).toEqual({ out: "output" });
    expect(changeKind(to, null)).toMatchObject({ kind: "", params: {}, targets: {} });
    expect(defaultParams(amp).cload).toBe("100f");
  });
  it("names the missing roles and the bias that has no value", () => {
    expect(missingSlots(amp, { out: "output" }).map((s) => s.id)).toEqual(["input"]);
    expect(tbError(amp, { ...emptyTb, kind: "amp_open", roles: { out: "output" } })).toMatch(/input/);
    const base = { ...emptyTb, kind: "amp_open", roles: { inp: "input+", out: "output", vb: "bias_v" } };
    expect(tbError(amp, base)).toMatch(/voltage of port vb/);
    expect(tbError(amp, { ...base, bias: { vb: "0.5" } })).toBeNull();
    expect(tbError(null, base)).toBeNull();
  });
  it("keeps a user's role when ports reload and guesses the new ones", () => {
    const s = withPorts({ ...emptyTb, roles: { a: "clock" }, bias: { a: "1" } }, ["a", "b"], { a: "input", b: "output" });
    expect(s.roles).toEqual({ a: "clock", b: "output" });
    expect(s.bias).toEqual({ a: "1" });
  });
  it("preselects a suggested testbench on the ports it names", () => {
    // the keys of a real netlist template (aicdo.templates, GET /netlist-templates)
    const hint = suggestedTestbench({ id: "ota_5t", testbench: "amp_ac", testbench_roles: { inp: "input+", out: "output", vb: "bias_v", ghost: "clock" }, testbench_bias: { vb: "0.6" }, testbench_params: { vdd: "1.8" } });
    expect(hint).toEqual({ kind: "amp_ac", roles: { inp: "input+", out: "output", vb: "bias_v", ghost: "clock" }, params: { vdd: "1.8" }, bias: { vb: "0.6" } });
    const s = applySuggestion({ ...emptyTb, roles: { inp: "none", out: "none", vb: "none" } }, hint!, [amp, inv]);
    // `amp_ac` is the id of earlier versions: it maps onto the open-loop class (the closed-loop one when it asks for the buffer)
    expect(s).toMatchObject({ kind: "amp_open", roles: { inp: "input+", out: "output", vb: "bias_v" }, bias: { vb: "0.6" }, params: { vdd: "1.8" } });
    expect(resolveKindId("amp_ac", { feedback: "buffer" })).toBe("amp_buffer");
    expect(resolveKindId("inv_vtc")).toBe("inv_vtc");
    expect(suggestedTestbench({ name: "x" })).toBeNull();
    expect(suggestedTestbench({ testbench: "" })).toBeNull();
    expect(applySuggestion(emptyTb, { kind: "nope", roles: {}, params: {}, bias: {} }, [amp])).toBe(emptyTb);
  });
  it("takes the PDK's supply from the template detail and keeps a supply the template sets", () => {
    const t = { testbench: "amp_ac", testbench_params: {}, vdd: 1.8 } as unknown as NetlistTemplateDetail;
    expect(withPdkSupply(t).testbench_params).toEqual({ vdd: "1.8" });
    expect(withPdkSupply({ ...t, testbench_params: { vdd: "3.3" } }).testbench_params).toEqual({ vdd: "3.3" });
    expect(withPdkSupply({ ...t, vdd: null })).toEqual({ ...t, vdd: null });
  });
});

describe("source logic", () => {
  it("lists the layouts of the earlier stages and greys the ones without a layout", () => {
    const picks = layoutPicks({ cell: [], placing: [render1({ job: "00005-p", stage: "placing", layout: null })], routing: [render1({ job: "00009-r", current: true })] }, true);
    expect(picks.map((p) => [p.job, p.stage, p.ok])).toEqual([[null, "", true], ["00005-p", "placing", false], ["00009-r", "routing", true]]);
    expect(picks[2]!.label).toContain("(current)");
    expect(layoutPicks({}, false)[0]).toMatchObject({ ok: false, reason: expect.stringMatching(/no layout/) });
  });
  it("explains why a source cannot be simulated", () => {
    const sources: SimSources = { design: "d", job: null, choices: [ok("devices"), grey("parasitics", "no backend")] };
    const layout = (mode: "devices" | "parasitics", backend = ""): SimSource => ({ kind: "layout", job: null, mode, backend });
    expect(sourceError({ kind: "design" }, null)).toBeNull();
    expect(sourceError({ kind: "file", path: " ", top: "" }, null)).toMatch(/SPICE file/);
    expect(sourceError(layout("devices"), null)).toMatch(/Checking/);
    expect(sourceError(layout("devices"), sources)).toBeNull();
    expect(sourceError(layout("parasitics"), sources)).toBe("no backend");
    expect(sourceError(layout("devices", "magic"), sources)).toMatch(/magic cannot/);
  });
  it("labels a run by what it simulated", () => {
    expect(runLabel({ id: "7", backend: "ngspice", request: { netlist_path: "/r/layout_extracted.cir" } })).toBe("extracted layout · ngspice · 7");
    expect(runLabel({ id: "8", backend: "ngspice", request: { netlist_path: "/d/netlist.sp" } })).toBe("netlist · ngspice · 8");
  });
});

describe("metrics table", () => {
  it("names, orders and formats the measures, with the change between two runs", () => {
    const rows = metricTable([{ measures: { pm_deg: 60, gain_db: 40, custom: 1, ugbw_hz: 1e6, tpd_hl: "failed" } }, { measures: { gain_db: 36, ugbw_hz: 9e5 } }]);
    expect(rows.map((r) => r.name)).toEqual(["gain_db", "ugbw_hz", "pm_deg", "tpd_hl", "custom"]);
    const gain = rows[0]!;
    expect(gain).toMatchObject({ label: "DC gain", unit: "dB", values: ["40 dB", "36 dB"], delta: "-10%" });
    expect(rows[1]!.values[0]).toBe("1MHz");
    expect(rows[3]).toMatchObject({ failed: [true, false], values: ["failed", ""] });
  });
  it("shows a metrics table next to the plots", () => {
    render(<SimResults design="m" result={{ measures: { gain_db: 59.9998, ugbw_hz: 159193 }, vectors: [] }} jobId="1" artifacts={[]} />);
    const t = screen.getByRole("table", { name: "measures" });
    expect(within(t).getByText("DC gain")).toBeInTheDocument();
    expect(within(t).getByText("60 dB")).toBeInTheDocument();
    expect(within(t).getByText("159.2kHz")).toBeInTheDocument();
  });
  it("overlays another run: a column per run and traces of both", async () => {
    mocks.job.mockResolvedValue({ id: "2", op: "sim.run", backend: "ngspice", request: { netlist_path: "/r/x_extracted.cir" }, state: "succeeded",
      result: { measures: { gain_db: 36 }, vectors: [{ name: "v(out)", analysis: "tran", x_label: "time", x: [0, 1], y: [0, 1] }] } });
    const result = { measures: { gain_db: 40 }, vectors: [{ name: "v(out)", analysis: "tran", x_label: "time", x: [0, 1], y: [0, 1.2] }] };
    render(<SimResults design="ov" result={result} jobId="1" artifacts={[]} label="netlist · ngspice · 1" runs={[{ id: "2", label: "extracted layout · ngspice · 2" }]} />);
    await userEvent.selectOptions(screen.getByLabelText("overlay run"), "2");
    expect(await screen.findByText("-10%")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "netlist · ngspice · 1" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /tran.*2 traces/ })).toBeInTheDocument();
    localStorage.removeItem("aicdo.sim-plot.ov");
  });
});

function Harness({ initial = emptySim, hasLayout = true }: { initial?: SimForm; hasLayout?: boolean }) {
  const [form, setForm] = useState<SimForm>(initial);
  return (
    <>
      <SimEditor value={form} onChange={setForm} design="d" version="v1" hasLayout={hasLayout} nodes={[]} backendTestbench={false} />
      <pre data-testid="form">{JSON.stringify({ source: form.source, tb: form.tb, sources: form.sources.map((s) => s.name), measures: form.measures.map((m) => m.name), save: form.save })}</pre>
    </>
  );
}
const formState = () => JSON.parse(screen.getByTestId("form").textContent ?? "{}") as { source: SimSource; tb: { kind: string; roles: Record<string, string>; params: Record<string, string> }; sources: string[]; measures: string[]; save: string };

const pick = async (name: string) => {
  const re = new RegExp(`testbench class ${name}`);
  await waitFor(() => expect(screen.queryByRole("radio", { name: re }) ?? screen.queryByRole("button", { name: "Change class" })).not.toBeNull());
  // a picked class folds the list: open it again to pick another
  if (!screen.queryByRole("radio", { name: re })) await userEvent.click(screen.getByRole("button", { name: "Change class" }));
  await userEvent.click(await screen.findByRole("radio", { name: re }));
};

describe("source selector", () => {
  it("offers the design netlist, a SPICE file and a layout", async () => {
    render(<Harness />);
    const group = screen.getByRole("radiogroup", { name: "what is simulated" });
    expect(within(group).getByRole("radio", { name: "Design netlist" })).toBeChecked();
    await userEvent.click(within(group).getByRole("radio", { name: "Another SPICE file" }));
    expect(screen.getByLabelText("Top subcircuit")).toBeInTheDocument();
    expect(formState().source).toEqual({ kind: "file", path: "", top: "" });
    await userEvent.click(within(group).getByRole("radio", { name: "Design netlist" }));
    expect(screen.queryByLabelText("Top subcircuit")).toBeNull();
  });

  it("greys out the layout source with the reason when the design has none", async () => {
    mocks.fetchRenders.mockImplementation(async (_d: string, stage: string) => renders(stage, []));
    render(<Harness hasLayout={false} />);
    const radio = screen.getByRole("radio", { name: "Layout" });
    expect(radio).toBeDisabled();
    expect(screen.getByRole("note")).toHaveTextContent(/no layout yet/);
    await waitFor(() => expect(mocks.fetchRenders).toHaveBeenCalled());
  });

  it("picks a layout of an earlier stage and an extraction, greying the ones that are not possible", async () => {
    render(<Harness />);
    await userEvent.click(screen.getByRole("radio", { name: "Layout" }));
    const select = await screen.findByLabelText("layout to simulate");
    await waitFor(() => expect(within(select).getByRole("option", { name: /Routing · native · 00009-r/ })).toBeInTheDocument());
    expect(within(select).getByRole("option", { name: /00005-p.*no layout/ })).toBeDisabled();
    const extraction = screen.getByRole("radiogroup", { name: "extraction" });
    await waitFor(() => expect(within(extraction).getByLabelText(/Devices only/)).toBeEnabled());
    const para = within(extraction).getByLabelText(/With parasitics/);
    expect(para).toBeDisabled();
    expect(extraction).toHaveTextContent("verify.pex");
    await userEvent.selectOptions(select, "00009-r");
    await waitFor(() => expect(mocks.fetchSimSources).toHaveBeenLastCalledWith("d", "00009-r"));
    expect(formState().source).toMatchObject({ kind: "layout", job: "00009-r", mode: "devices" });
  });

  it("reports the extraction answer for the picked layout", async () => {
    const onSources = vi.fn();
    function P() {
      const [v, setV] = useState<SimSource>({ kind: "layout", job: null, mode: "devices", backend: "" });
      return <SimSourcePicker design="d" version="v" hasLayout value={v} onChange={setV} onSources={onSources} />;
    }
    render(<P />);
    await waitFor(() => expect(onSources).toHaveBeenCalledWith(expect.objectContaining({ choices: expect.any(Array) })));
  });
});

describe("testbench role table", () => {
  it("lists the ports with guessed roles and generates the rows", async () => {
    render(<Harness />);
    const classes = await screen.findByRole("radiogroup", { name: "testbench class" });
    await waitFor(() => expect(within(classes).getByRole("radio", { name: /Amplifier, open loop/ })).toBeInTheDocument());
    // grouped by circuit type, each class with its description and what it reports
    expect(within(classes).getByText("Amplifier")).toBeInTheDocument();
    expect(within(classes).getByText("Inverter / logic")).toBeInTheDocument();
    expect(within(classes).getByRole("radio", { name: /Amplifier, open loop/ })).toHaveTextContent("Reports: DC gain");
    await pick("Amplifier, open loop");
    const table = await screen.findByRole("table", { name: "port roles" });
    await waitFor(() => expect(within(table).getByLabelText("role of inp")).toHaveValue("input+"));
    expect(within(table).getByLabelText("role of out")).toHaveValue("output");
    expect(within(table).getByLabelText("role of vdd")).toHaveValue("supply");
    expect(within(table).getByLabelText("role of vss")).toHaveValue("ground");
    // a bias port asks for its value; the testbench waits for it
    expect(within(table).getByLabelText("role of vb")).toHaveValue("bias");
    expect(within(table).getByLabelText("bias mode of vb")).toHaveValue("v");
    expect(await screen.findByRole("alert")).toHaveTextContent(/voltage of port vb/);
    await userEvent.type(within(table).getByLabelText("bias value of vb"), "0.5");
    await waitFor(() => expect(mocks.generateTestbench).toHaveBeenCalled());
    const body = mocks.generateTestbench.mock.calls.at(-1)![0];
    // only what the user set is sent: the defaults are the class's
    expect(body).toMatchObject({ kind: "amp_open", roles: { inp: "input+", out: "output" }, bias: { vb: "0.5" }, params: {} });
    // the generated rows land in the editable advanced view
    await waitFor(() => expect(formState().measures).toEqual(["gain_db"]));
    expect(formState().sources).toEqual(["tb_vdd"]);
    expect(formState().save).toBe("inp out");
  });

  it("changes a role and regenerates", async () => {
    mocks.guessRoles.mockResolvedValue({ ...guessed, vb: "none" });
    render(<Harness />);
    await pick("Voltage transfer curve");
    const table = await screen.findByRole("table", { name: "port roles" });
    await waitFor(() => expect(within(table).getByLabelText("role of inp")).toHaveValue("input+"));
    mocks.generateTestbench.mockClear();
    await userEvent.selectOptions(within(table).getByLabelText("role of inp"), "input");
    await waitFor(() => expect(mocks.generateTestbench).toHaveBeenCalled());
    expect(mocks.generateTestbench.mock.calls.at(-1)![0].roles["inp"]).toBe("input");
    // a role this kind does not use is not offered
    expect(within(within(table).getByLabelText("role of inp")).queryByRole("option", { name: "Clock" })).toBeNull();
  });

  it("shows which required roles are missing", async () => {
    mocks.guessRoles.mockResolvedValue({ inp: "none", inn: "none", out: "output", vdd: "supply", vss: "ground", vb: "none" });
    render(<Harness />);
    await pick("Amplifier, open loop");
    expect(await screen.findByRole("alert")).toHaveTextContent(/Assign a port to input/);
    expect(screen.getByText(/✗ Input/)).toBeInTheDocument();
    expect(screen.getByText(/✓ Output/)).toBeInTheDocument();
    expect(mocks.generateTestbench).not.toHaveBeenCalled();
  });

  it("changing the kind keeps the roles and swaps the parameters", async () => {
    render(<Harness />);
    await pick("Amplifier, open loop");
    expect(await screen.findByLabelText("Load capacitance")).toBeInTheDocument();
    await pick("Voltage transfer curve");
    expect(screen.queryByLabelText("Load capacitance")).toBeNull();
    // the default is the placeholder: an empty value means it
    expect(screen.getByLabelText("Supply")).toHaveValue("");
    expect(screen.getByLabelText("Supply")).toHaveAttribute("placeholder", "1.2");
    expect(formState().tb.roles["out"]).toBe("output");
  });

  it("shows a server error of the generation", async () => {
    mocks.generateTestbench.mockRejectedValue(new Error("testbench 'amp_open' needs a output port"));
    mocks.guessRoles.mockResolvedValue({ inp: "input+", inn: "input-", out: "output", vdd: "supply", vss: "ground", vb: "none" });
    render(<Harness />);
    await pick("Amplifier, open loop");
    expect(await screen.findByText(/needs a output port/)).toBeInTheDocument();
  });
});
