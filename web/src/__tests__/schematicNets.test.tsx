import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { NetlistState, PdkDevice } from "../api/types";
import { buildSchematic, rectsOverlap } from "../lib/schematic";
import { addDeviceCard, freeSpot, occupied, subcktSpec, scopeSub, type EditCtx } from "../lib/schematicEdit";
import { detectDialect } from "../lib/netlistEdit";
import { parseSpice } from "../lib/spice";
import { setDevPos, emptyLayout } from "../lib/schematicLayout";
import { placeNetLabels } from "../lib/schematicLabels";

const OTA = `* 5-transistor OTA, IHP SG13G2
.subckt ota5t inp inn out vb vdd vss
XM1 n1 inp tail vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1
XM2 out inn tail vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1
XM3 n1 n1 vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1
XM4 out n1 vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1
XM5 tail vb vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1
.ends ota5t
.subckt bias vb vdd vss
R1 vdd vb 10k
R2 vb vss 10k
.ends bias
`;

const IHP: PdkDevice[] = [
  { kind: "nmos", model: "sg13_lv_nmos", letter: "X", pins: ["D", "G", "S", "B"], params: { w: "1u", l: "0.13u" }, label: "LV NMOS" },
  { kind: "pmos", model: "sg13_lv_pmos", letter: "X", pins: ["D", "G", "S", "B"], params: { w: "1u", l: "0.13u" }, label: "LV PMOS" },
  { kind: "res", model: "rppd", letter: "X", pins: ["1", "2", "B"], params: { w: "0.5u", l: "2u" }, label: "poly resistor" },
  { kind: "cap", model: "cap_cmim", letter: "X", pins: ["1", "2"], params: { w: "5u", l: "5u" }, label: "MIM capacitor" },
];
const state: NetlistState = { text: OTA, diagnostics: [], devices: [], detected_pdk: "ihp-sg13g2" };
const mocks = vi.hoisted(() => ({ netlist: vi.fn(), putNetlist: vi.fn(), patchDevice: vi.fn(), designData: vi.fn(), putDesignData: vi.fn(), pdkDevices: vi.fn() }));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));

import { NetlistTextPanel, SchematicPanel, useNetlistModel } from "../components/NetlistEditor";
import { INSPECTOR_W_KEY } from "../components/SchematicViewer";
import { TERMS_KEY } from "../components/SchematicInspector";

function Harness() {
  const model = useNetlistModel("d1", { editable: true });
  return (<><NetlistTextPanel model={model} /><SchematicPanel model={model} top="ota5t" /></>);
}
const area = () => screen.getByLabelText("SPICE netlist") as HTMLTextAreaElement;
const svg = () => screen.getByRole("img", { name: "schematic" });
function toScreen(x: number, y: number) {
  const t = (document.querySelector("[data-content]") as SVGGElement).getAttribute("transform")!;
  const m = /translate\(([-\d.e]+),([-\d.e]+)\) scale\(([-\d.e]+)\)/.exec(t)!;
  return { clientX: x * Number(m[3]) + Number(m[1]), clientY: y * Number(m[3]) + Number(m[2]) };
}
function selectDevice(name: string) {
  const r = document.querySelector(`[data-dev="${name}"] rect`)!;
  const x = Number(r.getAttribute("x")) + Number(r.getAttribute("width")) / 2, y = Number(r.getAttribute("y")) + Number(r.getAttribute("height")) / 2;
  fireEvent.pointerDown(svg(), { button: 0, pointerId: 1, ...toScreen(x, y) });
  fireEvent.pointerUp(svg(), { button: 0, pointerId: 1, ...toScreen(x, y) });
}
async function openEditor() {
  const user = userEvent.setup();
  render(<Harness />);
  await screen.findByLabelText("SPICE netlist");
  await waitFor(() => expect(document.querySelectorAll("[data-dev]")).toHaveLength(5));
  await user.click(screen.getByLabelText("edit mode"));
  await screen.findByTestId("schematic-inspector");
  await waitFor(() => expect(screen.getByLabelText("add pmos")).toBeInTheDocument());
  return user;
}

