import { isNcNode } from "../lib/noconnect";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Download, Maximize, Pencil, Redo2, Undo2, ZoomIn, ZoomOut } from "lucide-react";
import type { PdkDevice } from "../api/types";
import { api } from "../store/settings";
import { GridControls, useGridSettings } from "./GridControls";
import { gridGeometry, type GridSettings } from "../lib/grid";
import { buildSchematic, GRID, emptySchematic, type Placed, type Rect } from "../lib/schematic";
import { placeNetLabels } from "../lib/schematicLabels";
import { deleteDevice, detectDialect, removePort as removePortText } from "../lib/netlistEdit";
import { addDeviceCard, addedNote, connect, detachPins, disconnectSegment, freeSpot, hitTest, inBox, type DeviceSpec, type EditCtx, type Hit } from "../lib/schematicEdit";
import { devPos, emptyLayout, nextRotation, patchDevPos, removeDev, removePort as removePortPos, resetScope, scopeOf, setDevPos, setPortPos, snap, type DevPos, type SchematicLayout } from "../lib/schematicLayout";
import { defaultSubckt, parseSpice, type SpiceDevice } from "../lib/spice";
import { usePanelFill } from "./PanelSize";
import { undoKey } from "../lib/undoKey";
import { SchematicInspector, type FocusRequest } from "./SchematicInspector";
import { Splitter } from "./Splitter";
import { clampRatio } from "../lib/splitter";
import { DARK, LIGHT, SchematicSvg, selKey, type EditOverlay, type SelKey } from "./SchematicSvg";
import css from "./SchematicViewer.module.css";
import { ui } from "./ui";

type View = { k: number; tx: number; ty: number };
const TOP_LEVEL = "\u0000top";
export const SCHEMATIC_DEBOUNCE_MS = 300;

/** What a stage that edits the netlist gives the viewer: where edits go, undo, and the process whose devices the palette offers. */
export type SchematicEditor = {
  apply: (ch: { text?: string; layout?: SchematicLayout }) => void;
  undo: () => void;
  redo: () => void;
  canUndo: boolean;
  canRedo: boolean;
  pdk: string | null;
};

function fitView(b: Rect, w: number, h: number): View {
  const pad = 16;
  const k = Math.min((w - 2 * pad) / b.w, (h - 2 * pad) / b.h, 1.6);
  return { k, tx: (w - b.w * k) / 2 - b.x * k, ty: (h - b.h * k) / 2 - b.y * k };
}

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    if (ms <= 0) { setV(value); return; }
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return ms <= 0 ? value : v;
}

function prefersDark(): boolean {
  try { return typeof window !== "undefined" && !!window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches; } catch { return false; }
}

const PREF_PREFIX = "aicdo.view.";
/** A boolean view preference kept in localStorage under `key` (like the grid settings; storage failures fall back to `fallback`). */
export function useViewFlag(key: string, fallback: boolean): [boolean, (v: boolean) => void] {
  const [v, setV] = useState<boolean>(() => {
    try {
      const raw = window.localStorage.getItem(PREF_PREFIX + key);
      return raw === null ? fallback : raw === "1";
    } catch { return fallback; }
  });
  const set = useCallback((n: boolean) => {
    setV(n);
    try { window.localStorage.setItem(PREF_PREFIX + key, n ? "1" : "0"); } catch { /* storage unavailable: the choice lasts for the session only */ }
  }, [key]);
  return [v, set];
}

type Drag =
  | { kind: "pan"; x: number; y: number; tx: number; ty: number; moved: boolean }
  | { kind: "move"; x: number; y: number; devs: Set<string>; ports: Set<string>; moved: boolean }
  | { kind: "wire"; pinId: string; x: number; y: number; moved: boolean }
  | { kind: "box"; x: number; y: number; moved: boolean; add: boolean };

export const INSPECTOR_W_KEY = "aicdo.schematic.inspector.w";
export const INSPECTOR_W = { def: 280, min: 240, max: 560 };
const MIN_CANVAS_PX = 240;

function loadInspectorW(): number {
  try {
    const v = Number(window.localStorage.getItem(INSPECTOR_W_KEY));
    return Number.isFinite(v) && v >= INSPECTOR_W.min && v <= INSPECTOR_W.max ? v : INSPECTOR_W.def;
  } catch { return INSPECTOR_W.def; }
}

