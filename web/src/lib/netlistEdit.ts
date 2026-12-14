/**
 * Netlist text edits for the schematic editor. The SPICE text stays the source of truth: every edit rewrites only
 * the tokens or lines it is about (a device card and its `+` continuations, a `.subckt` header, a pin-direction
 * comment) and leaves comments, blank lines, unknown cards and the file's own spelling alone. The file's dialect is
 * kept: a CDL netlist (`*.PININFO`, `X... / subckt`) gets CDL cards and `*.PININFO` directions, an xschem / plain
 * SPICE one gets `*.ipin` / `*.opin` / `*.iopin` comments. Pure functions over strings, no React.
 */
import { netKey, parseSpice, type PortDir, type SpiceDevice, type Subckt } from "./spice";
import { ncNode, ncTerminal } from "./noconnect";

export type Dialect = "spice" | "cdl";

/** CDL when the text declares `*.PININFO` or separates subckt names with ` / `; else plain SPICE / xschem. */
export function detectDialect(text: string): Dialect {
  if (/^\s*\*+\s*\.pininfo\b/im.test(text)) return "cdl";
  if (/^\s*x\S*\s[^\n]*\s\/\s/im.test(text)) return "cdl";
  return "spice";
}

// ---- physical structure --------------------------------------------------------------------------

type CardLoc = {
  /** First and last physical line (0-based, inclusive; continuation lines included). */
  start: number;
  end: number;
  scope: string;
  /** First token, as written. */
  head: string;
};

const SUB_RE = /^\s*\.?(subckt|macro)\s+(\S+)/i;
const ENDS_RE = /^\s*\.?(ends|eom)\b/i;
const isComment = (l: string) => /^\s*\*/.test(l);
const isCont = (l: string) => /^\s*\+/.test(l);
const PIN_LINE_RE = /^(\s*\*+\s*\.)(ipin|opin|iopin)(\s+)(\S+)(.*)$/i;
const PININFO_LINE_RE = /^(\s*\*+\s*\.pininfo\b)(.*)$/i;
const HEADER_RE = /^(\s*\*+\s*\.subckt\s+\S+)(.*)$/i;
const DIR_KW: Record<PortDir, string> = { in: "ipin", out: "opin", inout: "iopin" };
const DIR_PININFO: Record<PortDir, string> = { in: "I", out: "O", inout: "B" };

/** Cards with their physical line ranges and scopes, plus the scope every line belongs to. */
function scan(lines: string[]): { cards: CardLoc[]; lineScope: string[] } {
  const cards: CardLoc[] = [];
  const lineScope: string[] = [];
  let scope = "";
  let last: CardLoc | null = null;
  for (let i = 0; i < lines.length; i++) {
    const l = lines[i]!;
    if (isComment(l) || l.trim() === "") { lineScope.push(scope); continue; }
    if (isCont(l)) { if (last) last.end = i; lineScope.push(scope); continue; }
    const m = SUB_RE.exec(l);
    if (m && !/^\s*\.(subckt|macro)\s*$/i.test(l)) {
      scope = m[2]!;
      lineScope.push(scope);
      last = { start: i, end: i, scope, head: l.trim().split(/\s+/)[0]! };
      cards.push(last);
      continue;
    }
    if (ENDS_RE.test(l)) {
      lineScope.push(scope);
      last = { start: i, end: i, scope, head: l.trim().split(/\s+/)[0]! };
      cards.push(last);
      scope = "";
      continue;
    }
    lineScope.push(scope);
    last = { start: i, end: i, scope, head: l.trim().split(/\s+/)[0]! };
    cards.push(last);
  }
  return { cards, lineScope };
}

const sameScope = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();

function deviceCard(lines: string[], scope: string, name: string): CardLoc {
  const { cards } = scan(lines);
  const hit = cards.find((c) => sameScope(c.scope, scope) && c.head.toLowerCase() === name.toLowerCase() && !c.head.startsWith("."));
  if (!hit) throw new Error(`no device ${name} in ${scope || "the top level"}`);
  return hit;
}

function subHeader(lines: string[], scope: string): CardLoc | undefined {
  return scan(lines).cards.find((c) => sameScope(c.scope, scope) && SUB_RE.test(lines[c.start]!));
}

