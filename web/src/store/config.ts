import { create } from "zustand";
import type { ConfigStatus } from "../api/types";
import { configChanged, configEvent } from "../lib/configWatch";
import type { Level } from "../lib/consoleLog";
import { logUi } from "./console";

export type Toast = { id: number; level: Level; text: string };
let counter = 0;

type ConfigState = {
  status: ConfigStatus | null;
  /** Bumped whenever the server's config changed: pages keyed on it refetch backends, stages and algorithms. */
  epoch: number;
  toasts: Toast[];
  /** Take a fresh status from the server; logs and toasts what changed since the last one. */
  apply: (next: ConfigStatus) => void;
  toast: (level: Level, text: string) => void;
  dismiss: (id: number) => void;
};

export const useConfig = create<ConfigState>((set, get) => ({
  status: null,
  epoch: 0,
  toasts: [],
  apply: (next) => {
    const prev = get().status;
    const ev = configEvent(prev, next);
    set({ status: next, epoch: configChanged(prev, next) ? get().epoch + 1 : get().epoch });
    if (ev) {
      logUi(ev.level, ev.text);
      get().toast(ev.level, ev.text);
    }
  },
  toast: (level, text) => set((s) => ({ toasts: [...s.toasts.slice(-3), { id: ++counter, level, text }] })),
  dismiss: (id) => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
}));