const EDIT_HINT = "Edit mode: drag symbols, drag from a pin to wire (Shift: this pin only), Delete removes, Alt-drag or middle button pans";

export function SchematicViewer({ text, top, selected, onSelectDevice, debounceMs = SCHEMATIC_DEBOUNCE_MS, height, layout, editor }: {
  text: string;
  top?: string | null;
  /** Device name highlighted from outside (the device table). */
  selected?: string | null;
  onSelectDevice?: (dev: SpiceDevice) => void;
  debounceMs?: number;
  /** Fixed canvas height in px. Without it the canvas fills its workspace panel, else it is 600 px. */
  height?: number;
  /** Hand-placed positions (the design's layout sidecar); applied in view mode too. */
  layout?: SchematicLayout;
  /** Present on stages that edit the netlist: enables the Edit toggle. */
  editor?: SchematicEditor;
}) {
  const fill = usePanelFill() && height === undefined;
  const [editing, setEditing] = useState(false);
  const canEdit = editor !== undefined;
  const isEditing = editing && canEdit;
  // while editing the drawing follows the text at once (an edit must show before the next one)
  const src = useDebounced(text, isEditing ? 0 : debounceMs);
  const parsed = useMemo(() => parseSpice(src), [src]);
  const [pick, setPick] = useState<string | null>(null);
  const options = useMemo(() => {
    const o = parsed.subckts.map((s) => ({ value: s.name, label: s.name }));
    if (parsed.top.devices.length > 0) o.push({ value: TOP_LEVEL, label: "(top level)" });
    return o;
  }, [parsed]);
  const def = defaultSubckt(parsed, top);
  const eff = pick !== null && options.some((o) => o.value === pick) ? pick : def === "" && parsed.top.devices.length > 0 ? TOP_LEVEL : def || (options[0]?.value ?? TOP_LEVEL);
  const scope = eff === TOP_LEVEL ? "" : eff;
  const lay = layout ?? emptyLayout();
  const scopeLayout = useMemo(() => scopeOf(lay, scope), [lay, scope]);
  const schematic = useMemo(() => {
    try { return buildSchematic(parsed, scope, { layout: scopeLayout }); } catch (e) { return emptySchematic(eff, `cannot draw: ${e instanceof Error ? e.message : String(e)}`); }
  }, [parsed, scope, scopeLayout, eff]);
  const ctx: EditCtx = useMemo(() => ({ text: src, parsed, scope, schematic, dialect: detectDialect(src) }), [src, parsed, scope, schematic]);

  const [grid, setGrid] = useGridSettings("schematic", { background: prefersDark() ? "dark" : "white", type: "dots", major: true });
  const pal = grid.background === "dark" ? DARK : LIGHT;
  const [netLabels, setNetLabels] = useViewFlag("schematic.netLabels", true);
  const labels = useMemo(() => (netLabels ? placeNetLabels(schematic) : []), [schematic, netLabels]);

  const box = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLDivElement>(null);
  const svg = useRef<SVGSVGElement>(null);
  const [size, setSize] = useState({ w: 800, h: height ?? 600 });
  const [view, setView] = useState<View>({ k: 1, tx: 0, ty: 0 });
  const fitted = useRef("");
  const [hotNet, setHotNet] = useState<string | null>(null);
  const [hotDev, setHotDev] = useState<string | null>(null);
  const [sel, setSel] = useState<string | null>(null);

  // ---- edit state ---------------------------------------------------------------------------
  const [selection, setSelection] = useState<Set<SelKey>>(() => new Set());
  const [focusReq, setFocusReq] = useState<FocusRequest>(null);
  const [note, setNote] = useState<string | null>(null);
  const [ghost, setGhost] = useState<EditOverlay["ghost"]>(null);
  const [wire, setWire] = useState<EditOverlay["wire"]>(null);
  const [selBox, setSelBox] = useState<Rect | null>(null);
  const [pdkDevices, setPdkDevices] = useState<PdkDevice[]>([]);
  const drag = useRef<Drag | null>(null);
  const pdk = editor?.pdk ?? null;
  const stage = useRef<HTMLDivElement>(null);
  const [inspW, setInspW] = useState(loadInspectorW);
  const [stageW, setStageW] = useState(0);
  useEffect(() => {
    const el = stage.current;
    if (!el) return;
    const measure = () => setStageW(el.getBoundingClientRect().width);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  // width of the stage the inspector's share is taken of (jsdom and the first paint have no measurement)
  const stageBase = stageW > 0 ? stageW : 1000;
  const maxInsp = Math.max(INSPECTOR_W.min, Math.min(INSPECTOR_W.max, stageBase - MIN_CANVAS_PX - 8));
  const inspPx = Math.round(Math.min(maxInsp, Math.max(INSPECTOR_W.min, inspW)));
  const inspRatio = 1 - inspPx / stageBase;
  const widthOf = (ratio: number) => Math.round(Math.min(maxInsp, Math.max(INSPECTOR_W.min, (1 - clampRatio(ratio, stageW, MIN_CANVAS_PX)) * stageBase)));
  const saveInspW = (ratio: number) => {
    try { window.localStorage.setItem(INSPECTOR_W_KEY, String(widthOf(ratio))); } catch { /* per-session only */ }
  };

  useEffect(() => {
    if (!isEditing || !pdk) { setPdkDevices([]); return; }
    let alive = true;
    Promise.resolve().then(() => api.pdkDevices(pdk)).then((d) => { if (alive) setPdkDevices(Array.isArray(d) ? d : []); }, () => { if (alive) setPdkDevices([]); });
    return () => { alive = false; };
  }, [isEditing, pdk]);

  // selection keys that no longer exist after a rebuild are dropped
  useEffect(() => {
    setSelection((cur) => {
      if (cur.size === 0) return cur;
      const next = new Set<SelKey>();
      for (const k of cur) {
        if (k.startsWith("dev:") && schematic.devices.some((d) => d.id === k.slice(4))) next.add(k);
        else if (k.startsWith("port:") && schematic.ports.some((q) => q.name === k.slice(5))) next.add(k);
        else if (k.startsWith("net:") && (k.slice(4) in schematic.nets || schematic.rails.some((r) => r.net === k.slice(4)))) next.add(k);
        else if (k.startsWith("seg:")) { const [, n, i] = k.split(":"); if ((schematic.wires[n!] ?? []).length > Number(i)) next.add(k); }
        else if (k.startsWith("pin:") && schematic.devices.some((d) => d.pins.some((p) => p.id === k.slice(4)))) next.add(k);
      }
      return next.size === cur.size ? cur : next;
    });
  }, [schematic]);
  useEffect(() => { if (!isEditing) { setSelection(new Set()); setGhost(null); setWire(null); setSelBox(null); } }, [isEditing]);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const measure = () => { const r = el.getBoundingClientRect(); if (r.width > 0 && r.height > 0) setSize({ w: r.width, h: r.height }); };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const fit = useCallback(() => setView(fitView(schematic.bounds, size.w, size.h)), [schematic, size]);
  useEffect(() => {
    const key = `${eff}|${schematic.devices.length > 0}`;
    if (fitted.current !== key) { fitted.current = key; fit(); }
  }, [eff, schematic, fit]);
  // when the first measurement arrives, refit once
  const firstSize = useRef(true);
  useEffect(() => { if (firstSize.current && size.w !== 800) { firstSize.current = false; fit(); } }, [size, fit]);

  useEffect(() => {
    const el = svg.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = el.getBoundingClientRect();
      const px = e.clientX - r.left, py = e.clientY - r.top;
      const f = Math.exp(-e.deltaY * 0.0015);
      setView((v) => {
        const k = Math.min(8, Math.max(0.05, v.k * f));
        const r2 = k / v.k;
        return { k, tx: px - (px - v.tx) * r2, ty: py - (py - v.ty) * r2 };
      });
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [schematic.devices.length > 0]); // eslint-disable-line react-hooks/exhaustive-deps

  const zoomBy = (f: number) => setView((v) => {
    const k = Math.min(8, Math.max(0.05, v.k * f)), r = k / v.k, cx = size.w / 2, cy = size.h / 2;
    return { k, tx: cx - (cx - v.tx) * r, ty: cy - (cy - v.ty) * r };
  });

  const byId = useMemo(() => new Map(schematic.devices.map((d) => [d.id, d])), [schematic]);

  // ---- edits --------------------------------------------------------------------------------
  const applyEdit = (ch: { text?: string; layout?: SchematicLayout }, msg: string) => {
    editor?.apply(ch);
    setNote(msg);
  };
  const storedOf = (p: Placed): DevPos => {
    const cur = devPos(scopeLayout, p.dev.name);
    if (cur) return cur;
    const base: DevPos = { x: p.anchor, y: p.body.y };
    if (p.type === "nmos" || p.type === "pmos" || p.type === "npn" || p.type === "pnp") base.mirror = p.mirror;
    else if (p.type !== "sub" && p.type !== "box") base.flip = p.flip;
    return base;
  };
  const moveSelection = (devs: Set<string>, ports: Set<string>, dx: number, dy: number) => {
    if (dx === 0 && dy === 0) return;
    let l = lay;
    for (const id of devs) {
      const p = byId.get(id);
      if (!p) continue;
      const cur = storedOf(p);
      l = setDevPos(l, scope, p.dev.name, { ...cur, x: cur.x + dx, y: cur.y + dy });
    }
    for (const name of ports) {
      const q = schematic.ports.find((x) => x.name === name);
      if (q) l = setPortPos(l, scope, name, { x: q.body.x + dx, y: q.body.y + dy, side: q.side });
    }
    applyEdit({ layout: l }, `moved ${devs.size + ports.size} symbol${devs.size + ports.size === 1 ? "" : "s"}`);
  };
  const selDevs = () => [...selection].filter((k) => k.startsWith("dev:")).map((k) => k.slice(4));
  const selPorts = () => [...selection].filter((k) => k.startsWith("port:")).map((k) => k.slice(5));
  const deleteSelection = () => {
    if (!canEdit || selection.size === 0) return;
    let t = ctx.text;
    let l = lay;
    const notes: string[] = [];
    // wires and pins first: they need the pins of devices that may be deleted below
    for (const k of selection) {
      if (k.startsWith("seg:")) {
        const [, n, i] = k.split(":");
        const r = disconnectSegment({ ...ctx, text: t }, n!, Number(i));
        if (r.text) { t = r.text; notes.push(r.note); } else notes.push(r.note);
        break; // one cut per step: the segment indices change after the rebuild
      }
    }
    const pins = [...selection].filter((k) => k.startsWith("pin:")).map((k) => schematic.devices.flatMap((d) => d.pins).find((p) => p.id === k.slice(4))).filter((p): p is NonNullable<typeof p> => !!p);
    if (pins.length > 0) { const r = detachPins({ ...ctx, text: t }, pins); if (r.text) { t = r.text; notes.push(r.note); } }
    for (const id of selDevs()) {
      const p = byId.get(id);
      if (!p) continue;
      t = deleteDevice(t, scope, p.dev.name);
      l = removeDev(l, scope, p.dev.name);
      notes.push(`deleted ${p.dev.name}`);
    }
    for (const name of selPorts()) {
      t = removePortText(t, scope, name);
      l = removePortPos(l, scope, name);
      notes.push(`removed port ${name}`);
    }
    if (notes.length === 0) return;
    setSelection(new Set());
    applyEdit({ text: t !== ctx.text ? t : undefined, layout: l !== lay ? l : undefined }, notes.join(", "));
  };
  const addDeviceAt = (spec: DeviceSpec) => {
    try {
      const r = addDeviceCard(ctx, spec);
      // the new symbol goes to the free spot nearest the middle of what is on screen
      const cx = (size.w / 2 - view.tx) / view.k, cy = (size.h / 2 - view.ty) / view.k;
      const at = freeSpot(schematic, spec, cx, cy, labels);
      const l = setDevPos(lay, scope, r.name, { x: snap(at.x), y: snap(at.y) });
      applyEdit({ text: r.text, layout: l }, addedNote(r.name, r.open));
      setSelection(new Set([selKey.dev(r.name)]));
    } catch (e) { setNote(e instanceof Error ? e.message : String(e)); }
  };
  const rotateSelection = (mirror: boolean) => {
    let l = lay;
    for (const id of selDevs()) {
      const p = byId.get(id);
      if (!p) continue;
      const cur = storedOf(p);
      l = mirror ? patchDevPos(l, scope, p.dev.name, cur, { mirror: !p.mirror }) : patchDevPos(l, scope, p.dev.name, cur, { rot: nextRotation(cur.rot) });
    }
    if (l !== lay) applyEdit({ layout: l }, mirror ? "mirrored" : "rotated");
  };

  // ---- pointer handling ---------------------------------------------------------------------
  const toWorld = (clientX: number, clientY: number): [number, number] => {
    const r = svg.current?.getBoundingClientRect();
    const px = clientX - (r?.left ?? 0), py = clientY - (r?.top ?? 0);
    return [(px - view.tx) / view.k, (py - view.ty) / view.k];
  };
  const tol = () => 8 / view.k;
  const select = (key: SelKey | null, add: boolean) => {
    setSelection((cur) => {
      if (key === null) return add ? cur : new Set();
      const next = add ? new Set(cur) : new Set<SelKey>();
      if (add && cur.has(key)) next.delete(key); else next.add(key);
      return next;
    });
  };
  const hitTarget = (h: Hit | null, excludePin?: string): string | null => {
    if (!h) return null;
    if (h.kind === "pin") return h.pin.id === excludePin ? null : h.pin.net;
    if (h.kind === "seg" || h.kind === "rail") return h.net;
    if (h.kind === "port") return h.port.net;
    return null;
  };

  const onPointerDown = (e: React.PointerEvent) => {
    if (e.button !== 0 && e.button !== 1) return;
    (e.currentTarget as Element).setPointerCapture?.(e.pointerId);
    canvas.current?.focus({ preventScroll: true });
    if (!isEditing || e.button === 1 || e.altKey) {
      drag.current = { kind: "pan", x: e.clientX, y: e.clientY, tx: view.tx, ty: view.ty, moved: false };
      return;
    }
    const [wx, wy] = toWorld(e.clientX, e.clientY);
    const h = hitTest(schematic, wx, wy, tol());
    const add = e.shiftKey;
    if (h?.kind === "pin") { drag.current = { kind: "wire", pinId: h.pin.id, x: wx, y: wy, moved: false }; return; }
    if (h?.kind === "dev" || h?.kind === "port") {
      const key = h.kind === "dev" ? selKey.dev(h.dev.id) : selKey.port(h.port.name);
      let devs = new Set(selDevs()), ports = new Set(selPorts());
      if (!selection.has(key)) {
        select(key, add);
        if (!add) { devs = new Set(); ports = new Set(); }
        if (h.kind === "dev") devs.add(h.dev.id); else ports.add(h.port.name);
      } else if (add) { select(key, true); return; }
      if (h.kind === "dev") onSelectDevice?.(h.dev.dev);
      drag.current = { kind: "move", x: wx, y: wy, devs, ports, moved: false };
      return;
    }
    if (h?.kind === "seg") { select(selKey.seg(h.net, h.index), add); return; }
    if (h?.kind === "rail") { select(selKey.net(h.net), add); return; }
    const label = (e.target as Element).closest?.("[data-net-label]");
    if (label) { select(selKey.net(label.getAttribute("data-net-label")!), add); return; }
    drag.current = { kind: "box", x: wx, y: wy, moved: false, add };
  };
  const onPointerMove = (e: React.PointerEvent) => {
    const d = drag.current;
    if (!d) return;
    if (d.kind === "pan") {
      const dx = e.clientX - d.x, dy = e.clientY - d.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) d.moved = true;
      if (d.moved) setView((v) => ({ ...v, tx: d.tx + dx, ty: d.ty + dy }));
      return;
    }
    const [wx, wy] = toWorld(e.clientX, e.clientY);
    if (Math.abs(wx - d.x) + Math.abs(wy - d.y) > 3 / view.k) d.moved = true;
    if (!d.moved) return;
    if (d.kind === "move") setGhost({ dx: snap(wx - d.x), dy: snap(wy - d.y), devs: d.devs, ports: d.ports });
    else if (d.kind === "wire") {
      const pin = schematic.devices.flatMap((q) => q.pins).find((p) => p.id === d.pinId) ?? schematic.ports.map((q) => q.pin).find((p) => p.id === d.pinId);
      if (!pin) return;
      const target = hitTarget(hitTest(schematic, wx, wy, tol()), d.pinId);
      setWire({ x1: pin.x, y1: pin.y, x2: wx, y2: wy, target: target === pin.net ? null : target });
    } else if (d.kind === "box") setSelBox({ x: Math.min(d.x, wx), y: Math.min(d.y, wy), w: Math.abs(wx - d.x), h: Math.abs(wy - d.y) });
  };
  const onPointerUp = (e: React.PointerEvent) => {
    const d = drag.current;
    if (!d) return;
    if (d.kind === "pan") { setTimeout(() => { drag.current = null; }, 0); return; }
    drag.current = null;
    const [wx, wy] = toWorld(e.clientX, e.clientY);
    if (d.kind === "move") {
      setGhost(null);
      if (d.moved) moveSelection(d.devs, d.ports, snap(wx - d.x), snap(wy - d.y));
    } else if (d.kind === "wire") {
      setWire(null);
      const pin = schematic.devices.flatMap((q) => q.pins).find((p) => p.id === d.pinId) ?? schematic.ports.map((q) => q.pin).find((p) => p.id === d.pinId);
      if (!pin) return;
      if (!d.moved) { select(pin.dev ? selKey.pin(pin.id) : selKey.port(schematic.ports.find((q) => q.pin.id === pin.id)?.name ?? ""), e.shiftKey); return; }
      const target = hitTarget(hitTest(schematic, wx, wy, tol()), d.pinId);
      if (!target) { setNote("drop on a pin, a wire, a rail or a port to connect"); return; }
      const r = connect(ctx, pin, target, { pinOnly: e.shiftKey });
      if (r.text) applyEdit({ text: r.text }, r.note); else setNote(r.note);
    } else if (d.kind === "box") {
      setSelBox(null);
      if (!d.moved) { if (!d.add) setSelection(new Set()); return; }
      const { devs, ports } = inBox(schematic, d.x, d.y, wx, wy);
      setSelection((cur) => {
        const next = d.add ? new Set(cur) : new Set<SelKey>();
        devs.forEach((q) => next.add(selKey.dev(q.id)));
        ports.forEach((q) => next.add(selKey.port(q.name)));
        return next;
      });
    }
  };
  const onDoubleClick = (e: React.MouseEvent) => {
    if (!isEditing) return;
    const label = (e.target as Element).closest?.("[data-net-label]");
    if (label) { setSelection(new Set([selKey.net(label.getAttribute("data-net-label")!)])); setFocusReq({ field: "net", nonce: Date.now() }); return; }
    const [wx, wy] = toWorld(e.clientX, e.clientY);
    const h = hitTest(schematic, wx, wy, tol());
    if (h?.kind === "dev") { setSelection(new Set([selKey.dev(h.dev.id)])); setFocusReq({ field: "name", nonce: Date.now() }); }
    else if (h?.kind === "port") { setSelection(new Set([selKey.port(h.port.name)])); setFocusReq({ field: "name", nonce: Date.now() }); }
    else if (h?.kind === "rail" || h?.kind === "seg") { setSelection(new Set([selKey.net(h.net)])); setFocusReq({ field: "net", nonce: Date.now() }); }
  };
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (!isEditing || !editor) return;
    if (undoKey(e, editor)) return;
    if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); deleteSelection(); return; }
    if (e.key === "Escape") { setSelection(new Set()); return; }
    const step = e.shiftKey ? 5 * GRID : GRID;
    const arrows: Record<string, [number, number]> = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
    const a = arrows[e.key];
    if (a && selection.size > 0) { e.preventDefault(); moveSelection(new Set(selDevs()), new Set(selPorts()), a[0], a[1]); return; }
    if (e.key === "r" || e.key === "R") { rotateSelection(false); return; }
    if (e.key === "m" || e.key === "M") rotateSelection(true);
  };

  const handlers = {
    enter: (id: string) => setHotDev(id),
    leave: () => setHotDev(null),
    click: (id: string) => {
      if (isEditing || (drag.current && drag.current.kind === "pan" && drag.current.moved)) return;
      const d = byId.get(id);
      if (!d) return;
      setSel(id);
      onSelectDevice?.(d.dev);
    },
    netEnter: (n: string) => setHotNet(n),
    netLeave: () => setHotNet(null),
  };
  const hoverNet = hotNet;
  const hoverDev = hotDev ? byId.get(hotDev) : undefined;
  const selId = (() => {
    if (isEditing) return null;
    if (selected) { const m = schematic.devices.find((d) => d.dev.name.toLowerCase() === selected.toLowerCase()); if (m) return m.id; }
    return sel && byId.has(sel) ? sel : null;
  })();

  const exportSvg = () => {
    const el = svg.current;
    if (!el) return;
    const b = schematic.bounds;
    const clone = el.cloneNode(true) as SVGSVGElement;
    clone.setAttribute("viewBox", `${b.x} ${b.y} ${b.w} ${b.h}`);
    clone.setAttribute("width", String(b.w));
    clone.setAttribute("height", String(b.h));
    clone.removeAttribute("class");
    clone.removeAttribute("style");
    clone.querySelector("[data-grid]")?.remove(); // screen-space grid is not part of the drawing
    clone.querySelector("[data-edit-overlay]")?.remove();
    const content = clone.querySelector("[data-content]");
    content?.removeAttribute("transform");
    const bg = document.createElementNS("http://www.w3.org/2000/svg", "rect");
    for (const [k, v] of Object.entries({ x: String(b.x), y: String(b.y), width: String(b.w), height: String(b.h), fill: pal.bg })) bg.setAttribute(k, v);
    clone.insertBefore(bg, clone.firstChild);
    const blob = new Blob(['<?xml version="1.0" encoding="UTF-8"?>\n', new XMLSerializer().serializeToString(clone)], { type: "image/svg+xml" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${schematic.title.replace(/[^\w.-]+/g, "_") || "schematic"}.svg`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const status = hoverDev
    ? hoverDev.dev.card
    : hoverNet
      ? `net ${schematic.netNames[hoverNet] ?? hoverNet} (${(schematic.nets[hoverNet] ?? []).length} pins)`
      : isEditing
        ? note ?? EDIT_HINT
        : `${schematic.devices.length} devices, ${Object.keys(schematic.nets).filter((n) => !isNcNode(n)).length} nets${schematic.notes.length ? ` - ${schematic.notes[0]}` : ""}`;

  const overlay: EditOverlay | undefined = isEditing ? { selected: selection, ghost, wire, box: selBox } : undefined;

  return (
    <div className={`${css["viewer"]} ${fill ? css["fill"] : ""}`} data-testid="schematic" data-editing={isEditing ? "" : undefined}>
      <div className={css["toolbar"]}>
        {options.length > 1 && (
          <select aria-label="subcircuit" value={eff} onChange={(e) => setPick(e.target.value)}>
            {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        )}
        <GridControls value={grid} onChange={setGrid} />
        <label className={css["toggle"]} title="Name every net that no port or rail already names">
          <input type="checkbox" aria-label="net labels" checked={netLabels} onChange={(e) => setNetLabels(e.target.checked)} /> net labels
        </label>
        {canEdit && (
          <>
            <label className={`${css["toggle"]} ${isEditing ? css["editOn"] : ""}`} title="Edit the schematic: move symbols, wire pins, change devices and ports. Every edit rewrites the netlist text.">
              <input type="checkbox" aria-label="edit mode" checked={isEditing} onChange={(e) => setEditing(e.target.checked)} /> <Pencil size={12} /> edit
            </label>
            {isEditing && (
              <>
                <button onClick={editor.undo} disabled={!editor.canUndo} aria-label="undo" title="Undo (Ctrl+Z)"><Undo2 size={14} /></button>
                <button onClick={editor.redo} disabled={!editor.canRedo} aria-label="redo" title="Redo (Ctrl+Shift+Z)"><Redo2 size={14} /></button>
              </>
            )}
          </>
        )}
        <button onClick={() => zoomBy(1.25)} aria-label="zoom in" title="Zoom in"><ZoomIn size={14} /></button>
        <button onClick={() => zoomBy(0.8)} aria-label="zoom out" title="Zoom out"><ZoomOut size={14} /></button>
        <button onClick={fit} aria-label="fit" title="Fit to view"><Maximize size={14} /> Fit</button>
        <button onClick={exportSvg} aria-label="export svg" title="Export as SVG"><Download size={14} /> Export SVG</button>
        <span className={`${css["status"]} ${ui["mono"] ?? ""} ${isEditing && note ? css["note"] : ""}`} aria-live="polite">{status}</span>
      </div>
      <div ref={stage} className={`${css["stage"]} ${fill ? css["stageFill"] : ""}`} style={fill ? undefined : { height: height ?? 600 }}>
        <div className={css["canvas"]} ref={box} tabIndex={isEditing ? 0 : undefined} onKeyDown={onKeyDown} data-testid="schematic-canvas">
          <div ref={canvas} tabIndex={-1} style={{ position: "absolute", inset: 0, outline: "none" }}>
            {schematic.devices.length === 0 ? (
              <div className={css["empty"]}>{schematic.notes[0] ?? "Nothing to draw."}</div>
            ) : (
              <svg ref={svg} className={`${css["svg"]} ${isEditing ? css["svgEdit"] : ""}`} role="img" aria-label="schematic" style={{ background: pal.bg }}
                onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerUp} onDoubleClick={onDoubleClick}>
                <GridLayer view={view} size={size} grid={grid} c={pal} />
                <g data-content="" transform={`translate(${view.tx},${view.ty}) scale(${view.k})`}>
                  <SchematicSvg s={schematic} c={pal} hotNet={hoverNet} selected={selId} onDevice={handlers} labels={labels} edit={overlay} />
                </g>
              </svg>
            )}
          </div>
        </div>
        {isEditing && editor && (
          <Splitter container={stage} ratio={inspRatio} label="resize inspector" minPx={MIN_CANVAS_PX} defaultRatio={1 - INSPECTOR_W.def / stageBase}
            onChange={(r) => setInspW(widthOf(r))} onCommit={saveInspW} />
        )}
        {isEditing && editor && (
          <SchematicInspector width={inspPx} ctx={ctx} layout={lay} selected={selection} pdkDevices={pdkDevices} pdk={pdk} focus={focusReq}
            onEdit={(ch, msg) => applyEdit(ch, msg)} onSelect={setSelection} onAddDevice={addDeviceAt} onDelete={deleteSelection}
            onResetLayout={() => applyEdit({ layout: resetScope(lay, scope) }, "layout reset")} />
        )}
      </div>
    </div>
  );
}

/** Grid under the schematic, in screen space (positions come from world coordinates, so it follows pan and zoom). */
function GridLayer({ view, size, grid, c }: { view: View; size: { w: number; h: number }; grid: GridSettings; c: { gridMinor: string; gridMajor: string } }) {
  if (grid.type === "none") return null;
  const { xs, ys } = gridGeometry(view, size.w, size.h, GRID);
  const sx = xs.map((l) => ({ p: l.pos * view.k + view.tx, major: grid.major && l.major }));
  const sy = ys.map((l) => ({ p: l.pos * view.k + view.ty, major: grid.major && l.major }));
  const col = (m: boolean) => (m ? c.gridMajor : c.gridMinor);
  return (
    <g data-grid={grid.type} pointerEvents="none">
      {grid.type === "lines" && <>
        {sx.map((l, i) => <line key={`x${i}`} x1={l.p} y1={0} x2={l.p} y2={size.h} stroke={col(l.major)} strokeWidth={l.major ? 1 : 0.6} />)}
        {sy.map((l, i) => <line key={`y${i}`} x1={0} y1={l.p} x2={size.w} y2={l.p} stroke={col(l.major)} strokeWidth={l.major ? 1 : 0.6} />)}
      </>}
      {grid.type === "dots" && sx.flatMap((a, i) => sy.map((b, j) => {
        const m = a.major && b.major;
        return <circle key={`${i},${j}`} cx={a.p} cy={b.p} r={m ? 1.7 : 1} fill={col(a.major || b.major)} />;
      }))}
      {grid.type === "crosses" && sx.flatMap((a, i) => sy.map((b, j) => {
        const m = a.major && b.major, r = m ? 4 : 2.5;
        return <path key={`${i},${j}`} d={`M${a.p - r} ${b.p}H${a.p + r}M${a.p} ${b.p - r}V${b.p + r}`} stroke={col(a.major || b.major)} strokeWidth={m ? 1 : 0.7} />;
      }))}
    </g>
  );
}
