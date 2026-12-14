/** Small client-side SPICE reader for the schematic viewer (works on unsaved editor text). */

export type SpiceDevice = {
  name: string;
  /** Upper-case first letter of the instance name (M, R, C, X, ...). */
  letter: string;
  nodes: string[];
  /** Model or subckt name (last positional token for X/M/Q/D). */
  model: string | null;
  /** Free-form value for R/C/L/V/I (e.g. "10k" or "dc 1.8"). */
  value: string | null;
  params: Record<string, string>;
  /** Full logical card (continuations joined). */
  card: string;
  /** 1-based line of the first physical line. */
  line: number;
  /** Name of the enclosing subckt ("" at top level). */
  scope: string;
  /** Set by `unwrap`: for each node, the index of the net in the instance card it was mapped from. */
  nodeIdx?: number[];
};

/** Direction of a port / pin: input, output or bidirectional (supplies, mixed nets). */
export type PortDir = "in" | "out" | "inout";

export type Subckt = {
  name: string;
  ports: string[];
  params: Record<string, string>;
  devices: SpiceDevice[];
  line: number;
  /** Declared port directions by net key (`*.PININFO`, xschem `*.ipin` / `*.opin` / `*.iopin`); absent when undeclared. */
  dirs: Record<string, PortDir>;
};

export type ParsedSpice = {
  subckts: Subckt[];
  /** Devices outside any .subckt. Its `ports` come from an xschem header comment (`**.subckt NAME P1 P2 ...`, else the `*.ipin` / `*.opin` / `*.iopin` comments). */
  top: Subckt;
  /** `.model name type` declarations, lower-cased. */
  models: Record<string, string>;
};

export type DevType = "nmos" | "pmos" | "res" | "cap" | "ind" | "vsrc" | "isrc" | "diode" | "npn" | "pnp" | "sub" | "box";

const NODE_COUNT: Record<string, number> = { R: 2, C: 2, L: 2, V: 2, I: 2, D: 2, Q: 3, M: 4, J: 3, E: 4, G: 4, F: 2, H: 2, B: 2 };

export function netKey(n: string): string {
  return n.toLowerCase();
}

/** Join continuation lines, drop comments; returns [lineNo, text] cards. */
export function logicalCards(text: string): Array<[number, string]> {
  const cards: Array<[number, string]> = [];
  const lines = text.split(/\r?\n/);
  for (let i = 0; i < lines.length; i++) {
    let s = lines[i]!;
    if (/^\s*\*/.test(s)) continue;
    s = s.replace(/\s\$.*$/, "").replace(/;.*$/, "");
    if (/^\s*\+/.test(s)) {
      const last = cards[cards.length - 1];
      if (last) last[1] += " " + s.replace(/^\s*\+/, "").trim();
      continue;
    }
    if (s.trim() === "") continue;
    const start = i + 1;
    let card = s.trim();
    while (/\\$/.test(card) && i + 1 < lines.length) card = card.replace(/\\$/, " ") + " " + lines[++i]!.trim();
    cards.push([start, card.replace(/\\$/, "")]);
  }
  return cards;
}

function splitParams(tokens: string[]): { pos: string[]; params: Record<string, string> } {
  const pos: string[] = [];
  const params: Record<string, string> = {};
  for (const t of tokens) {
    const eq = t.indexOf("=");
    if (eq > 0) params[t.slice(0, eq).toLowerCase()] = t.slice(eq + 1);
    else if (eq === 0 || t === "=") continue;
    else pos.push(t);
  }
  return { pos, params };
}

/** Declared directions and header ports, read from the comment lines that `logicalCards` drops. */
type Declared = { header: string[] | null; pins: string[]; dirs: Map<string, Record<string, PortDir>> };

