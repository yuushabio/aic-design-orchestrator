import ota5tSpice from "../../../tests/fixtures/xschem/ota5t.spice?raw";
import alignOta from "../../../tests/fixtures/align/ota.sp?raw";
import ihpOta5t from "../../../tests/fixtures/align/ihp_ota5t.sp?raw";
import rcAmp from "../../../tests/fixtures/spice/rc_amp.sp?raw";
import magicalOta1 from "../../../tests/fixtures/magical/ota1.sp?raw";
import { buildSchematic, isBottomName, isTopName, rectsOverlap, type Schematic } from "../lib/schematic";
import { classify, defaultSubckt, mosPolarity, parseSpice, primitiveOf } from "../lib/spice";

const FILES: Record<string, string> = {
  "xschem/ota5t.spice": ota5tSpice, "align/ota.sp": alignOta, "align/ihp_ota5t.sp": ihpOta5t, "spice/rc_amp.sp": rcAmp, "magical/ota1.sp": magicalOta1,
};
const fx = (p: string): string => FILES[p]!;

function build(text: string, sub?: string): Schematic {
  const p = parseSpice(text);
  return buildSchematic(p, sub ?? defaultSubckt(p, null));
}
const byId = (s: Schematic, id: string) => s.devices.find((d) => d.id === id)!;

const FIXTURES: Array<[string, string?]> = [
  ["xschem/ota5t.spice"], ["align/ota.sp"], ["align/ihp_ota5t.sp"], ["spice/rc_amp.sp", "cs_amp"], ["spice/rc_amp.sp", ""], ["magical/ota1.sp"],
];

describe("spice parser", () => {
  it("handles continuation lines, comments and params", () => {
    const p = parseSpice("* title\n.subckt t a b\nR1 a b\n+ 10k $ trailing\nM1 d g s b nch w = 1u\n+ l=0.1u ; note\n.ends t\n");
    expect(p.subckts).toHaveLength(1);
    const [r, m] = p.subckts[0]!.devices;
    expect(r!.value).toBe("10k");
    expect(r!.card).toContain("10k");
    expect(m!.params).toEqual({ w: "1u", l: "0.1u" });
    expect(m!.line).toBe(5);
    expect(m!.model).toBe("nch");
    expect(p.subckts[0]!.ports).toEqual(["a", "b"]);
  });

  it("classifies M, X-MOS models, passives and subckt instances", () => {
    const p = parseSpice(`.subckt cell a b\n.ends\nM1 d g s b pch\nXM2 d g s b sg13_lv_nmos w=1u\nXM3 d g s b sky130_fd_pr__pfet_01v8\nXM4 d g s b n\nXM5 d g s b nch_lvt\nX6 a b cell\nR1 a b 1\nC1 a b 1\nL1 a b 1\nV1 a 0 1\nI1 a 0 1\nD1 a b dm\nQ1 c b e npn\nQ2 c b e pnp\n.model nm nmos\nM7 d g s b nm\n`);
    const kinds = p.top.devices.map((d) => classify(d, p));
    expect(kinds).toEqual(["pmos", "nmos", "pmos", "nmos", "nmos", "sub", "res", "cap", "ind", "vsrc", "isrc", "diode", "npn", "pnp", "nmos"]);
    expect(mosPolarity("nfet_01v8")).toBe("n");
    expect(mosPolarity("inv")).toBeNull();
  });

  it("picks the design top, else the uninstantiated subckt", () => {
    const p = parseSpice(fx("spice/rc_amp.sp"));
    expect(defaultSubckt(p, "bias")).toBe("bias");
    expect(defaultSubckt(p, null)).toBe(""); // top-level devices exist
    const q = parseSpice(".subckt a x\nM1 x x x x n\n.ends\n.subckt b y\nXa y a\n.ends\n");
    expect(defaultSubckt(q, null)).toBe("b");
    expect(defaultSubckt(q, "A")).toBe("a");
  });
});

