import { useEffect, useRef, useState } from "react";
import { AlertTriangle, ChevronDown, ChevronRight, FlipVertical2, FlipHorizontal2, Plus, RotateCw, Scissors, Trash2, Unlink, X } from "lucide-react";
import type { PdkDevice } from "../api/types";
import { addPort, editDevice, removePort as removePortText, renameNet, setPortDir, uniqueNetName } from "../lib/netlistEdit";
import { isNcNode } from "../lib/noconnect";
import type { PortDir } from "../lib/spice";
import { netKey } from "../lib/spice";
import { detachPins, disconnectSegment, scopeNets, scopeSub, subcktSpec, type DeviceSpec, type EditCtx, type NetInfo } from "../lib/schematicEdit";
import { devPos, nextRotation, patchDevPos, placedCount, removeDev, removePort as removePortPos, renameDev, renamePort, type SchematicLayout } from "../lib/schematicLayout";
import { selKey, type SelKey } from "./SchematicSvg";
import css from "./SchematicInspector.module.css";

export type FocusRequest = { field: "name" | "net"; nonce: number } | null;

export type InspectorProps = {
  /** Panel width in px (the viewer owns it: it is resizable and remembered). */
  width?: number;
  ctx: EditCtx;
  layout: SchematicLayout;
  selected: Set<SelKey>;
  pdkDevices: PdkDevice[];
  pdk: string | null;
  focus: FocusRequest;
  onEdit: (ch: { text?: string; layout?: SchematicLayout }, note: string) => void;
  onSelect: (sel: Set<SelKey>) => void;
  onAddDevice: (spec: DeviceSpec) => void;
  onDelete: () => void;
  onResetLayout: () => void;
};

/** localStorage key of the collapsed / open state of the terminals list (remembered per viewer). */
export const TERMS_KEY = "aicdo.schematic.termsOpen";
const DIRS: PortDir[] = ["in", "out", "inout"];
const KIND_LABEL: Record<string, string> = { nmos: "NMOS", pmos: "PMOS", res: "Resistor", cap: "Capacitor", ind: "Inductor", diode: "Diode", npn: "NPN", pnp: "PNP" };
const KIND_ORDER = ["nmos", "pmos", "res", "cap", "ind", "diode", "npn", "pnp"];
/** Palette without a PDK: plain SPICE primitives. */
const GENERIC: PdkDevice[] = [
  { kind: "nmos", model: "nmos", letter: "M", pins: ["D", "G", "S", "B"], params: { w: "1u", l: "0.18u" }, label: "generic NMOS" },
  { kind: "pmos", model: "pmos", letter: "M", pins: ["D", "G", "S", "B"], params: { w: "2u", l: "0.18u" }, label: "generic PMOS" },
  { kind: "res", model: "", letter: "R", pins: ["1", "2"], params: {}, label: "resistor (1k)" },
  { kind: "cap", model: "", letter: "C", pins: ["1", "2"], params: {}, label: "capacitor (1p)" },
];
const GENERIC_VALUE: Record<string, string> = { res: "1k", cap: "1p", ind: "1n" };

/** Text input that commits on Enter or blur when changed; Escape reverts. */
function Commit({ value, onCommit, label, focusMe, placeholder, list }: { value: string; onCommit: (v: string) => void; label: string; focusMe?: boolean; placeholder?: string; list?: string }) {
  const [v, setV] = useState(value);
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => setV(value), [value]);
  useEffect(() => { if (focusMe) { ref.current?.focus(); ref.current?.select(); } }, [focusMe]);
  const commit = () => { if (v.trim() !== value) onCommit(v.trim()); };
  return (
    <input ref={ref} aria-label={label} value={v} placeholder={placeholder} list={list} onChange={(e) => setV(e.target.value)} onBlur={commit}
      onKeyDown={(e) => { e.stopPropagation(); if (e.key === "Enter") (e.target as HTMLInputElement).blur(); if (e.key === "Escape") setV(value); }} />
  );
}

