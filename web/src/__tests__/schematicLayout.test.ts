import { buildSchematic } from "../lib/schematic";
import { emptyLayout, normalizeLayout, nextRotation, patchDevPos, placedCount, removeDev, renameDev, resetScope, scopeOf, setDevPos, setPortPos } from "../lib/schematicLayout";
import { parseSpice } from "../lib/spice";

const OTA = `.subckt ota5t inp inn out vb vdd vss
XM1 n1 inp tail vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1
XM2 out inn tail vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1
XM3 n1 n1 vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1
XM4 out n1 vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1
XM5 tail vb vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1
R1 out vss 10k
.ends ota5t
`;

describe("schematicLayout: the sidecar", () => {
  it("normalizes what the server holds and snaps to the grid", () => {
    const raw = { version: 1, scopes: { ota5t: { devices: { XM1: { x: 13, y: 27, rot: 90, mirror: true }, bad: { x: "1" }, XM2: { x: 0, y: 0, rot: 45 } }, ports: { inp: { x: 3, y: 8, side: "l" }, out: { x: 1, y: 2 } } }, junk: 5 } };
    const l = normalizeLayout(raw);
    expect(l.scopes["ota5t"]!.devices).toEqual({ XM1: { x: 10, y: 30, rot: 90, mirror: true }, XM2: { x: 0, y: 0 } });
    expect(l.scopes["ota5t"]!.ports).toEqual({ inp: { x: 0, y: 10, side: "l" } });
    expect(normalizeLayout(null)).toEqual(emptyLayout());
    expect(normalizeLayout({ scopes: "x" })).toEqual(emptyLayout());
  });

  it("sets, patches, renames, removes and resets positions immutably", () => {
    const l0 = emptyLayout();
    const l1 = setDevPos(l0, "ota5t", "XM1", { x: 100, y: 200 });
    expect(l0.scopes).toEqual({});
    expect(scopeOf(l1, "ota5t").devices["XM1"]).toEqual({ x: 100, y: 200 });
    const l2 = patchDevPos(l1, "ota5t", "xm1", { x: 0, y: 0 }, { rot: 90 }); // case-insensitive, keeps x/y
    expect(scopeOf(l2, "ota5t").devices).toEqual({ xm1: { x: 100, y: 200, rot: 90 } });
    const l3 = patchDevPos(l2, "ota5t", "XM2", { x: 40, y: 50 }, { mirror: true }); // no entry yet: from base
    expect(scopeOf(l3, "ota5t").devices["XM2"]).toEqual({ x: 40, y: 50, mirror: true });
    const l4 = renameDev(l3, "ota5t", "XM1", "XMA");
    expect(Object.keys(scopeOf(l4, "ota5t").devices).sort()).toEqual(["XM2", "XMA"]);
    const l5 = setPortPos(l4, "ota5t", "inp", { x: -300, y: 120, side: "l" });
    expect(placedCount(l5, "ota5t")).toBe(3);
    const l6 = removeDev(l5, "ota5t", "xma");
    expect(placedCount(l6, "ota5t")).toBe(2);
    expect(resetScope(l6, "ota5t")).toEqual(emptyLayout());
    expect(nextRotation(undefined)).toBe(90);
    expect(nextRotation(270)).toBe(0);
    expect(nextRotation(0, -90)).toBe(270);
  });
});

