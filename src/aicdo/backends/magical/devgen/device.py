# ruff: noqa: UP031
"""Common base of the generated devices: a `Cell`, its pins, the block frame and the abstract."""

from __future__ import annotations

from typing import Any

from .geom import Box, Cell, Pin


class Device:
    """A device cell with named pins. Subclasses draw into `cell` / their pins, then `_frame`.

    After `_frame(halo)` the cell has its lower left at the origin of the block (the shapes plus
    `halo` on every side), `width` / `height` are the block size and the pins are in that frame.
    Every pin shape names its own layer (Metal1 for most devices, Metal5 for the MIM capacitor).
    """

    cell: Cell
    width: int
    height: int

    def pins(self) -> list[Pin]:
        raise NotImplementedError

    def _frame(self, halo: int) -> tuple[int, int]:
        """Move the cell so that its block has its lower left at the origin; return the shift."""
        bb = self.cell.bbox()
        dx, dy = halo - bb[0], halo - bb[1]
        self.cell.translate(dx, dy)
        for p in self.pins():
            p.translate(dx, dy)
        self.width = bb[2] - bb[0] + 2 * halo
        self.height = bb[3] - bb[1] + 2 * halo
        return dx, dy

    def bounding_box(self) -> Box:
        return (0, 0, self.width, self.height)

    def abstract(self, block: str) -> dict[str, Any]:
        """The block as the native engine's device abstract (nm)."""
        return {
            "name": block,
            "cell": block,
            "width": self.width,
            "height": self.height,
            "pins": [
                {
                    "name": p.name,
                    "shapes": [
                        {"layer": ly, "x1": a, "y1": b, "x2": cc, "y2": d}
                        for ly, a, b, cc, d in p.shapes
                    ],
                }
                for p in self.pins()
            ],
        }
