"""Plugin kinds: what a plugin consumes and produces, and the stage it belongs to."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel

from aicdo.ir.cellspec import Constraints
from aicdo.ir.netlist import Netlist
from aicdo.ir.physical import Placement, PlacementProblem, Routing, RoutingProblem


@dataclass(frozen=True)
class PluginKind:
    """One kind of plugin.

    `request_model` / `result_model` are the pydantic models the plugin's method takes and
    returns. `method` is the plugin method to call; with `takes_options` it is called as
    `method(request, options, ctx)`, otherwise `method(request, ctx)` (the options are then
    available as `ctx.options`). `stage` is the flow stage the kind belongs to (or None).
    Entry points of kind `X` live in the group `aicdo.<X>s`.
    """

    name: str
    request_model: type[BaseModel]
    result_model: type[BaseModel]
    stage: str | None
    summary: str
    method: str = "run"
    takes_options: bool = True

    @property
    def entry_point_group(self) -> str:
        return f"aicdo.{self.name}s"


_KINDS: dict[str, PluginKind] = {}


def register_kind(kind: PluginKind, replace: bool = False) -> PluginKind:
    """Add a plugin kind (e.g. a `legalizer`). Existing names need `replace=True`."""
    if kind.name in _KINDS and not replace:
        raise ValueError(f"plugin kind {kind.name!r} is already registered")
    _KINDS[kind.name] = kind
    return kind


def get_kind(name: str) -> PluginKind:
    try:
        return _KINDS[name]
    except KeyError:
        raise KeyError(f"unknown plugin kind {name!r}; known: {', '.join(_KINDS)}") from None


def list_kinds() -> list[PluginKind]:
    return list(_KINDS.values())


PLACER = register_kind(
    PluginKind(
        "placer",
        PlacementProblem,
        Placement,
        "placing",
        "Place the instances of a PlacementProblem",
        method="place",
    )
)
ROUTER = register_kind(
    PluginKind(
        "router",
        RoutingProblem,
        Routing,
        "routing",
        "Route the nets of a RoutingProblem",
        method="route",
    )
)
CONSTRAINT_FINDER = register_kind(
    PluginKind(
        "constraint_finder",
        Netlist,
        Constraints,
        "netlist",
        "Find layout constraints (symmetry, matching) in a netlist",
        method="find",
        takes_options=False,
    )
)
