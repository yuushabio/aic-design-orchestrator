# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.

from typing import Any, Dict

import os

import pkg_resources

from bag.design.database import ModuleDB
from bag.design.module import Module
from bag.util.immutable import Param


# noinspection PyPep8Naming
class aicdo_bag_analog__diff_pair(Module):
    """NMOS differential pair with an NMOS tail current source (open drains outp/outn)."""

    yaml_file = pkg_resources.resource_filename(
        __name__, os.path.join("netlist_info", "diff_pair.yaml")
    )

    def __init__(self, database: ModuleDB, params: Param, **kwargs: Any) -> None:
        Module.__init__(self, self.yaml_file, database, params, **kwargs)

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            lch="channel length in resolution units.",
            w_in="input pair width in resolution units.",
            w_tail="tail width in resolution units.",
            th="NMOS threshold flavor.",
            seg_in="input pair segments per device.",
            seg_tail="tail segments.",
        )

    def design(
        self, lch: int, w_in: int, w_tail: int, th: str, seg_in: int, seg_tail: int
    ) -> None:
        for name, w, seg, net in (
            ("XT", w_tail, seg_tail, "vb"),
            ("XINP", w_in, seg_in, "inp"),
            ("XINN", w_in, seg_in, "inn"),
        ):
            self.instances[name].design(w=w, lch=lch, seg=seg, intent=th, stack=1)
            self.reconnect_instance_terminal(name, "g", net)
