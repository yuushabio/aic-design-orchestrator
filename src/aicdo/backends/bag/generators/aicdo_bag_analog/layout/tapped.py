# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.
# Structure follows bag3_digital's STDCellWithTap / STDCellWrapper (Apache-2.0, Blue Cheetah Analog
# Design Inc.) and xbase's `add_supply_column`.

"""Tapped cells whose substrate/well taps are metal-connected to the core's supply rails.

bag3_digital's `STDCellWrapper` draws the taps beside the core, but only labels them: the tap
Metal1 never touches the core's supply rails (the core's rails span the core only), so the bulks
float and a strict LVS (no `implicit_nets`) sees VDD / VSS twice.  `TapCell` / `TapWrapper` do what
xbase's `add_supply_column` does: each tap's conn_layer wire is joined to a horizontal rail on the
core's own `sup` track of that row, and the rail is drawn across the whole cell, overlapping the
core's rail.  NMOS bulk goes to VSS through the p-substrate taps, PMOS bulk to VDD through the
N-well taps.

Shared tap columns (`same_col_taps`, default true): for a complementary tile (an NMOS and a PMOS
row) xbase's `add_tap` otherwise staggers the taps, the NMOS tap on the outer column and the PMOS
tap on the inner one, each tap column `2 * seg + sub_sep_col` wide; `TapCell` then adds
`sub_sep_col` more, so one tap sits far from its device and the cell, its wells and its supply
rails grow.  The wrappers set xbase's `same_col_sub` tile option in the core's `pinfo` (when it
has `row_specs` and the option is not set explicitly), so both taps share one column beside the
core.  Set `same_col_taps: false` for the staggered taps.

With a shared column, the tap column's implant in the extension region between a p-well row and
the PMOS row above it ends at the n-well edge, a corner-to-corner gap short of the PMOS implant
(IHP pSD.b).  `TapCell._fill_implant_gaps` closes it with implant strips (layer from the tech's
`mos_lay_table` `PIMP`, else pSD) that stop below the PMOS implant's lower edge in the tap column,
so they never reach the n-well tap's Activ.
"""

import logging
from typing import Any, Dict, List, Optional, Tuple, Type, cast

from pybag.core import BBox
from pybag.enum import RoundMode

from bag.design.module import Module
from bag.layout.routing.base import TrackID, WireArray
from bag.layout.template import TemplateDB
from bag.util.immutable import Param
from bag.util.importlib import import_class
from xbase.layout.mos.base import MOSBase
from bag3_digital.layout.stdcells.util import STDCellWrapper


def _shared_tap_params(params: Any) -> Any:
    """`params` of the core with xbase's `same_col_sub` tile option set (not overriding the user's).

    Only a mapping `pinfo` with `row_specs` is touched; a tile list or pattern (or anything else)
    is returned unchanged.
    """
    pinfo = params.get("pinfo") if hasattr(params, "get") else None
    if not hasattr(pinfo, "get") or pinfo.get("row_specs") is None:
        return params
    options = pinfo.get("options")
    if options is None:
        options = {}
    elif not hasattr(options, "get"):
        return params
    if options.get("same_col_sub") is not None:
        return params
    new_pinfo = dict(pinfo)
    new_pinfo["options"] = dict(options, same_col_sub=True)
    out = dict(params)
    out["pinfo"] = new_pinfo
    return out


def _sup_track(base: MOSBase, ridx: int, tile_idx: int) -> Optional[TrackID]:
    """The `sup` hm track of row `ridx` (bottom wires first, then top), None if it has none."""
    for top in (False, True):
        try:
            if base.get_num_wires(ridx, top, "sup", tile_idx=tile_idx) > 0:
                return base.get_track_id(ridx, top, "sup", tile_idx=tile_idx)
        except (ValueError, KeyError, IndexError):
            continue
    return None


_log = logging.getLogger(__name__)

#: implant layer of p+ regions, used when the tech's `mos_lay_table` has no `PIMP` entry (IHP)
_DEFAULT_PIMP = ("pSD", "drawing")


