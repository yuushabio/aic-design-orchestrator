import type {
  AbstractBlock, AbstractScan, AbstractScanBody, AlgorithmInfo, AlgorithmKind, ArtifactFile, BackendInfo, Constraints, Design, DevicePatch, Health, Job, JobActivity, PdkDevice, PdkInfo, NetlistState, NetlistTemplateDetail, NetlistTemplateInfo, OpInfo, PluginInfo, RoutingDecision, SplitSubcktResult,
  BackendCompat, CleanupReport, ClearJobsBody, ConfigStatus, LibrarySummary, StageStatus, UploadResult,
} from "./types";
import type { StageAlgorithms } from "./algorithms";
import type { LayoutViewData, MarkerSet } from "../lib/layoutView";

export class ApiError extends Error {
  constructor(public status: number, public detail: unknown, message?: string) {
    super(message ?? formatDetail(detail) ?? `HTTP ${status}`);
    this.name = "ApiError";
  }
}

export function formatDetail(detail: unknown): string | undefined {
  if (detail == null) return undefined;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((d) => {
        if (d && typeof d === "object" && "msg" in d) {
          const loc = Array.isArray((d as { loc?: unknown[] }).loc)
            ? (d as { loc: unknown[] }).loc.join(".")
            : "";
          return loc ? `${loc}: ${String((d as { msg: unknown }).msg)}` : String((d as { msg: unknown }).msg);
        }
        return JSON.stringify(d);
      })
      .join("; ");
  }
  return JSON.stringify(detail);
}

export type ClientOptions = {
  getToken?: () => string | null | undefined;
  /** Server base URL override; empty means same origin relative (./). */
  getBase?: () => string | null | undefined;
  fetchImpl?: typeof fetch;
  /** Called for every failed request (HTTP error or network failure) before it is thrown, e.g. to log it in the console panel. */
  onError?: (info: { method: string; path: string; error: unknown }) => void;
  /** Used to resolve relative URLs for WebSockets. */
  locationHref?: () => string;
};

export function buildUrl(base: string | null | undefined, path: string, params?: Record<string, string | number | boolean | null | undefined>): string {
  const b = base && base.trim() ? base.trim().replace(/\/+$/, "") + "/" : "./";
  let url = `${b}api/v1/${path.replace(/^\/+/, "")}`;
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params ?? {})) {
    if (v !== undefined && v !== null && v !== "") qs.set(k, String(v));
  }
  const s = qs.toString();
  if (s) url += (url.includes("?") ? "&" : "?") + s;
  return url;
}