beforeEach(() => {
  mocks.netlist.mockReset().mockResolvedValue({ ...state, text: OTA });
  mocks.putNetlist.mockReset().mockImplementation(async (_n: string, text: string) => ({ ...state, text }));
  mocks.patchDevice.mockReset();
  mocks.designData.mockReset().mockRejectedValue(new Error("404"));
  mocks.putDesignData.mockReset().mockImplementation(async (_n: string, _k: string, v: unknown) => v);
  mocks.pdkDevices.mockReset().mockResolvedValue(IHP);
});
afterEach(() => window.localStorage.clear());

const netsSection = () => screen.getByTestId("inspector-nets");

describe("nets section", () => {
  it("lists the nets, opens one, renames it, and a port toggles with its direction", async () => {
    const user = await openEditor();
    await user.click(within(netsSection()).getByLabelText("net tail"));
    const ed = screen.getByTestId("inspector-net");
    expect(within(ed).getByText("3 terminals")).toBeInTheDocument();
    expect(within(ed).getByLabelText("select XM1")).toBeInTheDocument();
    expect((within(ed).getByLabelText("is port") as HTMLInputElement).checked).toBe(false);
    expect((within(ed).getByLabelText("net port direction") as HTMLSelectElement).disabled).toBe(true);
    // rename
    const name = within(ed).getByLabelText("net name");
    await user.clear(name);
    await user.type(name, "src{Enter}");
    await waitFor(() => expect(area().value).toContain("XM1 n1 inp src vss"));
    expect(area().value).toContain("XM5 src vb vss vss");
    // make it a port, then give it a direction
    await user.click(within(screen.getByTestId("inspector-net")).getByLabelText("is port"));
    await waitFor(() => expect(area().value).toMatch(/\.subckt ota5t inp inn out vb vdd vss src/));
    const dir = within(screen.getByTestId("inspector-net")).getByLabelText("net port direction") as HTMLSelectElement;
    expect(dir.disabled).toBe(false);
    await user.selectOptions(dir, "out");
    await waitFor(() => expect(area().value).toContain("*.opin src"));
    // and back
    await user.click(within(screen.getByTestId("inspector-net")).getByLabelText("is port"));
    await waitFor(() => expect(area().value).not.toMatch(/\.subckt ota5t[^\n]* src/));
    expect(area().value).not.toContain("*.opin src");
  });

  it("disconnects a terminal to the no-connect placeholder, and connects one through the picker; entries select the device", async () => {
    const user = await openEditor();
    await user.click(within(netsSection()).getByLabelText("net tail"));
    await user.click(screen.getByLabelText("disconnect XM5.D"));
    await waitFor(() => expect(area().value).toContain("XM5 __nc_XM5_D vb vss vss"));
    expect(area().value).not.toMatch(/\bnet1\b/);
    expect(area().value).toContain("XM1 n1 inp tail vss");
    // picker: XM5.D back onto tail
    const ed = screen.getByTestId("inspector-net");
    await user.selectOptions(within(ed).getByLabelText("connect device"), "XM5");
    await user.selectOptions(within(ed).getByLabelText("connect terminal"), "D");
    await user.click(within(ed).getByLabelText("connect to net"));
    await waitFor(() => expect(area().value).toContain("XM5 tail vb vss vss"));
    // clicking an entry selects the device
    await user.click(within(screen.getByTestId("inspector-net")).getByLabelText("select XM2"));
    expect((await screen.findByLabelText("device name") as HTMLInputElement).value).toBe("XM2");
  });

  it("a new net is empty and kept in the editor until something connects to it", async () => {
    const user = await openEditor();
    const before = area().value;
    await user.click(screen.getByLabelText("new net"));
    const ed = screen.getByTestId("inspector-net");
    expect((within(ed).getByLabelText("net name") as HTMLInputElement).value).toBe("net1");
    expect(within(ed).getByText(/Empty net/)).toBeInTheDocument();
    expect(area().value).toBe(before);
    const name = within(ed).getByLabelText("net name");
    await user.clear(name);
    await user.type(name, "mid{Enter}");
    expect(within(netsSection()).getByLabelText("net mid")).toBeInTheDocument();
    await user.selectOptions(within(ed).getByLabelText("connect device"), "XM3");
    await user.selectOptions(within(ed).getByLabelText("connect terminal"), "D");
    await user.click(within(ed).getByLabelText("connect to net"));
    await waitFor(() => expect(area().value).toContain("XM3 mid n1 vdd vdd"));
    expect(screen.queryByText(/Empty net/)).toBeNull();
    expect(within(screen.getByTestId("inspector-net")).getByText("1 terminal")).toBeInTheDocument();
  });

  it("an empty net can be made an output port right away", async () => {
    const user = await openEditor();
    await user.click(screen.getByLabelText("new net"));
    const ed = screen.getByTestId("inspector-net");
    await user.click(within(ed).getByLabelText("is port"));
    await waitFor(() => expect(area().value).toMatch(/\.subckt ota5t inp inn out vb vdd vss net1/));
    await user.selectOptions(within(screen.getByTestId("inspector-net")).getByLabelText("net port direction"), "out");
    await waitFor(() => expect(area().value).toContain("*.opin net1"));
  });

  it("opens the net of a wire or label selected on the canvas", async () => {
    await openEditor();
    fireEvent.doubleClick(document.querySelector('[data-net-label="tail"] text')!);
    const ed = await screen.findByTestId("inspector-net");
    expect((within(ed).getByLabelText("net name") as HTMLInputElement).value).toBe("tail");
  });
});

