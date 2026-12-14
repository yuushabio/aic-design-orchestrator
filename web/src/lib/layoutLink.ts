/** Linking two layout viewers: zoom and pan are shared in um, so layouts with different dbu stay aligned. */
import type { LayerVisibility, Viewport } from "./layoutView";

export type LinkedView = {
  /** World position (um) of the top-left pixel. */
  x0Um: number;
  y0Um: number;
  pxPerUm: number;
  /** Viewer that produced this view (it ignores its own echo). */
  from: string;
};

export function toLinked(v: Viewport, dbu: number, from: string): LinkedView {
  return { x0Um: v.x0 * dbu, y0Um: v.y0 * dbu, pxPerUm: v.scale / dbu, from };
}

export function fromLinked(l: LinkedView, dbu: number): Viewport {
  return { x0: l.x0Um / dbu, y0: l.y0Um / dbu, scale: l.pxPerUm * dbu };
}

/** What a viewer needs to follow another one. */
export type LayoutLink = {
  id: string;
  view: LinkedView | null;
  setView: (l: LinkedView) => void;
  vis: LayerVisibility;
  setVis: (f: (prev: LayerVisibility) => LayerVisibility) => void;
  /** Fit the layout to the panel on load instead of adopting the shared view (grid: sizes differ a lot). */
  independentFit?: boolean;
};
