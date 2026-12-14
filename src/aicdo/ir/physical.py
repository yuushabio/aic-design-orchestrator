"""Neutral physical IR: what placers and routers exchange.

Everything is integer database units (dbu, see `Tech.dbu_per_um`) unless a field name says
`_um`. All models are plain pydantic, so `model_dump(mode="json")` is the wire format and
`export_schemas()` gives the JSON schemas.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from aicdo.ir.backendname import BackendName
from aicdo.ir.cellspec import Constraints
from aicdo.ir.geometry import Point

if TYPE_CHECKING:
    from aicdo.pdks.model import PdkDescriptor

Orient = Literal["R0", "R90", "R180", "R270", "MX", "MY", "MXR90", "MYR90"]
ORIENTS: tuple[str, ...] = ("R0", "R90", "R180", "R270", "MX", "MY", "MXR90", "MYR90")
NetKind = Literal["signal", "power", "ground"]


# ------------------------------------------------------------------ geometry


class Rect(BaseModel):
    x1: int
    y1: int
    x2: int
    y2: int

    @property
    def width(self) -> int:
        return self.x2 - self.x1

    @property
    def height(self) -> int:
        return self.y2 - self.y1

    @property
    def cx2(self) -> int:
        """Twice the centre x (keeps it an integer)."""
        return self.x1 + self.x2

    @property
    def cy2(self) -> int:
        return self.y1 + self.y2

    def center(self) -> tuple[float, float]:
        return (self.x1 + self.x2) / 2, (self.y1 + self.y2) / 2

    def overlap_area(self, other: Rect) -> int:
        w = min(self.x2, other.x2) - max(self.x1, other.x1)
        h = min(self.y2, other.y2) - max(self.y1, other.y1)
        return w * h if w > 0 and h > 0 else 0

    def touches(self, other: Rect) -> bool:
        """Overlap or share an edge/corner."""
        return (
            self.x1 <= other.x2
            and other.x1 <= self.x2
            and self.y1 <= other.y2
            and other.y1 <= self.y2
        )

    def union(self, other: Rect) -> Rect:
        return Rect(
            x1=min(self.x1, other.x1),
            y1=min(self.y1, other.y1),
            x2=max(self.x2, other.x2),
            y2=max(self.y2, other.y2),
        )

    def translated(self, dx: int, dy: int) -> Rect:
        return Rect(x1=self.x1 + dx, y1=self.y1 + dy, x2=self.x2 + dx, y2=self.y2 + dy)


class LayerRect(BaseModel):
    layer: str = Field(description="Tech layer name")
    rect: Rect


def _apply(orient: str, x: int, y: int) -> tuple[int, int]:
    if orient == "R0":
        return x, y
    if orient == "R90":
        return -y, x
    if orient == "R180":
        return -x, -y
    if orient == "R270":
        return y, -x
    if orient == "MX":
        return x, -y
    if orient == "MY":
        return -x, y
    if orient == "MXR90":  # mirror about the x axis, then rotate by 90
        return y, x
    if orient == "MYR90":
        return -y, -x
    raise ValueError(f"unknown orientation {orient!r}")


def oriented_size(orient: str, width: int, height: int) -> tuple[int, int]:
    """Width and height of a block bbox after the orientation."""
    return (height, width) if orient in ("R90", "R270", "MXR90", "MYR90") else (width, height)


def transform_rect(r: Rect, orient: str, width: int, height: int, x: int, y: int) -> Rect:
    """Rect in block coordinates (bbox 0,0..width,height) -> placed coordinates.

    The orientation is applied about the block origin, then the result is shifted so the
    transformed block bbox has its lower-left corner at (x, y).
    """
    corners = [_apply(orient, px, py) for px, py in ((0, 0), (width, height))]
    ox = min(c[0] for c in corners)
    oy = min(c[1] for c in corners)
    a = _apply(orient, r.x1, r.y1)
    b = _apply(orient, r.x2, r.y2)
    return Rect(
        x1=min(a[0], b[0]) - ox + x,
        y1=min(a[1], b[1]) - oy + y,
        x2=max(a[0], b[0]) - ox + x,
        y2=max(a[1], b[1]) - oy + y,
    )


# ------------------------------------------------------------------ tech


class SpacingTable(BaseModel):
    """Width- and parallel-run-dependent spacing of a layer (LEF SPACINGTABLE), dbu.

    `rows` are `(width, [spacing per run length])`: the spacing applies when the wider of the two
    shapes is at least `width` wide and the parallel run is at least the run length of the column.
    """

    run_lengths: list[int] = Field(default_factory=list)
    rows: list[tuple[int, list[int]]] = Field(default_factory=list)

    def spacing(self, width: int, run: int | None = None) -> int:
        """Spacing for a shape `width` wide; `run=None` means the longest run (conservative)."""
        best = 0
        for w, vals in self.rows:
            if w <= width and vals:
                col = len(vals) - 1
                if run is not None:
                    col = max(
                        (k for k, r in enumerate(self.run_lengths[: len(vals)]) if r <= run),
                        default=0,
                    )
                best = vals[col]
        return best


class RoutingLayer(BaseModel):
    name: str
    gds_layer: int
    gds_datatype: int = 0
    direction: Literal["horizontal", "vertical"]
    pitch: int = Field(description="Pitch as given first in the tech LEF (dbu)")
    track_pitch: int = Field(
        description="Distance between adjacent tracks (dbu): LEF y pitch for horizontal layers, "
        "x pitch for vertical ones"
    )
    width: int
    spacing: int
    offset: int = 0
    pin_datatype: int | None = None
    min_area: int = Field(0, description="Minimum shape area (dbu^2), 0 if unknown")
    spacing_table: SpacingTable | None = Field(
        None, description="Width-dependent spacing (wide metal), None when the tech has none"
    )
    max_width: int = Field(0, description="Maximum wire width (dbu), 0 if unknown")
    min_cut_width: int = Field(
        0, description="Wires at least this wide need two cuts per via (dbu), 0 if no rule"
    )

    def spacing_for(self, width: int, run: int | None = None) -> int:
        """Minimum spacing to a shape of this layer `width` wide (never below `spacing`)."""
        wide = self.spacing_table.spacing(width, run) if self.spacing_table else 0
        return max(self.spacing, wide)


class ViaDef(BaseModel):
    """A cut layer between two routing layers."""

    name: str
    lower: str = Field(description="Routing layer below")
    upper: str = Field(description="Routing layer above")
    gds_layer: int
    gds_datatype: int = 0
    cut_width: int | None = None
    cut_spacing: int | None = None
    enclosure_lower: int | None = None
    enclosure_upper: int | None = None
    endcap_lower: int | None = Field(
        None, description="Enclosure by the lower layer at the line ends (second LEF value)"
    )
    endcap_upper: int | None = Field(
        None, description="Enclosure by the upper layer at the line ends (second LEF value)"
    )


class LayerRef(BaseModel):
    name: str
    gds_layer: int
    gds_datatype: int = 0


class Tech(BaseModel):
    name: str
    dbu_per_um: int = 1000
    manufacturing_grid: int = 1
    layers: list[RoutingLayer] = Field(default_factory=list, description="Bottom to top")
    vias: list[ViaDef] = Field(default_factory=list)
    boundary_layer: LayerRef | None = None
    label_datatype: int = Field(25, description="Datatype of the label (text) purpose")
    label_ports_only: bool = Field(
        False, description="Label only the circuit's ports, not every net"
    )
    well_spacing: int | None = Field(
        None, description="Minimum well-to-well spacing (dbu), None when the PDK gives none"
    )
    mock: bool = Field(False, description="Mock PDK: results are not manufacturable")

    def layer(self, name: str) -> RoutingLayer:
        for lay in self.layers:
            if lay.name == name:
                return lay
        raise KeyError(f"tech {self.name!r} has no routing layer {name!r}")

    def layer_index(self, name: str) -> int:
        for i, lay in enumerate(self.layers):
            if lay.name == name:
                return i
        raise KeyError(f"tech {self.name!r} has no routing layer {name!r}")

    def via_between(self, lower: str, upper: str) -> ViaDef | None:
        for v in self.vias:
            if v.lower == lower and v.upper == upper:
                return v
        return None

    def um(self, dbu: int | float) -> float:
        return dbu / self.dbu_per_um

    def to_dbu(self, um: float) -> int:
        return round(um * self.dbu_per_um)

    def snap(self, dbu: int | float) -> int:
        """Round to the manufacturing grid."""
        g = max(self.manufacturing_grid, 1)
        return int(round(dbu / g)) * g


# ------------------------------------------------------------------ blocks


class Pin(BaseModel):
    name: str
    shapes: list[LayerRect] = Field(default_factory=list)
    direction: Literal["input", "output", "inout"] | None = None
    use: NetKind = "signal"


def _default_orients() -> list[Orient]:
    return ["R0", "MX", "MY", "R180"]


class Block(BaseModel):
    """A placeable cell abstract: bbox from (0, 0), pins and obstructions in block coordinates."""

    name: str
    width: int
    height: int
    pins: list[Pin] = Field(default_factory=list)
    obstructions: list[LayerRect] = Field(default_factory=list)
    orientations: list[Orient] = Field(default_factory=lambda: _default_orients())
    gds_path: str | None = Field(None, description="Source GDS of the cell")
    cell: str | None = Field(None, description="Cell name inside gds_path")

    def pin(self, name: str) -> Pin | None:
        for p in self.pins:
            if p.name == name:
                return p
        return None


Abstract = Block


class InstanceDef(BaseModel):
    name: str
    block: str = Field(description="Key into PlacementProblem.blocks")
    params: dict[str, float | int | str] = Field(
        default_factory=dict, description="Device parameters (w, l, nf, ...), informational"
    )


class PinRef(BaseModel):
    instance: str
    pin: str


class Net(BaseModel):
    name: str
    pins: list[PinRef] = Field(default_factory=list)
    kind: NetKind = "signal"


class PlacementProblem(BaseModel):
    name: str = ""
    tech: Tech
    blocks: dict[str, Block]
    instances: list[InstanceDef]
    nets: list[Net] = Field(default_factory=list)
    constraints: Constraints = Field(default_factory=Constraints)
    region: Rect | None = Field(None, description="Placement region; None means unbounded")
    spacing: int = Field(0, description="Minimum gap between instance bboxes (dbu)")

    def block_of(self, instance: str) -> Block:
        for i in self.instances:
            if i.name == instance:
                return self.blocks[i.block]
        raise KeyError(f"unknown instance {instance!r}")


class PlacedInstance(BaseModel):
    name: str
    x: int = Field(description="Lower-left x of the placed (oriented) bbox")
    y: int
    orient: Orient = "R0"


class PlacementGroup(BaseModel):
    """Several netlist devices a backend placed as one cell (an AICL ``XM1_XM2``, an ALIGN
    differential-pair primitive).

    ``resolved`` says whether ``Placement.placements`` holds per-device entries for the members
    (``method``: ``exact`` = the backend reports them, ``split`` = derived by splitting the group
    on a scratch copy; positions are then ordered and abut but ignore shared diffusion) or only
    the group itself (``unresolved``; a consumer that needs per-device positions refuses it, or
    estimates them when asked).
    """

    name: str
    devices: list[str]
    x: int
    y: int
    w: int = 0
    h: int = 0
    orient: Orient = "R0"
    resolved: bool = False
    method: Literal["exact", "split", "unresolved"] = "unresolved"


class PlacementSource(BaseModel):
    """Where a `Placement` came from and how its entries map to the netlist's devices."""

    backend: BackendName
    pdk: str | None = None
    cell: str | None = None
    dbu_per_um: int = Field(1000, description="Database units per um of x, y, sizes")
    origin: str = "lower-left of each instance's oriented box"
    devices: dict[str, str] = Field(
        default_factory=dict, description="netlist device -> the placements entry holding it"
    )
    sizes: dict[str, tuple[int, int]] = Field(
        default_factory=dict, description="placements entry -> (w, h) of the backend's box (dbu)"
    )
    cells: dict[str, str] = Field(
        default_factory=dict,
        description="placements entry -> the GDS cell the backend drew for it, for a producer "
        "whose device library has several variants of a cell (ALIGN: X1_Y2 vs X2_Y1)",
    )
    groups: list[PlacementGroup] = Field(default_factory=list)
    shapes_checked: bool = Field(
        False,
        description="The producer keeps the device *shapes* apart (AICL's placer on library "
        "abstracts); a consumer checks overlaps on the shape boxes, not on the producer's "
        "margin boxes",
    )
    notes: list[str] = Field(default_factory=list)

    @property
    def per_device(self) -> bool:
        """True when every netlist device has an entry of its own."""
        return all(g.resolved for g in self.groups)


