import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { NetlistState } from "../api/types";

const state: NetlistState = {
  text: "R1 a b 10k\nBAD LINE\n",
  diagnostics: [{ line: 2, col: 1, severity: "error", message: "unknown element BAD" }],
  devices: [{ name: "R1", kind: "R", scope: "", terminals: ["a", "b"], model: null, params: { value: 10000 }, line: 1 }],
};

const mocks = vi.hoisted(() => ({
  netlist: vi.fn(),
  putNetlist: vi.fn(),
  patchDevice: vi.fn(),
}));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));

import { AllPanel, DevicesPanel, NetlistTextPanel, SchematicPanel, useNetlistModel } from "../components/NetlistEditor";

/** The three panels over one model, as the workspace mounts them. */
function Harness({ editable = true, show = ["text", "devices", "schematic"], revision }: { editable?: boolean; show?: string[]; revision?: string }) {
  const model = useNetlistModel("d1", { editable, revision });
  return (
    <>
      {show.includes("text") && <NetlistTextPanel model={model} />}
      {show.includes("devices") && <DevicesPanel model={model} />}
      {show.includes("schematic") && <SchematicPanel model={model} />}
    </>
  );
}

afterEach(() => window.localStorage.clear());

beforeEach(() => {
  mocks.netlist.mockReset().mockResolvedValue(state);
  mocks.putNetlist.mockReset().mockImplementation(async (_n: string, text: string) => ({ ...state, text }));
  mocks.patchDevice.mockReset().mockResolvedValue({ ...state, text: "R1 a b 22k\nBAD LINE\n" });
});

describe("NetlistEditor", () => {
  it("refreshes a mounted schematic when a template run replaces the netlist", async () => {
    const { rerender } = render(<Harness editable={false} revision="first" />);
    expect(await screen.findByLabelText("model R1")).toBeInTheDocument();
    mocks.netlist.mockResolvedValue({
      ...state, text: "C1 a b 1p\n", diagnostics: [],
      devices: [{ ...state.devices[0], name: "C1", kind: "C", params: { value: 1e-12 } }],
    });
    rerender(<Harness editable={false} revision="second" />);
    expect(await screen.findByLabelText("model C1")).toBeInTheDocument();
    await waitFor(() => expect(document.querySelector('[data-dev="C1"]')).toBeInTheDocument());
    expect(document.querySelector('[data-dev="R1"]')).toBeNull();
    expect(screen.getByLabelText("SPICE netlist")).toHaveValue("C1 a b 1p\n");
    expect(screen.queryByLabelText("model R1")).not.toBeInTheDocument();
  });

  it("renders the text, diagnostics and the gutter marker", async () => {
    render(<Harness />);
    const area = await screen.findByLabelText("SPICE netlist");
    expect((area as HTMLTextAreaElement).value).toBe(state.text);
    const list = screen.getByRole("list", { name: "diagnostics" });
    expect(list).toHaveTextContent("line 2:1");
    expect(list).toHaveTextContent("unknown element BAD");
    expect(document.querySelector('[title="unknown element BAD"]')).not.toBeNull();
    expect(screen.getByLabelText("model R1")).toBeInTheDocument();
  });

  it("shows the uploaded file's name in the panel and keeps it after an edit", async () => {
    mocks.netlist.mockResolvedValue({ ...state, name: "amp.cir" });
    mocks.putNetlist.mockImplementation(async (_n: string, text: string) => ({ ...state, text, name: "amp.cir" }));
    render(<Harness />);
    expect(await screen.findByTestId("netlist-file")).toHaveTextContent("amp.cir");
    fireEvent.change(screen.getByLabelText("SPICE netlist"), { target: { value: "R1 a b 1k\n" } });
    await waitFor(() => expect(mocks.putNetlist).toHaveBeenCalled(), { timeout: 2000 });
    await waitFor(() => expect(screen.getByTestId("netlist-file")).toHaveTextContent("amp.cir"));
    expect(screen.getByTestId("netlist-file")).not.toHaveTextContent("netlist.sp");
  });

  it("autosaves edits after the debounce", async () => {
    render(<Harness />);
    const area = await screen.findByLabelText("SPICE netlist");
    fireEvent.change(area, { target: { value: "R1 a b 1k\n" } });
    expect(mocks.putNetlist).not.toHaveBeenCalled();
    await waitFor(() => expect(mocks.putNetlist).toHaveBeenCalledWith("d1", "R1 a b 1k\n"), { timeout: 2000 });
    // the typed text is never overwritten by the response
    expect((area as HTMLTextAreaElement).value).toBe("R1 a b 1k\n");
  });

  it("a device table edit calls PATCH and refreshes the text", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const cell = await screen.findByLabelText("value R1");
    await user.clear(cell);
    await user.type(cell, "22k");
    await user.tab();
    await waitFor(() => expect(mocks.patchDevice).toHaveBeenCalledWith("d1", "R1", { params: { value: "22k" } }, undefined));
    await waitFor(() => expect((screen.getByLabelText("SPICE netlist") as HTMLTextAreaElement).value).toContain("22k"));
  });

  it("clearing a param cell removes it", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const cell = await screen.findByLabelText("value R1");
    await user.clear(cell);
    await user.tab();
    await waitFor(() => expect(mocks.patchDevice).toHaveBeenCalledWith("d1", "R1", { params: { value: null } }, undefined));
  });

  it("selects the table row when a schematic device is clicked", async () => {
    render(<Harness />);
    await screen.findByLabelText("SPICE netlist");
    await waitFor(() => expect(document.querySelector('[data-dev="R1"]')).not.toBeNull(), { timeout: 2000 });
    expect(document.querySelector('tr[data-selected="true"]')).toBeNull();
    fireEvent.click(document.querySelector('[data-dev="R1"]')!);
    expect(screen.getByLabelText("name R1").closest("tr")).toHaveAttribute("data-selected", "true");
  });

  it("is read-only on pages that do not edit the netlist", async () => {
    const user = userEvent.setup();
    render(<Harness editable={false} />);
    const area = await screen.findByLabelText("SPICE netlist");
    expect(area).toHaveAttribute("readonly");
    fireEvent.change(area, { target: { value: "R1 a b 1k\n" } });
    expect(mocks.putNetlist).not.toHaveBeenCalled();
    const cell = screen.getByLabelText("value R1");
    expect(cell).toHaveAttribute("readonly");
    await user.click(cell);
    await user.tab();
    expect(mocks.patchDevice).not.toHaveBeenCalled();
  });

  it("redraws from unsaved edits", async () => {
    render(<Harness show={["text", "schematic"]} />);
    const area = await screen.findByLabelText("SPICE netlist");
    await waitFor(() => expect(document.querySelectorAll("[data-dev]")).toHaveLength(2), { timeout: 2000 });
    fireEvent.change(area, { target: { value: "R1 a b 1k\nC1 b 0 1p\nR2 a 0 1\n" } });
    await waitFor(() => expect(document.querySelectorAll("[data-dev]")).toHaveLength(3), { timeout: 2000 });
  });
});

