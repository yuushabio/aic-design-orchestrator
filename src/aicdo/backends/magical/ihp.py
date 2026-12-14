"""IHP SG13G2 view of the per-PDK MAGICAL profiles (`profiles.py`).

Kept for the IHP-only names (`anaroute_tech(tech)`, `router_options(tech)`, ...); everything is
delegated to the generic functions with the IHP profile.
"""

from __future__ import annotations

from typing import Any

from aicdo.backends.magical import profiles
from aicdo.ir.physical import Tech

IHP_PDK = profiles.IHP.pdk
#: Routing layers Anaroute may use: Metal1 (pins) .. Metal5; the thick TopMetal layers are left out.
ANAROUTE_LAYERS = profiles.ANAROUTE_LAYERS
OD_LAYER = profiles.IHP.od_layer  # Anaroute's "OD" (active area) layer
GRID_STEP_NM = profiles.IHP.grid_step_nm  # Anaroute grid: every Metal1 pin (>= 0.16 um) has a line
MASTERSLICE = profiles.IHP.masterslice  # Anaroute treats LEF layer 0 specially
BASE_CUT = profiles.IHP.base_cut
MIN_AREA_UM2 = profiles.IHP.min_area_um2


def is_ihp(tech: Tech | dict[str, Any]) -> bool:
    name = tech.get("name") if isinstance(tech, dict) else tech.name
    return str(name) == IHP_PDK


def anaroute_tech(tech: Tech, layers: int = ANAROUTE_LAYERS) -> Tech:
    return profiles.anaroute_tech(tech, profiles.IHP, layers)


def router_options(tech: Tech) -> dict[str, Any]:
    return profiles.router_options(tech, profiles.IHP)


def simple_tech_text(tech: Tech) -> str:
    return profiles.simple_tech_text(tech, profiles.IHP)