class PlacementSymmetry(BaseModel):
    """The symmetry a placer built into a placement (tool-neutral), for a router to honour.

    The axis is a line in the placement's own coordinates (um, the origin of `placements`).
    Names are the placement problem's instance and net names. A placer that has no symmetry
    publishes none (`Placement.symmetry` is None).
    """

    axis_orientation: Literal["vertical", "horizontal"] = "vertical"
    axis_um: float | None = Field(
        None, description="Axis position (um) in the placement's coordinates; None: not known"
    )
    device_pairs: list[tuple[str, str]] = Field(
        default_factory=list, description="Mirrored instance pairs"
    )
    self_devices: list[str] = Field(
        default_factory=list, description="Instances symmetric about the axis themselves"
    )
    net_pairs: list[tuple[str, str]] = Field(
        default_factory=list, description="Net pairs the device pairs imply"
    )
    self_nets: list[str] = Field(default_factory=list, description="Self-symmetric nets")
    selection: dict[str, Any] | None = Field(
        None,
        description="Several roots: which one the axis above belongs to, what of it "
        "was dropped (pairs that do not mirror) and the roots left out",
    )
    groups: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Per symmetry root: its pairs, self cells and own axis (nm)",
    )
    self_padding: str | None = Field(
        None,
        description="IdeaPlaceEx: 'centred' when self-symmetric cells split their x grid padding "
        "equally (None: not reported, e.g. older placements)",
    )
    notes: list[str] = Field(default_factory=list)


