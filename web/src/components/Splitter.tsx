import { useRef } from "react";
import { DEFAULT_RATIO, MIN_COL_PX, ratioFromKey, ratioFromPointer } from "../lib/splitter";
import css from "./Splitter.module.css";

type Props = {
  /** Element holding both columns (its box is what the ratio is of). */
  container: React.RefObject<HTMLElement | null>;
  ratio: number;
  onChange: (ratio: number) => void;
  /** Called once a drag or key press is done, to persist the ratio. */
  onCommit?: (ratio: number) => void;
  label?: string;
  /** "vertical" (default) is a bar between two columns; "horizontal" a bar between a top and a bottom pane. */
  orientation?: "vertical" | "horizontal";
  /** Smallest size of either pane in px. */
  minPx?: number;
  /** Ratio a double click resets to. */
  defaultRatio?: number;
};

/** A vertical drag handle between two columns; keyboard: Left/Right arrows, Home/End. */
export function Splitter({ container, ratio, onChange, onCommit, label = "resize columns", orientation = "vertical", minPx = MIN_COL_PX, defaultRatio = DEFAULT_RATIO }: Props) {
  const dragging = useRef(false);
  const horizontal = orientation === "horizontal";
  const extent = () => { const b = container.current?.getBoundingClientRect(); return b ? (horizontal ? b.height : b.width) : 0; };

  const move = (e: React.PointerEvent) => {
    const box = container.current?.getBoundingClientRect();
    if (!dragging.current || !box) return;
    onChange(horizontal ? ratioFromPointer(e.clientY, box.top, box.height, minPx) : ratioFromPointer(e.clientX, box.left, box.width, minPx));
  };
  const end = (e: React.PointerEvent) => {
    if (!dragging.current) return;
    dragging.current = false;
    try { e.currentTarget.releasePointerCapture?.(e.pointerId); } catch { /* not captured */ }
    onCommit?.(ratio);
  };
  return (
    <div
      className={`${css["splitter"]} ${horizontal ? css["horizontal"] : ""}`} role="separator" aria-orientation={orientation} aria-label={label}
      aria-valuemin={10} aria-valuemax={90} aria-valuenow={Math.round(ratio * 100)} tabIndex={0}
      onPointerDown={(e) => { dragging.current = true; e.currentTarget.setPointerCapture?.(e.pointerId); e.preventDefault(); }}
      onPointerMove={move} onPointerUp={end} onPointerCancel={end}
      onDoubleClick={() => { onChange(defaultRatio); onCommit?.(defaultRatio); }}
      onKeyDown={(e) => {
        const next = ratioFromKey(e.key, ratio, extent(), minPx, horizontal);
        if (next === null) return;
        e.preventDefault();
        onChange(next);
        onCommit?.(next);
      }}
    ><span className={css["grip"]} /></div>
  );
}
