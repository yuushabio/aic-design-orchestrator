import { useState } from "react";
import { PALETTE_SIZE, paletteVar } from "../lib/simPlots";
import css from "./Chart.module.css";

/** A signal's colour as a small button; clicking opens the palette to override it. */
export function ColorSwatch({ color, dash, label, onPick }: { color: string; dash?: string | undefined; label: string; onPick: (idx: number) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <span className={css["pickerWrap"]}>
      <button type="button" className={css["swatchBtn"]} aria-label={`colour of ${label}`} aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className={css["swatchLine"]} style={{ borderTopColor: color, borderTopStyle: dash ? "dashed" : "solid" }} />
      </button>
      {open && (
        <span className={css["picker"]} role="group" aria-label={`palette for ${label}`}>
          {Array.from({ length: PALETTE_SIZE }, (_, i) => (
            <button type="button" key={i} className={css["pick"]} aria-label={`colour ${i + 1}`} aria-pressed={color === paletteVar(i)}
              style={{ background: paletteVar(i) }} onClick={() => { onPick(i); setOpen(false); }} />
          ))}
        </span>
      )}
    </span>
  );
}
