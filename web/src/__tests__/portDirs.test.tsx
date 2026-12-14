import { render } from "@testing-library/react";
import ota5tSpice from "../../../tests/fixtures/xschem/ota5t.spice?raw";
import { LIGHT, PORT_DIR_WORD, portShape, portTitle, SchematicSvg } from "../components/SchematicSvg";
import { buildSchematic, isBottomName, isTopName, portDirections, type Schematic } from "../lib/schematic";
import { classify, defaultSubckt, parseSpice, unwrap } from "../lib/spice";

function build(text: string, sub?: string): Schematic {
  const p = parseSpice(text);
  return buildSchematic(p, sub ?? defaultSubckt(p, null));
}
const port = (s: Schematic, name: string) => s.ports.find((q) => q.name === name)!;
const nameRail = (n: string) => isTopName(n) || isBottomName(n);
/** Directions of a subckt's ports, name -> "in" / "out" / "inout" (rails included). */
function dirsOf(text: string, sub?: string): Record<string, string> {
  const p = parseSpice(text);
  const name = sub ?? defaultSubckt(p, null);
  const sc = name === "" ? p.top : p.subckts.find((s) => s.name === name)!;
  return Object.fromEntries([...portDirections(p, sc, nameRail)].map(([k, v]) => [k, v.dir]));
}

/** xschem flat export of a 5T OTA: a commented header and pin directions. */
const FLAT_OTA = `**.subckt t vbias vss vdd von vin vip
*.ipin vbias
*.iopin vss
*.iopin vdd
*.opin von
*.ipin vin
*.ipin vip
Xmn1 tail vbias vss vss sg13_lv_nmos w=3.78u l=1.04u ng=1
Xmn2 von vin tail vss sg13_lv_nmos w=3.06u l=0.52u ng=1
Xmn3 vop vip tail vss sg13_lv_nmos w=3.06u l=0.52u ng=1
Xmp4 von vop vdd vdd sg13_lv_pmos w=4.06u l=0.52u ng=1
Xmp5 vop vop vdd vdd sg13_lv_pmos w=4.06u l=0.52u ng=1
**.ends
`;

/** BAG's CDL for an inverter: PARAMS: defaults, `/` before the subckt name, *.PININFO, one-device wrapper chains. */
const BAG_INV = `.SUBCKT nmos4_standard B D G S PARAMS: l=130n w=400n nf=1
*.PININFO B:B D:B G:B S:B
MM0 D G S B sg13_lv_nmos l=l w='w*nf' ng=nf m=1
.ENDS
.SUBCKT pmos4_standard B D G S PARAMS: l=130n w=600n nf=1
*.PININFO B:B D:B G:B S:B
MM0 D G S B sg13_lv_pmos l=l w='w*nf' ng=nf m=1
.ENDS
.SUBCKT nmos4_standard_w80_l26_seg3 b d g s
*.PININFO b:B d:B g:B s:B
XN b d g s / nmos4_standard l=130n nf=3 w=400n
.ENDS
.SUBCKT pmos4_standard_w120_l26_seg3 b d g s
*.PININFO b:B d:B g:B s:B
XP b d g s / pmos4_standard l=130n nf=3 w=600n
.ENDS
.SUBCKT inverter in out VDD VSS
*.PININFO in:I out:O VDD:B VSS:B
XN VSS out in VSS / nmos4_standard_w80_l26_seg3
XP VDD out in VDD / pmos4_standard_w120_l26_seg3
.ENDS
`;

