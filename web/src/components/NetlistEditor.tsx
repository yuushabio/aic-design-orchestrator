import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { AlertTriangle, CircleX } from "lucide-react";
import { api } from "../store/settings";
import { clearNetlistDraft, getNetlistDraft, saveNetlistDraft } from "../store/drafts";
import type { DevicePatch, DeviceRow, Diagnostic, NetlistState } from "../api/types";
import { formatSi } from "../lib/chart";
import { deviceKind, scopeCount } from "../lib/devices";
import { emptyLayout, LAYOUT_KEY, normalizeLayout, type SchematicLayout } from "../lib/schematicLayout";
import type { SpiceDevice } from "../lib/spice";
import { undoKey } from "../lib/undoKey";
import { SchematicViewer, type SchematicEditor } from "./SchematicViewer";
import { Splitter } from "./Splitter";
import { loadRatio, saveRatio } from "../lib/splitter";
import { ErrorBox, ui } from "./ui";
import css from "./NetlistEditor.module.css";

export const PARAM_COLS = ["w", "l", "nf", "ng", "m", "value"] as const;
export const DEBOUNCE_MS = 600;

/** Find a param by case-insensitive key; returns [key, value]. */
export function findParam(params: Record<string, number | string>, name: string): [string, number | string] | undefined {
  const k = Object.keys(params).find((x) => x.toLowerCase() === name);
  return k === undefined ? undefined : [k, params[k]!];
}

export function showParam(v: number | string | undefined): string {
  return v === undefined ? "" : typeof v === "number" ? formatSi(v) : v;
}

/** State of the design's netlist, shared by the Netlist, Devices and Schematic panels (one load, one autosave). */
export type NetlistModel = {
  loaded: boolean;
  /** False on stages that only read the netlist: the text and the device cells are then read-only. */
  editable: boolean;
  text: string;
  /** The netlist file name: the uploaded file's own name, else the stored one (null: no netlist yet). */
  fileName: string | null;
  /** Fetch the netlist again (after an upload). */
  reload: () => void;
  diags: Diagnostic[];
  devices: DeviceRow[];
  scopes: number;
  err: unknown;
  status: "" | "saving" | "saved";
  selected: { name: string; scope: string } | null;
  setSelected: (s: { name: string; scope: string } | null) => void;
  onText: (t: string) => void;
  patch: (dev: DeviceRow, changes: DevicePatch) => Promise<void>;
  area: React.RefObject<HTMLTextAreaElement | null>;
  /** PDK the device models identify (`sg13_*` -> ihp-sg13g2), if any. */
  detectedPdk: string | null;
  /** The netlist's cells that can be the design's top. */
  subckts: string[];
  /** Hand-placed schematic positions (the layout sidecar of the design). */
  layout: SchematicLayout;
  /**
   * One edit from the schematic editor: new netlist text and/or layout, recorded as one undo step. The text goes
   * through the same autosave as typing; the layout is saved to its sidecar.
   */
  applyEdit: (ch: { text?: string; layout?: SchematicLayout }) => void;
  /** Undo / redo over typing, device-table edits and schematic edits (one history for the three views). */
  undo: () => void;
  redo: () => void;
  canUndo: boolean;
  canRedo: boolean;
};

type Snap = { text: string; layout: SchematicLayout };
/** Keystrokes closer together than this coalesce into one undo step. */
export const UNDO_TYPING_GAP_MS = 1000;
const UNDO_DEPTH = 200;

