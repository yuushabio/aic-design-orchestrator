import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { ChevronDown, ChevronUp, MoreHorizontal } from "lucide-react";
import {
  activeFor, AREA_TITLES, AREAS, areaOf, hidesNetlist, movePanel, netlistShown, PANEL_TITLES, relevantPanels, setActive, setBottom, setCollapsed,
  setShowNetlist, setSplit, visiblePanels, DEFAULT_BOTTOM, DEFAULT_SPLIT, type Area, type PanelId,
} from "../lib/dock";
import { useDock } from "../store/dock";
import { FILL_PANELS, PanelFillContext, PanelSizeContext } from "./PanelSize";
import { Splitter } from "./Splitter";
import css from "./Workspace.module.css";

export type PanelDef = {
  id: PanelId;
  /** False while the panel has nothing to show; it then has no tab. */
  available: boolean;
  node: ReactNode;
};

type Props = {
  /** Remembers the chosen right-pane tab per stage ("netlist", "placing", ... or "job"). */
  stage: string;
  /** The controls column: always in the left pane, above any panels docked there. */
  controls: ReactNode;
  panels: PanelDef[];
};

const DRAG_TYPE = "application/x-aicdo-panel";

type Reveal = (id: PanelId) => void;
const RevealContext = createContext<Reveal | null>(null);
/** Show a panel (switch to its tab, expand the dock); null outside a workspace. */
export const useReveal = (): Reveal | null => useContext(RevealContext);

/**
 * Two panes (controls left, views right) over a bottom dock. Panels can be moved between the areas with the
 * panel menu or by dragging their tab; sizes, placement and the collapsed dock persist in the dock store.
 */
export function Workspace({ stage, controls, panels }: Props) {
  const dock = useDock((s) => s.dock);
  const update = useDock((s) => s.update);
  const reset = useDock((s) => s.reset);
  const root = useRef<HTMLDivElement>(null);
  const top = useRef<HTMLDivElement>(null);
  const [dragging, setDragging] = useState<PanelId | null>(null);

  // a panel has a tab when it has content and is relevant on this stage (layout stages hide the netlist views unless asked)
  const relevant = relevantPanels(dock, stage);
  const available = new Set<PanelId>(panels.filter((p) => p.available && relevant.has(p.id)).map((p) => p.id));
  const tabs = (a: Area) => visiblePanels(dock, a, available);
  const activeOf = (a: Area): PanelId | null => (a === "left"
    ? (dock.active.left && tabs("left").includes(dock.active.left) ? dock.active.left : null)
    : activeFor(dock, a, available, stage));
  const showRight = tabs("right").length > 0 || dragging !== null;
  const showBottom = tabs("bottom").length > 0 || dragging !== null;

  // revealing a hidden netlist view on a layout stage turns the netlist views on for that stage first
  const reveal: Reveal = (id) => update((s) => setActive(relevantPanels(s, stage).has(id) ? s : setShowNetlist(s, stage, true), areaOf(s, id), id, stage));
  const netlistToggle = hidesNetlist(stage) ? { on: netlistShown(dock, stage), set: (on: boolean) => update((s) => setShowNetlist(s, stage, on)) } : null;
  const pick = (a: Area, id: PanelId | null) => update((s) => (id === null ? { ...s, active: { ...s.active, left: null } } : setActive(s, a, id, stage)));
  const move = (id: PanelId, a: Area, index?: number) => update((s) => movePanel(s, id, a, index, stage));

  const areaProps = (a: Area) => ({
    area: a, tabs: tabs(a), active: activeOf(a), dragging, panels, stage,
    onPick: (id: PanelId | null) => pick(a, id),
    onMove: move, onReset: reset, netlistToggle,
    onDragStart: setDragging, onDragEnd: () => setDragging(null),
  });

  const style = { "--split": dock.split, "--bottom": dock.bottom } as React.CSSProperties;
  const bottomOpen = showBottom && !dock.collapsed;
  return (
    <RevealContext.Provider value={reveal}>
      <div ref={root} className={`${css["workspace"]} ${showBottom ? css["hasBottom"] : ""} ${bottomOpen ? css["bottomOpen"] : ""}`} style={style} data-testid="workspace">
        <div ref={top} className={`${css["top"]} ${showRight ? css["two"] : ""}`}>
          <Pane {...areaProps("left")} controls={controls} />
          {showRight && (
            <>
              <Splitter container={top} ratio={dock.split} onChange={(r) => update((s) => setSplit(s, r))} defaultRatio={DEFAULT_SPLIT}
                label="resize controls and views" />
              <Pane {...areaProps("right")} />
            </>
          )}
        </div>
        {showBottom && (
          <>
            {bottomOpen && (
              <Splitter container={root} orientation="horizontal" minPx={120} ratio={1 - dock.bottom} defaultRatio={1 - DEFAULT_BOTTOM}
                onChange={(r) => update((s) => setBottom(s, 1 - r))} label="resize views and dock" />
            )}
            <Pane {...areaProps("bottom")} collapsed={dock.collapsed} onCollapse={(c) => update((s) => setCollapsed(s, c))} />
          </>
        )}
      </div>
    </RevealContext.Provider>
  );
}

