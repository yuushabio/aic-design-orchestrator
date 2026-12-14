import type { ConfigStatus } from "../api/types";
import type { Level } from "./consoleLog";

export type ConfigEvent = { level: Level; text: string };

/** One-line summary of the layers a config was read from (file names only). */
export function layerNames(s: ConfigStatus): string {
  const names = s.layers.filter((l) => l.active).map((l) => l.path.split("/").pop() ?? l.path);
  return names.length ? names.join(" + ") : "no config files";
}

/**
 * What the user should be told when the server's config status moves from `prev` to `next`: a reload (the version
 * went up), a failed reload (a new error text) or a recovery (the error went away). Null when nothing happened.
 */
export function configEvent(prev: ConfigStatus | null, next: ConfigStatus): ConfigEvent | null {
  if (!prev) return null;
  if (next.error && next.error !== prev.error) {
    return { level: "error", text: `Config reload failed, keeping the previous config: ${next.error}` };
  }
  if (next.version !== prev.version) {
    return { level: "info", text: `Config reloaded (${layerNames(next)}); backends, stages and algorithms refreshed` };
  }
  if (!next.error && prev.error) return { level: "info", text: "Config file is valid again" };
  return null;
}

/** True when the page should refetch what depends on the config (backends, stages, algorithms, PDKs). */
export function configChanged(prev: ConfigStatus | null, next: ConfigStatus): boolean {
  return prev !== null && next.version !== prev.version;
}