function subEnd(lines: string[], scope: string): CardLoc | undefined {
  return scan(lines).cards.find((c) => sameScope(c.scope, scope) && ENDS_RE.test(lines[c.start]!));
}

// ---- tokens of a card block ----------------------------------------------------------------------

type Span = { s: number; e: number; t: string };

/** The block's text with comments and continuation markers blanked (same length), so offsets map back. */
function mask(block: string): string {
  const out = block.split("\n").map((ln, i) => {
    if (isComment(ln)) return " ".repeat(ln.length);
    if (i > 0 && isCont(ln)) { const k = ln.indexOf("+"); ln = ln.slice(0, k) + " " + ln.slice(k + 1); }
    const m = /\s\$|;/.exec(ln);
    if (m) { const cut = ln[m.index] === ";" ? m.index : m.index + 1; ln = ln.slice(0, cut) + " ".repeat(ln.length - cut); }
    return ln;
  });
  return out.join("\n");
}

/** Whitespace tokens of the masked block, `k = v` spacing merged into one token. */
function tokens(masked: string): Span[] {
  const raw: Span[] = [];
  for (const m of masked.matchAll(/\S+/g)) raw.push({ s: m.index, e: m.index + m[0].length, t: m[0] });
  const out: Span[] = [];
  for (const tk of raw) {
    const prev = out[out.length - 1];
    if (prev && (tk.t.startsWith("=") || prev.t.endsWith("="))) { prev.e = tk.e; prev.t = masked.slice(prev.s, prev.e); continue; }
    out.push(tk);
  }
  return out;
}

type Edit = { s: number; e: number; text: string };

function applyEdits(block: string, edits: Edit[]): string {
  for (const ed of [...edits].sort((a, b) => b.s - a.s || b.e - a.e)) block = block.slice(0, ed.s) + ed.text + block.slice(ed.e);
  return block;
}

/** The card's tokens split into what the parser sees: nodes, the model token, value tokens and parameters. */
type CardShape = {
  toks: Span[];
  nodes: Span[];
  slash: Span | null;
  model: Span | null;
  values: Span[];
  params: Span[];
};

function shapeOf(toks: Span[], dev: SpiceDevice): CardShape {
  const rest = toks.slice(1);
  const params = rest.filter((t) => t.t.includes("=") && !t.t.startsWith("="));
  const slashIdx = dev.letter === "X" ? rest.findIndex((t) => t.t === "/") : -1;
  const slash = slashIdx >= 0 ? rest[slashIdx]! : null;
  const pos = rest.filter((t) => !t.t.includes("=") && t.t !== "/" && t.t.toLowerCase() !== "params:");
  const nterm = dev.nodes.length;
  const nodes = pos.slice(0, nterm);
  const tail = pos.slice(nterm);
  let model: Span | null = null;
  if (dev.letter === "X") model = slash ? rest.slice(slashIdx + 1).find((t) => !t.t.includes("=")) ?? null : tail[tail.length - 1] ?? null;
  else if (dev.model) model = tail.find((t) => t.t.toLowerCase() === dev.model!.toLowerCase()) ?? null;
  const values = tail.filter((t) => t !== model);
  return { toks, nodes, slash, model, values, params };
}

export type DeviceChanges = {
  name?: string;
  model?: string;
  /** Every node (same count as the card has). */
  nodes?: string[];
  /** Single nodes by index. */
  nodeAt?: Record<number, string>;
  /** `null` removes a parameter; a new key is appended. Keys match case-insensitively. */
  params?: Record<string, string | null>;
  /** R/C/L/V/I positional value (`10k`, `dc 1.8`); `null` removes it. */
  value?: string | null;
};

function findDev(text: string, scope: string, name: string): SpiceDevice {
  const p = parseSpice(text);
  const sub = scope === "" ? p.top : p.subckts.find((s) => sameScope(s.name, scope));
  const d = sub?.devices.find((x) => x.name.toLowerCase() === name.toLowerCase());
  if (!d) throw new Error(`no device ${name} in ${scope || "the top level"}`);
  return d;
}

