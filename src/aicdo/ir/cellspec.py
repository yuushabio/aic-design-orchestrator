"""Generator input: a netlist plus layout constraints."""

from __future__ import annotations

from collections.abc import Container
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from aicdo.ir.netlist import Netlist


class PlacementStyle(StrEnum):
    NONE = "none"
    LINEAR = "linear"
    COMMON_CENTROID = "common_centroid"
    INTERDIGITATED = "interdigitated"


class SymmetryPair(BaseModel):
    a: str
    b: str
    axis: str = "vertical"


class SymmetryGroup(BaseModel):
    """One symmetry axis: the pairs mirrored about it and the instances centred on it. A placer
    that takes several axes (IdeaPlaceEx: one .sym group each) places every group about its own."""

    pairs: list[SymmetryPair] = Field(default_factory=list)
    self_symmetric: list[str] = Field(default_factory=list)


class MatchingGroup(BaseModel):
    """Devices placed together. `style` is the composer that builds them as one cell (none: only
    kept adjacent by a placer). `path` is the subcircuit instance path (`a/b`) the devices live
    in; empty is the top level."""

    name: str = ""
    devices: list[str]
    style: PlacementStyle = PlacementStyle.NONE
    path: str = ""


def matching_group_notes(
    constraints: Constraints | None, *, styles: Container[PlacementStyle], path: bool
) -> list[str]:
    """Warnings for the matching groups a backend cannot honour: a composer style outside
    `styles`, or a subcircuit `path` when `path` is False."""
    out: list[str] = []
    for i, g in enumerate(constraints.matching_groups if constraints else []):
        label = g.name or f"#{i + 1} ({', '.join(g.devices)})"
        if g.style not in styles:
            out.append(
                f"warning: matching group {label}: composer style {g.style.value} is not "
                "supported by this backend (the devices are grouped without it)"
            )
        if g.path and not path:
            out.append(
                f"warning: matching group {label}: subcircuit path {g.path!r} is ignored "
                "(device names are matched flat)"
            )
    return out


def matching_group_errors(groups: list[MatchingGroup]) -> list[str]:
    """Why the matching groups are not valid as written: a group needs at least 2 distinct devices,
    and a device may be in one group only (per subcircuit path)."""
    out: list[str] = []
    seen: dict[tuple[str, str], str] = {}
    for i, g in enumerate(groups):
        label = g.name or f"#{i + 1}"
        devs = list(dict.fromkeys(g.devices))
        if len(devs) < 2:
            out.append(f"matching group {label}: needs at least 2 devices")
        path = g.path.strip().strip("/")
        for d in devs:
            if (path, d) in seen:
                where = f" in {path}" if path else ""
                out.append(
                    f"matching group {label}: device {d}{where} is already in group "
                    f"{seen[(path, d)]}"
                )
            else:
                seen[(path, d)] = label
    return out


class Alignment(BaseModel):
    """Devices whose `edge` (or centre line) must share one coordinate."""

    devices: list[str]
    edge: Literal["left", "right", "bottom", "top", "center_x", "center_y"] = "bottom"


class Ordering(BaseModel):
    """Devices in sequence along an axis, without overlapping in that axis."""

    devices: list[str]
    direction: Literal["left_to_right", "bottom_to_top"] = "left_to_right"


class FixedPosition(BaseModel):
    """A device pinned to a lower-left position (micrometres, so it is tech independent)."""

    device: str
    x_um: float
    y_um: float
    orient: str | None = None


class Boundary(BaseModel):
    """Maximum placement area (micrometres), anchored at the origin."""

    width_um: float = Field(gt=0)
    height_um: float = Field(gt=0)


class SymmetricNets(BaseModel):
    """Two nets that must be routed mirror-symmetrically (differential pairs)."""

    net_a: str
    net_b: str
    axis: str = "vertical"


class NetConstraint(BaseModel):
    """Routing constraints of one net, for any router: a wire width (micrometres, e.g. a wide
    supply or current-carrying net) and a range of routing layers (names of the tech)."""

    net: str
    width_um: float | None = Field(default=None, gt=0, description="Wire width of the net (um)")
    min_layer: str | None = Field(default=None, description="Lowest routing layer for its wires")
    max_layer: str | None = Field(default=None, description="Highest routing layer for its wires")


class Constraints(BaseModel):
    symmetry_pairs: list[SymmetryPair] = Field(default_factory=list)
    self_symmetric: list[str] = Field(
        default_factory=list,
        description="Instances that must sit on the symmetry axis (self-symmetric cells; not "
        "in a symmetry pair)",
    )
    symmetry_groups: list[SymmetryGroup] = Field(
        default_factory=list,
        description="Symmetry axes of a placer that takes several (one entry per axis). Empty: "
        "symmetry_pairs / self_symmetric form the one group. A producer fills both (the flat "
        "fields as the union) for consumers that read only those",
    )
    matching_groups: list[MatchingGroup] = Field(default_factory=list)
    aspect_ratio: float | None = Field(default=None, gt=0, description="Target width / height")
    aspect_tolerance: float = Field(default=0.1, ge=0, description="Relative aspect slack")
    alignment: list[Alignment] = Field(default_factory=list)
    ordering: list[Ordering] = Field(default_factory=list)
    fixed: list[FixedPosition] = Field(default_factory=list)
    boundary: Boundary | None = None
    symmetric_nets: list[SymmetricNets] = Field(default_factory=list)
    self_symmetric_nets: list[str] = Field(
        default_factory=list,
        description="Nets whose routing must be mirror-symmetric about the symmetry axis itself "
        "(a tail net shared by both halves of a differential pair)",
    )
    net_constraints: list[NetConstraint] = Field(
        default_factory=list, description="Per-net wire width and layer range"
    )

    def is_empty(self) -> bool:
        return not self.model_dump(exclude_defaults=True)


class CellSpec(BaseModel):
    """Either an inline `netlist` or a `netlist_path` reference (plus `top` subckt name)."""

    name: str
    pdk: str
    netlist: Netlist | None = None
    netlist_path: str | None = None
    top: str | None = None
    constraints: Constraints = Field(default_factory=Constraints)