function AllHarness({ editable = true }: { editable?: boolean }) {
  const model = useNetlistModel("d1", { editable });
  return <AllPanel model={model} />;
}

describe("AllPanel", () => {
  it("shows the netlist text, the device table and the schematic together", async () => {
    render(<AllHarness />);
    const area = await screen.findByLabelText("SPICE netlist");
    expect((area as HTMLTextAreaElement).value).toBe(state.text);
    expect(screen.getByLabelText("model R1")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "schematic" })).toBeInTheDocument();
    const panel = screen.getByTestId("all-panel");
    expect(panel).toHaveAttribute("data-layout", "wide"); // jsdom has no width: the wide arrangement
    expect(panel.querySelectorAll('[role="separator"]')).toHaveLength(2); // text | schematic, text / devices
  });

  it("edits like the Netlist tab: typing autosaves, a table edit patches the device", async () => {
    const user = userEvent.setup();
    render(<AllHarness />);
    const area = await screen.findByLabelText("SPICE netlist");
    fireEvent.change(area, { target: { value: "R1 a b 1k\n" } });
    await waitFor(() => expect(mocks.putNetlist).toHaveBeenCalledWith("d1", "R1 a b 1k\n"), { timeout: 2000 });
    const cell = await screen.findByLabelText("value R1");
    await user.clear(cell);
    await user.type(cell, "22k");
    await user.tab();
    await waitFor(() => expect(mocks.patchDevice).toHaveBeenCalled());
  });

  it("is read-only where the stage only reads the netlist", async () => {
    render(<AllHarness editable={false} />);
    const area = await screen.findByLabelText("SPICE netlist");
    expect(area).toHaveAttribute("readonly");
  });

  it("resizes with its splitters at any ratio: tracks come from --p and --r, clamped, and keyboard-driven", async () => {
    window.localStorage.clear();
    render(<AllHarness />);
    await screen.findByLabelText("SPICE netlist");
    const panel = screen.getByTestId("all-panel");
    const bar = screen.getByRole("separator", { name: "resize text and schematic" });
    expect(panel.style.getPropertyValue("--p")).toBe("0.45");
    fireEvent.keyDown(bar, { key: "End" });
    expect(Number(panel.style.getPropertyValue("--p"))).toBeLessThanOrEqual(0.9);
    expect(Number(panel.style.getPropertyValue("--p"))).toBeGreaterThan(0.8);
    fireEvent.keyDown(bar, { key: "Home" });
    expect(Number(panel.style.getPropertyValue("--p"))).toBeGreaterThanOrEqual(0.1);
    expect(Number(panel.style.getPropertyValue("--p"))).toBeLessThan(0.2);
    expect(window.localStorage.getItem("aicdo.all.cols")).not.toBeNull();
    const rows = screen.getByRole("separator", { name: "resize netlist and devices" });
    fireEvent.keyDown(rows, { key: "ArrowDown" });
    expect(Number(panel.style.getPropertyValue("--r"))).toBeCloseTo(0.63);
  });
});
