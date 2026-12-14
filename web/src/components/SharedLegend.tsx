import { useState } from "react";
import { PanelRightClose, PanelRightOpen } from "lucide-react";
import { isVisible } from "../lib/renderSource";
import { swatchStyle, type LayerVisibility, type ViewLayer } from "../lib/layoutView";
import css from "./SharedLegend.module.css";

type Props = {
  /** What the toggles apply to, e.g. "both sides" or "all panels". */
  title: string;
  layers: ViewLayer[];
  vis: LayerVisibility;
  onToggle: (key: string) => void;
};

/**
 * The layers legend of a comparison: one for all its canvases (their layer toggles are linked), always on
 * the right of them. It narrows at small widths (CSS) and can be collapsed to a strip of swatches.
 */
export function SharedLegend({ title, layers, vis, onToggle }: Props) {
  const [collapsed, setCollapsed] = useState(false);
  return (
    <aside className={`${css["legend"]} ${collapsed ? css["collapsed"] : ""}`} data-testid="shared-legend" data-side="right" data-collapsed={collapsed} aria-label="layers legend">
      <div className={css["head"]}>
        {!collapsed && <span className={css["title"]} title={`Layers (${title})`}>Layers ({title})</span>}
        <button type="button" className={css["toggle"]} onClick={() => setCollapsed((c) => !c)} aria-expanded={!collapsed}
          aria-label={collapsed ? "show layer names" : "collapse legend"} title={collapsed ? "Show layer names" : "Collapse the legend"}>
          {collapsed ? <PanelRightOpen size={14} /> : <PanelRightClose size={14} />}
        </button>
      </div>
      <div className={css["list"]}>
        {layers.map((l) => (
          <label key={l.key} className={css["layer"]} title={`${l.name} (${l.key})`}>
            <input type="checkbox" checked={isVisible(vis, l.key)} aria-label={`shared layer ${l.name}`} onChange={() => onToggle(l.key)} />
            <span className={css["swatch"]} style={swatchStyle(l)} />
            <span className={css["name"]}>{l.name}</span>
          </label>
        ))}
        {layers.length === 0 && !collapsed && <span className={css["empty"]}>No layers yet.</span>}
      </div>
    </aside>
  );
}
