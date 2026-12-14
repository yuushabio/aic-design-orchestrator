import { addDevice, addPort, deleteDevice, detectDialect, editDevice, formatCard, removePort, renameNet, setPortDir, uniqueDeviceName, uniqueNetName } from "../lib/netlistEdit";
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

const CDL = `*.BIPOLAR
.SUBCKT nmos4_standard B D G S PARAMS: l=130n w=400n nf=1
*.PININFO B:B D:B G:B S:B
MM0 D G S B sg13_lv_nmos l=l w='w*nf' ng=nf m=1
.ENDS

.SUBCKT aicdo_inv_ihp in out VDD VSS
*.PININFO in:I out:O VDD:B VSS:B
XN VSS out in VSS / nmos4_standard l=130n nf=2 w=400n
XP VDD out in VDD / pmos4_standard l=130n nf=2 w=600n
.ENDS
`;

const sub = (text: string, name: string) => parseSpice(text).subckts.find((s) => s.name === name)!;
const dev = (text: string, scope: string, name: string) => sub(text, scope).devices.find((d) => d.name === name)!;
const lines = (t: string) => t.split("\n");

describe("netlistEdit: device cards (xschem SPICE)", () => {
  it("detects the dialect", () => {
    expect(detectDialect(OTA)).toBe("spice");
    expect(detectDialect(CDL)).toBe("cdl");
  });

  it("changes a parameter on one line and leaves the rest byte for byte", () => {
    const out = editDevice(OTA, "ota5t", "XM5", { params: { w: "12u" } });
    const a = lines(OTA), b = lines(out);
    expect(b.length).toBe(a.length);
    a.forEach((l, i) => { if (i !== 6) expect(b[i]).toBe(l); });
    expect(b[6]).toBe("XM5 tail vb vss vss sg13_lv_nmos w=12u l=1u ng=4 m=1");
    expect(dev(out, "ota5t", "XM5").params["w"]).toBe("12u");
  });

  it("is stable: the same value again changes nothing, and the parse survives the round trip", () => {
    const once = editDevice(OTA, "ota5t", "XM5", { params: { w: "12u" }, model: "sg13_lv_nmos" });
    expect(editDevice(once, "ota5t", "XM5", { params: { w: "12u" }, model: "sg13_lv_nmos" })).toBe(once);
    const p1 = parseSpice(once), p2 = parseSpice(editDevice(once, "ota5t", "XM5", {}));
    expect(p2.subckts[0]!.devices.map((d) => d.card)).toEqual(p1.subckts[0]!.devices.map((d) => d.card));
  });

  it("adds, removes and matches parameters case-insensitively; renames keep the letter", () => {
    let out = editDevice(OTA, "ota5t", "XM1", { params: { NG: "3", m: null, mult: "2" } });
    expect(lines(out)[2]).toBe("XM1 n1 inp tail vss sg13_lv_nmos w=4u l=0.5u ng=3 mult=2");
    out = editDevice(out, "ota5t", "XM1", { name: "XMin1", model: "sg13_hv_nmos" });
    expect(lines(out)[2]).toBe("XMin1 n1 inp tail vss sg13_hv_nmos w=4u l=0.5u ng=3 mult=2");
    expect(() => editDevice(OTA, "ota5t", "XM1", { name: "M1" })).toThrow(/letter/);
    expect(() => editDevice(OTA, "ota5t", "XM9", {})).toThrow(/no device/);
  });

  it("changes single terminals and whole node lists", () => {
    let out = editDevice(OTA, "ota5t", "XM5", { nodeAt: { 1: "vbias" } });
    expect(lines(out)[6]).toBe("XM5 tail vbias vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1");
    out = editDevice(out, "ota5t", "XM5", { nodes: ["a", "b", "c", "d"] });
    expect(lines(out)[6]).toBe("XM5 a b c d sg13_lv_nmos w=8u l=1u ng=4 m=1");
    expect(() => editDevice(OTA, "ota5t", "XM5", { nodes: ["a"] })).toThrow(/terminals/);
  });

  it("keeps continuation lines, inline comments and the surrounding lines", () => {
    const text = `* amp
.subckt amp a b vdd vss
R1 a b 10k $ load
XM1 a b vss vss sg13_lv_nmos w=4u
+ l=0.5u ; long
* a comment between devices
C1 a vss 1p
.ends
`;
    let out = editDevice(text, "amp", "XM1", { params: { l: "1u", w: "5u" } });
    expect(lines(out)[3]).toBe("XM1 a b vss vss sg13_lv_nmos w=5u");
    expect(lines(out)[4]).toBe("+ l=1u ; long");
    out = editDevice(out, "amp", "R1", { value: "22k" });
    expect(lines(out)[2]).toBe("R1 a b 22k $ load");
    out = editDevice(out, "amp", "C1", { value: null, params: { c: "2p" } });
    expect(lines(out)[6]).toBe("C1 a vss c=2p");
    expect(lines(out)[5]).toBe("* a comment between devices");
    expect(parseSpice(out).subckts[0]!.devices.map((d) => d.name)).toEqual(["R1", "XM1", "C1"]);
  });

  it("deletes a card with its continuations and adds a card before .ends", () => {
    const text = OTA.replace("XM5 tail vb vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1", "XM5 tail vb vss vss sg13_lv_nmos\n+ w=8u l=1u ng=4 m=1");
    let out = deleteDevice(text, "ota5t", "XM5");
    expect(lines(out)).toHaveLength(lines(OTA).length - 1);
    expect(sub(out, "ota5t").devices.map((d) => d.name)).toEqual(["XM1", "XM2", "XM3", "XM4"]);
    const card = formatCard({ name: uniqueDeviceName(sub(out, "ota5t"), "XM"), letter: "X", nodes: ["out", "vb", "vdd", "vdd"], model: "sg13_lv_pmos", params: { w: "1u", l: "0.13u", ng: "1", m: "1" } }, "spice");
    expect(card).toBe("XM5 out vb vdd vdd sg13_lv_pmos w=1u l=0.13u ng=1 m=1");
    out = addDevice(out, "ota5t", card);
    expect(lines(out)[6]).toBe(card);
    expect(lines(out)[7]).toBe(".ends ota5t");
    expect(sub(out, "ota5t").devices).toHaveLength(5);
  });

  it("adds to a flat netlist at the end (or before .end) and picks fresh names", () => {
    const flat = "* top\nR1 a b 1k\n.end\n";
    expect(addDevice(flat, "", "C1 a b 1p")).toBe("* top\nR1 a b 1k\nC1 a b 1p\n.end\n");
    expect(addDevice("* top\nR1 a b 1k\n", "", "C1 a b 1p")).toBe("* top\nR1 a b 1k\nC1 a b 1p\n");
    const s = sub(OTA, "ota5t");
    expect(uniqueNetName(s)).toBe("net1");
    expect(uniqueNetName({ devices: [], ports: ["net1", "NET2"] })).toBe("net3");
    expect(uniqueDeviceName(s, "XM")).toBe("XM6");
    expect(uniqueDeviceName(s, "R")).toBe("R1");
  });
});

