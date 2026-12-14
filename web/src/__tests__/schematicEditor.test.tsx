import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { NetlistState, PdkDevice } from "../api/types";

const OTA = `* 5-transistor OTA, IHP SG13G2
.subckt ota5t inp inn out vb vdd vss
XM1 n1 inp tail vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1
XM2 out inn tail vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1
XM3 n1 n1 vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1
XM4 out n1 vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1
XM5 tail vb vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1
.ends ota5t
`;

const state: NetlistState = { text: OTA, diagnostics: [], devices: [], detected_pdk: "ihp-sg13g2" };
const IHP: PdkDevice[] = [
  { kind: "nmos", model: "sg13_lv_nmos", letter: "X", pins: ["D", "G", "S", "B"], params: { w: "1u", l: "0.13u", ng: "1", m: "1" }, label: "LV NMOS" },
  { kind: "pmos", model: "sg13_lv_pmos", letter: "X", pins: ["D", "G", "S", "B"], params: { w: "1u", l: "0.13u", ng: "1", m: "1" }, label: "LV PMOS" },
  { kind: "res", model: "rppd", letter: "X", pins: ["1", "2", "B"], params: { w: "0.5u", l: "2u" }, label: "poly resistor" },
  { kind: "cap", model: "cap_cmim", letter: "X", pins: ["1", "2"], params: { w: "5u", l: "5u" }, label: "MIM capacitor" },
];

const mocks = vi.hoisted(() => ({
  netlist: vi.fn(),
  putNetlist: vi.fn(),
  patchDevice: vi.fn(),
  designData: vi.fn(),
  putDesignData: vi.fn(),
  pdkDevices: vi.fn(),
}));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));

import { DevicesPanel, NetlistTextPanel, SchematicPanel, useNetlistModel } from "../components/NetlistEditor";

function Harness() {
  const model = useNetlistModel("d1", { editable: true });
  return (
    <>
      <NetlistTextPanel model={model} />
      <DevicesPanel model={model} />
      <SchematicPanel model={model} top="ota5t" />
    </>
  );
}

const area = () => screen.getByLabelText("SPICE netlist") as HTMLTextAreaElement;
const line = (n: number) => area().value.split("\n")[n];
/** Screen coordinates of a world point, from the drawing's transform (jsdom has no SVG geometry). */
function toScreen(x: number, y: number): { clientX: number; clientY: number } {
  const t = (document.querySelector("[data-content]") as SVGGElement).getAttribute("transform")!;
  const m = /translate\(([-\d.e]+),([-\d.e]+)\) scale\(([-\d.e]+)\)/.exec(t)!;
  const tx = Number(m[1]), ty = Number(m[2]), k = Number(m[3]);
  return { clientX: x * k + tx, clientY: y * k + ty };
}
const svg = () => screen.getByRole("img", { name: "schematic" });
const pinAt = (dev: string, term: string) => {
  const el = document.querySelector(`[data-pin-dev="${dev}"]`);
  void el;
  const pins = [...document.querySelectorAll<SVGCircleElement>(`[data-pin][data-pin-dev="${dev}"]`)];
  // the term is not on the handle: find it through the device's title order (D, G, S, B for a MOS)
  const order = ["D", "G", "S", "B"];
  const c = pins[order.indexOf(term)]!;
  return { x: Number(c.getAttribute("cx")), y: Number(c.getAttribute("cy")) };
};
const press = (x: number, y: number, extra: Record<string, unknown> = {}) => fireEvent.pointerDown(svg(), { button: 0, pointerId: 1, ...toScreen(x, y), ...extra });
const moveTo = (x: number, y: number, extra: Record<string, unknown> = {}) => fireEvent.pointerMove(svg(), { pointerId: 1, ...toScreen(x, y), ...extra });
const release = (x: number, y: number, extra: Record<string, unknown> = {}) => fireEvent.pointerUp(svg(), { button: 0, pointerId: 1, ...toScreen(x, y), ...extra });

async function openEditor(rendered = false) {
  const user = userEvent.setup();
  if (!rendered) render(<Harness />);
  await screen.findByLabelText("SPICE netlist");
  await waitFor(() => expect(document.querySelectorAll("[data-dev]")).toHaveLength(5));
  await user.click(screen.getByLabelText("edit mode"));
  await screen.findByTestId("schematic-inspector");
  await waitFor(() => expect(screen.getByLabelText("add pmos")).toBeInTheDocument());
  return user;
}

