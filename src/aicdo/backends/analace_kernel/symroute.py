"""Router symmetry for the `analace-kernel` route: the placer's published symmetry as the
ATLAS router options ``symmetric_cells`` / ``symmetric_nets`` / ``symmetry_axis``.

``route_symmetry`` is ``none`` (default; no symmetry on the request) or ``placer`` (hand the
router the `PlacementSymmetry` of the placement being routed). Pure functions, no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Any

from aicdo.ir.physical import PlacementSymmetry

MODES = ("none", "placer")
#: the router options the published symmetry maps onto
OPTION_KEYS = ("symmetric_cells", "symmetric_nets", "symmetry_axis")
_SUPPLY = re.compile(r"^(a|d)?(vdd|vss|gnd|vcc|vee|ground)\w*$|^0$", re.IGNORECASE)


class SymmetryModeError(ValueError):
    """``route_symmetry`` is not one of `MODES`."""


def mode_of(options: Mapping[str, Any], settings: Mapping[str, Any]) -> str:
    """The route symmetry mode: the request option, else the backend setting, else ``none``."""
    for source in (options, settings):
        raw = source.get("route_symmetry")
        if raw not in (None, ""):
            mode = str(raw).strip().lower()
            if mode not in MODES:
                raise SymmetryModeError(f"route_symmetry={raw!r} is not one of {', '.join(MODES)}")
            return mode
    return "none"


def is_supply(name: str) -> bool:
    return bool(_SUPPLY.match(name.strip()))


@dataclass
class SymmetryPlan:
    """What is handed to the router, and why some of it is not."""

    cells: list[list[str]] = field(default_factory=list)
    nets: list[list[str]] = field(default_factory=list)
    axis: float | None = None
    messages: list[str] = field(default_factory=list)

    def options(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.cells:
            out["symmetric_cells"] = self.cells
        if self.nets:
            out["symmetric_nets"] = self.nets
        if self.axis is not None:
            out["symmetry_axis"] = self.axis
        return out

    def summary(self) -> dict[str, Any]:
        return {
            "symmetric_cells": self.cells,
            "symmetric_nets": self.nets,
            "symmetry_axis": self.axis,
        }


def plan(
    sym: PlacementSymmetry,
    cell_of: Callable[[str], str | None],
    offset_um: float = 0.0,
    supply: Collection[str] = (),
) -> SymmetryPlan:
    """The router's symmetry from the placer's.

    ``cell_of`` maps a device name to its cell in the kernel design (None: not there);
    ``offset_um`` is subtracted from the axis (the placement's origin to the design's);
    ``supply`` lists further nets ATLAS must not pair. Dropped entries are warnings.
    """
    out = SymmetryPlan()
    if sym.axis_orientation != "vertical":
        out.messages.append(
            f"warning: the placement's symmetry axis is {sym.axis_orientation}; ATLAS takes a "
            "vertical axis only: symmetry not passed"
        )
        return out
    if sym.axis_um is not None:
        out.axis = round(sym.axis_um - offset_um, 6)
    # cells: pairs of cell names, a cell on the axis as (a, a)
    seen: set[str] = set()
    dropped: list[str] = []
    entries = [(a, b) for a, b in sym.device_pairs] + [(d, d) for d in sym.self_devices]
    for a, b in entries:
        ca, cb = cell_of(a), cell_of(b)
        if ca is None or cb is None:
            dropped.append(f"{a}/{b} (no cell)")
        elif ca == cb and a != b:
            dropped.append(f"{a}/{b} (one cell {ca})")
        elif a == b and [ca, ca] in out.cells:
            continue  # several devices of one cell on the axis
        elif ca in seen or cb in seen:
            dropped.append(f"{a}/{b} (cell already paired)")
        else:
            seen.update((ca, cb))
            out.cells.append([ca, cb])
    if dropped:
        out.messages.append(
            f"warning: {len(dropped)} device symmetry entr(ies) not passed: " + ", ".join(dropped)
        )
    # nets: ATLAS rejects a net in two pairs, a net paired with itself and supply nets
    bad = {n.lower() for n in supply}
    taken: set[str] = set()
    dropped = []
    for a, b in sym.net_pairs:
        if a == b:
            dropped.append(f"{a}/{b} (a net with itself)")
        elif is_supply(a) or is_supply(b) or a.lower() in bad or b.lower() in bad:
            dropped.append(f"{a}/{b} (supply net)")
        elif a in taken or b in taken:
            dropped.append(f"{a}/{b} (net already paired)")
        else:
            taken.update((a, b))
            out.nets.append([a, b])
    if dropped:
        out.messages.append(
            f"warning: {len(dropped)} net pair(s) not passed to ATLAS: " + ", ".join(dropped)
        )
    return out


def counts(p: SymmetryPlan) -> dict[str, int]:
    return {
        "route_symmetry_cell_pairs": len(p.cells),
        "route_symmetry_net_pairs": len(p.nets),
        "route_symmetry_axis_set": int(p.axis is not None),
    }