describe("schematicLayout: stored positions in buildSchematic", () => {
  const parsed = parseSpice(OTA);
  const auto = buildSchematic(parsed, "ota5t");

  it("moves only the stored device and keeps the rest where the placer put them", () => {
    const layout = setDevPos(emptyLayout(), "ota5t", "XM5", { x: 500, y: 600 });
    const s = buildSchematic(parsed, "ota5t", { layout: scopeOf(layout, "ota5t") });
    const m5 = s.devices.find((d) => d.id === "XM5")!;
    expect(m5.pinned).toBe(true);
    expect(m5.anchor).toBe(500);
    expect(m5.body.y).toBe(600);
    expect(m5.pins.find((p) => p.term === "D")).toMatchObject({ x: 500, y: 600, dir: "u" });
    expect(m5.pins.find((p) => p.term === "S")).toMatchObject({ x: 500, y: 680, dir: "d" });
    for (const d of auto.devices) if (d.id !== "XM5") {
      const q = s.devices.find((x) => x.id === d.id)!;
      expect(q.pinned).toBe(false);
      expect([q.anchor, q.body.y]).toEqual([d.anchor, d.body.y]);
    }
    // the bottom rail follows the symbol down; the wires still reach it
    const vss = s.rails.find((r) => r.net === "vss")!;
    expect(vss.y).toBeGreaterThanOrEqual(680 + 70);
    expect(s.bounds.h).toBeGreaterThan(auto.bounds.h);
    expect((s.wires["tail"] ?? []).length + s.flags.filter((f) => f.net === "tail").length).toBeGreaterThan(0);
  });

  it("rotates and mirrors from the stored entry", () => {
    const layout = setDevPos(emptyLayout(), "ota5t", "XM5", { x: 500, y: 600, rot: 90, mirror: true });
    const s = buildSchematic(parsed, "ota5t", { layout: scopeOf(layout, "ota5t") });
    const m5 = s.devices.find((d) => d.id === "XM5")!;
    expect(m5.rot).toBe(90);
    expect(m5.mirror).toBe(true);
    expect([m5.body.w, m5.body.h]).toEqual([80, 60]);
    // drain was on top pointing up: after a clockwise quarter turn it points right, on the right edge
    const d = m5.pins.find((p) => p.term === "D")!;
    expect(d.dir).toBe("r");
    expect(d.x).toBe(m5.body.x + m5.body.w);
    const g = m5.pins.find((p) => p.term === "G")!;
    expect(g.dir).toBe("d"); // mirrored gate faced right, now faces down
    expect(m5.label.anchor).toBe("start");
    expect(m5.labelBox!.x).toBeGreaterThan(m5.body.x + m5.body.w);
  });

  it("flips a two-terminal device and stores ports", () => {
    const r1 = auto.devices.find((d) => d.id === "R1")!;
    const layout = setPortPos(setDevPos(emptyLayout(), "ota5t", "R1", { x: r1.anchor, y: r1.body.y, flip: !r1.flip }), "ota5t", "inp", { x: -400, y: 300, side: "l" });
    const s = buildSchematic(parsed, "ota5t", { layout: scopeOf(layout, "ota5t") });
    const r = s.devices.find((d) => d.id === "R1")!;
    expect(r.flip).toBe(!r1.flip);
    expect(r.pins[0]!.term).toBe(r1.pins[1]!.term);
    const inp = s.ports.find((q) => q.name === "inp")!;
    expect(inp.pinned).toBe(true);
    expect(inp.body).toMatchObject({ x: -400, y: 300 });
    expect(inp.pin).toMatchObject({ x: -400 + inp.body.w, y: 310, dir: "r" });
    expect(s.ports.find((q) => q.name === "inn")!.pinned).toBe(false);
  });

  it("pins carry the node index of their net in the card, through wrapper subckts", () => {
    const m1 = auto.devices.find((d) => d.id === "XM1")!;
    expect(m1.pins.map((p) => [p.term, p.node])).toEqual([["D", 0], ["G", 1], ["S", 2], ["B", 3]]);
    const cdl = ".SUBCKT nmos4 B D G S\nMM0 D G S B sg13_lv_nmos l=l w=w\n.ENDS\n.SUBCKT inv in out VDD VSS\nXN VSS out in VSS / nmos4 nf=2\n.ENDS\n";
    const s = buildSchematic(parseSpice(cdl), "inv");
    const xn = s.devices.find((d) => d.id === "XN")!;
    expect(xn.type).toBe("nmos");
    // XN's card is `B D G S` = VSS out in VSS: the drawn D is card index 1, G index 2, S index 3, B index 0
    expect(xn.pins.map((p) => [p.term, p.node])).toEqual([["D", 1], ["G", 2], ["S", 3], ["B", 0]]);
    expect(s.ports.map((q) => q.pin.node)).toEqual(s.ports.map(() => -1));
  });
});
