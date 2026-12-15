/** Pure logic of the simulation source selector: what is simulated (the design netlist, a SPICE file, or a layout). */
import { backendTitle } from "./backendTitle";
import type { ExtractBackend, ExtractChoice, ExtractMode, SimSources } from "../api/sim";
import type { RenderInfo } from "../api/renders";
import type { Job } from "../api/types";

export type SimSource =
  | { kind: "design" }
  | { kind: "file"; path: string; top: string }
  /** `job` null = the design's current layout. `backend` "" = the first backend that can extract. */
  | { kind: "layout"; job: string | null; mode: ExtractMode; backend: string };

export const DESIGN_SOURCE: SimSource = { kind: "design" };

export const isLayout = (s: SimSource): s is Extract<SimSource, { kind: "layout" }> => s.kind === "layout";

/** One layout of an earlier stage that can be simulated. */
export type LayoutPick = { job: string | null; label: string; stage: string; ok: boolean; reason: string };

const STAGE_LABEL: Record<string, string> = { cell: "Cell creation", placing: "Placing", routing: "Routing" };

/** The picks of the layout select: the current layout, then every render of Cell creation, Placing and Routing (newest first per stage). */
export function layoutPicks(byStage: Record<string, RenderInfo[]>, hasLayout: boolean): LayoutPick[] {
  const picks: LayoutPick[] = [{
    job: null, stage: "", label: "Current layout of the design", ok: hasLayout,
    reason: hasLayout ? "" : "the design has no layout yet",
  }];
  for (const stage of ["cell", "placing", "routing"]) {
    const list = [...(byStage[stage] ?? [])].sort((a, b) => (a.job < b.job ? 1 : -1));
    for (const r of list) {
      const usable = r.layout !== null;
      picks.push({
        job: r.job, stage, ok: usable,
        label: `${STAGE_LABEL[stage]} · ${backendTitle(r.backend)} · ${r.job}${r.current ? " (current)" : ""}`,
        reason: usable ? "" : "this job left no layout",
      });
    }
  }
  return picks;
}

/** The extraction choice of a mode in the server's answer. */
export function choiceOf(sources: SimSources | null, mode: ExtractMode): ExtractChoice | null {
  return sources?.choices.find((c) => c.mode === mode) ?? null;
}

/** Backends that can do the extraction of the choice. */
export const usableBackends = (c: ExtractChoice | null): ExtractBackend[] => (c?.backends ?? []).filter((b) => b.ok);

/** Why the source cannot be simulated yet, or null. `sources` is the server's answer for the picked layout (null while loading). */
export function sourceError(s: SimSource, sources: SimSources | null): string | null {
  if (s.kind === "file") return s.path.trim() ? null : "Choose the SPICE file to simulate.";
  if (s.kind !== "layout") return null;
  if (!sources) return "Checking what can be extracted from this layout...";
  const c = choiceOf(sources, s.mode);
  if (!c || !c.ok) return c?.reason ?? "Extraction is not available.";
  if (s.backend && !usableBackends(c).some((b) => b.backend === s.backend)) return `${s.backend} cannot extract this layout.`;
  return null;
}

/** Request keys of a netlist source (design: none, the server takes the design's netlist). */
export function netlistSourceParams(s: SimSource): Record<string, unknown> {
  if (s.kind !== "file") return {};
  return { netlist_path: s.path.trim(), ...(s.top.trim() ? { top: s.top.trim() } : {}) };
}

/** What a `sim.run` simulated: the design's netlist, an extracted layout or a named SPICE file. */
export function runSource(job: Pick<Job, "request">): string {
  const path = typeof job.request["netlist_path"] === "string" ? job.request["netlist_path"] : "";
  return /_extracted|extracted/i.test(path) ? "extracted layout" : path && !/netlist\.sp$/.test(path) ? path.split("/").pop() ?? path : "netlist";
}

/** Short label of what a finished `sim.run` simulated, for the compare select and the legends. */
export function runLabel(job: Pick<Job, "id" | "request" | "backend">): string {
  return `${runSource(job)} · ${job.backend} · ${job.id}`;
}

/** A run's creation time as the cards show it (the raw text when it is not a date). */
export const when = (iso: string): string => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: "short", timeStyle: "medium" });
};

/**
 * Names of two compared runs. `name` is the backend title; `header` is the title and the source. When the titles are
 * equal, the name gains the source (if the sources differ), else the run's time, else its id; when the sources are
 * equal too, the header gains that time or id (the source is never shown twice).
 */
export function compareNames(
  a: Pick<Job, "id" | "request" | "backend" | "created_at">,
  b: Pick<Job, "id" | "request" | "backend" | "created_at">,
  titles?: Record<string, string>,
): { name: string; header: string }[] {
  const runs = [a, b];
  const title = runs.map((j) => backendTitle(j.backend, titles));
  const src = runs.map(runSource);
  const sameTitle = title[0] === title[1];
  const sameSource = src[0] === src[1];
  const times = runs.map((j) => when(j.created_at));
  const extra = runs.map((j, i) => (times[0] !== times[1] ? times[i]! : j.id));
  return runs.map((_, i) => {
    const t = title[i]!;
    if (!sameTitle) return { name: t, header: `${t} (${src[i]})` };
    if (!sameSource) return { name: `${t} (${src[i]})`, header: `${t} (${src[i]})` };
    return { name: `${t} (${extra[i]})`, header: `${t} (${src[i]}, ${extra[i]})` };
  });
}
