import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import type { TbKind, Testbenches } from "../api/sim";
import fixture from "./fixtures/tbAmp.json";

// the classes are the real output of the server (aicdo.sim.testbench)
const kinds = fixture["_kinds"] as unknown as TbKind[];
const testbenches: Testbenches = { kinds, roles: fixture["_roles"] as string[] };

const mocks = vi.hoisted(() => ({ generateTestbench: vi.fn(), guessRoles: vi.fn(), fetchSimPorts: vi.fn(), fetchSimReadiness: vi.fn() }));
vi.mock("../api/sim", () => ({
  fetchTestbenches: () => Promise.resolve(testbenches), generateTestbench: mocks.generateTestbench, guessRoles: mocks.guessRoles,
  fetchSimPorts: mocks.fetchSimPorts, fetchSimSources: vi.fn(), runLayoutSim: vi.fn(), fetchSimReadiness: mocks.fetchSimReadiness,
}));
vi.mock("../store/settings", () => ({ api: { job: vi.fn(), artifacts: vi.fn().mockResolvedValue([]) }, useSettings: () => ({ token: "" }) }));

import { SimEditor } from "../components/SimEditor";
import { TbClassPicker } from "../components/TbClassPicker";
import { resetTestbenchKinds } from "../components/SimTestbench";
import { buildSimParams, emptySim, type SimForm } from "../lib/sim";
import { biasMode, biasRole, neededParams, oneLine, roleChoice, roleChoices, roleOfChoice, setParam, emptyTb, tbBody } from "../lib/testbench";

const PORTS = ["inp", "inn", "out", "VDD", "VSS", "vb", "ibias"];
const guessed = { inp: "input+", inn: "input-", out: "output", VDD: "supply", VSS: "ground", vb: "bias_v", ibias: "bias_i" };
const READY = {
  simulator: { ok: true, label: "Simulator", detail: "ngspice" },
  models: { ok: false, label: "Device models", detail: "PDK model library not found" },
  extraction: { ok: true, label: "Extraction", detail: "devices only" },
  pdk: "ihp-sg13g2", corners: ["tt", "ss", "ff"], default_corner: "tt",
};

beforeEach(() => {
  resetTestbenchKinds();
  localStorage.clear();
  mocks.guessRoles.mockResolvedValue(guessed);
  mocks.fetchSimPorts.mockResolvedValue({ subckts: ["amp"], top: "amp", ports: PORTS });
  mocks.fetchSimReadiness.mockResolvedValue(READY);
  mocks.generateTestbench.mockResolvedValue({ kind: "amp_open", request: { analyses: [{ type: "op" }], sources: [] }, warnings: [] });
});

function Harness({ initial = emptySim }: { initial?: SimForm }) {
  const [form, setForm] = useState<SimForm>(initial);
  return (
    <>
      <SimEditor value={form} onChange={setForm} design="d" version="v1" hasLayout={false} nodes={[]} backendTestbench={false} />
      <pre data-testid="form">{JSON.stringify({ tb: form.tb, corner: form.corner })}</pre>
    </>
  );
}
const state = () => JSON.parse(screen.getByTestId("form").textContent ?? "{}") as { tb: { kind: string; roles: Record<string, string>; bias: Record<string, string>; params: Record<string, string>; targets: Record<string, string> }; corner: string };
const pick = async (name: string) => {
  const re = new RegExp(`testbench class ${name}`);
  await waitFor(() => expect(screen.queryByRole("radio", { name: re }) ?? screen.queryByRole("button", { name: "Change class" })).not.toBeNull());
  // a picked class folds the list: open it again to pick another
  if (!screen.queryByRole("radio", { name: re })) await userEvent.click(screen.getByRole("button", { name: "Change class" }));
  await userEvent.click(await screen.findByRole("radio", { name: re }));
};

describe("class picker", () => {
  it("groups the classes by circuit type, each with a description and what it reports", () => {
    const onChange = vi.fn();
    render(<TbClassPicker kinds={kinds} value="amp_open" onChange={onChange} />);
    const group = screen.getByRole("radiogroup", { name: "testbench class" });
    // the group is an eyebrow on each card of one continuous grid (name and group coincide for some classes)
    expect(within(group).getAllByText("Amplifier").length).toBeGreaterThan(0);
    expect(within(group).getAllByText("Inverter / logic").length).toBeGreaterThan(0);
    expect(within(group).getAllByText("Oscillator").length).toBeGreaterThan(0);
    const open = within(group).getByRole("radio", { name: /Amplifier, open loop/ });
    expect(open).toBeChecked();
    expect(open).toHaveTextContent(/Gain, unity-gain frequency and phase margin of an amplifier\./);
    expect(open).toHaveTextContent("Reports: Gain, Unity-gain frequency, Phase margin");
    expect(within(group).getByRole("radio", { name: /Amplifier, closed loop/ })).toHaveTextContent("Closed-loop -3 dB bandwidth");
    expect(within(group).getByRole("radio", { name: /Oscillation frequency/ })).toHaveTextContent("Reports: Period, Frequency");
    expect(within(group).getByRole("radio", { name: /Custom/ })).not.toBeChecked();
  });

  it("calls back with the class id, and with an empty id for custom", async () => {
    const onChange = vi.fn();
    render(<TbClassPicker kinds={kinds} value="" onChange={onChange} />);
    await userEvent.click(screen.getByRole("radio", { name: /Amplifier, closed loop/ }));
    expect(onChange).toHaveBeenLastCalledWith("amp_buffer");
    await userEvent.click(screen.getByRole("radio", { name: /Custom/ }));
    expect(onChange).toHaveBeenLastCalledWith("");
  });

  it("keeps the first sentence of a summary", () => {
    expect(oneLine("Gain and phase. Choose the load.")).toBe("Gain and phase.");
    expect(oneLine("No full stop")).toBe("No full stop");
  });
});

