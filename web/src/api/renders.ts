import type { LayoutRef } from "./types";
import type { LayoutViewData } from "../lib/layoutView";
import type { Job } from "./types";
import { getJson, postJson } from "./http";

export type RenderStage = "cell" | "placing" | "routing";

/** A succeeded cell/placing/routing job of a design (GET /api/v1/designs/{name}/renders). */
export type RenderInfo = {
  job: string;
  backend: string;
  op: string;
  action: string | null;
  stage: string;
  created_at: string;
  finished_at: string | null;
  layout: LayoutRef | null;
  gds: string | null;
  cell: string | null;
  viewable: boolean;
  reason: string | null;
  snapshot: boolean;
  /** This render is the design's current layout (not just the stage's last job). */
  current: boolean;
  /** The GDS is a gallery of every device the backend generated (cell renders). */
  gallery: boolean;
  /** The job's own preview layout (what the design showed after it, e.g. the native devices row) has a snapshot. */
  preview: boolean;
  metrics: Record<string, number | string>;
  drc: number | null;
  /** e.g. "mock PDK", "template cell". */
  badges: string[];
  /** Created for comparison; not applied to the design. */
  render_only: boolean;
  /** The job exported a placement another backend can route (Routing: "Placement source"). */
  placement: boolean;
};

export type BackendRenders = { backend: string; renders: RenderInfo[] };
export type DesignRenders = { design: string; stage: string; backends: BackendRenders[] };

export function fetchRenders(design: string, stage: RenderStage): Promise<DesignRenders> {
  return getJson<DesignRenders>(`designs/${encodeURIComponent(design)}/renders`, { stage });
}

/** Viewer data of one render. */
export function fetchRenderView(design: string, job: string, cell?: string | null, maxShapes?: number, preview?: boolean): Promise<LayoutViewData> {
  return getJson<LayoutViewData>(`designs/${encodeURIComponent(design)}/renders/${encodeURIComponent(job)}/view`, { cell: cell ?? undefined, max_shapes: maxShapes, preview: preview ? "true" : undefined });
}

/** Create the cell on several backends (default: all that can), one after the other, without replacing the design's layout. */
export function createCellRenders(design: string, body: { backends?: string[]; options?: Record<string, Record<string, unknown>> } = {}): Promise<Job> {
  return postJson<Job>(`designs/${encodeURIComponent(design)}/renders/cell`, body);
}