/** Edit one device card in place; everything else in the text is untouched. */
export function editDevice(text: string, scope: string, name: string, ch: DeviceChanges): string {
  const dev = findDev(text, scope, name);
  const lines = text.split("\n");
  const loc = deviceCard(lines, scope, name);
  let block = lines.slice(loc.start, loc.end + 1).join("\n");
  const toks = tokens(mask(block));
  if (toks.length === 0) throw new Error("empty device card");
  const sh = shapeOf(toks, dev);
  const edits: Edit[] = [];
  const endOfLast = toks[toks.length - 1]!.e;
  if (ch.nodes) {
    if (ch.nodes.length !== sh.nodes.length) throw new Error(`${dev.name} has ${sh.nodes.length} terminals, got ${ch.nodes.length}`);
    sh.nodes.forEach((tk, i) => { if (tk.t !== ch.nodes![i]) edits.push({ s: tk.s, e: tk.e, text: ch.nodes![i]! }); });
  }
  if (ch.nodeAt) {
    for (const [k, v] of Object.entries(ch.nodeAt)) {
      const tk = sh.nodes[Number(k)];
      if (!tk) throw new Error(`${dev.name} has no terminal ${k}`);
      if (tk.t !== v) edits.push({ s: tk.s, e: tk.e, text: v });
    }
  }
  if (ch.model !== undefined) {
    if (sh.model) edits.push({ s: sh.model.s, e: sh.model.e, text: ch.model });
    else { const after = sh.nodes[sh.nodes.length - 1] ?? toks[0]!; edits.push({ s: after.e, e: after.e, text: " " + ch.model }); }
  }
  if (ch.value !== undefined) {
    if (sh.values.length > 0) {
      const s = sh.values[0]!.s, e = sh.values[sh.values.length - 1]!.e;
      if (ch.value === null) edits.push({ s: Math.max(0, s - 1), e, text: "" });
      else edits.push({ s, e, text: ch.value });
    } else if (ch.value !== null) {
      const after = sh.model ?? sh.nodes[sh.nodes.length - 1] ?? toks[0]!;
      edits.push({ s: after.e, e: after.e, text: " " + ch.value });
    }
  }
  for (const [key, val] of Object.entries(ch.params ?? {})) {
    const tk = sh.params.find((t) => t.t.split("=", 1)[0]!.trim().toLowerCase() === key.toLowerCase());
    if (val === null) { if (tk) edits.push({ s: Math.max(0, tk.s - 1), e: tk.e, text: "" }); }
    else if (tk) edits.push({ s: tk.s, e: tk.e, text: `${tk.t.split("=", 1)[0]!.trim()}=${val}` });
    else edits.push({ s: endOfLast, e: endOfLast, text: ` ${key}=${val}` });
  }
  if (ch.name !== undefined && ch.name !== dev.name) {
    if (!/^[A-Za-z]\w*$/.test(ch.name)) throw new Error(`invalid instance name ${ch.name}`);
    if (ch.name[0]!.toUpperCase() !== dev.letter) throw new Error(`the name must keep the device letter ${dev.letter}`);
    edits.push({ s: toks[0]!.s, e: toks[0]!.e, text: ch.name });
    // the unconnected-terminal placeholders carry the device name: they follow the rename
    for (const tk of sh.nodes) {
      const term = ncTerminal(dev.name, tk.t);
      if (term !== null && !edits.some((x) => x.s === tk.s)) edits.push({ s: tk.s, e: tk.e, text: ncNode(ch.name, term) });
    }
  }
  block = applyEdits(block, edits);
  lines.splice(loc.start, loc.end - loc.start + 1, ...block.split("\n"));
  return lines.join("\n");
}

/** Remove a device card (and its continuation lines). */
export function deleteDevice(text: string, scope: string, name: string): string {
  const lines = text.split("\n");
  const loc = deviceCard(lines, scope, name);
  lines.splice(loc.start, loc.end - loc.start + 1);
  return lines.join("\n");
}

