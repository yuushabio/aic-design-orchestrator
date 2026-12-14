# ruff: noqa: UP031, E501, SIM115
"""Poly resistors `rsil`, `rppd`, `rhigh` (after MAGICAL's `Resistor.py`) on IHP SG13G2 rules.

MAGICAL's resistor is a vertical poly bar with a contact area and a Metal1 terminal at each end;
the two terminals are the pins `1` and `2`. This generator keeps that construction and the pin
style (a Metal1 bar over the Cont row of each end), and replaces the TSMC40-like layers by the
IHP ones, taken from the PDK's own PCells and checked against the layout rules (PDF section 6.2
to 6.4, see `rules.py`):

- `rsil`   salicided n+ poly: PolyRes body marked `RES`, EXTBlock around; no implant, no SalBlock.
- `rppd`   unsalicided p+ poly: body under SalBlock and pSD, EXTBlock around.
- `rhigh`  unsalicided low-doped poly: as rppd, with nSD drawn identical to pSD (Rhi.b).

The body is `PolyRes` (the marker the LVS deck measures w and l on), the contact areas are
`GatPoly` rectangles of the body width, each with one Cont row at the distance the rules give
(RES space 0.12 um for rsil, SalBlock space exactly 0.20 um for rppd / rhigh) and a Metal1 bar
(0.26 um high, not the PCell's 0.22 / 0.30 um, so that Anaroute's via pad has a landing row).
`b = 1` is the PCell's two-stripe meander (stripe pitch `w + ps`, ps = 0.18 um like the PCell and
the model's resistance formula): both contact areas are then on the same side. The IHP LVS deck
extracts `l` of a meander as stripe + bend (one width), so the stripes are drawn `l - w` long
(the PCell draws `l`; with it the deck reads `l + w`, which a netlist with the PCell's `l` then
fails to match). Longer meanders
need contacts out of the resistor square (PCell `contactpush`) and are refused.
"""

from __future__ import annotations

from . import rules as R
from .basic import contact_starts
from .device import Device
from .geom import Box, Cell, Pin


class ResError(ValueError):
    """The requested resistor is outside what this generator draws on IHP SG13G2."""


#: per kind: (min l, body-to-Cont distance, has SalBlock / pSD, has nSD, has RES marker)
KINDS = ("rsil", "rppd", "rhigh")


