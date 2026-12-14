export type JsonSchema = {
  type?: string | string[];
  properties?: Record<string, JsonSchema>;
  required?: string[];
  items?: JsonSchema;
  anyOf?: JsonSchema[];
  oneOf?: JsonSchema[];
  allOf?: JsonSchema[];
  enum?: unknown[];
  const?: unknown;
  default?: unknown;
  title?: string;
  description?: string;
  $ref?: string;
  $defs?: Record<string, JsonSchema>;
  additionalProperties?: boolean | JsonSchema;
  minimum?: number;
  maximum?: number;
  [k: string]: unknown;
};

export type OpInfo = {
  name: string;
  domain: string;
  summary: string;
  request: JsonSchema;
  result: JsonSchema;
};

export type ProbeResult = { available: boolean; version: string | null; details: Record<string, unknown>; reason?: string };

export type AlgorithmInfo = {
  name: string;
  label: string;
  description: string;
  /** JSON Schema object (properties with type, default, enum, minimum, maximum, description). */
  options_schema: JsonSchema;
  default: boolean;
  available: boolean;
  reason: string;
};

export type AlgorithmKind = "placer" | "router";

export type BackendInfo = {
  name: string;
  /** Human-readable name ("AICL Co-Pilot Studio"); the id `name` is what configs use. */
  title: string;
  domains: string[];
  ops: string[];
  worker: boolean;
  probe: ProbeResult | null;
  error: string | null;
};

export type JobState = "queued" | "running" | "succeeded" | "failed" | "cancelled";
export const TERMINAL_STATES: readonly JobState[] = ["succeeded", "failed", "cancelled"];

export type JobEvent = { seq: number; ts: string; kind: string; data: Record<string, unknown> };

export type Job = {
  id: string;
  op: string;
  backend: string;
  request: Record<string, unknown>;
  state: JobState;
  run_dir: string;
  events: JobEvent[];
  result: Record<string, unknown> | null;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
};

/** `GET /jobs/activity`: a job without its events and result. */
export type JobActivity = {
  id: string; op: string; backend: string; state: JobState;
  design: string | null; stage: string | null; action: string | null;
  created_at: string; finished_at: string | null;
};

/** `POST /jobs/clear`: which finished jobs to delete (every given field must match; none = all finished). */
export type ClearJobsBody = {
  ids?: string[];
  /** Jobs of this design (when it exists, only those created after it). */
  design?: string;
  stage?: string;
  action?: string;
  /** Only these finished states (default: succeeded, failed, cancelled). */
  states?: JobState[];
  /** Only jobs created before this ISO timestamp. */
  older_than?: string;
  /** Report what would go, delete nothing. */
  dry_run?: boolean;
};
export type SkippedJob = { id: string; reason: string };
/** What a clear deleted (or, `dry_run`, would delete) and what it kept, with why. */
export type CleanupReport = { dry_run: boolean; deleted: string[]; skipped: SkippedJob[]; bytes: number };

export type Candidate = { backend: string; accepted: boolean; reason: string };
export type RoutingDecision = {
  op: string;
  backend: string;
  source: "explicit" | "default" | "fallback";
  explanation: string;
  candidates: Candidate[];
};

export type ArtifactFile = { name: string; size: number };
export type PdkInfo = {
  name: string;
  description: string;
  root: string | null;
  installed: boolean;
  default: boolean;
  drc_variants: string[];
};
/** A primitive the schematic editor can add (GET /pdks/{name}/devices): its model and how a card spells it. */
export type PdkDevice = {
  kind: string;
  model: string;
  letter: string;
  pins: string[];
  params: Record<string, string>;
  label: string;
};
export type ConfigLayer = { path: string; exists: boolean; active: boolean; mtime: number | null };
/** The server's live project config: its files, when it was read and whether the last reload failed. */
export type ConfigStatus = {
  layers: ConfigLayer[];
  version: number;
  loaded_at: number;
  error: string | null;
  error_at: number | null;
  reloaded: boolean;
  restart_required: string[];
};