export function useNetlistModel(design: string, opts: { editable: boolean; enabled?: boolean; revision?: string; onChanged?: () => void }): NetlistModel {
  const { editable, onChanged, revision } = opts;
  const enabled = opts.enabled ?? true;
  const [selected, setSelected] = useState<{ name: string; scope: string } | null>(null);
  const [text, setText] = useState("");
  const [diags, setDiags] = useState<Diagnostic[]>([]);
  const [devices, setDevices] = useState<DeviceRow[]>([]);
  const [fileName, setFileName] = useState<string | null>(null);
  const [detectedPdk, setDetectedPdk] = useState<string | null>(null);
  const [subckts, setSubckts] = useState<string[]>([]);
  const [reloadTick, setReloadTick] = useState(0);
  const [loaded, setLoaded] = useState(false);
  const [status, setStatus] = useState<"" | "saving" | "saved">("");
  const [err, setErr] = useState<unknown>(null);
  const [layout, setLayoutState] = useState<SchematicLayout>(emptyLayout);
  const seq = useRef(0);
  const dirty = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const layoutTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const layoutDirty = useRef<SchematicLayout | null>(null);
  const area = useRef<HTMLTextAreaElement>(null);
  const caret = useRef<{ s: number; e: number } | null>(null);
  const hist = useRef<{ past: Snap[]; future: Snap[]; typedAt: number }>({ past: [], future: [], typedAt: 0 });
  const [histVer, setHistVer] = useState(0);

  const apply = (s: NetlistState, replaceText: boolean) => {
    setDiags(s.diagnostics ?? []);
    setDevices(s.devices ?? []);
    setFileName(s.name ?? null);
    setDetectedPdk(s.detected_pdk ?? null);
    setSubckts(s.subckts ?? []);
    if (replaceText) setText(s.text);
  };

  // After a table edit replaces the text, put the caret back where it was.
  useLayoutEffect(() => {
    const el = area.current;
    if (el && caret.current && document.activeElement === el) {
      el.setSelectionRange(Math.min(caret.current.s, text.length), Math.min(caret.current.e, text.length));
    }
    caret.current = null;
  }, [text]);

  const save = useCallback(async (t: string) => {
    const mine = ++seq.current;
    setStatus("saving");
    try {
      const s = await api.putNetlist(design, t);
      if (mine !== seq.current) return; // a newer edit superseded this one
      dirty.current = false;
      if (getNetlistDraft(design) === t) clearNetlistDraft(design);
      apply(s, false);
      setErr(null);
      setStatus("saved");
      onChanged?.();
    } catch (e) { if (mine === seq.current) { setErr(e); setStatus(""); } }
  }, [design, onChanged]);
  // what the unmount flush saves: the latest text, not the one of the render that mounted the effect
  const textRef = useRef(text);
  textRef.current = text;
  const layoutRef = useRef(layout);
  layoutRef.current = layout;

  const saveLayout = useCallback(async (l: SchematicLayout) => {
    layoutDirty.current = null;
    try {
      await api.putDesignData(design, LAYOUT_KEY, l);
      setErr(null);
    } catch (e) { setErr(e); }
  }, [design]);
  const setLayout = useCallback((l: SchematicLayout) => {
    setLayoutState(l);
    layoutDirty.current = l;
    clearTimeout(layoutTimer.current);
    layoutTimer.current = setTimeout(() => void saveLayout(l), DEBOUNCE_MS);
  }, [saveLayout]);

  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    setLoaded(false);
    hist.current = { past: [], future: [], typedAt: 0 };
    setHistVer((v) => v + 1);
    api.netlist(design).then((s) => {
      if (!alive) return;
      apply(s, true);
      // An edit whose autosave never ran (the page remounted or reloaded inside the debounce, or the save failed)
      // is still in the draft: show it and save it, instead of the older text of the server.
      const pending = editable ? getNetlistDraft(design) : undefined;
      if (pending !== undefined && pending !== s.text) { setText(pending); dirty.current = true; timer.current = setTimeout(() => void save(pending), DEBOUNCE_MS); }
      setLoaded(true);
    }, (e) => { if (alive) { setErr(e); setLoaded(true); } });
    // the layout sidecar: none (null), or unreadable, means every symbol is auto-placed
    Promise.resolve().then(() => api.designData(design, LAYOUT_KEY)).then(
      (raw) => { if (alive) setLayoutState(normalizeLayout(raw)); },
      () => { if (alive) setLayoutState(emptyLayout()); },
    );
    return () => {
      alive = false;
      clearTimeout(timer.current);
      clearTimeout(layoutTimer.current);
      // unmounted with an edit still waiting for its autosave: save it now (the draft keeps it until that lands)
      if (dirty.current && editable) { dirty.current = false; void save(textRef.current); }
      if (layoutDirty.current) void saveLayout(layoutDirty.current);
    };
  }, [design, enabled, reloadTick, revision]); // eslint-disable-line react-hooks/exhaustive-deps

  /** Record the current state as an undo step (the next change starts a new one). */
  const pushHistory = () => {
    const h = hist.current;
    h.past.push({ text: textRef.current, layout: layoutRef.current });
    if (h.past.length > UNDO_DEPTH) h.past.shift();
    h.future = [];
    setHistVer((v) => v + 1);
  };
  const setTextSaving = (t: string) => {
    setText(t);
    textRef.current = t;
    dirty.current = true;
    saveNetlistDraft(design, t);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => void save(t), DEBOUNCE_MS);
  };

  const onText = (t: string) => {
    if (!editable) return;
    const now = Date.now();
    if (now - hist.current.typedAt > UNDO_TYPING_GAP_MS) pushHistory();
    hist.current.typedAt = now;
    setTextSaving(t);
  };

  const applyEdit = (ch: { text?: string; layout?: SchematicLayout }) => {
    if (ch.text === undefined && ch.layout === undefined) return;
    if (ch.text !== undefined && !editable) return;
    pushHistory();
    hist.current.typedAt = 0;
    if (ch.text !== undefined && ch.text !== textRef.current) setTextSaving(ch.text);
    if (ch.layout !== undefined) { setLayout(ch.layout); layoutRef.current = ch.layout; }
  };

  const restore = (snap: Snap) => {
    if (snap.text !== textRef.current && editable) setTextSaving(snap.text);
    if (snap.layout !== layoutRef.current) { setLayout(snap.layout); layoutRef.current = snap.layout; }
    hist.current.typedAt = 0;
    setHistVer((v) => v + 1);
  };
  const undo = () => {
    const h = hist.current;
    const snap = h.past.pop();
    if (!snap) return;
    h.future.push({ text: textRef.current, layout: layoutRef.current });
    restore(snap);
  };
  const redo = () => {
    const h = hist.current;
    const snap = h.future.pop();
    if (!snap) return;
    h.past.push({ text: textRef.current, layout: layoutRef.current });
    restore(snap);
  };

  const patch = async (dev: DeviceRow, changes: DevicePatch) => {
    if (!editable) return;
    try {
      if (dirty.current) { clearTimeout(timer.current); await save(text); }
      ++seq.current;
      const el = area.current;
      caret.current = el ? { s: el.selectionStart, e: el.selectionEnd } : null;
      const s = await api.patchDevice(design, dev.name, changes, dev.scope || undefined);
      pushHistory();
      hist.current.typedAt = 0;
      apply(s, true);
      textRef.current = s.text;
      setErr(null);
      setStatus("saved");
      onChanged?.();
    } catch (e) { setErr(e); }
  };

  void histVer;
  return {
    loaded, editable, text, fileName, reload: () => setReloadTick((t) => t + 1), diags, devices, scopes: scopeCount(devices), err, status, selected, setSelected, onText, patch, area,
    detectedPdk, subckts, layout, applyEdit, undo, redo, canUndo: hist.current.past.length > 0, canRedo: hist.current.future.length > 0,
  };
}

