import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import type { TbKind, TbResult, TbBody, Testbenches } from "../api/sim";
import fixture from "./fixtures/tbAmp.json";

// the amplifier classes and three generated benches are the real output of the server (aicdo.sim.testbench)
const kinds = fixture["_kinds"] as unknown as TbKind[];
const amp = kinds[0] as TbKind;
const buffer = kinds[1] as TbKind;
const testbenches: Testbenches = { kinds, roles: fixture["_roles"] as string[] };
const bench = (key: "diff_single" | "diff_diff" | "single_single"): TbResult => {
  const f = fixture[key] as unknown as TbResult;
  return { kind: f.kind, request: f.request, warnings: f.warnings, wiring: f.wiring! };
};
const PORTS = ["inp", "inn", "out", "outn", "VDD", "VSS", "vb"];
const guessed = { inp: "input+", inn: "input-", out: "output", outn: "output-", VDD: "supply", VSS: "ground", vb: "bias_v" };

const mocks = vi.hoisted(() => ({ generateTestbench: vi.fn(), guessRoles: vi.fn(), fetchSimPorts: vi.fn() }));
vi.mock("../api/sim", () => ({
  fetchTestbenches: () => Promise.resolve(testbenches), generateTestbench: mocks.generateTestbench, guessRoles: mocks.guessRoles,
  fetchSimPorts: mocks.fetchSimPorts, fetchSimSources: vi.fn(), runLayoutSim: vi.fn(), fetchSimReadiness: vi.fn().mockReturnValue(new Promise(() => undefined)),
}));
vi.mock("../store/settings", () => ({ api: { job: vi.fn(), artifacts: vi.fn().mockResolvedValue([]) }, useSettings: () => ({ token: "" }) }));

import { SimEditor } from "../components/SimEditor";
import { resetTestbenchKinds } from "../components/SimTestbench";
import { emptySim, type SimForm } from "../lib/sim";
import { activeParams, activeSlots, changeKind, emptyTb, guessConfig, isActive, paramValues, roleLabel, setParam, tbError, usableRoles, withPorts } from "../lib/testbench";
import { buildScene } from "../lib/tbDiagram";

beforeEach(() => {
  resetTestbenchKinds();
  localStorage.clear();
  mocks.guessRoles.mockResolvedValue(guessed);
  mocks.fetchSimPorts.mockResolvedValue({ subckts: ["amp"], top: "amp", ports: PORTS });
  mocks.generateTestbench.mockImplementation((body: TbBody) => {
    const p = body.params;
    return Promise.resolve(bench(p["input"] === "single-ended" ? "single_single" : p["output"] === "differential" ? "diff_diff" : "diff_single"));
  });
});