describe("bias roles", () => {
  it("shows one Bias entry for the voltage and the current bias", () => {
    expect(roleChoice("bias_v")).toBe("bias");
    expect(roleChoice("bias_i")).toBe("bias");
    expect(roleChoice("input")).toBe("input");
    expect(roleChoices(["supply", "bias_v", "bias_i", "none"])).toEqual(["supply", "bias", "none"]);
    expect(biasMode("bias_i")).toBe("i");
    expect(biasRole("v")).toBe("bias_v");
    // choosing Bias keeps the mode a bias port already had, a new bias port is a voltage
    expect(roleOfChoice("bias", "bias_i")).toBe("bias_i");
    expect(roleOfChoice("bias", "none")).toBe("bias_v");
    expect(roleOfChoice("output", "bias_i")).toBe("output");
  });
});

describe("setup page", () => {
  it("shows the readiness of the simulator, the models and the extraction", async () => {
    render(<Harness />);
    const line = await screen.findByRole("status", { name: "readiness" });
    await waitFor(() => expect(line).toHaveTextContent("Simulator"));
    expect(line).toHaveTextContent("Device models");
    const [sim, models, extraction] = Array.from(line.querySelectorAll("[data-ok]"));
    expect(sim).toHaveAttribute("data-ok", "true");
    expect(models).toHaveAttribute("data-ok", "false");
    expect(models).toHaveAttribute("title", "PDK model library not found");
    // a netlist source needs no extraction
    expect(extraction).toHaveAttribute("data-ok", "na");
  });

  it("offers the PDK's corners", async () => {
    render(<Harness />);
    await waitFor(() => expect(within(screen.getByLabelText("corner")).getByRole("option", { name: "ss" })).toBeInTheDocument());
    expect(within(screen.getByLabelText("corner")).getByRole("option", { name: "default (tt)" })).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("corner"), "ff");
    expect(state().corner).toBe("ff");
  });

  it("lists the required roles above the port table and marks a missing one", async () => {
    mocks.guessRoles.mockResolvedValue({ ...guessed, inp: "none" });
    render(<Harness />);
    await pick("Amplifier, open loop");
    const need = await screen.findByLabelText("required roles");
    await waitFor(() => expect(within(need).getAllByText(/✓/).length).toBeGreaterThan(0));
    const inpRow = within(screen.getByRole("table", { name: "port roles" })).getByLabelText("role of inp").closest("tr") as HTMLElement;
    expect(inpRow).toHaveTextContent("unassigned");
    expect(need.querySelector('[data-filled="false"]')).toHaveTextContent(/✗ Input \+/);
    await userEvent.selectOptions(within(inpRow).getByLabelText("role of inp"), "input+");
    await waitFor(() => expect(need.querySelector('[data-filled="false"]')).toBeNull());
  });

  it("gives a bias port a V / I mode and a value, and asks for the value", async () => {
    render(<Harness />);
    await pick("Amplifier, open loop");
    const table = await screen.findByRole("table", { name: "port roles" });
    const vb = within(table).getByLabelText("role of vb");
    await waitFor(() => expect(vb).toHaveValue("bias"));
    expect(within(table).getByLabelText("bias mode of vb")).toHaveValue("v");
    expect(within(table).getByLabelText("bias mode of ibias")).toHaveValue("i");
    expect(within(vb.closest("tr") as HTMLElement).getByText("needed")).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent(/voltage of port vb/);
    await userEvent.type(within(table).getByLabelText("bias value of vb"), "0.6");
    await userEvent.type(within(table).getByLabelText("bias value of ibias"), "10u");
    expect(within(vb.closest("tr") as HTMLElement).queryByText("needed")).toBeNull();
    // the mode changes the role the server gets, the value stays
    await userEvent.selectOptions(within(table).getByLabelText("bias mode of vb"), "i");
    await waitFor(() => expect(state().tb.roles["vb"]).toBe("bias_i"));
    expect(state().tb.bias).toMatchObject({ vb: "0.6", ibias: "10u" });
    await waitFor(() => expect(mocks.generateTestbench).toHaveBeenCalled());
    expect(mocks.generateTestbench.mock.calls.at(-1)![0]).toMatchObject({ roles: { vb: "bias_i", ibias: "bias_i" }, bias: { vb: "0.6", ibias: "10u" } });
    // a port that is not a bias port loses its value field
    await userEvent.selectOptions(within(table).getByLabelText("role of vb"), "none");
    expect(within(table).queryByLabelText("bias value of vb")).toBeNull();
  });

  it("puts only the class's own parameters in the form, with defaults as placeholders and the sweep details collapsed", async () => {
    render(<Harness />);
    await pick("Amplifier, open loop");
    const supply = await screen.findByLabelText("Supply");
    expect(supply).toHaveValue("");
    expect(supply).toHaveAttribute("placeholder", "1.2");
    expect(screen.getByLabelText("Input common mode")).toHaveAttribute("placeholder", "0.6");
    // a sweep detail sits in the collapsed advanced part
    const advanced = screen.getByTestId("tb-advanced");
    expect(within(advanced).getByLabelText("Start frequency")).toBeInTheDocument();
    expect(within(advanced).getByLabelText("Points per decade")).toBeInTheDocument();
    expect(screen.queryByLabelText("Pulse period")).toBeNull();
    // an edited value is kept; an emptied one is the default again
    await userEvent.type(supply, "1.8");
    expect(state().tb.params["vdd"]).toBe("1.8");
    await userEvent.clear(supply);
    expect(state().tb.params).not.toHaveProperty("vdd");
  });

  it("collapses the generated testbench once a class generates it", async () => {
    render(<Harness />);
    const details = (await screen.findByTestId("sim-advanced")) as HTMLDetailsElement;
    expect(details).toHaveTextContent("Show generated testbench");
    expect(details.open).toBe(true); // custom: the rows are the setup
    await pick("Amplifier, open loop");
    await waitFor(() => expect((screen.getByTestId("sim-advanced") as HTMLDetailsElement).open).toBe(false));
  });

  it("takes a target for each metric and flags a malformed one", async () => {
    render(<Harness />);
    await pick("Amplifier, open loop");
    const gain = await screen.findByLabelText("target of Gain");
    await userEvent.type(gain, ">=20");
    expect(state().tb.targets["gain_db"]).toBe(">=20");
    expect(gain).not.toHaveAttribute("aria-invalid");
    await userEvent.type(await screen.findByLabelText("bias value of vb"), "0.6");
    await userEvent.type(screen.getByLabelText("bias value of ibias"), "10u");
    await userEvent.type(screen.getByLabelText("target of Phase margin"), "fine");
    expect(screen.getByLabelText("target of Phase margin")).toHaveAttribute("aria-invalid", "true");
    expect(await screen.findByRole("alert")).toHaveTextContent(/Target of pm_deg/);
  });
});

