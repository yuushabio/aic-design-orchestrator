# ruff: noqa: UP031, E501, SIM115
"""MOS transistor generator (port of MAGICAL's `Mosfet.py`) on IHP SG13G2 rules.

The construction is MAGICAL's: source/drain Metal1 strips with a Cont column each, one strip per
gate gap, on a lattice of one M1 width plus one M1 space (the gate pitch is a multiple of it); the
gate poly fingers joined by a poly bar above the Activ with one Cont and a horizontal Metal1 gate
bar; the sources joined by a bar above the strips, the drains by a bar below them; and a guard
ring around the device whose Metal1 is the bulk pin (N+ ring in an NWell for PMOS).
These Metal1 shapes are the pins MAGICAL's IdeaPlaceEx / Anaroute see.

What changed against the TSMC40-like original: the IHP layer stack (Activ, GatPoly, Cont, Metal1,
pSD, NWell; no VTH / OD_25 / NT_N layers, no n+ implant: nSD is "not pSD"), the rule values
(`rules.py`; `hv=True` adds ThickGateOx and the hv rules), contacts that are as wide as the strip, no dummy poly or dummy source strip, no
`bulkCon` shortcuts, and integer nm coordinates. Widths are drawn exactly (no lattice snapping of
the Activ), the finger width is `w / nf` like MAGICAL's `spectre=True`.
"""

from __future__ import annotations

from . import rules as R
from .basic import contact_column, ring
from .device import Device
from .geom import Cell, Pin, union_box


class MosError(ValueError):
    """The requested device is outside what this generator draws on IHP SG13G2."""