/** The SPICE text with line gutter, diagnostics and autosave. */
export function NetlistTextPanel({ model }: { model: NetlistModel }) {
  const { text, diags, status, err, area, editable } = model;
  const gutter = useRef<HTMLDivElement>(null);
  const lines = text.split("\n");
  const byLine = new Map<number, Diagnostic[]>();
  for (const d of diags) byLine.set(d.line, [...(byLine.get(d.line) ?? []), d]);
  if (!model.loaded) return <div className={ui["muted"]}>Loading netlist...</div>;
  return (
    <div className={css["textPanel"]}>
      <ErrorBox error={err} />
      <div className={css["bar"]}>
        <b>SPICE</b>
        {model.fileName && <span className={ui["mono"]} data-testid="netlist-file" title="netlist file name">{model.fileName}</span>}
        <span className={ui["muted"]}>
          {editable ? (status === "saving" ? "saving..." : status === "saved" ? "saved" : "autosaves while you type") : "read-only on this page; edit it on the Netlist stage"}
          {" - "}{diags.filter((d) => d.severity === "error").length} errors, {diags.filter((d) => d.severity === "warning").length} warnings
        </span>
      </div>
      <div className={css["editor"]}>
        <div className={css["gutter"]} ref={gutter} aria-hidden="true">
          {lines.map((_, i) => {
            const ds = byLine.get(i + 1);
            const sev = ds?.some((d) => d.severity === "error") ? "err" : ds ? "warn" : "";
            return (
              <div key={i} className={`${css["ln"]} ${sev === "err" ? css["lnErr"] : sev === "warn" ? css["lnWarn"] : ""}`} title={ds?.map((d) => d.message).join("\n")}>
                {sev === "err" ? <CircleX size={11} /> : sev === "warn" ? <AlertTriangle size={11} /> : null}{i + 1}
              </div>
            );
          })}
        </div>
        <textarea ref={area} className={css["area"]} value={text} spellCheck={false} wrap="off" aria-label="SPICE netlist" readOnly={!editable}
          onChange={(e) => model.onText(e.target.value)}
          onKeyDown={(e) => { if (editable) undoKey(e, model); }}
          onScroll={(e) => { if (gutter.current) gutter.current.scrollTop = e.currentTarget.scrollTop; }} />
      </div>
      {diags.length > 0 && (
        <ul className={css["diags"]} aria-label="diagnostics">
          {diags.map((d, i) => (
            <li key={i} className={d.severity === "error" ? css["dErr"] : css["dWarn"]}>
              <button className={css["jump"]} onClick={() => jumpTo(area.current, d.line, d.col)}>line {d.line}:{d.col}</button> {d.message}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** The device table; cells edit the netlist (when the stage edits it) and a click selects the device in the schematic. */
export function DevicesPanel({ model }: { model: NetlistModel }) {
  const { devices, scopes, selected, editable } = model;
  const isSel = (d: DeviceRow) => selected !== null && d.name.toLowerCase() === selected.name.toLowerCase() && (scopes <= 1 || d.scope.toLowerCase() === selected.scope.toLowerCase());
  useEffect(() => {
    if (!selected) return;
    const row = document.querySelector<HTMLElement>(`tr[data-selected="true"]`);
    row?.scrollIntoView?.({ block: "nearest" });
  }, [selected]);
  if (!model.loaded) return <div className={ui["muted"]}>Loading netlist...</div>;
  return (
    <div className={css["devices"]} data-testid="devices-panel">
      <ErrorBox error={model.err} />
      <h4 className={css["tbl"]}>Devices ({devices.length})</h4>
      {devices.length === 0 ? <div className={ui["muted"]}>No devices parsed yet.</div> : (
        <div className={css["tableWrap"]}>
          <table className={css["table"]} aria-label="devices">
            <thead>
              <tr><th>Name</th><th>Kind</th><th>Terminals</th><th>Model</th>{PARAM_COLS.map((c) => <th key={c}>{c.toUpperCase() === "VALUE" ? "Value" : c.toUpperCase()}</th>)}</tr>
            </thead>
            <tbody>
              {devices.map((d) => (
                <tr key={`${d.scope}/${d.name}`} data-selected={isSel(d) ? "true" : undefined} className={isSel(d) ? css["rowSel"] : ""}
                  onClick={() => model.setSelected({ name: d.name, scope: d.scope })}>
                  <td><Cell label={`name ${d.name}`} value={d.name} readOnly={!editable} onCommit={(v) => model.patch(d, { name: v })} /></td>
                  <td>{deviceKind(d)}{scopes > 1 && d.scope && <span className={ui["muted"]}> @{d.scope}</span>}</td>
                  <td><Cell label={`terminals ${d.name}`} value={d.terminals.join(" ")} readOnly={!editable} onCommit={(v) => model.patch(d, { terminals: v.split(/[\s,]+/).filter(Boolean) })} /></td>
                  <td><Cell label={`model ${d.name}`} value={d.model ?? ""} readOnly={!editable} onCommit={(v) => model.patch(d, { model: v })} /></td>
                  {PARAM_COLS.map((c) => {
                    const p = findParam(d.params, c);
                    return (
                      <td key={c}><Cell label={`${c} ${d.name}`} narrow readOnly={!editable} value={showParam(p?.[1])}
                        onCommit={(v) => model.patch(d, { params: { [p?.[0] ?? c]: v === "" ? null : v } })} /></td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/**
 * The schematic drawn from the (possibly unsaved) text; selecting a device selects its table row. On a stage that
 * edits the netlist the viewer offers its edit mode, whose edits go through the model like typed ones. `pdk` is the
 * design's process (the palette's models); the netlist's own models win when they identify one.
 */
export function SchematicPanel({ model, top, pdk }: { model: NetlistModel; top?: string | null; pdk?: string | null }) {
  if (!model.loaded) return <div className={ui["muted"]}>Loading netlist...</div>;
  const editor: SchematicEditor | undefined = model.editable ? {
    apply: model.applyEdit, undo: model.undo, redo: model.redo, canUndo: model.canUndo, canRedo: model.canRedo,
    pdk: model.detectedPdk ?? pdk ?? null,
  } : undefined;
  return (
    <div className={css["schem"]}>
      <SchematicViewer text={model.text} top={top} selected={model.selected?.name ?? null} layout={model.layout} editor={editor}
        onSelectDevice={(d: SpiceDevice) => model.setSelected({ name: d.name, scope: d.scope })} />
    </div>
  );
}

/** Below this width (px) the All view stacks its three views instead of putting the schematic beside the text and table. */
export const ALL_WIDE_PX = 720;

/** A splitter ratio kept in localStorage under `key`. */
function useStoredRatio(key: string, def: number): [number, (r: number) => void, (r: number) => void] {
  const [r, setR] = useState(() => loadRatio(key) ?? def);
  return [r, setR, (v) => saveRatio(key, v)];
}

/**
 * Netlist text, device table and schematic in one panel, behind internal splitters. Wide: the text over the table on the
 * left, the schematic on the right. Narrow: the schematic on top, the text over the table below. Editing works as in the
 * Netlist tab (the three views share one model). Every area is a grid track that shrinks with its splitter.
 */
export function AllPanel({ model, top, pdk }: { model: NetlistModel; top?: string | null; pdk?: string | null }) {
  const box = useRef<HTMLDivElement>(null);
  const group = useRef<HTMLDivElement>(null);
  const [wide, setWide] = useState(true);
  const [pWide, setPWide, savePWide] = useStoredRatio("aicdo.all.cols", 0.45);
  const [pNarrow, setPNarrow, savePNarrow] = useStoredRatio("aicdo.all.rows", 0.4);
  const [rows, setRows, saveRows] = useStoredRatio("aicdo.all.text", 0.6);
  useEffect(() => {
    const el = box.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const measure = () => setWide(el.clientWidth === 0 || el.clientWidth >= ALL_WIDE_PX);
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [model.loaded]);
  if (!model.loaded) return <div className={ui["muted"]}>Loading netlist...</div>;
  const p = wide ? pWide : pNarrow;
  const style = { "--p": p, "--r": rows } as React.CSSProperties;
  const textTable = (
    <div ref={group} className={css["allGroup"]} data-testid="all-group">
      <div className={css["allCell"]} data-testid="all-text"><NetlistTextPanel model={model} /></div>
      <Splitter container={group} orientation="horizontal" minPx={80} ratio={rows} defaultRatio={0.6} onChange={setRows} onCommit={saveRows} label="resize netlist and devices" />
      <div className={css["allCell"]} data-testid="all-devices"><DevicesPanel model={model} /></div>
    </div>
  );
  const schematic = <div className={css["allCell"]} data-testid="all-schematic"><SchematicPanel model={model} top={top} pdk={pdk} /></div>;
  return (
    <div ref={box} className={`${css["all"]} ${wide ? css["allWide"] : css["allNarrow"]}`} style={style} data-testid="all-panel" data-layout={wide ? "wide" : "narrow"}>
      {wide ? (
        <>
          {textTable}
          <Splitter container={box} ratio={pWide} minPx={160} defaultRatio={0.45} onChange={setPWide} onCommit={savePWide} label="resize text and schematic" />
          {schematic}
        </>
      ) : (
        <>
          {schematic}
          <Splitter container={box} orientation="horizontal" minPx={100} ratio={pNarrow} defaultRatio={0.4} onChange={setPNarrow} onCommit={savePNarrow} label="resize schematic and text" />
          {textTable}
        </>
      )}
    </div>
  );
}

function jumpTo(el: HTMLTextAreaElement | null, line: number, col: number) {
  if (!el) return;
  const lines = el.value.split("\n");
  let pos = 0;
  for (let i = 0; i < Math.min(line - 1, lines.length); i++) pos += lines[i]!.length + 1;
  pos += Math.max(0, col - 1);
  el.focus();
  el.setSelectionRange(pos, pos);
}

/** Text cell that commits on blur or Enter when changed; Escape reverts. */
function Cell({ value, onCommit, label, narrow, readOnly }: { value: string; onCommit: (v: string) => void; label: string; narrow?: boolean; readOnly?: boolean }) {
  const [v, setV] = useState(value);
  useEffect(() => setV(value), [value]);
  const commit = () => { if (v !== value) onCommit(v.trim()); };
  return (
    <input className={`${css["cell"]} ${narrow ? css["narrow"] : ""}`} aria-label={label} value={v} readOnly={readOnly}
      onChange={(e) => setV(e.target.value)} onBlur={commit}
      onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); if (e.key === "Escape") { setV(value); } }} />
  );
}
