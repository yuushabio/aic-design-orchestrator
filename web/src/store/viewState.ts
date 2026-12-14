/**
 * Viewer state per design + stage, so cycling the flow rail (which remounts the stage page and its viewer) brings a stage
 * back as the user left it: pan/zoom, cell, shape limit, layer visibility, side tab, the source pick and compare/grid mode.
 * Module state (a remount keeps it; a page reload starts fresh, like the layout data cache).
 *
 * The viewer state is also keyed by the source and its version: a different source or a new layout version (a finished run,
 * an edited design) is a different picture and starts from its own fit.
 */
import type { DimState } from "../lib/dim";
import type { LayerVisibility, Viewport } from "../lib/layoutView";
import type { CompareState } from "../lib/renderSource";
import type { GridState } from "../lib/renderGrid";
import type { DesignRenders } from "../api/renders";

/** The last render list of each design + stage: a stage that is mounted again shows it at once and refreshes it behind. */
export const rendersSeen = new Map<string, DesignRenders>();

export type ViewerTab = "layers" | "drc" | "nets";

export type ViewerState = {
  view: Viewport;
  cell: string | null;
  maxShapes: number;
  vis: LayerVisibility;
  tab: ViewerTab;
  showNets: boolean;
  /** Canvas dimming (a veil between the layout and the highlights). */
  dim?: DimState;
  /** What the viewer last fitted to (source, cell, bbox): the same key on remount means "keep the restored view". */
  fitKey: string;
};

const viewers = new Map<string, ViewerState>();
const vkey = (stateKey: string, srcKey: string, version: string): string => `${stateKey}\u0000${srcKey}\u0000${version}`;

export function getViewerState(stateKey: string, srcKey: string, version: string): ViewerState | null {
  return viewers.get(vkey(stateKey, srcKey, version)) ?? null;
}

export function saveViewerState(stateKey: string, srcKey: string, version: string, s: ViewerState): void {
  const k = vkey(stateKey, srcKey, version);
  // a stage keeps the newest version of a source only (an older one can never come back)
  const prefix = `${stateKey}\u0000${srcKey}\u0000`;
  for (const o of [...viewers.keys()]) if (o.startsWith(prefix) && o !== k) viewers.delete(o);
  viewers.set(k, s);
}

export type StageState = { picked: CompareState | null; grid: GridState | null };
const stages = new Map<string, StageState>();

export const stageStateKey = (design: string, stage: string): string => `${design}|${stage}`;
export const getStageState = (key: string): StageState | null => stages.get(key) ?? null;
export const saveStageState = (key: string, s: StageState): void => { stages.set(key, s); };

/** Forget everything of a design (it was deleted or renamed). */
export function dropDesignState(design: string): void {
  for (const m of [viewers, stages, rendersSeen]) for (const k of [...m.keys()]) if (k.startsWith(`${design}|`)) m.delete(k);
}

export function resetViewState(): void { viewers.clear(); stages.clear(); rendersSeen.clear(); }