const PIN_COMMENT_RE = /^\*+\s*\.(ipin|opin|iopin)\s+(\S+)/i;
const PININFO_RE = /^\*+\s*\.pininfo\b(.*)$/i;
const HEADER_SUBCKT_RE = /^\*+\s*\.subckt\s+\S+(.*)$/i;
const PININFO_DIRS: Record<string, PortDir> = { i: "in", o: "out", b: "inout" };

/**
 * xschem writes `*.ipin NAME` / `*.opin NAME` / `*.iopin NAME` (and, for a flat top cell, a commented
 * `**.subckt NAME P1 P2 ...` header); CDL writes `*.PININFO a:I b:O c:B` under each `.SUBCKT`. A comment
 * applies to the `.subckt` it stands in, or to the top level outside any.
 */
function declaredDirs(text: string): Declared {
  const dirs = new Map<string, Record<string, PortDir>>();
  const pins: string[] = [];
  let header: string[] | null = null;
  let scope = "";
  const set = (net: string, dir: PortDir) => {
    const d = dirs.get(scope) ?? {};
    if (scope === "" && !(netKey(net) in d)) pins.push(net);
    d[netKey(net)] = dir;
    dirs.set(scope, d);
  };
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (/^\.?(subckt|macro)\s/i.test(line) && !line.startsWith("*")) { scope = (line.split(/\s+/)[1] ?? "").toLowerCase(); continue; }
    if (/^\.?(ends|eom)\b/i.test(line) && !line.startsWith("*")) { scope = ""; continue; }
    if (!line.startsWith("*")) continue;
    let m = PIN_COMMENT_RE.exec(line);
    if (m) { set(m[2]!, m[1]!.toLowerCase() === "ipin" ? "in" : m[1]!.toLowerCase() === "opin" ? "out" : "inout"); continue; }
    m = PININFO_RE.exec(line);
    if (m) {
      for (const t of m[1]!.trim().split(/\s+/)) {
        const c = t.lastIndexOf(":");
        if (c <= 0) continue;
        const dir = PININFO_DIRS[t.slice(c + 1).toLowerCase()];
        if (dir) set(t.slice(0, c), dir);
      }
      continue;
    }
    m = HEADER_SUBCKT_RE.exec(line);
    if (m && scope === "" && header === null) {
      const ports = m[1]!.trim().split(/\s+/).filter((t) => t !== "" && !t.includes("=") && t.toLowerCase() !== "params:");
      if (ports.length > 0) header = ports;
    }
  }
  return { header, pins, dirs };
}

