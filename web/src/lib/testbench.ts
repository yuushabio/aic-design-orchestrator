/** Pure logic of the testbench builder: port roles, parameters and the kind change. The server generates the request. */
import type { ExtraBody, TbBody, TbKind, TbParam, TbSlot, TbWhen } from "../api/sim";

export type ExtraKind = "v" | "i" | "r" | "c" | "l";
export type WaveKind = "" | "pulse" | "sin" | "pwl";
/** An extra port: a source or load on a DUT port or an internal net, besides the class's roles (the Studio's "any extra bias inputs"). */
export type ExtraRow = {
  /** Stable key of the row. */
  id: string;
  node: string;
  kind: ExtraKind;
  /** Reference node; empty = ground. */
  ref: string;
  /** Optional element name (default derived from the node). */
  name: string;
  dc: string;
  ac: string;
  /** Transient waveform of a source: its shape and the arguments inside the parentheses. */
  wave: WaveKind;
  waveArgs: string;
  /** Value of a resistor, capacitor or inductor. */
  value: string;
};

export const EXTRA_KINDS: { id: ExtraKind; label: string; unit: string }[] = [
  { id: "v", label: "V source", unit: "V" }, { id: "i", label: "I source", unit: "A" },
  { id: "r", label: "R to ref", unit: "ohm" }, { id: "c", label: "C to ref", unit: "F" }, { id: "l", label: "L to ref", unit: "H" },
];
export const isSourceKind = (k: ExtraKind): boolean => k === "v" || k === "i";
export const WAVE_HINT: Record<Exclude<WaveKind, "">, string> = {
  pulse: "v1 v2 delay rise fall width period", sin: "offset amplitude freq [delay]", pwl: "t1 v1 t2 v2 ...",
};
let extraSeq = 0;
export const newExtra = (over: Partial<ExtraRow> = {}): ExtraRow => ({ id: `x${Date.now().toString(36)}${(extraSeq++).toString(36)}`, node: "", kind: "v", ref: "", name: "", dc: "", ac: "", wave: "", waveArgs: "", value: "", ...over });

export type TbState = {
  /** "" = no builder: the rows below are written by hand. */
  kind: string;
  /** port -> role */
  roles: Record<string, string>;
  /** port -> value of a bias_v / bias_i port */
  bias: Record<string, string>;
  /** parameter name -> value (only what the user set; the class's defaults apply to the rest) */
  params: Record<string, string>;
  /** metric name -> target spec (">=40", "<1n", "20..30"); a run's metrics are checked against it */
  targets: Record<string, string>;
  /** Extra ports; saved with the testbench, so they stay when the class or the roles change. Absent in drafts of earlier versions. */
  extra?: ExtraRow[];
};

export const emptyTb: TbState = { kind: "", roles: {}, bias: {}, params: {}, targets: {}, extra: [] };

export const ROLE_LABELS: Record<string, string> = {
  supply: "Supply", ground: "Ground", input: "Input", "input+": "Input +", "input-": "Input -",
  output: "Output", "output-": "Output -", bias_v: "Bias voltage", bias_i: "Bias current", clock: "Clock",
  enable: "Enable", none: "Not connected", bias: "Bias", extra: "Extra port", net: "Internal net",
};

/** Role name shown in the role table; the legs of a differential pair say which leg they are. */
export function roleLabel(role: string, params: Record<string, string> = {}): string {
  if (role === "output" && params["output"] === "differential") return "Output +";
  return ROLE_LABELS[role] ?? role;
}

export const needsBias = (role: string): boolean => role === "bias_v" || role === "bias_i";

/** The role select shows one "Bias" entry for both kinds of bias; the V / I select next to it picks which. */
export const BIAS = "bias";
export const roleChoice = (role: string): string => (needsBias(role) ? BIAS : role);
export const biasMode = (role: string): "v" | "i" => (role === "bias_i" ? "i" : "v");
export const biasRole = (mode: "v" | "i"): string => (mode === "i" ? "bias_i" : "bias_v");
/** Roles a select offers: the two bias roles collapse into one entry. */
export function roleChoices(roles: string[]): string[] {
  const out: string[] = [];
  for (const r of roles) {
    const c = roleChoice(r);
    if (!out.includes(c)) out.push(c);
  }
  return out;
}
/** The role a select choice stands for, keeping the mode the port already had. */
export const roleOfChoice = (choice: string, current: string): string => (choice === BIAS ? biasRole(needsBias(current) ? biasMode(current) : "v") : choice);