export type Health = { status: string; version: string; project: string; pdk: string | null };

// ---- designs and stages -------------------------------------------------------

export type LayoutRef = {
  kind: "gds" | "session" | "align_run" | "native" | "magical_run";
  path?: string | null;
  cell?: string | null;
  backend?: string | null;
  canvas?: string | null;
  run_dir?: string | null;
  /** GDS that shows the current state of a run-directory layout. */
  preview_path?: string | null;
  /** Cell to show in preview_path when it differs from `cell`. */
  preview_cell?: string | null;
  /** device_lib.json of the design's device library (backend-neutral cell), when the cell has one. */
  device_lib?: string | null;
};

export type LibrarySummary = {
  producer: string;
  pdk: string;
  cell: string;
  device_cells: number;
  instances: number;
  labelled: boolean;
  devices: { cell: string; model: string | null; pins: string[]; count: number }[];
};

// ---- constraints and plugins ---------------------------------------------------

export type SymmetryPair = { a: string; b: string; axis: string };
/** Devices built or kept together. `style` is a PlacementStyle value (none, linear, interdigitated, common_centroid); `path` is the subcircuit instance path (a/b), empty for the top level. */
export type MatchingGroup = { name: string; devices: string[]; style: string; path?: string };
export type Constraints = {
  symmetry_pairs: SymmetryPair[];
  matching_groups: MatchingGroup[];
  aspect_ratio: number | null;
  aspect_tolerance: number;
  alignment: { devices: string[]; edge: string }[];
  ordering: { devices: string[]; direction: string }[];
  fixed: { device: string; x_um: number; y_um: number; orient: string | null }[];
  boundary: { width_um: number; height_um: number } | null;
  symmetric_nets?: { net_a: string; net_b: string; axis: string }[];
  self_symmetric?: string[];
  self_symmetric_nets?: string[];
  net_constraints?: { net: string; width_um: number | null; min_layer: string | null; max_layer: string | null }[];
};

export type PluginOrigin = "entry_point" | "project_file" | "config_path" | "worker";
export type PluginInfo = {
  name: string;
  kind: string;
  origin: PluginOrigin;
  version: string;
  title?: string;
  group?: string;
  description: string;
  /** JSON schema of the plugin's Options model (renders the options form). */
  options_schema: JsonSchema;
  error: string | null;
  source: string | null;
};

export type StageStatusName = "idle" | "running" | "done" | "failed" | "stale";

export type StageState = {
  backend?: string | null;
  action?: string | null;
  params?: Record<string, unknown>;
  status: StageStatusName;
  last_job?: string | null;
  outputs?: { kind: string; path: string }[];
  summary?: string;
};

/** A GDS cell made elsewhere that AICL places and routes as one fixed block (aicdo.ir.abstract.AbstractBlock). */
export type AbstractBlock = {
  cell: string;
  subckt?: string | null;
  gds_path?: string | null;
  netlist_path?: string | null;
  /** Subcircuit port -> GDS pin label, for ports whose names differ. */
  ports?: Record<string, string>;
  from_design?: string | null;
  replace?: boolean;
  /** Name of the abstract design in the AICL editor (default from the backend's naming pattern). */
  design?: string | null;
  /** Whether the cell holds its own substrate/well taps (null/absent: unknown). */
  taps?: boolean | null;
};

export type AbstractScanBody = { gds_path: string; netlist_path?: string; backend?: string };
export type AbstractScanCell = { cell: string; has_subckt: boolean | null; ports: string[] };
export type AbstractScan = { cells: AbstractScanCell[]; subckts: string[]; messages: string[]; job: string | null };

/** How a template run made the design netlist: Cell creation of a template-driven backend uses the same template and parameters. */
export type NetlistOrigin = { op: string; backend?: string | null; template: string; params: Record<string, unknown>; job?: string | null; sha256: string };

