import { buildSchematic, type Schematic } from "../lib/schematic";
import { addDeviceCard, connect, detachPins, disconnectSegment, hitTest, inBox, scopeSub, splitNet, subcktSpec, type EditCtx } from "../lib/schematicEdit";
import { detectDialect } from "../lib/netlistEdit";
import { parseSpice } from "../lib/spice";

const OTA = `* 5-transistor OTA, IHP SG13G2
.subckt ota5t inp inn out vb vdd vss
XM1 n1 inp tail vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1
XM2 out inn tail vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1
XM3 n1 n1 vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1
XM4 out n1 vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1
XM5 tail vb vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1
.ends ota5t
`;

function ctxOf(text: string, scope = "ota5t"): EditCtx {
  const parsed = parseSpice(text);
  return { text, parsed, scope, schematic: buildSchematic(parsed, scope), dialect: detectDialect(text) };
}
const pinOf = (s: Schematic, dev: string, term: string) => s.devices.find((d) => d.id === dev)!.pins.find((p) => p.term === term)!;
const line = (t: string, n: number) => t.split("\n")[n];

describe("schematicEdit: hit testing", () => {
  it("finds pins, wire segments, rails, ports and bodies", () => {
    const { schematic: s } = ctxOf(OTA);
    const g = pinOf(s, "XM5", "G");
    expect(hitTest(s, g.x + 3, g.y - 2)).toMatchObject({ kind: "pin", pin: { dev: "XM5", term: "G" } });
    const tail = s.wires["tail"]!;
    expect(tail.length).toBeGreaterThan(0);
    const [x1, y1, x2, y2] = tail[0]!;
    const hit = hitTest(s, (x1 + x2) / 2, (y1 + y2) / 2 + 2, 4);
    expect(hit).toMatchObject({ kind: "seg", net: "tail" });
    const vdd = s.rails.find((r) => r.net === "vdd")!;
    expect(hitTest(s, (vdd.x1 + vdd.x2) / 2, vdd.y + 3)).toEqual({ kind: "rail", net: "vdd" });
    const inp = s.ports.find((q) => q.name === "inp")!;
    expect(hitTest(s, inp.body.x + 2, inp.body.y + 5)).toMatchObject({ kind: "port", port: { name: "inp" } });
    const m3 = s.devices.find((d) => d.id === "XM3")!;
    expect(hitTest(s, m3.body.x + 30, m3.body.y + 10)).toMatchObject({ kind: "dev", dev: { id: "XM3" } });
    expect(hitTest(s, s.bounds.x - 100, s.bounds.y - 100)).toBeNull();
    const box = inBox(s, m3.body.x - 1, m3.body.y - 1, m3.body.x + m3.body.w + 1, m3.body.y + m3.body.h + 1);
    expect(box.devs.map((d) => d.id)).toContain("XM3");
  });
});

describe("schematicEdit: connect and disconnect", () => {
  it("merges an internal net into a port net by renaming it", () => {
    const ctx = ctxOf(OTA);
    const g = pinOf(ctx.schematic, "XM5", "G"); // on vb (a port)
    const r = connect(ctx, pinOf(ctx.schematic, "XM1", "D"), g.net); // n1 -> vb
    expect(r.text).not.toBeNull();
    expect(r.note).toBe("n1 merged into vb");
    const out = r.text!;
    expect(line(out, 2)).toBe("XM1 vb inp tail vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1");
    expect(line(out, 4)).toBe("XM3 vb vb vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1");
    expect(line(out, 5)).toBe("XM4 out vb vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1");
  });

  it("two internal nets: the dragged pin's net gives way; pinOnly moves one terminal", () => {
    const text = OTA.replace("XM5 tail vb vss vss", "XM5 tail2 vb vss vss");
    const ctx = ctxOf(text);
    const d = pinOf(ctx.schematic, "XM5", "D"); // tail2, one pin
    const r = connect(ctx, d, "tail");
    expect(line(r.text!, 6)).toBe("XM5 tail vb vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1"); // a dangling pin just moves
    const ctx2 = ctxOf(OTA);
    const r2 = connect(ctx2, pinOf(ctx2.schematic, "XM1", "S"), "n1", { pinOnly: true });
    expect(line(r2.text!, 2)).toBe("XM1 n1 inp n1 vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1");
    expect(line(r2.text!, 3)).toBe(line(OTA, 3));
    const r3 = connect(ctx2, pinOf(ctx2.schematic, "XM1", "S"), "n1"); // tail (3 pins) merges into n1
    expect(r3.note).toBe("tail merged into n1");
    expect(line(r3.text!, 6)).toBe("XM5 n1 vb vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1");
  });

  it("refuses to merge two ports / rails, moves a pin between them", () => {
    const ctx = ctxOf(OTA);
    const port = ctx.schematic.ports.find((q) => q.name === "inp")!;
    expect(connect(ctx, port.pin, "vdd").text).toBeNull();
    expect(connect(ctx, port.pin, "vdd").note).toMatch(/both are ports or rails/);
    const b = pinOf(ctx.schematic, "XM1", "B"); // vss (a rail), many pins
    const r = connect(ctx, b, "vdd");
    expect(line(r.text!, 2)).toBe("XM1 n1 inp tail vdd sg13_lv_nmos w=4u l=0.5u ng=2 m=1");
    expect(connect(ctx, b, "vss").text).toBeNull();
  });

  it("a port dragged onto an internal net pulls that net onto the port", () => {
    const ctx = ctxOf(OTA);
    const port = ctx.schematic.ports.find((q) => q.name === "out")!;
    const r = connect(ctx, port.pin, "n1");
    expect(r.note).toBe("n1 merged into out");
    expect(line(r.text!, 4)).toBe("XM3 out out vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1");
  });

  it("cutting a wire leaves the cut-off device pins unconnected (placeholders); the port / rail side keeps the name", () => {
    const ctx = ctxOf(OTA);
    const s = ctx.schematic;
    const d5 = pinOf(s, "XM5", "D"); // tail: XM1.S, XM2.S, XM5.D
    const segs = s.wires["tail"]!;
    const at = segs.findIndex((w) => (w[0] === d5.x && w[1] === d5.y) || (w[2] === d5.x && w[3] === d5.y));
    expect(at).toBeGreaterThanOrEqual(0);
    const split = splitNet(s, "tail", at)!;
    expect(split).not.toBeNull();
    expect(split.detach.map((p) => `${p.dev}.${p.term}`)).toEqual(["XM5.D"]);
    const r = disconnectSegment(ctx, "tail", at);
    expect(r.note).toContain("XM5.D disconnected");
    expect(r.note).toContain("unconnected");
    expect(line(r.text!, 6)).toBe("XM5 __nc_XM5_D vb vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1");
    expect(line(r.text!, 2)).toBe(line(OTA, 2));
    // the vb wire: the port side keeps vb, the gate goes to a new net
    const vb = s.wires["vb"]!;
    const r2 = disconnectSegment(ctx, "vb", 0);
    expect(line(r2.text!, 6)).toBe("XM5 tail __nc_XM5_G vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1");

    expect(parseSpice(r2.text!).subckts[0]!.ports).toContain("vb");
    expect(vb.length).toBeGreaterThan(0);
  });

  it("detaches chosen pins directly: each gets its own placeholder, never a shared net", () => {
    const ctx = ctxOf(OTA);
    const r = detachPins(ctx, [pinOf(ctx.schematic, "XM3", "G"), pinOf(ctx.schematic, "XM3", "D")]);
    expect(line(r.text!, 4)).toBe("XM3 __nc_XM3_D __nc_XM3_G vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1");
    const after = ctxOf(r.text!).schematic;
    expect(after.devices.find((d) => d.dev.name === "XM3")!.pins.filter((p) => p.nc).map((p) => p.term).sort()).toEqual(["D", "G"]);
    expect(detachPins(ctxOf(r.text!), [pinOf(ctxOf(r.text!).schematic, "XM3", "G")]).text).toBeNull();
    expect(line(r.text!, 5)).toBe(line(OTA, 5));
  });
});

