# ruff: noqa: UP031, E501, SIM115
"""Shared building blocks of the MOS generator (port of MAGICAL's `basic.py`).

MAGICAL builds contact columns (`metal_vert` / `metal_hori`) and the NWell / substrate guard ring
(`nwell_GR`, `sub_GR`) from `gdspy` sub-cells. Here they are functions that add rectangles to a
`Cell` using the IHP SG13G2 rules of `rules.py`.
"""

from __future__ import annotations

from . import rules as R
from .geom import Box, Cell, Pin


def _floor(v: float, grid: int = R.GRID) -> int:
    return int(v // grid) * grid


def contact_starts(lo: int, hi: int) -> list[int]:
    """Start coordinates of a column of Cont between `lo` and `hi` (an Activ or GatPoly extent),
    each Cont inside by `ACT_EN_CONT` (Cnt.c), spaced at least `CONT_S` (Cnt.b), centred."""
    h = hi - lo
    e = R.ACT_EN_CONT
    if h < R.CONT + 2 * e:
        raise ValueError("a Cont does not fit in %d nm (needs %d)" % (h, R.CONT + 2 * e))
    n = max(1, (h - 2 * e + R.CONT_S) // (R.CONT + R.CONT_S))
    if n == 1:
        return [lo + _floor((h - R.CONT) / 2.0)]
    pitch = _floor((h - 2 * e - n * R.CONT) / float(n - 1)) + R.CONT
    span = pitch * (n - 1) + R.CONT
    first = lo + _floor((h - span) / 2.0)
    return [first + i * pitch for i in range(n)]


def contact_column(cell: Cell, x1: int, lo: int, hi: int) -> None:
    """Cont column centred in a Metal1 strip of width `M1_W` starting at `x1`, over `lo..hi`."""
    cx = x1 + (R.M1_W - R.CONT) // 2
    for y in contact_starts(lo, hi):
        cell.add("Cont", (cx, y, cx + R.CONT, y + R.CONT))


def contact_row(cell: Cell, y1: int, lo: int, hi: int) -> None:
    """Cont row centred in a horizontal Metal1 bar of height `M1_W` at `y1`, over `lo..hi`
    (nothing when no Cont fits)."""
    if hi - lo < R.CONT + 2 * R.ACT_EN_CONT:
        return
    cy = y1 + (R.M1_W - R.CONT) // 2
    for x in contact_starts(lo, hi):
        cell.add("Cont", (x, cy, x + R.CONT, cy + R.CONT))


def ring(cell: Cell, pin: Pin, inner: Box, nwell: bool) -> Box:
    """Guard ring around `inner` (the Activ-ring's inner rectangle); returns its outer box.

    PMOS (`nwell`): an N+ tap ring in an NWell (MAGICAL `nwell_GR`); NMOS: a P+ tap ring (pSD)
    in the substrate (MAGICAL `sub_GR`, off by default in the original: IHP LVS needs the bulk
    tie, so it is always drawn here). The ring's Metal1 is the bulk pin `B`.
    """
    w = R.RING_W
    ix1, iy1, ix2, iy2 = inner
    ox1, oy1, ox2, oy2 = ix1 - w, iy1 - w, ix2 + w, iy2 + w
    cell.add("Activ", (ox1, oy1, ox2, iy1))  # bottom bar
    cell.add("Activ", (ox1, iy2, ox2, oy2))  # top bar
    cell.add("Activ", (ox1, iy1, ix1, iy2))  # left bar
    cell.add("Activ", (ix2, iy1, ox2, iy2))  # right bar
    if nwell:
        e = R.NW_EN_TIE
        cell.add("NWell", (ox1 - e, oy1 - e, ox2 + e, oy2 + e))
    else:
        e = R.RING_PSD_EN
        cell.add("pSD", (ox1 - e, oy1 - e, ox2 + e, iy1 + e))
        cell.add("pSD", (ox1 - e, iy2 - e, ox2 + e, oy2 + e))
        cell.add("pSD", (ox1 - e, oy1 - e, ix1 + e, oy2 + e))
        cell.add("pSD", (ix2 - e, oy1 - e, ox2 + e, oy2 + e))
    # Metal1 on the Activ, M1 inset by the Cont enclosure; closed ring, Cont per side
    m = R.ACT_EN_CONT
    bars = [
        (ox1 + m, oy1 + m, ox2 - m, oy1 + m + R.M1_W),
        (ox1 + m, oy2 - m - R.M1_W, ox2 - m, oy2 - m),
        (ox1 + m, oy1 + m, ox1 + m + R.M1_W, oy2 - m),
        (ox2 - m - R.M1_W, oy1 + m, ox2 - m, oy2 - m),
    ]
    for b in bars:
        cell.add("Metal1", b)
        pin.add_shape(R.PIN_LAYER, b)
    # M1.c1 (maximal deck): a Cont keeps 50 nm from the Metal1 end, so none in the four corners
    # (`contact_starts` adds the Activ enclosure to the extent it is given)
    lo = oy1 + m + R.M1_ENDCAP - R.ACT_EN_CONT
    hi = oy2 - m - R.M1_ENDCAP + R.ACT_EN_CONT
    contact_column(cell, bars[2][0], lo, hi)
    contact_column(cell, bars[3][0], lo, hi)
    # horizontal sides: only between the vertical Cont columns (corners belong to those); the
    # Activ extent handed over is the gap between them minus one Cont space, so that the
    # contact enclosure (which `contact_starts` adds) lands on that space
    lo = bars[2][2] + R.CONT_S - R.ACT_EN_CONT
    hi = bars[3][0] - R.CONT_S + R.ACT_EN_CONT
    if hi - lo >= R.CONT + 2 * R.ACT_EN_CONT:
        contact_row(cell, bars[0][1], lo, hi)
        contact_row(cell, bars[1][1], lo, hi)
    return (ox1, oy1, ox2, oy2)
