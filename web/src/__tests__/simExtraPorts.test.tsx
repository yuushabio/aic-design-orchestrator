import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { TbKind, Testbenches } from "../api/sim";
import type { Job } from "../api/types";

const amp: TbKind = {
  id: "amp_open", label: "Amplifier, open loop", group: "Amplifier", summary: "Gain, UGBW and phase margin.",
  slots: [
    { id: "input", label: "Input", roles: ["input", "input+"], required: true, help: "" },
    { id: "output", label: "Output", roles: ["output"], required: true, help: "" },
    { id: "supply", label: "Supply", roles: ["supply"], required: false, help: "" },
    { id: "bias_v", label: "Voltage bias", roles: ["bias_v"], required: false, help: "" },
  ],
  params: [{ name: "vdd", label: "Supply", default: "1.2", unit: "V", help: "", choices: [] }],
  metrics: [{ name: "gain_db", label: "DC gain", unit: "dB" }],
};
const inv: TbKind = {
  id: "inv_vtc", label: "Voltage transfer curve", group: "Inverter / logic", summary: "Sweep the input.",
  slots: [
    { id: "input", label: "Input", roles: ["input", "input+"], required: true, help: "" },
    { id: "output", label: "Output", roles: ["output"], required: true, help: "" },
    { id: "supply", label: "Supply", roles: ["supply"], required: false, help: "" },
  ],
  params: [{ name: "vdd", label: "Supply", default: "1.2", unit: "V", help: "", choices: [] }],
  metrics: [],
};
const testbenches: Testbenches = {
  kinds: [amp, inv],
  roles: ["supply", "ground", "input", "input+", "input-", "output", "output-", "bias_v", "bias_i", "clock", "enable", "none"],
};
const PORTS = ["inp", "inn", "out", "vdd", "vss", "vb"];
const guessed = { inp: "input+", inn: "input-", out: "output", vdd: "supply", vss: "ground", vb: "none" };

const mocks = vi.hoisted(() => ({
  fetchTestbenches: vi.fn(), generateTestbench: vi.fn(), guessRoles: vi.fn(), fetchSimPorts: vi.fn(), fetchSimSources: vi.fn(),
  fetchRenders: vi.fn(), job: vi.fn(), fetchSimReadiness: vi.fn(), doneRev: { value: 0 },
}));
vi.mock("../api/sim", () => ({
  fetchTestbenches: mocks.fetchTestbenches, generateTestbench: mocks.generateTestbench, guessRoles: mocks.guessRoles,
  fetchSimPorts: mocks.fetchSimPorts, fetchSimSources: mocks.fetchSimSources, runLayoutSim: vi.fn(), fetchSimReadiness: mocks.fetchSimReadiness,
}));
vi.mock("../api/renders", () => ({ fetchRenders: mocks.fetchRenders, fetchRenderView: vi.fn(), createCellRenders: vi.fn() }));
vi.mock("../store/settings", () => ({ api: { job: mocks.job, artifacts: vi.fn().mockResolvedValue([]) }, useSettings: () => ({ token: "" }) }));
vi.mock("../lib/designContext", () => ({ useJobRevs: () => ({ jobsRev: 0, doneRev: mocks.doneRev.value }) }));

import { SimEditor } from "../components/SimEditor";
import { SimResults } from "../components/SimResults";
import { SimSourcePicker } from "../components/SimSourcePicker";
import { resetTestbenchKinds } from "../lib/tbKinds";
import { resetDrafts, useDraftState } from "../store/drafts";
import { emptySim, buildSimParams, type SimForm } from "../lib/sim";
import { changeKind, extraBodies, extraError, newExtra, tbBody, emptyTb } from "../lib/testbench";
import { simChildId } from "../lib/useSimRun";
import type { SimSource } from "../lib/simSource";

const generated = (extraRows: unknown[] = []) => ({
  kind: "amp_open", warnings: [],
  request: {
    analyses: [{ type: "op" }], sources: [{ name: "tb_vdd", node: "vdd", ref: "0", dc: "1.2" }], measures: [{ name: "gain_db", analysis: "ac", expr: "x" }], save: ["out"],
    testbench: { kind: "amp_open", extra: extraRows }, ...(extraRows.length ? { expose: ["tail"] } : {}),
  },
  wiring: { pins: [], parts: [], measures: [], notes: [], config: {} },
});

