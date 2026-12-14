import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Design, NetlistTemplateDetail, NetlistTemplateInfo } from "../api/types";
import {
  describePortRoles, designAbstracts, groupNetlistTemplates, splitDesignName, splittableSubckts, unsupportedPdkNote,
} from "../lib/netlistTemplates";

const mocks = vi.hoisted(() => ({
  netlistTemplates: vi.fn(), netlistTemplate: vi.fn(), netlistFromTemplate: vi.fn(), splitSubckt: vi.fn(),
}));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));

import { NetlistTemplatePicker, SubcircuitSplit } from "../components/NetlistTemplates";

const mk = (over: Partial<Design> = {}): Design => ({
  name: "top", pdk: "ihp-sg13g2", top: "inv_chain", netlist: null, layout: null, stages: {}, created_at: "", updated_at: "", ...over,
});
const info = (id: string, over: Partial<NetlistTemplateInfo> = {}): NetlistTemplateInfo => ({
  id, name: id.toUpperCase(), description: `about ${id}`, category: "amplifier", top: id, ports: [{ name: "in", role: "input" }, { name: "VSS", role: "ground" }],
  pdks: ["ihp-sg13g2", "sky130A"], testbench: "amp_ac", testbench_roles: {}, testbench_bias: {}, testbench_params: {}, uses: [], supported: true, ...over,
});
const INV = info("inverter", { category: "logic", name: "Inverter", testbench: "inv_vtc" });
const OTA = info("ota_5t", { name: "5T OTA" });
const CHAIN = info("inv_chain", { category: "hierarchical", name: "Inverter chain", uses: ["inverter"] });
const ASAP = info("only_asap", { name: "Asap only", pdks: ["asap7"], supported: false });
const LIST = [OTA, CHAIN, INV, ASAP];

const detail = (t: NetlistTemplateInfo, text: string | null = `.subckt ${t.top} in VSS\n.ends\n`): NetlistTemplateDetail => ({
  ...t, pdk: "ihp-sg13g2", text, subckts: [t.top], vdd: 1.2, message: text === null ? "template supports asap7" : null,
});

beforeEach(() => {
  mocks.netlistTemplates.mockReset().mockResolvedValue(LIST);
  mocks.netlistTemplate.mockReset().mockImplementation(async (id: string) => detail(LIST.find((t) => t.id === id) ?? INV, id === "only_asap" ? null : undefined));
  mocks.netlistFromTemplate.mockReset().mockResolvedValue({ text: "", diagnostics: [], devices: [] });
  mocks.splitSubckt.mockReset();
});

describe("netlist template helpers", () => {
  it("groups by category in the display order", () => {
    expect(groupNetlistTemplates(LIST).map((g) => [g.label, g.templates.map((t) => t.id)])).toEqual([
      ["Digital and logic", ["inverter"]], ["Amplifiers", ["ota_5t", "only_asap"]], ["Hierarchical (with subcircuits)", ["inv_chain"]],
    ]);
    expect(groupNetlistTemplates([info("x", { category: "zeta" }), info("y", { category: "alpha" })]).map((g) => g.label)).toEqual(["Alpha", "Zeta"]);
  });
  it("describes ports by role and warns about an unsupported PDK", () => {
    expect(describePortRoles([{ name: "a", role: "input" }, { name: "b", role: "input" }, { name: "o", role: "output" }])).toBe("a, b (input) · o (output)");
    expect(unsupportedPdkNote(ASAP, "ihp-sg13g2")).toMatch(/does not support the PDK ihp-sg13g2 \(it supports asap7\)/);
    expect(unsupportedPdkNote(OTA, "ihp-sg13g2")).toBeNull();
    expect(unsupportedPdkNote(ASAP, null)).toBeNull();
  });
  it("lists the subcircuits that can be split off", () => {
    expect(splittableSubckts(["inv", "nand2", "ring"], "RING")).toEqual(["inv", "nand2"]);
    expect(splitDesignName("top", "inv")).toBe("top_inv");
    expect(designAbstracts(mk({ abstracts: [{ cell: "inv", from_design: "top_inv" }, { cell: "x", gds_path: "/x.gds" }] }))).toEqual([{ cell: "inv", from: "top_inv" }]);
  });
});

