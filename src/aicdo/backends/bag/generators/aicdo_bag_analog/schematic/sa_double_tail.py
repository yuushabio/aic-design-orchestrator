# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.

from typing import Any, Dict

import os

import pkg_resources

from bag.design.database import ModuleDB
from bag.design.module import Module
from bag.util.immutable import Param


# noinspection PyPep8Naming
class aicdo_bag_analog__sa_double_tail(Module):
    """Double-tail latched sense amplifier (Schinkel et al.): see layout/sa_double_tail.py."""

    yaml_file = pkg_resources.resource_filename(
        __name__, os.path.join("netlist_info", "sa_double_tail.yaml")
    )

    def __init__(self, database: ModuleDB, params: Param, **kwargs: Any) -> None:
        Module.__init__(self, self.yaml_file, database, params, **kwargs)

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            lch="channel length in resolution units.",
            w_n1="first-stage NMOS width (row 0).",
            w_n2="second-stage NMOS width (row 1).",
            w_p="PMOS width.",
            th_n="NMOS threshold flavor.",
            th_p="PMOS threshold flavor.",
            seg_in="input pair segments per device.",
            seg_t1="first-stage tail segments.",
            seg_pre="precharge PMOS segments per device.",
            seg_mid="intermediate NMOS segments per device.",
            seg_ln="latch NMOS segments per device.",
            seg_lp="latch PMOS segments per device.",
            seg_rs="NMOS reset segments per device.",
            seg_t2="second-stage PMOS tail segments.",
        )

    def design(
        self,
        lch: int,
        w_n1: int,
        w_n2: int,
        w_p: int,
        th_n: str,
        th_p: str,
        seg_in: int,
        seg_t1: int,
        seg_pre: int,
        seg_mid: int,
        seg_ln: int,
        seg_lp: int,
        seg_rs: int,
        seg_t2: int,
    ) -> None:
        # connections come from the netlist info; sizing resets each gate, so reconnect it
        for name, w, seg, th, gate in (
            ("XT1", w_n1, seg_t1, th_n, "clk"),
            ("XINP", w_n1, seg_in, th_n, "inp"),
            ("XINN", w_n1, seg_in, th_n, "inn"),
            ("XRP1", w_p, seg_pre, th_p, "clk"),
            ("XRP2", w_p, seg_pre, th_p, "clk"),
            ("XMP", w_n2, seg_mid, th_n, "dip"),
            ("XMN", w_n2, seg_mid, th_n, "din"),
            ("XLN1", w_n2, seg_ln, th_n, "outn"),
            ("XLN2", w_n2, seg_ln, th_n, "outp"),
            ("XRS1", w_n2, seg_rs, th_n, "clkb"),
            ("XRS2", w_n2, seg_rs, th_n, "clkb"),
            ("XT2", w_p, seg_t2, th_p, "clkb"),
            ("XLP1", w_p, seg_lp, th_p, "outn"),
            ("XLP2", w_p, seg_lp, th_p, "outp"),
        ):
            self.instances[name].design(w=w, lch=lch, seg=seg, intent=th, stack=1)
            self.reconnect_instance_terminal(name, "g", gate)