beforeEach(() => {
  resetTestbenchKinds();
  resetDrafts();
  localStorage.clear();
  sessionStorage.clear();
  mocks.doneRev.value = 0;
  mocks.fetchTestbenches.mockResolvedValue(testbenches);
  mocks.fetchSimReadiness.mockResolvedValue({
    simulator: { ok: true, label: "Simulator", detail: "ngspice" }, models: { ok: true, label: "Models", detail: "x" },
    extraction: { ok: false, label: "Extraction", detail: "no layout" }, pdk: "ihp-sg13g2", corners: ["tt"], default_corner: "tt",
  });
  mocks.guessRoles.mockResolvedValue(guessed);
  mocks.fetchSimPorts.mockResolvedValue({ subckts: ["amp"], top: "amp", ports: PORTS, nets: ["tail", "n1"] });
  mocks.generateTestbench.mockImplementation(async (b: { extra?: unknown[] }) => generated(b.extra ?? []));
  mocks.fetchSimSources.mockResolvedValue({ design: "d", job: null, choices: [] });
  mocks.fetchRenders.mockResolvedValue({ design: "d", stage: "cell", backends: [] });
});

/** The form lives in the draft store, like the stage page's: a remount (flow rail, tab) finds it again. */
function Harness({ source }: { source?: SimSource }) {
  const [form, setForm] = useDraftState<SimForm>("d/sim/form", emptySim);
  const f = source ? { ...form, source } : form;
  return (
    <>
      <SimEditor value={f} onChange={(u) => setForm((cur) => (typeof u === "function" ? (u as (c: SimForm) => SimForm)(source ? { ...cur, source } : cur) : u))} design="d" version="v1" hasLayout nodes={[]} backendTestbench={false} />
      <pre data-testid="form">{JSON.stringify({ tb: f.tb, expose: f.expose, params: buildSimParams(f) })}</pre>
    </>
  );
}
const state = () => JSON.parse(screen.getByTestId("form").textContent ?? "{}") as { tb: { extra: { node: string; kind: string; dc: string; value: string }[] }; expose?: string[]; params: Record<string, unknown> };

const pick = async (name: string) => {
  const re = new RegExp(`testbench class ${name}`);
  await waitFor(() => expect(screen.queryByRole("radio", { name: re }) ?? screen.queryByRole("button", { name: "Change class" })).not.toBeNull());
  if (!screen.queryByRole("radio", { name: re })) await userEvent.click(screen.getByRole("button", { name: "Change class" }));
  await userEvent.click(await screen.findByRole("radio", { name: re }));
};
const addExtra = async () => {
  await screen.findByRole("table", { name: "port roles" });
  await userEvent.click(screen.getByRole("button", { name: /Extra port/ }));
};

describe("extra ports logic", () => {
  it("builds the server body from the rows: only what applies to each kind", () => {
    const rows = [
      newExtra({ node: "vb", kind: "i", dc: "10u", ac: "", value: "ignored" }),
      newExtra({ node: "out", kind: "c", value: "1p", ref: "vss", dc: "ignored" }),
      newExtra({ node: "in", kind: "v", dc: "0.9", wave: "pulse", waveArgs: "0 1 0 1n 1n 5n 10n", name: "vs" }),
    ];
    expect(extraBodies(rows)).toEqual([
      { node: "vb", kind: "i", dc: "10u" },
      { node: "out", kind: "c", ref: "vss", value: "1p" },
      { node: "in", kind: "v", name: "vs", dc: "0.9", wave: "pulse(0 1 0 1n 1n 5n 10n)" },
    ]);
    expect(tbBody({ ...emptyTb, kind: "amp_open" }, ["n1"]).extra).toBeUndefined();
    expect(tbBody({ ...emptyTb, kind: "amp_open", extra: rows }, ["n1"]).nets).toEqual(["n1"]);
  });
  it("says what a row still needs", () => {
    expect(extraError([newExtra()])).toMatch(/choose a node/);
    expect(extraError([newExtra({ node: "vb", kind: "v" })])).toMatch(/DC value, an AC magnitude or a waveform/);
    expect(extraError([newExtra({ node: "vb", kind: "v", wave: "sin", waveArgs: "" })])).toMatch(/DC value/);
    expect(extraError([newExtra({ node: "out", kind: "r" })])).toMatch(/give a value/);
    expect(extraError([newExtra({ node: "out", kind: "r", value: "1k" }), newExtra({ node: "vb", kind: "i", dc: "1u" })])).toBeNull();
  });
  it("keeps the extra ports when the class changes", () => {
    const rows = [newExtra({ node: "out", kind: "c", value: "1p" })];
    expect(changeKind({ ...emptyTb, extra: rows }, inv).extra).toBe(rows);
  });
  it("records the extra ports in the request and the nets to expose", () => {
    const form: SimForm = { ...emptySim, tb: { ...emptyTb, kind: "amp_open", extra: [newExtra({ node: "tail", kind: "c", value: "1p" })] }, expose: ["tail"] };
    const p = buildSimParams(form);
    expect(p["testbench"]).toMatchObject({ kind: "amp_open", extra: [{ node: "tail", kind: "c", value: "1p" }] });
    expect(p["expose"]).toEqual(["tail"]);
  });
});

