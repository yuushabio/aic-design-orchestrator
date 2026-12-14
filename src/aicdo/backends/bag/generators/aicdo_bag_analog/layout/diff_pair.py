# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.
# Style follows bag3_digital's InvCore (Apache-2.0, Blue Cheetah Analog Design Inc.).

"""NMOS differential pair with a tail current source."""

from typing import Any, Dict, Optional, Type

from bag.design.database import ModuleDB
from bag.design.module import Module
from bag.layout.routing.base import TrackID
from bag.layout.template import TemplateDB
from bag.util.immutable import Param
from xbase.layout.enum import MOSWireType
from xbase.layout.mos.base import MOSBase, MOSBasePlaceInfo


class DiffPairCore(MOSBase):
    """NMOS pair (inp, inn) on a tail node, tail source XT (gate `vb`) to VSS; drains open.

    One NMOS row; needs 3 `sig` wires below it (gates inp, inn, vb) and 3 above it (tail node,
    outn, outp), see the specs.  `outn` is the drain of the `inp` device.  Pins: inp, inn, vb,
    outp, outn, VSS.
    """

    def __init__(self, temp_db: TemplateDB, params: Param, **kwargs: Any) -> None:
        MOSBase.__init__(self, temp_db, params, **kwargs)

    @classmethod
    def get_schematic_class(cls) -> Optional[Type[Module]]:
        # noinspection PyTypeChecker
        return ModuleDB.get_schematic_class("aicdo_bag_analog", "diff_pair")

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            pinfo="The MOSBasePlaceInfo object (one nch row).",
            seg_in="input pair segments per device.",
            seg_tail="tail segments.",
            w_in="input pair width, 0 for the row width.",
            w_tail="tail width, 0 for the row width.",
        )

    @classmethod
    def get_default_param_values(cls) -> Dict[str, Any]:
        return dict(w_in=0, w_tail=0)

    def draw_layout(self) -> None:
        pinfo = MOSBasePlaceInfo.make_place_info(self.grid, self.params["pinfo"])
        self.draw_base(pinfo)

        seg_in: int = self.params["seg_in"]
        seg_tail: int = self.params["seg_tail"]
        w_in: int = self.params["w_in"]
        w_tail: int = self.params["w_tail"]
        ridx = 0
        sep = self.min_sep_col

        tail = self.add_mos(ridx, 0, seg_tail, w=w_tail)
        c_in1 = seg_tail + sep
        in1 = self.add_mos(ridx, c_in1, seg_in, w=w_in)
        in2 = self.add_mos(ridx, c_in1 + seg_in + sep, seg_in, w=w_in)
        self.set_mos_size()

        hm_layer = self.conn_layer + 1
        tr_w = self.tr_manager.get_width(hm_layer, "sig")

        def hm(wtype: MOSWireType, idx: int) -> TrackID:
            return TrackID(hm_layer, self.get_track_index(ridx, wtype, "sig", idx), tr_w)

        self.add_pin("inp", self.connect_to_tracks(in1.g, hm(MOSWireType.G, 0)))
        self.add_pin("inn", self.connect_to_tracks(in2.g, hm(MOSWireType.G, 1)))
        self.add_pin("vb", self.connect_to_tracks(tail.g, hm(MOSWireType.G, 2)))
        self.connect_to_tracks([tail.d, in1.s, in2.s], hm(MOSWireType.DS, 0))
        self.add_pin("outn", self.connect_to_tracks(in1.d, hm(MOSWireType.DS, 1)))
        self.add_pin("outp", self.connect_to_tracks(in2.d, hm(MOSWireType.DS, 2)))

        xr = self.bound_box.xh
        vss = self.connect_to_tracks(
            tail.s, self.get_track_id(ridx, False, "sup"), track_lower=0, track_upper=xr
        )
        self.add_pin("VSS", vss)

        row = self.get_row_info(ridx)
        self.sch_params = dict(
            lch=self.place_info.lch,
            w_in=w_in or row.width,
            w_tail=w_tail or row.width,
            th=row.threshold,
            seg_in=seg_in,
            seg_tail=seg_tail,
        )