describe("netlistEdit: nets and ports (xschem SPICE)", () => {
  it("renames an internal net on every terminal that uses it", () => {
    const out = renameNet(OTA, "ota5t", "tail", "tail_n");
    const s = sub(out, "ota5t");
    expect(s.devices.map((d) => d.nodes[2])).toEqual(["tail_n", "tail_n", "vdd", "vdd", "vss"]);
    expect(s.devices[4]!.nodes[0]).toBe("tail_n");
    expect(s.ports).toEqual(["inp", "inn", "out", "vb", "vdd", "vss"]);
    expect(lines(out)[0]).toBe(lines(OTA)[0]);
  });

  it("renames a port in the header and its pin comment too", () => {
    const text = setPortDir(OTA, "ota5t", "vb", "in");
    const out = renameNet(text, "ota5t", "vb", "vbias");
    const s = sub(out, "ota5t");
    expect(s.ports).toEqual(["inp", "inn", "out", "vbias", "vdd", "vss"]);
    expect(s.dirs["vbias"]).toBe("in");
    expect(s.devices[4]!.nodes[1]).toBe("vbias");
    expect(out).not.toMatch(/\bvb\b/);
  });

  it("declares directions with *.ipin / *.opin / *.iopin and changes them in place", () => {
    let out = setPortDir(OTA, "ota5t", "out", "out");
    expect(lines(out)[2]).toBe("*.opin out");
    expect(sub(out, "ota5t").dirs["out"]).toBe("out");
    out = setPortDir(out, "ota5t", "inp", "in");
    expect(lines(out)[3]).toBe("*.ipin inp");
    out = setPortDir(out, "ota5t", "out", "inout");
    expect(lines(out)[2]).toBe("*.iopin out");
    expect(lines(out).filter((l) => /^\*\.\w*pin/.test(l))).toHaveLength(2);
    expect(sub(out, "ota5t").devices).toHaveLength(5);
  });

  it("adds and removes subckt ports", () => {
    let out = addPort(OTA, "ota5t", "en", "in");
    expect(lines(out)[1]).toBe(".subckt ota5t inp inn out vb vdd vss en");
    expect(lines(out)[2]).toBe("*.ipin en");
    expect(sub(out, "ota5t").ports).toContain("en");
    out = removePort(out, "ota5t", "en");
    expect(lines(out)[1]).toBe(".subckt ota5t inp inn out vb vdd vss");
    expect(out).not.toMatch(/\ben\b/);
    expect(out).toBe(OTA);
    const withParams = OTA.replace(".subckt ota5t inp inn out vb vdd vss", ".subckt ota5t inp inn out vb vdd vss params: w=1u");
    expect(lines(addPort(withParams, "ota5t", "en"))[1]).toBe(".subckt ota5t inp inn out vb vdd vss en params: w=1u");
  });

  it("handles a flat xschem netlist: header comment and pin comments", () => {
    const flat = `** sch_path: /tmp/inv.sch
**.subckt inv in out vdd vss
*.ipin in
*.opin out
XM1 out in vss vss sg13_lv_nmos w=1u l=0.13u
XM2 out in vdd vdd sg13_lv_pmos w=2u l=0.13u
**.ends
.end
`;
    let out = addPort(flat, "", "en", "in");
    expect(lines(out)[1]).toBe("**.subckt inv in out vdd vss en");
    expect(lines(out)[4]).toBe("*.ipin en");
    expect(parseSpice(out).top.ports).toEqual(["in", "out", "vdd", "vss", "en"]);
    out = renameNet(out, "", "in", "a");
    expect(lines(out)[1]).toBe("**.subckt inv a out vdd vss en");
    expect(lines(out)[2]).toBe("*.ipin a");
    expect(parseSpice(out).top.devices[0]!.nodes[1]).toBe("a");
    out = removePort(out, "", "en");
    expect(out).not.toMatch(/\ben\b/);
    out = setPortDir(out, "", "out", "inout");
    expect(lines(out)[3]).toBe("*.iopin out");
  });
});

