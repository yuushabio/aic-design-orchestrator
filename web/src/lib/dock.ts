/**
 * Dock layout of the workspace (stage pages and the job page): which panel sits in which area, the
 * active tab of each area, the chosen view tab per stage, pane sizes and the collapsed bottom dock.
 * Pure state functions; `store/dock.ts` holds the state and persists it, `components/Workspace.tsx` renders it.
 */

export const AREAS = ["left", "right", "bottom"] as const;
export type Area = (typeof AREAS)[number];

/** The movable panels. The left area also holds the fixed controls column, which is not a panel. */
export const PANEL_IDS = ["layout", "netlist", "devices", "schematic", "all", "console", "data", "waveform"] as const;
export type PanelId = (typeof PANEL_IDS)[number];

export const PANEL_TITLES: Record<PanelId, string> = {
  layout: "Layout", netlist: "Netlist", devices: "Devices", schematic: "Schematic", all: "All", console: "Console", data: "Data", waveform: "Waveform",
};
export const AREA_TITLES: Record<Area, string> = { left: "Left pane", right: "Right pane", bottom: "Bottom dock" };

export type DockState = {
  /** Tab order per area; every panel is in exactly one. */
  order: Record<Area, PanelId[]>;
  /** The tab last picked in each area. */
  active: Record<Area, PanelId | null>;
  /** The tab picked per stage in the right pane (stage id -> panel). */
  stageTab: Record<string, PanelId>;
  /** Share of the width the left pane takes (0..1). */
  split: number;
  /** Share of the height the bottom dock takes (0..1). */
  bottom: number;
  /** Bottom dock shows only its tab strip. */
  collapsed: boolean;
  /** Layout stages that also show the netlist views (Netlist, Devices, Schematic, All); off by default. */
  showNetlist: Record<string, boolean>;
};

/** The views of the netlist: relevant on the netlist stage, optional on the layout stages. */
export const NETLIST_PANELS: readonly PanelId[] = ["netlist", "devices", "schematic", "all"];
/** Stages whose work is the layout: they show the Layout view (with the console and data in the dock) and hide the netlist views. */
export const LAYOUT_STAGE_IDS: readonly string[] = ["cell", "placing", "routing", "verification", "generation"];

export const DOCK_KEY = "aicdo.dock.v1";
export const DEFAULT_SPLIT = 0.42;
export const DEFAULT_BOTTOM = 0.32;
export const BOTTOM_MIN = 0.1;
export const BOTTOM_MAX = 0.8;
export const SPLIT_MIN = 0.15;
export const SPLIT_MAX = 0.85;

export function defaultDock(): DockState {
  return {
    order: { left: [], right: ["layout", "netlist", "devices", "schematic", "all", "waveform"], bottom: ["console", "data"] },
    active: { left: null, right: null, bottom: "console" },
    stageTab: {},
    split: DEFAULT_SPLIT, bottom: DEFAULT_BOTTOM, collapsed: false,
    showNetlist: {},
  };
}

/** Whether a stage hides the netlist views unless asked (the layout stages). */
export function hidesNetlist(stage: string | null | undefined): boolean {
  return Boolean(stage) && LAYOUT_STAGE_IDS.includes(stage as string);
}

/** Whether the netlist views are shown on a stage: always on the netlist stage (and pages without a stage), on layout stages only when turned on. */
export function netlistShown(s: DockState, stage: string | null | undefined): boolean {
  return !hidesNetlist(stage) || s.showNetlist[stage as string] === true;
}

/**
 * The panels that are relevant on a stage, whatever area they are docked in: the netlist stage has no Layout view; the job
 * page shows everything; on a layout stage the Layout view, the console and the data, plus the netlist views when the user turned them on.
 */
export function relevantPanels(s: DockState, stage: string | null | undefined): Set<PanelId> {
  if (stage === "simulation") return new Set(["layout", "schematic", "waveform", "console", "data"]);
  if (stage === "netlist") return new Set(PANEL_IDS.filter((p) => p !== "layout" && p !== "waveform"));
  return new Set(PANEL_IDS.filter((p) => p !== "waveform"
    && (netlistShown(s, stage) || !NETLIST_PANELS.includes(p))));
}

/** Turn the netlist views on or off for a layout stage (remembered per stage). */
export function setShowNetlist(s: DockState, stage: string, on: boolean): DockState {
  if ((s.showNetlist[stage] === true) === on) return s;
  const showNetlist = { ...s.showNetlist };
  if (on) showNetlist[stage] = true; else delete showNetlist[stage];
  return { ...s, showNetlist };
}

/** The tab a stage opens with: the netlist stage opens the All view (netlist, devices and schematic together), the others look at the layout. */
export function defaultTab(stage: string): PanelId {
  return stage === "netlist" ? "all" : stage === "simulation" ? "waveform" : "layout";
}

export function areaOf(s: DockState, id: PanelId): Area {
  return AREAS.find((a) => s.order[a].includes(id)) ?? "right";
}

/** Panels of an area that currently have content, in tab order. */
export function visiblePanels(s: DockState, area: Area, available: ReadonlySet<PanelId>): PanelId[] {
  return s.order[area].filter((p) => available.has(p));
}

