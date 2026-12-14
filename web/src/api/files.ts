import { ApiError, buildUrl } from "./client";
import { getJson } from "./http";
import { useSettings } from "../store/settings";

/** A directory the file browser may list (contract of GET /api/v1/files/roots). */
export type FileRoot = { id: string; label: string; path: string; kind: "project" | "design" | "backend" | "pdk" | "config" | "system" };
export type FsEntry = { name: string; type: "dir" | "file"; size: number | null; mtime: number | null };
export type FsListing = { root: string; path: string; abs: string; parent: string | null; entries: FsEntry[] };
export type UploadedFile = { name: string; path: string; size: number };
export type UploadBatch = { batch: string; dir: string; files: UploadedFile[] };

export function fetchRoots(design?: string | null): Promise<FileRoot[]> {
  return getJson<FileRoot[]>("files/roots", design ? { design } : {});
}

export function fetchListing(root: string, path: string, design?: string | null): Promise<FsListing> {
  return getJson<FsListing>("files", { root, path, ...(design ? { design } : {}) });
}

/** Upload several files together into the design's uploads/<batch>/; returns their absolute paths. */
export async function uploadBatch(design: string, files: File[]): Promise<UploadBatch> {
  const st = useSettings.getState();
  const fd = new FormData();
  for (const f of files) fd.append("files", f);
  const headers: Record<string, string> = {};
  if (st.token) headers["Authorization"] = `Bearer ${st.token}`;
  const res = await fetch(buildUrl(st.server, `designs/${encodeURIComponent(design)}/files`), { method: "POST", headers, body: fd });
  if (!res.ok) {
    let detail: unknown;
    try { const j = (await res.json()) as { detail?: unknown }; detail = j.detail ?? j; } catch { detail = res.statusText; }
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as UploadBatch;
}
