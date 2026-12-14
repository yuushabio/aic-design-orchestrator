# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.

from typing import Any, Dict

import os

import pkg_resources

from bag.design.database import ModuleDB
from bag.design.module import Module
from bag.util.immutable import Param


# noinspection PyPep8Naming
class aicdo_bag_analog__cs_amp(Module):
    """NMOS common-source amplifier with a PMOS load (current source or diode)."""

    yaml_file = pkg_resources.resource_filename(
        __name__, os.path.join("netlist_info", "cs_amp.yaml")
    )

    def __init__(self, database: ModuleDB, params: Param, **kwargs: Any) -> None:
        Module.__init__(self, self.yaml_file, database, params, **kwargs)

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            lch="channel length in resolution units.",
            w_n="NMOS width in resolution units.",
            w_p="PMOS width in resolution units.",
            th_n="NMOS threshold flavor.",
            th_p="PMOS threshold flavor.",
            seg_n="NMOS segments (fingers).",
            seg_p="PMOS segments (fingers).",
            diode_load="True for a diode-connected PMOS load (gate on out; no vb pin).",
        )

    @classmethod
    def get_default_param_values(cls) -> Dict[str, Any]:
        return dict(diode_load=False)

    def design(
        self,
        lch: int,
        w_n: int,
        w_p: int,
        th_n: str,
        th_p: str,
        seg_n: int,
        seg_p: int,
        diode_load: bool,
    ) -> None:
        self.instances["XN"].design(w=w_n, lch=lch, seg=seg_n, intent=th_n, stack=1)
        self.instances["XP"].design(w=w_p, lch=lch, seg=seg_p, intent=th_p, stack=1)
        self.reconnect_instance_terminal("XN", "g", "in")
        if diode_load:
            self.reconnect_instance_terminal("XP", "g", "out")
            self.remove_pin("vb")
        else:
            self.reconnect_instance_terminal("XP", "g", "vb")
