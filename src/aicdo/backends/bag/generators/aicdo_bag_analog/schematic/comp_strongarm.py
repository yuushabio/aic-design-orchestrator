# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.

from typing import Any, Dict

import os

import pkg_resources

from bag.design.database import ModuleDB
from bag.design.module import Module
from bag.util.immutable import Param


# noinspection PyPep8Naming
class aicdo_bag_analog__comp_strongarm(Module):
    """StrongARM latch comparator: see layout/comp_strongarm.py."""

    yaml_file = pkg_resources.resource_filename(
        __name__, os.path.join("netlist_info", "comp_strongarm.yaml")
    )

    def __init__(self, database: ModuleDB, params: Param, **kwargs: Any) -> None:
        Module.__init__(self, self.yaml_file, database, params, **kwargs)

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            lch="channel length in resolution units.",
            w_n="NMOS width.",
            w_p="PMOS width.",
            th_n="NMOS threshold flavor.",
            th_p="PMOS threshold flavor.",
            seg_in="input pair segments per device.",
            seg_tail="clocked tail segments.",
            seg_ln="latch NMOS segments per device.",
            seg_lp="latch PMOS segments per device.",
            seg_rst="PMOS reset segments per device.",
        )

    def design(
        self,
        lch: int,
        w_n: int,
        w_p: int,
        th_n: str,
        th_p: str,
        seg_in: int,
        seg_tail: int,
        seg_ln: int,
        seg_lp: int,
        seg_rst: int,
    ) -> None:
        # connections come from the netlist info; sizing resets each gate, so reconnect it
        for name, w, seg, th, gate in (
            ("XT", w_n, seg_tail, th_n, "clk"),
            ("XINP", w_n, seg_in, th_n, "inp"),
            ("XINN", w_n, seg_in, th_n, "inn"),
            ("XLN1", w_n, seg_ln, th_n, "outp"),
            ("XLN2", w_n, seg_ln, th_n, "outn"),
            ("XLP1", w_p, seg_lp, th_p, "outp"),
            ("XLP2", w_p, seg_lp, th_p, "outn"),
            ("XRD1", w_p, seg_rst, th_p, "clk"),
            ("XRD2", w_p, seg_rst, th_p, "clk"),
            ("XRO1", w_p, seg_rst, th_p, "clk"),
            ("XRO2", w_p, seg_rst, th_p, "clk"),
        ):
            self.instances[name].design(w=w, lch=lch, seg=seg, intent=th, stack=1)
            self.reconnect_instance_terminal(name, "g", gate)
