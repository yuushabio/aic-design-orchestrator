# ruff: noqa: UP031, E501
"""MIM capacitor `cmim` on IHP SG13G2 (new: MAGICAL's `Capacitor.py` is a MOM finger cap).

The structure is the PDK's `cmim` PCell (PDF section 6.11): the MIM dielectric between the Metal5
bottom plate (`MINUS`) and a TopMetal1 top plate (`PLUS`) that touches the MIM through an array of
Vmim cuts (0.42 um, pitch 1.26 um, MIM enclosure 0.36 um, MIM.d). The PCell's pins are the plates
themselves (Metal5 and TopMetal1); the router of the MAGICAL flow only has Metal1..Metal5, so the
top plate gets a second terminal here: a TopMetal1 strap leaves the MIM to the right over a
TopVia1 onto a Metal5 pad 0.6 um away from the bottom plate (TV1.c / TV1.d). The LVS deck
(`topvia1_n_cap`, outside the MIM) joins that pad to the top plate, so the pad is the `PLUS`
terminal. The bottom plate is the `MINUS` pin. Both pins are Metal5 shapes.
"""

from __future__ import annotations

from . import rules as R
from .device import Device
from .geom import Cell, Pin


class CapError(ValueError):
    """The requested capacitor is outside what this generator draws on IHP SG13G2."""


#: Metal5 pad of the top-plate terminal: TopVia1 plus TV1.c on every side, rounded up so that the
#: router's Via4 pad fits (the pad is the pin Anaroute lands on)
PAD = 900


class MimCapacitor(Device):
    """One MIM capacitor of `w` x `l` nm (the MIM layer; the netlist's w and l)."""

    def __init__(self, name: str, w: int, l: int) -> None:  # noqa: E741
        w, l = R.snap(w), R.snap(l)  # noqa: E741
        if w < R.MIM_W_MIN or l < R.MIM_W_MIN:
            raise CapError(
                "cmim: w x l = %d x %d nm is below the %d nm minimum MIM width (MIM.a)"
                % (w, l, R.MIM_W_MIN)
            )
        if w * l < R.MIM_A_MIN:
            raise CapError("cmim: area %d nm2 is below the minimum (MIM.f)" % (w * l))
        if w * l > R.MIM_A_MAX:
            raise CapError(
                "cmim: area %.0f um2 is above the %.0f um2 maximum per device (MIM.g)"
                % (w * l / 1e6, R.MIM_A_MAX / 1e6)
            )
        self.name, self.w, self.l = name, w, l
        self.cell = Cell(name)
        self.plus, self.minus = Pin("PLUS"), Pin("MINUS")
        self._draw()
        self._frame(R.HALO_N)

    @staticmethod
    def _array(extent: int) -> tuple[int, int]:
        """(count, first cut position) of the Vmim cuts along one axis (PCell `generateVias`)."""
        enc, cut, sp = R.MIM_EN_VIA, R.TV1_W, R.VMIM_S
        n = max(1, (extent - 2 * enc + sp) // (cut + sp))
        used = n * (cut + sp) - sp + 2 * enc
        return n, enc + R.snap((extent - used) / 2.0)

    def _draw(self) -> None:
        c, w, l = self.cell, self.w, self.l  # noqa: E741
        cut, pitch = R.TV1_W, R.TV1_W + R.VMIM_S
        c.add("MIM", (0, 0, w, l))
        nx, x0 = self._array(w)
        ny, y0 = self._array(l)
        for i in range(nx):
            for j in range(ny):
                x, y = x0 + i * pitch, y0 + j * pitch
                c.add("Vmim", (x, y, x + cut, y + cut))
        # top plate: the cut array plus TV1.d, at least TM1.a wide in both directions (like the PCell)
        e = R.TV1_TM1_EN
        tx1, ty1 = x0 - e, y0 - e
        tx2, ty2 = x0 + (nx - 1) * pitch + cut + e, y0 + (ny - 1) * pitch + cut + e
        if tx2 - tx1 < R.TM1_W:
            tx1 = R.snap((w - R.TM1_W) / 2.0)
            tx2 = tx1 + R.TM1_W
        if ty2 - ty1 < R.TM1_W:
            ty1 = R.snap((l - R.TM1_W) / 2.0)
            ty2 = ty1 + R.TM1_W
        # bottom plate and the top-plate terminal to the right of it
        bot = (-R.MIM_M5_EN, -R.MIM_M5_EN, w + R.MIM_M5_EN, l + R.MIM_M5_EN)
        c.add("Metal5", bot)
        self.minus.add_shape("Metal5", bot)
        yc = R.snap(l / 2.0)
        px1 = bot[2] + R.M5_S_WIDE
        pad = (px1, yc - PAD // 2, px1 + PAD, yc + PAD // 2)
        c.add("Metal5", pad)
        self.plus.add_shape("Metal5", pad)
        vx = px1 + (PAD - cut) // 2
        c.add("TopVia1", (vx, yc - cut // 2, vx + cut, yc + cut // 2))
        c.add("TopMetal1", (tx1, ty1, tx2, ty2))
        # strap: TM1.a high, from the plate to TV1.d past the TopVia1
        sy1 = yc - R.TM1_W // 2
        c.add("TopMetal1", (min(tx1, tx2 - R.TM1_W), sy1, vx + cut + R.TV1_TM1_EN, sy1 + R.TM1_W))

    def pins(self) -> list[Pin]:
        return [self.plus, self.minus]
