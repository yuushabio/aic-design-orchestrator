# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.
# Style follows bag3_digital's InvCore (Apache-2.0, Blue Cheetah Analog Design Inc.).

"""NMOS current mirror."""

from typing import Any, Dict, Optional, Type

from bag.design.database import ModuleDB
from bag.design.module import Module
from bag.layout.routing.base import TrackID
from bag.layout.template import TemplateDB
from bag.util.immutable import Param
from xbase.layout.enum import MOSWireType
from xbase.layout.mos.base import MOSBase, MOSBasePlaceInfo

from ._util import hm_vm_join, nearest_vm_track


class NMOSMirrorCore(MOSBase):
    """NMOS mirror in one NMOS row: reference (diode, `iin`) then output (`iout`), sources on VSS.

    Needs one `sig` wire below the row (the gates) and two above it (`iin` drain, `iout` drain),
    see the specs.  Pins: iin, iout, VSS.
    """

    def __init__(self, temp_db: TemplateDB, params: Param, **kwargs: Any) -> None:
        MOSBase.__init__(self, temp_db, params, **kwargs)

    @classmethod
    def get_schematic_class(cls) -> Optional[Type[Module]]:
        # noinspection PyTypeChecker
        return ModuleDB.get_schematic_class("aicdo_bag_analog", "nmos_mirror")

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            pinfo="The MOSBasePlaceInfo object (one nch row).",
            seg_ref="reference device segments.",
            seg_out="output device segments (mirror ratio = seg_out / seg_ref).",
            w="device width, 0 for the row width.",
        )

    @classmethod
    def get_default_param_values(cls) -> Dict[str, Any]:
        return dict(w=0)

    def draw_layout(self) -> None:
        pinfo = MOSBasePlaceInfo.make_place_info(self.grid, self.params["pinfo"])
        self.draw_base(pinfo)

        seg_ref: int = self.params["seg_ref"]
        seg_out: int = self.params["seg_out"]
        w: int = self.params["w"]
        ridx = 0

        ref = self.add_mos(ridx, 0, seg_ref, w=w)
        out = self.add_mos(ridx, seg_ref + self.min_sep_col, seg_out, w=w)
        self.set_mos_size()

        hm_layer = self.conn_layer + 1
        tr_w = self.tr_manager.get_width(hm_layer, "sig")

        def hm(wtype: MOSWireType, idx: int) -> TrackID:
            return TrackID(hm_layer, self.get_track_index(ridx, wtype, "sig", idx), tr_w)

        gates = self.connect_to_tracks([ref.g, out.g], hm(MOSWireType.G, 0))
        d_ref = self.connect_to_tracks(ref.d, hm(MOSWireType.DS, 0))
        d_out = self.connect_to_tracks(out.d, hm(MOSWireType.DS, 1))
        iin = hm_vm_join(self, [gates, d_ref], nearest_vm_track(self, int(ref.d.middle)))
        self.add_pin("iin", iin)
        self.add_pin("iout", d_out)

        xr = self.bound_box.xh
        vss = self.connect_to_tracks(
            [ref.s, out.s], self.get_track_id(ridx, False, "sup"), track_lower=0, track_upper=xr
        )
        self.add_pin("VSS", vss)

        row = self.get_row_info(ridx)
        self.sch_params = dict(
            lch=self.place_info.lch,
            w=w or row.width,
            th=row.threshold,
            seg_ref=seg_ref,
            seg_out=seg_out,
        )
