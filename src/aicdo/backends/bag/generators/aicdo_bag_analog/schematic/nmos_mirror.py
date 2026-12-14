# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.

from typing import Any, Dict

import os

import pkg_resources

from bag.design.database import ModuleDB
from bag.design.module import Module
from bag.util.immutable import Param


# noinspection PyPep8Naming
class aicdo_bag_analog__nmos_mirror(Module):
    """NMOS current mirror: diode-connected reference XR (iin) and output XO (iout)."""

    yaml_file = pkg_resources.resource_filename(
        __name__, os.path.join("netlist_info", "nmos_mirror.yaml")
    )

    def __init__(self, database: ModuleDB, params: Param, **kwargs: Any) -> None:
        Module.__init__(self, self.yaml_file, database, params, **kwargs)

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            lch="channel length in resolution units.",
            w="NMOS width in resolution units.",
            th="NMOS threshold flavor.",
            seg_ref="reference device segments.",
            seg_out="output device segments (mirror ratio = seg_out / seg_ref).",
        )

    def design(self, lch: int, w: int, th: str, seg_ref: int, seg_out: int) -> None:
        self.instances["XR"].design(w=w, lch=lch, seg=seg_ref, intent=th, stack=1)
        self.instances["XO"].design(w=w, lch=lch, seg=seg_out, intent=th, stack=1)
        self.reconnect_instance_terminal("XR", "g", "iin")
        self.reconnect_instance_terminal("XO", "g", "iin")