export function SchematicInspector(p: InspectorProps) {
  const { ctx, layout, selected, onEdit } = p;
  const s = ctx.schematic;
  const [err, setErr] = useState<string | null>(null);
  const [subPick, setSubPick] = useState("");
  const [modelPick, setModelPick] = useState<Record<string, string>>({});
  // nets: the one opened from the list or a terminal, and nets created here that nothing uses yet
  const [navNet, setNavNet] = useState<string | null>(null);
  const [pending, setPending] = useState<string[]>([]);
  const [termsOpen, setTermsOpenState] = useState<boolean>(() => { try { return window.localStorage.getItem(TERMS_KEY) !== "0"; } catch { return true; } });
  const setTermsOpen = (v: boolean) => { setTermsOpenState(v); try { window.localStorage.setItem(TERMS_KEY, v ? "1" : "0"); } catch { /* storage unavailable: the state lives for this view only */ } };
  const panelRef = useRef<HTMLDivElement>(null);
  /** Open a net in the Nets section (a link from a terminal) and bring the section into view. */
  const openNet = (key: string) => { setNavNet(key); panelRef.current?.querySelector('[data-testid="inspector-nets"]')?.scrollIntoView?.({ block: "nearest" }); };
  useEffect(() => { setErr(null); setNavNet(null); }, [selected]);
  useEffect(() => { setPending([]); setNavNet(null); }, [ctx.scope]);

  /** Run a text / layout edit, reporting a thrown message instead of crashing the viewer. */
  const run = (note: string, fn: () => { text?: string; layout?: SchematicLayout } | null) => {
    try { const ch = fn(); if (ch) onEdit(ch, note); setErr(null); } catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  };

  const items = [...selected];
  const one = items.length === 1 ? items[0]! : null;
  const dev = one?.startsWith("dev:") ? s.devices.find((d) => d.id === one.slice(4)) : undefined;
  const port = one?.startsWith("port:") ? s.ports.find((q) => q.name === one.slice(5)) : undefined;
  const net = one?.startsWith("net:") ? one.slice(4) : undefined;
  const seg = one?.startsWith("seg:") ? (() => { const [, n, i] = one.split(":"); return { net: n!, index: Number(i) }; })() : undefined;
  const selNet = net ?? seg?.net;
  const pin = one?.startsWith("pin:") ? (() => { const id = one.slice(4); for (const d of s.devices) { const q = d.pins.find((x) => x.id === id); if (q) return { pin: q, dev: d }; } return undefined; })() : undefined;

  const palette = p.pdkDevices.length > 0 ? p.pdkDevices : GENERIC;
  const kinds = KIND_ORDER.filter((k) => palette.some((d) => d.kind === k));
  const subckts = ctx.parsed.subckts.filter((x) => x.name.toLowerCase() !== ctx.scope.toLowerCase());
  const specOf = (d: PdkDevice): DeviceSpec => ({ kind: d.kind, model: d.model || null, letter: d.letter, pins: d.pins, params: { ...d.params }, value: !d.model && GENERIC_VALUE[d.kind] ? GENERIC_VALUE[d.kind] : undefined });

  const nets = scopeNets(ctx);

  // ---- device -------------------------------------------------------------------------------
  const devView = dev && (() => {
    const name = dev.dev.name;
    const isMos = dev.type === "nmos" || dev.type === "pmos";
    const isTwo = ["res", "cap", "ind", "vsrc", "isrc", "diode"].includes(dev.type);
    const hasValue = ["R", "C", "L", "V", "I"].includes(dev.dev.letter);
    const sameKind = palette.filter((d) => d.kind === dev.type && d.model);
    const pdkEntry = sameKind.find((d) => d.model.toLowerCase() === (dev.dev.model ?? "").toLowerCase());
    const keys: string[] = [];
    const push = (k: string) => { if (!keys.some((x) => x.toLowerCase() === k.toLowerCase())) keys.push(k); };
    if (isMos) { push("w"); push("l"); push(dev.dev.params["ng"] !== undefined ? "ng" : dev.dev.params["nf"] !== undefined ? "nf" : pdkEntry?.params["ng"] !== undefined ? "ng" : "nf"); push("m"); }
    else if (dev.type === "res" || dev.type === "cap") { if (dev.dev.letter === "X") { push("w"); push("l"); } push("m"); }
    for (const k of Object.keys(pdkEntry?.params ?? {})) push(k);
    for (const k of Object.keys(dev.dev.params)) push(k);
    const cardPins = dev.pins.filter((q) => q.node >= 0).sort((a, b) => a.node - b.node); // terminals in card order
    const unconnected = cardPins.filter((q) => isNcNode(q.net)).map((q) => q.term);
    const base = { x: dev.anchor, y: dev.body.y };
    const stored = devPos(layout.scopes[ctx.scope], name);
    return (
      <div className={css["section"]} data-testid="inspector-device">
        <h5>Device</h5>
        <div className={css["row"]}><label>name</label>
          <Commit label="device name" value={name} focusMe={p.focus?.field === "name"} onCommit={(v) => run(`renamed ${name} to ${v}`, () => ({ text: editDevice(ctx.text, ctx.scope, name, { name: v }), layout: renameDev(layout, ctx.scope, name, v) }))} />
        </div>
        <div className={css["row"]}><label>model</label>
          <input aria-label="device model" list="schematic-models" defaultValue={dev.dev.model ?? ""} key={`m-${name}-${dev.dev.model}`}
            onKeyDown={(e) => { e.stopPropagation(); if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }}
            onBlur={(e) => { const v = e.target.value.trim(); if (v && v !== (dev.dev.model ?? "")) run(`${name}: model ${v}`, () => ({ text: editDevice(ctx.text, ctx.scope, name, { model: v }) })); }} />
          <datalist id="schematic-models">
            {(dev.type === "sub" ? subckts.map((x) => x.name) : sameKind.map((d) => d.model)).map((m) => <option key={m} value={m} />)}
          </datalist>
        </div>
        {hasValue && (
          <div className={css["row"]}><label>value</label>
            <Commit label="device value" value={dev.dev.value ?? ""} onCommit={(v) => run(`${name}: value ${v}`, () => ({ text: editDevice(ctx.text, ctx.scope, name, { value: v || null }) }))} />
          </div>
        )}
        {keys.map((k) => (
          <div className={css["row"]} key={k}><label title={k}>{k}</label>
            <Commit label={`param ${k}`} value={dev.dev.params[k.toLowerCase()] ?? ""} placeholder={pdkEntry?.params[k] ?? ""}
              onCommit={(v) => run(`${name}: ${k}=${v || "(removed)"}`, () => ({ text: editDevice(ctx.text, ctx.scope, name, { params: { [k]: v || null } }) }))} />
          </div>
        ))}
        <div className={css["row"]}><label>add</label>
          <Commit label="new parameter" value="" placeholder="key=value" onCommit={(v) => { const eq = v.indexOf("="); if (eq > 0) run(`${name}: ${v}`, () => ({ text: editDevice(ctx.text, ctx.scope, name, { params: { [v.slice(0, eq).trim()]: v.slice(eq + 1).trim() } }) })); }} />
        </div>
        <div className={css["termsBox"]} data-testid="inspector-terms-box">
          <button className={css["fold"]} aria-expanded={termsOpen} aria-controls="inspector-terms" onClick={() => setTermsOpen(!termsOpen)}>
            {termsOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} />} Terminals
          </button>
          {termsOpen && (
            <div className={css["terms"]} id="inspector-terms" data-testid="inspector-terms">
              {cardPins.map((q) => {
                const open = isNcNode(q.net);
                const nm = s.netNames[q.net] ?? q.net;
                return (
                  <div className={css["row"]} key={q.id}>
                    <label title={`terminal ${q.term}`}>{q.term}</label>
                    {open
                      ? <span className={css["unconn"]} aria-label={`${q.term} is not connected`}>not connected</span>
                      : <button className={css["link"]} aria-label={`open net ${nm}`} title={`Open net ${nm} in the Nets section`} onClick={() => openNet(q.net)}>{nm}</button>}
                  </div>
                );
              })}
            </div>
          )}
        </div>
        {unconnected.length > 0 && (
          <div className={css["warn"]} role="status" data-testid="unconnected-warning">
            <AlertTriangle size={12} /> <span>{name} has unconnected terminals: {unconnected.join(", ")}. Connect them in Nets or by wiring on the canvas.</span>
          </div>
        )}
        <div className={css["buttons"]}>
          <button title="Rotate 90 degrees clockwise (R)" onClick={() => run(`rotated ${name}`, () => ({ layout: patchDevPos(layout, ctx.scope, name, base, { rot: nextRotation(stored?.rot) }) }))}><RotateCw size={12} /> Rotate</button>
          {(isMos || dev.type === "npn" || dev.type === "pnp") && <button title="Mirror about the vertical axis (M)" onClick={() => run(`mirrored ${name}`, () => ({ layout: patchDevPos(layout, ctx.scope, name, base, { mirror: !dev.mirror }) }))}><FlipHorizontal2 size={12} /> Mirror</button>}
          {isTwo && <button title="Swap the terminals top / bottom" onClick={() => run(`flipped ${name}`, () => ({ layout: patchDevPos(layout, ctx.scope, name, base, { flip: !dev.flip }) }))}><FlipVertical2 size={12} /> Flip</button>}
          {dev.pinned && <button title="Forget the stored position; the auto-placer places it again" onClick={() => run(`${name} auto-placed`, () => ({ layout: removeDev(layout, ctx.scope, name) }))}>Auto place</button>}
          <button className={css["danger"]} title="Delete the device (Delete)" onClick={p.onDelete}><Trash2 size={12} /> Delete</button>
        </div>
      </div>
    );
  })();

  // ---- port ---------------------------------------------------------------------------------
  const portView = port && (
    <div className={css["section"]} data-testid="inspector-port">
      <h5>Port</h5>
      <div className={css["row"]}><label>name</label>
        <Commit label="port name" value={port.name} focusMe={p.focus?.field === "name" || p.focus?.field === "net"}
          onCommit={(v) => run(`renamed port ${port.name} to ${v}`, () => ({ text: renameNet(ctx.text, ctx.scope, port.name, v), layout: renamePort(layout, ctx.scope, port.name, v) }))} />
      </div>
      <div className={css["row"]}><label>direction</label>
        <select aria-label="port direction" value={port.dir} onChange={(e) => run(`${port.name}: ${e.target.value}`, () => ({ text: setPortDir(ctx.text, ctx.scope, port.name, e.target.value as PortDir, ctx.dialect) }))}>
          {DIRS.map((d) => <option key={d} value={d}>{d}</option>)}
        </select>
      </div>
      <div className={css["muted"]}>{port.inferred ? "inferred from the connections; pick a direction to declare it" : "declared in the netlist"}</div>
      <div className={css["buttons"]}>
        {port.pinned && <button onClick={() => run(`${port.name} auto-placed`, () => ({ layout: removePortPos(layout, ctx.scope, port.name) }))}>Auto place</button>}
        <button className={css["danger"]} title="Remove the port (the net stays on its devices)" onClick={p.onDelete}><Trash2 size={12} /> Remove port</button>
      </div>
    </div>
  );

  // ---- wire segment / pin -------------------------------------------------------------------
  const segView = seg && (
    <div className={css["section"]} data-testid="inspector-seg">
      <h5>Wire</h5>
      <div className={css["title"]}>{s.netNames[seg.net] ?? seg.net}</div>
      <div className={css["muted"]}>Cutting this segment leaves the device pins on its far side unconnected (no-connect).</div>
      <div className={css["buttons"]}>
        <button onClick={() => { const r = disconnectSegment(ctx, seg.net, seg.index); if (!r.text) { setErr(r.note); return; } run(r.note, () => ({ text: r.text })); }}><Scissors size={12} /> Cut (disconnect)</button>
        <button onClick={() => p.onSelect(new Set([selKey.net(seg.net)]))}>Select net</button>
      </div>
    </div>
  );
  const pinView = pin && (
    <div className={css["section"]} data-testid="inspector-pin">
      <h5>Pin</h5>
      <div className={css["title"]}>{pin.dev.dev.name}.{pin.pin.term} {isNcNode(pin.pin.net) ? "is not connected" : `on ${s.netNames[pin.pin.net] ?? pin.pin.net}`}</div>
      <div className={css["muted"]}>Drag from a pin to another pin, a wire, a rail or a port to connect it.</div>
      <div className={css["buttons"]}>
        <button onClick={() => { const r = detachPins(ctx, [pin.pin]); if (!r.text) { setErr(r.note); return; } run(r.note, () => ({ text: r.text })); }}><Unlink size={12} /> Disconnect pin</button>
      </div>
    </div>
  );

  const multiView = items.length > 1 && (
    <div className={css["section"]} data-testid="inspector-multi">
      <h5>Selection</h5>
      <div>{items.filter((k) => k.startsWith("dev:")).length} devices, {items.filter((k) => k.startsWith("port:")).length} ports, {items.filter((k) => k.startsWith("seg:")).length} wires</div>
      <div className={css["buttons"]}><button className={css["danger"]} onClick={p.onDelete}><Trash2 size={12} /> Delete selected</button></div>
    </div>
  );

  const activeKey = selNet ?? navNet;
  const placed = placedCount(layout, ctx.scope);
  return (
    <div className={css["panel"]} style={p.width ? { width: p.width } : undefined} data-testid="schematic-inspector" ref={panelRef} onPointerDown={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
      {err && <div className={css["err"]} role="alert">{err}</div>}
      <NetsSection ctx={ctx} layout={layout} nets={nets} pending={pending} setPending={setPending} activeKey={activeKey} setActive={setNavNet} focusName={p.focus?.field === "net" && selNet !== undefined}
        run={run} setErr={setErr} onSelect={p.onSelect} />
      <div className={css["section"]} data-testid="inspector-palette">
        <h5>Add device{p.pdk ? ` (${p.pdk})` : ""}</h5>
        <div className={css["palette"]}>
          {kinds.map((k) => {
            const models = palette.filter((d) => d.kind === k);
            const pick = models.find((d) => d.model === modelPick[k]) ?? models[0]!;
            return (
              <span key={k} style={{ display: "contents" }}>
                <select aria-label={`${k} model`} value={pick.model} onChange={(e) => setModelPick({ ...modelPick, [k]: e.target.value })}>
                  {models.map((d) => <option key={d.model} value={d.model}>{d.model || d.label}{d.model && d.label ? ` - ${d.label}` : ""}</option>)}
                </select>
                <button aria-label={`add ${k}`} onClick={() => p.onAddDevice(specOf(pick))}><Plus size={11} /> {KIND_LABEL[k] ?? k}</button>
              </span>
            );
          })}
          {subckts.length > 0 && (
            <>
              <select aria-label="subckt to instantiate" value={subckts.some((x) => x.name === subPick) ? subPick : subckts[0]!.name} onChange={(e) => setSubPick(e.target.value)}>
                {subckts.map((x) => <option key={x.name} value={x.name}>{x.name}</option>)}
              </select>
              <button aria-label="add subckt instance"
                onClick={() => { const x = subckts.find((q) => q.name === subPick) ?? subckts[0]!; p.onAddDevice(subcktSpec(x)); }}><Plus size={11} /> Instance</button>
            </>
          )}
        </div>
      </div>
      {devView || portView || segView || pinView || multiView || (net !== undefined ? null : (
        <div className={css["section"]}>
          <h5>Edit</h5>
          <div className={css["muted"]}>Click a symbol, port, wire or net label to inspect it. Drag symbols to move them, drag from a pin to wire it (Shift: move only that pin). Delete removes, Ctrl+Z undoes. Double-click a label to rename a net.</div>
        </div>
      ))}
      <div className={css["section"]} data-testid="inspector-layout">
        <h5>Layout</h5>
        <div className={css["row"]}>
          <span className={css["muted"]} style={{ flex: 1 }}>{placed === 0 ? "all symbols auto-placed" : `${placed} placed by hand`}</span>
          <button disabled={placed === 0} onClick={p.onResetLayout} title="Forget every stored position of this subcircuit">Reset layout</button>
        </div>
      </div>
    </div>
  );
}

