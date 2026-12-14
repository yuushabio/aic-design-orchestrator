/** Canvas dimming: a translucent veil between the layout and the highlights (DRC markers, selection, nets). */
export const DIM_DEFAULT = 0.6;
export const DIM_MIN = 0;
export const DIM_MAX = 0.9;

export type DimState = { on: boolean; level: number };
export const DIM_OFF: DimState = { on: false, level: DIM_DEFAULT };

export function clampDim(v: number): number {
  if (!Number.isFinite(v)) return DIM_DEFAULT;
  return Math.min(DIM_MAX, Math.max(DIM_MIN, v));
}

/** The veil alpha to paint (0 when dimming is off). */
export function dimAlpha(d: DimState): number {
  return d.on ? clampDim(d.level) : 0;
}
