/** Pure logic of the flat router / placer list of the Placing and Routing stages (see AlgorithmList.tsx). */
import type { AlgorithmEntry, AlgorithmInfo, AlgorithmProvider } from "../api/algorithms";
import { chooseAlgorithm, groupAlgorithms } from "./algorithms";

/** The entry the stage uses when none is picked: the server marks it (project default, else the first usable one). */
export function defaultEntry(entries: AlgorithmEntry[]): AlgorithmEntry | undefined {
  return entries.find((e) => e.default) ?? entries.find((e) => e.available && e.compatible);
}

const same = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();

/**
 * The entry a request (stored stage params, a draft) means: `backend` + `router` / `placer` name.
 * `native` + `maze` is the `maze` entry, `analace-kernel` + `ATLAS_ROUTER` the engine entry; only a backend: its own
 * default entry; nothing: the stage default. Undefined when the name is not offered (by that backend).
 */
export function entryFor(entries: AlgorithmEntry[], backend: string, name: unknown): AlgorithmEntry | undefined {
  const n = typeof name === "string" ? name : "";
  const on = (e: AlgorithmEntry) => !backend || e.backend === backend;
  if (n) return entries.find((e) => e.name === n && on(e)) ?? entries.find((e) => same(e.name, n) && on(e));
  if (backend) {
    const mine = entries.filter((e) => e.backend === backend && e.available);
    return mine.find((e) => e.backend_default) ?? mine[0];
  }
  return defaultEntry(entries);
}

/** Request params after picking an entry: its name goes in `placer` / `router`, the options are reset. */
export function chooseEntry(params: Record<string, unknown>, e: AlgorithmEntry): Record<string, unknown> {
  return chooseAlgorithm(params, e.field, e.name);
}

/** Select text of an entry: its title, with why it cannot be picked. */
export function entryLabel(e: AlgorithmEntry): string {
  const why = !e.available ? " - unavailable" : !e.compatible ? " - cannot take this layout" : "";
  return `${e.title}${e.default ? " (default)" : ""}${why}`;
}

/** An entry cannot be picked when it is unavailable or cannot take the design's layout / placement. */
export const pickable = (e: AlgorithmEntry) => e.available && e.compatible;

/** The entries by group, in display order (reference plugins, project plugins, other origins, then the engines per backend). */
export function groupEntries(entries: AlgorithmEntry[]): { group: string; items: AlgorithmEntry[] }[] {
  return groupAlgorithms(entries);
}

/** "runs in: Native layout engine (KLayout)" for a plugin, nothing for an engine (it is its own backend). */
export function runsIn(e: AlgorithmEntry): string | null {
  return e.kind === "plugin" && e.host ? `runs in: ${e.host}` : null;
}

/** The entry as the catalogue info the option form (AlgorithmPicker) takes. */
export function entryInfo(e: AlgorithmEntry): AlgorithmInfo {
  return { name: e.name, label: e.title, description: e.description ?? "", options_schema: e.options_schema, group: e.group, default: true, available: e.available, reason: e.reason ?? null };
}

/** The backend and request params that run `e`: the host / backend, and `<field>` = the name (kept when named). */
export function entryRequest(params: Record<string, unknown>, e: AlgorithmEntry): { backend: string; params: Record<string, unknown> } {
  const next = { ...params };
  if (e.name) next[e.field] = e.name; else delete next[e.field];
  return { backend: e.backend, params: next };
}

// ---- the two selects: Backend (provider) and Router / Placer ---------------------------------------------------

/** The routers (placers) one provider offers, in list order. */
export function providerEntries(entries: AlgorithmEntry[], provider: string): AlgorithmEntry[] {
  return entries.filter((e) => e.provider === provider);
}

/** The entry picking a provider starts on: the stage default if it is the provider's, else its own default, else the first pickable. */
export function entryOfProvider(entries: AlgorithmEntry[], provider: string): AlgorithmEntry | undefined {
  const mine = providerEntries(entries, provider);
  return mine.find((e) => e.default && pickable(e)) ?? mine.find((e) => e.backend_default && pickable(e)) ?? mine.find(pickable) ?? mine[0];
}

/** Option text of a provider: its title, with why it cannot be picked. */
export function providerLabel(p: AlgorithmProvider): string {
  const why = !p.available ? " - unavailable" : !p.compatible ? " - cannot take this layout" : "";
  return `${p.title}${p.default ? " (default)" : ""}${why}`;
}

/** A provider can be picked when one of its routers is usable and fits the layout. */
export const providerPickable = (p: AlgorithmProvider) => p.available && p.compatible;

/** Option text of a router inside its provider: the engine name without " (provider)" repeated. */
export function routerLabel(e: AlgorithmEntry): string {
  const suffix = ` (${e.provider_title})`;
  const t = e.kind === "engine" && e.title.endsWith(suffix) ? e.title.slice(0, -suffix.length) : e.title;
  const why = !e.available ? " - unavailable" : !e.compatible ? " - cannot take this layout" : "";
  return `${t}${e.default ? " (default)" : ""}${why}`;
}