describe("schematicEdit: adding devices", () => {
  it("adds a PMOS with unconnected terminals and its bulk on the supply rail", () => {
    const ctx = ctxOf(OTA);
    const r = addDeviceCard(ctx, { kind: "pmos", model: "sg13_lv_pmos", letter: "X", pins: ["D", "G", "S", "B"], params: { w: "1u", l: "0.13u", ng: "1", m: "1" } });
    expect(r.name).toBe("XM6");
    expect(r.open).toEqual(["D", "G", "S"]);
    expect(line(r.text, 7)).toBe("XM6 __nc_XM6_D __nc_XM6_G __nc_XM6_S vdd sg13_lv_pmos w=1u l=0.13u ng=1 m=1");
    expect(line(r.text, 8)).toBe(".ends ota5t");
    const r2 = addDeviceCard(ctxOf(r.text), { kind: "res", model: "rppd", letter: "X", pins: ["1", "2", "B"], params: { w: "0.5u", l: "2u" } });
    expect(r2.name).toBe("XR1");
    expect(line(r2.text, 8)).toBe("XR1 __nc_XR1_1 __nc_XR1_2 vss rppd w=0.5u l=2u"); // spice dialect: no slash
    const p = parseSpice(r2.text).subckts[0]!;
    expect(p.devices).toHaveLength(7);
    expect(p.devices[6]!.nodes).toEqual(["__nc_XR1_1", "__nc_XR1_2", "vss"]);
  });

  it("adds a plain R / C and an instance of another subckt", () => {
    const text = OTA + ".subckt bias vb vdd vss\nR1 vdd vb 10k\n.ends bias\n";
    const ctx = ctxOf(text);
    const r = addDeviceCard(ctx, { kind: "cap", model: null, letter: "C", pins: ["1", "2"], params: {}, value: "1p" });
    expect(r.name).toBe("C1");
    expect(line(r.text, 7)).toBe("C1 __nc_C1_1 __nc_C1_2 1p");
    const bias = scopeSub(ctx.parsed, "bias")!;
    const r2 = addDeviceCard(ctxOf(r.text), subcktSpec(bias));
    expect(r2.name).toBe("X1");
    expect(line(r2.text, 8)).toBe("X1 __nc_X1_vb __nc_X1_vdd __nc_X1_vss bias");
    expect(parseSpice(r2.text).subckts[0]!.devices.map((d) => d.name)).toEqual(["XM1", "XM2", "XM3", "XM4", "XM5", "C1", "X1"]);
  });

  it("uses the CDL slash for subckt calls in a CDL netlist", () => {
    const cdl = ".SUBCKT inv in out VDD VSS\n*.PININFO in:I out:O VDD:B VSS:B\nXN VSS out in VSS / nmos4_standard nf=2\n.ENDS\n";
    const ctx = ctxOf(cdl, "inv");
    const r = addDeviceCard(ctx, { kind: "pmos", model: "sg13_lv_pmos", letter: "X", pins: ["D", "G", "S", "B"], params: { w: "1u" } });
    expect(line(r.text, 3)).toBe("XM1 __nc_XM1_D __nc_XM1_G __nc_XM1_S VDD / sg13_lv_pmos w=1u");
    expect(parseSpice(r.text).subckts[0]!.devices[1]!.model).toBe("sg13_lv_pmos");
  });
});
