import ota5tSpice from "../../../tests/fixtures/xschem/ota5t.spice?raw";
import magicalOta1 from "../../../tests/fixtures/magical/ota1.sp?raw";
import rcAmp from "../../../tests/fixtures/spice/rc_amp.sp?raw";
import { buildSchematic, rectsOverlap, type Schematic } from "../lib/schematic";
import { isAutoNetName, placeNetLabels } from "../lib/schematicLabels";
import { defaultSubckt, parseSpice } from "../lib/spice";

function build(text: string, sub?: string): Schematic {
  const p = parseSpice(text);
  return buildSchematic(p, sub ?? defaultSubckt(p, null));
}
/** The ota5t devices without the .subckt wrapper: a flat netlist, no ports. */
const FLAT = ota5tSpice.split("\n").filter((l) => !/^\.(subckt|ends)/i.test(l)).join("\n") + "\n";

describe("net labels", () => {
  it("labels every internal net of the OTA once, beside a wire, and skips ports and rails", () => {
    const s = build(ota5tSpice);
    const labels = placeNetLabels(s);
    expect(labels.map((l) => l.net).sort()).toEqual(["n1", "tail"]);
    for (const l of labels) {
      expect(l.stub).toBeNull(); // both nets are wired
      expect(l.clean).toBe(true);
      for (const d of s.devices) {
        expect(rectsOverlap(l.box, d.body), `${l.net} over ${d.id}`).toBe(false);
        if (d.labelBox) expect(rectsOverlap(l.box, d.labelBox), `${l.net} over the label of ${d.id}`).toBe(false);
      }
      for (const q of s.ports) expect(rectsOverlap(l.box, q.body), `${l.net} over port ${q.name}`).toBe(false);
    }
    expect(rectsOverlap(labels[0]!.box, labels[1]!.box)).toBe(false);
  });

  it("puts a wire label just above a horizontal segment of its net when one is long enough", () => {
    const s = build(ota5tSpice);
    for (const l of placeNetLabels(s)) {
      const hor = s.wires[l.net]!.filter((w) => w[1] === w[3]);
      const under = hor.find((w) => Math.abs(w[1] - (l.box.y + l.box.h)) <= 4 && l.x >= Math.min(w[0], w[2]) && l.x <= Math.max(w[0], w[2]));
      expect(under, `${l.net} sits above one of its horizontal wires`).toBeDefined();
      expect(l.anchor).toBe("middle");
    }
  });

  it("draws the undeclared pins of a flat netlist (no .subckt) as ports and labels only the remaining nets", () => {
    const s = build(FLAT, "");
    // the dangling nets (one device terminal) become pins with an inferred direction, so they need no label
    expect(s.ports.map((q) => q.net).sort()).toEqual(["inn", "inp", "vb"]);
    for (const q of s.ports) expect(q).toMatchObject({ dir: "in", inferred: true });
    const labels = placeNetLabels(s);
    const by = Object.fromEntries(labels.map((l) => [l.net, l]));
    expect(Object.keys(by).sort()).toEqual(["n1", "out", "tail"]); // vdd and vss are rails
    expect(by["out"]!.stub).toBeNull();
    for (const l of labels) expect(l.clean).toBe(true);
  });

  it("labels a net with a single pin at that pin, with a stub, inside a subckt", () => {
    // n2 hangs off one gate only: inside a .subckt it is no port, so it gets a pin-attached label
    const s = build(".subckt t a vdd vss\nM1 a a vss vss nch\nM2 vdd n2 a vss nch\n.ends\n");
    const l = placeNetLabels(s).find((q) => q.net === "n2")!;
    expect(l.stub).not.toBeNull();
    const pin = s.devices.flatMap((d) => d.pins).find((p) => p.net === "n2")!;
    expect([l.stub![0], l.stub![1]]).toEqual([pin.x, pin.y]);
  });

  it("can label port and rail nets too", () => {
    const s = build(ota5tSpice);
    const nets = placeNetLabels(s, { named: true }).map((l) => l.net);
    expect(nets).toEqual(expect.arrayContaining(["inp", "out", "vdd", "vss", "n1", "tail"]));
  });

  it("labels each net at most once and clear of every device on larger netlists", () => {
    for (const [text, sub] of [[magicalOta1, undefined], [rcAmp, "cs_amp"], [rcAmp, ""]] as const) {
      const s = build(text, sub);
      const labels = placeNetLabels(s);
      expect(new Set(labels.map((l) => l.net)).size).toBe(labels.length);
      const named = new Set([...s.ports.map((q) => q.net), ...s.rails.map((r) => r.net)]);
      for (const l of labels) {
        expect(named.has(l.net)).toBe(false);
        for (const d of s.devices) expect(rectsOverlap(l.box, d.body), `${l.net} over ${d.id}`).toBe(false);
      }
      for (let i = 0; i < labels.length; i++) for (let j = i + 1; j < labels.length; j++) expect(rectsOverlap(labels[i]!.box, labels[j]!.box), `${labels[i]!.net}/${labels[j]!.net}`).toBe(false);
      // every wired net that is not a port or rail has a label
      for (const net of Object.keys(s.wires)) if (!named.has(net)) expect(labels.some((l) => l.net === net), `${net} labelled`).toBe(true);
    }
  });

  it("does not add a label to a net whose flags already carry its name", () => {
    const s = build(ota5tSpice);
    const flagged: Schematic = { ...s, wires: { n1: s.wires["n1"]! }, flags: [{ net: "tail", x: 0, y: 0, dir: "u" }] };
    expect(placeNetLabels(flagged).map((l) => l.net)).toEqual(["n1"]);
  });

  it("is deterministic", () => {
    expect(JSON.stringify(placeNetLabels(build(magicalOta1)))).toBe(JSON.stringify(placeNetLabels(build(magicalOta1))));
  });

  it("recognises auto-generated net names", () => {
    for (const n of ["net1", "net020", "N001", "_net3", "12", "node7"]) expect(isAutoNetName(n)).toBe(true);
    for (const n of ["tail", "out", "vbias_n", "intm", "n1a"]) expect(isAutoNetName(n)).toBe(false);
  });
});
