import type { JsonSchema } from "./types";
import { ApiError } from "./client";
import { getJson } from "./http";

/** One placer or router a backend offers (contract of GET /api/v1/backends/{name}/algorithms). */
export type AlgorithmInfo = {
  name: string;
  label: string;
  description: string;
  options_schema: JsonSchema;
  /** Picker group: the plugin's origin ("Reference (AICDO)", "Project plugins", "MAGICAL", ...). */
  group?: string;
  default: boolean;
  available: boolean;
  reason?: string | null;
};

export type AlgorithmKind = "placer" | "router" | "cell";

/** Algorithms of a backend (for the process `pdk`, which can change what a cell generator offers); an unknown endpoint (404) means the backend lists none. */
export async function fetchAlgorithms(backend: string, kind: AlgorithmKind, pdk?: string): Promise<AlgorithmInfo[]> {
  try {
    return await getJson<AlgorithmInfo[]>(`backends/${encodeURIComponent(backend)}/algorithms`, { kind, ...(pdk ? { pdk } : {}) });
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) return [];
    throw e;
  }
}

/**
 * One router or placer of the flat list a stage offers (contract of
 * GET /api/v1/designs/{name}/stages/{stage}/algorithms): a plugin (runs on the backend that hosts it) or a
 * backend's own engine. Picking it sends the request to `backend` with `<field>` = `name`.
 */
export type AlgorithmEntry = {
  id: string;
  /** The algorithm name as the backend takes it ("" = the backend's own engine). */
  name: string;
  title: string;
  group: string;
  kind: "plugin" | "engine";
  /** Request field the name goes in. */
  field: "placer" | "router";
  /** Backend the request runs on (the host of a plugin). */
  backend: string;
  /** Title of the host backend of a plugin. */
  host?: string | null;
  /** Who offers it (the Backend select): a backend id, or a provider name (aicdo, a plugin origin). */
  provider: string;
  provider_title: string;
  description?: string;
  available: boolean;
  reason?: string;
  /** Can take the design's current placement / layout (only judged with a design). */
  compatible: boolean;
  compat_reason?: string;
  /** The entry the stage uses when none is picked. */
  default: boolean;
  /** The backend's own default algorithm. */
  backend_default: boolean;
  options_schema: JsonSchema;
};

/** One entry of the Backend select of Placing / Routing: who offers placers / routers. */
export type AlgorithmProvider = {
  id: string;
  title: string;
  count: number;
  available: boolean;
  reason?: string;
  /** Some usable router of it can take the design's layout / placement. */
  compatible: boolean;
  compat_reason?: string;
  default: boolean;
};

/** Contract of GET /designs/{name}/stages/{stage}/algorithms. */
export type StageAlgorithms = { providers: AlgorithmProvider[]; entries: AlgorithmEntry[] };
