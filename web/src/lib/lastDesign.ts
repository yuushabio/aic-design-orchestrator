/** The design shown when the URL names none: the last one opened, remembered across reloads (localStorage). */
import { useSyncExternalStore } from "react";
import { clearDesignDrafts } from "../store/drafts";

const K_LAST = "aicdo.design";
const subs = new Set<() => void>();
let current: string | null = read();

function read(): string | null {
  try { return localStorage.getItem(K_LAST); } catch { return null; }
}

function emit(): void { subs.forEach((f) => f()); }

export function rememberDesign(name: string): void {
  if (current === name) return;
  current = name;
  try { localStorage.setItem(K_LAST, name); } catch { /* ignore */ }
  emit();
}

/** Forget `name` (deleted, or gone from the server): its form drafts go, and so does the memory of it as the last design. */
export function forgetDesign(name: string): void {
  clearDesignDrafts(name);
  if (current !== name) return;
  current = null;
  try { localStorage.removeItem(K_LAST); } catch { /* ignore */ }
  emit();
}

export function useLastDesign(): string | null {
  return useSyncExternalStore((f) => { subs.add(f); return () => { subs.delete(f); }; }, () => current);
}