describe("extra ports section", () => {
  it("adds a current source on a port and a load on an internal net, sends them and puts them into the rows", async () => {
    render(<Harness />);
    await pick("Amplifier, open loop");
    expect(await screen.findByRole("region", { name: "extra ports" })).toBeInTheDocument();
    await addExtra();
    await userEvent.selectOptions(screen.getByLabelText("node of extra port 1"), "vb");
    await userEvent.selectOptions(screen.getByLabelText("kind of extra port 1"), "i");
    await userEvent.type(screen.getByLabelText("DC of extra port 1"), "10u");
    await userEvent.click(screen.getByRole("button", { name: /Extra port/ }));
    // the node list offers every port, then the internal nets of the netlist
    const node2 = screen.getByLabelText("node of extra port 2");
    expect(within(node2).getByRole("option", { name: "inp" })).toBeInTheDocument();
    expect(within(node2).getByRole("option", { name: "tail" })).toBeEnabled();
    await userEvent.selectOptions(node2, "tail");
    await userEvent.selectOptions(screen.getByLabelText("kind of extra port 2"), "c");
    await userEvent.type(screen.getByLabelText("value of extra port 2"), "1p");
    await userEvent.selectOptions(screen.getByLabelText("reference of extra port 2"), "vss");
    await waitFor(() => expect(mocks.generateTestbench.mock.calls.at(-1)![0].extra).toHaveLength(2));
    expect(mocks.generateTestbench.mock.calls.at(-1)![0]).toMatchObject({
      extra: [{ node: "vb", kind: "i", dc: "10u" }, { node: "tail", kind: "c", value: "1p", ref: "vss" }], nets: ["tail", "n1"],
    });
    // saved with the testbench and recorded in the run
    await waitFor(() => expect(state().expose).toEqual(["tail"]));
    expect(state().params["testbench"]).toMatchObject({ kind: "amp_open", extra: [{ node: "vb", kind: "i" }, { node: "tail", kind: "c" }] });
    expect(state().params["expose"]).toEqual(["tail"]);
  });

  it("asks for what a row lacks and blocks until it is there", async () => {
    const onProblem = vi.fn();
    render(<SimEditor value={{ ...emptySim, tb: { ...emptyTb, kind: "amp_open", roles: { inp: "input+", out: "output" }, extra: [newExtra({ node: "vb", kind: "v" })] } }}
      onChange={vi.fn()} design="d" version="v1" hasLayout nodes={[]} backendTestbench={false} onProblem={onProblem} />);
    expect(await screen.findByTestId("extra-problem")).toHaveTextContent(/Extra port 1 \(vb\): give a DC value/);
    await waitFor(() => expect(onProblem).toHaveBeenLastCalledWith(expect.stringMatching(/give a DC value/)));
  });

  it("shows the server's clash errors", async () => {
    mocks.generateTestbench.mockRejectedValue(new Error("extra port on vdd (voltage source): 'vdd' is already driven by its role 'supply'"));
    render(<Harness />);
    await pick("Amplifier, open loop");
    await addExtra();
    await userEvent.selectOptions(screen.getByLabelText("node of extra port 1"), "vdd");
    await userEvent.type(screen.getByLabelText("DC of extra port 1"), "1");
    expect(await screen.findByText(/already driven by its role 'supply'/)).toBeInTheDocument();
  });

  it("greys the internal nets out with the reason while a layout is simulated", async () => {
    render(<Harness source={{ kind: "layout", job: null, mode: "devices", backend: "" }} />);
    await pick("Amplifier, open loop");
    await addExtra();
    const node = screen.getByLabelText("node of extra port 1");
    expect(within(node).getByRole("option", { name: /tail \(not for a layout\)/ })).toBeDisabled();
    expect(within(node).getByRole("option", { name: "inp" })).toBeEnabled();
    expect(screen.getByTestId("extra-nets-note")).toHaveTextContent(/netlist only|netlist/);
    // a netlist is not asked about nets of a layout: they are never sent
    await userEvent.selectOptions(node, "vb");
    await userEvent.selectOptions(screen.getByLabelText("kind of extra port 1"), "c");
    await userEvent.type(screen.getByLabelText("value of extra port 1"), "1p");
    await waitFor(() => expect(mocks.generateTestbench).toHaveBeenCalled());
    expect(mocks.generateTestbench.mock.calls.at(-1)![0].nets).toEqual([]);
  });

  it("survives a class change and a remount, without generating the same request again", async () => {
    const first = render(<Harness />);
    await pick("Amplifier, open loop");
    await addExtra();
    await userEvent.selectOptions(screen.getByLabelText("node of extra port 1"), "out");
    await userEvent.selectOptions(screen.getByLabelText("kind of extra port 1"), "c");
    await userEvent.type(screen.getByLabelText("value of extra port 1"), "1p");
    await waitFor(() => expect(mocks.generateTestbench.mock.calls.at(-1)![0].extra).toHaveLength(1));
    // another class: the extra port stays
    await pick("Voltage transfer curve");
    expect(screen.getByLabelText("value of extra port 1")).toHaveValue("1p");
    expect(state().tb.extra).toHaveLength(1);
    await pick("Amplifier, open loop");
    await waitFor(() => expect(screen.getByLabelText("node of extra port 1")).toHaveValue("out"));
    // the setup mounts again (flow rail, tab): same rows, and nothing is asked of the server again
    await waitFor(() => expect(screen.getByLabelText("role of inp")).toHaveValue("input+"));
    await new Promise((r) => setTimeout(r, 300));
    first.unmount();
    mocks.generateTestbench.mockClear();
    mocks.fetchSimPorts.mockClear();
    mocks.guessRoles.mockClear();
    render(<Harness />);
    expect(await screen.findByLabelText("node of extra port 1")).toHaveValue("out");
    expect(screen.getByLabelText("value of extra port 1")).toHaveValue("1p");
    // the ports and the testbench are on screen at once (no empty table)
    expect(screen.getByLabelText("role of inp")).toHaveValue("input+");
    await new Promise((r) => setTimeout(r, 400));
    expect(mocks.generateTestbench).not.toHaveBeenCalled();
    expect(mocks.fetchSimPorts).not.toHaveBeenCalled();
    expect(mocks.guessRoles).not.toHaveBeenCalled();
    expect(state().tb.extra[0]).toMatchObject({ node: "out", kind: "c", value: "1p" });
  });

  it("removes a row", async () => {
    render(<Harness />);
    await pick("Amplifier, open loop");
    await addExtra();
    expect(screen.getAllByTestId("extra-row")).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "remove extra port 1" }));
    expect(screen.queryAllByTestId("extra-row")).toHaveLength(0);
  });
});