class Placement(BaseModel):
    placements: list[PlacedInstance] = Field(default_factory=list)
    metrics: dict[str, float | int | str] = Field(default_factory=dict)
    messages: list[str] = Field(default_factory=list)
    source: PlacementSource | None = Field(
        None, description="Backend, PDK and netlist-device mapping (placement handoff)"
    )
    symmetry: PlacementSymmetry | None = Field(
        None, description="Symmetry the placer published (axis, pairs), for a router"
    )

    def by_name(self) -> dict[str, PlacedInstance]:
        return {p.name: p for p in self.placements}


def placed_rect(block: Block, pl: PlacedInstance) -> Rect:
    return transform_rect(
        Rect(x1=0, y1=0, x2=block.width, y2=block.height),
        pl.orient,
        block.width,
        block.height,
        pl.x,
        pl.y,
    )


# ------------------------------------------------------------------ routing


class PlacedBlock(BaseModel):
    """An instance placed in the layout, with pins and obstructions in layout coordinates."""

    name: str
    block: str
    x: int
    y: int
    orient: Orient = "R0"
    bbox: Rect
    pins: list[Pin] = Field(default_factory=list)
    obstructions: list[LayerRect] = Field(default_factory=list)


class RoutingNet(BaseModel):
    name: str
    pins: list[PinRef] = Field(default_factory=list)
    kind: NetKind = "signal"
    width: int | None = Field(None, description="Wire width override (dbu)")
    min_layer: str | None = None
    max_layer: str | None = None
    symmetric_with: str | None = Field(None, description="Name of the mirrored partner net")
    self_symmetric: bool = Field(
        False, description="The net's own routing must be mirror-symmetric about the axis"
    )


