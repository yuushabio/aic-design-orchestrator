# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.

from typing import Any, Dict

import os

import pkg_resources

from bag.design.database import ModuleDB
from bag.design.module import Module
from bag.util.immutable import Param


# noinspection PyPep8Naming
class aicdo_bag_analog__ota_5t(Module):
    """5-transistor OTA: NMOS pair, PMOS mirror load (XLD diode side, XLO output), NMOS tail."""

    yaml_file = pkg_resources.resource_filename(
        __name__, os.path.join("netlist_info", "ota_5t.yaml")
    )

    def __init__(self, database: ModuleDB, params: Param, **kwargs: Any) -> None:
        Module.__init__(self, self.yaml_file, database, params, **kwargs)

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            lch="channel length in resolution units.",
            w_in="input pair width in resolution units.",
            w_tail="tail width in resolution units.",
            w_load="PMOS load width in resolution units.",
            th_n="NMOS threshold flavor.",
            th_p="PMOS threshold flavor.",
            seg_in="input pair segments per device.",
            seg_tail="tail segments.",
            seg_load="PMOS mirror segments per device.",
        )

    def design(
        self,
        lch: int,
        w_in: int,
        w_tail: int,
        w_load: int,
        th_n: str,
        th_p: str,
        seg_in: int,
        seg_tail: int,
        seg_load: int,
    ) -> None:
        for name, w, seg, th in (
            ("XT", w_tail, seg_tail, th_n),
            ("XINP", w_in, seg_in, th_n),
            ("XINN", w_in, seg_in, th_n),
            ("XLD", w_load, seg_load, th_p),
            ("XLO", w_load, seg_load, th_p),
        ):
            self.instances[name].design(w=w, lch=lch, seg=seg, intent=th, stack=1)
        for name, net in (
            ("XT", "vb"),
            ("XINP", "inp"),
            ("XINN", "inn"),
            ("XLD", "d1"),
            ("XLO", "d1"),
        ):
            self.reconnect_instance_terminal(name, "g", net)