describe("remount state of the simulation setup", () => {
  it("keeps the 'Show generated testbench' disclosure open across a remount", async () => {
    const first = render(<Harness />);
    const summary = (await screen.findByTestId("sim-advanced")).querySelector("summary") as HTMLElement;
    // custom setup: open by default; close it, then pick a class (collapsed by default) and open it
    await userEvent.click(summary);
    expect(screen.getByTestId("sim-advanced")).not.toHaveAttribute("open");
    first.unmount();
    render(<Harness />);
    expect(await screen.findByTestId("sim-advanced")).not.toHaveAttribute("open");
    await userEvent.click(screen.getByTestId("sim-advanced").querySelector("summary") as HTMLElement);
    expect(screen.getByTestId("sim-advanced")).toHaveAttribute("open");
  });

  it("re-reads the extraction choices when a job finishes elsewhere", async () => {
    function P() {
      return <SimSourcePicker design="d" version="v" hasLayout value={{ kind: "layout", job: "j1", mode: "devices", backend: "" }} onChange={vi.fn()} />;
    }
    const { rerender } = render(<P />);
    await waitFor(() => expect(mocks.fetchSimSources).toHaveBeenCalledTimes(1));
    mocks.doneRev.value = 1;
    rerender(<P />);
    await waitFor(() => expect(mocks.fetchSimSources).toHaveBeenCalledTimes(2));
  });
});