describe("declared port directions", () => {
  it("reads xschem *.ipin / *.opin / *.iopin comments and the **.subckt header of a flat netlist", () => {
    const p = parseSpice(FLAT_OTA);
    expect(p.subckts).toEqual([]);
    expect(p.top.ports).toEqual(["vbias", "vss", "vdd", "von", "vin", "vip"]); // header order
    expect(p.top.dirs).toEqual({ vbias: "in", vss: "inout", vdd: "inout", von: "out", vin: "in", vip: "in" });
  });

  it("takes the pin comments as the ports when there is no header, keeping their spelling and order", () => {
    const p = parseSpice("*.opin Vout\n*.ipin Vin\n*.ipin Vin\nM1 Vout Vin 0 0 nch\n");
    expect(p.top.ports).toEqual(["Vout", "Vin"]);
    expect(p.top.dirs).toEqual({ vout: "out", vin: "in" });
  });

  it("reads CDL *.PININFO inside the subckt it belongs to", () => {
    const p = parseSpice(".subckt a x y\n*.PININFO x:I y:O\nM1 y x 0 0 nch\n.ends\n.subckt b x y\n*.pininfo x:B y:b\nR1 x y 1k\n.ends\n");
    expect(p.subckts[0]!.dirs).toEqual({ x: "in", y: "out" });
    expect(p.subckts[1]!.dirs).toEqual({ x: "inout", y: "inout" });
    expect(p.top.dirs).toEqual({});
    expect(p.top.ports).toEqual([]);
  });

  it("uses declared directions for the drawn ports, marked as not inferred", () => {
    const s = build(FLAT_OTA, "");
    expect(s.ports.map((q) => q.name).sort()).toEqual(["vbias", "vin", "vip", "von"]); // vss / vdd are rails
    expect(port(s, "vbias")).toMatchObject({ dir: "in", inferred: false, side: "l" });
    expect(port(s, "von")).toMatchObject({ dir: "out", inferred: false, side: "r" });
    expect(port(s, "vin").dir).toBe("in");
    expect(port(s, "vip").dir).toBe("in");
    expect(s.rails.map((r) => r.net).sort()).toEqual(["vdd", "vss"]);
  });

  it("ignores a declaration that marks every pin bidirectional and infers instead", () => {
    const d = dirsOf(".subckt t in out vdd vss\n*.PININFO in:B out:B vdd:B vss:B\nM1 out in vss vss nch\nM2 out in vdd vdd pch\n.ends\n");
    expect(d).toEqual({ in: "in", out: "out", vdd: "inout", vss: "inout" });
  });
});

describe("inferred port directions", () => {
  it("gate-only -> in, driven drain -> out, supplies -> inout (5T OTA without declarations)", () => {
    const d = dirsOf(ota5tSpice);
    expect(d).toEqual({ inp: "in", inn: "in", out: "out", vb: "in", vdd: "inout", vss: "inout" });
    const s = build(ota5tSpice);
    for (const q of s.ports) expect(q.inferred).toBe(true);
    expect(port(s, "inp")).toMatchObject({ dir: "in", side: "l" });
    expect(port(s, "vb")).toMatchObject({ dir: "in", side: "l" });
    expect(port(s, "out")).toMatchObject({ dir: "out", side: "r" });
  });

  it("a diode-connected drain with only gates beside it is a bias input; a source or a mix is inout", () => {
    const d = dirsOf([
      ".subckt t ibias tail sw a b vdd vss",
      "M1 ibias ibias vss vss nch", // current-mirror reference: diode-connected, fed from outside
      "M2 a ibias vss vss nch",
      "M3 tail a vss vss nch", // tail is a bare drain -> out
      "M4 b tail vss vss nch",
      "M5 sw b vss vss nch", // sw: drain of M5 and source of M6 -> any drain wins
      "M6 vdd a sw vss nch",
      ".ends",
    ].join("\n"));
    expect(d["ibias"]).toBe("in");
    expect(d["tail"]).toBe("out");
    expect(d["sw"]).toBe("out");
    expect(d["a"]).toBe("out");
    expect(d["b"]).toBe("out");
  });

  it("a net on a source only, a mixed net, and an unconnected port are inout", () => {
    const d = dirsOf(".subckt t s g dm nc vdd vss\nM1 vdd g s vss nch\nM2 dm dm vdd vdd pch\nM3 vdd dm vss vss nch\nM4 vdd dm s vss nch\n.ends\n");
    expect(d["s"]).toBe("inout"); // sources of M1 and M4
    expect(d["g"]).toBe("in");
    expect(d["dm"]).toBe("in"); // diode-connected + gates
    expect(d["nc"]).toBe("inout");
  });

  it("capacitor plates and gate resistors are high impedance, a resistor into a drain is not", () => {
    const d = dirsOf(".subckt t a c r vdd vss\nR1 a g1 1k\nM1 vdd g1 vss vss nch\nC1 c g1 1p\nR2 r d1 1k\nM2 d1 g1 vss vss nch\n.ends\n");
    expect(d["a"]).toBe("in");
    expect(d["c"]).toBe("in");
    expect(d["r"]).toBe("inout");
  });

  it("instance pins take the directions of the instantiated subckt, declared or inferred", () => {
    const text = ".subckt inv a y vdd vss\nM1 y a vss vss nch\nM2 y a vdd vdd pch\n.ends\n.subckt buf2 i o vdd vss\nX1 i m vdd vss inv\nX2 m o vdd vss inv\nR1 o 0 1k\n.ends\n";
    expect(dirsOf(text, "buf2")).toEqual({ i: "in", o: "out", vdd: "inout", vss: "inout" });
    const s = build(text, "buf2");
    expect(port(s, "i").side).toBe("l");
    expect(port(s, "o").side).toBe("r");
  });
});