describe("NetlistTemplatePicker", () => {
  it("lists the templates by category with their descriptions for the design's PDK", async () => {
    render(<NetlistTemplatePicker design={mk()} onApplied={vi.fn()} />);
    const logic = await screen.findByRole("group", { name: "Digital and logic" });
    expect(within(logic).getByText("about inverter")).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Amplifiers" })).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Hierarchical (with subcircuits)" })).toBeInTheDocument();
    expect(mocks.netlistTemplates).toHaveBeenCalledWith("ihp-sg13g2");
  });

  it("previews the netlist and the ports of the picked template, and uses it", async () => {
    const onApplied = vi.fn();
    const user = userEvent.setup();
    render(<NetlistTemplatePicker design={mk()} onApplied={onApplied} />);
    await user.click(await screen.findByRole("button", { name: /5T OTA/ }));
    expect(await screen.findByLabelText("netlist preview")).toHaveTextContent(".subckt ota_5t in VSS");
    expect(screen.getByText("in (input) · VSS (ground)")).toBeInTheDocument();
    expect(mocks.netlistTemplate).toHaveBeenCalledWith("ota_5t", "ihp-sg13g2");
    await user.click(screen.getByRole("button", { name: "Use this template" }));
    await waitFor(() => expect(mocks.netlistFromTemplate).toHaveBeenCalledWith("top", "ota_5t", "ihp-sg13g2", undefined));
    expect(onApplied).toHaveBeenCalled();
    expect(await screen.findByRole("status")).toHaveTextContent("The netlist now comes from 5T OTA");
  });

  it("lets the user name the netlist file, defaulting to the template id, and shows a refused name", async () => {
    const user = userEvent.setup();
    render(<NetlistTemplatePicker design={mk()} onApplied={vi.fn()} />);
    await user.click(await screen.findByRole("button", { name: /5T OTA/ }));
    const field = await screen.findByLabelText("netlist file name");
    expect(field).toHaveValue("");
    expect(field).toHaveAttribute("placeholder", "ota_5t.sp");
    await user.type(field, "my amp");
    mocks.netlistFromTemplate.mockRejectedValueOnce(new Error("the file 'my_amp.sp' already exists in design 'top'"));
    await user.click(screen.getByRole("button", { name: "Use this template" }));
    await waitFor(() => expect(mocks.netlistFromTemplate).toHaveBeenCalledWith("top", "ota_5t", "ihp-sg13g2", "my_amp.sp"));
    expect(await screen.findByText(/already exists in design/)).toBeInTheDocument();
    // picking another template resets the name to its default
    await user.click(screen.getByRole("button", { name: /^Inverter(?! chain)/ }));
    expect(screen.getByLabelText("netlist file name")).toHaveValue("");
  });

  it("warns before replacing an existing netlist", async () => {
    const user = userEvent.setup();
    render(<NetlistTemplatePicker design={mk({ netlist: "netlist.sp" })} onApplied={vi.fn()} />);
    await user.click(await screen.findByRole("button", { name: /5T OTA/ }));
    expect(await screen.findByText(/replaces the design's current netlist/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Replace the netlist with this template" })).toBeEnabled();
  });

  it("warns and refuses a template that does not support the design's PDK", async () => {
    const user = userEvent.setup();
    render(<NetlistTemplatePicker design={mk()} onApplied={vi.fn()} />);
    await user.click(await screen.findByRole("button", { name: /Asap only/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/does not support the PDK ihp-sg13g2/);
    expect(screen.getByRole("button", { name: "Use this template" })).toBeDisabled();
    expect(await screen.findByText("template supports asap7")).toBeInTheDocument();
    expect(mocks.netlistFromTemplate).not.toHaveBeenCalled();
  });

  it("explains how a hierarchical template gets its subcircuit as an abstract block", async () => {
    const user = userEvent.setup();
    render(<NetlistTemplatePicker design={mk()} onApplied={vi.fn()} />);
    await user.click(await screen.findByRole("button", { name: /Inverter chain/ }));
    expect(await screen.findByText(/abstract block/)).toBeInTheDocument();
  });

  it("shows an API error", async () => {
    mocks.netlistFromTemplate.mockRejectedValue(new Error("template inverter supports a, not b"));
    const user = userEvent.setup();
    render(<NetlistTemplatePicker design={mk()} onApplied={vi.fn()} />);
    await user.click(await screen.findByRole("button", { name: /5T OTA/ }));
    await user.click(await screen.findByRole("button", { name: "Use this template" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("supports a, not b");
  });
});

describe("SubcircuitSplit", () => {
  it("offers a button per subcircuit other than the top and creates the design", async () => {
    const onChanged = vi.fn();
    mocks.splitSubckt.mockResolvedValue({ design: mk(), sub: mk({ name: "top_inv", top: "inv" }) });
    const user = userEvent.setup();
    render(<SubcircuitSplit design={mk()} subckts={["inv", "inv_chain"]} onChanged={onChanged} />);
    expect(screen.getByText(/abstract block/, { selector: "small" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /inv_chain subcircuit/ })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Make the inv subcircuit a separate design" }));
    await waitFor(() => expect(mocks.splitSubckt).toHaveBeenCalledWith("top", "inv", "top_inv"));
    expect(onChanged).toHaveBeenCalled();
    expect(await screen.findByRole("status")).toHaveTextContent("Created design top_inv");
  });

  it("uses the name typed in", async () => {
    mocks.splitSubckt.mockResolvedValue({ design: mk(), sub: mk({ name: "inv_bag" }) });
    const user = userEvent.setup();
    render(<SubcircuitSplit design={mk()} subckts={["inv", "inv_chain"]} onChanged={vi.fn()} />);
    await user.type(screen.getByLabelText("design name for inv"), "inv_bag");
    await user.click(screen.getByRole("button", { name: /inv subcircuit/ }));
    await waitFor(() => expect(mocks.splitSubckt).toHaveBeenCalledWith("top", "inv", "inv_bag"));
  });

  it("lists existing blocks from designs and renders nothing for a flat netlist", () => {
    const { container, rerender } = render(<SubcircuitSplit design={mk()} subckts={["inv_chain"]} onChanged={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<SubcircuitSplit design={mk({ abstracts: [{ cell: "inv", from_design: "top_inv" }] })} subckts={["inv_chain"]} onChanged={vi.fn()} />);
    expect(screen.getByRole("link", { name: "top_inv" })).toHaveAttribute("href", "#/d/top_inv");
  });
});