export function createClient(opts: ClientOptions = {}) {
  const f = (...a: Parameters<typeof fetch>) => (opts.fetchImpl ?? fetch)(...a);
  const url = (path: string, params?: Record<string, string | number | boolean | null | undefined>) =>
    buildUrl(opts.getBase?.(), path, params);

  async function request<T>(method: string, path: string, params?: Record<string, string | number | boolean | null | undefined>, body?: unknown): Promise<T> {
    const headers: Record<string, string> = {};
    const tok = opts.getToken?.();
    if (tok) headers["Authorization"] = `Bearer ${tok}`;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    let res: Response;
    try {
      res = await f(url(path, params), {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch (e) {
      opts.onError?.({ method, path, error: e });
      throw e;
    }
    if (!res.ok) {
      let detail: unknown;
      try {
        const j = (await res.json()) as { detail?: unknown };
        detail = j.detail ?? j;
      } catch {
        detail = res.statusText;
      }
      const err = new ApiError(res.status, detail);
      opts.onError?.({ method, path, error: err });
      throw err;
    }
    return (await res.json()) as T;
  }

  return {
    url,
    health: () => request<Health>("GET", "health"),
    /** The config files in use and whether the last (automatic) reload failed. */
    configStatus: () => request<ConfigStatus>("GET", "config"),
    /** Read the config files again now; an invalid file keeps the last good config (`error` in the result). */
    reloadConfig: () => request<ConfigStatus>("POST", "config/reload"),
    pdks: () => request<PdkInfo[]>("GET", "pdks"),
    backends: (probe = false) => request<BackendInfo[]>("GET", "backends", { probe: probe ? "true" : undefined }),
    algorithms: (backend: string, kind: AlgorithmKind) =>
      request<AlgorithmInfo[]>("GET", `backends/${encodeURIComponent(backend)}/algorithms`, { kind }),
    plugins: (kind?: string) => request<PluginInfo[]>("GET", "plugins", { kind }),
    reloadPlugins: () => request<PluginInfo[]>("POST", "plugins/reload"),
    ops: (domain?: string) => request<OpInfo[]>("GET", "ops", { domain }),
    op: (name: string) => request<OpInfo>("GET", `ops/${encodeURIComponent(name)}`),
    explain: (op: string, backend?: string) =>
      request<RoutingDecision>("POST", `explain/${encodeURIComponent(op)}`, { backend }),
    submit: (op: string, body: Record<string, unknown>, backend?: string, wait?: boolean) =>
      request<Job>("POST", `ops/${encodeURIComponent(op)}`, { backend, wait: wait ? "true" : undefined }, body),
    // ---- designs and stages
    designs: () => request<Design[]>("GET", "designs"),
    design: (n: string) => request<Design>("GET", `designs/${encodeURIComponent(n)}`),
    createDesign: (body: { name: string; pdk?: string; top?: string; netlist?: string; netlist_name?: string }) =>
      request<Design>("POST", "designs", undefined, body),
    /** Change the top cell (empty: detect again) and/or process of a design. */
    patchDesign: (n: string, body: { top?: string; pdk?: string }) => request<Design>("PATCH", `designs/${encodeURIComponent(n)}`, undefined, body),
    /** Delete a design; with `jobs`, also its (now orphaned) jobs, except ones another design still uses. */
    deleteDesign: (n: string, opts: { jobs?: boolean } = {}) =>
      request<{ deleted: string; jobs?: CleanupReport }>("DELETE", `designs/${encodeURIComponent(n)}`, { jobs: opts.jobs ? "true" : undefined }),
    /** Declare the design's abstract blocks (replaces the list; AICL cell and generation stages). */
    setAbstracts: (n: string, blocks: AbstractBlock[]) =>
      request<Design>("PUT", `designs/${encodeURIComponent(n)}/abstracts`, undefined, blocks),
    /** List the top cells of a GDS (AICL `abstract scan`), with the netlist's matching subcircuits. */
    scanAbstracts: (n: string, body: AbstractScanBody) =>
      request<AbstractScan>("POST", `designs/${encodeURIComponent(n)}/abstracts/scan`, undefined, body),
    /** Replace the design's shared layout constraints (the form fields bound with `x-bind: constraints.<kind>` save here); the cell stage and later go stale. */
    setConstraints: (n: string, constraints: Constraints) =>
      request<Design>("PUT", `designs/${encodeURIComponent(n)}/constraints`, undefined, constraints),
    designStages: (n: string) => request<StageStatus[]>("GET", `designs/${encodeURIComponent(n)}/stages`),
    /** Backends that can run a stage action; with `placement_from` (Routing), those that can route that placement. */
    stageBackends: (n: string, stage: string, q: { action?: string; placement_from?: string; pdk?: string; foreign_cell?: string } = {}) =>
      request<BackendCompat[]>("GET", `designs/${encodeURIComponent(n)}/stages/${encodeURIComponent(stage)}/backends`, q),
    /** The placers / routers a stage offers: the providers (Backend select) and their entries (plugins and backends' own engines), with availability and compatibility. */
    stageAlgorithms: (n: string, stage: string, q: { action?: string; placement_from?: string; pdk?: string } = {}) =>
      request<StageAlgorithms>("GET", `designs/${encodeURIComponent(n)}/stages/${encodeURIComponent(stage)}/algorithms`, q),
    runStage: (n: string, stage: string, body: { action?: string; backend?: string; params?: Record<string, unknown> }) =>
      request<Job>("POST", `designs/${encodeURIComponent(n)}/stages/${encodeURIComponent(stage)}/run`, undefined, body),
    /** Render the design's layout to a PNG (exports a session canvas first); waits for the parent job. */
    preview: (n: string) => request<Job>("POST", `designs/${encodeURIComponent(n)}/preview`, { wait: "true" }),
    runFlow: (n: string, body: { stages?: string[]; backends?: Record<string, string>; params?: Record<string, Record<string, unknown>> }) =>
      request<Job>("POST", `designs/${encodeURIComponent(n)}/flow`, undefined, body),
    /** The design layout's device library summary, or null. */
    deviceLibrary: (n: string) => request<LibrarySummary | null>("GET", `designs/${encodeURIComponent(n)}/device-library`),
    netlist: (n: string) => request<NetlistState>("GET", `designs/${encodeURIComponent(n)}/netlist`),
    putNetlist: (n: string, text: string) =>
      request<NetlistState>("PUT", `designs/${encodeURIComponent(n)}/netlist`, undefined, { text }),
    /** The backend-independent netlist templates; with a PDK each says whether it supports it. */
    netlistTemplates: (pdk?: string) => request<NetlistTemplateInfo[]>("GET", "netlist-templates", { pdk }),
    /** One template with its netlist text rendered for the PDK. */
    netlistTemplate: (id: string, pdk?: string) => request<NetlistTemplateDetail>("GET", `netlist-templates/${encodeURIComponent(id)}`, { pdk }),
    /** Set the design's netlist from a template (rendered for the design's PDK); later stages go stale. */
    netlistFromTemplate: (n: string, template: string, pdk?: string, netlistFile?: string) =>
      request<NetlistState>("POST", `designs/${encodeURIComponent(n)}/netlist/from-template`, undefined, { template, pdk, netlist_file: netlistFile }),
    /** Make a subcircuit of the design's netlist a design of its own and an abstract block (`from_design`) of this one. */
    splitSubckt: (n: string, subckt: string, name?: string) =>
      request<SplitSubcktResult>("POST", `designs/${encodeURIComponent(n)}/subckts/split`, undefined, { subckt, name }),
    patchDevice: (n: string, dev: string, changes: DevicePatch, scope?: string) =>
      request<NetlistState>("PATCH", `designs/${encodeURIComponent(n)}/netlist/devices/${encodeURIComponent(dev)}`, { scope }, changes),
    /** A JSON sidecar kept per design under `data/<key>.json` (the schematic layout); `null` when there is none. */
    designData: (n: string, key: string) => request<unknown>("GET", `designs/${encodeURIComponent(n)}/data/${encodeURIComponent(key)}`),
    putDesignData: (n: string, key: string, value: unknown) =>
      request<unknown>("PUT", `designs/${encodeURIComponent(n)}/data/${encodeURIComponent(key)}`, undefined, value),
    /** The primitives the schematic editor can add for a PDK (models, pins, default parameters). */
    pdkDevices: (pdk: string) => request<PdkDevice[]>("GET", `pdks/${encodeURIComponent(pdk)}/devices`),
    upload: async (n: string, file: File, role: "netlist" | "gds" | "other", cell?: string): Promise<UploadResult> => {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("role", role);
      if (cell) fd.append("cell", cell);
      const headers: Record<string, string> = {};
      const tok = opts.getToken?.();
      if (tok) headers["Authorization"] = `Bearer ${tok}`;
      const res = await f(url(`designs/${encodeURIComponent(n)}/files`), { method: "POST", headers, body: fd });
      if (!res.ok) {
        let detail: unknown;
        try { const j = (await res.json()) as { detail?: unknown }; detail = j.detail ?? j; } catch { detail = res.statusText; }
        throw new ApiError(res.status, detail);
      }
      return (await res.json()) as UploadResult;
    },
    jobs: () => request<Job[]>("GET", "jobs"),
    /** Every job as a slim row (no events or result): what the UI polls to notice a job that started or ended. */
    jobsActivity: () => request<JobActivity[]>("GET", "jobs/activity"),
    job: (id: string) => request<Job>("GET", `jobs/${encodeURIComponent(id)}`),
    cancel: (id: string) =>
      request<{ cancelled: boolean; job: Job }>("POST", `jobs/${encodeURIComponent(id)}/cancel`),
    /** Delete one finished job and its run directory (409 with the reason when it is running or a design still uses it). */
    deleteJob: (id: string) => request<{ deleted: string; freed?: number }>("DELETE", `jobs/${encodeURIComponent(id)}`),
    /** Delete the finished jobs the filter selects, never in-use or running ones; `dry_run` only reports. */
    clearJobs: (body: ClearJobsBody) => request<CleanupReport>("POST", "jobs/clear", undefined, body),
    /** Job id -> why a design still needs it (its current layout, a stage's last job, ...). */
    jobsInUse: () => request<Record<string, string>>("GET", "jobs/in-use"),
    /** Layers, flattened shapes, labels and cell tree of the design's layout for the canvas viewer. */
    layoutView: (n: string, cell?: string | null, maxShapes?: number) =>
      request<LayoutViewData>("GET", `designs/${encodeURIComponent(n)}/layout/view`, { cell: cell ?? undefined, max_shapes: maxShapes }),
    /** Viewer data of a GDS artifact of a job. */
    artifactView: (id: string, name: string, cell?: string | null, maxShapes?: number) =>
      request<LayoutViewData>("GET", `jobs/${encodeURIComponent(id)}/artifacts/${name.split("/").map(encodeURIComponent).join("/")}/view`, { cell: cell ?? undefined, max_shapes: maxShapes }),
    /** DRC markers per category from the .lyrdb of a verification job. */
    layoutMarkers: (n: string, job: string) =>
      request<MarkerSet>("GET", `designs/${encodeURIComponent(n)}/layout/markers`, { job }),
    artifacts: (id: string) => request<ArtifactFile[]>("GET", `jobs/${encodeURIComponent(id)}/artifacts`),
    artifactUrl: (id: string, name: string): string =>
      url(`jobs/${encodeURIComponent(id)}/artifacts/${name.split("/").map(encodeURIComponent).join("/")}`),
    /** Fetch an artifact as a Blob (sends the bearer token, unlike a plain link). */
    artifactBlob: async (id: string, name: string): Promise<Blob> => {
      const headers: Record<string, string> = {};
      const tok = opts.getToken?.();
      if (tok) headers["Authorization"] = `Bearer ${tok}`;
      const res = await f(
        url(`jobs/${encodeURIComponent(id)}/artifacts/${name.split("/").map(encodeURIComponent).join("/")}`),
        { headers },
      );
      if (!res.ok) throw new ApiError(res.status, res.statusText);
      return res.blob();
    },
    /** The first `maxBytes` of a text artifact (a Range request; the whole file when the server ignores it). */
    artifactText: async (id: string, name: string, maxBytes: number): Promise<{ text: string; truncated: boolean; size: number }> => {
      const headers: Record<string, string> = { Range: `bytes=0-${maxBytes - 1}` };
      const tok = opts.getToken?.();
      if (tok) headers["Authorization"] = `Bearer ${tok}`;
      const res = await f(
        url(`jobs/${encodeURIComponent(id)}/artifacts/${name.split("/").map(encodeURIComponent).join("/")}`),
        { headers },
      );
      if (!res.ok) throw new ApiError(res.status, res.statusText);
      const buf = new Uint8Array(await res.arrayBuffer());
      const total = Number(/\/(\d+)\s*$/.exec(res.headers.get("Content-Range") ?? "")?.[1] ?? buf.length);
      const head = buf.length > maxBytes ? buf.subarray(0, maxBytes) : buf;
      return { text: new TextDecoder("utf-8").decode(head), truncated: total > head.length, size: total };
    },
    /** WebSocket URL for the job event stream. Token goes in the query string. */
    eventsUrl: (id: string, fromSeq = 0): string => {
      const href = opts.locationHref?.() ?? (typeof location !== "undefined" ? location.href : "http://localhost/");
      const abs = new URL(url(`jobs/${encodeURIComponent(id)}/events`, { from_seq: fromSeq, token: opts.getToken?.() || undefined }), href);
      abs.protocol = abs.protocol === "https:" ? "wss:" : "ws:";
      return abs.toString();
    },
  };
}

export type Client = ReturnType<typeof createClient>;
