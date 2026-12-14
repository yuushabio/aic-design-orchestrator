import { useDraftState } from "../store/drafts";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, Contrast, Crosshair, Focus, Tag, Magnet, Maximize, Ruler, ZoomIn, ZoomOut } from "lucide-react";
import { api } from "../store/settings";
import { fetchRenderView } from "../api/renders";
import { cacheGet, cachePut, dataSignature, viewKey } from "../lib/viewCache";
import { getViewerState, saveViewerState, type ViewerTab } from "../store/viewState";
import type { Design, LayoutRef } from "../api/types";
import { previewBlocker } from "../lib/stages";
import type { Background, GridSettings } from "../lib/grid";
import { formatStep, layoutGrid, layoutPalette, pointerWorld, readableOn, gridStepUm, type LayoutPalette } from "../lib/layoutGrid";
import { fromLinked, toLinked, type LayoutLink } from "../lib/layoutLink";
import { DIM_DEFAULT, DIM_MAX, clampDim, dimAlpha, type DimState } from "../lib/dim";
import { useMarkers } from "../lib/useMarkers";
import type { DrcRef } from "../lib/drcRules";
import { GridControls, useGridSettings } from "./GridControls";
import {
  allVisible, categoryBBox, decimationNote, fitViewport, formatMeasure, formatZoom, hitMarker, hitTest, intersects, layerKeyForName,
  lodClass, markerBoxDbu, measure, mergeVisibility, netColors, nextMaxShapes, panBy, polyBBox, scaleLimits, screenToWorld, setAllLayers,
  soloLayer, swatchStyle, toggleLayer, um, viewWorldRect, worldToScreen, zoomAt, zoomToBox,
  type LayerPattern, type LayerVisibility, type LayoutViewData, type MarkerHit, type MarkerSet, type Rect, type Size, type ViewLayer, type Viewport,
} from "../lib/layoutView";
import {
  LABEL_PX, describeLabel, hitLabel, labelCounts, labelMode, labelOfShape, loadLabelPrefs, pinLayers, placeLabels, saveLabelPrefs, selectLabels,
  type LabelPrefs, type LabelScope,
} from "../lib/layoutLabels";
import { LayoutPreview } from "./LayoutPreview";
import { previewLabel } from "../lib/stages";
import { usePanelFill } from "./PanelSize";
import { ErrorBox, ui } from "./ui";
import css from "./LayoutViewer.module.css";

export type ViewerSource =
  | { kind: "design"; design: string }
  | { kind: "artifact"; job: string; name: string }
  /** `preview`: the job's own preview layout (what the design showed) instead of its gallery. */
  | { kind: "render"; design: string; job: string; preview?: boolean };

const DEFAULT_MAX = 200_000;

// ---- canvas drawing -------------------------------------------------------------------------

const tiles = new Map<string, HTMLCanvasElement>();

function patternTile(kind: LayerPattern, color: string): HTMLCanvasElement {
  const key = `${kind}|${color}`;
  let t = tiles.get(key);
  if (t) return t;
  t = document.createElement("canvas");
  t.width = t.height = 8;
  const g = t.getContext("2d");
  if (g) {
    g.strokeStyle = color; g.fillStyle = color; g.lineWidth = 1;
    const diag = (rev: boolean) => {
      g.beginPath();
      for (const o of [-8, 0, 8]) { g.moveTo(rev ? 8 + o : o, 0); g.lineTo(rev ? o : 8 + o, 8); }
      g.stroke();
    };
    if (kind === "hatch-l") diag(true);
    else if (kind === "hatch-r") diag(false);
    else if (kind === "cross") { diag(true); diag(false); }
    else if (kind === "dots") { g.fillRect(1, 1, 2, 2); g.fillRect(5, 5, 2, 2); }
  }
  tiles.set(key, t);
  return t;
}

function rasterLayer(layer: ViewLayer, v: Viewport, size: Size, dpr: number, pal: LayoutPalette, bg: Background): HTMLCanvasElement {
  const cv = document.createElement("canvas");
  cv.width = Math.max(1, Math.ceil(size.w * dpr));
  cv.height = Math.max(1, Math.ceil(size.h * dpr));
  const g = cv.getContext("2d");
  if (!g) return cv;
  g.scale(dpr, dpr);
  const world = viewWorldRect(v, size);
  const fill = new Path2D(), stroke = new Path2D(), dots = new Path2D();
  const sc = v.scale;
  const b = layer.boxes;
  for (let i = 0; i + 3 < b.length; i += 4) {
    const x1 = b[i]!, y1 = b[i + 1]!, x2 = b[i + 2]!, y2 = b[i + 3]!;
    if (x2 < world[0] || x1 > world[2] || y2 < world[1] || y1 > world[3]) continue;
    const w = (x2 - x1) * sc, h = (y2 - y1) * sc;
    const cls = lodClass(w, h);
    if (cls === "skip") continue;
    const sx = (x1 - v.x0) * sc, sy = (v.y0 - y2) * sc;
    if (cls === "dot") { dots.rect(sx, sy, 1, 1); continue; }
    fill.rect(sx, sy, w, h);
    if (w >= 2 && h >= 2) stroke.rect(sx, sy, w, h);
  }
  for (const p of layer.polys) {
    const bb = polyBBox(p);
    if (!intersects(bb, world)) continue;
    const w = (bb[2] - bb[0]) * sc, h = (bb[3] - bb[1]) * sc;
    const cls = lodClass(w, h);
    if (cls === "skip") continue;
    if (cls === "dot") { dots.rect((bb[0] - v.x0) * sc, (v.y0 - bb[3]) * sc, 1, 1); continue; }
    const path = new Path2D();
    for (let i = 0; i + 1 < p.length; i += 2) {
      const sx = (p[i]! - v.x0) * sc, sy = (v.y0 - p[i + 1]!) * sc;
      if (i === 0) path.moveTo(sx, sy); else path.lineTo(sx, sy);
    }
    path.closePath();
    fill.addPath(path);
    if (w >= 2 && h >= 2) stroke.addPath(path);
  }
  const color = readableOn(layer.color, bg), frame = readableOn(layer.frame, bg);
  if (layer.pattern === "solid") {
    g.globalAlpha = pal.fillAlpha; g.fillStyle = color; g.fill(fill);
  } else if (layer.pattern !== "hollow") {
    const pat = g.createPattern(patternTile(layer.pattern, color), "repeat");
    if (pat) { g.globalAlpha = pal.patternAlpha; g.fillStyle = pat; g.fill(fill); }
  }
  g.globalAlpha = pal.strokeAlpha; g.strokeStyle = frame; g.lineWidth = pal.strokeWidth; g.stroke(stroke);
  g.fillStyle = frame; g.fill(dots);
  return cv;
}