export function defaultParams(kind: TbKind): Record<string, string> {
  return Object.fromEntries(kind.params.map((p) => [p.name, p.default]));
}

/** Defaults of a class plus the parameters it fixes. */
export const baseValues = (kind: TbKind): Record<string, string> => ({ ...defaultParams(kind), ...(kind.preset ?? {}) });

/** Parameter values in effect: the kind's defaults (and fixed parameters) with the state's values on top; an empty value is the default. */
export function paramValues(kind: TbKind | null, state: TbState): Record<string, string> {
  const set = Object.fromEntries(Object.entries(state.params).filter(([k, v]) => v.trim() !== "" && !(kind?.preset && k in kind.preset)));
  return { ...(kind ? baseValues(kind) : {}), ...set };
}

/** Parameters the class cannot default (no default value) that are still empty: shown as "needed" and block the run. */
export function neededParams(kind: TbKind | null, state: TbState): TbParam[] {
  if (!kind) return [];
  const values = paramValues(kind, state);
  return activeParams(kind, values).filter((p) => p.default.trim() === "" && (values[p.name] ?? "").trim() === "");
}

/** The first sentence of a class's summary: the one line the picker shows. */
export function oneLine(text: string): string {
  const m = /^(.+?[.!?])(\s|$)/.exec(text.trim());
  return m ? (m[1] as string) : text.trim();
}

/** Id of a class for a template's `testbench` metadata: ids of earlier versions map onto their class (`amp_ac` is open loop, or closed loop when it asks for the buffer). */
export function resolveKindId(id: string, params: Record<string, string> = {}): string {
  if (id === "amp_ac") return params["feedback"] === "buffer" ? "amp_buffer" : "amp_open";
  return id;
}

/** Whether something conditioned by `when` (a slot, parameter or metric) applies to these parameter values. */
export function isActive(when: TbWhen | undefined, values: Record<string, string>): boolean {
  return Object.entries(when ?? {}).every(([k, allowed]) => allowed.includes(values[k] ?? ""));
}

/** The slots a configuration needs. */
export const activeSlots = (kind: TbKind, values: Record<string, string>): TbSlot[] => kind.slots.filter((s) => isActive(s.when, values));
/** The parameters a configuration shows. */
export const activeParams = (kind: TbKind, values: Record<string, string>): TbParam[] => kind.params.filter((p) => isActive(p.when, values));

/** A choice parameter with exactly no / yes is an on/off switch (an optional extra measure). */
export const isSwitch = (p: TbParam): boolean => p.choices.length === 2 && p.choices.includes("no") && p.choices.includes("yes");

/** Kinds grouped for a select, in the order the server lists them. */
export function groupKinds(kinds: TbKind[]): { group: string; kinds: TbKind[] }[] {
  const out: { group: string; kinds: TbKind[] }[] = [];
  for (const k of kinds) {
    const g = out.find((x) => x.group === k.group);
    if (g) g.kinds.push(k); else out.push({ group: k.group, kinds: [k] });
  }
  return out;
}

/** Switch the kind: the roles stay, parameters the new kind shares by name keep their value, the others take the defaults. */
export function changeKind(state: TbState, to: TbKind | null): TbState {
  if (!to) return { ...state, kind: "", params: {}, targets: {} };
  const own = new Set(to.params.map((p) => p.name));
  const params = Object.fromEntries(Object.entries(state.params).filter(([k, v]) => own.has(k) && v.trim() !== ""));
  return { ...state, kind: to.id, params: { ...params, ...guessConfig(to, state.roles) } };
}

const CONFIG = ["single-ended", "differential"];
const hasConfig = (kind: TbKind, name: string): boolean => kind.params.some((p) => p.name === name && p.choices.length === 2 && CONFIG.every((c) => p.choices.includes(c)));