describe("request building", () => {
  it("sends only the set parameters and the bias of bias ports", () => {
    const tb = { ...emptyTb, kind: "amp_open", roles: { a: "bias_v", b: "output" }, bias: { a: "0.6", b: "9" }, params: { vdd: "1.8", cload: "" } };
    expect(tbBody(tb)).toEqual({ kind: "amp_open", roles: { a: "bias_v", b: "output" }, params: { vdd: "1.8" }, bias: { a: "0.6" } });
    expect(setParam(tb, "vdd", "").params).not.toHaveProperty("vdd");
  });

  it("records the class and the targets in the run's request", () => {
    const form: SimForm = { ...emptySim, tb: { ...emptyTb, kind: "inv_vtc", targets: { vsw: "0.55..0.65", voh: " " } } };
    expect(buildSimParams(form)["testbench"]).toEqual({ kind: "inv_vtc", targets: { vsw: "0.55..0.65" } });
    expect(buildSimParams(emptySim)).not.toHaveProperty("testbench");
  });

  it("names the parameters a class cannot default", () => {
    const needs = { ...kinds[0]!, params: [...kinds[0]!.params, { name: "x", label: "Mystery", default: "", unit: "", help: "", choices: [] }] };
    expect(neededParams(needs, emptyTb).map((p) => p.name)).toEqual(["x"]);
    expect(neededParams(needs, { ...emptyTb, params: { x: "1" } })).toEqual([]);
    expect(neededParams(kinds[0]!, emptyTb)).toEqual([]);
  });
});

describe("collapsible class picker", () => {
  it("folds to the picked class and reopens with Change class", async () => {
    const onChange = vi.fn();
    const { rerender } = render(<TbClassPicker collapsible kinds={kinds} value="" onChange={onChange} />);
    expect(screen.getAllByRole("radio").length).toBe(kinds.length + 1); // every class and custom
    await userEvent.click(screen.getByRole("radio", { name: /Oscillation frequency/ }));
    rerender(<TbClassPicker collapsible kinds={kinds} value="osc_freq" onChange={onChange} />);
    expect(screen.getAllByRole("radio")).toHaveLength(1);
    expect(screen.getByRole("radio", { name: /Oscillation frequency/ })).toBeChecked();
    await userEvent.click(screen.getByRole("button", { name: "Change class" }));
    expect(screen.getAllByRole("radio").length).toBe(kinds.length + 1);
    await userEvent.click(screen.getByRole("radio", { name: /Amplifier, open loop/ }));
    expect(onChange).toHaveBeenLastCalledWith("amp_open");
  });
});