type Cache = { data: LayoutViewData; view: Viewport; w: number; h: number; dpr: number; bg: Background; maps: Map<string, HTMLCanvasElement> };

/**
 * The rastered layers (the bitmaps) of the last two dumps shown, found again by dump when the viewer remounts, so a
 * stage that comes back with the same data, view and size blits its bitmaps instead of rasterising every layer again.
 */
const rasters = new WeakMap<LayoutViewData, Cache>();
const recentRasters: LayoutViewData[] = [];
function keepRaster(c: Cache): void {
  rasters.set(c.data, c);
  const i = recentRasters.indexOf(c.data);
  if (i >= 0) recentRasters.splice(i, 1);
  recentRasters.push(c.data);
  while (recentRasters.length > 2) rasters.delete(recentRasters.shift()!);
}

type Scene = {
  data: LayoutViewData | null; vis: LayerVisibility; view: Viewport; size: Size; markers: MarkerSet | null; hiddenCats: Set<string>;
  selected: MarkerHit | null; showNets: boolean; selNet: string | null; ruler: { a: [number, number]; b: [number, number] } | null;
  grid: GridSettings; dim: number; labels: LabelPrefs;
};

function sameView(a: Viewport, b: Viewport): boolean {
  return a.scale === b.scale && a.x0 === b.x0 && a.y0 === b.y0;
}

const DEFAULT_LABELS: LabelPrefs = { show: false, scope: "top", pins: false };

function drawMarkers(g: CanvasRenderingContext2D, s: Scene) {
  const { data, markers, view, size } = s;
  const pal = layoutPalette(s.grid.background);
  if (!data || !markers) return;
  const world = viewWorldRect(view, size);
  const px = (x: number, y: number): [number, number] => worldToScreen(view, x / data.dbu, y / data.dbu);
  const draw = (item: MarkerSet["categories"][number]["items"][number], hot: boolean) => {
    const bb = markerBoxDbu(item.bbox, data.dbu);
    if (!intersects(bb, world)) return;
    g.lineJoin = "round"; g.lineCap = "round";
    g.strokeStyle = hot ? pal.hot : pal.marker;
    g.fillStyle = hot ? pal.hotFill : pal.markerFill;
    g.lineWidth = hot ? 3 : 2;
    for (const sh of item.shapes) {
      g.beginPath();
      sh.points.forEach((p, i) => { const [x, y] = px(p[0]!, p[1]!); if (i === 0) g.moveTo(x, y); else g.lineTo(x, y); });
      if (sh.kind === "polygon" || sh.kind === "box") { g.closePath(); g.fill(); }
      g.stroke();
    }
    const [cx, cy] = px((item.bbox[0] + item.bbox[2]) / 2, (item.bbox[1] + item.bbox[3]) / 2);
    if ((bb[2] - bb[0]) * view.scale < 12 && (bb[3] - bb[1]) * view.scale < 12) {
      g.beginPath(); g.arc(cx, cy, 10, 0, Math.PI * 2); g.lineWidth = hot ? 3 : 1.5; g.stroke();
    }
  };
  for (const cat of markers.categories) {
    if (s.hiddenCats.has(cat.name)) continue;
    cat.items.forEach((it, i) => { if (!(s.selected?.category === cat.name && s.selected.index === i)) draw(it, false); });
  }
  const sel = s.selected && markers.categories.find((c) => c.name === s.selected?.category)?.items[s.selected.index];
  if (sel) draw(sel, true);
}

function drawNets(g: CanvasRenderingContext2D, s: Scene) {
  const { data, view, vis } = s;
  const nets = data?.nets;
  if (!data || !nets) return;
  const bgName = s.grid.background;
  const pal = layoutPalette(bgName);
  const colors = netColors(nets);
  const fallback = bgName === "white" ? "#222" : "#fff";
  g.lineCap = "butt"; g.lineJoin = "miter";
  for (const w of nets.wires) {
    const key = layerKeyForName(data.layers, w.layer);
    if (key && vis[key] === false) continue;
    g.globalAlpha = s.selNet && s.selNet !== w.net ? 0.2 : 0.9;
    g.strokeStyle = readableOn(colors.get(w.net) ?? fallback, bgName);
    g.lineWidth = Math.max(2, w.width * view.scale);
    g.beginPath();
    for (let i = 0; i + 1 < w.points.length; i += 2) {
      const [x, y] = worldToScreen(view, w.points[i]!, w.points[i + 1]!);
      if (i === 0) g.moveTo(x, y); else g.lineTo(x, y);
    }
    g.stroke();
  }
  for (const v of nets.vias) {
    g.globalAlpha = s.selNet && s.selNet !== v.net ? 0.2 : 1;
    g.fillStyle = readableOn(colors.get(v.net) ?? fallback, bgName);
    const [x, y] = worldToScreen(view, v.x, v.y);
    g.fillRect(x - 3, y - 3, 6, 6);
    g.strokeStyle = pal.viaEdge; g.lineWidth = 1; g.strokeRect(x - 3, y - 3, 6, 6);
  }
  g.globalAlpha = 1;
}

function drawPins(g: CanvasRenderingContext2D, s: Scene) {
  const { data, view, size, vis } = s;
  if (!data || !s.labels.pins) return;
  const world = viewWorldRect(view, size);
  const pal = layoutPalette(s.grid.background);
  g.strokeStyle = pal.hot; g.lineWidth = 1.5;
  let n = 0;
  for (const l of pinLayers(data.layers, vis)) {
    const b = l.boxes;
    for (let i = 0; i + 3 < b.length && n < 5000; i += 4) {
      if (b[i + 2]! < world[0] || b[i]! > world[2] || b[i + 3]! < world[1] || b[i + 1]! > world[3]) continue;
      const [x1, y1] = worldToScreen(view, b[i]!, b[i + 3]!);
      const [x2, y2] = worldToScreen(view, b[i + 2]!, b[i + 1]!);
      g.strokeRect(x1 - 1, y1 - 1, x2 - x1 + 2, y2 - y1 + 2);
      n++;
    }
  }
}