beforeEach(() => {
  mocks.netlist.mockReset().mockResolvedValue(state);
  mocks.putNetlist.mockReset().mockImplementation(async (_n: string, text: string) => ({ ...state, text }));
  mocks.patchDevice.mockReset();
  mocks.designData.mockReset().mockRejectedValue(new Error("404"));
  mocks.putDesignData.mockReset().mockImplementation(async (_n: string, _k: string, v: unknown) => v);
  mocks.pdkDevices.mockReset().mockResolvedValue(IHP);
});
afterEach(() => window.localStorage.clear());

describe("schematic edit mode", () => {
  it("is off by default, shows the inspector and pin handles when on, and asks the PDK for its devices", async () => {
    render(<Harness />);
    await screen.findByLabelText("SPICE netlist");
    expect(screen.queryByTestId("schematic-inspector")).toBeNull();
    expect(document.querySelector("[data-pin]")).toBeNull();
    await openEditor(true);
    expect(mocks.pdkDevices).toHaveBeenCalledWith("ihp-sg13g2");
    expect(document.querySelectorAll("[data-pin]").length).toBeGreaterThan(10);
    expect(screen.getByText(/ihp-sg13g2/)).toBeInTheDocument();
  });

  it("changes a device parameter from the inspector; the text and the undo history follow", async () => {
    const user = await openEditor();
    const m5 = document.querySelector('[data-dev="XM5"]')!;
    const body = m5.querySelector("rect")!;
    const bx = Number(body.getAttribute("x")) + 20, by = Number(body.getAttribute("y")) + 20;
    press(bx, by); release(bx, by);
    await screen.findByTestId("inspector-device");
    expect((screen.getByLabelText("device name") as HTMLInputElement).value).toBe("XM5");
    const w = screen.getByLabelText("param w") as HTMLInputElement;
    expect(w.value).toBe("8u");
    await user.clear(w);
    await user.type(w, "12u{Enter}");
    await waitFor(() => expect(line(6)).toBe("XM5 tail vb vss vss sg13_lv_nmos w=12u l=1u ng=4 m=1"));
    expect(line(2)).toBe("XM1 n1 inp tail vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1");
    expect(m5.querySelector("title")!.textContent).toContain("w=12u");
    await waitFor(() => expect(mocks.putNetlist).toHaveBeenCalled(), { timeout: 2000 });
    expect(mocks.putNetlist.mock.lastCall![1]).toContain("w=12u");
    // undo from the toolbar, redo with the keyboard
    await user.click(screen.getByLabelText("undo"));
    expect(line(6)).toBe("XM5 tail vb vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1");
    expect((screen.getByLabelText("redo") as HTMLButtonElement).disabled).toBe(false);
    fireEvent.keyDown(screen.getByTestId("schematic-canvas"), { key: "z", ctrlKey: true, shiftKey: true });
    expect(line(6)).toContain("w=12u");
    // and the text area shares the history
    fireEvent.keyDown(area(), { key: "z", ctrlKey: true });
    expect(line(6)).toContain("w=8u");
  });

  it("adds a PMOS from the palette unconnected, placed by hand", async () => {
    const user = await openEditor();
    await user.click(screen.getByLabelText("add pmos"));
    await waitFor(() => expect(line(7)).toBe("XM6 __nc_XM6_D __nc_XM6_G __nc_XM6_S vdd sg13_lv_pmos w=1u l=0.13u ng=1 m=1"));
    expect(line(8)).toBe(".ends ota5t");
    await waitFor(() => expect(document.querySelector('[data-dev="XM6"]')).not.toBeNull());
    expect(document.querySelector('[data-dev="XM6"]')!.getAttribute("data-pinned")).toBe("");
    expect((screen.getByLabelText("device name") as HTMLInputElement).value).toBe("XM6");
    await waitFor(() => expect(mocks.putDesignData).toHaveBeenCalled(), { timeout: 2000 });
    const saved = mocks.putDesignData.mock.lastCall![2] as { scopes: Record<string, { devices: Record<string, unknown> }> };
    expect(saved.scopes["ota5t"]!.devices["XM6"]).toMatchObject({ x: expect.any(Number), y: expect.any(Number) });
    expect(screen.getByTestId("inspector-layout")).toHaveTextContent("1 placed by hand");
    await user.click(screen.getByText("Reset layout"));
    await waitFor(() => expect(screen.getByTestId("inspector-layout")).toHaveTextContent("all symbols auto-placed"));
  });

  it("wires a pin to a rail by dragging, Shift moves only that pin", async () => {
    await openEditor();
    const g = pinAt("XM5", "G"); // vb
    const vdd = document.querySelector('[data-rail="vdd"] line')!;
    const rx = (Number(vdd.getAttribute("x1")) + Number(vdd.getAttribute("x2"))) / 2, ry = Number(vdd.getAttribute("y1"));
    press(g.x, g.y); moveTo(g.x + 30, g.y - 30); moveTo(rx, ry);
    expect(document.querySelector("[data-wire-ghost]")).not.toBeNull();
    release(rx, ry, { shiftKey: true });
    await waitFor(() => expect(line(6)).toBe("XM5 tail vdd vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1"));
    expect(screen.getByText(/XM5.G -> vdd/)).toBeInTheDocument();
  });

  it("merges two nets when a pin is dropped on another pin", async () => {
    await openEditor();
    const d1 = pinAt("XM1", "D"); // n1
    const d5 = pinAt("XM5", "D"); // tail
    press(d5.x, d5.y); moveTo(d5.x + 20, d5.y + 20); moveTo(d1.x, d1.y);
    release(d1.x, d1.y);
    await waitFor(() => expect(line(6)).toBe("XM5 n1 vb vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1"));
    expect(line(2)).toBe("XM1 n1 inp n1 vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1");
    expect(line(3)).toBe("XM2 out inn n1 vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1");
  });

  it("moves a device by dragging and stores the position; Delete removes it", async () => {
    await openEditor();
    const m5 = document.querySelector('[data-dev="XM5"]')!;
    const r = m5.querySelector("rect")!;
    // React keeps the element across renders: remember the numbers, not the node
    const rx = Number(r.getAttribute("x")), ry = Number(r.getAttribute("y"));
    const x0 = rx + 30, y0 = ry + 20;
    press(x0, y0); moveTo(x0 + 50, y0 + 50); moveTo(x0 + 100, y0 + 100);
    release(x0 + 100, y0 + 100);
    await waitFor(() => expect(document.querySelector('[data-dev="XM5"]')!.getAttribute("data-pinned")).toBe(""));
    const r2 = document.querySelector('[data-dev="XM5"] rect')!;
    expect(Number(r2.getAttribute("x"))).toBe(rx + 100);
    expect(Number(r2.getAttribute("y"))).toBe(ry + 100);
    await waitFor(() => expect(mocks.putDesignData).toHaveBeenCalled(), { timeout: 2000 });
    const saved = mocks.putDesignData.mock.lastCall![2] as { scopes: Record<string, { devices: Record<string, { x: number; y: number }> }> };
    expect(saved.scopes["ota5t"]!.devices["XM5"]).toMatchObject({ x: expect.any(Number), y: expect.any(Number) });
    fireEvent.keyDown(screen.getByTestId("schematic-canvas"), { key: "Delete" });
    await waitFor(() => expect(document.querySelector('[data-dev="XM5"]')).toBeNull());
    expect(area().value).not.toContain("XM5");
    expect(line(6)).toBe(".ends ota5t");
    // undo brings it back, with its position
    fireEvent.keyDown(screen.getByTestId("schematic-canvas"), { key: "z", ctrlKey: true });
    await waitFor(() => expect(document.querySelector('[data-dev="XM5"]')).not.toBeNull());
    expect(document.querySelector('[data-dev="XM5"]')!.getAttribute("data-pinned")).toBe("");
  });

  it("renames a net from its label; a port's direction and a new port are set in Nets", async () => {
    const user = await openEditor();
    const label = document.querySelector('[data-net-label="tail"] text')!;
    fireEvent.doubleClick(label);
    const input = await screen.findByLabelText("net name") as HTMLInputElement;
    expect(input.value).toBe("tail");
    await user.clear(input);
    await user.type(input, "tail_n{Enter}");
    await waitFor(() => expect(line(6)).toBe("XM5 tail_n vb vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1"));
    expect(line(2)).toContain(" tail_n ");
    // the direction of a port: open the net in Nets
    await user.click(within(screen.getByTestId("inspector-nets")).getByLabelText("net out"));
    await user.selectOptions(screen.getByLabelText("net port direction"), "out");
    await waitFor(() => expect(line(2)).toBe("*.opin out"));
    expect(document.querySelector('[data-port="out"]')!.getAttribute("data-port-dir")).toBe("out");
    expect(document.querySelector('[data-port="out"]')!.hasAttribute("data-port-inferred")).toBe(false);
    // a new port: a new net that is a port
    await user.click(screen.getByLabelText("new net"));
    const name = screen.getByLabelText("net name");
    await user.clear(name);
    await user.type(name, "en{Enter}");
    await user.click(screen.getByLabelText("is port"));
    await waitFor(() => expect(line(1)).toBe(".subckt ota5t inp inn out vb vdd vss en"));
    expect(document.querySelector('[data-port="en"]')).not.toBeNull();
  });

  it("cuts a wire from the inspector: the far pin becomes unconnected", async () => {
    const user = await openEditor();
    // the vb wire runs from the port to XM5's gate: cut it
    const seg = document.querySelector('[data-seg^="vb:"] line')!;
    const x = (Number(seg.getAttribute("x1")) + Number(seg.getAttribute("x2"))) / 2, y = (Number(seg.getAttribute("y1")) + Number(seg.getAttribute("y2"))) / 2;
    press(x, y); release(x, y);
    await screen.findByTestId("inspector-seg");
    await user.click(screen.getByText(/Cut \(disconnect\)/));
    await waitFor(() => expect(line(6)).toBe("XM5 tail __nc_XM5_G vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1"));
    expect(line(1)).toBe(".subckt ota5t inp inn out vb vdd vss");
  });

  it("view mode still applies a stored layout", async () => {
    mocks.designData.mockResolvedValue({ version: 1, scopes: { ota5t: { devices: { XM5: { x: 700, y: 900, rot: 90 } }, ports: {} } } });
    render(<Harness />);
    await screen.findByLabelText("SPICE netlist");
    await waitFor(() => expect(document.querySelector('[data-dev="XM5"]')?.getAttribute("data-pinned")).toBe(""));
    expect(document.querySelector('[data-dev="XM5"]')!.getAttribute("data-rot")).toBe("90");
    await act(async () => { await Promise.resolve(); });
  });
});