/** The tab shown in an area: the stage's choice (right pane), else the last picked, else the stage default, else the first. */
export function activeFor(s: DockState, area: Area, available: ReadonlySet<PanelId>, stage: string | null): PanelId | null {
  const tabs = visiblePanels(s, area, available);
  if (tabs.length === 0) return null;
  const want: Array<PanelId | null | undefined> = area === "right"
    ? [stage ? s.stageTab[stage] : null, stage ? defaultTab(stage) : null, s.active.right]
    : [s.active[area]];
  for (const w of want) if (w && tabs.includes(w)) return w;
  return tabs[0]!;
}

function clamp(v: number, lo: number, hi: number, fallback: number): number {
  return Number.isFinite(v) ? Math.min(hi, Math.max(lo, v)) : fallback;
}

/** Pick a tab in an area (and remember it as the stage's choice when the area is the right pane). */
export function setActive(s: DockState, area: Area, id: PanelId, stage?: string | null): DockState {
  if (!s.order[area].includes(id)) return s;
  return {
    ...s,
    active: { ...s.active, [area]: id },
    stageTab: area === "right" && stage ? { ...s.stageTab, [stage]: id } : s.stageTab,
    collapsed: area === "bottom" ? false : s.collapsed,
  };
}

/** Move a panel to `area` (at `index`, default the end) and make it the area's active tab. */
export function movePanel(s: DockState, id: PanelId, area: Area, index?: number, stage?: string | null): DockState {
  const order = {} as Record<Area, PanelId[]>;
  const active = { ...s.active };
  for (const a of AREAS) {
    order[a] = s.order[a].filter((p) => p !== id);
    if (active[a] === id) active[a] = null;
  }
  const at = index === undefined ? order[area].length : Math.max(0, Math.min(index, order[area].length));
  order[area].splice(at, 0, id);
  active[area] = id;
  const stageTab = { ...s.stageTab };
  for (const k of Object.keys(stageTab)) if (stageTab[k] === id) delete stageTab[k];
  if (area === "right" && stage) stageTab[stage] = id;
  return { ...s, order, active, stageTab, collapsed: area === "bottom" ? false : s.collapsed };
}

export function setCollapsed(s: DockState, collapsed: boolean): DockState {
  return s.collapsed === collapsed ? s : { ...s, collapsed };
}

export function setSplit(s: DockState, split: number): DockState {
  return { ...s, split: clamp(split, SPLIT_MIN, SPLIT_MAX, DEFAULT_SPLIT) };
}

export function setBottom(s: DockState, bottom: number): DockState {
  return { ...s, bottom: clamp(bottom, BOTTOM_MIN, BOTTOM_MAX, DEFAULT_BOTTOM) };
}

const isPanel = (v: unknown): v is PanelId => typeof v === "string" && (PANEL_IDS as readonly string[]).includes(v);
const isObj = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);

/** Rebuild a state from untrusted JSON: unknown panels dropped, duplicates removed, missing panels back in their default area. */
export function sanitizeDock(raw: unknown): DockState {
  const def = defaultDock();
  if (!isObj(raw)) return def;
  const seen = new Set<PanelId>();
  const order: Record<Area, PanelId[]> = { left: [], right: [], bottom: [] };
  const rawOrder = isObj(raw["order"]) ? raw["order"] : {};
  for (const a of AREAS) {
    const list = rawOrder[a];
    if (!Array.isArray(list)) continue;
    for (const p of list) if (isPanel(p) && !seen.has(p)) { seen.add(p); order[a].push(p); }
  }
  for (const a of AREAS) for (const p of def.order[a]) if (!seen.has(p)) { seen.add(p); order[a].push(p); }
  const rawActive = isObj(raw["active"]) ? raw["active"] : {};
  const active = {} as Record<Area, PanelId | null>;
  for (const a of AREAS) {
    const v = rawActive[a];
    active[a] = isPanel(v) && order[a].includes(v) ? v : (order[a][0] ?? null);
  }
  const stageTab: Record<string, PanelId> = {};
  if (isObj(raw["stageTab"])) for (const [k, v] of Object.entries(raw["stageTab"])) if (isPanel(v)) stageTab[k] = v;
  const showNetlist: Record<string, boolean> = {};
  if (isObj(raw["showNetlist"])) for (const [k, v] of Object.entries(raw["showNetlist"])) if (v === true) showNetlist[k] = true;
  return {
    order, active, stageTab,
    split: clamp(Number(raw["split"]), SPLIT_MIN, SPLIT_MAX, def.split),
    bottom: clamp(Number(raw["bottom"]), BOTTOM_MIN, BOTTOM_MAX, def.bottom),
    collapsed: raw["collapsed"] === true,
    showNetlist,
  };
}

export function loadDock(): DockState {
  try {
    const t = window.localStorage.getItem(DOCK_KEY);
    return t ? sanitizeDock(JSON.parse(t)) : defaultDock();
  } catch { return defaultDock(); }
}

export function saveDock(s: DockState): void {
  try { window.localStorage.setItem(DOCK_KEY, JSON.stringify(s)); } catch { /* per-session only */ }
}