describe("rail detection", () => {
  it("matches supply and ground names", () => {
    for (const n of ["vdd", "VCC", "avdd", "vdda", "VDD!"]) expect(isTopName(n)).toBe(true);
    for (const n of ["0", "vss", "GND", "agnd", "vssa"]) expect(isBottomName(n)).toBe(true);
    for (const n of ["out", "tail", "vbias", "n1"]) { expect(isTopName(n)).toBe(false); expect(isBottomName(n)).toBe(false); }
  });

  it("places supply on top, ground at the bottom", () => {
    const s = build(fx("xschem/ota5t.spice"));
    const top = s.rails.find((r) => r.net === "vdd")!, bot = s.rails.find((r) => r.net === "vss")!;
    expect(top.side).toBe("top");
    expect(bot.side).toBe("bottom");
    expect(top.y).toBeLessThan(Math.min(...s.devices.map((d) => d.body.y)));
    expect(bot.y).toBeGreaterThan(Math.max(...s.devices.map((d) => d.body.y + d.body.h)));
  });

  it("detects an unnamed supply from the PMOS sources", () => {
    const s = build(".subckt t i o\nM1 o i p1 p1 pch\nM2 o2 i p1 p1 pch\nM3 o i q1 q1 nch\nM4 o2 i q1 q1 nch\n.ends\n");
    expect(s.topRails).toEqual(["p1"]);
    expect(s.bottomRails).toEqual(["q1"]);
  });
});

describe("placement", () => {
  it("puts PMOS above NMOS, ordered by distance from the rails", () => {
    const s = build(fx("xschem/ota5t.spice"));
    const y = (id: string) => byId(s, id).body.y;
    expect(y("XM3")).toBe(y("XM4"));
    expect(y("XM3")).toBeLessThan(y("XM1"));
    expect(y("XM1")).toBe(y("XM2"));
    expect(y("XM1")).toBeLessThan(y("XM5")); // tail is next to ground
  });

  it("detects symmetric pairs and mirrors them around the axis", () => {
    const s = build(fx("xschem/ota5t.spice"));
    const pairs = s.pairs.map((p) => `${p.kind}:${[p.a, p.b].sort().join("+")}`).sort();
    expect(pairs).toEqual(["diff:XM1+XM2", "mirror:XM3+XM4"]);
    const m1 = byId(s, "XM1"), m2 = byId(s, "XM2");
    expect(m1.anchor + m2.anchor).toBe(0);
    expect(m1.mirror).not.toBe(m2.mirror);
    // diff pair: gates outward, mirror: gates inward
    expect(m1.pins.find((p) => p.term === "G")!.x).toBeLessThan(m1.anchor);
    expect(m2.pins.find((p) => p.term === "G")!.x).toBeGreaterThan(m2.anchor);
    const m3 = byId(s, "XM3"), m4 = byId(s, "XM4");
    expect(m3.pins.find((p) => p.term === "G")!.x).toBeGreaterThan(m3.anchor);
    expect(m4.pins.find((p) => p.term === "G")!.x).toBeLessThan(m4.anchor);
    // the diode-connected reference is on the left and above its partner branch
    expect(m3.anchor).toBeLessThan(m4.anchor);
    expect(m1.anchor).toBeLessThan(m2.anchor);
  });

  it("does not pair devices with different parameters", () => {
    const s = build(".subckt t a b o vdd vss\nM1 o a vss vss nch w=1u\nM2 o2 b vss vss nch w=2u\n.ends\n");
    expect(s.pairs).toEqual([]);
  });

  it("is deterministic", () => {
    for (const [f, sub] of FIXTURES) {
      const a = build(fx(f), sub), b = build(fx(f), sub);
      expect(JSON.stringify(a)).toBe(JSON.stringify(b));
    }
  });

  it("never overlaps device symbols or their labels", () => {
    for (const [f, sub] of FIXTURES) {
      const s = build(fx(f), sub);
      expect(s.devices.length).toBeGreaterThan(0);
      for (let i = 0; i < s.devices.length; i++) {
        for (let j = i + 1; j < s.devices.length; j++) {
          const a = s.devices[i]!, b = s.devices[j]!;
          expect(rectsOverlap(a.body, b.body), `${f}: ${a.id}/${b.id} bodies`).toBe(false);
          if (a.labelBox) expect(rectsOverlap(a.labelBox, b.body), `${f}: label ${a.id} vs ${b.id}`).toBe(false);
          if (b.labelBox) expect(rectsOverlap(b.labelBox, a.body), `${f}: label ${b.id} vs ${a.id}`).toBe(false);
          if (a.labelBox && b.labelBox) expect(rectsOverlap(a.labelBox, b.labelBox), `${f}: labels ${a.id}/${b.id}`).toBe(false);
        }
      }
      for (let i = 0; i < s.ports.length; i++) for (let j = i + 1; j < s.ports.length; j++) expect(rectsOverlap(s.ports[i]!.body, s.ports[j]!.body)).toBe(false);
    }
  });

  it("does not overlap on a larger generated netlist", () => {
    let t = ".subckt big in out vdd vss\n";
    for (let i = 0; i < 24; i++) t += `MN${i} n${i + 1} n${i} vss vss nch w=1u l=0.1u\nMP${i} n${i + 1} n${i} vdd vdd pch w=2u l=0.1u\nR${i} n${i} n${i + 1} 1k\n`;
    t += "Rin in n0 1\nRout n24 out 1\n.ends\n";
    const s = build(t);
    expect(s.devices).toHaveLength(24 * 3 + 2);
    for (let i = 0; i < s.devices.length; i++) for (let j = i + 1; j < s.devices.length; j++) expect(rectsOverlap(s.devices[i]!.body, s.devices[j]!.body)).toBe(false);
  });

  it("puts inputs on the left and outputs on the right", () => {
    const s = build(fx("align/ihp_ota5t.sp"));
    const side = (n: string) => s.ports.find((p) => p.name === n)!.side;
    expect(side("inp")).toBe("l");
    expect(side("vb")).toBe("l");
    expect(side("out")).toBe("r");
    expect(side("inn")).toBe("r"); // the mirrored half of the pair faces right
    expect(s.ports.find((p) => p.name === "vdd")).toBeUndefined();
  });
});

