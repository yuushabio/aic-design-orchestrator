/** Color theme: "system" follows the OS, "light" / "dark" force one (stored per browser). */
export type Theme = "system" | "light" | "dark";
const KEY = "aicdo.theme";

export function readTheme(): Theme {
  try {
    const v = localStorage.getItem(KEY);
    return v === "light" || v === "dark" ? v : "system";
  } catch { return "system"; }
}

/** Set `<html data-theme>` (none for system) and remember the choice. */
export function applyTheme(t: Theme, save = true): void {
  const root = document.documentElement;
  if (t === "system") delete root.dataset["theme"]; else root.dataset["theme"] = t;
  if (!save) return;
  try { if (t === "system") localStorage.removeItem(KEY); else localStorage.setItem(KEY, t); } catch { /* ignore */ }
}
