import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Design } from "../api/types";
import { blockToForm, describeBinding, describeScanCell, formToBlock, matchSubckt, netlistSubckts, prefillFromDesign, sourceDesigns, upsertBlock, emptyBlockForm } from "../lib/abstracts";

const mocks = vi.hoisted(() => ({ designs: vi.fn(), setAbstracts: vi.fn(), scanAbstracts: vi.fn(), netlist: vi.fn() }));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));

import { AbstractBlocks } from "../components/AbstractBlocks";

const mk = (name: string, over: Partial<Design> = {}): Design => ({
  name, pdk: "ihp-sg13g2", top: name, netlist: "netlist.sp", layout: null, stages: {}, created_at: "", updated_at: "", ...over,
});
const top = mk("top", {
  abstracts: [{ cell: "inv_a", gds_path: "/x/c.gds", netlist_path: "/x/c.cdl", ports: { IN: "A" }, taps: false, replace: true }],
});
const ota = mk("ota", { layout: { kind: "gds", path: "/r/ota.gds", cell: "ota_core" } });
// the ring instances `inv` (ports in out VDD VSS); the BAG inverter design's top has the same ports in other case and order
const RING = ".subckt inv in out VDD VSS\nM1 out in VSS VSS n w=1u l=1u\n.ends inv\n.subckt buf a b VDD VSS\nXI1 a m VDD VSS inv\nXI2 m b VDD VSS inv\n.ends buf\n.subckt top x y VDD VSS\nXB1 x y VDD VSS buf\nXI3 x y VDD VSS inv\n.ends top\n";
const OTA = ".subckt ota IN OUT vdd vss\n.ends ota\n";
const sess = mk("sess", { layout: { kind: "session", canvas: "c1", backend: "aicl-copilot-studio" } });

beforeEach(() => {
  mocks.designs.mockReset().mockResolvedValue([top, ota, sess]);
  mocks.setAbstracts.mockReset().mockResolvedValue(top);
  mocks.scanAbstracts.mockReset();
  mocks.netlist.mockReset().mockImplementation(async (n: string) => ({ text: n === "ota" ? OTA : RING, diagnostics: [], devices: [] }));
});

describe("abstract blocks lib", () => {
  it("round-trips a block through the form and drops empty fields", () => {
    const b = { cell: "c", gds_path: "/g.gds", ports: { A: "a" }, taps: true };
    expect(formToBlock(blockToForm(b)).block).toEqual(b);
    // from a design the block is keyed by, and bound to, the subcircuit of this netlist it replaces
    expect(formToBlock({ ...emptyBlockForm, subckt: "inv", fromDesign: "ota" }).block).toEqual({ cell: "inv", from_design: "ota", subckt: "inv" });
  });
  it("validates", () => {
    expect(formToBlock(emptyBlockForm).error).toMatch(/subcircuit/);
    expect(formToBlock({ ...emptyBlockForm, source: "files" }).error).toMatch(/cell name/);
    expect(formToBlock({ ...emptyBlockForm, subckt: "c" }).error).toMatch(/design/);
    expect(formToBlock({ ...emptyBlockForm, cell: "c", source: "files" }).error).toMatch(/GDS/);
    const f = { ...emptyBlockForm, subckt: "c", fromDesign: "o", ports: [{ port: "A", pin: "" }] };
    expect(formToBlock(f).error).toMatch(/both/);
    expect(formToBlock({ ...f, ports: [{ port: "A", pin: "a" }, { port: "A", pin: "b" }] }).error).toMatch(/twice/);
    expect(upsertBlock([{ cell: "c", from_design: "o" }], null, { cell: "c", from_design: "p" }).error).toMatch(/twice/);
    expect(upsertBlock([{ cell: "c", from_design: "o" }], 0, { cell: "c", from_design: "p" }).list).toEqual([{ cell: "c", from_design: "p" }]);
  });
  it("finds the subcircuits of a netlist with their instances and matches a block to one", () => {
    const subs = netlistSubckts(RING, "top");
    expect(subs.map((c) => [c.name, c.instances])).toEqual([["inv", 3], ["buf", 1]]);
    // same ports (case-insensitive, any order) beats a name match
    expect(matchSubckt(subs, ["IN", "OUT", "vdd", "vss"], ["inverter", "aicdo_inv_analog_ihp"])).toEqual({ name: "inv", how: "ports" });
    // no port match: by name
    expect(matchSubckt(subs, ["a", "b"], ["my_inv_design"])).toEqual({ name: "inv", how: "name" });
    expect(matchSubckt(subs, ["a", "b"], ["zzz"])).toBeNull();
    expect(describeBinding({ cell: "inv", subckt: "inv", from_design: "ota" }, subs)).toEqual({ text: "replaces subckt inv (3 instances)", ok: true });
    expect(describeBinding({ cell: "x", subckt: "nope", from_design: "ota" }, subs).ok).toBe(false);
  });
  it("offers designs with a gds layout and pre-fills cell and subckt", () => {
    expect(sourceDesigns([top, ota, sess], "top").map((d) => d.name)).toEqual(["ota"]);
    expect(prefillFromDesign(ota)).toEqual({ cell: "ota_core", subckt: "ota" });
    expect(prefillFromDesign(mk("x", { layout: { kind: "gds", path: "/x.gds" } }))).toEqual({ cell: "x", subckt: "" });
    expect(describeScanCell({ cell: "a", has_subckt: null, ports: [] })).toBe("no netlist given");
  });
});

