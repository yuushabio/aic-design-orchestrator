# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.
# Style follows bag3_digital's InvCore (Apache-2.0, Blue Cheetah Analog Design Inc.).

"""StrongARM latch comparator."""

from typing import Any, Dict, Optional, Type

from bag.design.database import ModuleDB
from bag.design.module import Module
from bag.layout.template import TemplateDB
from bag.util.immutable import Param
from xbase.layout.enum import MOSWireType
from xbase.layout.mos.base import MOSBase, MOSBasePlaceInfo

from ._util import place_row, route_nets, row_cols

G, DS = MOSWireType.G, MOSWireType.DS


class StrongARMCore(MOSBase):
    """StrongARM latch comparator, two rows: 0 NMOS, 1 PMOS.

    NMOS tail XT (gate clk) to VSS, input pair XINP / XINN (gates inp, inn) from the tail node to
    the internal nodes dip / din, cross-coupled NMOS XLN1 / XLN2 stacked on dip / din (XLN1:
    drain outn, gate outp, source dip), cross-coupled PMOS XLP1 / XLP2 to VDD, and PMOS reset
    devices (gate clk, source VDD) on dip, din, outp and outn.  inp > inn gives outp high; both
    outputs are high in reset (clk low).

    Row 0 needs 5 `sig` wires below (gates outp, inp, clk, inn, outn) and 5 above (dip, tail node,
    din, outn, outp).  Row 1 needs 3 below (clk, outp, outn) and 4 above (dip, din, outp, outn)
    plus the VDD rail.  Pins: inp, inn, outp, outn, clk, VDD, VSS.
    """

    def __init__(self, temp_db: TemplateDB, params: Param, **kwargs: Any) -> None:
        MOSBase.__init__(self, temp_db, params, **kwargs)

    @classmethod
    def get_schematic_class(cls) -> Optional[Type[Module]]:
        # noinspection PyTypeChecker
        return ModuleDB.get_schematic_class("aicdo_bag_analog", "comp_strongarm")

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            pinfo="The MOSBasePlaceInfo object (rows: nch, pch).",
            seg_in="input pair segments per device.",
            seg_tail="clocked tail (XT) segments.",
            seg_ln="latch NMOS (XLN1, XLN2) segments per device.",
            seg_lp="latch PMOS (XLP1, XLP2) segments per device.",
            seg_rst="PMOS reset devices (four, on dip, din, outp, outn) segments per device.",
        )

    @classmethod
    def get_default_param_values(cls) -> Dict[str, Any]:
        return dict()

    def draw_layout(self) -> None:
        pinfo = MOSBasePlaceInfo.make_place_info(self.grid, self.params["pinfo"])
        self.draw_base(pinfo)
        p = self.params
        r0, r1 = 0, 1

        # left to right; the outn side (XLN1, XLP1) is on the left, the outp side on the right
        row0 = [
            ("XLN1", p["seg_ln"]), ("XINP", p["seg_in"]), ("XT", p["seg_tail"]),
            ("XINN", p["seg_in"]), ("XLN2", p["seg_ln"]),
        ]  # fmt: skip
        row1 = [
            ("XRO1", p["seg_rst"]), ("XLP1", p["seg_lp"]), ("XRD1", p["seg_rst"]),
            ("XRD2", p["seg_rst"]), ("XLP2", p["seg_lp"]), ("XRO2", p["seg_rst"]),
        ]  # fmt: skip
        ncols = max(row_cols(self, [s for _, s in r]) for r in (row0, row1))
        a = place_row(self, r0, row0, ncols)
        b = place_row(self, r1, row1, ncols)
        self.set_mos_size(ncols)

        nets = route_nets(
            self,
            {
                "inp": [(r0, G, 1, [a["XINP"].g])],
                "inn": [(r0, G, 3, [a["XINN"].g])],
                "tail": [(r0, DS, 1, [a["XT"].d, a["XINP"].s, a["XINN"].s])],
                "dip": [(r0, DS, 0, [a["XINP"].d, a["XLN1"].s]), (r1, DS, 0, [b["XRD1"].d])],
                "din": [(r0, DS, 2, [a["XINN"].d, a["XLN2"].s]), (r1, DS, 1, [b["XRD2"].d])],
                "clk": [(r0, G, 2, [a["XT"].g]),
                        (r1, G, 0, [b[n].g for n in ("XRO1", "XRD1", "XRD2", "XRO2")])],
                "outp": [(r0, DS, 4, [a["XLN2"].d]), (r0, G, 0, [a["XLN1"].g]),
                         (r1, G, 1, [b["XLP1"].g]), (r1, DS, 2, [b["XLP2"].d, b["XRO2"].d])],
                "outn": [(r0, DS, 3, [a["XLN1"].d]), (r0, G, 4, [a["XLN2"].g]),
                         (r1, G, 2, [b["XLP2"].g]), (r1, DS, 3, [b["XLP1"].d, b["XRO1"].d])],
            },
        )  # fmt: skip
        for net in ("inp", "inn", "outp", "outn", "clk"):
            self.add_pin(net, nets[net])

        xr = self.bound_box.xh
        vss = self.connect_to_tracks(
            a["XT"].s, self.get_track_id(r0, False, "sup"), track_lower=0, track_upper=xr
        )
        vdd = self.connect_to_tracks(
            [d.s for d in b.values()],
            self.get_track_id(r1, True, "sup"),
            track_lower=0,
            track_upper=xr,
        )
        self.add_pin("VSS", vss)
        self.add_pin("VDD", vdd)

        rn, rp = self.get_row_info(r0), self.get_row_info(r1)
        self.sch_params = dict(
            lch=self.place_info.lch,
            w_n=rn.width,
            w_p=rp.width,
            th_n=rn.threshold,
            th_p=rp.threshold,
            seg_in=p["seg_in"],
            seg_tail=p["seg_tail"],
            seg_ln=p["seg_ln"],
            seg_lp=p["seg_lp"],
            seg_rst=p["seg_rst"],
        )