class SymmetryAxis(BaseModel):
    """Axis of the placement's symmetry: a vertical line `x = position` (left/right mirror) or a
    horizontal line `y = position`. `position` is in dbu and may be a half dbu."""

    orientation: Literal["vertical", "horizontal"] = "vertical"
    position: float

    def mirror(self, x: int, y: int) -> tuple[int, int]:
        if self.orientation == "vertical":
            return round(2 * self.position - x), y
        return x, round(2 * self.position - y)


class RoutingProblem(BaseModel):
    name: str = ""
    tech: Tech
    instances: list[PlacedBlock]
    nets: list[RoutingNet]
    region: Rect
    obstructions: list[LayerRect] = Field(default_factory=list)
    symmetry_axis: SymmetryAxis | None = Field(
        None, description="Symmetry axis of the placement (from its symmetry pairs), if any"
    )
    notes: list[str] = Field(
        default_factory=list,
        description="Constraints the problem could not state (unknown net, inconsistent axis, "
        "...); a router reports them with its result",
    )

    def instance(self, name: str) -> PlacedBlock | None:
        for i in self.instances:
            if i.name == name:
                return i
        return None

    def pin_shapes(self, ref: PinRef) -> list[LayerRect]:
        inst = self.instance(ref.instance)
        if inst is None:
            return []
        for p in inst.pins:
            if p.name == ref.pin:
                return p.shapes
        return []


class Wire(BaseModel):
    net: str
    layer: str
    points: list[Point] = Field(description="Centre-line, Manhattan segments")
    width: int


class ViaInst(BaseModel):
    net: str
    via: str = Field(description="ViaDef name")
    x: int
    y: int
    landing_layer: str | None = Field(None, description="Layer where the pin encloses the cut")


def pin_encloses_via(pin: Rect, layer: str, via: ViaDef, x: int, y: int) -> bool:
    """Whether the pin itself provides cut enclosure along and across its long axis."""
    if not via.cut_width or layer not in (via.lower, via.upper):
        return False
    upper = layer == via.upper
    side = via.enclosure_upper if upper else via.enclosure_lower
    if side is None:
        return False
    endcap = via.endcap_upper if upper else via.endcap_lower
    along = max(side, endcap if endcap is not None else 50)
    ex, ey = (along, side) if pin.width >= pin.height else (side, along)
    lo = via.cut_width // 2
    hi = via.cut_width - lo
    return (
        pin.x1 <= x - lo - ex
        and x + hi + ex <= pin.x2
        and pin.y1 <= y - lo - ey
        and y + hi + ey <= pin.y2
    )


class Routing(BaseModel):
    wires: list[Wire] = Field(default_factory=list)
    vias: list[ViaInst] = Field(default_factory=list)
    shapes: list[LayerRect] = Field(
        default_factory=list,
        description="Final metal and cut geometry when the router draws it itself (layer = a "
        "routing layer or a via name); written as is instead of expanding wires and vias",
    )
    unrouted: list[str] = Field(default_factory=list)
    metrics: dict[str, float | int | str] = Field(default_factory=dict)
    messages: list[str] = Field(default_factory=list)