describe("netlistEdit: CDL dialect", () => {
  it("edits a CDL instance card keeping the slash", () => {
    let out = editDevice(CDL, "aicdo_inv_ihp", "XN", { params: { nf: "4" }, model: "nmos4_svt" });
    expect(lines(out)[8]).toBe("XN VSS out in VSS / nmos4_svt l=130n nf=4 w=400n");
    const d = dev(out, "aicdo_inv_ihp", "XN");
    expect(d.model).toBe("nmos4_svt");
    expect(d.nodes).toEqual(["VSS", "out", "in", "VSS"]);
    out = editDevice(out, "aicdo_inv_ihp", "XN", { nodeAt: { 0: "gnd" } });
    expect(lines(out)[8]).toBe("XN gnd out in VSS / nmos4_svt l=130n nf=4 w=400n");
    out = editDevice(CDL, "nmos4_standard", "MM0", { params: { m: "2" } });
    expect(lines(out)[3]).toBe("MM0 D G S B sg13_lv_nmos l=l w='w*nf' ng=nf m=2");
  });

  it("writes new cards and directions in CDL form", () => {
    const card = formatCard({ name: "XC1", letter: "X", nodes: ["out", "VSS"], model: "cap_cmim", params: { w: "5u", l: "5u" } }, "cdl");
    expect(card).toBe("XC1 out VSS / cap_cmim w=5u l=5u");
    let out = addDevice(CDL, "aicdo_inv_ihp", card);
    expect(lines(out)[10]).toBe(card);
    expect(lines(out)[11]).toBe(".ENDS");
    expect(dev(out, "aicdo_inv_ihp", "XC1").model).toBe("cap_cmim");
    out = setPortDir(out, "aicdo_inv_ihp", "out", "inout");
    expect(lines(out)[7]).toBe("*.PININFO in:I out:B VDD:B VSS:B");
    out = addPort(out, "aicdo_inv_ihp", "en", "in");
    expect(lines(out)[6]).toBe(".SUBCKT aicdo_inv_ihp in out VDD VSS en");
    expect(lines(out)[7]).toBe("*.PININFO in:I out:B VDD:B VSS:B en:I");
    expect(sub(out, "aicdo_inv_ihp").dirs["en"]).toBe("in");
    expect(detectDialect(out)).toBe("cdl");
  });

  it("renames nets through header, PININFO and slash cards", () => {
    const out = renameNet(CDL, "aicdo_inv_ihp", "in", "inp");
    expect(lines(out)[6]).toBe(".SUBCKT aicdo_inv_ihp inp out VDD VSS");
    expect(lines(out)[7]).toBe("*.PININFO inp:I out:O VDD:B VSS:B");
    expect(lines(out)[8]).toBe("XN VSS out inp VSS / nmos4_standard l=130n nf=2 w=400n");
    expect(lines(out)[9]).toBe("XP VDD out inp VDD / pmos4_standard l=130n nf=2 w=600n");
    // the other subckt is untouched
    expect(lines(out)[2]).toBe("*.PININFO B:B D:B G:B S:B");
    const r = removePort(out, "aicdo_inv_ihp", "inp");
    expect(lines(r)[6]).toBe(".SUBCKT aicdo_inv_ihp out VDD VSS");
    expect(lines(r)[7]).toBe("*.PININFO out:O VDD:B VSS:B");
  });
});
