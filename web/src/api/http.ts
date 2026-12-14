import { ApiError, buildUrl } from "./client";
import { useSettings } from "../store/settings";

export type Params = Record<string, string | number | boolean | null | undefined>;

/** GET a JSON endpoint under /api/v1 with the stored token and server (for endpoints the shared client lacks). */
export async function getJson<T>(path: string, params?: Params): Promise<T> {
  return send<T>("GET", path, params);
}

export async function postJson<T>(path: string, body: unknown): Promise<T> {
  return send<T>("POST", path, undefined, body);
}

export async function putJson<T>(path: string, body: unknown): Promise<T> {
  return send<T>("PUT", path, undefined, body);
}

/** DELETE an endpoint that answers 204 (no body). */
export async function deleteJson(path: string, params?: Params): Promise<void> {
  await send<void>("DELETE", path, params);
}

async function send<T>(method: string, path: string, params?: Params, body?: unknown): Promise<T> {
  const st = useSettings.getState();
  const headers: Record<string, string> = {};
  if (st.token) headers["Authorization"] = `Bearer ${st.token}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch(buildUrl(st.server, path, params), { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  if (!res.ok) {
    let detail: unknown;
    try { const j = (await res.json()) as { detail?: unknown }; detail = j.detail ?? j; } catch { detail = res.statusText; }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}