/** The configuration the port roles imply (mirrors `guess_config` of the server): a negative leg means differential, a lone input or output single-ended. */
export function guessConfig(kind: TbKind, roles: Record<string, string>): Record<string, string> {
  const have = new Set(Object.values(roles));
  const out: Record<string, string> = {};
  if (hasConfig(kind, "input")) {
    if (have.has("input-")) out["input"] = "differential";
    else if (have.has("input") || have.has("input+")) out["input"] = "single-ended";
  }
  if (hasConfig(kind, "output")) {
    if (have.has("output-")) out["output"] = "differential";
    else if (have.has("output")) out["output"] = "single-ended";
  }
  return out;
}

/** Change one parameter; switching the input / output configuration moves the roles with it (a leg becomes the single port or the other way round). */
export function setParam(state: TbState, name: string, value: string): TbState {
  const params = { ...state.params, [name]: value };
  if (value.trim() === "") delete params[name];
  const next = { ...state, params };
  const roles = { ...state.roles };
  const swap = (from: string, to: string) => { for (const p of Object.keys(roles)) if (roles[p] === from) roles[p] = to; };
  if (name === "input") {
    if (value === "single-ended") { swap("input-", "none"); swap("input+", "input"); } else { swap("input", "input+"); }
  } else if (name === "output" && value === "single-ended") swap("output-", "none");
  return { ...next, roles };
}

/** Adopt the ports of a new source: ports still present keep the user's role, new ports take the guessed one. */
export function withPorts(state: TbState, ports: string[], guessed: Record<string, string>, kind: TbKind | null = null): TbState {
  const roles = Object.fromEntries(ports.map((p) => [p, state.roles[p] ?? guessed[p] ?? "none"]));
  const bias = Object.fromEntries(ports.filter((p) => p in state.bias).map((p) => [p, state.bias[p]!]));
  const params = kind ? { ...state.params, ...guessConfig(kind, roles) } : state.params;
  return { ...state, roles, bias, params };
}

/** Roles the configuration has a use for (plus "none"), in the display order. */
export function usableRoles(kind: TbKind | null, all: string[], values: Record<string, string> = {}): string[] {
  if (!kind) return all;
  const used = new Set(activeSlots(kind, { ...baseValues(kind), ...values }).flatMap((s) => s.roles));
  return all.filter((r) => r === "none" || used.has(r));
}

/** Required slots no port fills yet. */
export function missingSlots(kind: TbKind, roles: Record<string, string>, values: Record<string, string> = {}): TbSlot[] {
  const have = new Set(Object.values(roles));
  return activeSlots(kind, { ...baseValues(kind), ...values }).filter((s) => s.required && !s.roles.some((r) => have.has(r)));
}

/** Why the testbench cannot be generated yet (a required role, a bias value), or null. */
export function tbError(kind: TbKind | null, state: TbState): string | null {
  if (!kind) return null;
  const values = paramValues(kind, state);
  const missing = missingSlots(kind, state.roles, values);
  if (missing.length > 0) {
    return `Assign a port to ${missing.map((s) => `${s.label.toLowerCase()} (${s.roles.join(" or ")})`).join(", ")}.`;
  }
  for (const [port, role] of Object.entries(state.roles)) {
    if (needsBias(role) && !(state.bias[port] ?? "").trim()) return `Give the ${role === "bias_v" ? "voltage" : "current"} of port ${port}.`;
  }
  return null;
}

/** The extra ports as the server takes them (only what applies to the kind of each). */
export function extraBodies(rows: ExtraRow[] | undefined): ExtraBody[] {
  return (rows ?? []).map((x) => {
    const o: ExtraBody = { node: x.node.trim(), kind: x.kind };
    if (x.ref.trim()) o.ref = x.ref.trim();
    if (x.name.trim()) o.name = x.name.trim();
    if (isSourceKind(x.kind)) {
      if (x.dc.trim()) o.dc = x.dc.trim();
      if (x.ac.trim()) o.ac = x.ac.trim();
      if (x.wave && x.waveArgs.trim()) o.wave = `${x.wave}(${x.waveArgs.trim()})`;
    } else if (x.value.trim()) o.value = x.value.trim();
    return o;
  });
}