describe("amplifier configuration (pure)", () => {
  it("shows the roles, parameters and slots the configuration needs", () => {
    const se = { input: "single-ended", output: "single-ended", feedback: "servo", load: "C", cmrr: "no", psrr: "no" };
    const diff = { ...se, input: "differential", output: "differential" };
    expect(usableRoles(amp, testbenches.roles, se)).not.toContain("input-");
    expect(usableRoles(amp, testbenches.roles, se)).not.toContain("output-");
    expect(usableRoles(amp, testbenches.roles, diff)).toEqual(expect.arrayContaining(["input+", "input-", "output", "output-", "supply", "none"]));
    expect(usableRoles(amp, testbenches.roles, diff)).not.toContain("input");
    expect(activeSlots(amp, se).map((s) => s.id)).toEqual(expect.arrayContaining(["in_se", "out_p"]));
    expect(activeSlots(amp, diff).map((s) => s.id)).toEqual(expect.arrayContaining(["in_p", "in_n", "out_n"]));
    // the load picks which of cload / rload apply
    expect(activeParams(amp, se).map((p) => p.name)).toEqual(expect.arrayContaining(["cload"]));
    expect(activeParams(amp, se).map((p) => p.name)).not.toContain("rload");
    expect(activeParams(amp, { ...se, load: "R and C" }).map((p) => p.name)).toEqual(expect.arrayContaining(["cload", "rload"]));
    expect(isActive({ feedback: ["buffer"] }, se)).toBe(false);
  });

  it("moves the roles along when the input or output configuration changes", () => {
    let s = withPorts(changeKind(emptyTb, amp), PORTS, guessed, amp);
    expect(s.params).toMatchObject({ input: "differential", output: "differential" });
    s = setParam(s, "output", "single-ended");
    expect(s.roles["outn"]).toBe("none");
    s = setParam(s, "input", "single-ended");
    expect(s.roles).toMatchObject({ inp: "input", inn: "none" });
    s = setParam(s, "input", "differential");
    expect(s.roles["inp"]).toBe("input+");
    // the second leg is still to be assigned
    expect(tbError(amp, s)).toMatch(/input -/);
  });

  it("guesses single-ended or differential from the roles", () => {
    expect(guessConfig(amp, { a: "input+", b: "input-", o: "output" })).toEqual({ input: "differential", output: "single-ended" });
    expect(guessConfig(amp, { a: "input", o: "output", on: "output-" })).toEqual({ input: "single-ended", output: "differential" });
    expect(paramValues(amp, emptyTb)).toMatchObject({ input: "differential", output: "single-ended", feedback: "servo" });
    // the closed-loop class fixes its feedback; a value set for a fixed parameter is ignored, an empty value is the default
    expect(paramValues(buffer, { ...emptyTb, params: { feedback: "servo", load: "" } })).toMatchObject({ feedback: "buffer", load: "C" });
    expect(roleLabel("output", { output: "differential" })).toBe("Output +");
    expect(roleLabel("output", { output: "single-ended" })).toBe("Output");
  });

  it("lays the generated bench out as a diagram", () => {
    const scene = buildScene(bench("diff_single").wiring!, "ota_5t");
    expect(scene.pins.map((p) => p.port).sort()).toEqual(["VDD", "VSS", "inn", "inp", "out", "vb"].sort());
    expect(scene.chips.some((c) => c.text.includes("ac +1 V"))).toBe(true);
    // the DC servo joins the output and the negative input
    expect(scene.chips.some((c) => c.text.startsWith("L 1T"))).toBe(true);
    for (const c of scene.chips) expect(c.x).toBeGreaterThanOrEqual(0);
    const diff = buildScene(bench("diff_diff").wiring!, "diff_pair");
    expect(diff.probes.join(" ")).toContain("tb_od = v(outp) - v(outn)");
  });
});

function Harness() {
  const [form, setForm] = useState<SimForm>(emptySim);
  return (
    <>
      <SimEditor value={form} onChange={setForm} design="d" version="v1" hasLayout={false} nodes={[]} backendTestbench={false} />
      <pre data-testid="form">{JSON.stringify({ params: form.tb.params, roles: form.tb.roles })}</pre>
    </>
  );
}
const formState = () => JSON.parse(screen.getByTestId("form").textContent ?? "{}") as { params: Record<string, string>; roles: Record<string, string> };
const roleOptions = (port: string) => within(screen.getByLabelText(`role of ${port}`)).getAllByRole("option").map((o) => o.textContent);