function selectDevice(name: string) {
  const r = document.querySelector(`[data-dev="${name}"] rect`)!;
  const x = Number(r.getAttribute("x")) + Number(r.getAttribute("width")) / 2, y = Number(r.getAttribute("y")) + Number(r.getAttribute("height")) / 2;
  press(x, y); release(x, y);
}
const netOptions = () => within(screen.getByTestId("inspector-nets")).getAllByRole("option").map((o) => o.getAttribute("aria-label"));

describe("inspector sections", () => {
  const headings = () => [...screen.getByTestId("schematic-inspector").querySelectorAll("h5")].map((h) => h.textContent ?? "");

  it("is ordered Nets, Add device, Device (then Layout), with no Ports section", async () => {
    await openEditor();
    selectDevice("XM5");
    await screen.findByTestId("inspector-device");
    const h = headings();
    expect(h.map((t) => t.replace(/ \(.*/, ""))).toEqual(["Nets", "Add device", "Device", "Layout"]);
    expect(screen.queryByTestId("inspector-ports")).toBeNull();
    expect(h).not.toContain("Ports");
    const order = ["inspector-nets", "inspector-palette", "inspector-device", "inspector-layout"].map((id) => screen.getByTestId(id));
    for (let i = 1; i < order.length; i++) expect(order[i - 1]!.compareDocumentPosition(order[i]!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("adds, renames, redirects and removes a port from Nets alone", async () => {
    const user = await openEditor();
    // add: a new net made a port
    await user.click(screen.getByLabelText("new net"));
    await user.click(screen.getByLabelText("is port"));
    await waitFor(() => expect(line(1)).toBe(".subckt ota5t inp inn out vb vdd vss net1"));
    // direction
    await user.selectOptions(screen.getByLabelText("net port direction"), "in");
    await waitFor(() => expect(area().value).toContain("*.ipin net1"));
    // rename
    const name = screen.getByLabelText("net name");
    await user.clear(name);
    await user.type(name, "en{Enter}");
    await waitFor(() => expect(line(1)).toBe(".subckt ota5t inp inn out vb vdd vss en"));
    expect(area().value).toContain("*.ipin en");
    // remove
    await user.click(screen.getByLabelText("is port"));
    await waitFor(() => expect(line(1)).toBe(".subckt ota5t inp inn out vb vdd vss"));
    expect(document.querySelector('[data-port="en"]')).toBeNull();
  });

  it("refuses a net name in the reserved no-connect space", async () => {
    const user = await openEditor();
    await user.click(screen.getByLabelText("new net"));
    const name = screen.getByLabelText("net name");
    await user.clear(name);
    await user.type(name, "__nc_x{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent(/reserved for unconnected/);
  });
});

describe("unconnected terminals", () => {
  it("an added device creates no net: placeholders, not in Nets, a no-connect mark, a warning", async () => {
    const user = await openEditor();
    const before = netOptions();
    await user.click(screen.getByLabelText("add pmos"));
    await waitFor(() => expect(line(7)).toBe("XM6 __nc_XM6_D __nc_XM6_G __nc_XM6_S vdd sg13_lv_pmos w=1u l=0.13u ng=1 m=1"));
    expect(netOptions()).toEqual(before);
    expect(area().value).not.toMatch(/\bnet\d/);
    // never a port, no label with the placeholder name
    expect(document.querySelector('[data-port^="__nc"]')).toBeNull();
    expect(document.querySelector('[data-net-label^="__nc"]')).toBeNull();
    expect([...screen.getByTestId("schematic-canvas").querySelectorAll("text")].map((t) => t.textContent).join(" ")).not.toContain("__nc_");
    // drawn open with a no-connect mark on D, G, S (the bulk sits on the vdd rail)
    expect([...document.querySelectorAll('[data-nc^="XM6."]')].map((e) => e.getAttribute("data-nc")).sort()).toEqual(["XM6.D", "XM6.G", "XM6.S"]);
    // warned: status note and inspector notice
    expect(screen.getByText(/XM6 added unconnected: D, G, S - connect them in Nets or by wiring/)).toBeInTheDocument();
    expect(screen.getByTestId("unconnected-warning")).toHaveTextContent("XM6 has unconnected terminals: D, G, S");
    const terms = screen.getByTestId("inspector-terms");
    expect(within(terms).getAllByText("not connected")).toHaveLength(3);
    expect(within(terms).getByLabelText("open net vdd")).toBeInTheDocument();
  });

  it("wiring a placeholder to a net replaces it, and so does dropping a pin on a placeholder", async () => {
    const user = await openEditor();
    await user.click(screen.getByLabelText("add pmos"));
    await waitFor(() => expect(line(7)).toContain("XM6 __nc_XM6_D"));
    await waitFor(() => expect(document.querySelectorAll('[data-nc^="XM6."]')).toHaveLength(3));
    // XM6.G -> vb (the gate of XM5)
    const g6 = pinAt("XM6", "G"), g5 = pinAt("XM5", "G");
    press(g6.x, g6.y); moveTo(g6.x + 20, g6.y + 20); moveTo(g5.x, g5.y); release(g5.x, g5.y);
    await waitFor(() => expect(line(7)).toBe("XM6 __nc_XM6_D vb __nc_XM6_S vdd sg13_lv_pmos w=1u l=0.13u ng=1 m=1"));
    await waitFor(() => expect(document.querySelectorAll('[data-nc^="XM6."]')).toHaveLength(2));
    // XM5.D (tail) dropped on the open XM6.S: it joins tail
    const d5 = pinAt("XM5", "D");
    const mark = document.querySelector('[data-nc="XM6.S"] line')!; // the stub of the open terminal starts at its pin
    const s6 = { x: Number(mark.getAttribute("x1")), y: Number(mark.getAttribute("y1")) };
    press(d5.x, d5.y); moveTo(d5.x + 20, d5.y + 20); moveTo(s6.x, s6.y); release(s6.x, s6.y);
    await waitFor(() => expect(line(7)).toBe("XM6 __nc_XM6_D vb tail vdd sg13_lv_pmos w=1u l=0.13u ng=1 m=1"));
    // the last one from Nets
    await user.click(within(screen.getByTestId("inspector-nets")).getByLabelText("net n1"));
    const ed = screen.getByTestId("inspector-net");
    await user.selectOptions(within(ed).getByLabelText("connect device"), "XM6");
    await user.selectOptions(within(ed).getByLabelText("connect terminal"), "D");
    await user.click(within(ed).getByLabelText("connect to net"));
    await waitFor(() => expect(line(7)).toBe("XM6 n1 vb tail vdd sg13_lv_pmos w=1u l=0.13u ng=1 m=1"));
    expect(document.querySelectorAll('[data-nc^="XM6."]')).toHaveLength(0);
    expect(screen.queryByTestId("unconnected-warning")).toBeNull();
  });

  it("renaming the device renames its placeholders", async () => {
    const user = await openEditor();
    await user.click(screen.getByLabelText("add pmos"));
    await waitFor(() => expect(line(7)).toContain("XM6 __nc_XM6_D"));
    const name = screen.getByLabelText("device name");
    await user.clear(name);
    await user.type(name, "XM9{Enter}");
    await waitFor(() => expect(line(7)).toBe("XM9 __nc_XM9_D __nc_XM9_G __nc_XM9_S vdd sg13_lv_pmos w=1u l=0.13u ng=1 m=1"));
  });
});
