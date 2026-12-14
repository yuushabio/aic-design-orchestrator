/** Ctrl+Z / Ctrl+Shift+Z / Ctrl+Y on an undo-able model (the text area and the schematic share one history). */
export function undoKey(e: { ctrlKey: boolean; metaKey: boolean; altKey: boolean; shiftKey: boolean; key: string; preventDefault: () => void }, model: { undo: () => void; redo: () => void }): boolean {
  if (!(e.ctrlKey || e.metaKey) || e.altKey) return false;
  const k = e.key.toLowerCase();
  if (k === "z") { e.preventDefault(); if (e.shiftKey) model.redo(); else model.undo(); return true; }
  if (k === "y") { e.preventDefault(); model.redo(); return true; }
  return false;
}
