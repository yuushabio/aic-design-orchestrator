"""BAG_prim nmos4_standard: IHP sg13_lv_nmos (netlist model set in netlist_setup)."""

from typing import Any

from bag.design.module import MosModuleBase
from bag.design.database import ModuleDB
from bag.util.immutable import Param


# noinspection PyPep8Naming
class BAG_prim__nmos4_standard(MosModuleBase):
    def __init__(self, database: ModuleDB, params: Param, **kwargs: Any) -> None:
        MosModuleBase.__init__(self, '', database, params, **kwargs)