class Mosfet(Device):
    """One transistor: `nmos`, `w` (per finger, nm), `l` (nm), `nf` fingers; `hv` for the 3.3 V
    devices (`sg13_hv_*`: ThickGateOx over the device, the hv gate length minimum and implant rules).

    After construction `cell` has the shapes (origin at the lower left of the block, which
    includes `HALO_*`), `width`/`height` are the block size and `drain`, `gate`, `source`, `bulk`
    the pins (Metal1 rectangles in the same frame).
    """

    def __init__(
        self,
        nmos: bool,
        name: str,
        w: int,
        l: int,  # noqa: E741
        nf: int = 1,
        hv: bool = False,
    ) -> None:
        if nf < 1:
            raise MosError("nf must be >= 1")
        w, l = R.snap(w), R.snap(l)  # noqa: E741
        min_l = (R.HV_NMOS_MIN_L if nmos else R.HV_PMOS_MIN_L) if hv else R.MIN_L
        if l < min_l:
            raise MosError(
                "l = %d nm is below the %d nm minimum gate length (%s)"
                % (l, min_l, ("Gat.a3" if nmos else "Gat.a4") if hv else "Gat.a")
            )
        if w < R.MIN_W:
            raise MosError(
                "finger width %d nm is below %d nm (a Cont with its Activ enclosure, Cnt.c)"
                % (w, R.MIN_W)
            )
        self.nmos, self.name, self.w, self.l, self.nf, self.hv = nmos, name, w, l, nf, hv
        self.psd_en_gate = R.HV_PSD_EN_PFET_GATE if hv else R.PSD_EN_PFET_GATE  # pSD.i1 / pSD.i
        self.psd_s_gate = R.HV_PSD_S_NFET_GATE if hv else R.PSD_S_NFET_GATE  # pSD.j1 / pSD.j
        self.cell = Cell(name)
        self.drain, self.gate = Pin("D"), Pin("G")
        self.source, self.bulk = Pin("S"), Pin("B")
        self.gate_pitch = R.lattice_ceil(l + R.CONT + 2 * R.CONT_ACT_POLY_S)
        self._core()
        if hv:
            self._thick_oxide()
        self._guard_ring()
        self._frame_block()

    # ------------------------------------------------------------------ construction

    def _strip_x(self, i: int) -> int:
        """Left edge of source/drain strip `i` (0..nf): centred in the gap between two gates."""
        g, l = self.gate_pitch, self.l  # noqa: E741
        off = ((g - l - R.M1_W) // 2) // R.GRID * R.GRID
        return i * g - g + l + off

    def _core(self) -> None:
        c, w, l, nf, g = self.cell, self.w, self.l, self.nf, self.gate_pitch  # noqa: E741
        m1w = R.M1_W
        bar_h = R.BAR_H
        strips = [self._strip_x(i) for i in range(nf + 1)]
        # Activ: from the first to the last strip, Cnt.c around the outer Cont
        ax1, ax2 = strips[0] - R.ACT_EN_CONT, strips[-1] + m1w + R.ACT_EN_CONT
        c.add("Activ", (ax1, 0, ax2, w))
        self.activ = (ax1, 0, ax2, w)
        # source/drain strips: Metal1 as wide as the Cont column, at least M1.d long
        y_lo = min(0, w - ((R.M1_AREA // m1w + R.GRID) // R.GRID + 1) * R.GRID)
        gap = R.PIN_GAP
        multi = nf > 1
        s_idx = [i for i in range(nf + 1) if i % 2 == 0]
        d_idx = [i for i in range(nf + 1) if i % 2 == 1]
        s_top = w + gap + bar_h if len(s_idx) > 1 else w  # the source strips reach their bar
        d_bot = y_lo - gap - bar_h if len(d_idx) > 1 else y_lo  # the drain strips reach their bar
        for i, x in enumerate(strips):
            src = i % 2 == 0
            box = (x, y_lo if src else d_bot, x + m1w, s_top if src else w)
            c.add("Metal1", box)
            (self.source if src else self.drain).add_shape(R.PIN_LAYER, box)
            contact_column(c, x, 0, w)
        if len(s_idx) > 1:
            bar = (strips[s_idx[0]], w + gap, strips[s_idx[-1]] + m1w, w + gap + bar_h)
            c.add("Metal1", bar)
            self.source.add_shape(R.PIN_LAYER, bar)
        if len(d_idx) > 1:
            bar = (strips[d_idx[0]], d_bot, strips[d_idx[-1]] + m1w, d_bot + bar_h)
            c.add("Metal1", bar)
            self.drain.add_shape(R.PIN_LAYER, bar)
        # gate: poly fingers, a poly bar with one Cont, a Metal1 bar across the lattice
        yg = (w + gap + bar_h + gap) if multi else (w + gap)
        yc = yg + bar_h // 2  # centre of the gate Cont
        last = (nf - 1) * g + l
        xc = R.snap((0 + last) / 2.0)
        pbar = (min(0, xc - R.CONT // 2 - R.GAT_EN_CONT), yc - R.CONT // 2 - R.GAT_EN_CONT,
                max(last, xc + R.CONT // 2 + R.GAT_EN_CONT), yc + R.CONT // 2 + R.GAT_EN_CONT)  # fmt: skip
        for k in range(nf):
            c.add("GatPoly", (k * g, -R.GAT_ENDCAP, k * g + l, pbar[1] + R.GAT_EN_CONT))
        c.add("GatPoly", pbar)
        c.add("Cont", (xc - R.CONT // 2, yc - R.CONT // 2, xc + R.CONT // 2, yc + R.CONT // 2))
        gbar = (strips[0], yg, strips[-1] + m1w, yg + bar_h)
        c.add("Metal1", gbar)
        self.gate.add_shape(R.PIN_LAYER, gbar)
        # PMOS: pSD around the Activ (pSD.c) and the gate (pSD.i)
        if not self.nmos:
            e = max(R.PSD_EN_PACT_NW, R.PSD_OV_CONT - R.ACT_EN_CONT)
            c.add("pSD", (ax1 - e, -self.psd_en_gate, ax2 + e, w + self.psd_en_gate))

    def _thick_oxide(self) -> None:
        """ThickGateOx over the Activ (TGO.a) and the gate ends (TGO.c) of an hv device."""
        ax1, _, ax2, _ = self.activ
        y1 = -R.GAT_ENDCAP - R.TGO_EN_GATE
        y2 = self.w + R.GAT_ENDCAP + R.TGO_EN_GATE
        self.cell.add("ThickGateOx", (ax1 - R.TGO_EN_ACT, y1, ax2 + R.TGO_EN_ACT, y2))

    def _guard_ring(self) -> None:
        c = self.cell
        act = c.bbox(["Activ"])
        poly = c.bbox(["GatPoly"])
        m1 = c.bbox(["Metal1"])
        psd = c.boxes("pSD")
        # inner edge of the ring's Activ: outward-most of the clearances to every layer
        act_gap = R.ACT_S if not self.nmos else R.PSD_S_NACT_PW + R.RING_PSD_EN
        # Metal1 of the ring is inset by the Cont enclosure from its Activ
        m1_gap = R.PIN_GAP - R.ACT_EN_CONT
        pools = [(act, act_gap), (poly, R.GAT_ACT_S), (m1, m1_gap)]
        if self.hv:  # TGO.b: the ring's Activ stays outside the thick oxide by 0.27 um
            pools.append((c.bbox(["ThickGateOx"]), R.TGO_S_ACT))
        if psd:
            pools.append((union_box(psd), R.PSD_S_NACT_NW))
        if (
            self.nmos
        ):  # pSD.j: the ring's P+ implant stays 300 nm from the NFET gate (poly on Activ)
            gate = (poly[0], act[1], poly[2], act[3])
            pools.append((gate, self.psd_s_gate + R.RING_PSD_EN))
        ix1 = min(b[0] - gap for b, gap in pools)
        iy1 = min(b[1] - gap for b, gap in pools)
        ix2 = max(b[2] + gap for b, gap in pools)
        iy2 = max(b[3] + gap for b, gap in pools)
        ring(c, self.bulk, (ix1, iy1, ix2, iy2), nwell=not self.nmos)

    def _frame_block(self) -> None:
        halo = R.HALO_HV if self.hv else (R.HALO_N if self.nmos else R.HALO_P)
        dx, dy = self._frame(halo)
        self.activ = (
            self.activ[0] + dx,
            self.activ[1] + dy,
            self.activ[2] + dx,
            self.activ[3] + dy,
        )

    # ------------------------------------------------------------------ results

    def pins(self) -> list[Pin]:
        return [self.drain, self.gate, self.source, self.bulk]
