"""Drawing helpers shared by the IHP SG13G2 MOS tech class (written for aicdo).

IHP SG13G2 well/implant scheme used here:
  * NWell covers the full block of every pch / ntap row.
  * pSD is drawn over p+ Activ (pch gates, ptap). N+ is every Activ not covered by pSD, so no nSD
    is drawn (an nSD shape would make the IHP KLayout LVS exclude the device).
"""

from typing import Optional, Tuple

from pybag.core import BBox

from xbase.layout.enum import MOSType
from xbase.layout.data import LayoutInfoBuilder

WELL_LP = ('NWell', 'drawing')
PIMP_LP = ('pSD', 'drawing')


def is_p_plus(mos_type: MOSType) -> bool:
    return not mos_type.is_n_plus


def add_well(builder: LayoutInfoBuilder, row_type: MOSType, rect: BBox,
             well_x: Optional[Tuple[int, int]] = None) -> None:
    """Draw NWell for n-well row types (pch, ntap)."""
    if not rect.is_physical() or row_type.is_pwell:
        return
    if well_x is None:
        builder.add_rect_arr(WELL_LP, rect)
    else:
        builder.add_rect_arr(WELL_LP, BBox(well_x[0], rect.yl, well_x[1], rect.yh))


def add_pimp(builder: LayoutInfoBuilder, mos_type: MOSType, x_range: Tuple[int, int],
             y_range: Tuple[int, int]) -> None:
    """Draw pSD for p+ types (pch, ptap) over the given range."""
    if not is_p_plus(mos_type) or x_range[1] <= x_range[0] or y_range[1] <= y_range[0]:
        return
    builder.add_rect_arr(PIMP_LP, BBox(x_range[0], y_range[0], x_range[1], y_range[1]))


def add_base(builder: LayoutInfoBuilder, mos_type: MOSType, rect: BBox,
             imp_y: Optional[Tuple[int, int]] = None,
             well_x: Optional[Tuple[int, int]] = None) -> None:
    """Draw well, and pSD over the full width of `rect` when `imp_y` is given."""
    if not rect.is_physical():
        return
    add_well(builder, mos_type, rect, well_x)
    if imp_y is not None:
        add_pimp(builder, mos_type, (rect.xl, rect.xh), imp_y)


def ceil_div(a: int, b: int) -> int:
    return -(-a // b)