describe("AbstractBlocks", () => {
  it("lists the blocks with source, port map, taps and replace", async () => {
    render(<AbstractBlocks design={top} onSaved={vi.fn()} />);
    const row = screen.getByTestId("abstract-inv_a");
    expect(within(row).getByText("/x/c.gds + /x/c.cdl")).toBeInTheDocument();
    expect(within(row).getByText("IN=A")).toBeInTheDocument();
    expect(within(row).getByText("no taps")).toBeInTheDocument();
    expect(within(row).getByText("yes")).toBeInTheDocument();
    expect(screen.getByText(/backends that take abstract blocks/)).toBeInTheDocument();
    await waitFor(() => expect(mocks.designs).toHaveBeenCalled());
  });

  it("asks which subcircuit of the netlist the block replaces, preselects it by ports and shows the binding", async () => {
    const withBlock = { ...top, abstracts: [{ cell: "inv", subckt: "inv", from_design: "ota" }, { cell: "gone", subckt: "gone", from_design: "ota" }] };
    render(<AbstractBlocks design={withBlock} onSaved={vi.fn()} />);
    expect(await screen.findByText("replaces subckt inv (3 instances)")).toBeInTheDocument();
    expect(screen.getByText(/subckt gone is not in the netlist/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Add block/ }));
    await waitFor(() => expect(within(screen.getByLabelText("source design")).getAllByRole("option")).toHaveLength(2));
    await userEvent.selectOptions(screen.getByLabelText("source design"), "ota");
    const sel = screen.getByLabelText("replaces subckt");
    await waitFor(() => expect(sel).toHaveValue("inv")); // same ports as ota: in out VDD VSS
    expect(screen.getByTestId("subckt-match")).toHaveTextContent("same ports");
    expect(within(sel).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "select the subcircuit of this netlist", "inv (3 instances; in out VDD VSS)", "buf (1 instance; a b VDD VSS)",
    ]);
    // another subcircuit has other ports: Apply refuses and says which
    await userEvent.selectOptions(sel, "buf");
    expect(screen.getByRole("alert")).toHaveTextContent(/Ports differ/);
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(mocks.setAbstracts).not.toHaveBeenCalled();
  });

  it("saves a block from another design bound to the chosen subcircuit", async () => {
    const onSaved = vi.fn();
    render(<AbstractBlocks design={top} onSaved={onSaved} />);
    await userEvent.click(screen.getByRole("button", { name: /Add block/ }));
    const sel = screen.getByLabelText("source design");
    await waitFor(() => expect(within(sel).getAllByRole("option").map((o) => o.textContent)).toEqual(["select a design with a GDS layout", "ota (top ota)"]));
    await userEvent.selectOptions(sel, "ota");
    await waitFor(() => expect(screen.getByLabelText("replaces subckt")).toHaveValue("inv"));
    await userEvent.selectOptions(screen.getByLabelText("taps"), "yes");
    await userEvent.type(screen.getByLabelText("editor design name"), "ota_abs");
    await userEvent.click(screen.getByLabelText("replace"));
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    await waitFor(() => expect(mocks.setAbstracts).toHaveBeenCalledTimes(1));
    expect(mocks.setAbstracts).toHaveBeenCalledWith("top", [
      top.abstracts![0],
      { cell: "inv", from_design: "ota", subckt: "inv", taps: true, replace: true, design: "ota_abs" },
    ]);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
  });

  it("scans a GDS and shows matching subcircuits; Use fills the cell", async () => {
    mocks.scanAbstracts.mockResolvedValue({
      cells: [{ cell: "inv_a", has_subckt: true, ports: ["Y", "A"] }, { cell: "other", has_subckt: false, ports: [] }],
      subckts: ["inv_a"], messages: ["2 top cell(s) in c.gds", "warning: no matching .subckt for 1 cell(s): other"], job: "j1",
    });
    render(<AbstractBlocks design={mk("top")} onSaved={vi.fn()} />);
    await userEvent.click(screen.getByRole("button", { name: /Add block/ }));
    await userEvent.click(screen.getByLabelText("From GDS + netlist files"));
    expect(screen.getByRole("button", { name: /Scan/ })).toBeDisabled();
    await userEvent.type(screen.getByLabelText("gds path"), "/x/c.gds");
    await userEvent.type(screen.getByLabelText("netlist path"), "/x/c.cdl");
    await userEvent.click(screen.getByRole("button", { name: /Scan/ }));
    expect(mocks.scanAbstracts).toHaveBeenCalledWith("top", { gds_path: "/x/c.gds", netlist_path: "/x/c.cdl" });
    const scan = await screen.findByTestId("abstract-scan");
    expect(within(scan).getByText(/2 top cell\(s\), 1 with a matching/)).toBeInTheDocument();
    expect(within(screen.getByTestId("scan-inv_a")).getByText(".subckt Y A")).toBeInTheDocument();
    expect(within(screen.getByTestId("scan-other")).getByText("no matching .subckt")).toBeInTheDocument();
    expect(within(scan).getByText(/warning: no matching/)).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText("use inv_a"));
    expect(screen.getByLabelText("cell")).toHaveValue("inv_a");
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    await waitFor(() => expect(mocks.setAbstracts).toHaveBeenCalledWith("top", [{ cell: "inv_a", gds_path: "/x/c.gds", netlist_path: "/x/c.cdl" }]));
  });

  it("shows a scan error, validation errors, and removes a block", async () => {
    mocks.scanAbstracts.mockRejectedValue(new Error("AICL is not reachable"));
    render(<AbstractBlocks design={top} onSaved={vi.fn()} />);
    await userEvent.click(screen.getByRole("button", { name: /Add block/ }));
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Pick the subcircuit");
    await userEvent.click(screen.getByLabelText("From GDS + netlist files"));
    await userEvent.type(screen.getByLabelText("gds path"), "/x.gds");
    await userEvent.click(screen.getByRole("button", { name: /Scan/ }));
    expect(await screen.findByText("AICL is not reachable")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await userEvent.click(screen.getByLabelText("remove inv_a"));
    await waitFor(() => expect(mocks.setAbstracts).toHaveBeenCalledWith("top", []));
  });

  it("keeps the blocks across a remount: an added block is on the design, not in component state", async () => {
    let saved = top.abstracts!;
    mocks.setAbstracts.mockImplementation(async (_n: string, list: typeof saved) => { saved = list; return { ...top, abstracts: list }; });
    const first = render(<AbstractBlocks design={top} onSaved={vi.fn()} />);
    await userEvent.click(screen.getByRole("button", { name: /Add block/ }));
    await userEvent.click(screen.getByLabelText("From GDS + netlist files"));
    await userEvent.type(screen.getByLabelText("cell"), "inv");
    await userEvent.type(screen.getByLabelText("gds path"), "/x/inv.gds");
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    await waitFor(() => expect(saved.map((b) => b.cell)).toEqual(["inv_a", "inv"]));
    first.unmount(); // cycling the flow rail remounts the page; the design is reloaded from the server
    render(<AbstractBlocks design={{ ...top, abstracts: saved }} onSaved={vi.fn()} />);
    expect(screen.getByTestId("abstract-inv")).toBeInTheDocument();
    expect(screen.getByTestId("abstract-inv_a")).toBeInTheDocument();
  });
});