class Resistor(Device):
    """One resistor: `kind`, body width `w` and length `l` (nm), `bends` (0 or 1).

    Pins: `1` (first contact area) and `2`; Metal1 bars. For `bends = 1` both contact areas are at
    the bottom (`1` left, `2` right), otherwise `1` is at the bottom and `2` at the top.
    """

    def __init__(self, kind: str, name: str, w: int, l: int, bends: int = 0) -> None:  # noqa: E741
        if kind not in KINDS:
            raise ResError("unknown resistor kind %r (rsil, rppd, rhigh)" % kind)
        w, l = R.snap(w), R.snap(l)  # noqa: E741
        min_l = R.RHIGH_L_MIN if kind == "rhigh" else R.RES_L_MIN
        if w < R.RES_W_MIN:
            raise ResError(
                "%s: w = %d nm is below the %d nm minimum width (Rsil.a / Rppd.a / Rhi.a)"
                % (kind, w, R.RES_W_MIN)
            )
        if l < min_l:
            raise ResError(
                "%s: l = %d nm is below the %d nm minimum length (%s)"
                % (kind, l, min_l, "rhigh_minL" if kind == "rhigh" else "Rsil.f / Rppd.e")
            )
        if bends == 1 and l - w < min_l:
            raise ResError(
                "%s: b = 1 draws stripes of l - w = %d nm, below the %d nm minimum length"
                % (kind, l - w, min_l)
            )
        if bends < 0 or bends > R.RES_MAX_BENDS:
            raise ResError(
                "%s: b = %d is not supported (0 or %d): longer meanders need contacts out of the "
                "resistor square, which this generator does not draw"
                % (kind, bends, R.RES_MAX_BENDS)
            )
        self.kind, self.name, self.w, self.l, self.bends = kind, name, w, l, bends
        self.cell = Cell(name)
        self.p1, self.p2 = Pin("1"), Pin("2")
        self._draw()
        self._frame(R.HALO_N)

    # ------------------------------------------------------------------ construction

    def _gap(self) -> int:
        """Body end to Cont: RES space to Cont (rsil) or SalBlock space to Cont (rppd, rhigh)."""
        return R.RSIL_RES_S_CONT if self.kind == "rsil" else R.SAL_S_CONT

    def _contact_area(
        self, x1: int, x2: int, y_body: int, up: bool, pin: Pin, trim: tuple[int, int]
    ) -> Box:
        """GatPoly contact area over the width `x1..x2` below (or above) the body end `y_body`,
        its Cont row and the Metal1 bar (the pin). `trim` shortens the bar's two ends (nm).
        Returns the GatPoly box."""
        c = self.cell
        gap, cont = self._gap(), R.CONT
        s = 1 if up else -1
        near, far = y_body, y_body + s * (gap + cont + R.GAT_EN_CONT)
        poly = (x1, min(near, far), x2, max(near, far))
        c.add("GatPoly", poly)
        c0 = y_body + s * gap if up else y_body - gap - cont
        for x in contact_starts(x1, x2):  # Cont row inside the poly by Cnt.d
            c.add("Cont", (x, c0, x + cont, c0 + cont))
        ymid = c0 + cont // 2
        bar = (x1 + R.GAT_EN_CONT - R.M1_ENDCAP + trim[0], ymid - R.BAR_H // 2,
               x2 - R.GAT_EN_CONT + R.M1_ENDCAP - trim[1], ymid + R.BAR_H // 2)  # fmt: skip
        c.add("Metal1", bar)
        pin.add_shape(R.PIN_LAYER, bar)
        return poly

    def _draw(self) -> None:
        c, w, kind = self.cell, self.w, self.kind
        stripes = self.bends + 1
        # The IHP LVS deck reads l of a meander as the PolyRes height (stripe + the bend, one
        # width); the PCell draws stripes of l. The deck decides what LVS compares: stripe = l - w.
        l = self.l - (w if stripes == 2 else 0)  # noqa: E741
        ps = R.RES_PS
        width = stripes * w + (stripes - 1) * ps  # x extent of the resistor
        # the two bars of the meander's same-side contacts keep PIN_GAP between them
        trim = (0, 0)
        if stripes == 2:
            inner = ps + 2 * (R.GAT_EN_CONT - R.M1_ENDCAP)  # gap between the two bars untrimmed
            t = max(0, -(-(R.PIN_GAP - inner) // 2))
            trim = (t, 0)
        # body (the LVS deck measures the PolyRes marker) and its markers
        top = l + (w if stripes == 2 else 0)  # the bend adds one width on top
        for k in range(stripes):
            c.add("PolyRes", (k * (w + ps), 0, k * (w + ps) + w, l))
        if stripes == 2:
            c.add("PolyRes", (0, l, width, l + w))
        marker = [(0, 0, width, l)] + ([(0, l, width, top)] if stripes == 2 else [])
        if kind == "rsil":
            for m in marker:
                c.add("RES", m)
        # contact areas
        gap, cont = self._gap(), R.CONT
        poly_end = gap + cont + R.GAT_EN_CONT
        if stripes == 1:
            self._contact_area(0, w, 0, False, self.p1, (0, 0))
            self._contact_area(0, w, l, True, self.p2, (0, 0))
            y_lo, y_hi = -poly_end, l + poly_end
        else:
            self._contact_area(0, w, 0, False, self.p1, (0, trim[0]))
            self._contact_area(w + ps, width, 0, False, self.p2, (trim[0], 0))
            y_lo, y_hi = -poly_end, top
        # SalBlock / implants (rppd, rhigh), exactly as the PCell: SalBlock over the body only
        if kind != "rsil":
            for m in marker:
                x1, y1, x2, y2 = m
                if m == marker[0]:
                    c.add("SalBlock", (x1 - R.SAL_EN, y1, x2 + R.SAL_EN, y2))
                else:
                    c.add("SalBlock", (x1 - R.SAL_EN, y1, x2 + R.SAL_EN, y2 + R.SAL_EN))
            ix1, ix2 = -R.RES_PSD_EN, width + R.RES_PSD_EN
            for lay in ("pSD", "nSD") if kind == "rhigh" else ("pSD",):
                c.add(lay, (ix1, y_lo - R.RES_PSD_EN, ix2, y_hi + R.RES_PSD_EN))
            ext_top = y_hi + R.RES_PSD_EN if stripes == 1 else top + R.SAL_EN
            c.add("EXTBlock", (-R.SAL_EN, y_lo - R.RES_PSD_EN, width + R.SAL_EN, ext_top))
        else:
            c.add(
                "EXTBlock",
                (-R.RES_EXT_EN, y_lo - R.RES_EXT_EN, width + R.RES_EXT_EN, y_hi + R.RES_EXT_EN),
            )

    # ------------------------------------------------------------------ results

    def pins(self) -> list[Pin]:
        return [self.p1, self.p2]
