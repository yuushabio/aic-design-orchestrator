import {
  activeFor, areaOf, BOTTOM_MAX, DEFAULT_SPLIT, defaultDock, defaultTab, DOCK_KEY, hidesNetlist, loadDock, movePanel, netlistShown, PANEL_IDS, relevantPanels, sanitizeDock, setShowNetlist,
  saveDock, setActive, setBottom, setCollapsed, setSplit, visiblePanels, type PanelId,
} from "../lib/dock";

const all = new Set<PanelId>(PANEL_IDS);

describe("dock state", () => {
  it("starts with the views on the right and console + data at the bottom", () => {
    const d = defaultDock();
    expect(d.order.right).toEqual(["layout", "netlist", "devices", "schematic", "all", "waveform"]);
    expect(d.order.bottom).toEqual(["console", "data"]);
    expect(areaOf(d, "data")).toBe("bottom");
  });

  it("opens the netlist stage on All (netlist, devices, schematic together) and the others on Layout, remembering a pick per stage", () => {
    expect(defaultTab("netlist")).toBe("all");
    expect(defaultTab("placing")).toBe("layout");
    let d = defaultDock();
    expect(activeFor(d, "right", all, "netlist")).toBe("all");
    expect(activeFor(d, "right", all, "routing")).toBe("layout");
    d = setActive(d, "right", "devices", "routing");
    expect(activeFor(d, "right", all, "routing")).toBe("devices");
    expect(activeFor(d, "right", all, "placing")).toBe("layout");
  });

  it("puts the All panel into the right pane of a dock saved before it existed", () => {
    const old = { order: { left: [], right: ["layout", "netlist", "devices", "schematic"], bottom: ["console", "data"] } };
    const d = sanitizeDock(old);
    expect(d.order.right).toEqual(["layout", "netlist", "devices", "schematic", "all", "waveform"]);
    expect(areaOf(d, "all")).toBe("right");
  });

  it("skips panels without content", () => {
    const d = defaultDock();
    const some = new Set<PanelId>(["netlist", "console"]);
    expect(visiblePanels(d, "right", some)).toEqual(["netlist"]);
    expect(activeFor(d, "right", some, "placing")).toBe("netlist");
    expect(activeFor(d, "left", some, "placing")).toBeNull();
  });

  it("moves a panel between areas, keeping every panel in exactly one", () => {
    let d = movePanel(defaultDock(), "console", "right", undefined, "placing");
    expect(d.order.right).toContain("console");
    expect(d.order.bottom).toEqual(["data"]);
    expect(d.active.bottom).toBeNull();
    expect(activeFor(d, "right", all, "placing")).toBe("console");
    d = movePanel(d, "console", "left", 0);
    expect(d.order.left).toEqual(["console"]);
    expect(d.stageTab["placing"]).toBeUndefined();
    const flat = [...d.order.left, ...d.order.right, ...d.order.bottom].sort();
    expect(flat).toEqual([...PANEL_IDS].sort());
  });

  it("reorders within an area and expands a collapsed bottom dock when a panel lands there", () => {
    let d = setCollapsed(defaultDock(), true);
    d = movePanel(d, "data", "bottom", 0);
    expect(d.order.bottom).toEqual(["data", "console"]);
    expect(d.collapsed).toBe(false);
  });

  it("clamps sizes", () => {
    expect(setSplit(defaultDock(), 5).split).toBe(0.85);
    expect(setSplit(defaultDock(), NaN).split).toBe(DEFAULT_SPLIT);
    expect(setBottom(defaultDock(), 0.99).bottom).toBe(BOTTOM_MAX);
  });
});

describe("persistence", () => {
  afterEach(() => window.localStorage.clear());

  it("sanitizes garbage back to a complete layout", () => {
    const d = sanitizeDock({ order: { left: ["console", "nope", "console"], right: "x" }, active: { left: "data" }, split: "wide", collapsed: true });
    expect(d.order.left).toEqual(["console"]);
    expect([...d.order.left, ...d.order.right, ...d.order.bottom].sort()).toEqual([...PANEL_IDS].sort());
    expect(d.active.left).toBe("console");
    expect(d.split).toBe(DEFAULT_SPLIT);
    expect(d.collapsed).toBe(true);
    expect(sanitizeDock(null)).toEqual(defaultDock());
  });

  it("round-trips through localStorage and survives broken storage content", () => {
    const d = movePanel(defaultDock(), "data", "right");
    saveDock(d);
    expect(loadDock().order.right).toContain("data");
    window.localStorage.setItem(DOCK_KEY, "{not json");
    expect(loadDock()).toEqual(defaultDock());
  });
});

describe("per-stage relevance", () => {
  it("layout stages show Layout, console and data; the netlist stage and the job page show everything", () => {
    const d = defaultDock();
    for (const st of ["cell", "placing", "routing", "verification", "generation"]) {
      expect(hidesNetlist(st)).toBe(true);
      expect([...relevantPanels(d, st)].sort()).toEqual(["console", "data", "layout"]);
    }
    expect(hidesNetlist("netlist")).toBe(false);
    expect([...relevantPanels(d, "netlist")].sort()).toEqual(PANEL_IDS.filter((p) => p !== "layout" && p !== "waveform").sort());
    expect([...relevantPanels(d, "job")].sort()).toEqual(PANEL_IDS.filter((p) => p !== "waveform").sort());
    expect([...relevantPanels(d, null)].sort()).toEqual(PANEL_IDS.filter((p) => p !== "waveform").sort());
    expect([...relevantPanels(d, "simulation")].sort()).toEqual(["console", "data", "layout", "schematic", "waveform"]);
    expect(defaultTab("simulation")).toBe("waveform");
  });

  it("turns the netlist views on per layout stage, remembered and sanitised", () => {
    let d = setShowNetlist(defaultDock(), "cell", true);
    expect(netlistShown(d, "cell")).toBe(true);
    expect(netlistShown(d, "placing")).toBe(false);
    expect(relevantPanels(d, "cell").has("schematic")).toBe(true);
    expect(relevantPanels(d, "placing").has("schematic")).toBe(false);
    expect(setShowNetlist(d, "cell", true)).toBe(d); // no change, same object
    d = setShowNetlist(d, "cell", false);
    expect(d.showNetlist).toEqual({});
    const again = sanitizeDock({ ...setShowNetlist(defaultDock(), "routing", true), showNetlist: { routing: true, placing: "yes", cell: false } });
    expect(again.showNetlist).toEqual({ routing: true });
    expect(sanitizeDock({}).showNetlist).toEqual({});
  });

  it("the active tab of a layout stage never points at a hidden netlist view", () => {
    let d = setActive(defaultDock(), "right", "schematic", "placing");
    const shown = new Set<PanelId>(PANEL_IDS.filter((p) => relevantPanels(d, "placing").has(p)));
    expect(activeFor(d, "right", shown, "placing")).toBe("layout");
    d = setShowNetlist(d, "placing", true);
    expect(activeFor(d, "right", all, "placing")).toBe("schematic");
  });
});