/** Labels at a constant pixel size in their layer's colour with a contrasting halo; declutter drops overlapping ones. */
function drawLabels(g: CanvasRenderingContext2D, s: Scene) {
  const { data, view, size, vis } = s;
  if (!data || data.labels.length === 0 || !s.labels.show) return;
  const pal = layoutPalette(s.grid.background);
  g.font = `${LABEL_PX}px ui-monospace, Menlo, Consolas, monospace`;
  g.textBaseline = "middle";
  const colors = new Map(data.layers.map((l) => [`${l.layer}/${l.datatype}`, readableOn(l.frame || l.color, s.grid.background)]));
  const { placed } = placeLabels(selectLabels(data.labels, labelMode(s.labels), vis), view, size, (t) => g.measureText(t).width);
  g.lineJoin = "round";
  for (const p of placed) {
    const lb = p.label;
    const col = colors.get(`${lb.layer}/${lb.datatype}`) ?? pal.text;
    g.lineWidth = 3; g.strokeStyle = pal.textHalo; g.strokeText(lb.text, p.sx + 3, p.sy);
    g.fillStyle = col; g.fillText(lb.text, p.sx + 3, p.sy);
    g.fillRect(p.sx - 1, p.sy - 1, 3, 3);
  }
}

function drawRuler(g: CanvasRenderingContext2D, s: Scene) {
  if (!s.ruler || !s.data) return;
  const pal = layoutPalette(s.grid.background);
  const [ax, ay] = worldToScreen(s.view, ...s.ruler.a);
  const [bx, by] = worldToScreen(s.view, ...s.ruler.b);
  g.strokeStyle = pal.ruler; g.fillStyle = pal.ruler; g.lineWidth = 1.5;
  g.beginPath(); g.moveTo(ax, ay); g.lineTo(bx, by); g.stroke();
  for (const [x, y] of [[ax, ay], [bx, by]] as const) { g.beginPath(); g.arc(x, y, 3.5, 0, Math.PI * 2); g.fill(); }
  const text = formatMeasure(measure(s.ruler.a, s.ruler.b, s.data.dbu));
  g.font = "12px ui-monospace, Menlo, Consolas, monospace";
  const tw = g.measureText(text).width;
  const tx = Math.min(Math.max((ax + bx) / 2 - tw / 2, 4), Math.max(s.size.w - tw - 12, 4));
  const ty = Math.min(Math.max((ay + by) / 2 - 14, 14), s.size.h - 8);
  g.fillStyle = pal.rulerBg; g.fillRect(tx - 4, ty - 10, tw + 8, 20);
  g.fillStyle = pal.ruler; g.textBaseline = "middle"; g.fillText(text, tx, ty);
}

/** Grid under the shapes: spacing adapts to zoom in um (the minor step is returned for the status line). */
function drawGrid(g: CanvasRenderingContext2D, s: Scene) {
  const { data, view, size, grid } = s;
  if (!data || grid.type === "none") return;
  const pal = layoutPalette(grid.background);
  const lg = layoutGrid(view, size, data.dbu);
  const minor = pal.gridMinor, major = pal.gridMajor;
  const col = (m: boolean) => (m && grid.major ? major : minor);
  if (grid.type === "lines") {
    for (const l of lg.x) { g.strokeStyle = col(l.major); g.lineWidth = 1; g.beginPath(); g.moveTo(Math.round(l.pos) + 0.5, 0); g.lineTo(Math.round(l.pos) + 0.5, size.h); g.stroke(); }
    for (const l of lg.y) { g.strokeStyle = col(l.major); g.lineWidth = 1; g.beginPath(); g.moveTo(0, Math.round(l.pos) + 0.5); g.lineTo(size.w, Math.round(l.pos) + 0.5); g.stroke(); }
    return;
  }
  for (const a of lg.x) {
    for (const b of lg.y) {
      const m = a.major && b.major;
      g.fillStyle = col(m); g.strokeStyle = col(m);
      if (grid.type === "dots") { const r = m && grid.major ? 1.6 : 1.1; g.beginPath(); g.arc(a.pos, b.pos, r, 0, Math.PI * 2); g.fill(); }
      else { const r = m && grid.major ? 4 : 2.5; g.lineWidth = 1; g.beginPath(); g.moveTo(a.pos - r, b.pos); g.lineTo(a.pos + r, b.pos); g.moveTo(a.pos, b.pos - r); g.lineTo(a.pos, b.pos + r); g.stroke(); }
    }
  }
}

// ---- component --------------------------------------------------------------------------------

type PanelTab = ViewerTab;

export type LayoutViewerProps = {
  source: ViewerSource;
  drcJob?: string | null;
  /** The DRC job is clean: say so on the canvas (a clean run draws no markers, so it would be invisible). */
  drcClean?: boolean;
  version?: string;
  /** Shares zoom/pan (in um) and layer toggles with another viewer (compare mode). */
  link?: LayoutLink;
  /** Compare mode: no side panel; the layer list lives outside. */
  compact?: boolean;
  /** Called with each loaded dump (the compare view builds one shared layer list from them). */
  onData?: (d: LayoutViewData | null) => void;
  /** Key of the persisted grid settings (default "layout"). */
  gridKey?: string;
  /** Compact mode: canvas height in px (default 420). */
  height?: number;
  /** Keep this viewer's state (pan/zoom, cell, layers) under the key, so a remount (flow rail cycle) restores it. */
  stateKey?: string;
  /** DRC markers read by the page (the DRC results panel shares them); undefined: the viewer reads them itself. */
  markers?: MarkerSet | null;
  /** A violation the page asks the viewer to zoom to and highlight (`seq` makes a repeated pick count). */
  focus?: (DrcRef & { seq: number }) | null;
  /** A violation picked on the canvas or in the viewer's own list. */
  onMarkerSelect?: (ref: DrcRef | null) => void;
};