describe("device terminals", () => {
  it("lists each terminal with its net as a read-only link that opens the net in Nets", async () => {
    const user = await openEditor();
    selectDevice("XM5");
    const terms = await screen.findByTestId("inspector-terms");
    // no editable field for a terminal's net
    expect(within(terms).queryAllByRole("textbox")).toHaveLength(0);
    expect(within(terms).queryByLabelText("net of G")).toBeNull();
    const rows = [...terms.children].map((r) => r.textContent);
    expect(rows).toEqual(["Dtail", "Gvb", "Svss", "Bvss"]);
    const before = area().value;
    await user.click(within(terms).getByLabelText("open net vb"));
    expect((within(screen.getByTestId("inspector-net")).getByLabelText("net name") as HTMLInputElement).value).toBe("vb");
    expect(area().value).toBe(before);
    // reconnecting happens in Nets: the picker moves XM5.G onto another net
    await user.click(within(netsSection()).getByLabelText("net inp"));
    const ed = screen.getByTestId("inspector-net");
    await user.selectOptions(within(ed).getByLabelText("connect device"), "XM5");
    await user.selectOptions(within(ed).getByLabelText("connect terminal"), "G");
    await user.click(within(ed).getByLabelText("connect to net"));
    await waitFor(() => expect(area().value).toContain("XM5 tail inp vss vss"));
  });

  it("the terminals are indented under the device, collapsible (open by default, remembered), with the buttons below", async () => {
    const user = await openEditor();
    selectDevice("XM5");
    const box = await screen.findByTestId("inspector-terms-box");
    const dev = screen.getByTestId("inspector-device");
    expect(dev.contains(box)).toBe(true);
    const fold = within(box).getByRole("button", { name: /Terminals/ });
    expect(fold.getAttribute("aria-expanded")).toBe("true");
    const buttons = within(dev).getByRole("button", { name: /Rotate/ });
    expect(box.compareDocumentPosition(buttons) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(box.compareDocumentPosition(within(dev).getByLabelText("param w")) & Node.DOCUMENT_POSITION_PRECEDING).toBeTruthy();
    await user.click(fold);
    expect(screen.queryByTestId("inspector-terms")).toBeNull();
    expect(within(dev).getByRole("button", { name: /Rotate/ })).toBeInTheDocument();
    expect(window.localStorage.getItem(TERMS_KEY)).toBe("0");
    // still collapsed on another device
    selectDevice("XM1");
    await waitFor(() => expect((screen.getByLabelText("device name") as HTMLInputElement).value).toBe("XM1"));
    expect(screen.queryByTestId("inspector-terms")).toBeNull();
    await user.click(screen.getByRole("button", { name: /Terminals/ }));
    expect(screen.getByTestId("inspector-terms")).toBeInTheDocument();
    expect(window.localStorage.getItem(TERMS_KEY)).toBe("1");
  });

  it("the Terminals fold aligns with the device fields; only the terminal rows under it are indented", async () => {
    await openEditor();
    selectDevice("XM5");
    const box = await screen.findByTestId("inspector-terms-box");
    const fold = within(box).getByRole("button", { name: /Terminals/ });
    const terms = screen.getByTestId("inspector-terms");
    // structure: the fold is a direct child of the box, the rows live in their own container after it (not inside the fold)
    expect(fold.parentElement).toBe(box);
    expect(terms.parentElement).toBe(box);
    expect(fold.contains(terms)).toBe(false);
    expect(fold.compareDocumentPosition(terms) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(terms.querySelectorAll("label").length).toBeGreaterThan(0);
    // styling (CSS modules are off in tests, so read the rules): the box has no indent of its own, the rows container does
    // @ts-expect-error the web tsconfig has no node types; the test reads the stylesheet source from disk
    const fs = (await import("node:fs")) as { readFileSync: (p: string, enc: string) => string };
    const css = fs.readFileSync(`${(globalThis as unknown as { process: { cwd: () => string } }).process.cwd()}/src/components/SchematicInspector.module.css`, "utf8");
    const rule = (sel: string) => new RegExp(`(?:^|\\n)${sel.replace(/[.]/g, "\\.")}\\s*\\{([^}]*)\\}`).exec(css)?.[1] ?? "";
    const boxRule = rule(".termsBox");
    expect(boxRule).not.toBe("");
    expect(boxRule).not.toMatch(/margin-left|padding-left|border-left/);
    expect(rule(".termsBox .terms")).toMatch(/margin-left:\s*\d+px/);
  });
});

describe("adding devices", () => {
  it("adds MOS, R, C and a subckt instance without ports; each stays editable", async () => {
    const user = await openEditor();
    const portsBefore = area().value.split("\n")[1];
    for (const l of ["add pmos", "add res", "add cap", "add subckt instance"]) await user.click(screen.getByLabelText(l));
    await waitFor(() => expect(area().value).toContain("X1 "));
    const lines = area().value.split("\n");
    expect(lines[1]).toBe(portsBefore); // header untouched
    expect(lines.indexOf(".ends ota5t")).toBeGreaterThan(lines.findIndex((l) => l.startsWith("X1 ")));
    expect(area().value).not.toMatch(/\*\.(ipin|opin|iopin)/);
    for (const n of ["XM6", "XR1", "XC1", "X1"]) expect(document.querySelector(`[data-dev="${n}"]`)).not.toBeNull();
    // the instance is selected last: its terminals are unconnected and read-only; connect one from Nets
    const terms = await screen.findByTestId("inspector-terms");
    expect(within(terms).getAllByText("not connected")).toHaveLength(3);
    await user.click(within(netsSection()).getByLabelText("net out"));
    const ed = screen.getByTestId("inspector-net");
    await user.selectOptions(within(ed).getByLabelText("connect device"), "X1");
    await user.selectOptions(within(ed).getByLabelText("connect terminal"), "vb");
    await user.click(within(ed).getByLabelText("connect to net"));
    await waitFor(() => expect(area().value).toMatch(/\nX1 out __nc_X1_vdd __nc_X1_vss bias/));
    selectDevice("XM6");
    const w = await screen.findByLabelText("param w");
    await user.clear(w);
    await user.type(w, "3u{Enter}");
    await waitFor(() => expect(area().value).toMatch(/XM6 [^\n]*w=3u/));
    fireEvent.keyDown(screen.getByTestId("schematic-canvas"), { key: "Delete" });
    await waitFor(() => expect(document.querySelector('[data-dev="XM6"]')).toBeNull());
  });

  it("each kind has a model dropdown, with its add button to the right", async () => {
    await openEditor();
    const pal = screen.getByTestId("inspector-palette");
    for (const k of ["nmos", "pmos", "res", "cap"]) {
      const sel = within(pal).getByLabelText(`${k} model`) as HTMLSelectElement;
      const btn = within(pal).getByLabelText(`add ${k}`);
      expect(sel.tagName).toBe("SELECT");
      expect(sel.compareDocumentPosition(btn) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
    expect([...(within(pal).getByLabelText("cap model") as HTMLSelectElement).options].map((o) => o.value)).toEqual(["cap_cmim"]);
    const sub = within(pal).getByLabelText("subckt to instantiate");
    expect(sub.compareDocumentPosition(within(pal).getByLabelText("add subckt instance")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});

describe("a flat netlist: new devices do not turn into ports", () => {
  const FLAT = "* flat\nR1 a b 1k\nR2 b c 1k\n";
  it("an editor-made open terminal is a stub, a genuine dangling net of the file stays a port", () => {
    let text = FLAT;
    const parsed0 = parseSpice(text);
    const before = buildSchematic(parsed0, "").ports.map((q) => q.name).sort();
    expect(before).toEqual(["a", "c"]);
    for (const spec of [
      { kind: "pmos", model: "pmos", letter: "M", pins: ["D", "G", "S", "B"], params: {} },
      { kind: "cap", model: null, letter: "C", pins: ["1", "2"], params: {}, value: "1p" },
    ]) {
      const parsed = parseSpice(text);
      text = addDeviceCard({ text, parsed, scope: "", schematic: buildSchematic(parsed, ""), dialect: detectDialect(text) }, spec).text;
    }
    const after = buildSchematic(parseSpice(text), "");
    expect(after.ports.map((q) => q.name).sort()).toEqual(["a", "c"]);
    expect(after.devices.map((d) => d.id)).toEqual(expect.arrayContaining(["M1", "C1"]));
    // the new terminals are open pins that can be wired, marked unconnected, and no nets
    expect(after.devices.find((d) => d.id === "M1")!.pins.every((p) => p.node >= 0 && p.nc)).toBe(true);
    expect(text).toContain("M1 __nc_M1_D __nc_M1_G __nc_M1_S __nc_M1_B pmos");
  });
});

describe("placement of a new device", () => {
  it("goes to a free spot: nothing overlaps, and it is stored in the layout", () => {
    let text = OTA;
    let layout = emptyLayout();
    const ctxOf = (): EditCtx => { const parsed = parseSpice(text); return { text, parsed, scope: "ota5t", schematic: buildSchematic(parsed, "ota5t", { layout: layout.scopes["ota5t"] }), dialect: detectDialect(text) }; };
    const bias = scopeSub(parseSpice(OTA), "bias")!;
    for (const spec of [{ kind: "pmos", model: "sg13_lv_pmos", letter: "X", pins: ["D", "G", "S", "B"], params: {} }, subcktSpec(bias), { kind: "nmos", model: "sg13_lv_nmos", letter: "X", pins: ["D", "G", "S", "B"], params: {} }]) {
      const ctx = ctxOf();
      const c = { x: (ctx.schematic.bounds.x + ctx.schematic.bounds.w / 2), y: ctx.schematic.bounds.y + ctx.schematic.bounds.h / 2 };
      const at = freeSpot(ctx.schematic, spec, c.x, c.y, placeNetLabels(ctx.schematic));
      const r = addDeviceCard(ctx, spec);
      text = r.text;
      layout = setDevPos(layout, "ota5t", r.name, at);
      const next = ctxOf();
      const added = next.schematic.devices.find((d) => d.dev.name === r.name)!;
      expect(added.pinned).toBe(true);
      const mine = [added.body, ...(added.labelBox ? [added.labelBox] : [])];
      const others = [...ctx.schematic.devices.flatMap((d) => [d.body, ...(d.labelBox ? [d.labelBox] : [])]), ...ctx.schematic.ports.map((q) => q.body)];
      for (const m of mine) for (const o of others) expect(rectsOverlap(m, o)).toBe(false);
      for (const o of occupied(ctx.schematic).filter((x) => x.w > 0)) for (const m of mine) if (o.h > 14 && o.w > 14) expect(rectsOverlap(m, o)).toBe(false);
    }
    expect(Object.keys(layout.scopes["ota5t"]!.devices)).toHaveLength(3);
  });
});

describe("resizable inspector", () => {
  it("a keyboard resize changes the width and is remembered across a remount", async () => {
    const user = await openEditor();
    const panel = () => screen.getByTestId("schematic-inspector");
    expect(panel().style.width).toBe("280px");
    const sep = screen.getByRole("separator", { name: "resize inspector" });
    sep.focus();
    await user.keyboard("{ArrowLeft}{ArrowLeft}");
    const w = Number(panel().style.width.replace("px", ""));
    expect(w).toBeGreaterThan(280);
    expect(w).toBeLessThanOrEqual(560);
    expect(window.localStorage.getItem(INSPECTOR_W_KEY)).toBe(String(w));
    await user.keyboard("{Home}");
    expect(Number(panel().style.width.replace("px", ""))).toBeLessThanOrEqual(560);
    await user.keyboard("{End}");
    expect(Number(panel().style.width.replace("px", ""))).toBeGreaterThanOrEqual(240);
  });

  it("restores the stored width, ignoring junk", async () => {
    window.localStorage.setItem(INSPECTOR_W_KEY, "333");
    await openEditor();
    expect(screen.getByTestId("schematic-inspector").style.width).toBe("333px");
  });
});
