import { buildSchematic, type Schematic } from "../lib/schematic";
import { classify, hasBodyPin, parseSpice, terminalCount } from "../lib/spice";

/** An xschem export for IHP: 3-terminal rppd (P M body), 2-terminal cap_cmim, 3-terminal cap_rfcmim, and an rppd called with two nodes. */
const OTA = `** sch_path: ota-5t_2.sch
**.subckt ota-5t_2 ibias_20u vdd vss vinp vinn vout
XM5 net1 ibias_20u vss vss sg13_lv_nmos w=0.5u l=5u ng=1 m=1
XM4 vout gate_p vdd vdd sg13_lv_pmos w=1.5u l=5u ng=1 m=1
XM1 gate_p vinp net1 vss sg13_lv_nmos w=2u l=5u ng=1 m=1
XM2 vout vinn net1 vss sg13_lv_nmos w=2u l=5u ng=1 m=1
XM3 gate_p gate_p vdd vdd sg13_lv_pmos w=1.5u l=5u ng=1 m=1
XM6 ibias_20u ibias_20u vss vss sg13_lv_nmos w=2.5u l=5u ng=5 m=1
XC1 vout net2 cap_cmim w=7.0e-6 l=7.0e-6 m=1 mm_ok=1
XR1 net2 net3 vss rppd w=1e-6 l=5e-6 m=3 b=0 mm_ok=1
XC2 net3 vss vss cap_rfcmim w=10.0e-6 l=10.0e-6 wfeed=5.0e-6 mm_ok=1
XR2 net3 vss rppd w=1e-6 l=5e-6 m=3 b=0 mm_ok=1
**.ends
.end
`;

const dev = (s: Schematic, id: string) => s.devices.find((d) => d.id === id)!;

describe("resistor / capacitor terminal counts", () => {
  it("knows the PDK models' pin counts, independent of the netlist line", () => {
    expect(terminalCount("rppd")).toBe(3);
    expect(terminalCount("rsil")).toBe(3);
    expect(terminalCount("rhigh")).toBe(3);
    expect(terminalCount("cap_rfcmim")).toBe(3);
    expect(terminalCount("cap_cmim")).toBe(2);
    expect(terminalCount("sky130_fd_pr__res_xhigh_po_0p35")).toBe(3);
    expect(terminalCount("sky130_fd_pr__res_high_po_1p41")).toBe(3);
    expect(terminalCount("sky130_fd_pr__res_generic_po")).toBe(2);
    expect(terminalCount("sky130_fd_pr__cap_mim_m3_1")).toBe(2);
    expect(terminalCount("sky130_fd_pr__res_iso_pw")).toBeNull(); // a resistor the table does not know
    expect(terminalCount("sg13_lv_nmos")).toBeNull();
    expect(terminalCount(null)).toBeNull();
  });

  it("gives a body pin by model, falling back to the node count for unknown models", () => {
    const p = parseSpice(OTA);
    const by = Object.fromEntries(p.top.devices.map((d) => [d.name, d]));
    expect(hasBodyPin(by["XR1"]!)).toBe(true); // rppd with P M body
    expect(hasBodyPin(by["XR2"]!)).toBe(false); // rppd called with two nodes: no body net to connect
    expect(hasBodyPin(by["XC2"]!)).toBe(true); // cap_rfcmim c0 c1 bn
    expect(hasBodyPin(by["XC1"]!)).toBe(false); // cap_cmim
    expect(hasBodyPin({ letter: "X", model: "cap_cmim", nodes: ["a", "b", "c"] })).toBe(false); // a 2-terminal model ignores a third node
    expect(hasBodyPin({ letter: "X", model: "sky130_fd_pr__res_iso_pw", nodes: ["a", "b", "c"] })).toBe(true); // unknown model: 3 nodes
    expect(hasBodyPin({ letter: "X", model: "sky130_fd_pr__res_iso_pw", nodes: ["a", "b"] })).toBe(false);
    expect(hasBodyPin({ letter: "R", model: null, nodes: ["a", "b", "c"] })).toBe(false); // a plain R card
    expect(classify(by["XR1"]!, p)).toBe("res");
    expect(classify(by["XC2"]!, p)).toBe("cap");
  });
});

describe("3-terminal symbols in the schematic", () => {
  const s = buildSchematic(parseSpice(OTA), "");

  it("draws the body pin on the side border, mid-height, and keeps 2-terminal devices as they were", () => {
    for (const id of ["XR1", "XC2"]) {
      const d = dev(s, id);
      const b = d.pins.find((q) => q.term === "B");
      expect(b, id).toBeDefined();
      expect(d.pins).toHaveLength(3);
      expect(b!.net).toBe("vss");
      expect(b!.y).toBe(d.body.y + 30);
      expect(b!.x).toBe(d.body.x); // always the left border: the label sits on the right
      expect(b!.dir).toBe("l");
      expect(d.mirror).toBe(false); // two-terminal symbols are never drawn mirrored
      expect(b!.x % 10 === 0 && b!.y % 10 === 0, "on the routing grid").toBe(true);
    }
    expect(dev(s, "XR2").pins.map((q) => q.term)).toEqual(["1", "2"]);
    expect(dev(s, "XC1").pins.map((q) => q.term)).toEqual(["1", "2"]);
  });

  it("connects the body net like any other pin: it belongs to the net and is wired or flagged, never dangling", () => {
    for (const id of ["XR1", "XC2"]) {
      const b = dev(s, id).pins.find((q) => q.term === "B")!;
      expect(s.nets["vss"]).toContain(b.id);
      expect(b.routed || b.flag, `${id} body pin connected`).toBe(true);
      if (b.flag) expect(s.flags.some((f) => f.net === "vss" && f.x === b.x && f.y === b.y)).toBe(true);
    }
  });
});
