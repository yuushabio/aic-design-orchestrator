# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.
# Style follows bag3_digital's InvCore (Apache-2.0, Blue Cheetah Analog Design Inc.).

"""5-transistor OTA: NMOS input pair, PMOS current-mirror load, NMOS tail source."""

from typing import Any, Dict, Optional, Type

from bag.design.database import ModuleDB
from bag.design.module import Module
from bag.layout.routing.base import TrackID
from bag.layout.template import TemplateDB
from bag.util.immutable import Param
from xbase.layout.enum import MOSWireType
from xbase.layout.mos.base import MOSBase, MOSBasePlaceInfo

from ._util import hm_vm_join, nearest_vm_track


class OTA5TCore(MOSBase):
    """5T OTA.  Row 0 (NMOS): tail | input+ | input-; row 1 (PMOS): mirror diode | mirror output.

    Needs 3 `sig` wires in row 0's bottom group (gates inp, inn, vb) and in its top group
    (drains: tail node, d1, out), and 1 below / 2 above in the PMOS row (see the specs).
    Pins: inp, inn, vb, out, VDD, VSS.
    """

    def __init__(self, temp_db: TemplateDB, params: Param, **kwargs: Any) -> None:
        MOSBase.__init__(self, temp_db, params, **kwargs)

    @classmethod
    def get_schematic_class(cls) -> Optional[Type[Module]]:
        # noinspection PyTypeChecker
        return ModuleDB.get_schematic_class("aicdo_bag_analog", "ota_5t")

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            pinfo="The MOSBasePlaceInfo object (row 0 nch, row 1 pch).",
            seg_in="input pair segments per device.",
            seg_tail="tail segments.",
            seg_load="PMOS mirror segments per device.",
            w_in="input pair width, 0 for the NMOS row width.",
            w_tail="tail width, 0 for the NMOS row width.",
            w_load="PMOS mirror width, 0 for the PMOS row width.",
        )

    @classmethod
    def get_default_param_values(cls) -> Dict[str, Any]:
        return dict(w_in=0, w_tail=0, w_load=0)

    def draw_layout(self) -> None:
        pinfo = MOSBasePlaceInfo.make_place_info(self.grid, self.params["pinfo"])
        self.draw_base(pinfo)

        seg_in: int = self.params["seg_in"]
        seg_tail: int = self.params["seg_tail"]
        seg_load: int = self.params["seg_load"]
        w_in: int = self.params["w_in"]
        w_tail: int = self.params["w_tail"]
        w_load: int = self.params["w_load"]
        rn, rp = 0, 1
        sep = self.min_sep_col

        # placement: NMOS row tail, M1 (inp), M2 (inn); PMOS row mirror diode side, output side
        c_in1 = seg_tail + sep
        c_in2 = c_in1 + seg_in + sep
        tail = self.add_mos(rn, 0, seg_tail, w=w_tail)
        in1 = self.add_mos(rn, c_in1, seg_in, w=w_in)
        in2 = self.add_mos(rn, c_in2, seg_in, w=w_in)
        c_ld2 = seg_load + sep
        ld1 = self.add_mos(rp, 0, seg_load, w=w_load)
        ld2 = self.add_mos(rp, c_ld2, seg_load, w=w_load)
        self.set_mos_size()

        hm_layer = self.conn_layer + 1
        tr_w = self.tr_manager.get_width(hm_layer, "sig")

        def hm(ridx: int, wtype: MOSWireType, idx: int) -> TrackID:
            return TrackID(hm_layer, self.get_track_index(ridx, wtype, "sig", idx), tr_w)

        # NMOS row: gates below the devices (inp, inn, vb), drain/source nodes above
        g_inp = self.connect_to_tracks(in1.g, hm(rn, MOSWireType.G, 0))
        g_inn = self.connect_to_tracks(in2.g, hm(rn, MOSWireType.G, 1))
        g_vb = self.connect_to_tracks(tail.g, hm(rn, MOSWireType.G, 2))
        n_tail = self.connect_to_tracks([tail.d, in1.s, in2.s], hm(rn, MOSWireType.DS, 0))
        n_d1 = self.connect_to_tracks(in1.d, hm(rn, MOSWireType.DS, 1))
        n_out = self.connect_to_tracks(in2.d, hm(rn, MOSWireType.DS, 2))
        del n_tail

        # PMOS row: mirror gates (d1) below, drains above
        p_g = self.connect_to_tracks([ld1.g, ld2.g], hm(rp, MOSWireType.G, 0))
        p_d1 = self.connect_to_tracks(ld1.d, hm(rp, MOSWireType.DS, 0))
        p_out = self.connect_to_tracks(ld2.d, hm(rp, MOSWireType.DS, 1))

        # vertical straps: d1 near the diode device, out near the output device
        vm_layer = hm_layer + 1
        t_d1 = nearest_vm_track(self, int(ld1.d.middle))
        t_out = nearest_vm_track(self, int(ld2.d.middle))
        if t_out <= t_d1 + 1:
            t_out = t_d1 + 2
        hm_vm_join(self, [n_d1, p_g, p_d1], t_d1)
        out = hm_vm_join(self, [n_out, p_out], t_out)
        del vm_layer

        self.add_pin("inp", g_inp)
        self.add_pin("inn", g_inn)
        self.add_pin("vb", g_vb)
        self.add_pin("out", out)

        xr = self.bound_box.xh
        vss = self.connect_to_tracks(
            tail.s, self.get_track_id(rn, False, "sup"), track_lower=0, track_upper=xr
        )
        vdd = self.connect_to_tracks(
            [ld1.s, ld2.s], self.get_track_id(rp, True, "sup"), track_lower=0, track_upper=xr
        )
        self.add_pin("VSS", vss)
        self.add_pin("VDD", vdd)

        row_n = self.get_row_info(rn)
        row_p = self.get_row_info(rp)
        self.sch_params = dict(
            lch=self.place_info.lch,
            w_in=w_in or row_n.width,
            w_tail=w_tail or row_n.width,
            w_load=w_load or row_p.width,
            th_n=row_n.threshold,
            th_p=row_p.threshold,
            seg_in=seg_in,
            seg_tail=seg_tail,
            seg_load=seg_load,
        )