describe("results state", () => {
  const trace = (name: string, analysis = "ac") => ({ name, analysis, x_label: "freq", x: [1, 2], y: [1, 2] });
  const result = (names: string[]) => ({ vectors: names.map((n) => trace(n)), measures: {} });
  const pickLayout = (v: string) => userEvent.selectOptions(screen.getByLabelText("Layout"), v);
  const plotOf = (name: string) => screen.getByLabelText(`plot of ${name} (ac)`);

  it("keeps the layout, the signal assignment and the overlaid run across a remount", async () => {
    mocks.job.mockResolvedValue({ id: "j0", state: "succeeded", request: {}, backend: "ngspice", result: result(["v(out)"]), created_at: "2026-11-20T10:00:00" });
    const runs = [{ id: "j0", label: "run j0" }];
    const props = { design: "d", jobId: "j1", artifacts: [], runs, label: "this" };
    const first = render(<SimResults {...props} result={result(["v(out)", "v(x)"])} />);
    await pickLayout("custom");
    await userEvent.selectOptions(plotOf("v(x)"), "0");
    await userEvent.selectOptions(screen.getByLabelText("overlay run"), "j0");
    first.unmount();
    render(<SimResults {...props} result={result(["v(out)", "v(x)"])} />);
    expect(screen.getByLabelText("Layout")).toHaveValue("custom");
    expect(plotOf("v(out)")).toHaveValue("1");
    expect(plotOf("v(x)")).toHaveValue("0");
    expect(screen.getByLabelText("overlay run")).toHaveValue("j0");
  });

  it("keeps the assignment of the signals a new run still has by name", async () => {
    const props = { design: "d2", artifacts: [], label: "this" };
    const { rerender } = render(<SimResults {...props} jobId="j1" result={result(["v(a)", "v(b)"])} />);
    await pickLayout("custom");
    await userEvent.selectOptions(plotOf("v(b)"), "2");
    rerender(<SimResults {...props} jobId="j2" result={result(["v(b)", "v(c)"])} />);
    expect(plotOf("v(b)")).toHaveValue("2");
    expect(plotOf("v(c)")).toHaveValue("1");
  });
});

describe("layout simulation child", () => {
  const parent = (over: Partial<Job>): Job => ({
    id: "p1", op: "stage.run", backend: "flow", request: {}, state: "running", run_dir: "", result: null, error: null, created_at: "", started_at: null, finished_at: null,
    events: [], ...over,
  });
  it("names the simulation as soon as the parent starts it", () => {
    const events = [
      { seq: 0, ts: "", kind: "child", data: { job: "x1", stage: "simulation", action: "extract", role: "extract" } },
      { seq: 1, ts: "", kind: "child", data: { job: "s1", stage: "simulation", action: "run", role: "stage" } },
    ];
    expect(simChildId(parent({ events: [events[0]!] }))).toBeNull();
    expect(simChildId(parent({ events }))).toBe("s1");
    expect(simChildId(parent({ events, state: "succeeded", result: { stages: [{ stage: "simulation", job: "s1" }] } }))).toBe("s1");
    expect(simChildId({ ...parent({}), op: "sim.run" })).toBeNull();
  });
});