/** Insert a device card at the end of a scope: before its `.ends` (any case, named or bare), or (top level) before the xschem `**.ends`, else before `.end` / at the end. */
export function addDevice(text: string, scope: string, card: string): string {
  const lines = text.split("\n");
  if (scope !== "") {
    const end = subEnd(lines, scope);
    if (!end) throw new Error(`no .ends for subckt ${scope}`);
    lines.splice(end.start, 0, card);
    return lines.join("\n");
  }
  // an xschem flat cell is wrapped in a commented `**.subckt` ... `**.ends`: the card belongs inside it
  const xEnds = lines.findIndex((l) => /^\s*\*\*\s*\.ends\b/i.test(l));
  if (xEnds >= 0 && lines.some((l) => HEADER_RE.test(l))) { lines.splice(xEnds, 0, card); return lines.join("\n"); }
  const { cards } = scan(lines);
  const endCard = cards.find((c) => c.scope === "" && /^\.end$/i.test(c.head));
  if (endCard) { lines.splice(endCard.start, 0, card); return lines.join("\n"); }
  while (lines.length > 0 && lines[lines.length - 1]!.trim() === "") lines.pop();
  lines.push(card, "");
  return lines.join("\n");
}

export type NewDevice = {
  name: string;
  letter: string;
  nodes: string[];
  model?: string | null;
  value?: string | null;
  params?: Record<string, string>;
};

/** A device card in the dialect's spelling (`X... / sub` for CDL subckt calls). */
export function formatCard(d: NewDevice, dialect: Dialect): string {
  const parts = [d.name, ...d.nodes];
  if (d.letter.toUpperCase() === "X" && dialect === "cdl") parts.push("/");
  if (d.model) parts.push(d.model);
  if (d.value) parts.push(d.value);
  for (const [k, v] of Object.entries(d.params ?? {})) parts.push(`${k}=${v}`);
  return parts.join(" ");
}

// ---- nets ----------------------------------------------------------------------------------------

/** Rename a net everywhere in a scope: device terminals, the subckt header, pin comments and `*.PININFO`. */
export function renameNet(text: string, scope: string, from: string, to: string): string {
  if (netKey(from) === netKey(to) && from === to) return text;
  const same = (t: string) => netKey(t) === netKey(from);
  const p = parseSpice(text);
  const sub = scope === "" ? p.top : p.subckts.find((s) => sameScope(s.name, scope));
  if (!sub) throw new Error(`no subckt ${scope}`);
  const lines = text.split("\n");
  const { cards, lineScope } = scan(lines);
  // device cards
  const byName = new Map(sub.devices.map((d) => [d.name.toLowerCase(), d]));
  for (const c of cards) {
    if (!sameScope(c.scope, scope)) continue;
    const dev = byName.get(c.head.toLowerCase());
    if (!dev || c.head.startsWith(".")) continue;
    let block = lines.slice(c.start, c.end + 1).join("\n");
    const sh = shapeOf(tokens(mask(block)), dev);
    const edits = sh.nodes.filter((tk) => same(tk.t)).map((tk) => ({ s: tk.s, e: tk.e, text: to }));
    if (edits.length === 0) continue;
    block = applyEdits(block, edits);
    lines.splice(c.start, c.end - c.start + 1, ...block.split("\n"));
  }
  // header: the `.subckt` card of the scope, or the xschem `**.subckt` comment of a flat netlist
  const rewriteHeader = (i: number) => {
    let block = lines[i]!;
    const m = HEADER_RE.exec(block) ?? (/^(\s*\.?(?:subckt|macro)\s+\S+)(.*)$/i.exec(block));
    if (!m) return;
    const head = m[1]!;
    const tail = m[2]!;
    const seenParam = { v: false };
    const newTail = tail.replace(/\S+/g, (tok) => {
      if (tok.includes("=") || tok.toLowerCase() === "params:") seenParam.v = true;
      return !seenParam.v && same(tok) ? to : tok;
    });
    block = head + newTail;
    lines[i] = block;
  };
  if (scope !== "") { const h = subHeader(lines, scope); if (h) rewriteHeader(h.start); }
  // pin comments and PININFO in the scope
  for (let i = 0; i < lines.length; i++) {
    if (!sameScope(lineScope[i]!, scope) || !isComment(lines[i]!)) continue;
    const l = lines[i]!;
    const pm = PIN_LINE_RE.exec(l);
    if (pm) { if (same(pm[4]!)) lines[i] = `${pm[1]}${pm[2]}${pm[3]}${to}${pm[5]}`; continue; }
    const im = PININFO_LINE_RE.exec(l);
    if (im) {
      lines[i] = im[1] + im[2]!.replace(/(\S+):(\w)\b/g, (all, n: string, d: string) => (same(n) ? `${to}:${d}` : all));
      continue;
    }
    if (scope === "" && HEADER_RE.test(l)) rewriteHeader(i);
  }
  return lines.join("\n");
}