/** Why an extra port cannot be generated yet (a missing node or value), or null. The server checks the rest (clashes, unknown nodes). */
export function extraError(rows: ExtraRow[] | undefined): string | null {
  for (const [i, x] of (rows ?? []).entries()) {
    const what = `Extra port ${i + 1}`;
    if (!x.node.trim()) return `${what}: choose a node.`;
    if (isSourceKind(x.kind) && !x.dc.trim() && !x.ac.trim() && !(x.wave && x.waveArgs.trim())) return `${what} (${x.node.trim()}): give a DC value, an AC magnitude or a waveform.`;
    if (!isSourceKind(x.kind) && !x.value.trim()) return `${what} (${x.node.trim()}): give a value.`;
  }
  return null;
}

/** Nodes an extra port may use: the ports, then (netlist sources only) the internal nets. */
export const extraNodes = (ports: string[], nets: string[]): string[] => [...ports, ...nets.filter((n) => !ports.includes(n))];

export function tbBody(state: TbState, nets: string[] = []): TbBody {
  const bias = Object.fromEntries(Object.entries(state.bias).filter(([p]) => needsBias(state.roles[p] ?? "")));
  const params = Object.fromEntries(Object.entries(state.params).filter(([, v]) => v.trim() !== ""));
  const body: TbBody = { kind: state.kind, roles: state.roles, params, bias };
  const extra = extraBodies(state.extra);
  if (extra.length) { body.extra = extra; body.nets = nets; }
  return body;
}

/** A testbench a netlist template suggests: its metadata `testbench` (a kind id) with `testbench_roles` (port -> role), `testbench_bias`, `testbench_params` (also the configuration: input, output, feedback, load) and an optional `testbench_note`. */
export type TbSuggestion = { kind: string; roles: Record<string, string>; params: Record<string, string>; bias: Record<string, string>; note?: string };
export function suggestedTestbench(meta: unknown): TbSuggestion | null {
  if (!meta || typeof meta !== "object") return null;
  const m = meta as Record<string, unknown>;
  if (typeof m["testbench"] !== "string" || !m["testbench"]) return null;
  const strMap = (v: unknown): Record<string, string> =>
    v && typeof v === "object" ? Object.fromEntries(Object.entries(v as Record<string, unknown>).map(([k, x]) => [k, String(x)])) : {};
  const base = { kind: m["testbench"], roles: strMap(m["testbench_roles"]), params: strMap(m["testbench_params"]), bias: strMap(m["testbench_bias"]) };
  return typeof m["testbench_note"] === "string" && m["testbench_note"] ? { ...base, note: m["testbench_note"] } : base;
}

/** Preselect a suggested testbench: its kind (when the server has it), its roles on the ports it names and its parameters. */
export function applySuggestion(state: TbState, s: TbSuggestion, kinds: TbKind[]): TbState {
  const kind = kinds.find((k) => k.id === resolveKindId(s.kind, s.params));
  if (!kind) return state;
  const roles = { ...state.roles };
  for (const [p, r] of Object.entries(s.roles)) if (p in roles) roles[p] = r;
  const bias = { ...state.bias };
  for (const [p, v] of Object.entries(s.bias)) if (p in roles && needsBias(roles[p] ?? "")) bias[p] = v;
  const own = new Set(kind.params.map((p) => p.name));
  const params: Record<string, string> = { ...guessConfig(kind, roles), ...Object.fromEntries(Object.entries(s.params).filter(([k]) => own.has(k))) };
  const vdd = Number(s.params["vdd"]);
  if (Number.isFinite(vdd) && vdd > 0) {
    // levels that sit at half the supply follow it, unless the suggestion sets them
    for (const name of ["vcm", "vout_nom"]) if (kind.params.some((p) => p.name === name) && !(name in s.params)) params[name] = String(+(vdd / 2).toFixed(4));
  }
  return { ...state, kind: kind.id, roles, bias, params, targets: {} };
}
