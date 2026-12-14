import { createContext, useContext } from "react";

/** Height in px of the panel body a view is drawn in (0 when unknown), so fixed-height viewers can fill it. */
export const PanelSizeContext = createContext<number>(0);
export const usePanelHeight = (): number => useContext(PanelSizeContext);

/**
 * True inside a workspace panel that gives its view the whole body (a flex column with a definite size):
 * viewers then size themselves to it (flex, never fixed pixels) instead of using their standalone heights.
 */
export const PanelFillContext = createContext<boolean>(false);
export const usePanelFill = (): boolean => useContext(PanelFillContext);

/** Panels whose view fills the body (the device table scrolls inside its box too); the others (data) keep their natural height and scroll. */
export const FILL_PANELS: ReadonlySet<string> = new Set(["layout", "netlist", "devices", "schematic", "all", "console"]);