def build_routing_problem(
    problem: PlacementProblem,
    placement: Placement,
    net_constraints: dict[str, RoutingNet] | None = None,
    margin: int = 0,
    constraints: Constraints | None = None,
) -> RoutingProblem:
    """Turn a solved placement into a routing problem (pins and obstructions in place).

    `margin` grows the routing region around the placed bbox. The per-net settings (width,
    layer range, symmetric partner, self-symmetry) come from `constraints` (default: the
    problem's own `constraints`: `net_constraints`, `symmetric_nets`, `self_symmetric_nets`);
    `net_constraints` overrides them by net name. The symmetry axis is derived from the placed
    symmetry pairs; what could not be stated goes to `RoutingProblem.notes`.
    """
    placed = placement.by_name()
    out: list[PlacedBlock] = []
    region: Rect | None = None
    for inst in problem.instances:
        pl = placed.get(inst.name)
        if pl is None:
            continue
        blk = problem.blocks[inst.block]
        bbox = placed_rect(blk, pl)

        def mv(r: Rect, blk: Block = blk, pl: PlacedInstance = pl) -> Rect:
            return transform_rect(r, pl.orient, blk.width, blk.height, pl.x, pl.y)

        out.append(
            PlacedBlock(
                name=inst.name,
                block=inst.block,
                x=pl.x,
                y=pl.y,
                orient=pl.orient,
                bbox=bbox,
                pins=[
                    Pin(
                        name=p.name,
                        direction=p.direction,
                        use=p.use,
                        shapes=[LayerRect(layer=s.layer, rect=mv(s.rect)) for s in p.shapes],
                    )
                    for p in blk.pins
                ],
                obstructions=[LayerRect(layer=o.layer, rect=mv(o.rect)) for o in blk.obstructions],
            )
        )
        region = bbox if region is None else region.union(bbox)
    if region is None:
        region = Rect(x1=0, y1=0, x2=0, y2=0)
    region = Rect(
        x1=region.x1 - margin, y1=region.y1 - margin, x2=region.x2 + margin, y2=region.y2 + margin
    )
    notes: list[str] = []
    cons = constraints if constraints is not None else problem.constraints
    over = _net_overrides(problem, cons, net_constraints or {}, notes)
    nets: list[RoutingNet] = []
    for n in problem.nets:
        o = over.get(n.name)
        nets.append(
            RoutingNet(
                name=n.name,
                pins=n.pins,
                kind=n.kind,
                width=o.width if o else None,
                min_layer=o.min_layer if o else None,
                max_layer=o.max_layer if o else None,
                symmetric_with=o.symmetric_with if o else None,
                self_symmetric=o.self_symmetric if o else False,
            )
        )
    axis = _symmetry_axis(problem, placement, cons, notes)
    return RoutingProblem(
        name=problem.name,
        tech=problem.tech,
        instances=out,
        nets=nets,
        region=region,
        symmetry_axis=axis,
        notes=notes,
    )


#: orientation of the mirror image about a vertical / horizontal axis
_MIRROR_V: dict[str, str] = {
    "R0": "MY", "MY": "R0", "R180": "MX", "MX": "R180",
    "R90": "MXR90", "MXR90": "R90", "R270": "MYR90", "MYR90": "R270",
}  # fmt: skip
_MIRROR_H: dict[str, str] = {
    "R0": "MX", "MX": "R0", "R180": "MY", "MY": "R180",
    "R90": "MYR90", "MYR90": "R90", "R270": "MXR90", "MXR90": "R270",
}  # fmt: skip