type PaneProps = {
  area: Area;
  tabs: PanelId[];
  active: PanelId | null;
  dragging: PanelId | null;
  panels: PanelDef[];
  stage: string;
  controls?: ReactNode;
  collapsed?: boolean;
  onCollapse?: (c: boolean) => void;
  onPick: (id: PanelId | null) => void;
  onMove: (id: PanelId, area: Area, index?: number) => void;
  onReset: () => void;
  /** On a layout stage: whether the netlist views are shown, and the switch (null elsewhere). */
  netlistToggle: { on: boolean; set: (on: boolean) => void } | null;
  onDragStart: (id: PanelId) => void;
  onDragEnd: () => void;
};

function Pane({ area, tabs, active, dragging, panels, controls, collapsed, onCollapse, onPick, onMove, onReset, onDragStart, onDragEnd, netlistToggle }: PaneProps) {
  const [menu, setMenu] = useState(false);
  const seen = useRef(new Set<PanelId>());
  if (active) seen.current.add(active);
  const isLeft = area === "left";
  const hasStrip = !isLeft || tabs.length > 0;
  const current: PanelId | null = isLeft ? active : (active ?? tabs[0] ?? null);
  const target = (e: React.DragEvent) => dragging !== null && e.dataTransfer.types.includes(DRAG_TYPE);
  const drop = (e: React.DragEvent, index?: number) => {
    const id = e.dataTransfer.getData(DRAG_TYPE) as PanelId;
    e.preventDefault();
    e.stopPropagation();
    if (id) onMove(id, area, index);
    onDragEnd();
  };

  useEffect(() => {
    if (!menu) return;
    const close = (e: Event) => { if (!(e.target instanceof Element) || !e.target.closest(`[data-menu="${area}"]`)) setMenu(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setMenu(false); };
    document.addEventListener("pointerdown", close);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("pointerdown", close); document.removeEventListener("keydown", esc); };
  }, [menu, area]);

  if (!isLeft && tabs.length === 0) {
    return (
      <section className={`${css["pane"]} ${css["dropzone"]} ${css[area]}`} data-area={area} aria-label={AREA_TITLES[area]}
        onDragOver={(e) => { if (target(e)) e.preventDefault(); }} onDrop={(e) => drop(e)}>
        Drop a panel here
      </section>
    );
  }
  const bodyHidden = collapsed === true;
  return (
    <section className={`${css["pane"]} ${css[area]} ${bodyHidden ? css["collapsed"] : ""}`} data-area={area} aria-label={AREA_TITLES[area]}
      onDragOver={(e) => { if (target(e)) e.preventDefault(); }} onDrop={(e) => drop(e)}>
      {hasStrip && (
        <div className={css["strip"]}>
          <div className={css["tabs"]} role="tablist" aria-label={`${AREA_TITLES[area]} panels`}>
            {isLeft && (
              <button role="tab" aria-selected={current === null} className={css["tab"]} onClick={() => onPick(null)}>Controls</button>
            )}
            {tabs.map((id, i) => (
              <button key={id} role="tab" aria-selected={current === id} className={css["tab"]} draggable
                data-panel={id} title="Drag to dock this panel elsewhere"
                onClick={() => onPick(id)}
                onDragStart={(e) => { e.dataTransfer.setData(DRAG_TYPE, id); e.dataTransfer.effectAllowed = "move"; onDragStart(id); }}
                onDragEnd={onDragEnd} onDragOver={(e) => { if (target(e)) e.preventDefault(); }} onDrop={(e) => drop(e, i)}>
                {PANEL_TITLES[id]}
              </button>
            ))}
          </div>
          <div className={css["tools"]} data-menu={area}>
            {area === "bottom" && onCollapse && (
              <button className="ghost icon small" aria-label={collapsed ? "Restore dock" : "Minimise dock"} title={collapsed ? "Restore" : "Minimise"}
                onClick={() => onCollapse(!collapsed)}>{collapsed ? <ChevronUp size={15} /> : <ChevronDown size={15} />}</button>
            )}
            <button className="ghost icon small" aria-label="Panel menu" aria-haspopup="menu" aria-expanded={menu} onClick={() => setMenu(!menu)}>
              <MoreHorizontal size={15} />
            </button>
            {menu && (
              <div className={css["menu"]} role="menu" aria-label="Panel menu">
                {current && <div className={css["menuHead"]}>{PANEL_TITLES[current]}</div>}
                {current && AREAS.filter((a) => a !== area).map((a) => (
                  <button key={a} role="menuitem" className="ghost" onClick={() => { onMove(current, a); setMenu(false); }}>Move to {AREA_TITLES[a].toLowerCase()}</button>
                ))}
                {current && area === "bottom" && onCollapse && (
                  <button role="menuitem" className="ghost" onClick={() => { onCollapse(true); setMenu(false); }}>Minimise dock</button>
                )}
                {netlistToggle && (
                  <button role="menuitemcheckbox" aria-checked={netlistToggle.on} className="ghost" data-testid="toggle-netlist-views"
                    onClick={() => { netlistToggle.set(!netlistToggle.on); setMenu(false); }}>
                    {netlistToggle.on ? "Hide netlist views" : "Show netlist views"}
                  </button>
                )}
                <button role="menuitem" className="ghost" onClick={() => { onReset(); setMenu(false); }}>Reset layout</button>
              </div>
            )}
          </div>
        </div>
      )}
      {!bodyHidden && (
        <>
          {isLeft && <div className={css["body"]} hidden={current !== null} data-testid="controls">{controls}</div>}
          {panels.filter((p) => p.available && tabs.includes(p.id) && (p.id === current || seen.current.has(p.id))).map((p) => (
            <PanelBody key={p.id} id={p.id} hidden={p.id !== current}>{p.node}</PanelBody>
          ))}
        </>
      )}
    </section>
  );
}

/** One panel's body: scrolls when its view is taller than the pane; fill panels hand the view the whole body to size itself to. */
function PanelBody({ id, hidden, children }: { id: PanelId; hidden: boolean; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const [h, setH] = useState(0);
  const fill = FILL_PANELS.has(id);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => setH(el.clientHeight));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return (
    <div ref={ref} className={`${css["body"]} ${css["panelBody"]}`} role="tabpanel" aria-label={PANEL_TITLES[id]} data-testid={`panel-${id}`} data-fill={fill ? "true" : undefined} hidden={hidden}>
      <PanelSizeContext.Provider value={h}>
        <PanelFillContext.Provider value={fill}>
          {fill ? <div className={css["fill"]}>{children}</div> : children}
        </PanelFillContext.Provider>
      </PanelSizeContext.Provider>
    </div>
  );
}
