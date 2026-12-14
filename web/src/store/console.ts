import { create } from "zustand";
import type { ConsoleEntry, Level } from "../lib/consoleLog";

export const MAX_UI_ENTRIES = 500;
let counter = 0;

type ConsoleState = {
  entries: ConsoleEntry[];
  /** Add a UI-side message (API error, run submitted / finished, warning). */
  push: (level: Level, text: string) => void;
  clear: () => void;
};

export const useConsole = create<ConsoleState>((set) => ({
  entries: [],
  push: (level, text) => set((s) => {
    const entry: ConsoleEntry = { id: `ui:${++counter}`, ts: Date.now(), level, source: "ui", text };
    const entries = s.entries.concat(entry);
    return { entries: entries.length > MAX_UI_ENTRIES ? entries.slice(-MAX_UI_ENTRIES) : entries };
  }),
  clear: () => set({ entries: [] }),
}));

/** Log from non-React code (the API client, event handlers). */
export const logUi = (level: Level, text: string): void => useConsole.getState().push(level, text);
