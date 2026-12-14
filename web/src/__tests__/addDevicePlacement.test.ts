import FIXTURE from "../../../tests/fixtures/xschem/ota5t.spice?raw";
import { addDevice } from "../lib/netlistEdit";
import { parseSpice } from "../lib/spice";

const names = (text: string, scope: string) => (scope === "" ? parseSpice(text).top : parseSpice(text).subckts.find((s) => s.name === scope)!).devices.map((d) => d.name);

describe("addDevice lands inside the scope that is shown", () => {
  it("the ota5t fixture: before `.ends ota5t`", () => {
    const out = addDevice(FIXTURE, "ota5t", "XM6 a b c vdd sg13_lv_pmos");
    const lines = out.split("\n");
    expect(lines[lines.indexOf(".ends ota5t") - 1]).toBe("XM6 a b c vdd sg13_lv_pmos");
    expect(names(out, "ota5t")).toContain("XM6");
    expect(names(out, "")).toEqual([]);
  });

  it("a CDL file with `.ENDS` (bare, upper case)", () => {
    const cdl = "* cdl\n.SUBCKT inv in out VDD VSS\n*.PININFO in:I out:O VDD:B VSS:B\nXN VSS out in VSS / nmos4 nf=2\n.ENDS\n";
    const out = addDevice(cdl, "inv", "XP VDD out in VDD / pmos4 nf=2");
    expect(out.split("\n")).toEqual(["* cdl", ".SUBCKT inv in out VDD VSS", "*.PININFO in:I out:O VDD:B VSS:B", "XN VSS out in VSS / nmos4 nf=2", "XP VDD out in VDD / pmos4 nf=2", ".ENDS", ""]);
    expect(names(out, "inv")).toEqual(["XN", "XP"]);
  });

  it("a `**.subckt` flat xschem file: before `**.ends`, not after it", () => {
    const flat = "** sch_path: /x/inv.sch\n**.subckt inv in out vdd vss\n*.ipin in\n*.opin out\nM1 out in vss vss nmos\nM2 out in vdd vdd pmos\n**.ends\n\n.GLOBAL GND\n.end\n";
    const out = addDevice(flat, "", "M3 a b c d nmos");
    const lines = out.split("\n");
    expect(lines.indexOf("M3 a b c d nmos")).toBe(lines.indexOf("**.ends") - 1);
    expect(names(out, "")).toEqual(["M1", "M2", "M3"]);
    // no `.end`, no `**.ends`: end of file
    expect(addDevice("M1 a b 1k\n", "", "R2 a b 1k")).toBe("M1 a b 1k\nR2 a b 1k\n");
  });

  it("several subckts: only the shown one grows", () => {
    const text = ".subckt a x y\nR1 x y 1k\n.ends a\n.subckt b x y\nC1 x y 1p\n.ENDS B\nX1 p q a\n.end\n";
    const outA = addDevice(text, "a", "R2 x y 2k");
    expect(names(outA, "a")).toEqual(["R1", "R2"]);
    expect(names(outA, "b")).toEqual(["C1"]);
    const outB = addDevice(text, "b", "C2 x y 2p");
    expect(names(outB, "b")).toEqual(["C1", "C2"]);
    expect(names(outB, "a")).toEqual(["R1"]);
    const outTop = addDevice(text, "", "X2 p q b");
    expect(names(outTop, "")).toEqual(["X1", "X2"]);
    expect(outTop.split("\n").indexOf("X2 p q b")).toBe(outTop.split("\n").indexOf(".end") - 1);
  });
});
