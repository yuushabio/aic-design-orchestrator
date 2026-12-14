import { create } from "zustand";
import type { BackendInfo } from "../api/types";

type TitleState = {
  titles: Record<string, string>;
  /** Bumped when the titles change, so a page keyed on it remounts with the new names. */
  version: number;
  set: (rows: Pick<BackendInfo, "name" | "title">[]) => void;
};

export const useBackendTitles = create<TitleState>((set, get) => ({
  titles: {},
  version: 0,
  set: (rows) => {
    const titles: Record<string, string> = {};
    for (const r of rows) if (r.title) titles[r.name] = r.title;
    const same = JSON.stringify(titles) === JSON.stringify(get().titles);
    if (!same) set({ titles, version: get().version + 1 });
  },
}));

/** Human-readable name of a backend (its id when the server gave none). The id stays what configs and designs use. */
export function backendTitle(id: string | null | undefined, titles?: Record<string, string>): string {
  if (!id) return "";
  return (titles ?? useBackendTitles.getState().titles)[id] ?? id;
}