type NetsProps = {
  ctx: EditCtx;
  layout: SchematicLayout;
  nets: Map<string, NetInfo>;
  pending: string[];
  setPending: (f: (cur: string[]) => string[]) => void;
  activeKey: string | null;
  setActive: (k: string | null) => void;
  focusName: boolean;
  run: (note: string, fn: () => { text?: string; layout?: SchematicLayout } | null) => void;
  setErr: (m: string | null) => void;
  onSelect: (sel: Set<SelKey>) => void;
};

/** The scope's nets: a searchable list, "New net", and the editor of the open one (name, port, direction, terminals). */
function NetsSection(p: NetsProps) {
  const { ctx, layout, nets, pending, activeKey, run } = p;
  const s = ctx.schematic;
  const sub = scopeSub(ctx.parsed, ctx.scope);
  const [q, setQ] = useState("");
  const [pickDev, setPickDev] = useState("");
  const [pickTerm, setPickTerm] = useState("");

  const all: Array<NetInfo & { empty?: boolean }> = [...nets.values()];
  for (const n of pending) if (!nets.has(netKey(n))) all.push({ key: netKey(n), name: n, port: false, rail: false, terms: [], empty: true });
  all.sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
  const shown = all.filter((n) => n.name.toLowerCase().includes(q.trim().toLowerCase()));
  const cur = activeKey ? all.find((n) => n.key === activeKey) : undefined;

  const newNet = () => {
    const used = new Set(pending.map(netKey));
    let name = sub ? uniqueNetName(sub, "net") : "net1";
    for (let k = 1; used.has(netKey(name)) || nets.has(netKey(name)); k++) name = `net${k}`;
    p.setPending((c) => [...c, name]);
    p.setActive(netKey(name));
    p.setErr(null);
  };

  const dirOf = (n: NetInfo): PortDir => s.ports.find((x) => netKey(x.name) === n.key)?.dir ?? sub?.dirs[n.key] ?? "inout";
  const renameCur = (n: NetInfo & { empty?: boolean }, to: string) => {
    if (!/^[^\s=]+$/.test(to)) { p.setErr(`invalid net name "${to}"`); return; }
    if (isNcNode(to)) { p.setErr(`"${to}" is reserved for unconnected terminals`); return; }
    if (netKey(to) !== n.key && (nets.has(netKey(to)) || pending.some((x) => netKey(x) === netKey(to)))) { p.setErr(`net ${to} already exists: connect the terminals to it instead`); return; }
    if (n.empty) { p.setPending((c) => c.map((x) => (netKey(x) === n.key ? to : x))); p.setActive(netKey(to)); p.setErr(null); return; }
    run(`renamed net ${n.name} to ${to}`, () => ({ text: renameNet(ctx.text, ctx.scope, n.name, to), layout: n.port ? renamePort(layout, ctx.scope, n.name, to) : undefined }));
    p.setActive(netKey(to));
  };
  const togglePort = (n: NetInfo, on: boolean) => {
    if (on) run(`${n.name} is a port`, () => ({ text: addPort(ctx.text, ctx.scope, n.name, undefined, ctx.dialect) }));
    else run(`${n.name} is no longer a port`, () => ({ text: removePortText(ctx.text, ctx.scope, n.name), layout: removePortPos(layout, ctx.scope, n.name) }));
  };

  const devs = s.devices;
  const dSel = devs.find((d) => d.dev.name === pickDev) ?? devs[0];
  const terms = (dSel?.pins ?? []).filter((x) => x.node >= 0).sort((a, b) => a.node - b.node);
  const tSel = terms.find((x) => x.term === pickTerm) ?? terms[0];

  return (
    <div className={css["section"]} data-testid="inspector-nets">
      <h5>Nets</h5>
      <div className={css["row"]}>
        <input aria-label="search nets" placeholder="search nets" value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.stopPropagation()} />
        <button aria-label="new net" title="Create an empty net" onClick={newNet}><Plus size={11} /> New net</button>
      </div>
      <div className={css["netList"]} role="listbox" aria-label="nets">
        {shown.map((n) => (
          <button key={n.key} role="option" aria-selected={n.key === activeKey} aria-label={`net ${n.name}`} className={`${css["netItem"]} ${n.key === activeKey ? css["netOn"] : ""}`} onClick={() => p.setActive(n.key)}>
            <span className={css["name"]}>{n.name}</span>
            <span className={css["muted"]}>{n.port ? "port" : n.rail ? "rail" : n.empty ? "empty" : ""} {n.terms.length > 0 ? n.terms.length : ""}</span>
          </button>
        ))}
        {shown.length === 0 && <div className={css["muted"]}>no nets</div>}
      </div>
      {cur && (
        <div className={css["netEdit"]} data-testid="inspector-net">
          <div className={css["row"]}><label>name</label>
            <Commit label="net name" value={cur.name} focusMe={p.focusName} onCommit={(v) => renameCur(cur, v)} />
          </div>
          <div className={css["row"]}>
            <label className={css["check"]}><input type="checkbox" aria-label="is port" checked={cur.port} onChange={(e) => togglePort(cur, e.target.checked)} /> is port</label>
            <select aria-label="net port direction" disabled={!cur.port} value={dirOf(cur)}
              onChange={(e) => run(`${cur.name}: ${e.target.value}`, () => ({ text: setPortDir(ctx.text, ctx.scope, cur.name, e.target.value as PortDir, ctx.dialect) }))}>
              {DIRS.map((d) => <option key={d} value={d}>{d}</option>)}
            </select>
          </div>
          {cur.empty && <div className={css["muted"]}>Empty net: it is only kept here until a terminal is connected to it or it is made a port.</div>}
          {cur.rail && <div className={css["muted"]}>a supply rail</div>}
          <div className={css["muted"]}>{cur.terms.length} terminal{cur.terms.length === 1 ? "" : "s"}</div>
          <ul className={css["terms"]} aria-label="terminals on this net">
            {cur.terms.map((t) => (
              <li key={t.pinId} className={css["term"]}>
                <button className={css["link"]} aria-label={`select ${t.dev}`} title={`Select ${t.dev}`}
                  onClick={() => { const d = devs.find((x) => x.dev.name === t.dev); if (d) p.onSelect(new Set([selKey.dev(d.id)])); }}>{t.dev}.{t.term}</button>
                <button className={css["iconBtn"]} aria-label={`disconnect ${t.dev}.${t.term}`} title="Disconnect: the terminal becomes unconnected (no-connect)"
                  onClick={() => { const pin = devs.flatMap((d) => d.pins).find((x) => x.id === t.pinId); if (!pin) return; const r = detachPins(ctx, [pin]); if (!r.text) { p.setErr(r.note); return; } run(r.note, () => ({ text: r.text })); }}><X size={11} /></button>
              </li>
            ))}
          </ul>
          {devs.length > 0 && (
            <div className={`${css["row"]} ${css["spaced"]}`} data-testid="net-connect">
              <select aria-label="connect device" value={dSel?.dev.name ?? ""} onChange={(e) => { setPickDev(e.target.value); setPickTerm(""); }}>
                {devs.map((d) => <option key={d.id} value={d.dev.name}>{d.dev.name}</option>)}
              </select>
              <select aria-label="connect terminal" value={tSel?.term ?? ""} onChange={(e) => setPickTerm(e.target.value)}>
                {terms.map((x) => <option key={x.id} value={x.term}>{x.term} ({isNcNode(x.net) ? "not connected" : s.netNames[x.net] ?? x.net})</option>)}
              </select>
              <button aria-label="connect to net" disabled={!dSel || !tSel} title="Connect this terminal to the net"
                onClick={() => { if (dSel && tSel) run(`${dSel.dev.name}.${tSel.term} -> ${cur.name}`, () => ({ text: editDevice(ctx.text, ctx.scope, dSel.dev.name, { nodeAt: { [tSel.node]: cur.name } }) })); }}>Connect</button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