describe("wiring", () => {
  it("uses orthogonal wires only, ends them on pins, and keeps nets apart", () => {
    const s = build(fx("align/ihp_ota5t.sp"));
    for (const segs of Object.values(s.wires)) for (const [x1, y1, x2, y2] of segs) expect(x1 === x2 || y1 === y2).toBe(true);
    // every routed pin lies on a wire of its net
    for (const d of s.devices) for (const p of d.pins) if (p.routed) {
      const segs = s.wires[p.net] ?? [];
      expect(segs.some(([x1, y1, x2, y2]) => p.x >= Math.min(x1, x2) && p.x <= Math.max(x1, x2) && p.y >= Math.min(y1, y2) && p.y <= Math.max(y1, y2)), `${d.id}.${p.term}`).toBe(true);
    }
    // no two nets share a collinear stretch
    const nets = Object.keys(s.wires);
    for (let i = 0; i < nets.length; i++) for (let j = i + 1; j < nets.length; j++) {
      for (const a of s.wires[nets[i]!]!) for (const b of s.wires[nets[j]!]!) {
        const horiz = a[1] === a[3] && b[1] === b[3] && a[1] === b[1];
        const vert = a[0] === a[2] && b[0] === b[2] && a[0] === b[0];
        if (horiz) expect(Math.min(a[2], b[2]) > Math.max(a[0], b[0])).toBe(false);
        if (vert) expect(Math.min(a[3], b[3]) > Math.max(a[1], b[1])).toBe(false);
      }
    }
  });

  it("adds junction dots on T joints", () => {
    const s = build(fx("xschem/ota5t.spice"));
    expect(s.dots.length).toBeGreaterThan(0);
    for (const d of s.dots) expect(s.wires[d.net]).toBeDefined();
  });

  it("falls back to net labels for nets that cannot be wired short", () => {
    const s = build(fx("spice/rc_amp.sp"), "cs_amp");
    expect(s.flags.every((f) => s.netNames[f.net] !== undefined)).toBe(true);
    const x = byId(s, "Xb");
    expect(x.type).toBe("sub");
    expect(x.boxPins!.map((b) => b.text).sort()).toEqual(["vbn", "vdd", "vss"]);
  });

  it("draws the subckt definition's pin names on instances", () => {
    const s = build(fx("spice/rc_amp.sp"), "");
    expect(byId(s, "Xamp").boxPins!.some((b) => b.text === "in")).toBe(true);
    // sources between the rails stand in their own column
    expect(byId(s, "V1").row).toBe(-1);
  });
});