/** Source key of the viewer state and the data cache. */
const sourceKey = (source: ViewerSource): string =>
  source.kind === "design" ? `d:${source.design}` : source.kind === "render" ? `r:${source.design}/${source.job}${source.preview ? "#preview" : ""}` : `j:${source.job}/${source.name}`;

export function LayoutViewer({ source, drcJob, drcClean, version, link, compact, onData, gridKey = "layout", height, stateKey, markers: markersProp, focus, onMarkerSelect }: LayoutViewerProps) {
  const fill = usePanelFill() && !compact;
  const srcKey = sourceKey(source);
  // the design's layout changes in place (its version says when); a render or an artifact is a finished job's own copy
  const dv = source.kind === "design" ? version ?? "" : "";
  const saved = useRef(stateKey ? getViewerState(stateKey, srcKey, dv) : null).current;
  const firstCell = saved?.cell ?? null, firstMax = saved?.maxShapes ?? DEFAULT_MAX;
  const firstData = useRef(cacheGet(viewKey(srcKey, firstCell, firstMax, dv))).current;
  const [grid, setGrid] = useGridSettings(gridKey);
  const [snapRuler, setSnapRuler] = useState(false);
  const [labelPrefs, setLabelPrefsState] = useState<LabelPrefs>(loadLabelPrefs);
  const setLabelPrefs = useCallback((p: LabelPrefs) => { setLabelPrefsState(p); saveLabelPrefs(p); }, []);
  const [data, setData] = useState<LayoutViewData | null>(firstData);
  const [loading, setLoading] = useState(firstData === null);
  const [err, setErr] = useState<unknown>(null);
  const [cell, setCell] = useState<string | null>(firstCell);
  const [maxShapes, setMaxShapes] = useState(firstMax);
  const [ownVis, setOwnVis] = useState<LayerVisibility>(saved?.vis ?? {});
  const vis = link ? link.vis : ownVis;
  const setVis = useCallback((v: LayerVisibility | ((p: LayerVisibility) => LayerVisibility)) => {
    const f = typeof v === "function" ? v : () => v;
    if (link) link.setVis(f); else setOwnVis(f);
  }, [link]);
  const [view, setViewState] = useState<Viewport>(saved?.view ?? { x0: 0, y0: 0, scale: 1 });
  const [size, setSize] = useState<Size>({ w: 0, h: 0 });
  const [rulerOn, setRulerOn] = useState(false);
  const [ruler, setRuler] = useState<Scene["ruler"]>(null);
  const [hover, setHover] = useState<{ x: number; y: number; layer: string | null; label?: string | null } | null>(null);
  const ownMarkers = useMarkers(markersProp === undefined && source.kind === "design" ? source.design : null, markersProp === undefined ? drcJob ?? null : null);
  const markers = markersProp !== undefined ? markersProp : ownMarkers.markers;
  const markerNote = markersProp !== undefined ? null : ownMarkers.note;
  const [hiddenCats, setHiddenCats] = useState<Set<string>>(new Set());
  const [selected, setSelected] = useState<MarkerHit | null>(null);
  const [openCat, setOpenCat] = useState<string | null>(null);
  const [showNets, setShowNets] = useState(saved?.showNets ?? false);
  const [selNet, setSelNet] = useState<string | null>(null);
  const [tab, setTab] = useState<PanelTab>(saved?.tab ?? "layers");
  const [dim, setDim] = useState<DimState>(saved?.dim ?? { on: false, level: DIM_DEFAULT });

  const wrapRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const viewRef = useRef(view);
  const cacheRef = useRef<Cache | null>(null);
  const rafRef = useRef(0);
  const dragRef = useRef<{ x: number; y: number; moved: number } | null>(null);
  const wheelTimer = useRef(0);
  const settling = useRef(false);
  const fitted = useRef<string>(saved?.fitKey ?? "");
  const hoverPos = useRef<{ sx: number; sy: number } | null>(null);
  const hoverRaf = useRef(0);

  const dbuRef = useRef(firstData?.dbu ?? 0.001);
  const linkRef = useRef(link);
  linkRef.current = link;
  const setView = useCallback((v: Viewport) => {
    viewRef.current = v; setViewState(v);
    const l = linkRef.current;
    if (l) l.setView(toLinked(v, dbuRef.current, l.id));
  }, []);

  // follow the other viewer of a link (zoom and pan are shared in um)
  const linked = link?.view ?? null;
  useEffect(() => {
    if (!linked || linked.from === link?.id) return;
    const v = fromLinked(linked, dbuRef.current);
    viewRef.current = v; setViewState(v);
  }, [linked, link?.id]);

  // load the layout dump: from the data cache when this source was seen (a render is immutable, so that is final; the
  // design's own layout is refreshed in the background and swapped in only if it changed)
  useEffect(() => {
    const key = viewKey(srcKey, cell, maxShapes, dv);
    const hit = cacheGet(key);
    let alive = true;
    const apply = (d: LayoutViewData) => {
      dbuRef.current = d.dbu;
      setData(d);
      setVis((prev) => mergeVisibility(prev, d.layers));
    };
    if (hit) { apply(hit); setErr(null); setLoading(false); if (source.kind !== "design") return; } else { setLoading(true); setErr(null); }
    Promise.resolve()
      .then(() => (source.kind === "design" ? api.layoutView(source.design, cell, maxShapes)
        : source.kind === "render" ? (source.preview ? fetchRenderView(source.design, source.job, cell, maxShapes, true) : fetchRenderView(source.design, source.job, cell, maxShapes))
        : api.artifactView(source.job, source.name, cell, maxShapes)))
      .then((d) => {
        if (!alive) return;
        cachePut(key, d);
        if (hit && dataSignature(hit) === dataSignature(d)) return;
        apply(d);
      })
      .catch((e) => { if (alive && !hit) setErr(e); })
      .finally(() => { if (alive && !hit) setLoading(false); });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [srcKey, cell, maxShapes, dv]);

  // a new layout version (a finished run) starts from its own top cell; a remount with the same source keeps the restored one
  const resetKey = useRef(`${srcKey}|${dv}`);
  useEffect(() => {
    const k = `${srcKey}|${dv}`;
    if (resetKey.current === k) return;
    resetKey.current = k;
    setCell(null); setMaxShapes(DEFAULT_MAX); setSelected(null); setRuler(null);
  }, [srcKey, dv]);
  useEffect(() => { onData?.(data); }, [data, onData]);

  // new markers (another job, or the report arrived): start from a clean selection, show the DRC tab when there are violations
  useEffect(() => {
    setSelected(null); setHiddenCats(new Set());
    if (markers && markers.categories.length) setTab("drc");
  }, [markers]);

  // the page asked for a violation: select it, open its rule, zoom to it
  useEffect(() => {
    if (!focus || !markers || !data) return;
    const it = markers.categories.find((c) => c.name === focus.category)?.items[focus.index];
    if (!it) return;
    setSelected({ category: focus.category, index: focus.index });
    setOpenCat(focus.category);
    setTab("drc");
    setView(zoomToBox(markerBoxDbu(it.bbox, data.dbu), size, 0.5 / data.dbu));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focus?.seq]);

  // remember the view for the next mount (the flow rail remounts the stage page)
  useEffect(() => {
    if (stateKey) saveViewerState(stateKey, srcKey, dv, { view, cell, maxShapes, vis: ownVis, tab, showNets, dim, fitKey: fitted.current });
  }, [stateKey, srcKey, dv, view, cell, maxShapes, ownVis, tab, showNets, dim, data]);

  // canvas size
  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const measureEl = () => setSize((s) => (s.w === el.clientWidth && s.h === el.clientHeight ? s : { w: el.clientWidth, h: el.clientHeight }));
    measureEl();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measureEl);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // fit when a new dump arrives
  useEffect(() => {
    const key = data ? `${srcKey}|${data.cell}|${data.bbox.join(",")}` : "";
    if (!data || size.w === 0 || fitted.current === key) return;
    fitted.current = key;
    if (linkRef.current?.independentFit) { const v = fitViewport(data.bbox, size); viewRef.current = v; setViewState(v); return; }
    // a linked viewer keeps the shared view so both layouts stay comparable
    if (linkRef.current?.view) { const v = fromLinked(linkRef.current.view, data.dbu); viewRef.current = v; setViewState(v); return; }
    setView(fitViewport(data.bbox, size));
  }, [data, size, srcKey, setView]);

  const limits = useMemo(() => (data ? scaleLimits(data.bbox, size) : undefined), [data, size]);
  const fit = useCallback(() => { if (data) setView(fitViewport(data.bbox, size)); }, [data, size, setView]);
  const zoomBy = useCallback((f: number) => setView(zoomAt(viewRef.current, size.w / 2, size.h / 2, f, limits)), [size, limits, setView]);
  const zoomToUm = useCallback((box: Rect) => {
    if (!data) return;
    setView(zoomToBox(markerBoxDbu(box, data.dbu), size, 0.5 / data.dbu));
  }, [data, size, setView]);

  // painting
  const scene = useRef<Scene>({ data, vis, view, size, markers, hiddenCats, selected, showNets, selNet, ruler, grid, dim: 0, labels: DEFAULT_LABELS });
  scene.current = { data, vis, view, size, markers, hiddenCats, selected, showNets, selNet, ruler, grid, dim: dimAlpha(dim), labels: labelPrefs };

  const paint = useCallback(() => {
    rafRef.current = 0;
    const s = scene.current;
    const cv = canvasRef.current;
    const g = cv?.getContext("2d");
    if (!cv || !g || !s.data || s.size.w === 0) return;
    const dpr = window.devicePixelRatio || 1;
    const pw = Math.round(s.size.w * dpr), ph = Math.round(s.size.h * dpr);
    if (cv.width !== pw || cv.height !== ph) { cv.width = pw; cv.height = ph; }
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    const pal = layoutPalette(s.grid.background);
    g.fillStyle = pal.bg; g.fillRect(0, 0, s.size.w, s.size.h);
    drawGrid(g, s);
    let c = cacheRef.current ?? rasters.get(s.data) ?? null;
    const stale = dragRef.current !== null || settling.current;
    if (!c || c.data !== s.data || c.w !== s.size.w || c.h !== s.size.h || c.dpr !== dpr || c.bg !== s.grid.background || (!stale && !sameView(c.view, s.view))) {
      c = { data: s.data, view: s.view, w: s.size.w, h: s.size.h, dpr, bg: s.grid.background, maps: new Map() };
    }
    cacheRef.current = c;
    keepRaster(c);
    const k = s.view.scale / c.view.scale;
    const ox = (c.view.x0 - s.view.x0) * s.view.scale, oy = (s.view.y0 - c.view.y0) * s.view.scale;
    for (let i = s.data.layers.length - 1; i >= 0; i--) {
      const layer = s.data.layers[i]!;
      if (s.vis[layer.key] === false) continue;
      let img = c.maps.get(layer.key);
      if (!img) { img = rasterLayer(layer, c.view, s.size, dpr, pal, c.bg); c.maps.set(layer.key, img); }
      g.drawImage(img, ox, oy, s.size.w * k, s.size.h * k);
    }
    drawPins(g, s);
    drawLabels(g, s);
    if (s.dim > 0) { g.globalAlpha = s.dim; g.fillStyle = pal.bg; g.fillRect(0, 0, s.size.w, s.size.h); g.globalAlpha = 1; }
    if (s.showNets) drawNets(g, s);
    drawMarkers(g, s);
    drawRuler(g, s);
  }, []);

  const requestDraw = useCallback(() => { if (!rafRef.current) rafRef.current = requestAnimationFrame(paint); }, [paint]);
  useEffect(() => { requestDraw(); }, [data, vis, view, size, markers, hiddenCats, selected, showNets, selNet, ruler, grid, dim, labelPrefs, requestDraw]);
  useEffect(() => () => { cancelAnimationFrame(rafRef.current); cancelAnimationFrame(hoverRaf.current); clearTimeout(wheelTimer.current); }, []);

  // wheel zoom needs a non-passive listener
  useEffect(() => {
    const cv = canvasRef.current;
    if (!cv) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = cv.getBoundingClientRect();
      const f = Math.exp(-e.deltaY * (e.deltaMode === 1 ? 0.05 : 0.0016));
      setView(zoomAt(viewRef.current, e.clientX - r.left, e.clientY - r.top, f, limits));
      settling.current = true;
      clearTimeout(wheelTimer.current);
      wheelTimer.current = window.setTimeout(() => { settling.current = false; requestDraw(); }, 140);
    };
    cv.addEventListener("wheel", onWheel, { passive: false });
    return () => cv.removeEventListener("wheel", onWheel);
  }, [limits, requestDraw, setView]);

  const local = (e: { clientX: number; clientY: number }): [number, number] => {
    const r = canvasRef.current!.getBoundingClientRect();
    return [e.clientX - r.left, e.clientY - r.top];
  };

  const onPointerDown = (e: React.PointerEvent) => {
    if (e.button !== 0 || !data) return;
    wrapRef.current?.focus();
    canvasRef.current?.setPointerCapture(e.pointerId);
    const [sx, sy] = local(e);
    dragRef.current = { x: sx, y: sy, moved: 0 };
    if (rulerOn) {
      const w = pointerWorld(viewRef.current, sx, sy, data.dbu, snapRuler);
      setRuler({ a: w, b: w });
    }
  };

  const updateHover = () => {
    hoverRaf.current = 0;
    const p = hoverPos.current;
    if (!p || !data) return;
    const [x, y] = screenToWorld(viewRef.current, p.sx, p.sy);
    const hit = hitTest(data.layers, vis, x, y, 2 / viewRef.current.scale);
    const names = new Map(data.layers.map((l) => [`${l.layer}/${l.datatype}`, l.name]));
    // a label under the pointer wins; else a pin shape reports the label that names it
    const lb = hitLabel(data.labels, labelMode(labelPrefs), vis, x, y, 8 / viewRef.current.scale)
      ?? (hit && hit.layer.pin ? labelOfShape(data.labels, hit) : null);
    setHover({
      x: x * data.dbu, y: y * data.dbu, layer: hit ? `${hit.layer.name} (${hit.layer.key})` : null,
      label: lb ? describeLabel(lb, names.get(`${lb.layer}/${lb.datatype}`)) : null,
    });
  };

  const onPointerMove = (e: React.PointerEvent) => {
    if (!data) return;
    const [sx, sy] = local(e);
    const d = dragRef.current;
    if (d) {
      d.moved += Math.abs(sx - d.x) + Math.abs(sy - d.y);
      if (rulerOn) {
        const w = pointerWorld(viewRef.current, sx, sy, data.dbu, snapRuler);
        setRuler((r) => (r ? { a: r.a, b: w } : r));
      } else {
        setView(panBy(viewRef.current, sx - d.x, sy - d.y));
      }
      d.x = sx; d.y = sy;
    }
    hoverPos.current = { sx, sy };
    if (!hoverRaf.current) hoverRaf.current = requestAnimationFrame(updateHover);
  };

  const onPointerUp = (e: React.PointerEvent) => {
    const d = dragRef.current;
    dragRef.current = null;
    if (!d || !data) return;
    if (!rulerOn && d.moved < 4 && markers) {
      const [sx, sy] = local(e);
      const [wx, wy] = screenToWorld(viewRef.current, sx, sy);
      const hit = hitMarker(markers, hiddenCats, wx * data.dbu, wy * data.dbu, 8 / viewRef.current.scale * data.dbu);
      setSelected(hit);
      onMarkerSelect?.(hit);
      if (hit) { setOpenCat(hit.category); setTab("drc"); }
    }
    requestDraw();
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "f") fit();
    else if (e.key === "+" || e.key === "=") zoomBy(1.5);
    else if (e.key === "-" || e.key === "_") zoomBy(1 / 1.5);
    else if (e.key === "r") setRulerOn((v) => !v);
    else if (e.key === "s") setSnapRuler((v) => !v);
    else if (e.key === "Escape") { setRuler(null); setRulerOn(false); setSelected(null); setSelNet(null); }
    else return;
    e.preventDefault();
  };

  const layers = data?.layers ?? [];
  const perLayerLabels = useMemo(() => labelCounts(data?.labels ?? [], labelPrefs.scope), [data, labelPrefs.scope]);
  const totalLabels = useMemo(() => [...perLayerLabels.values()].reduce((a, b) => a + b, 0), [perLayerLabels]);
  const pinShapes = layers.filter((l) => l.pin === true).reduce((a, l) => a + l.count, 0);
  const note = data ? decimationNote(data) : null;
  const more = data ? nextMaxShapes(data, maxShapes) : null;
  const nets = data?.nets ?? null;
  const colors = useMemo(() => netColors(nets), [nets]);
  const drcTotal = markers?.categories.reduce((n, c) => n + c.count, 0) ?? 0;
  // a clean DRC run has no markers to draw: the canvas says so (the stage knows the verdict; a marker file with no category says the same)
  const cleanDrc = Boolean(drcJob) && drcTotal === 0 && (drcClean === true || (markers !== null && markers.categories.length === 0));
  const tabs: { id: PanelTab; label: string }[] = [{ id: "layers", label: `Layers (${layers.length})` }];
  if (markers) tabs.push({ id: "drc", label: `DRC (${drcTotal})` });
  if (nets) tabs.push({ id: "nets", label: `Nets (${colors.size})` });
  const activeTab = tabs.some((t) => t.id === tab) ? tab : "layers";
  const measured = ruler && data ? formatMeasure(measure(ruler.a, ruler.b, data.dbu)) : null;
  const gridStep = data ? formatStep(gridStepUm(view, data.dbu).stepUm) : null;

  return (
    <div className={`${css["viewer"]} ${fill ? css["fill"] : ""}`} data-testid="layout-viewer">
      <div className={css["toolbar"]}>
        <select aria-label="cell" value={data?.cell ?? ""} disabled={!data} onChange={(e) => setCell(e.target.value)}>
          {(data?.cells ?? []).map((c) => <option key={c.name} value={c.name}>{c.name}{data?.tops.includes(c.name) ? " (top)" : ""}</option>)}
        </select>
        <button onClick={fit} disabled={!data} title="Fit (f)" aria-label="fit"><Maximize size={14} /> Fit</button>
        <button onClick={() => zoomBy(1.5)} disabled={!data} title="Zoom in (+)" aria-label="zoom in"><ZoomIn size={14} /></button>
        <button onClick={() => zoomBy(1 / 1.5)} disabled={!data} title="Zoom out (-)" aria-label="zoom out"><ZoomOut size={14} /></button>
        <button onClick={() => setRulerOn((v) => !v)} className={rulerOn ? css["on"] : ""} aria-pressed={rulerOn} disabled={!data} title="Ruler (r): drag to measure; Esc clears">
          <Ruler size={14} /> Ruler
        </button>
        <button onClick={() => setSnapRuler((v) => !v)} className={snapRuler ? css["on"] : ""} aria-pressed={snapRuler} disabled={!data} title="Snap the ruler to the grid (s)" aria-label="snap ruler to grid">
          <Magnet size={14} /> Snap
        </button>
        <button onClick={() => setDim((d) => ({ ...d, on: !d.on }))} className={dim.on ? css["on"] : ""} aria-pressed={dim.on} disabled={!data} title="Dim the layout so markers, selection and net highlights stand out" aria-label="dim layout">
          <Contrast size={14} /> Dim
        </button>
        {dim.on && (
          <input type="range" className={css["dimSlider"]} aria-label="dim level" min={0} max={Math.round(DIM_MAX * 100)} step={5} value={Math.round(dim.level * 100)}
            title={`Dim ${Math.round(dim.level * 100)}%`} onChange={(e) => setDim((d) => ({ ...d, level: clampDim(Number(e.target.value) / 100) }))} />
        )}
        <GridControls value={grid} onChange={setGrid} />
        <span className={css["grow"]} />
        {data && <span className={ui["muted"]}>{formatZoom(view, data.dbu)}</span>}
      </div>
      <ErrorBox error={err} />
      {note && (
        <div className={css["notice"]} role="status">
          <AlertTriangle size={14} /> {note}
          {more && <button onClick={() => setMaxShapes(more)} disabled={loading}>Load up to {more.toLocaleString("en-US")}</button>}
        </div>
      )}
      <div className={`${css["body"]} ${compact ? css["compact"] : ""} ${fill ? css["bodyFill"] : ""}`} style={compact && height ? { height } : undefined}>
        <div
          ref={wrapRef} className={css["stage"]} data-bg={grid.background} style={{ background: layoutPalette(grid.background).bg }} tabIndex={0} onKeyDown={onKeyDown} onPointerEnter={() => wrapRef.current?.focus({ preventScroll: true })}
          aria-label="layout canvas"
        >
          <canvas
            ref={canvasRef} className={css["canvas"]} style={{ cursor: rulerOn ? "crosshair" : dragRef.current ? "grabbing" : "grab" }}
            onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerUp}
            onPointerLeave={() => { hoverPos.current = null; setHover(null); }}
          />
          {loading && <div className={css["overlay"]}>Loading layout...</div>}
          {!loading && !data && !err && <div className={css["overlay"]}>No layout data.</div>}
          {!loading && data && cleanDrc && <div className={css["cleanTag"]} role="status" data-testid="drc-clean"><CheckCircle2 size={14} /> DRC clean — no markers</div>}
        </div>
        {!compact && <div className={css["side"]}>
          <div className={css["tabs"]} role="tablist">
            {tabs.map((t) => (
              <button key={t.id} role="tab" aria-selected={activeTab === t.id} className={activeTab === t.id ? css["on"] : ""} onClick={() => setTab(t.id)}>{t.label}</button>
            ))}
          </div>
          {activeTab === "layers" && (
            <div className={css["list"]}>
              <div className={css["listHead"]}>
                <button onClick={() => setVis(allVisible(layers))}>All</button>
                <button onClick={() => setVis(setAllLayers(layers, false))}>None</button>
                <span className={ui["muted"]} title="Alt-click a layer to show only it">alt-click: solo</span>
              </div>
              {data && (
                <>
                  <div className={css["row"]} data-testid="legend-labels" title="Port, pin and terminal labels; each layer's labels also follow that layer's checkbox">
                    <input type="checkbox" checked={labelPrefs.show} aria-label="show labels" onChange={() => setLabelPrefs({ ...labelPrefs, show: !labelPrefs.show })} />
                    <Tag size={14} className={css["legendIcon"]} />
                    <span className={css["name"]}>Labels</span>
                    <select aria-label="label scope" className={css["scope"]} value={labelPrefs.scope} disabled={!labelPrefs.show}
                      title="Top-level: labels of the shown cell. All: also those inside sub-cells"
                      onChange={(e) => setLabelPrefs({ ...labelPrefs, scope: e.target.value as LabelScope })}>
                      <option value="top">top-level</option>
                      <option value="all">all</option>
                    </select>
                    <span className={css["count"]} aria-label="label count">{totalLabels.toLocaleString("en-US")}</span>
                  </div>
                  <div className={css["row"]} data-testid="legend-pins" title="Outline the shapes of pin-purpose layers">
                    <input type="checkbox" checked={labelPrefs.pins} aria-label="highlight pins" onChange={() => setLabelPrefs({ ...labelPrefs, pins: !labelPrefs.pins })} />
                    <Crosshair size={14} className={css["legendIcon"]} />
                    <span className={css["name"]}>Pin shapes</span>
                    <span className={css["count"]}>{pinShapes.toLocaleString("en-US")}</span>
                  </div>
                  <div className={css["sep"]} />
                </>
              )}
              {layers.map((l) => (
                <div
                  key={l.key} className={css["row"]} data-testid={`layer-${l.key}`}
                  onClick={(e) => { if (e.altKey) { e.preventDefault(); setVis(soloLayer(vis, layers, l.key)); } }}
                >
                  <input type="checkbox" checked={vis[l.key] !== false} aria-label={`layer ${l.name}`} onChange={() => setVis(toggleLayer(vis, l.key))} />
                  <span className={css["swatch"]} style={swatchStyle(l)} />
                  <span className={css["name"]} title={`${l.name} (${l.key})`}>{l.name}</span>
                  {(perLayerLabels.get(l.key) ?? 0) > 0 && (
                    <span className={css["lcount"]} title={`${perLayerLabels.get(l.key)} labels on this layer`} aria-label={`labels on ${l.name}`}>
                      <Tag size={10} />{perLayerLabels.get(l.key)}
                    </span>
                  )}
                  <span className={css["count"]}>{l.count.toLocaleString("en-US")}</span>
                  <button className={css["mini"]} onClick={() => setVis(soloLayer(vis, layers, l.key))} title="Show only this layer" aria-label={`solo ${l.name}`}><Focus size={12} /></button>
                </div>
              ))}
              {layers.length === 0 && !loading && <div className={ui["muted"]}>No shapes.</div>}
            </div>
          )}
          {activeTab === "drc" && markers && (
            <div className={css["list"]}>
              <div className={css["listHead"]}>
                <span className={ui["muted"]}>{markers.file}{markers.truncated ? " (truncated)" : ""}</span>
              </div>
              {markers.categories.length === 0 && <div className={ui["muted"]}>No violations.</div>}
              {markers.categories.map((c) => {
                const open = openCat === c.name;
                const bb = categoryBBox(c);
                return (
                  <div key={c.name}>
                    <div className={css["row"]} data-testid={`cat-${c.name}`}>
                      <input
                        type="checkbox" checked={!hiddenCats.has(c.name)} aria-label={`category ${c.name}`}
                        onChange={() => setHiddenCats((h) => { const n = new Set(h); if (n.has(c.name)) n.delete(c.name); else n.add(c.name); return n; })}
                      />
                      <button
                        className={css["link"]} title={c.description || c.name}
                        onClick={() => { setOpenCat(open ? null : c.name); if (bb) zoomToUm(bb); }}
                      >{c.name}</button>
                      <span className={css["count"]}>{c.count}</span>
                    </div>
                    {open && (
                      <div className={css["items"]}>
                        {c.items.slice(0, 200).map((it, i) => (
                          <button
                            key={i} className={`${css["item"]} ${selected?.category === c.name && selected.index === i ? css["on"] : ""}`}
                            onClick={() => { setSelected({ category: c.name, index: i }); onMarkerSelect?.({ category: c.name, index: i }); zoomToUm(it.bbox); }}
                          >#{i + 1} ({um(it.bbox[0])}, {um(it.bbox[1])})</button>
                        ))}
                        {c.items.length > 200 && <span className={ui["muted"]}>+{c.items.length - 200} more</span>}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
          {activeTab === "nets" && nets && (
            <div className={css["list"]}>
              <div className={css["listHead"]}>
                <label><input type="checkbox" checked={showNets} onChange={() => setShowNets((v) => !v)} /> Color by net</label>
              </div>
              {[...colors].map(([n, col]) => (
                <div key={n} className={css["row"]}>
                  <span className={css["swatch"]} style={{ background: col, borderColor: col }} />
                  <button className={`${css["link"]} ${selNet === n ? css["on"] : ""}`} onClick={() => setSelNet(selNet === n ? null : n)}>{n}</button>
                </div>
              ))}
              {nets.unrouted.length > 0 && <div className={css["warnText"]}>Unrouted: {nets.unrouted.join(", ")}</div>}
            </div>
          )}
          {markerNote && <div className={`${ui["muted"]} ${css["pad"]}`} title={markerNote}>No DRC markers: {markerNote}</div>}
        </div>}
      </div>
      <div className={css["status"]} aria-label="readout">
        <span className={css["mono"]}>{hover ? `x ${um(hover.x)}  y ${um(hover.y)} um` : "x -  y -"}</span>
        <span>{hover?.layer ?? ""}</span>
        {hover?.label && <span className={css["measure"]} data-testid="hover-label">{hover.label}</span>}
        {measured && <span className={css["measure"]}>ruler {measured}{snapRuler ? " (snapped)" : ""}</span>}
        {gridStep && <span className={css["mono"]} data-testid="grid-step">{grid.type === "none" ? `grid off (${gridStep})` : `grid ${gridStep}`}</span>}
        <span className={css["grow"]} />
        {data && <span className={ui["muted"]}>cell {data.cell} · {data.shown_shapes.toLocaleString("en-US")} shapes · wheel zoom, drag pan, f fit, r ruler</span>}
      </div>
    </div>
  );
}

/** Viewer plus the klayout PNG ("Snapshot") for a design's layout; used by the stage pages. */
export function LayoutPanel({ design, layout, drcJob, drcClean, stateKey, markers, focus, onMarkerSelect }: {
  design: Design | string; layout: LayoutRef | null; drcJob?: string | null; drcClean?: boolean; stateKey?: string;
  markers?: MarkerSet | null; focus?: (DrcRef & { seq: number }) | null; onMarkerSelect?: (ref: DrcRef | null) => void;
}) {
  const name = typeof design === "string" ? design : design.name;
  const version = typeof design === "string" ? undefined : `${design.updated_at}|${JSON.stringify(design.layout)}`;
  // the Viewer / Snapshot tab survives a stage switch (per design + stage)
  const [tab, setTab] = useDraftState<"viewer" | "snapshot">(`${name}/layout-tab/${stateKey ?? ""}`, "viewer");
  const blocker = previewBlocker(layout);
  const note = previewLabel(layout);
  return (
    <div className={css["panelRoot"]}>
      {note && tab === "viewer" && !blocker && <div className={css["note"]} data-testid="preview-note">{note}</div>}
      <div className={`${ui["seg"]} ${css["panelTabs"]}`} role="tablist">
        <button role="tab" aria-selected={tab === "viewer"} className={tab === "viewer" ? css["on"] : ""} onClick={() => setTab("viewer")}>Viewer</button>
        <button role="tab" aria-selected={tab === "snapshot"} className={tab === "snapshot" ? css["on"] : ""} onClick={() => setTab("snapshot")}>Snapshot</button>
      </div>
      {tab === "viewer"
        ? blocker
          ? <div className={css["note"]}>No layout view: {blocker}.</div>
          : <LayoutViewer source={{ kind: "design", design: name }} drcJob={drcJob} drcClean={drcClean} version={version} stateKey={stateKey} markers={markers} focus={focus} onMarkerSelect={onMarkerSelect} />
        : <LayoutPreview design={name} layout={layout} />}
    </div>
  );
}
