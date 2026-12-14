# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.

"""Routing helpers shared by the aicdo_bag_analog layouts."""

from math import ceil
from typing import Any, Dict, List, Optional, Tuple

from pybag.enum import RoundMode

from bag.layout.routing.base import TrackID, WireArray
from xbase.layout.mos.base import MOSBase


def ihp_m2_pin(base: MOSBase, wire: WireArray) -> WireArray:
    """Meet the IHP M2.d minimum area on a terminal's existing Metal2 track."""
    box = wire.bound_box
    min_length = ceil(0.144 / base.grid.resolution**2 / (box.yh - box.yl))
    missing = min_length - (wire.upper - wire.lower)
    if missing <= 0:
        return wire
    half = (missing + 1) // 2
    extended = base.extend_wires(wire, lower=wire.lower - half, upper=wire.upper + half)[0]
    assert extended is not None
    return extended


def nearest_vm_track(base: MOSBase, coord: int) -> Any:
    """Index of the vertical (vm_layer) track nearest to the x coordinate `coord`."""
    vm_layer = base.conn_layer + 2
    return base.grid.coord_to_track(vm_layer, int(coord), mode=RoundMode.NEAREST)


def hm_vm_join(base: MOSBase, wires: List[WireArray], tidx: Optional[Any] = None) -> WireArray:
    """Join horizontal (hm_layer) wires of one net with a vertical (vm_layer) wire.

    The vertical wire sits on track `tidx`, by default the one nearest to the middle of the wires.
    """
    vm_layer = base.conn_layer + 2
    if tidx is None:
        tidx = nearest_vm_track(base, int(sum(w.middle for w in wires) // len(wires)))
    tr_w = base.tr_manager.get_width(vm_layer, "sig")
    return base.connect_to_tracks(wires, TrackID(vm_layer, tidx, width=tr_w))


# Multi-row helpers: devices placed centred in their row, horizontal wires extended to the
# vertical straps that join one net across rows.


def row_cols(base: MOSBase, segs: List[int]) -> int:
    """Columns needed by devices of `segs` fingers placed left to right, `min_sep_col` apart."""
    return sum(segs) + base.min_sep_col * (len(segs) - 1)


def place_row(
    base: MOSBase, ridx: int, items: List[Tuple[str, int]], ncols: int
) -> Dict[str, Any]:
    """Place the `(name, seg)` devices left to right in row `ridx`, centred in `ncols` columns.

    Returns `{name: MOSPortInfo}`; the devices have the row's width.
    """
    col = (ncols - row_cols(base, [seg for _, seg in items])) // 2
    out: Dict[str, Any] = {}
    for name, seg in items:
        out[name] = base.add_mos(ridx, col, seg)
        col += seg + base.min_sep_col
    return out


def plan_vm_track(base: MOSBase, taken: List[Any], pins: List[WireArray]) -> Any:
    """A free vertical track near the mean x of `pins`; it is appended to `taken`."""
    xs = [(p.bound_box.xl + p.bound_box.xh) // 2 for p in pins]
    tidx = nearest_vm_track(base, sum(xs) // len(xs))
    while any(tidx == t for t in taken):
        tidx = tidx + 1
    taken.append(tidx)
    return tidx


def hm_wire(
    base: MOSBase,
    ridx: int,
    wtype: Any,
    idx: int,
    pins: List[WireArray],
    vtracks: Optional[List[Any]] = None,
) -> WireArray:
    """Horizontal `sig` wire `idx` of row `ridx`'s `wtype` group joining `pins`.

    The wire is extended to cover the vertical tracks `vtracks` (with a margin for the via).
    """
    hm_layer = base.conn_layer + 1
    vm_layer = hm_layer + 1
    tid = TrackID(
        hm_layer,
        base.get_track_index(ridx, wtype, "sig", idx),
        base.tr_manager.get_width(hm_layer, "sig"),
    )
    xs: List[int] = []
    for p in pins:
        xs += [p.bound_box.xl, p.bound_box.xh]
    vw = base.tr_manager.get_width(vm_layer, "sig")
    for t in vtracks or []:
        lo, hi = base.grid.get_wire_bounds(vm_layer, t, vw)
        xs += [lo - (hi - lo), hi + (hi - lo)]
    return base.connect_to_tracks(pins, tid, track_lower=min(xs), track_upper=max(xs))


#: One horizontal wire of a net: (row index, wire type group, `sig` index in the group, pins).
HmSpec = Tuple[int, Any, int, List[WireArray]]


def route_nets(
    base: MOSBase, nets: Dict[str, List[HmSpec]], taken: Optional[List[Any]] = None
) -> Dict[str, WireArray]:
    """Draw every net as horizontal wires, joined by one vertical strap when it has several.

    Returns `{net: wire}`: the strap for a net with several horizontal wires, else the wire.
    `taken` lists the vertical tracks already used (the caller's own straps); the straps drawn
    here are appended to it.
    """
    if taken is None:
        taken = []
    out: Dict[str, WireArray] = {}
    for net, specs in nets.items():
        if len(specs) == 1:
            ridx, wtype, idx, pins = specs[0]
            out[net] = hm_wire(base, ridx, wtype, idx, pins)
            continue
        tidx = plan_vm_track(base, taken, [p for s in specs for p in s[3]])
        wires = [hm_wire(base, r, w, i, pins, [tidx]) for r, w, i, pins in specs]
        out[net] = hm_vm_join(base, wires, tidx)
    return out