describe("PDK primitives called as subckts", () => {
  const types = (text: string) => { const p = parseSpice(text); return p.top.devices.map((d) => classify(d, p)); };

  it("draws IHP SG13G2 resistors, capacitors, BJTs and diodes with their symbols, not as blocks", () => {
    expect(types([
      "XR1 a b sub! rsil w=0.5u l=10u", "XR2 a b sub! rppd w=0.5u l=5u", "XR3 a b sub! rhigh w=0.5u l=5u",
      "XC1 a b cap_cmim w=10u l=10u", "XC2 a b sub! cap_rfcmim w=10u l=10u",
      "XQ1 c b e npn13G2 Nx=1", "XQ2 c b e sub! pnpMPA", "XD1 a k dantenna", "XL1 a b inductor2",
    ].join("\n"))).toEqual(["res", "res", "res", "cap", "cap", "npn", "pnp", "diode", "ind"]);
  });

  it("draws SKY130 resistors, capacitors, diodes and BJTs with their symbols", () => {
    expect(types([
      "XR1 a b gnd sky130_fd_pr__res_high_po_0p35 w=0.35 l=10", "XR2 a b gnd sky130_fd_pr__res_xhigh_po_1p41 w=1.41 l=10",
      "XR3 a b sky130_fd_pr__res_generic_pd w=1 l=1",
      "XC1 a b sky130_fd_pr__cap_mim_m3_1 w=10 l=10", "XC2 a b sky130_fd_pr__cap_mim_m3_2 w=10 l=10", "XC3 a b gnd sky130_fd_pr__cap_vpp_11p5x11p7_m1m2m3m4_shield",
      "XD1 a k sky130_fd_pr__diode_pw2nd_05v5", "XQ1 c b e gnd sky130_fd_pr__npn_05v5_W1p00L1p00", "XQ2 c b e gnd sky130_fd_pr__pnp_05v5_W3p40L3p40",
    ].join("\n"))).toEqual(["res", "res", "res", "cap", "cap", "cap", "diode", "npn", "pnp"]);
  });

  it("keeps plain SPICE cards and MOS devices as before", () => {
    expect(types("R1 a b 1k\nC1 a b 1p\nL1 a b 1n\nD1 a b dm\nV1 a 0 1\nI1 a 0 1u\nQ1 c b e npn\nXM1 d g s b sg13_lv_nmos\nXM2 d g s b sky130_fd_pr__pfet_01v8"))
      .toEqual(["res", "cap", "ind", "diode", "vsrc", "isrc", "npn", "nmos", "pmos"]);
  });

  it("keeps a subckt the netlist defines itself as a hierarchical block, and unknown models too", () => {
    expect(types(".subckt rsil a b c\n.ends\nXR1 a b c rsil\nX2 a b mycell")).toEqual(["sub", "sub"]);
    expect(types("XR1 a rsil")).toEqual(["sub"]); // too few nodes for a resistor
  });

  it("uses a .model declaration's type for X calls", () => {
    expect(types(".model rmod r\n.model cmod c\nXR1 a b rmod\nXC1 a b cmod")).toEqual(["res", "cap"]);
    expect(primitiveOf("RSIL")).toBe("res");
    expect(primitiveOf("inv")).toBeNull();
  });

  it("puts the two pins of a primitive on the symbol's terminals and wires them", () => {
    const s = build(".subckt t in out vdd vss\nXR1 in n1 vss rsil w=0.5u l=10u\nXC1 n1 out cap_cmim w=10u l=10u\nXR2 out vss vss rppd w=0.5u l=5u\nR3 vdd out 1k\n.ends\n");
    for (const id of ["XR1", "XC1", "XR2"]) {
      const d = byId(s, id);
      expect(d.type === "res" || d.type === "cap").toBe(true);
      const ends = d.pins.filter((p) => p.term !== "B");
      expect(ends).toHaveLength(2);
      expect(d.pins).toHaveLength(id === "XC1" ? 2 : 3); // rsil / rppd carry a body (substrate) pin, cap_cmim does not
      expect(ends.map((p) => p.x)).toEqual([d.body.x + 10, d.body.x + 10]);
      expect(ends.map((p) => p.y).sort((a, b) => a - b)).toEqual([d.body.y, d.body.y + 60]);
      for (const p of d.pins) {
        const segs = s.wires[p.net] ?? [];
        expect(segs.some(([x1, y1, x2, y2]) => p.x >= Math.min(x1, x2) && p.x <= Math.max(x1, x2) && p.y >= Math.min(y1, y2) && p.y <= Math.max(y1, y2)) || s.flags.some((f) => f.x === p.x && f.y === p.y) || s.rails.some((r) => r.net === p.net && r.y === p.y)).toBe(true);
      }
    }
    expect(byId(s, "XR1").pins.map((p) => p.net).sort()).toEqual(["in", "n1", "vss"]);
    expect(byId(s, "XC1").label.lines).toEqual(["XC1", "cap_cmim", "10u/10u"]);
  });
});