describe("flat netlists", () => {
  const FLAT = ota5tSpice.split("\n").filter((l) => !/^\.(subckt|ends)/i.test(l)).join("\n") + "\n";

  it("turns the dangling nets of a flat netlist without declarations into pins with inferred directions", () => {
    const s = build(FLAT, "");
    expect(s.ports.map((q) => q.name).sort()).toEqual(["inn", "inp", "vb"]);
    for (const q of s.ports) expect(q).toMatchObject({ dir: "in", inferred: true });
    expect(s.ports.find((q) => q.net === "out")).toBeUndefined(); // two drains: an internal node as far as the netlist says
  });

  it("gives a dangling drain an output pin on the right", () => {
    const s = build("M1 y a vss vss nch\nM3 z y vss vss nch\n", "");
    expect(port(s, "a")).toMatchObject({ dir: "in", side: "l", inferred: true });
    expect(port(s, "z")).toMatchObject({ dir: "out", side: "r", inferred: true });
    expect(s.ports.find((q) => q.net === "y")).toBeUndefined(); // two terminals: internal
  });

  it("keeps the declared pins when the header names them and adds no bulk-only nets", () => {
    const s = build(FLAT_OTA, "");
    expect(s.ports.map((q) => q.name).sort()).toEqual(["vbias", "vin", "vip", "von"]);
  });
});

describe("port symbols", () => {
  const body = { x: 0, y: 0, w: 50, h: 20 };
  it("points an input into the circuit and an output away from it, and draws inout as a hexagon", () => {
    const tip = (d: string) => d.match(/L(-?\d+(?:\.\d+)?) 10/g) ?? [];
    // left input: tip on the right border (the wire side); right output: tip on the right (outside)
    expect(tip(portShape({ body, side: "l", dir: "in" }).d)).toEqual(["L50 10"]);
    expect(tip(portShape({ body, side: "r", dir: "out" }).d)).toEqual(["L50 10"]);
    // right input / left output point left
    expect(tip(portShape({ body, side: "r", dir: "in" }).d)).toEqual(["L0 10"]);
    expect(tip(portShape({ body, side: "l", dir: "out" }).d)).toEqual(["L0 10"]);
    const hex = portShape({ body, side: "l", dir: "inout" });
    expect(hex.d.startsWith("M0 10")).toBe(true);
    expect(hex.d).toContain("L50 10");
    expect(hex.anchor).toBe("middle");
  });

  it("renders one symbol per direction with a tooltip, and a muted marker only for inferred ones", () => {
    const text = ".subckt t a y b vdd vss\n*.PININFO a:I y:O b:B\nM1 y a vss vss nch\nM2 y a vdd vdd pch\nM3 vdd a b vss nch\nM4 vdd b vss vss nch\n.ends\n";
    const s = build(text);
    const { container } = render(<svg><SchematicSvg s={s} c={LIGHT} hotNet={null} selected={null} /></svg>);
    const g = (n: string) => container.querySelector(`[data-port="${n}"]`)!;
    expect(g("a").getAttribute("data-port-dir")).toBe("in");
    expect(g("y").getAttribute("data-port-dir")).toBe("out");
    expect(g("b").getAttribute("data-port-dir")).toBe("inout");
    expect(g("a").querySelector("title")!.textContent).toBe("a: input (declared)");
    expect(g("b").querySelector("title")!.textContent).toBe("b: inout (declared)");
    expect(container.querySelectorAll("[data-port-marker]")).toHaveLength(0);
    // the three outlines differ
    const paths = ["a", "y", "b"].map((n) => g(n).querySelector("path")!.getAttribute("d")!.replace(/-?\d+(\.\d+)?/g, "#"));
    expect(new Set(paths).size).toBe(2); // in-left and out-right share the rightward pentagon; the hexagon differs
    expect(portTitle({ name: "x", dir: "in", inferred: true })).toBe("x: input (inferred from the connections)");
    expect(PORT_DIR_WORD.inout).toBe("inout");

    const s2 = build(ota5tSpice);
    const r2 = render(<svg><SchematicSvg s={s2} c={LIGHT} hotNet={null} selected={null} /></svg>);
    expect(r2.container.querySelectorAll("[data-port-inferred]")).toHaveLength(4);
    expect(r2.container.querySelectorAll("[data-port-marker]")).toHaveLength(4);
    expect(r2.container.querySelector('[data-port="out"] title')!.textContent).toBe("out: output (inferred from the connections)");
  });

  it("places inputs on the left and outputs on the right", () => {
    const s = build(FLAT_OTA, "");
    expect(port(s, "von").side).toBe("r");
    expect(port(s, "vbias").side).toBe("l");
    // the differential pair is drawn mirrored: the input whose gate faces right sits on the right
    expect([port(s, "vin").side, port(s, "vip").side].sort()).toEqual(["l", "r"]);
    const left = s.ports.filter((q) => q.side === "l"), right = s.ports.filter((q) => q.side === "r");
    for (const q of left) expect(q.body.x + q.body.w).toBeLessThan(Math.min(...s.devices.map((d) => d.body.x)));
    for (const q of right) expect(q.body.x).toBeGreaterThan(Math.max(...s.devices.map((d) => d.body.x + d.body.w)));
  });
});

