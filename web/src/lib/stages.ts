import type { JsonSchema, LayoutRef, StageStatus, StageStatusName } from "../api/types";

export const STAGE_ORDER = ["netlist", "cell", "placing", "routing", "verification", "simulation", "generation"] as const;
export type StageId = (typeof STAGE_ORDER)[number];

/** Stages `Run from here` / the flow dialog treat as the layout flow, in order. */
export const LAYOUT_STAGES: readonly string[] = ["cell", "placing", "routing", "verification"];

export const STAGE_LABELS: Record<string, string> = {
  netlist: "Netlist", cell: "Cell creation", placing: "Placing", routing: "Routing",
  verification: "Verification", simulation: "Simulation", generation: "Generation",
};

export function stageNumber(id: string): number {
  return STAGE_ORDER.indexOf(id as StageId) + 1;
}

export type Dot = { state: StageStatusName; label: string; css: "idle" | "running" | "done" | "failed" | "stale" };

const DOT_LABEL: Record<StageStatusName, string> = {
  idle: "not run", running: "running", done: "done", failed: "failed", stale: "stale (inputs changed)",
};

/** Map a stage status (from the API) to the sidebar status dot. Unknown values fall back to idle. */
export function statusDot(status: string | undefined | null): Dot {
  const s = (status && status in DOT_LABEL ? status : "idle") as StageStatusName;
  return { state: s, label: DOT_LABEL[s], css: s };
}

/** Status per stage id, in order, for a stage list that may be missing (before first load). */
export function sidebarStatuses(stages: StageStatus[] | null): { id: string; label: string; dot: Dot }[] {
  return STAGE_ORDER.map((id) => {
    const st = stages?.find((s) => s.id === id);
    return { id, label: st?.label ?? STAGE_LABELS[id] ?? id, dot: statusDot(st?.state?.status) };
  });
}

/** Request fields the design supplies; the stage page does not ask for them. */
export const DESIGN_FILLED = ["netlist_path", "netlist_text", "path", "layout", "layout_path", "cell", "name", "top", "pdk", "spec", "text", "placement_path"];

/** Fields to hide for one op. Import-style ops need an explicit `path`. */
export function hiddenFields(op: string | null): string[] {
  if (op === "netlist.import") return DESIGN_FILLED.filter((f) => f !== "path");
  if (op === "netlist.export") return DESIGN_FILLED.filter((f) => f !== "path");
  return DESIGN_FILLED;
}

/**
 * Request fields a stage form does not show for the selected backend, by what the op's schema says about them:
 * `x-filled-by` (the design or the engine fills it, nobody is asked) and `x-feature` (only backends with that
 * capability feature take it; `takes` lists the ones the selected backend does).
 */
export function notAsked(schema: JsonSchema | null | undefined, takes: readonly string[] | undefined): string[] {
  return Object.entries(schema?.properties ?? {})
    .filter(([k, p]) => typeof p["x-filled-by"] === "string" || (typeof p["x-feature"] === "string" && !(takes ?? []).includes(k)))
    .map(([k]) => k);
}

/** The request schema without the hidden top-level properties. */
export function hideFields(schema: JsonSchema, hidden: readonly string[]): JsonSchema {
  const props = schema.properties ?? {};
  const kept = Object.fromEntries(Object.entries(props).filter(([k]) => !hidden.includes(k)));
  const out: JsonSchema = { ...schema, properties: kept };
  if (schema.required) out.required = schema.required.filter((r) => !hidden.includes(r));
  return out;
}

export function describeLayout(ref: LayoutRef | null | undefined): string {
  if (!ref) return "none yet";
  switch (ref.kind) {
    case "gds": return `gds file ${(ref.path ?? "").split("/").pop()}${ref.cell ? ` (cell ${ref.cell})` : ""}`;
    case "session": return `canvas ${ref.canvas} (${ref.backend})`;
    case "align_run": return `ALIGN run ${(ref.run_dir ?? "").split("/").slice(-2).join("/")}`;
    case "native": return `native run ${(ref.run_dir ?? "").split("/").slice(-2).join("/")}`;
    case "magical_run": return `MAGICAL run ${(ref.run_dir ?? "").split("/").slice(-2).join("/")}`;
  }
}

/** Why a preview cannot be rendered, or null when it can. */
export function previewBlocker(ref: LayoutRef | null | undefined): string | null {
  if (!ref) return "no layout yet";
  if (ref.kind === "gds" || ref.kind === "session" || ref.preview_path) return null;
  if (ref.kind !== "align_run") return "the layout is a run directory without a GDS; run the next stage first";
  return "the layout is an ALIGN placement run; route it to get a GDS to preview";
}

/** What a run directory's preview GDS shows ("Preview: unplaced devices" after cell creation), or null for a real GDS. */
export function previewLabel(ref: LayoutRef | null | undefined): string | null {
  if (!ref || ref.kind === "gds" || ref.kind === "session" || !ref.preview_path) return null;
  const unplaced = /(^|[\\/])devices_preview\.gds$/.test(ref.preview_path) || (ref.preview_cell ?? "").endsWith("_devices");
  return unplaced ? "Preview: unplaced devices (run placement to arrange them)" : "Placement preview (not routed yet)";
}

/** Stage entries for `Run from here`: this stage (with its action unless default) and later layout stages. */
export function fromHereStages(stage: string, action: string | null, defaultAction: string): string[] {
  const idx = LAYOUT_STAGES.indexOf(stage);
  const first = action && action !== defaultAction ? `${stage}:${action}` : stage;
  if (idx < 0) return [first];
  return [first, ...LAYOUT_STAGES.slice(idx + 1)];
}
