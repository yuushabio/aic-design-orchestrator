# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.

from typing import Any, Dict

import os

import pkg_resources

from bag.design.database import ModuleDB
from bag.design.module import Module
from bag.util.immutable import Param


# noinspection PyPep8Naming
class aicdo_bag_analog__nmos_device(Module):
    """One NMOS transistor with its own D, G, S and B pins."""

    yaml_file = pkg_resources.resource_filename(
        __name__, os.path.join("netlist_info", "nmos_device.yaml")
    )

    def __init__(self, database: ModuleDB, params: Param, **kwargs: Any) -> None:
        Module.__init__(self, self.yaml_file, database, params, **kwargs)

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            lch="channel length in resolution units.",
            w="width per finger in resolution units.",
            th="threshold flavor.",
            seg="fingers (segments).",
        )

    def design(self, lch: int, w: int, th: str, seg: int) -> None:
        self.instances["XM"].design(w=w, lch=lch, seg=seg, intent=th, stack=1)
        self.reconnect_instance_terminal("XM", "g", "G")
