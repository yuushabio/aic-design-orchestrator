"""BAG's netlist dialect for the generic converter (`aicdo.ir.netlist_convert`).

BAG writes CDL: its primitive subcircuits (`nmos4_standard`, `pmos4_standard`, ...) are defined in
the file as wrappers around the PDK models (IHP: `sg13_lv_nmos` with `l=l w='w*nf' ng=nf`), then
sized wrapper subcircuits, then the top cell. On IHP the converter resolves everything from the
file itself; the dialect only says how to recognise the netlist and, for sky130, that the s8 model
names of BAG's primitives (`nshort`, `pshort`) stand for the PDK's `sky130_fd_pr__` devices (BAG
writes l and w in micrometres there: `l=l*1.0e6`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from aicdo.ir.netlist_convert import NetlistDialect, PrimitiveDef

_PRIMITIVE_SUBCKT = re.compile(r"^\s*\.subckt\s+[np]mos4_\w+", re.IGNORECASE | re.MULTILINE)
_S8_MODEL = re.compile(r"\s(?:nshort|pshort)\s", re.IGNORECASE)

_SKY130 = {
    "nshort": PrimitiveDef("sky130_fd_pr__nfet_01v8", length_unit=1e-6, w_total=False),
    "pshort": PrimitiveDef("sky130_fd_pr__pfet_01v8", length_unit=1e-6, w_total=False),
}


class BagDialect(NetlistDialect):
    name = "bag"
    description = "BAG CDL: primitive wrapper subcircuits (nmos4_*, pmos4_*) around the PDK models"

    def recognises(self, text: str) -> bool:
        return bool(_PRIMITIVE_SUBCKT.search(text))

    def pdk_hint(self, text: str) -> str | None:
        return "sky130A" if _S8_MODEL.search(text) else None

    def primitives(self, pdk: str) -> Mapping[str, PrimitiveDef]:
        return _SKY130 if pdk == "sky130A" else {}

    def ignored_directives(self) -> tuple[str, ...]:
        # BAG's sky130 netlist starts with the include of its Calibre setup
        return (r"\.include\s+\S*calibre_setup/\S+",)


BAG_DIALECT = BagDialect()