export function parseSpice(text: string): ParsedSpice {
  const top: Subckt = { name: "", ports: [], params: {}, devices: [], line: 0, dirs: {} };
  const subckts: Subckt[] = [];
  const models: Record<string, string> = {};
  let cur: Subckt = top;
  let inSub = false;
  for (const [line, raw] of logicalCards(text)) {
    const card = raw.replace(/\s*=\s*/g, "=").replace(/[()]/g, " ").trim();
    const tok = card.split(/\s+/);
    let head = tok[0]!.toLowerCase();
    if (head === "subckt" || head === "ends") head = "." + head; // spectre spelling
    if (head.startsWith(".")) {
      if (head === ".subckt" || head === ".macro") {
        const { pos, params } = splitParams(tok.slice(1));
        cur = { name: pos[0] ?? `subckt${subckts.length}`, ports: pos.slice(1).filter((p) => p.toLowerCase() !== "params:"), params, devices: [], line, dirs: {} };
        subckts.push(cur);
        inSub = true;
      } else if (head === ".ends" || head === ".eom") {
        cur = top;
        inSub = false;
      } else if (head === ".model" && tok.length >= 3) {
        models[tok[1]!.toLowerCase()] = tok[2]!.toLowerCase().replace(/\(.*/, "");
      }
      continue;
    }
    const letter = tok[0]!.charAt(0).toUpperCase();
    if (!/[A-Z]/.test(letter)) continue;
    const rest = tok.slice(1).filter((t) => t.toLowerCase() !== "params:");
    // CDL writes `X<name> nets... / subckt params...`: the `/` separates the nets from the subckt name and is never a net
    const slash = letter === "X" ? rest.indexOf("/") : -1;
    const { pos, params } = splitParams(slash >= 0 ? [...rest.slice(0, slash), ...rest.slice(slash + 1)] : rest.filter((t) => t !== "/"));
    let nodes: string[] = [];
    let model: string | null = null;
    let value: string | null = null;
    if (letter === "X" && slash >= 0) {
      const before = splitParams(rest.slice(0, slash)).pos;
      nodes = before;
      model = splitParams(rest.slice(slash + 1)).pos[0] ?? null;
    } else if (letter === "X") {
      model = pos.length > 0 ? pos[pos.length - 1]! : null;
      nodes = pos.slice(0, -1);
    } else if (NODE_COUNT[letter] !== undefined) {
      const n = NODE_COUNT[letter]!;
      nodes = pos.slice(0, n);
      const rest = pos.slice(n);
      if (letter === "M" || letter === "D" || letter === "J") model = rest[0] ?? null;
      else if (letter === "Q") { model = rest.length > 0 ? rest[rest.length - 1]! : null; nodes = pos.slice(0, 3); }
      else value = rest.length > 0 ? rest.join(" ") : null;
    } else continue;
    cur.devices.push({ name: tok[0]!, letter, nodes, model, value, params, card: raw, line, scope: inSub ? cur.name : "" });
  }
  const decl = declaredDirs(text);
  for (const s of subckts) s.dirs = decl.dirs.get(s.name.toLowerCase()) ?? {};
  top.dirs = decl.dirs.get("") ?? {};
  // a flat netlist's ports: the xschem header, else the pin comments in order of appearance
  const seen = new Set<string>();
  top.ports = (decl.header ?? decl.pins).filter((p) => { const k = netKey(p); if (seen.has(k)) return false; seen.add(k); return true; });
  return { subckts, top, models };
}

const P_RE = /(pmos|pfet|pch|^p$|^p[_\d]|[_.]p$|[_.]p[_\d.]|^pm)/;
const N_RE = /(nmos|nfet|nch|^n$|^n[_\d]|[_.]n$|[_.]n[_\d.]|^nm)/;

/** Polarity of a MOS model name, or null if the name does not look like a MOS model. */
export function mosPolarity(model: string | null, models: Record<string, string> = {}): "n" | "p" | null {
  if (!model) return null;
  const m = model.toLowerCase();
  const decl = models[m];
  if (decl === "pmos") return "p";
  if (decl === "nmos") return "n";
  if (P_RE.test(m)) return "p";
  if (N_RE.test(m)) return "n";
  return null;
}

/**
 * Primitive devices that PDKs expose as subckt calls (`XR1 a b bulk rsil w=1u l=10u`), by model name:
 * IHP SG13G2 (rsil, rppd, rhigh, cap_cmim, cap_rfcmim, npn13G2*, pnpMPA, dantenna, inductor2/3, schottky_nbl1)
 * and SKY130 (sky130_fd_pr__res_*, cap_mim_*, cap_vpp_*, cap_var_*, diode_*, npn_*, pnp_*, ind_*).
 * Only used when the netlist does not define the subckt itself (then it is drawn as a hierarchical box).
 */
const PRIMITIVES: ReadonlyArray<readonly [RegExp, "res" | "cap" | "ind" | "diode" | "npn" | "pnp"]> = [
  [/^(rsil|rppd|rhigh)$/, "res"],
  [/^sky130_fd_pr__res_/, "res"],
  [/^(cap_cmim|cap_rfcmim|cmim)$/, "cap"],
  [/^sky130_fd_pr__cap_(mim|vpp|var)/, "cap"],
  [/^inductor[23]?$/, "ind"],
  [/^sky130_fd_pr__ind_/, "ind"],
  [/^(dantenna|dpantenna|schottky_nbl1)$/, "diode"],
  [/^sky130_fd_pr__diode_/, "diode"],
  [/^(npn13g2[lv]?|npn\d\w*)$/, "npn"],
  [/^(pnpmpa|pnp\w*)$/, "pnp"],
  [/^sky130_fd_pr__npn_/, "npn"],
  [/^sky130_fd_pr__pnp_/, "pnp"],
];
const MODEL_TYPES: Record<string, "res" | "cap" | "ind" | "diode" | "npn" | "pnp"> = { r: "res", c: "cap", l: "ind", d: "diode", npn: "npn", pnp: "pnp" };

/** The primitive a PDK/model name stands for (res, cap, ind, diode, npn, pnp), or null. `models` are the `.model` declarations. */
export function primitiveOf(model: string | null, models: Record<string, string> = {}): "res" | "cap" | "ind" | "diode" | "npn" | "pnp" | null {
  if (!model) return null;
  const m = model.toLowerCase();
  const decl = MODEL_TYPES[models[m] ?? ""];
  if (decl) return decl;
  for (const [re, t] of PRIMITIVES) if (re.test(m)) return t;
  return null;
}

/**
 * Terminal count of a PDK resistor / capacitor model, from the PDK's own symbols: IHP `rppd`, `rsil`, `rhigh`
 * netlist as `P M body` (xschem writes the `@body` property as a third node), `cap_rfcmim` has `c0 c1 bn`,
 * `cap_cmim` only `c0 c1`; SKY130 `res_xhigh_po` / `res_high_po` carry a `B` pin, `res_generic_po` and the
 * `cap_mim_*` do not. null when the model is not known (the netlist's node count decides then).
 */
const TERMINALS: ReadonlyArray<readonly [RegExp, 2 | 3]> = [
  [/^(rppd|rsil|rhigh)$/, 3],
  [/^cap_rfcmim$/, 3],
  [/^(cap_cmim|cmim)$/, 2],
  [/^sky130_fd_pr__res_(xhigh|high)_po/, 3],
  [/^sky130_fd_pr__res_generic_po/, 2],
  [/^sky130_fd_pr__cap_mim_/, 2],
];

export function terminalCount(model: string | null, models: Record<string, string> = {}): 2 | 3 | null {
  const prim = primitiveOf(model, models);
  if (!model || (prim !== "res" && prim !== "cap")) return null;
  const m = model.toLowerCase();
  for (const [re, n] of TERMINALS) if (re.test(m)) return n;
  return null;
}

/**
 * Whether a resistor / capacitor subckt call has a body (substrate) terminal to draw: decided by the model's
 * terminal count when it is known (a 3-terminal model called with only two nodes has none to connect; a
 * 2-terminal model ignores an extra node), else by the netlist giving exactly three nodes.
 */
export function hasBodyPin(d: Pick<SpiceDevice, "letter" | "model" | "nodes">, models: Record<string, string> = {}): boolean {
  if (d.letter !== "X") return false;
  const n = terminalCount(d.model, models);
  if (n === 3) return d.nodes.length >= 3;
  if (n === 2) return false;
  return d.nodes.length === 3;
}

/** Device type as drawn: M/X-MOS give "nmos"/"pmos", X calls of PDK primitives give res/cap/..., other X give "sub". */
/** A parameter value that only names another parameter (`l=l`, `ng=nf`) or is an expression (`'w*nf'`, `{2*w}`). */
const isParamRef = (v: string) => /^[A-Za-z_]\w*$/.test(v) || /^['"{]/.test(v);

/**
 * See through wrapper subckts: an X call of a subckt that holds exactly one device, recursively (BAG writes
 * `nmos4_standard_w80_l26_seg3` -> `nmos4_standard` -> `MM0 D G S B sg13_lv_nmos`), stands for that one primitive.
 * The result is the instance (name, card, line) with the leaf's letter / model / value and the instance's nets
 * mapped through the port lists onto the leaf's terminal order; its params are the concrete values set along the
 * chain (instance over the wrappers' calls, references and expressions skipped). The device itself comes back when
 * the chain ends in a defined multi-device subckt, or when a leaf terminal is on a net internal to its wrapper.
 */
export function unwrap(d: SpiceDevice, parsed: Pick<ParsedSpice, "subckts" | "models">): SpiceDevice {
  if (d.letter !== "X" || !d.model) return d;
  const defOf = (m: string | null) => (m ? parsed.subckts.find((s) => s.name.toLowerCase() === m.toLowerCase()) : undefined);
  const seen = new Set<string>();
  let cur: SpiceDevice = d;
  let nodes = d.nodes;
  let nodeIdx = d.nodes.map((_, i) => i);
  let params: Record<string, string> = { ...d.params };
  for (;;) {
    const def = cur.letter === "X" ? defOf(cur.model) : undefined;
    if (!def) break;
    if (def.devices.length !== 1 || def.ports.length !== nodes.length || seen.has(def.name.toLowerCase())) return d;
    seen.add(def.name.toLowerCase());
    const inner = def.devices[0]!;
    const map = new Map(def.ports.map((p, i) => [netKey(p), i]));
    const mapped: string[] = [];
    const mappedIdx: number[] = [];
    for (const n of inner.nodes) {
      const m = map.get(netKey(n));
      if (m === undefined) return d; // an internal net: the wrapper has to stay a box
      mapped.push(nodes[m]!);
      mappedIdx.push(nodeIdx[m]!);
    }
    for (const [k, v] of Object.entries(inner.params)) if (!(k in params) && !isParamRef(v)) params[k] = v;
    nodes = mapped;
    nodeIdx = mappedIdx;
    cur = inner;
  }
  if (cur === d) return d;
  return { ...cur, name: d.name, card: d.card, line: d.line, scope: d.scope, nodes, params, nodeIdx };
}

export function classify(dev: SpiceDevice, parsed: Pick<ParsedSpice, "subckts" | "models">): DevType {
  const d = unwrap(dev, parsed);
  const defined = (m: string | null) => m !== null && parsed.subckts.some((s) => s.name.toLowerCase() === m.toLowerCase());
  switch (d.letter) {
    case "M": { const p = mosPolarity(d.model, parsed.models); return p === "p" ? "pmos" : "nmos"; }
    case "X": {
      if (!defined(d.model) && d.nodes.length >= 3 && d.nodes.length <= 4) {
        const p = mosPolarity(d.model, parsed.models);
        if (p) return p === "p" ? "pmos" : "nmos";
      }
      if (!defined(d.model)) {
        const prim = primitiveOf(d.model, parsed.models);
        const n = d.nodes.length;
        if (prim === "npn" || prim === "pnp") { if (n >= 3 && n <= 4) return prim; }
        else if (prim && n >= 2 && n <= 4) return prim;
      }
      return "sub";
    }
    case "R": return "res";
    case "C": return "cap";
    case "L": return "ind";
    case "V": return "vsrc";
    case "I": return "isrc";
    case "D": return "diode";
    case "Q": return /pnp|^p/i.test(parsed.models[(d.model ?? "").toLowerCase()] ?? d.model ?? "") ? "pnp" : "npn";
    default: return "box";
  }
}

/** Pick the subckt to show by default: the design top, else the one nobody instantiates, else the first. */
export function defaultSubckt(p: ParsedSpice, top?: string | null): string {
  if (top) {
    const hit = p.subckts.find((s) => s.name.toLowerCase() === top.toLowerCase());
    if (hit) return hit.name;
  }
  if (p.subckts.length === 0 || p.top.devices.length > 0) return "";
  const used = new Set<string>();
  for (const s of [...p.subckts, p.top]) for (const d of s.devices) if (d.model) used.add(d.model.toLowerCase());
  const roots = p.subckts.filter((s) => !used.has(s.name.toLowerCase()));
  return (roots.length > 0 ? roots[roots.length - 1]! : p.subckts[0]!).name;
}
