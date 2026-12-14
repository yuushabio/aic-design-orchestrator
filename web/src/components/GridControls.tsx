import { useCallback, useState } from "react";
import { BACKGROUNDS, DEFAULT_GRID, GRID_TYPES, loadGrid, saveGrid, type Background, type GridSettings, type GridType } from "../lib/grid";
import css from "./GridControls.module.css";

/** Grid settings for a viewer, persisted in localStorage under `key`. */
export function useGridSettings(key: string, fallback: GridSettings = DEFAULT_GRID): [GridSettings, (s: GridSettings) => void] {
  const [s, setS] = useState<GridSettings>(() => loadGrid(key, fallback));
  const update = useCallback((n: GridSettings) => { setS(n); saveGrid(key, n); }, [key]);
  return [s, update];
}

const LABEL: Record<GridType, string> = { none: "no grid", lines: "lines", dots: "dots", crosses: "crosses" };

/** Toolbar control: canvas background, grid type and the major-line toggle. */
export function GridControls({ value, onChange }: { value: GridSettings; onChange: (s: GridSettings) => void }) {
  return (
    <span className={css["controls"]} role="group" aria-label="grid settings">
      <select aria-label="background" value={value.background} onChange={(e) => onChange({ ...value, background: e.target.value as Background })}>
        {BACKGROUNDS.map((b) => <option key={b} value={b}>{b === "dark" ? "dark background" : "white background"}</option>)}
      </select>
      <select aria-label="grid" value={value.type} onChange={(e) => onChange({ ...value, type: e.target.value as GridType })}>
        {GRID_TYPES.map((t) => <option key={t} value={t}>{LABEL[t]}</option>)}
      </select>
      <label className={css["major"]}>
        <input type="checkbox" aria-label="major lines" checked={value.major} disabled={value.type === "none"} onChange={(e) => onChange({ ...value, major: e.target.checked })} /> major
      </label>
    </span>
  );
}