describe("BAG CDL", () => {
  it("takes `/` as the separator before the subckt name and PARAMS: defaults as parameters, never as ports or nets", () => {
    const p = parseSpice(BAG_INV);
    const prim = p.subckts.find((s) => s.name === "nmos4_standard")!;
    expect(prim.ports).toEqual(["B", "D", "G", "S"]);
    expect(prim.params).toEqual({ l: "130n", w: "400n", nf: "1" });
    const wrap = p.subckts.find((s) => s.name === "nmos4_standard_w80_l26_seg3")!;
    expect(wrap.devices[0]).toMatchObject({ name: "XN", nodes: ["b", "d", "g", "s"], model: "nmos4_standard", params: { l: "130n", nf: "3", w: "400n" } });
    const inv = p.subckts.find((s) => s.name === "inverter")!;
    expect(inv.devices[0]).toMatchObject({ nodes: ["VSS", "out", "in", "VSS"], model: "nmos4_standard_w80_l26_seg3", params: {} });
    expect(inv.dirs).toEqual({ in: "in", out: "out", vdd: "inout", vss: "inout" });
    for (const s of p.subckts) for (const d of s.devices) expect(d.nodes).not.toContain("/");
  });

  it("sees through one-device wrapper chains to the primitive, mapping the nets onto its terminals", () => {
    const p = parseSpice(BAG_INV);
    const inv = p.subckts.find((s) => s.name === "inverter")!;
    const xn = unwrap(inv.devices[0]!, p), xp = unwrap(inv.devices[1]!, p);
    expect(xn).toMatchObject({ name: "XN", letter: "M", model: "sg13_lv_nmos", nodes: ["out", "in", "VSS", "VSS"], params: { l: "130n", w: "400n", nf: "3", m: "1" } });
    expect(xp).toMatchObject({ name: "XP", letter: "M", model: "sg13_lv_pmos", nodes: ["out", "in", "VDD", "VDD"] });
    expect(classify(inv.devices[0]!, p)).toBe("nmos");
    expect(classify(inv.devices[1]!, p)).toBe("pmos");
    // a wrapper around two devices, or one whose leaf touches an internal net, stays a box
    const two = parseSpice(".subckt w a b\nR1 a m 1k\nR2 m b 1k\n.ends\n.subckt one a b\nR1 a m 1k\n.ends\nX1 x y w\nX2 x y one\n");
    expect(classify(two.top.devices[0]!, two)).toBe("sub");
    expect(classify(two.top.devices[1]!, two)).toBe("sub");
  });

  it("draws the inverter as an NMOS and a PMOS with a declared input on the left and output on the right", () => {
    const p = parseSpice(BAG_INV);
    expect(defaultSubckt(p, null)).toBe("inverter");
    const s = buildSchematic(p, "inverter");
    expect(s.devices.map((d) => [d.id, d.type])).toEqual([["XP", "pmos"], ["XN", "nmos"]]);
    expect(Object.keys(s.nets).sort()).toEqual(["in", "out", "vdd", "vss"]);
    expect(s.topRails).toEqual(["vdd"]);
    expect(s.bottomRails).toEqual(["vss"]);
    expect(port(s, "in")).toMatchObject({ dir: "in", inferred: false, side: "l" });
    expect(port(s, "out")).toMatchObject({ dir: "out", inferred: false, side: "r" });
    const xn = s.devices.find((d) => d.id === "XN")!;
    expect(xn.pins.find((q) => q.term === "G")!.net).toBe("in");
    expect(xn.pins.find((q) => q.term === "D")!.net).toBe("out");
    expect(xn.label.lines).toEqual(["XN", "400n/130n", "nf=3 m=1"]);
    expect(xn.bulkTied).toBe(true);
  });

  it("infers the primitive's own port directions when its PININFO says B for everything", () => {
    expect(dirsOf(BAG_INV, "nmos4_standard")).toEqual({ b: "inout", d: "out", g: "in", s: "inout" });
    expect(dirsOf(BAG_INV, "nmos4_standard_w80_l26_seg3")).toEqual({ b: "inout", d: "out", g: "in", s: "inout" });
  });
});