describe("amplifier testbench builder", () => {
  it("switching the configuration changes the role table and the wiring view", async () => {
    render(<Harness />);
    await userEvent.click(await screen.findByRole("radio", { name: /testbench class Amplifier, open loop/ }));
    await screen.findByRole("table", { name: "port roles" });
    await userEvent.type(await screen.findByLabelText("bias value of vb"), "0.6");
    // differential in and out (guessed from inp/inn and out/outn): both legs of both sides, with the differential measures
    await waitFor(() => expect(formState().params).toMatchObject({ input: "differential", output: "differential" }));
    const wiring = await screen.findByTestId("tb-wiring");
    await waitFor(() => expect(within(wiring).getByRole("table", { name: "measures" })).toHaveTextContent("Output common mode"));
    expect(wiring.querySelector('[data-pin="outn"]')).not.toBeNull();
    expect(roleOptions("out")).toContain("Output +");
    expect(roleOptions("inp")).toEqual(expect.arrayContaining(["Input +", "Input -"]));
    expect(screen.getByLabelText("Measure CMRR")).toBeInTheDocument();

    // single-ended output: the negative output role and its pin go away, and so does the common-mode measure
    await userEvent.selectOptions(screen.getByLabelText("Output"), "single-ended");
    await waitFor(() => expect(formState().roles["outn"]).toBe("none"));
    await waitFor(() => expect(within(screen.getByTestId("tb-wiring")).getByRole("table", { name: "measures" })).not.toHaveTextContent("Output common mode"));
    expect(screen.getByTestId("tb-wiring").querySelector('[data-pin="outn"]')).toBeNull();
    expect(roleOptions("out")).not.toContain("Output -");
    expect(roleOptions("outn")).toEqual(expect.arrayContaining(["Not connected"]));
    expect(roleOptions("outn")).not.toContain("Output -");

    // single-ended input: one input role, the other leg is dropped, the bench drives it through a coupling capacitor
    await userEvent.selectOptions(screen.getByLabelText("Input"), "single-ended");
    await waitFor(() => expect(formState().roles).toMatchObject({ inp: "input", inn: "none" }));
    expect(roleOptions("inp")).toContain("Input");
    expect(roleOptions("inp")).not.toContain("Input +");
    await waitFor(() => expect(mocks.generateTestbench.mock.calls.at(-1)![0].params).toMatchObject({ input: "single-ended", output: "single-ended" }));
    expect(within(screen.getByTestId("tb-wiring")).getAllByRole("img", { name: "testbench wiring" })).toHaveLength(1);
  });

  it("the closed-loop class has no feedback choice and reports the buffer's metrics", async () => {
    render(<Harness />);
    await userEvent.click(await screen.findByRole("radio", { name: /testbench class Amplifier, closed loop/ }));
    await userEvent.type(await screen.findByLabelText("bias value of vb"), "0.6");
    expect(screen.queryByLabelText("AC operating point")).toBeNull();
    expect(screen.queryByLabelText("Measure CMRR")).toBeNull();
    expect(screen.getByLabelText("Measure PSRR")).toBeInTheDocument();
    const metrics = screen.getByRole("region", { name: "metrics" });
    expect(metrics).toHaveTextContent("Closed-loop -3 dB bandwidth");
    expect(metrics).not.toHaveTextContent("Phase margin");
    await waitFor(() => expect(mocks.generateTestbench.mock.calls.at(-1)![0]).toMatchObject({ kind: "amp_buffer" }));
  });

  it("offers the feedback, load and extra measures, and sends them to the generator", async () => {
    render(<Harness />);
    await userEvent.click(await screen.findByRole("radio", { name: /testbench class Amplifier, open loop/ }));
    await userEvent.type(await screen.findByLabelText("bias value of vb"), "0.6");
    const fb = await screen.findByLabelText("AC operating point");
    expect(within(fb).getAllByRole("option").map((o) => o.textContent)).toEqual(["Open loop with DC servo", "None (open loop, as is)"]);
    expect(screen.queryByLabelText("Load resistance")).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("Load"), "R and C");
    expect(await screen.findByLabelText("Load resistance")).toHaveAttribute("placeholder", "100k");
    await userEvent.click(screen.getByLabelText("Measure PSRR"));
    await userEvent.selectOptions(fb, "none");
    await waitFor(() => expect(mocks.generateTestbench.mock.calls.at(-1)![0].params).toMatchObject({ feedback: "none", load: "R and C", psrr: "yes" }));
  });
});