class TapCell(MOSBase):
    """Place substrate and well taps beside the core and connect them to its supply rails."""

    def __init__(self, temp_db: TemplateDB, params: Param, **kwargs: Any) -> None:
        MOSBase.__init__(self, temp_db, params, **kwargs)
        self._sch_cls: Optional[Type[Module]] = None
        self._core: Optional[MOSBase] = None

    @property
    def core(self) -> Optional[MOSBase]:
        return self._core

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            cls_name="wrapped class name.",
            params="parameters for the wrapped class.",
            pwr_gnd_list="List of (VDD, VSS) names for each tile.",
            tap_side="Bulk tap placement: both, left or right.",
            same_col_taps="True: NMOS and PMOS taps share one column (xbase same_col_sub).",
        )

    @classmethod
    def get_default_param_values(cls) -> Dict[str, Any]:
        return dict(pwr_gnd_list=None, tap_side="both", same_col_taps=True)

    def _fill_implant_gaps(
        self, master: MOSBase, left: bool, right: bool, side_cols: int, num_cols: int
    ) -> None:
        """Close the p-implant gap between the tap column and the core's PMOS rows.

        With shared tap columns the column beside a p-well row (NMOS) stacked under an n-well row
        (PMOS) carries the tap's implant through the row's extension region up to the well edge
        (only when the row has one), while the core's PMOS implant
        starts higher up (its Activ minus the implant enclosure), and the two meet only at a corner
        less than the minimum implant space apart (IHP pSD.b).  Draw the implant in between: a
        strip in the tap column from the p-well row's extension up to the PMOS implant's lower
        edge, and a small overlap into the core's PMOS implant.  Never above that edge in the tap
        column, so the strip stays clear of the n-well tap's Activ.
        """
        try:
            lay = self.tech_info.config["mos_lay_table"].get("PIMP", _DEFAULT_PIMP)
        except (KeyError, AttributeError):
            lay = _DEFAULT_PIMP
        pitch = self.sd_pitch
        core_xl = self.arr_info.col_to_coord(side_cols if left else 0)
        core_xr = core_xl + master.num_cols * pitch
        xl_all = 0
        xr_all = num_cols * pitch
        for tidx in range(master.num_tile_rows):
            pinfo, y0, flip = self.get_tile_info(tidx)
            if flip:
                _log.warning("tap implant gap fill skipped for flipped tile %d", tidx)
                continue
            rows = [pinfo.get_row_place_info(r) for r in range(pinfo.num_rows)]
            for lower, upper in zip(rows, rows[1:]):
                lt = lower.row_info.row_type
                ut = upper.row_info.row_type
                if lt.is_substrate or ut.is_substrate or not lt.is_pwell or ut.is_pwell:
                    continue
                try:
                    imp = upper.row_info["imp_y"]
                    od = upper.row_info["od_y"]
                except (KeyError, IndexError):
                    _log.warning("tap implant gap fill skipped: row has no implant range")
                    continue
                if tuple(imp) == tuple(od):
                    continue  # not a p+ row
                y_lo = y0 + lower.yt_blk
                y_imp = y0 + upper.yb_blk + imp[0]
                y_well = y0 + upper.yb_blk  # the n-well edge: top of the extension region
                if y_well <= y_lo or y_imp <= y_lo:
                    continue  # no extension region between the rows: no implant to meet
                y_ov = y_imp + (od[0] - imp[0]) // 2
                if left:
                    self.add_rect(lay, BBox(xl_all, y_lo, core_xl, y_imp))
                    self.add_rect(lay, BBox(core_xl, y_well, core_xl + pitch, y_ov))
                if right:
                    self.add_rect(lay, BBox(core_xr, y_lo, xr_all, y_imp))
                    self.add_rect(lay, BBox(core_xr - pitch, y_well, core_xr, y_ov))

    def get_schematic_class_inst(self) -> Optional[Type[Module]]:
        return self._sch_cls

    def get_layout_basename(self) -> str:
        return str(self.params["cls_name"]).split(".")[-1] + "Tap"

    def draw_layout(self) -> None:
        gen_cls = cast(Type[MOSBase], import_class(self.params["cls_name"]))
        pwr_gnd_list: List[Tuple[str, str]] = self.params["pwr_gnd_list"]
        side = self.params["tap_side"]
        if side not in ("both", "left", "right"):
            raise ValueError("tap_side must be both, left or right")
        left = side in ("both", "left")
        right = side in ("both", "right")

        core_params = self.params["params"]
        if self.params["same_col_taps"]:
            core_params = _shared_tap_params(core_params)
        master: MOSBase = self.new_template(gen_cls, params=core_params)
        self._core = master
        self.draw_base(master.draw_base_info)

        num_tiles = master.num_tile_rows
        tap_ncol = max(self.get_tap_ncol(tile_idx=t) for t in range(num_tiles))
        side_cols = self.sub_sep_col + tap_ncol
        num_cols = master.num_cols + (int(left) + int(right)) * side_cols
        self.set_mos_size(num_cols, num_tiles=num_tiles)
        xr = self.bound_box.xh

        if not pwr_gnd_list:
            pwr_gnd_list = [("VDD", "VSS")] * num_tiles
        elif len(pwr_gnd_list) != num_tiles:
            raise ValueError("pwr_gnd_list length mismatch.")

        inst = self.add_tile(master, 0, side_cols if left else 0)
        if self.params["same_col_taps"]:
            self._fill_implant_gaps(master, left, right, side_cols, num_cols)

        sup_names = set()
        for tidx in range(num_tiles):
            pwr_name, gnd_name = pwr_gnd_list[tidx]
            sup_names.update((pwr_name, gnd_name))
            vdd_list: List[WireArray] = []
            vss_list: List[WireArray] = []
            if left:
                self.add_tap(0, vdd_list, vss_list, tile_idx=tidx)
            if right:
                self.add_tap(num_cols, vdd_list, vss_list, tile_idx=tidx, flip_lr=True)
            # add_tap appends per transistor row, bottom to top, left then right: pair each
            # tap wire with its row to land on that row's rail
            pinfo = self.get_tile_pinfo(tidx)
            rows = [
                (r, pinfo.get_row_place_info(r).row_info.row_type.is_pwell)
                for r in range(pinfo.num_rows)
                if not pinfo.get_row_place_info(r).row_info.row_type.is_substrate
            ]
            n_rows = [r for r, p in rows if p]
            p_rows = [r for r, p in rows if not p]
            for taps, ridxs, name in ((vss_list, n_rows, gnd_name), (vdd_list, p_rows, pwr_name)):
                rails: List[WireArray] = []
                for k, ridx in enumerate(ridxs):
                    tid = _sup_track(self, ridx, tidx)
                    if tid is None:
                        continue
                    mine = taps[k::len(ridxs)]
                    rails.append(self.connect_to_tracks(mine, tid, track_lower=0, track_upper=xr))
                if len(rails) > 1:
                    # one rail per row of the same net (several NMOS rows): join them in the
                    # left tap area, where no signal wire runs
                    vm_layer = self.conn_layer + 2
                    tap_center = tap_ncol // 2
                    x = self.arr_info.col_to_coord(tap_center if left else num_cols - tap_center)
                    vtidx = self.grid.coord_to_track(vm_layer, x, mode=RoundMode.NEAREST)
                    tr_w = self.tr_manager.get_width(vm_layer, "sup")
                    rails = [self.connect_to_tracks(rails, TrackID(vm_layer, vtidx, tr_w))] + rails
                # one pin, hence one label, per net: the strap that joins the rails (they are
                # one shape group through its vias), else the single rail
                if rails:  # an NMOS-only cell has no VDD rail
                    self.add_pin(name, rails[0], connect=True)

        for name in inst.port_names_iter():
            if name in sup_names:
                # the supply pin is the rail drawn above, which spans the cell and overlaps the
                # core's own rail: re-exporting the core's port would add a second shape and a
                # second label for the same net
                continue
            self.reexport(inst.get_port(name))

        self.sch_params = master.sch_params
        self._sch_cls = master.get_schematic_class_inst()


class TapWrapper(STDCellWrapper):
    """`STDCellWrapper` with `TapCell`: `draw_taps: true` gives taps tied to the supply rails."""

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            STDCellWrapper.get_params_info(),
            tap_side="Bulk taps: both, left or right.",
            same_col_taps="True: NMOS and PMOS taps share one column (xbase same_col_sub).",
        )

    @classmethod
    def get_default_param_values(cls) -> Dict[str, Any]:
        return dict(
            STDCellWrapper.get_default_param_values(), tap_side="both", same_col_taps=True
        )

    def draw_layout(self) -> None:
        cls_name: str = self.params["cls_name"]
        params: Param = self.params["params"]
        if self.params["draw_taps"]:
            master = self.new_template(
                TapCell,
                params=dict(
                    cls_name=cls_name, params=params, pwr_gnd_list=self.params["pwr_gnd_list"],
                    tap_side=self.params["tap_side"], same_col_taps=self.params["same_col_taps"],
                ),
            )
        else:
            master = self.new_template(cast(Type[MOSBase], import_class(cls_name)), params=params)
        self.wrap_mos_base(master, False)