export type Design = {
  name: string;
  pdk: string | null;
  top: string | null;
  netlist: string | null;
  /** Original file name of an uploaded netlist (stored as `netlist`); null when typed in the editor. */
  netlist_name?: string | null;
  /** The generator template run that made the netlist (Netlist stage, From template), when one did. */
  netlist_origin?: NetlistOrigin | null;
  /** Id of the netlist template (GET /netlist-templates) the netlist was started from, when one was. */
  netlist_template?: string | null;
  layout: LayoutRef | null;
  constraints?: Constraints | null;
  abstracts?: AbstractBlock[];
  stages: Record<string, StageState>;
  created_at: string;
  updated_at: string;
};

export type BackendCompat = { backend: string; ok: boolean; reason: string; needs_export: boolean; recreates_cell?: boolean; uses_library?: boolean; /** The action runs from one of the backend's generator templates (BAG), not from the netlist. */ template_driven?: boolean; placement_from?: string | null; devices_from?: string | null; /** JSON Schema of the backend's own `options` for the action (capability feature), shown as form fields; a property may ask for a widget (`x-widget`) and be bound to the design (`x-bind`). */ options_schema?: JsonSchema; /** Request fields of the op that only some backends take (`x-feature` in the op's schema) and this one does. */ takes?: string[] };

export type ActionStatus = {
  id: string;
  label: string;
  op: string | null;
  reads: string[];
  writes: string[];
  missing_inputs: string[];
  default_backend: string | null;
  backends: BackendCompat[];
  /** Config policy for backends that cannot use the cell: rebuild it or refuse. */
  foreign_cell?: "rebuild" | "error";
};

export type StageStatus = {
  id: string;
  label: string;
  default_action: string;
  state: StageState;
  actions: ActionStatus[];
};

export type Diagnostic = { line: number; col: number; severity: "error" | "warning"; message: string };

export type DeviceRow = {
  name: string;
  kind: string;
  scope: string;
  terminals: string[];
  model: string | null;
  params: Record<string, number | string>;
  line: number | null;
};

export type NetlistState = { text: string; name?: string | null; diagnostics: Diagnostic[]; devices: DeviceRow[]; detected_pdk?: string | null; /** Cells that can be the design's top cell. */ subckts?: string[] };

/** A backend-independent netlist template (GET /netlist-templates, aicdo.templates). */
export type NetlistTemplatePort = { name: string; role: "supply" | "ground" | "input" | "output" | "bias" | "clock" | "inout" };
export type NetlistTemplateInfo = {
  id: string;
  name: string;
  description: string;
  category: string;
  top: string;
  ports: NetlistTemplatePort[];
  pdks: string[];
  /** Suggested testbench kind id (amp_open, inv_vtc, tran, ...; GET /sim/testbenches). */
  testbench: string;
  /** Port -> role of the suggested testbench (the rail's role names: input+, output, supply, ...). */
  testbench_roles: Record<string, string>;
  /** Port -> value of its bias_v / bias_i role. */
  testbench_bias: Record<string, string>;
  /** Parameters of the suggested testbench (the kind's defaults apply to the rest). */
  testbench_params: Record<string, string>;
  /** One line on how the suggested testbench treats the circuit (polarity of the inputs, ...). */
  testbench_note?: string;
  /** Templates whose subcircuits this one instances (a hierarchical template). */
  uses: string[];
  /** Whether the template supports the PDK asked for (null: none asked). */
  supported: boolean | null;
};
/** One template with its netlist text rendered for the PDK (`text` is null without a supported PDK; `message` says why). */
export type NetlistTemplateDetail = NetlistTemplateInfo & { pdk: string | null; text: string | null; subckts: string[]; vdd: number | null; message: string | null };

/** Result of splitting a subcircuit off a design: the design with its new abstract block, and the new design. */
export type SplitSubcktResult = { design: Design; sub: Design };

export type DevicePatch = {
  name?: string;
  model?: string;
  terminals?: string[];
  params?: Record<string, number | string | null>;
};

export type UploadResult = { name: string; role: string; size: number; design: Design; netlist: NetlistState | null };

export type Trace = { name: string; analysis: string; x_label: string; x: number[]; y: number[] };
