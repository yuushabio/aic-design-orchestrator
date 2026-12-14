# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.
# Style follows bag3_digital's InvCore (Apache-2.0, Blue Cheetah Analog Design Inc.).

"""NMOS common-source amplifier with a PMOS load."""

from typing import Any, Dict, Optional, Type

from bag.design.database import ModuleDB
from bag.design.module import Module
from bag.layout.routing.base import TrackID
from bag.layout.template import TemplateDB
from bag.util.immutable import Param
from xbase.layout.enum import MOSWireType
from xbase.layout.mos.base import MOSBase, MOSBasePlaceInfo

from ._util import hm_vm_join


class CSAmpCore(MOSBase):
    """Common-source amplifier: NMOS (gate `in`) under a PMOS load (gate `vb`, or on `out`).

    Row 0 is the NMOS, row 1 the PMOS (rows as in bag3_digital's inverter specs).  Pins: in, out,
    vb (not with `diode_load`), VDD, VSS.
    """

    def __init__(self, temp_db: TemplateDB, params: Param, **kwargs: Any) -> None:
        MOSBase.__init__(self, temp_db, params, **kwargs)

    @classmethod
    def get_schematic_class(cls) -> Optional[Type[Module]]:
        # noinspection PyTypeChecker
        return ModuleDB.get_schematic_class("aicdo_bag_analog", "cs_amp")

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            pinfo="The MOSBasePlaceInfo object (row 0 nch, row 1 pch).",
            seg_n="NMOS segments (fingers).",
            seg_p="PMOS segments (fingers).",
            w_n="NMOS width, 0 for the row width.",
            w_p="PMOS width, 0 for the row width.",
            diode_load="True for a diode-connected PMOS load (gate on out; no vb pin).",
        )

    @classmethod
    def get_default_param_values(cls) -> Dict[str, Any]:
        return dict(w_n=0, w_p=0, diode_load=False)

    def draw_layout(self) -> None:
        pinfo = MOSBasePlaceInfo.make_place_info(self.grid, self.params["pinfo"])
        self.draw_base(pinfo)

        seg_n: int = self.params["seg_n"]
        seg_p: int = self.params["seg_p"]
        w_n: int = self.params["w_n"]
        w_p: int = self.params["w_p"]
        diode: bool = self.params["diode_load"]
        ridx_n, ridx_p = 0, 1

        nports = self.add_mos(ridx_n, 0, seg_n, w=w_n)
        pports = self.add_mos(ridx_p, 0, seg_p, w=w_p)
        self.set_mos_size()

        hm_layer = self.conn_layer + 1
        tr_w = self.tr_manager.get_width(hm_layer, "sig")

        def sig(ridx: int, wtype: MOSWireType) -> TrackID:
            return TrackID(hm_layer, self.get_track_index(ridx, wtype, "sig", 0), tr_w)

        gate_n = self.connect_to_tracks(nports.g, sig(ridx_n, MOSWireType.G))
        out_n = self.connect_to_tracks(nports.d, sig(ridx_n, MOSWireType.DS))
        gate_p = self.connect_to_tracks(pports.g, sig(ridx_p, MOSWireType.G))
        out_p = self.connect_to_tracks(pports.d, sig(ridx_p, MOSWireType.DS))

        self.add_pin("in", gate_n)
        if diode:
            out = hm_vm_join(self, [out_n, out_p, gate_p])
        else:
            self.add_pin("vb", gate_p)
            out = hm_vm_join(self, [out_n, out_p])
        self.add_pin("out", out)

        xr = self.bound_box.xh
        vss = self.connect_to_tracks(
            nports.s, self.get_track_id(ridx_n, False, "sup"), track_lower=0, track_upper=xr
        )
        vdd = self.connect_to_tracks(
            pports.s, self.get_track_id(ridx_p, True, "sup"), track_lower=0, track_upper=xr
        )
        self.add_pin("VSS", vss)
        self.add_pin("VDD", vdd)

        rn = self.get_row_info(ridx_n)
        rp = self.get_row_info(ridx_p)
        self.sch_params = dict(
            lch=self.place_info.lch,
            w_n=w_n or rn.width,
            w_p=w_p or rp.width,
            th_n=rn.threshold,
            th_p=rp.threshold,
            seg_n=seg_n,
            seg_p=seg_p,
            diode_load=diode,
        )