def _net_overrides(
    problem: PlacementProblem,
    cons: Constraints,
    explicit: dict[str, RoutingNet],
    notes: list[str],
) -> dict[str, RoutingNet]:
    """Per-net routing constraints (width, layer range, symmetric partner) by net name.

    From `Constraints.net_constraints`, `symmetric_nets` and `self_symmetric_nets`; `explicit`
    (the `net_constraints` argument) wins. Names are matched case-insensitively; a constraint on
    a net the netlist does not have is reported in `notes`.
    """
    tech = problem.tech
    names = {n.name.lower(): n.name for n in problem.nets}
    out: dict[str, RoutingNet] = {}

    def get(raw: str, what: str) -> RoutingNet | None:
        name = names.get(raw.lower())
        if name is None:
            notes.append(f"{what}: net {raw!r} is not in the netlist; constraint ignored")
            return None
        return out.setdefault(name, RoutingNet(name=name))

    grid2 = 2 * max(tech.manufacturing_grid, 1)  # wire centre lines stay on the grid
    for nc in cons.net_constraints:
        o = get(nc.net, "net constraint")
        if o is None:
            continue
        if nc.width_um is not None:
            w = tech.to_dbu(nc.width_um)
            snapped = -(-w // grid2) * grid2
            if snapped != w:
                notes.append(
                    f"net {o.name}: width {nc.width_um:g} um rounded up to "
                    f"{tech.um(snapped):g} um (grid)"
                )
            o.width = snapped
        o.min_layer = nc.min_layer or o.min_layer
        o.max_layer = nc.max_layer or o.max_layer
    for sn in cons.symmetric_nets:
        a, b = get(sn.net_a, "symmetric nets"), get(sn.net_b, "symmetric nets")
        if a is None or b is None:
            continue
        if sn.axis != "vertical":
            notes.append(f"symmetric nets {a.name}/{b.name}: axis {sn.axis!r} (vertical assumed)")
        if a.name == b.name or a.symmetric_with or b.symmetric_with or a.self_symmetric:
            notes.append(f"symmetric nets {a.name}/{b.name}: a net is in two relations; ignored")
            continue
        a.symmetric_with, b.symmetric_with = b.name, a.name
    for raw in cons.self_symmetric_nets:
        o = get(raw, "self-symmetric net")
        if o is None:
            continue
        if o.symmetric_with:
            notes.append(f"net {o.name} is in a symmetric pair and self-symmetric; pair wins")
        else:
            o.self_symmetric = True
    for name, e in explicit.items():
        o = out.setdefault(name, RoutingNet(name=name))
        o.width = e.width if e.width is not None else o.width
        o.min_layer = e.min_layer or o.min_layer
        o.max_layer = e.max_layer or o.max_layer
        o.symmetric_with = e.symmetric_with or o.symmetric_with
        o.self_symmetric = e.self_symmetric or o.self_symmetric
    return out


def _symmetry_axis(
    problem: PlacementProblem,
    placement: Placement,
    cons: Constraints,
    notes: list[str],
) -> SymmetryAxis | None:
    """The axis the placement mirrors its symmetry pairs about, from the placed boxes.

    A pair counts when both devices are placed, use one block and have mirrored orientations; the
    axis is the position most pairs agree on (to one dbu). Pairs that disagree, or that are not
    mirrored, are reported in `notes`.
    """
    placed = placement.by_name()
    block_of = {i.name: i.block for i in problem.instances}
    cands: list[tuple[str, str, str, float]] = []  # (a, b, orientation, position)
    for sp in cons.symmetry_pairs:
        pa, pb = placed.get(sp.a), placed.get(sp.b)
        if pa is None or pb is None or sp.a == sp.b:
            continue
        horizontal = sp.axis.lower().startswith("h")
        table = _MIRROR_H if horizontal else _MIRROR_V
        ra = placed_rect(problem.blocks[block_of[sp.a]], pa)
        rb = placed_rect(problem.blocks[block_of[sp.b]], pb)
        if block_of[sp.a] != block_of[sp.b] or table.get(pa.orient) != pb.orient:
            notes.append(
                f"symmetry pair {sp.a}/{sp.b} is not placed mirrored (blocks "
                f"{block_of[sp.a]}/{block_of[sp.b]}, orientations {pa.orient}/{pb.orient}); "
                "it gives no axis"
            )
            continue
        pos = (ra.cy2 + rb.cy2) / 4 if horizontal else (ra.cx2 + rb.cx2) / 4
        cands.append((sp.a, sp.b, "horizontal" if horizontal else "vertical", pos))
    if not cands:
        return None
    best: tuple[str, float] | None = None
    best_n = 0
    for _, _, o, pos in cands:
        n = sum(1 for _, _, o2, p2 in cands if o2 == o and abs(p2 - pos) <= 1)
        if n > best_n:
            best, best_n = (o, pos), n
    assert best is not None
    for a, b, o, pos in cands:
        if o != best[0] or abs(pos - best[1]) > 1:
            notes.append(
                f"symmetry pair {a}/{b} is placed about a {o} axis at {pos:g}, not about the "
                f"placement's axis ({best[0]} at {best[1]:g}); the pair is not on the axis"
            )
    return SymmetryAxis(orientation=best[0], position=best[1])


# ------------------------------------------------------------------ schemas


SCHEMA_MODELS: dict[str, type[BaseModel]] = {
    "Tech": Tech,
    "Block": Block,
    "PlacementProblem": PlacementProblem,
    "Placement": Placement,
    "PlacementSymmetry": PlacementSymmetry,
    "PlacementSource": PlacementSource,
    "RoutingProblem": RoutingProblem,
    "Routing": Routing,
    "Constraints": Constraints,
}


def export_schemas() -> dict[str, dict[str, Any]]:
    """JSON schema of every public model of the physical IR, by name."""
    return {name: m.model_json_schema() for name, m in SCHEMA_MODELS.items()}


def write_schemas(directory: str | Path) -> list[Path]:
    """Write `<Name>.schema.json` for each model; returns the files."""
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    for name, schema in export_schemas().items():
        p = d / f"{name}.schema.json"
        p.write_text(json.dumps(schema, indent=2))
        out.append(p)
    return out


# ------------------------------------------------------------------ tech LEF


class LefLayer(BaseModel):
    name: str
    type: str
    direction: str | None = None
    pitch: tuple[float, float] | None = None
    width: float | None = None
    spacing: float | None = None
    offset: tuple[float, float] | None = None
    enclosure_below: float | None = None
    enclosure_above: float | None = None
    enclosure_below_end: float | None = None
    enclosure_above_end: float | None = None
    area: float | None = None
    run_lengths: list[float] = Field(default_factory=list)
    table: list[tuple[float, list[float]]] = Field(default_factory=list)
    max_width: float | None = None
    min_cut_width: float | None = None


class LefTech(BaseModel):
    dbu_per_um: int = 1000
    manufacturing_grid: float | None = None
    layers: list[LefLayer] = Field(default_factory=list)


def _tokens(line: str) -> list[str]:
    return line.split("#", 1)[0].replace(";", " ").split()


def parse_tech_lef(text: str) -> LefTech:
    """Parse the parts of a tech LEF that matter here (minimal LEF).

    Reads UNITS, MANUFACTURINGGRID and LAYER sections of type ROUTING / CUT (and others, whose
    type is kept). Per layer: DIRECTION, PITCH, OFFSET, WIDTH, SPACING (the plain value, else
    the smallest entry of the SPACINGTABLE) and ENCLOSURE. Everything else is ignored.
    """
    tech = LefTech()
    cur: LefLayer | None = None
    in_table = False
    for raw in text.splitlines():
        t = _tokens(raw)
        if not t:
            continue
        key = t[0].upper()
        if cur is None:
            if key == "DATABASE" and len(t) >= 3 and t[1].upper() == "MICRONS":
                tech.dbu_per_um = int(float(t[2]))
            elif key == "MANUFACTURINGGRID" and len(t) >= 2:
                tech.manufacturing_grid = float(t[1])
            elif key == "LAYER" and len(t) == 2:  # (PROPERTYDEFINITIONS lines have more)
                cur = LefLayer(name=t[1], type="")
                in_table = False
            continue
        if key == "END" and len(t) >= 2 and t[1] == cur.name:
            tech.layers.append(cur)
            cur = None
            continue
        if key == "TYPE" and len(t) >= 2:
            cur.type = t[1].upper()
        elif key == "DIRECTION" and len(t) >= 2:
            cur.direction = t[1].lower()
        elif key == "PITCH" and len(t) >= 2:
            a = float(t[1])
            cur.pitch = (a, float(t[2]) if len(t) >= 3 else a)
        elif key == "OFFSET" and len(t) >= 2:
            a = float(t[1])
            cur.offset = (a, float(t[2]) if len(t) >= 3 else a)
        elif key == "WIDTH" and len(t) >= 2 and not in_table:
            cur.width = float(t[1])
        elif key == "SPACING" and len(t) >= 2 and cur.spacing is None:
            cur.spacing = float(t[1])
        elif key == "ENCLOSURE":
            vals = [x for x in t[1:] if re.fullmatch(r"[-+0-9.eE]+", x)]
            side = t[1].upper() if len(t) > 1 else ""
            if vals:
                v = float(vals[0])
                end = float(vals[1]) if len(vals) > 1 else None
                if side == "BELOW":
                    cur.enclosure_below, cur.enclosure_below_end = v, end
                elif side == "ABOVE":
                    cur.enclosure_above, cur.enclosure_above_end = v, end
                else:
                    cur.enclosure_below = cur.enclosure_below if cur.enclosure_below else v
                    cur.enclosure_above = cur.enclosure_above if cur.enclosure_above else v
        elif key == "AREA" and len(t) >= 2 and not in_table:
            cur.area = float(t[1])
        elif key == "MAXWIDTH" and len(t) >= 2:
            cur.max_width = float(t[1])
        elif key == "MINIMUMCUT" and len(t) >= 4 and t[2].upper() == "WIDTH":
            cur.min_cut_width = float(t[3])
        elif key == "SPACINGTABLE":
            in_table = True
        elif in_table and key == "WIDTH" and len(t) >= 3 and cur.spacing is None:
            # first row of the table: smallest spacing is its first entry
            cur.spacing = float(t[2])
        if in_table and key == "PARALLELRUNLENGTH":
            cur.run_lengths = [float(x) for x in t[1:] if re.fullmatch(r"[-+0-9.eE]+", x)]
        elif in_table and key == "WIDTH" and len(t) >= 3:
            cur.table.append((float(t[1]), [float(x) for x in t[2:]]))
        if in_table and ";" in raw:
            in_table = False
    return tech


def parse_layer_map(text: str) -> dict[str, tuple[int, int]]:
    """Layer name -> (gds layer, datatype) from an EDI/KLayout `.map` table (first row wins)."""
    out: dict[str, tuple[int, int]] = {}
    for raw in text.splitlines():
        t = raw.split("#", 1)[0].split()
        if len(t) != 4 or t[0].upper() == "NAME":
            continue
        try:
            out.setdefault(t[0], (int(t[2]), int(t[3])))
        except ValueError:
            continue
    return out


def tech_from_lef(
    name: str,
    lef: LefTech,
    layer_map: dict[str, tuple[int, int]] | None = None,
    boundary: LayerRef | None = None,
    fallback_layers: dict[str, tuple[int, int]] | None = None,
    mock: bool = False,
    pin_datatype: int = 2,
    label_datatype: int = 25,
    lef_pads: bool = False,
    label_ports_only: bool = False,
    well_spacing_um: float | None = None,
) -> Tech:
    """Build a `Tech` from a parsed tech LEF: ROUTING layers, and CUT layers between them."""
    gmap = {**(fallback_layers or {}), **(layer_map or {})}
    dbu = lef.dbu_per_um

    def d(v: float | None) -> int:
        return round((v or 0.0) * dbu)

    layers: list[RoutingLayer] = []
    vias: list[ViaDef] = []
    last_routing: str | None = None
    pending_cut: LefLayer | None = None
    for ll in lef.layers:
        if ll.type == "ROUTING":
            gl, gd = gmap.get(ll.name, (0, 0))
            horizontal = (ll.direction or "horizontal") == "horizontal"
            px, py = ll.pitch or (ll.width or 0.0, ll.width or 0.0)
            width = d(ll.width)
            layers.append(
                RoutingLayer(
                    name=ll.name,
                    gds_layer=gl,
                    gds_datatype=gd,
                    direction="horizontal" if horizontal else "vertical",
                    pitch=d(px),
                    track_pitch=d(py if horizontal else px),
                    width=width,
                    spacing=d(ll.spacing) if ll.spacing is not None else width,
                    offset=d((ll.offset or (0.0, 0.0))[1 if horizontal else 0]),
                    pin_datatype=pin_datatype if ll.name in gmap else None,
                    min_area=round((ll.area or 0.0) * dbu * dbu),
                    spacing_table=SpacingTable(
                        run_lengths=[d(r) for r in ll.run_lengths],
                        rows=[(d(w), [d(v) for v in vals]) for w, vals in ll.table],
                    )
                    if len(ll.table) > 1 or any(len(v) > 1 for _, v in ll.table)
                    else None,
                    max_width=d(ll.max_width),
                    min_cut_width=d(ll.min_cut_width),
                )
            )
            if pending_cut is not None and last_routing is not None:
                cl, cd = gmap.get(pending_cut.name, (0, 0))
                vias.append(
                    ViaDef(
                        name=pending_cut.name,
                        lower=last_routing,
                        upper=ll.name,
                        gds_layer=cl,
                        gds_datatype=cd,
                        cut_width=d(pending_cut.width) if pending_cut.width else None,
                        cut_spacing=d(pending_cut.spacing) if pending_cut.spacing else None,
                        enclosure_lower=d(pending_cut.enclosure_below)
                        if pending_cut.enclosure_below is not None
                        else None,
                        enclosure_upper=d(pending_cut.enclosure_above)
                        if pending_cut.enclosure_above is not None
                        else None,
                        endcap_lower=d(pending_cut.enclosure_below_end)
                        if lef_pads and pending_cut.enclosure_below_end is not None
                        else None,
                        endcap_upper=d(pending_cut.enclosure_above_end)
                        if lef_pads and pending_cut.enclosure_above_end is not None
                        else None,
                    )
                )
            pending_cut = None
            last_routing = ll.name
        elif ll.type == "CUT" and last_routing is not None:
            pending_cut = ll  # Cont (below Metal1) has no lower routing layer and is skipped
    grid = d(lef.manufacturing_grid) if lef.manufacturing_grid else 1
    return Tech(
        name=name,
        dbu_per_um=dbu,
        manufacturing_grid=max(grid, 1),
        layers=layers,
        vias=vias,
        boundary_layer=boundary,
        label_datatype=label_datatype,
        label_ports_only=label_ports_only,
        well_spacing=round(well_spacing_um * dbu) if well_spacing_um else None,
        mock=mock,
    )


#: GDS numbers of layers that IHP's `.map` does not list, plus the cell boundary.
IHP_SG13G2_EXTRA_LAYERS: dict[str, tuple[int, int]] = {
    "Activ": (1, 0),
    "GatPoly": (5, 0),
    "Cont": (6, 0),
}
IHP_SG13G2_BOUNDARY = LayerRef(name="prBoundary", gds_layer=189, gds_datatype=0)


class TechError(Exception):
    pass


def tech_from_pdk(pdk: PdkDescriptor, pdk_root: str | Path | None = None) -> Tech:
    """`Tech` for a PDK descriptor: tech LEF for the geometry, the layer map for GDS numbers.

    The descriptor's `extra_layers` (front-end layers the `.map` lacks), `boundary`, pin and
    label datatypes and `lef_pads` flag shape the result. Raises `TechError` when the descriptor
    has no `tech_lef` or the files are missing.
    """
    if pdk.tech_lef is None:
        raise TechError(f"PDK {pdk.name} has no tech_lef in its descriptor")
    try:
        lef_path = pdk.resolve(pdk.tech_lef, pdk_root)
        map_path = pdk.resolve(pdk.layer_map, pdk_root) if pdk.layer_map else None
    except ValueError as exc:
        raise TechError(str(exc)) from None
    assert lef_path is not None
    if not lef_path.is_file():
        raise TechError(f"tech LEF not found: {lef_path}")
    lef = parse_tech_lef(lef_path.read_text())
    lmap = parse_layer_map(map_path.read_text()) if map_path and map_path.is_file() else {}
    extra = {k: (v[0], v[1]) for k, v in pdk.extra_layers.items()}
    boundary = None
    if pdk.boundary:
        n, gl, gd = pdk.boundary
        boundary = LayerRef(name=str(n), gds_layer=int(gl), gds_datatype=int(gd))
    elif pdk.name == "ihp-sg13g2":
        boundary = IHP_SG13G2_BOUNDARY
    if pdk.name == "ihp-sg13g2" and not extra:
        extra = dict(IHP_SG13G2_EXTRA_LAYERS)
    return tech_from_lef(
        pdk.name,
        lef,
        lmap,
        boundary=boundary,
        fallback_layers=extra or None,
        pin_datatype=pdk.pin_datatype,
        label_datatype=pdk.label_datatype,
        lef_pads=pdk.lef_pads,
        label_ports_only=pdk.label_ports_only,
        well_spacing_um=pdk.well_spacing_um,
    )
