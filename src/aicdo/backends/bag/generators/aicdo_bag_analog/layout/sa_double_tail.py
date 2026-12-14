# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.
# Style follows bag3_digital's InvCore (Apache-2.0, Blue Cheetah Analog Design Inc.).

"""Double-tail latched sense amplifier (Schinkel et al., ISSCC 2007)."""

from typing import Any, Dict, Optional, Type

from bag.design.database import ModuleDB
from bag.design.module import Module
from bag.layout.template import TemplateDB
from bag.util.immutable import Param
from xbase.layout.enum import MOSWireType
from xbase.layout.mos.base import MOSBase, MOSBasePlaceInfo

from ._util import place_row, route_nets, row_cols

G, DS = MOSWireType.G, MOSWireType.DS


class DoubleTailSACore(MOSBase):
    """Double-tail sense amplifier, three rows: 0 NMOS first stage, 1 NMOS second stage, 2 PMOS.

    First stage (row 0, PMOS precharge in row 2): NMOS pair XINP / XINN (gates inp, inn) on the
    tail XT1 (gate clk); the first-stage outputs dip / din are precharged to VDD by XRP1 / XRP2
    (gate clk).  Second stage: cross-coupled inverters (NMOS XLN1 / XLN2 in row 1, PMOS XLP1 /
    XLP2 in row 2) between outp / outn, PMOS tail XT2 (gate clkb) to VDD, NMOS intermediate
    devices XMP / XMN (gates dip / din, row 1) pulling outp / outn to VSS, and NMOS reset devices
    XRS1 / XRS2 (gate clkb, row 1).  inp > inn gives outp high.

    Row 0 needs 3 `sig` wires below (gates inp, clk, inn) and 3 above (tail node, dip, din).  Row 1
    needs 5 below (dip, din, outn, outp, clkb) and 2 above (outp, outn).  Row 2 needs 4 below (clk,
    clkb, outn, outp) and 5 above (dip, din, second-stage tail node, outp, outn) plus the VDD rail.
    Pins: inp, inn, outp, outn, clk, clkb, VDD, VSS.
    """

    def __init__(self, temp_db: TemplateDB, params: Param, **kwargs: Any) -> None:
        MOSBase.__init__(self, temp_db, params, **kwargs)

    @classmethod
    def get_schematic_class(cls) -> Optional[Type[Module]]:
        # noinspection PyTypeChecker
        return ModuleDB.get_schematic_class("aicdo_bag_analog", "sa_double_tail")

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            pinfo="The MOSBasePlaceInfo object (rows: nch, nch, pch).",
            seg_in="first-stage input pair segments per device.",
            seg_t1="first-stage tail (XT1) segments.",
            seg_pre="first-stage precharge PMOS (XRP1, XRP2) segments per device.",
            seg_mid="NMOS intermediate devices (XMP, XMN) segments per device.",
            seg_ln="latch NMOS (XLN1, XLN2) segments per device.",
            seg_lp="latch PMOS (XLP1, XLP2) segments per device.",
            seg_rs="NMOS reset devices (XRS1, XRS2) segments per device.",
            seg_t2="second-stage PMOS tail (XT2) segments.",
        )

    @classmethod
    def get_default_param_values(cls) -> Dict[str, Any]:
        return dict()

    def draw_layout(self) -> None:
        pinfo = MOSBasePlaceInfo.make_place_info(self.grid, self.params["pinfo"])
        self.draw_base(pinfo)
        p = self.params
        r0, r1, r2 = 0, 1, 2

        # left to right; the second stage is mirrored around the centre (outp side on the left)
        row0 = [("XINP", p["seg_in"]), ("XT1", p["seg_t1"]), ("XINN", p["seg_in"])]
        row1 = [
            ("XRS1", p["seg_rs"]), ("XMP", p["seg_mid"]), ("XLN1", p["seg_ln"]),
            ("XLN2", p["seg_ln"]), ("XMN", p["seg_mid"]), ("XRS2", p["seg_rs"]),
        ]  # fmt: skip
        row2 = [
            ("XRP1", p["seg_pre"]), ("XLP1", p["seg_lp"]), ("XT2", p["seg_t2"]),
            ("XLP2", p["seg_lp"]), ("XRP2", p["seg_pre"]),
        ]  # fmt: skip
        ncols = max(row_cols(self, [s for _, s in r]) for r in (row0, row1, row2))
        a = place_row(self, r0, row0, ncols)
        b = place_row(self, r1, row1, ncols)
        c = place_row(self, r2, row2, ncols)
        self.set_mos_size(ncols)

        nets = route_nets(
            self,
            {
                # first stage
                "tail1": [(r0, DS, 0, [a["XT1"].d, a["XINP"].s, a["XINN"].s])],
                "inp": [(r0, G, 0, [a["XINP"].g])],
                "inn": [(r0, G, 2, [a["XINN"].g])],
                "dip": [(r0, DS, 1, [a["XINP"].d]), (r1, G, 0, [b["XMP"].g]),
                        (r2, DS, 0, [c["XRP1"].d])],
                "din": [(r0, DS, 2, [a["XINN"].d]), (r1, G, 1, [b["XMN"].g]),
                        (r2, DS, 1, [c["XRP2"].d])],
                "clk": [(r0, G, 1, [a["XT1"].g]), (r2, G, 0, [c["XRP1"].g, c["XRP2"].g])],
                # second stage
                "outp": [(r1, DS, 0, [b["XMP"].d, b["XLN1"].d, b["XRS1"].d]),
                         (r1, G, 3, [b["XLN2"].g]), (r2, G, 3, [c["XLP2"].g]),
                         (r2, DS, 3, [c["XLP1"].d])],
                "outn": [(r1, DS, 1, [b["XMN"].d, b["XLN2"].d, b["XRS2"].d]),
                         (r1, G, 2, [b["XLN1"].g]), (r2, G, 2, [c["XLP1"].g]),
                         (r2, DS, 4, [c["XLP2"].d])],
                "clkb": [(r1, G, 4, [b["XRS1"].g, b["XRS2"].g]), (r2, G, 1, [c["XT2"].g])],
                "tail2": [(r2, DS, 2, [c["XT2"].d, c["XLP1"].s, c["XLP2"].s])],
            },
        )  # fmt: skip
        for net in ("inp", "inn", "outp", "outn", "clk", "clkb"):
            self.add_pin(net, nets[net])

        xr = self.bound_box.xh
        vss0 = self.connect_to_tracks(
            a["XT1"].s, self.get_track_id(r0, False, "sup"), track_lower=0, track_upper=xr
        )
        vss1 = self.connect_to_tracks(
            [b[n].s for n in ("XRS1", "XMP", "XLN1", "XLN2", "XMN", "XRS2")],
            self.get_track_id(r1, False, "sup"),
            track_lower=0,
            track_upper=xr,
        )
        vdd = self.connect_to_tracks(
            [c["XRP1"].s, c["XRP2"].s, c["XT2"].s],
            self.get_track_id(r2, True, "sup"),
            track_lower=0,
            track_upper=xr,
        )
        self.add_pin("VSS", vss0)
        self.add_pin("VSS", vss1)
        self.add_pin("VDD", vdd)

        rn0, rn1, rp = self.get_row_info(r0), self.get_row_info(r1), self.get_row_info(r2)
        self.sch_params = dict(
            lch=self.place_info.lch,
            w_n1=rn0.width,
            w_n2=rn1.width,
            w_p=rp.width,
            th_n=rn0.threshold,
            th_p=rp.threshold,
            seg_in=p["seg_in"],
            seg_t1=p["seg_t1"],
            seg_pre=p["seg_pre"],
            seg_mid=p["seg_mid"],
            seg_ln=p["seg_ln"],
            seg_lp=p["seg_lp"],
            seg_rs=p["seg_rs"],
            seg_t2=p["seg_t2"],
        )
