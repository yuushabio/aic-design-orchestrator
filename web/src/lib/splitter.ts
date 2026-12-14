/** Logic of the draggable column splitter (ratio = share of the left column, 0..1). */

export const DEFAULT_RATIO = 0.55;
export const MIN_COL_PX = 240;
export const KEY_STEP = 0.03;

/** Keep the ratio in range so both columns stay at least `minPx` wide (a sane 10..90 % when the width is unknown). */
export function clampRatio(ratio: number, totalPx: number, minPx = MIN_COL_PX): number {
  if (!Number.isFinite(ratio)) return DEFAULT_RATIO;
  let lo = 0.1;
  let hi = 0.9;
  if (totalPx > 0) {
    const m = minPx / totalPx;
    if (m >= 0.5) return 0.5; // too narrow for two columns of the minimum width
    lo = Math.max(lo, m);
    hi = Math.min(hi, 1 - m);
  }
  return Math.min(hi, Math.max(lo, ratio));
}

/** Ratio for a pointer at `x` inside a container that starts at `left` and is `total` px wide. */
export function ratioFromPointer(x: number, left: number, total: number, minPx = MIN_COL_PX): number {
  if (total <= 0) return DEFAULT_RATIO;
  return clampRatio((x - left) / total, total, minPx);
}

/**
 * The ratio after a key press (arrows nudge, Home/End jump to the limits); null for other keys.
 * `horizontal` is a bar between a top and a bottom pane: Up/Down move it instead of Left/Right.
 */
export function ratioFromKey(key: string, ratio: number, totalPx: number, minPx = MIN_COL_PX, horizontal = false): number | null {
  const [less, more] = horizontal ? ["ArrowUp", "ArrowDown"] : ["ArrowLeft", "ArrowRight"];
  switch (key) {
    case less: return clampRatio(ratio - KEY_STEP, totalPx, minPx);
    case more: return clampRatio(ratio + KEY_STEP, totalPx, minPx);
    case "Home": return clampRatio(0, totalPx, minPx);
    case "End": return clampRatio(1, totalPx, minPx);
    default: return null;
  }
}

export function loadRatio(key: string): number | null {
  try {
    const v = Number(window.localStorage.getItem(key));
    return Number.isFinite(v) && v > 0 && v < 1 ? v : null;
  } catch { return null; }
}

export function saveRatio(key: string, ratio: number): void {
  try { window.localStorage.setItem(key, String(Math.round(ratio * 1000) / 1000)); } catch { /* per-session only */ }
}