/** Smallest `base<N>` that no net of the scope uses (N from 1). */
export function uniqueNetName(sub: Pick<Subckt, "devices" | "ports">, base = "net"): string {
  const used = new Set<string>();
  for (const d of sub.devices) for (const n of d.nodes) used.add(netKey(n));
  for (const p of sub.ports) used.add(netKey(p));
  for (let i = 1; ; i++) { const n = `${base}${i}`; if (!used.has(netKey(n))) return n; }
}

/** Smallest `prefix<N>` that no device of the scope is called (N from 1). */
export function uniqueDeviceName(sub: Pick<Subckt, "devices">, prefix: string): string {
  const used = new Set(sub.devices.map((d) => d.name.toLowerCase()));
  for (let i = 1; ; i++) { const n = `${prefix}${i}`; if (!used.has(n.toLowerCase())) return n; }
}

// ---- ports ---------------------------------------------------------------------------------------

/** Where a new pin-direction comment goes in a scope: after the last one, else after the header, else near the top. */
function dirInsertIndex(lines: string[], lineScope: string[], scope: string): number {
  let last = -1;
  for (let i = 0; i < lines.length; i++) if (sameScope(lineScope[i]!, scope) && (PIN_LINE_RE.test(lines[i]!) || PININFO_LINE_RE.test(lines[i]!))) last = i;
  if (last >= 0) return last + 1;
  if (scope !== "") { const h = subHeader(lines, scope); return h ? h.start + 1 : lines.length; }
  const hdr = lines.findIndex((l) => HEADER_RE.test(l));
  if (hdr >= 0) return hdr + 1;
  return lines.length > 0 && isComment(lines[0]!) ? 1 : 0;
}

/** Declare a port's direction: `*.ipin NAME` and friends in SPICE, a `*.PININFO NAME:I` entry in CDL. */
export function setPortDir(text: string, scope: string, port: string, dir: PortDir, dialect: Dialect = detectDialect(text)): string {
  const lines = text.split("\n");
  const { lineScope } = scan(lines);
  const same = (t: string) => netKey(t) === netKey(port);
  if (dialect === "cdl") {
    for (let i = 0; i < lines.length; i++) {
      if (!sameScope(lineScope[i]!, scope)) continue;
      const m = PININFO_LINE_RE.exec(lines[i]!);
      if (!m) continue;
      let found = false;
      let tail = m[2]!.replace(/(\S+):(\w)\b/g, (all, n: string) => { if (same(n)) { found = true; return `${n}:${DIR_PININFO[dir]}`; } return all; });
      if (!found) tail = `${tail.replace(/\s+$/, "")} ${port}:${DIR_PININFO[dir]}`;
      lines[i] = m[1] + tail;
      return lines.join("\n");
    }
    lines.splice(dirInsertIndex(lines, lineScope, scope), 0, `*.PININFO ${port}:${DIR_PININFO[dir]}`);
    return lines.join("\n");
  }
  for (let i = 0; i < lines.length; i++) {
    if (!sameScope(lineScope[i]!, scope)) continue;
    const m = PIN_LINE_RE.exec(lines[i]!);
    if (m && same(m[4]!)) { lines[i] = `${m[1]}${DIR_KW[dir]}${m[3]}${m[4]}${m[5]}`; return lines.join("\n"); }
  }
  lines.splice(dirInsertIndex(lines, lineScope, scope), 0, `*.${DIR_KW[dir]} ${port}`);
  return lines.join("\n");
}

/** Add a token to a `.subckt` / `**.subckt` header line after its last port (before any parameters). */
function addHeaderToken(line: string, tok: string): string {
  const m = /^(\s*\*{0,2}\s*\.?(?:subckt|macro)\s+\S+)(.*)$/i.exec(line);
  if (!m) return line;
  const tail = m[2]!;
  const pm = /\s+(params:|\S+=)/i.exec(tail);
  if (pm) return m[1] + tail.slice(0, pm.index) + " " + tok + tail.slice(pm.index);
  return m[1] + tail.replace(/\s*$/, "") + " " + tok;
}

