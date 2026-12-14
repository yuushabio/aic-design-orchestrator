/**
 * Unsaved form drafts of the stage pages, per design + stage + action, so cycling the flow rail or the action tabs
 * (which remounts the page) and the config hot reload (which remounts the whole main pane) do not reset the
 * Configuration section. Module state, mirrored to sessionStorage so a reload of the same tab keeps them too.
 *
 * A draft only exists once the user edited a form; it wins over the prefill from the last run until Reset.
 * The netlist editor keeps its unsaved text here as well (the autosave is debounced, an unmount inside the
 * debounce used to lose the edit).
 */
import { useCallback, useState, type SetStateAction } from "react";
import type { SimForm } from "../lib/sim";
import type { TemplateForm } from "../lib/templates";
import type { GenForm } from "../components/Panels";

/** The backend-specific part of a form (placer/router + options, cell generator options, the rebuild and its options). */
export type BackendOpts = {
  params: Record<string, unknown>;
  cellRebuild: Record<string, unknown>;
  rebuild: boolean;
  tpl: TemplateForm;
};

export type StageDraft = {
  backend: string;
  pdk: string;
  params: Record<string, unknown>;
  sim: SimForm;
  gen: GenForm;
  tpl: TemplateForm;
  rebuild: boolean;
  cellRebuild: Record<string, unknown>;
  /** What was set for the backends the user left, restored when one of them is picked again. */
  perBackend: Record<string, BackendOpts>;
  /** Cell creation: the user replaced the template the Netlist stage made the netlist from. */
  overrideTpl?: boolean;
  /** Set when the form was run from here and not edited since: that job, and the stage's last job before it. A newer run
   * elsewhere (the CLI) then replaces the draft with the server's params. */
  ran?: { job: string; from: string | null };
};

type Store = { stages: Record<string, StageDraft>; netlists: Record<string, string>; misc: Record<string, unknown> };

const K_DRAFTS = "aicdo.drafts";
let store: Store | null = null;

function load(): Store {
  if (store) return store;
  store = { stages: {}, netlists: {}, misc: {} };
  try {
    const raw = sessionStorage.getItem(K_DRAFTS);
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<Store>;
      if (parsed && typeof parsed === "object") {
        if (parsed.stages && typeof parsed.stages === "object") store.stages = parsed.stages;
        if (parsed.netlists && typeof parsed.netlists === "object") store.netlists = parsed.netlists;
        if (parsed.misc && typeof parsed.misc === "object") store.misc = parsed.misc;
      }
    }
  } catch { /* no storage, or a bad blob: start empty */ }
  return store;
}

function persist(): void {
  if (!store) return;
  try {
    if (Object.keys(store.stages).length === 0 && Object.keys(store.netlists).length === 0 && Object.keys(store.misc).length === 0) sessionStorage.removeItem(K_DRAFTS);
    else sessionStorage.setItem(K_DRAFTS, JSON.stringify(store));
  } catch { /* storage full or unavailable: the module state still holds the draft */ }
}

export function draftKey(design: string, stage: string, action: string): string {
  return `${design}/${stage}/${action}`;
}

export function getDraft(key: string): StageDraft | undefined {
  return load().stages[key];
}

export function saveDraft(key: string, draft: StageDraft): void {
  load().stages[key] = draft;
  persist();
}

export function clearDraft(key: string): void {
  const s = load();
  if (!(key in s.stages)) return;
  delete s.stages[key];
  persist();
}

/** Drop every draft of a design (it was deleted). */
export function clearDesignDrafts(design: string): void {
  const s = load();
  const prefix = `${design}/`;
  for (const k of Object.keys(s.stages)) if (k.startsWith(prefix)) delete s.stages[k];
  delete s.netlists[design];
  for (const k of Object.keys(s.misc)) if (k.startsWith(prefix)) delete s.misc[k];
  persist();
}

export function getNetlistDraft(design: string): string | undefined {
  return load().netlists[design];
}

export function saveNetlistDraft(design: string, text: string): void {
  load().netlists[design] = text;
  persist();
}

export function clearNetlistDraft(design: string): void {
  const s = load();
  if (!(design in s.netlists)) return;
  delete s.netlists[design];
  persist();
}

/** Forget everything (tests). */
export function resetDrafts(): void {
  store = { stages: {}, netlists: {}, misc: {} };
  persist();
}

/**
 * Small form state outside the stage forms (the netlist template pick, a split name, the Run page's operation):
 * `useState` whose value survives a remount (the flow rail, a tab) and a reload of the tab, under `key` (start it with the
 * design name, `${design}/...`, so deleting the design drops it). `clearMisc` forgets it (after the action it was for).
 */
export function useDraftState<T>(key: string, initial: T): [T, (v: SetStateAction<T>) => void] {
  const [v, setV] = useState<T>(() => { const m = load().misc; return key in m ? (m[key] as T) : initial; });
  const set = useCallback((n: SetStateAction<T>) => {
    setV((cur) => {
      const next = typeof n === "function" ? (n as (c: T) => T)(cur) : n;
      load().misc[key] = next;
      persist();
      return next;
    });
  }, [key]);
  return [v, set];
}

export function clearMisc(key: string): void {
  const m = load().misc;
  if (!(key in m)) return;
  delete m[key];
  persist();
}
