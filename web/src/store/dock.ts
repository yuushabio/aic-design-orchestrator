import { create } from "zustand";
import { defaultDock, loadDock, saveDock, type DockState } from "../lib/dock";

type DockStore = {
  dock: DockState;
  /** Apply a pure dock transition and persist the result. */
  update: (fn: (s: DockState) => DockState) => void;
  reset: () => void;
};

export const useDock = create<DockStore>((set, get) => ({
  dock: loadDock(),
  update: (fn) => {
    const next = fn(get().dock);
    if (next === get().dock) return;
    saveDock(next);
    set({ dock: next });
  },
  reset: () => { const d = defaultDock(); saveDock(d); set({ dock: d }); },
}));