/** Remove a port token from a header line. */
function removeHeaderToken(line: string, name: string): string {
  const m = /^(\s*\*{0,2}\s*\.?(?:subckt|macro)\s+\S+)(.*)$/i.exec(line);
  if (!m) return line;
  const seen = { v: false };
  const tail = m[2]!.replace(/\s+(\S+)/g, (all, tok: string) => {
    if (tok.includes("=") || tok.toLowerCase() === "params:") seen.v = true;
    return !seen.v && netKey(tok) === netKey(name) ? "" : all;
  });
  return m[1] + tail;
}

/**
 * Add a port to a subckt (its `.subckt` header), or to a flat netlist (the xschem `**.subckt` header when there is
 * one, plus a pin comment). With `dir`, the direction is declared as well.
 */
export function addPort(text: string, scope: string, name: string, dir?: PortDir, dialect: Dialect = detectDialect(text)): string {
  if (!/^[^\s=]+$/.test(name)) throw new Error(`invalid port name ${name}`);
  const p = parseSpice(text);
  const sub = scope === "" ? p.top : p.subckts.find((s) => sameScope(s.name, scope));
  if (!sub) throw new Error(`no subckt ${scope}`);
  if (sub.ports.some((q) => netKey(q) === netKey(name))) return dir ? setPortDir(text, scope, name, dir, dialect) : text;
  const lines = text.split("\n");
  if (scope !== "") {
    const h = subHeader(lines, scope);
    if (!h) throw new Error(`no .subckt ${scope}`);
    // the header card may continue on `+` lines: add to its last line
    lines[h.end] = h.end === h.start ? addHeaderToken(lines[h.start]!, name) : lines[h.end]!.replace(/\s*$/, "") + " " + name;
    const out = lines.join("\n");
    return dir ? setPortDir(out, scope, name, dir, dialect) : out;
  }
  const hdr = lines.findIndex((l) => HEADER_RE.test(l));
  if (hdr >= 0) lines[hdr] = addHeaderToken(lines[hdr]!, name);
  // a flat netlist lists its pins through the direction comments too (that is the port list without a header)
  return setPortDir(lines.join("\n"), scope, name, dir ?? "inout", dialect);
}

/** Remove a port: from the header, the pin comments and `*.PININFO`. The net stays on the devices that use it. */
export function removePort(text: string, scope: string, name: string): string {
  const lines = text.split("\n");
  const { lineScope } = scan(lines);
  if (scope !== "") {
    const h = subHeader(lines, scope);
    if (h) for (let i = h.start; i <= h.end; i++) lines[i] = i === h.start ? removeHeaderToken(lines[i]!, name) : lines[i]!.replace(new RegExp(`\\s+${escapeRe(name)}(?=\\s|$)`, "i"), "");
  }
  const same = (t: string) => netKey(t) === netKey(name);
  for (let i = lines.length - 1; i >= 0; i--) {
    if (!sameScope(lineScope[i]!, scope) || !isComment(lines[i]!)) continue;
    const l = lines[i]!;
    const pm = PIN_LINE_RE.exec(l);
    if (pm) { if (same(pm[4]!)) lines.splice(i, 1); continue; }
    const im = PININFO_LINE_RE.exec(l);
    if (im) {
      const tail = im[2]!.replace(/\s+(\S+):(\w)\b/g, (all, n: string) => (same(n) ? "" : all));
      if (tail.trim() === "") lines.splice(i, 1); else lines[i] = im[1] + tail;
      continue;
    }
    if (scope === "" && HEADER_RE.test(l)) lines[i] = removeHeaderToken(l, name);
  }
  return lines.join("\n");
}

const escapeRe = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** Header ports of a scope as written (the parse's view, for the inspector). */
export function scopePorts(text: string, scope: string): string[] {
  const p = parseSpice(text);
  const sub = scope === "" ? p.top : p.subckts.find((s) => sameScope(s.name, scope));
  return sub ? [...sub.ports] : [];
}
