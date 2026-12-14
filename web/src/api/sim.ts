import type { Job } from "./types";
import { getJson, postJson } from "./http";

/** A place of a testbench that a port can fill (GET /api/v1/sim/testbenches). */
/** `when`: the slot, parameter or metric applies only while every parameter named has one of the listed values. */
export type TbWhen = Record<string, string[]>;
export type TbSlot = { id: string; label: string; roles: string[]; required: boolean; help: string; when?: TbWhen };
export type TbParam = { name: string; label: string; default: string; unit: string; help: string; choices: string[]; choice_labels?: Record<string, string>; when?: TbWhen; advanced?: boolean };
export type TbMetric = { name: string; label: string; unit: string; when?: TbWhen };
export type TbKind = { id: string; label: string; group: string; summary: string; slots: TbSlot[]; params: TbParam[]; metrics: TbMetric[]; /** Parameters the class fixes (they count as set, and are not editable). */ preset?: Record<string, string> };
export type Testbenches = { kinds: TbKind[]; roles: string[] };

/** A source or load the user adds on a node besides the class's roles (server `ExtraPort`): `v` / `i` take dc / ac / wave, `r` / `c` / `l` a value. */
export type ExtraBody = { node: string; kind: "v" | "i" | "r" | "c" | "l"; ref?: string; name?: string; dc?: string; ac?: string; wave?: string; value?: string };
export type TbBody = { kind: string; roles: Record<string, string>; params: Record<string, string>; bias: Record<string, string>; extra?: ExtraBody[]; /** Internal nets of the netlist the extra ports may use. */ nets?: string[] };
/** One element of the generated bench between nodes `a` and `b` (a port, "0" or an internal tb_ node). */
export type TbPart = { kind: "v" | "i" | "c" | "r" | "l" | "e" | string; name: string; a: string; b: string; label: string; note: string };
export type TbPin = { port: string; role: string; side: "left" | "right" | "top" | "bottom" | string };
export type TbMeasure = { name: string; label: string; unit: string; expr: string; what: string };
/** How the generated bench is wired: the ports as connected, the parts on them, the measures and their quantity. */
export type TbWiring = { pins: TbPin[]; parts: TbPart[]; measures: TbMeasure[]; notes: string[]; config: Record<string, string> };
/** The `sim.run` request pieces of a generated testbench. */
export type TbResult = { kind: string; request: Record<string, unknown>; warnings: string[]; wiring?: TbWiring };

/** One prerequisite of a simulation and what was found (GET /designs/{name}/sim/readiness). */
export type SimCheck = { ok: boolean; label: string; detail: string };
export type SimReadiness = { simulator: SimCheck; models: SimCheck; extraction: SimCheck; pdk: string | null; corners: string[]; default_corner: string | null };

export type SimPorts = { subckts: string[]; top: string | null; ports: string[]; /** Internal nets of the top subcircuit (not ports). */ nets?: string[] };

export type ExtractMode = "devices" | "parasitics";
export type ExtractBackend = { backend: string; ok: boolean; reason: string; via: "extract" | "session" };
export type ExtractChoice = { mode: ExtractMode; label: string; ok: boolean; reason: string; backends: ExtractBackend[] };
export type SimSources = { design: string; job: string | null; choices: ExtractChoice[] };

export type SimLayoutBody = { job: string | null; mode: ExtractMode; extract_backend?: string; backend?: string; params: Record<string, unknown> };

export const fetchTestbenches = (): Promise<Testbenches> => getJson<Testbenches>("sim/testbenches");
export const generateTestbench = (body: TbBody): Promise<TbResult> => postJson<TbResult>("sim/testbench", body);
export const guessRoles = (ports: string[]): Promise<Record<string, string>> => postJson<Record<string, string>>("sim/roles", { ports });

/** Ports of the top subcircuit of the design's netlist, or of the SPICE file `path`. */
export const fetchSimPorts = (design: string, path?: string, top?: string): Promise<SimPorts> =>
  getJson<SimPorts>(`designs/${encodeURIComponent(design)}/sim/ports`, { path: path || undefined, top: top || undefined });

/** What simulating the layout of render `job` (null: the current layout) needs: extraction choices and their backends. */
export const fetchSimSources = (design: string, job: string | null): Promise<SimSources> =>
  getJson<SimSources>(`designs/${encodeURIComponent(design)}/sim/sources`, { job: job ?? undefined });

/** Extract the layout (a job), then run the testbench on the extracted netlist (a job). Returns the parent job. */
export const runLayoutSim = (design: string, body: SimLayoutBody): Promise<Job> =>
  postJson<Job>(`designs/${encodeURIComponent(design)}/sim/layout`, body);

/** Whether the design can be simulated: the simulator, the PDK's device models (and corners) and the extraction of a layout. */
export const fetchSimReadiness = (design: string, job?: string | null): Promise<SimReadiness> =>
  getJson<SimReadiness>(`designs/${encodeURIComponent(design)}/sim/readiness`, { job: job ?? undefined });
