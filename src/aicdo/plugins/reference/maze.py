"""Router `maze`: grid A* over two to four metal layers with vias, rip-up and retry.

Routing happens on a mesh of tracks above Metal1 (default Metal2..Metal4, alternating
directions as in the tech): a regular lattice at the routing pitch, plus a track through the
middle of any pin shape the lattice does not reach.
Pins may be on any layer. A Metal1 pin is reached through a Via1 at a mesh point inside the pin
shape; a pin on a routing layer is reached directly, with a wire end on a mesh point inside the
shape; a pin on the layer just above the routed ones through a via from the top routed layer.
If direct access is blocked, a pin that encloses a via cut can be reached from the layer above.
Every pin and metal shape of the blocks on a routing layer is an obstacle for the other nets
(layer spacing); a net may use its own pin metal.

Per-net constraints of the routing problem are honoured, and what cannot be honoured is
reported per net (messages), never ignored:

- `RoutingNet.width`: the net's wires are that wide on every layer; the neighbours keep the
  layer's (width-dependent) spacing to them, and a wide net wide enough for the tech's
  minimum-cut rule gets two cuts per via between routing layers;
- `min_layer` / `max_layer`: wire segments stay on those routing layers (a via stack may pass
  through a layer outside the range, e.g. to land on a Metal1 pin);
- `symmetric_with` / `self_symmetric` with `RoutingProblem.symmetry_axis`: the routes of a pair
  are exact mirror images about the vertical axis (the mesh is mirror-symmetric, the second net
  is the mirror of the first and both are checked free together); a self-symmetric net is
  routed on one side of the axis and mirrored. When this is impossible (no axis, pins that do
  not mirror, blocked) the nets are routed independently and the reason is reported.

Nets are ordered (short first), each is routed as a Steiner tree grown pin by pin with A*
(a multi-source/multi-target search). Used nodes block their neighbourhood for other nets
(spacing, via pads). A net that cannot be routed is retried with a soft search that may cross
other nets; the nets crossed are ripped up, the net is committed and the victims are queued
again (bounded by `max_ripups` per net, with history costs). Nets that still fail are reported
in `Routing.unrouted`; no partial geometry is emitted for them.
"""

from __future__ import annotations

import heapq
from bisect import bisect_left, bisect_right
from collections import defaultdict
from typing import Literal

from pydantic import BaseModel, Field

from aicdo.ir.geometry import Point
from aicdo.ir.physical import (
    LayerRect,
    PinRef,
    Rect,
    Routing,
    RoutingLayer,
    RoutingNet,
    RoutingProblem,
    ViaDef,
    ViaInst,
    Wire,
    pin_encloses_via,
)
from aicdo.plugins.base import PluginContext, Router, router
from aicdo.plugins.metrics import routing_metrics
from aicdo.plugins.reference import REFERENCE_GROUP, REFERENCE_PROVIDER

Node = int  # (layer * nx + i) * ny + j


class MazeOptions(BaseModel):
    layers: int = Field(3, ge=2, le=5, description="Routing layers above Metal1 (Metal2, ...)")
    pitch_um: float | None = Field(None, gt=0, description="Track pitch; default from the tech")
    via_cost: float = Field(3.0, ge=0, description="Via cost in track pitches")
    max_ripups: int = Field(6, ge=0, description="Rip-up and retry rounds per net")
    order: Literal["hpwl", "hpwl_desc", "fanout"] = Field("hpwl", description="Net ordering")
    max_nodes: int = Field(3_000_000, ge=1, description="Refuse grids bigger than this (memory)")
    history: float = Field(1.0, ge=0, description="Cost added to nodes of ripped-up routes (pitch)")
    symmetry: bool = Field(
        True,
        description="Route symmetric net pairs / self-symmetric nets mirrored about the "
        "placement's symmetry axis; off: they are routed independently and reported",
    )


class _Mask:
    """Mesh points blocked by static metal for one wire width class (0: the layer's width)."""

    def __init__(self) -> None:
        self.block: set[Node] = set()  # obstructions: blocked for every net
        self.near: dict[Node, set[int]] = {}  # nets whose pin metal is within spacing
        self.notch: dict[Node, set[int]] = {}  # the same, not touching (own net: a notch)


class _Grid:
    """Mesh of tracks shared by all layers: columns `xs`, rows `ys`."""

    def __init__(self, xs: list[int], ys: list[int], layers: list[RoutingLayer]) -> None:
        self.xs, self.ys, self.layers = xs, ys, layers
        self.nx, self.ny, self.nl = len(xs), len(ys), len(layers)

    def node(self, layer: int, i: int, j: int) -> Node:
        return (layer * self.nx + i) * self.ny + j

    def split(self, n: Node) -> tuple[int, int, int]:
        j = n % self.ny
        rest = n // self.ny
        return rest // self.nx, rest % self.nx, j

    def xy(self, n: Node) -> tuple[int, int]:
        _, i, j = self.split(n)
        return self.xs[i], self.ys[j]


def _notch(a: Rect, b: Rect, spacing: int) -> bool:
    dx = max(b.x1 - a.x2, a.x1 - b.x2, 0)
    dy = max(b.y1 - a.y2, a.y1 - b.y2, 0)
    return (dx > 0 or dy > 0) and dx * dx + dy * dy < spacing * spacing


def _lines(lo: int, hi: int, step: int, mandatory: set[int], min_sep: int, snap: int) -> list[int]:
    """Lattice at `step` plus the mandatory lines; lattice lines closer than `min_sep` to a
    mandatory line are dropped (two tracks that close cannot both be used)."""
    out = set(mandatory)
    x = lo
    while x <= hi:
        if all(abs(x - m) >= min_sep for m in mandatory):
            out.add(x)
        x += step
    return sorted({round(v / snap) * snap for v in out})


def _sym_lines(
    lo: int,
    hi: int,
    step: int,
    mandatory: set[int],
    min_sep: int,
    snap: int,
    x2: int,
    half: bool = False,
) -> list[int]:
    """Like `_lines`, but mirror-symmetric about `x = x2 / 2` (`x2` a multiple of `snap`): the
    lattice is anchored on the axis, the mandatory lines are mirrored, and the lines of the right
    half are mirrored to the left half."""
    mand = {round(v / snap) * snap for v in mandatory}
    mand |= {x2 - v for v in mand}
    centre = x2 / 2
    reach = max(hi - centre, centre - lo, 0)
    right: set[int] = {m for m in mand if m * 2 >= x2}
    k = 0
    while k * step <= reach:
        x = round((centre + (k + (0.5 if half else 0)) * step) / snap) * snap
        if all(abs(x - m) >= min_sep for m in mand):
            right.add(x)
        k += 1
    return sorted(right | {x2 - v for v in right})


def _covered(lines: list[int], lo: int, hi: int) -> bool:
    k = bisect_left(lines, lo)
    return k < len(lines) and lines[k] <= hi


@router("maze")
class MazeRouter(Router):
    version = "0.1.0"
    title = "Grid maze router"
    group = REFERENCE_GROUP
    provider = REFERENCE_PROVIDER
    description = (
        "Grid maze router, reference implementation: "
        "A* over Metal2..Metal4 with vias, net ordering, rip-up and retry"
    )
    Options = MazeOptions
    constraints = ("symmetric_nets", "self_symmetric_nets", "net_constraints")

    def route(self, problem: RoutingProblem, options: MazeOptions, ctx: PluginContext) -> Routing:
        return _Maze(problem, options, ctx).run()


class _Maze:
    def __init__(self, problem: RoutingProblem, opts: MazeOptions, ctx: PluginContext) -> None:
        self.p, self.o, self.ctx = problem, opts, ctx
        tech = problem.tech
        self.m1 = tech.layers[0]
        self.layers = tech.layers[1 : 1 + opts.layers]
        self.vias = [
            tech.via_between(a.name, b.name)
            for a, b in zip(self.layers, self.layers[1:], strict=False)
        ]
        self.via1 = tech.via_between(self.m1.name, self.layers[0].name)
        self.snap = max(tech.manufacturing_grid, 1)
        min_dist = max(lay.width + lay.spacing for lay in self.layers)
        self.pitch = tech.to_dbu(opts.pitch_um) if opts.pitch_um else -(-(min_dist + 30) // 10) * 10
        self.min_dist = min_dist
        self.pad = 290  # via pad length along the track
        self.messages: list[str] = []
        above = tech.layers[1 + opts.layers] if len(tech.layers) > 1 + opts.layers else None
        self.above = above  # the layer over the routed ones: its pins are reached by a via
        self.up_via = (
            tech.via_between(self.layers[-1].name, above.name) if above is not None else None
        )
        self.wid: dict[int, int] = {}  # net id -> its wire width (dbu); absent: the layer's
        self.allow: dict[int, list[bool]] = {}  # net id -> wire layers allowed (per layer)
        self.twin: dict[int, int] = {}  # mirrored pair: net id <-> partner id
        self.leader_of: dict[int, int] = {}  # follower net id -> its leader's id
        # leader / self-symmetric net id -> ("pair", partner id, side) or ("self", -1, side);
        # side: +1 right of the axis, -1 left
        self.unit: dict[int, tuple[str, int, int]] = {}
        self.reps: dict[int, list[tuple[str, str]]] = {}  # pins routed for a symmetric net
        self.pin_map: dict[tuple[str, str], tuple[str, str]] = {}  # pin -> its mirror image pin
        self.access_orig: dict[tuple[str, str], list[Node]] = {}
        # net id -> (cut layer, i, j) of its vias; the cut layer is the index of the via between
        # routing layers k and k+1 (-1: the via from Metal1)
        self.via_pts: dict[int, set[tuple[int, int, int]]] = {}
        self.cut_of: dict[str, int] = {}
        self.sym_x2: int | None = None  # twice the axis x (dbu), when symmetry can be honoured
        self.sym_why = ""  # why it cannot
        self.sym_half = False  # the axis is between two grid points: lattice off the axis
        self.cross_step = False  # no mesh line on the axis: a step joins the mirrored halves
        self.sym_msgs: list[str] = []
        self.pre_failed: dict[str, str] = {}
        self.ban: set[tuple[int, int, int]] = set()  # (cut, i, j) where a search may not via
        self.multi: set[int] = set()  # nets with two cuts per via (minimum-cut rule)
        self.net_obj: dict[int, RoutingNet] = {}
        self.axis_nodes: set[Node] = set()
        self.extra_x: set[int] = set()  # tracks added for pins that had no usable access
        self.extra_y: set[int] = set()
        self.hist: dict[Node, float] = defaultdict(float)
        self.nets: list[RoutingNet] = []
        self.net_id: dict[str, int] = {}
        self.nodes_of: dict[int, set[Node]] = {}
        self.edges_of: dict[int, set[tuple[Node, Node]]] = {}
        self.terms_of: dict[int, list[tuple[PinRef, Node]]] = {}
        self.cut_pitch = 410  # cut + cut spacing: via cuts of one net are never closer
        via_ref = next((v for v in self.vias if v is not None), None)
        if via_ref is not None and via_ref.cut_width:
            self.cut_pitch = via_ref.cut_width + (via_ref.cut_spacing or 220)
        if self.via1 is not None:
            self.cut_of[self.via1.name] = -1
        for k, vd in enumerate(self.vias):
            if vd is not None:
                self.cut_of[vd.name] = k
        if self.up_via is not None:
            self.cut_of[self.up_via.name] = len(self.layers) - 1
        self._axis_setup()
        self._reset()

    def _reset(self) -> None:
        """(Re)build the mesh and everything derived from it, before any net is routed."""
        self._build_grid()
        self.owner: dict[Node, int] = {}
        self.halo: dict[Node, dict[int, int]] = defaultdict(dict)
        self.halo_x: dict[Node, dict[int, int]] = defaultdict(dict)
        self.reserve: dict[Node, set[int]] = {}  # mesh points that other nets need for pins
        self.zone: dict[Node, set[int]] = {}  # layer-0 points around those pins
        self.masks: dict[int, _Mask] = {}
        self.access: dict[tuple[str, str], list[Node]] = {}
        self.access_via: dict[tuple[str, str, Node], ViaDef] = {}  # landing needs a via
        self.landing_layer: dict[tuple[str, str, Node], str] = {}

    def _mask_of(self, nid: int) -> _Mask:
        return self.masks[self.wid.get(nid, 0)]

    def _axis_setup(self) -> None:
        """Whether the mesh can be mirror-symmetric: needs a vertical axis on the grid."""
        wants = any(n.symmetric_with or n.self_symmetric for n in self.p.nets)
        if not wants:
            return
        axis = self.p.symmetry_axis
        if not self.o.symmetry:
            self.sym_why = "options.symmetry is off"
        elif axis is None:
            self.sym_why = (
                "the problem has no symmetry axis (the placement has no mirrored symmetry pair)"
            )
        elif axis.orientation != "vertical":
            self.sym_why = "maze mirrors about a vertical axis only (the axis is horizontal)"
        else:
            x2 = round(2 * axis.position)
            if x2 % self.snap:
                self.sym_why = f"the axis (x = {axis.position / 1000:g} um) is off the grid"
            else:
                self.sym_x2 = x2
                self.sym_half = x2 % (2 * self.snap) != 0

    # ------------------------------------------------------------ grid and pins

    def _pin_shapes(self, ref: PinRef) -> list[LayerRect]:
        return self.p.pin_shapes(ref)

    def _pad_margin(self, layer: str, r: Rect) -> tuple[int, int]:
        """How far a mesh point must stay from the edges of a pin shape (x, y) to land on it."""
        if layer == self.m1.name:
            e = self.pad // 2
        elif self.above is not None and layer == self.above.name and self.up_via:
            e = self._up_pad()
        else:
            e = next((lay.width for lay in self.layers if lay.name == layer), 200) // 2
        return min(e, r.width // 2), min(e, r.height // 2)

    def _up_pad(self) -> int:
        vd = self.up_via
        assert vd is not None
        cut = vd.cut_width or 190
        return cut // 2 + (vd.enclosure_upper or 0)

    def _land_shapes(self, ref: PinRef) -> list[tuple[LayerRect, int]]:
        """Pin shapes a router can land on, with the routing layer index (-1: Metal1 shape,
        reached from layer 0; nl: the layer above, reached from the top layer)."""
        names = [lay.name for lay in self.layers]
        out: list[tuple[LayerRect, int]] = []
        for s in self._pin_shapes(ref):
            if s.layer == self.m1.name:
                out.append((s, -1))
            elif s.layer in names:
                out.append((s, names.index(s.layer)))
            elif self.above is not None and s.layer == self.above.name and self.up_via:
                out.append((s, len(names)))
        return out

    def _build_grid(self) -> None:
        reg = self.p.region
        pitch_x = _lines(reg.x1, reg.x2, self.pitch, set(), 0, self.snap)
        pitch_y = _lines(reg.y1, reg.y2, self.pitch, set(), 0, self.snap)
        need_x: set[int] = set(self.extra_x)
        need_y: set[int] = set(self.extra_y)
        for net in self.p.nets:
            for ref in net.pins:
                for s, _ in self._land_shapes(ref):
                    r = s.rect
                    ex, ey = self._pad_margin(s.layer, r)
                    # a track through the pin's middle only where the lattice misses the shape
                    if not _covered(pitch_x, r.x1 + ex, r.x2 - ex):
                        need_x.add(r.cx2 // 2)
                    if not _covered(pitch_y, r.y1 + ey, r.y2 - ey):
                        need_y.add(r.cy2 // 2)
        if self.sym_x2 is not None:  # a mirror-symmetric mesh: mirror node (i, j) is (nx-1-i, j)
            xs = _sym_lines(
                reg.x1,
                reg.x2,
                self.pitch,
                need_x,
                self.min_dist,
                self.snap,
                self.sym_x2,
                self.sym_half,
            )
        else:
            xs = _lines(reg.x1, reg.x2, self.pitch, need_x, self.min_dist, self.snap)
        ys = _lines(reg.y1, reg.y2, self.pitch, need_y, self.min_dist, self.snap)
        self.grid = _Grid(xs, ys, self.layers)
        if self.grid.nx * self.grid.ny * self.grid.nl > self.o.max_nodes:
            raise ValueError(
                f"routing grid too large: {self.grid.nx}x{self.grid.ny}x{self.grid.nl} nodes "
                f"> max_nodes={self.o.max_nodes}; use a bigger pitch or fewer layers"
            )

    def _shapes_of_others(self, net: RoutingNet, layer: str) -> list[Rect]:
        """Shapes on `layer` (pins of other nets, unconnected pins, obstructions) near a pad."""
        owner = {(r.instance, r.pin): n.name for n in self.p.nets for r in n.pins}
        out: list[Rect] = []
        for inst in self.p.instances:
            for pin in inst.pins:
                if owner.get((inst.name, pin.name)) == net.name:
                    continue
                out += [s.rect for s in pin.shapes if s.layer == layer]
            out += [o.rect for o in inst.obstructions if o.layer == layer]
        out += [o.rect for o in self.p.obstructions if o.layer == layer]
        return out

    def _pad_ok(self, layer: str, pad: Rect, others: list[Rect], mine: list[Rect]) -> bool:
        sp = next((lay.spacing for lay in self.p.tech.layers if lay.name == layer), 0)
        if any(
            pad.x1 - sp < o.x2 and o.x1 < pad.x2 + sp and pad.y1 - sp < o.y2 and o.y1 < pad.y2 + sp
            for o in others
        ):
            return False
        # same net: touching is fine, a notch narrower than the spacing is not
        return not any(_notch(pad, o, sp) for o in mine)

    def _compute_access(self, net: RoutingNet) -> None:
        """Mesh points from which each pin of the net can be reached.

        Per pin layer: a Metal1 shape is reached by a Via1 at a point whose pad fits (clear of
        the other nets' Metal1); a shape on a routing layer directly, by a wire end on a point
        inside it; a shape on the layer over the routed ones by the via up from the top layer.
        A point is dropped when its wire or pad would come too close to another net's metal on
        that layer (a pin shape or an obstruction).
        """
        g = self.grid
        nid = self.net_id[net.name]
        half = self.pad // 2
        short = 210 // 2  # across the pad: cut + 2 * 0.01 (V1.c)
        for ref in net.pins:
            direct: list[Node] = []
            via_nodes: dict[Node, ViaDef] = {}
            for s, li in self._land_shapes(ref):
                r = s.rect
                ex, ey = self._pad_margin(s.layer, r)
                i0, i1 = bisect_left(g.xs, r.x1 + ex), bisect_right(g.xs, r.x2 - ex)
                j0, j1 = bisect_left(g.ys, r.y1 + ey), bisect_right(g.ys, r.y2 - ey)
                others: list[Rect] = []
                mine: list[Rect] = []
                if li in (-1, g.nl):  # a via lands on the pin: its pad must fit
                    others = self._shapes_of_others(net, s.layer)
                    mine = [
                        sh.rect for q in net.pins for sh in self._pin_shapes(q)
                        if sh.layer == s.layer
                    ]  # fmt: skip
                for i in range(i0, i1):
                    for j in range(j0, j1):
                        x, y = g.xs[i], g.ys[j]
                        if li == -1:  # Metal1 pin: Via1 up to layer 0
                            if self.via1 is None:
                                continue
                            hx, hy = (half, short) if r.width > r.height else (short, half)
                            pad = Rect(x1=x - hx, y1=y - hy, x2=x + hx, y2=y + hy)
                            node = g.node(0, i, j)
                            if self._pad_ok(s.layer, pad, others, mine) and self._clear(node, nid):
                                via_nodes[node] = self.via1
                        elif li == g.nl:  # pin on the layer above: via up from the top layer
                            vd = self.up_via
                            assert vd is not None
                            h = self._up_pad()
                            pad = Rect(x1=x - h, y1=y - h, x2=x + h, y2=y + h)
                            node = g.node(g.nl - 1, i, j)
                            if self._pad_ok(s.layer, pad, others, mine) and self._clear(node, nid):
                                via_nodes[node] = vd
                        else:
                            node = g.node(li, i, j)
                            if self._clear(node, nid):
                                direct.append(node)
            if not direct and not via_nodes:
                for s, li in self._land_shapes(ref):
                    if not 0 <= li < g.nl - 1 or (vd := self.vias[li]) is None:
                        continue
                    r = s.rect
                    for i in range(bisect_left(g.xs, r.x1), bisect_right(g.xs, r.x2)):
                        for j in range(bisect_left(g.ys, r.y1), bisect_right(g.ys, r.y2)):
                            node = g.node(li + 1, i, j)
                            if self._clear(node, nid) and pin_encloses_via(
                                r, s.layer, vd, g.xs[i], g.ys[j]
                            ):
                                via_nodes[node] = vd
                                self.landing_layer[(ref.instance, ref.pin, node)] = s.layer
            direct_set = set(direct)
            nodes = direct + [n for n in via_nodes if n not in direct_set]
            self.access[(ref.instance, ref.pin)] = nodes
            for n, vd in via_nodes.items():
                if n not in direct_set:
                    self.access_via[(ref.instance, ref.pin, n)] = vd
            for n in nodes:
                li0, i0, j0 = g.split(n)
                for lj in range(g.nl):
                    self.reserve.setdefault(g.node(lj, i0, j0), set()).add(nid)
                if self.access_via.get((ref.instance, ref.pin, n)) is self.via1 and li0 == 0:
                    for h in self._halo_nodes(g.node(0, i0, j0), nid):  # the pad's surroundings
                        self.zone.setdefault(h, set()).add(nid)

    def _clear(self, node: Node, nid: int) -> bool:
        """The point is not blocked for net `nid` (obstruction or other nets' metal nearby)."""
        m = self._mask_of(nid)
        return (
            node not in m.block
            and not (m.near.get(node, set()) - {nid})
            and nid not in m.notch.get(node, ())
        )

    def _near_shapes(self, shapes: list[tuple[LayerRect, int]], mask: _Mask, width: int) -> None:
        """Mark the mesh points whose wire (of `width`, 0: the layer's) would be within spacing
        of a shape (owner -1: blocked for all). The spacing is the layer's, wider for a wide wire
        or a wide shape (the tech's width-dependent table)."""
        g = self.grid
        names = [lay.name for lay in self.layers]
        for s, owner in shapes:
            if s.layer not in names:
                continue
            li = names.index(s.layer)
            lay = self.layers[li]
            vertical = lay.direction == "vertical"
            w = max(width, lay.width)
            # the wire end square, longer along the track for a via pad
            hx = w // 2 if vertical else max(w // 2, self.pad // 2)
            hy = max(w // 2, self.pad // 2) if vertical else w // 2
            r = s.rect
            sp = lay.spacing_for(max(w, min(r.width, r.height)))
            i0, i1 = bisect_left(g.xs, r.x1 - sp - hx), bisect_right(g.xs, r.x2 + sp + hx)
            j0, j1 = bisect_left(g.ys, r.y1 - sp - hy), bisect_right(g.ys, r.y2 + sp + hy)
            for i in range(i0, i1):
                x = g.xs[i]
                dx = max(r.x1 - (x + hx), (x - hx) - r.x2, 0)
                for j in range(j0, j1):
                    y = g.ys[j]
                    dy = max(r.y1 - (y + hy), (y - hy) - r.y2, 0)
                    d2 = dx * dx + dy * dy
                    if d2 < sp * sp:
                        n = g.node(li, i, j)
                        if owner < 0:
                            mask.block.add(n)
                        else:
                            mask.near.setdefault(n, set()).add(owner)
                            if d2 > 0:  # not touching: a notch for the pin's own net
                                mask.notch.setdefault(n, set()).add(owner)

    def _static_blocks(self) -> None:
        shapes: list[LayerRect] = list(self.p.obstructions)
        for inst in self.p.instances:
            shapes += inst.obstructions
        # pin metal on a routing layer: an obstacle for every net but the pin's own
        owner = {
            (r.instance, r.pin): self.net_id[n.name]
            for n in self.p.nets
            if n.name in self.net_id
            for r in n.pins
        }
        pins: list[tuple[LayerRect, int]] = []
        for inst in self.p.instances:
            for pin in inst.pins:
                o = owner.get((inst.name, pin.name), -1)
                pins += [(sh, o) for sh in pin.shapes]
        for width in {0, *self.wid.values()}:  # one mask per wire width class
            mask = self.masks[width] = _Mask()
            # obstructions block every net, even a pin's own
            self._near_shapes([(sh, -1) for sh in shapes], mask, width)
            self._near_shapes(pins, mask, width)

    # ------------------------------------------------------------ occupancy

    def _width_extra(self, nid: int, li: int) -> int:
        """How much farther a wire of net `nid` blocks than a minimum width wire (dbu)."""
        w = self.wid.get(nid, 0)
        lay = self.layers[li]
        if w <= lay.width:
            return 0
        return (w - lay.width) // 2 + (lay.spacing_for(w) - lay.spacing)

    def _halo_nodes(self, n: Node, nid: int) -> list[Node]:
        g = self.grid
        li, i, j = g.split(n)
        lay = self.layers[li]
        vertical = lay.direction == "vertical"
        dx = self.min_dist if vertical else self.min_dist + 90
        dy = self.min_dist + 90 if vertical else self.min_dist
        if li == 0:  # Via1 pads on Metal1 are square
            dx, dy = max(dx, self.pad + self.m1.spacing), max(dy, self.pad + self.m1.spacing)
        extra = self._width_extra(nid, li)
        dx, dy = dx + extra, dy + extra
        x, y = g.xs[i], g.ys[j]
        i0, i1 = bisect_right(g.xs, x - dx), bisect_left(g.xs, x + dx)
        j0, j1 = bisect_right(g.ys, y - dy), bisect_left(g.ys, y + dy)
        return [g.node(li, a, b) for a in range(i0, i1) for b in range(j0, j1)]

    def _commit_nodes(self, nid: int, nodes: set[Node]) -> None:
        mine = self.nodes_of.setdefault(nid, set())
        for n in nodes - mine:
            mine.add(n)
            self.owner[n] = nid
            for h in self._halo_nodes(n, nid):
                d = self.halo[h]
                d[nid] = d.get(nid, 0) + 1
                if self._stamps_x(n, h, nid):
                    dx = self.halo_x[h]
                    dx[nid] = dx.get(nid, 0) + 1

    def _rip(self, nid: int) -> None:
        """Remove the routes of net `nid` and of its mirrored twin (a pair is one unit)."""
        for k in (nid, self.twin.get(nid)):
            if k is not None:
                self._rip_one(k)

    def _rip_one(self, nid: int) -> None:
        self.via_pts.pop(nid, None)
        for n in self.nodes_of.pop(nid, set()):
            self.owner.pop(n, None)
            self.hist[n] += 1.0
            for h in self._halo_nodes(n, nid):
                d = self.halo[h]
                d[nid] -= 1
                if d[nid] <= 0:
                    del d[nid]
                if self._stamps_x(n, h, nid):
                    dx = self.halo_x[h]
                    dx[nid] -= 1
                    if dx[nid] <= 0:
                        del dx[nid]
        self.edges_of.pop(nid, None)
        self.terms_of.pop(nid, None)

    def _across(self, a: Node, b: Node) -> bool:
        """b lies on another track than a (so two nets or one net would be too close)."""
        la, ia, ja = self.grid.split(a)
        _, ib, jb = self.grid.split(b)
        return ia != ib if self.layers[la].direction == "vertical" else ja != jb

    def _stamps_x(self, a: Node, b: Node, nid: int) -> bool:
        """Own wire at `b` would sit on another track than the net's wire at `a` close enough
        to leave a notch. For a wide wire, tracks that overlap it merge (no notch)."""
        if not self._across(a, b):
            return False
        li, _, _ = self.grid.split(a)
        lay = self.layers[li]
        w = self.wid.get(nid, 0)
        if w <= lay.width:
            return True
        (xa, ya), (xb, yb) = self.grid.xy(a), self.grid.xy(b)
        d = abs(xb - xa) if lay.direction == "vertical" else abs(yb - ya)
        return w < d < w + lay.spacing_for(w)

    def _foreign(self, n: Node, nid: int) -> set[int]:
        out = {k for k in self.halo.get(n, {}) if k != nid}
        if nid in self.halo_x.get(n, {}):
            out.add(nid)  # own wire on a track closer than the spacing
        o = self.owner.get(n)
        if o is not None and o != nid:
            out.add(o)
        if self.wid.get(nid, 0) > self.layers[self.grid.split(n)[0]].width:
            out |= self._wide_hits(n, nid)
        return out

    def _wide_hits(self, n: Node, nid: int) -> set[int]:
        """Other nets' wires too close to a wide wire of `nid` at `n` (their own halos assume a
        minimum width neighbour)."""
        g = self.grid
        li, i, j = g.split(n)
        lay = self.layers[li]
        vertical = lay.direction == "vertical"
        b = self.wid.get(nid, 0)
        wmax = max([lay.width, *self.wid.values()])
        reach = b // 2 + wmax // 2 + lay.spacing_for(max(b, wmax)) + 90
        x, y = g.xs[i], g.ys[j]
        out: set[int] = set()
        for a in range(bisect_left(g.xs, x - reach), bisect_right(g.xs, x + reach)):
            for c in range(bisect_left(g.ys, y - reach), bisect_right(g.ys, y + reach)):
                o = self.owner.get(g.node(li, a, c))
                if o is None or o == nid or o in out:
                    continue
                wo = max(self.wid.get(o, 0), lay.width)
                need = wo // 2 + b // 2 + lay.spacing_for(max(wo, b))
                ddx, ddy = abs(g.xs[a] - x), abs(g.ys[c] - y)
                across, along = (ddx, ddy) if vertical else (ddy, ddx)
                if across < need and along < need + 90:
                    out.add(o)
        return out

    # ------------------------------------------------------------ search

    def _via_near(self, nid: int, cut: int, i: int, j: int) -> bool:
        """A via of net `nid` on cut layer `cut` at mesh point (i, j) would sit closer than the
        cut pitch to another via of the same net and layer (two cuts too close, or pads of one
        net leaving a notch)."""
        pts = self.via_pts.get(nid)
        if not pts:
            return False
        g = self.grid
        need = self.cut_pitch * (2 if nid in self.multi else 1)
        x, y = g.xs[i], g.ys[j]
        for c, a, b in pts:
            if c == cut and (a, b) != (i, j):
                dx, dy = g.xs[a] - x, g.ys[b] - y
                if dx * dx + dy * dy < need * need:
                    return True
        return False

    def _neighbours(self, n: Node, nid: int) -> list[tuple[Node, float, str]]:
        """Adjacent mesh nodes with the step cost and kind: track, short or via.

        A `short` step joins nodes closer than a via pitch: it is allowed, but no via may sit at
        either end of it (two cuts would be too close).
        """
        g = self.grid
        li, i, j = g.split(n)
        out: list[tuple[Node, float, str]] = []
        md = self.min_dist
        steps: list[tuple[Node, int]] = []
        allow = self.allow.get(nid)
        if allow is None or allow[li]:  # outside its layer range a net only passes by vias
            if self.layers[li].direction == "vertical":
                if j > 0:
                    steps.append((g.node(li, i, j - 1), g.ys[j] - g.ys[j - 1]))
                if j + 1 < g.ny:
                    steps.append((g.node(li, i, j + 1), g.ys[j + 1] - g.ys[j]))
            else:
                if i > 0:
                    steps.append((g.node(li, i - 1, j), g.xs[i] - g.xs[i - 1]))
                if i + 1 < g.nx:
                    steps.append((g.node(li, i + 1, j), g.xs[i + 1] - g.xs[i]))
        for m, c in steps:
            out.append((m, c, "short" if c < md else "track"))
        vc = self.o.via_cost * self.pitch
        for cut, lm in ((li - 1, li - 1), (li, li + 1)):
            if (
                0 <= lm < g.nl
                and (cut, i, j) not in self.ban
                and not self._via_near(nid, cut, i, j)
            ):
                out.append((g.node(lm, i, j), vc, "via"))
        return out

    def _search(
        self,
        nid: int,
        sources: list[Node],
        targets: set[Node],
        soft: bool,
        pin_target: bool = False,
    ) -> tuple[list[Node], set[int]] | None:
        """A* from any source to any target; returns (path, nets crossed)."""
        g = self.grid
        tx = [g.xy(t) for t in targets]
        bx1, bx2 = min(t[0] for t in tx), max(t[0] for t in tx)
        by1, by2 = min(t[1] for t in tx), max(t[1] for t in tx)
        soft_cost = 25.0 * self.pitch

        def h(n: Node) -> float:
            x, y = g.xy(n)
            return max(bx1 - x, 0, x - bx2) + max(by1 - y, 0, y - by2)

        def cross1(n: Node, who: int) -> tuple[bool, set[int], float]:
            m = self._mask_of(who)
            if n in m.block:
                return False, set(), 0.0
            near = m.near.get(n)
            if near and (near - {who}):
                return False, set(), 0.0
            if who in m.notch.get(n, ()):  # a gap to the net's own pin narrower than spacing
                return False, set(), 0.0
            f = self._foreign(n, who)
            if who in f or (f and not soft):
                return False, f, 0.0
            rs = self.reserve.get(n)
            extra = 8.0 * self.pitch if rs and (rs - {who}) else 0.0
            zs = self.zone.get(n)
            if zs and (zs - {who}):
                extra += 3.0 * self.pitch
            return True, f, soft_cost * len(f) + extra

        unit = self.unit.get(nid)
        if unit is not None:
            ukind, partner, side = unit
            xc2 = self.sym_x2 or 0

        def cross(n: Node) -> tuple[bool, set[int], float]:
            ok, f, c = cross1(n, nid)
            if not ok or unit is None:
                return ok, f, c
            li, i, j = g.split(n)
            off2 = 2 * g.xs[i] - xc2  # twice the distance to the axis, signed
            mn = g.node(li, g.nx - 1 - i, j)
            if ukind == "pair":
                # the wire stays on its side, clear of its mirror image, which must be free too
                thr = 2 * self._side_clearance(nid, li)
                if side * off2 < thr:
                    return False, set(), 0.0
                ok2, f2, c2 = cross1(mn, partner)
                return ok2, f | f2, c + c2
            if off2 > 0:  # self-symmetric: the left half, plus the axis
                return False, set(), 0.0
            if mn != n:
                ok2, f2, _ = cross1(mn, nid)
                return ok2, f | f2, c
            return True, f, c

        # search state = node * 3 + k. k = 0: free; 1: just entered by a via (or a source);
        # 2: only short steps since the last via, which forbids a new via (two cuts closer than
        # the via pitch).
        best: dict[int, float] = {}
        prev: dict[int, int] = {}
        heap: list[tuple[float, float, int]] = []
        for s in sources:
            ok, _, extra = cross(s)
            if ok:
                best[s * 3 + 1] = extra
                heapq.heappush(heap, (extra + h(s), extra, s * 3 + 1))
        while heap:
            _, gcost, st = heapq.heappop(heap)
            if gcost > best.get(st, float("inf")):
                continue
            n, k = divmod(st, 3)
            if n in targets and not (pin_target and k == 2):
                path = [n]
                cur = st
                while cur in prev:
                    cur = prev[cur]
                    path.append(cur // 3)
                path.reverse()
                victims: set[int] = set()
                for q in path:
                    victims |= self._foreign(q, nid) - {nid}
                    if unit is not None and unit[0] == "pair":
                        qi = g.split(q)
                        mq = g.node(qi[0], g.nx - 1 - qi[1], qi[2])
                        victims |= self._foreign(mq, unit[1]) - {unit[1]}
                return path, victims
            for m, c, kind in self._neighbours(n, nid):
                if kind == "via" and (k == 2 or self._recent_via(prev, st, n, m, nid)):
                    continue
                ok, _, extra = cross(m)
                if not ok:
                    continue
                nk = 1 if kind == "via" else (2 if kind == "short" and k else 0)
                ms = m * 3 + nk
                ng = gcost + c + extra + self.o.history * self.pitch * self.hist.get(m, 0.0)
                if ng < best.get(ms, float("inf")):
                    best[ms] = ng
                    prev[ms] = st
                    heapq.heappush(heap, (ng + h(m), ng, ms))
        return None

    def _recent_via(self, prev: dict[int, int], st: int, n: Node, m: Node, nid: int) -> bool:
        """The search path leading to state `st` has a via of the same cut layer closer than the
        cut pitch to the via from `n` to `m` (a detour must not get around the short-step rule)."""
        g = self.grid
        need = self.cut_pitch * (2 if nid in self.multi else 1)
        li, i, j = g.split(n)
        cut = min(li, g.split(m)[0])
        x, y = g.xs[i], g.ys[j]
        cur = st
        for _ in range(12):
            p = prev.get(cur)
            if p is None:
                return False
            la, ia, ja = g.split(cur // 3)
            lb = g.split(p // 3)[0]
            if la != lb and min(la, lb) == cut and (ia, ja) != (i, j):
                dx, dy = g.xs[ia] - x, g.ys[ja] - y
                if dx * dx + dy * dy < need * need:
                    return True
            cur = p
        return False

    def _search_checked(
        self,
        nid: int,
        sources: list[Node],
        targets: set[Node],
        soft: bool,
        pin_target: bool = False,
        src: tuple[str, str] | None = None,
        dst: tuple[str, str] | None = None,
    ) -> tuple[list[Node], set[int]] | None:
        """`_search`, then check that no two cuts of the net in the path are closer than the cut
        pitch (a detour can reset the search's short-step rule); a via that breaks it is banned
        and the search repeated."""
        g = self.grid
        need = self.cut_pitch * (2 if nid in self.multi else 1)
        self.ban = set()
        try:
            for _ in range(8):
                res = self._search(nid, sources, targets, soft, pin_target)
                if res is None:
                    return None
                path = res[0]
                cuts: list[tuple[int, int, int, bool]] = []  # (cut, i, j, lands on a pin)
                if src is not None and (src[0], src[1], path[0]) in self.access_via:
                    c0 = self.cut_of[self.access_via[(src[0], src[1], path[0])].name]
                    cuts.append((c0, *g.split(path[0])[1:], True))
                for a, b in zip(path, path[1:], strict=False):
                    if g.split(a)[0] != g.split(b)[0]:
                        cuts.append((min(g.split(a)[0], g.split(b)[0]), *g.split(a)[1:], False))
                if dst is not None and (dst[0], dst[1], path[-1]) in self.access_via:
                    c1 = self.cut_of[self.access_via[(dst[0], dst[1], path[-1])].name]
                    cuts.append((c1, *g.split(path[-1])[1:], True))
                bad: set[tuple[int, int, int]] = set()
                for x, (c1_, i1, j1, l1) in enumerate(cuts):
                    for c2_, i2, j2, l2 in cuts[x + 1 :]:
                        if c1_ != c2_ or (i1, j1) == (i2, j2):
                            continue
                        dx, dy = g.xs[i1] - g.xs[i2], g.ys[j1] - g.ys[j2]
                        if dx * dx + dy * dy < need * need:
                            if not l2:
                                bad.add((c2_, i2, j2))
                            elif not l1:
                                bad.add((c1_, i1, j1))
                            else:
                                return None  # two landing vias too close: nothing to move
                if not bad:
                    return res
                self.ban |= bad
            return None
        finally:
            self.ban = set()

    # ------------------------------------------------------------ nets

    def _mir(self, n: Node) -> Node:
        """The mirror image of a mesh point about the symmetry axis."""
        g = self.grid
        li, i, j = g.split(n)
        return g.node(li, g.nx - 1 - i, j)

    def _side_clearance(self, nid: int, li: int) -> int:
        """How far a wire of net `nid` stays from the axis so that it clears its mirror image."""
        lay = self.layers[li]
        w = max(self.wid.get(nid, 0), lay.width)
        return max(w // 2, self.pad // 2) + lay.spacing_for(w) // 2 + 5

    def _note_vias(
        self,
        nid: int,
        edges: set[tuple[Node, Node]],
        landed: list[tuple[tuple[str, str], Node]],
        mirrored: bool = False,
    ) -> None:
        """Remember where the net has vias (cuts of one net keep the cut pitch)."""
        g = self.grid
        pts = self.via_pts.setdefault(nid, set())
        found: set[tuple[int, int, int]] = set()
        for a, b in edges:
            la, ia, ja = g.split(a)
            lb = g.split(b)[0]
            if la != lb:
                found.add((min(la, lb), ia, ja))
        for key, node in landed:
            vd = self.access_via.get((key[0], key[1], node))
            if vd is not None:
                _, i, j = g.split(node)
                found.add((self.cut_of[vd.name], i, j))
        pts |= found
        if mirrored:
            pts |= {(c, g.nx - 1 - i, j) for c, i, j in found}

    def _route_net(self, net: RoutingNet, soft: bool) -> tuple[bool, set[int], str]:
        """Route (and commit) a whole net. Returns (ok, ripped nets, reason when not ok).

        A symmetric unit routes its representative pins; every path found is committed with its
        mirror image (to the partner net of a pair, to the net itself when self-symmetric)."""
        nid = self.net_id[net.name]
        g = self.grid
        unit = self.unit.get(nid)
        pins = self.reps.get(nid) or list(dict.fromkeys((r.instance, r.pin) for r in net.pins))
        for key in pins:
            if not self.access.get(key):
                return False, set(), f"pin {key[0]}.{key[1]} has no usable access point"
        tree: set[Node] = set()
        edges: set[tuple[Node, Node]] = set()
        terms: list[tuple[PinRef, Node]] = []
        victims: set[int] = set()
        self._rip(nid)
        todo = list(pins)
        cross_pin: tuple[str, str] | None = None
        if unit is not None and unit[0] == "self":
            cross_pin = next((k for k in pins if self.pin_map.get(k) != k), None)
            if cross_pin is not None:  # a mirrored pin pair: the net must cross the axis
                todo.remove(cross_pin)
                todo.insert(0, cross_pin)

        def centre(key: tuple[str, str]) -> tuple[float, float]:
            pts = [g.xy(n) for n in self.access[key]]
            return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)

        def mirror_edge(e: tuple[Node, Node]) -> tuple[Node, Node]:
            a, b = self._mir(e[0]), self._mir(e[1])
            return (min(a, b), max(a, b))

        def commit(
            path: list[Node], landed: list[tuple[tuple[str, str], Node]], crossing: bool = False
        ) -> None:
            new_edges = {(min(a, b), max(a, b)) for a, b in zip(path, path[1:], strict=False)}
            nodes = set(path)
            if unit is not None and unit[0] == "self":
                nodes |= {self._mir(q) for q in path}
                new_edges |= {mirror_edge(e) for e in new_edges}
                if crossing and self.cross_step:  # a wire step over the axis joins the halves
                    m = self._mir(path[-1])
                    new_edges.add((min(path[-1], m), max(path[-1], m)))
                terms.extend(
                    (PinRef(instance=self.pin_map[k][0], pin=self.pin_map[k][1]), self._mir(n))
                    for k, n in landed
                )
                self._note_vias(nid, new_edges, landed, mirrored=True)
            else:
                self._note_vias(nid, new_edges, landed)
            terms.extend((PinRef(instance=k[0], pin=k[1]), n) for k, n in landed)
            tree.update(nodes)
            edges.update(new_edges)
            self._commit_nodes(nid, nodes)  # own wires count for the next connection
            self.edges_of[nid] = set(edges)
            self.terms_of[nid] = list(terms)
            if unit is not None and unit[0] == "pair":
                twin = unit[1]
                self._commit_nodes(twin, {self._mir(q) for q in nodes})
                self.edges_of[twin] = {mirror_edge(e) for e in edges}
                self.terms_of[twin] = [
                    (PinRef(instance=self.pin_map[(r.instance, r.pin)][0],
                            pin=self.pin_map[(r.instance, r.pin)][1]), self._mir(n))
                    for r, n in terms
                ]  # fmt: skip
                self.via_pts[twin] = {
                    (c, g.nx - 1 - i, j) for c, i, j in self.via_pts.get(nid, set())
                }

        first = todo.pop(0)
        tree_seed = set(self.access[first])
        started = False
        if cross_pin is not None:  # the first pin connects to the axis; its mirror pin follows
            if not self.axis_nodes:
                return False, victims, "no mesh line on the symmetry axis"
            res = self._search_checked(
                nid, self.access[first], self.axis_nodes, soft, False, first, None
            )
            if res is None:
                self._rip(nid)
                return False, victims, f"no path from {first[0]}.{first[1]} to the symmetry axis"
            path, vic = res
            victims |= vic
            for v in vic:
                self._rip(v)
            commit(path, [(first, path[0])], crossing=True)
            started = True
        while todo:
            # next pin: closest to what is connected so far
            pts = [g.xy(n) for n in (tree if started else tree_seed)]

            def dist(key: tuple[str, str], pts: list[tuple[int, int]] = pts) -> float:
                cx, cy = centre(key)
                return min(abs(cx - x) + abs(cy - y) for x, y in pts)

            nxt = min(todo, key=lambda k: (dist(k), k))
            todo.remove(nxt)
            if started:
                res = self._search_checked(nid, self.access[nxt], tree, soft, False, nxt, None)
                if res is None:
                    self._rip(nid)
                    return False, victims, f"no path for pin {nxt[0]}.{nxt[1]}"
                path, vic = res
                landed = [(nxt, path[0])]
            else:
                res = self._search_checked(
                    nid, self.access[first], set(self.access[nxt]), soft, True, first, nxt
                )
                if res is None:
                    return (
                        False,
                        victims,
                        f"no path from {first[0]}.{first[1]} to {nxt[0]}.{nxt[1]}",
                    )
                path, vic = res
                landed = [(first, path[0]), (nxt, path[-1])]
                started = True
            victims |= vic
            for v in vic:  # crossed nets are ripped now; the caller queues them again
                self._rip(v)
            commit(path, landed)
        return True, victims, ""

    # ------------------------------------------------------------ constraints

    def _note(self, text: str) -> None:
        self.messages.append(text)

    def _net_settings(self, todo: list[RoutingNet]) -> list[RoutingNet]:
        """Per-net wire width and layer range. A net whose constraint cannot be honoured is
        reported (reason per net) and left unrouted, never routed with the constraint dropped."""
        tech = self.p.tech
        names = [lay.name for lay in self.layers]
        tech_names = [lay.name for lay in tech.layers]
        nl = len(self.layers)
        min_w = max(lay.width for lay in self.layers)
        grid2 = 2 * self.snap
        keep: list[RoutingNet] = []
        for net in todo:
            nid = self.net_id[net.name]
            why = ""
            if net.width:
                w = -(-net.width // grid2) * grid2
                limit = min((lay.max_width for lay in self.layers if lay.max_width), default=0)
                if w < min_w:
                    self._note(
                        f"constraint {net.name}: width {tech.um(net.width):g} um is below the "
                        f"minimum {tech.um(min_w):g} um; the minimum is used"
                    )
                elif limit and w > limit:
                    why = (
                        f"width {tech.um(w):g} um exceeds the layers' maximum width "
                        f"{tech.um(limit):g} um"
                    )
                elif w > min_w:
                    self.wid[nid] = w
                    if any(lay.min_cut_width and w >= lay.min_cut_width for lay in self.layers):
                        self.multi.add(nid)
                        self._note(
                            f"constraint {net.name}: width {tech.um(w):g} um needs two cuts per "
                            "via by the tech's minimum-cut rule: vias between routing layers "
                            "have two cuts, vias landing on pins have one"
                        )
            if not why and (net.min_layer or net.max_layer):
                lo, hi = 0, nl - 1
                for what, name in (("min_layer", net.min_layer), ("max_layer", net.max_layer)):
                    if not name:
                        continue
                    if name not in tech_names:
                        why = f"{what} {name!r} is not a layer of the tech"
                        break
                    k = tech_names.index(name) - 1  # index among the routed layers (Metal1 = -1)
                    if what == "min_layer":
                        lo = max(lo, k)
                        if k > nl - 1:
                            why = (
                                f"min_layer {name} is above the routed layers "
                                f"({names[0]}..{names[-1]}; raise options.layers)"
                            )
                    else:
                        hi = min(hi, k)
                        if k < 0:
                            why = f"max_layer {name} is below the routed layers ({names[0]}..)"
                if not why and lo > hi:
                    why = f"layer range {net.min_layer or '-'}..{net.max_layer or '-'} is empty"
                if not why and (lo > 0 or hi < nl - 1):
                    self.allow[nid] = [lo <= k <= hi for k in range(nl)]
            if why:
                self.pre_failed[net.name] = f"constraint not honoured: {why}"
            else:
                keep.append(net)
        return keep

    def _sym_fail(self, net: RoutingNet, why: str, other: str | None = None) -> None:
        what = f"{net.name}/{other}" if other else net.name
        self.sym_msgs.append(f"symmetry {what}: not honoured, routed independently: {why}")

    def _set_access(self, key: tuple[str, str], nodes: list[Node]) -> None:
        self.access_orig.setdefault(key, self.access.get(key, []))
        self.access[key] = nodes

    def _pair_up(self, todo: list[RoutingNet]) -> None:
        """Set up the symmetric units: mirror pin mapping and access sets, sides, the axis nodes."""
        asked = [n for n in todo if n.symmetric_with or n.self_symmetric]
        if not asked:
            return
        if self.sym_x2 is None:
            seen: set[str] = set()
            for n in asked:
                if n.name not in seen:  # one message per pair
                    self._sym_fail(n, self.sym_why, n.symmetric_with)
                    seen.update((n.name, n.symmetric_with or n.name))
            return
        by_name = {n.name: n for n in todo}
        done: set[str] = set()
        for net in asked:
            if net.name in done:
                continue
            done.add(net.name)
            if net.symmetric_with:
                other = by_name.get(net.symmetric_with)
                if other is None or other.symmetric_with != net.name:
                    pre = self.pre_failed.get(net.symmetric_with)
                    self._sym_fail(
                        net,
                        f"partner net {net.symmetric_with} is "
                        + (f"not routed ({pre})" if pre else "not a net with two or more pins"),
                    )
                    continue
                done.add(other.name)
                why = self._pair_two(net, other)
                if why:
                    self._sym_fail(net, why, other.name)
            else:
                why = self._self_sym(net)
                if why:
                    self._sym_fail(net, why)

    def _pins_of(self, net: RoutingNet) -> list[tuple[str, str]]:
        return list(dict.fromkeys((r.instance, r.pin) for r in net.pins))

    def _pair_two(self, a: RoutingNet, b: RoutingNet) -> str:
        g = self.grid
        c2 = self.sym_x2 or 0
        ida, idb = self.net_id[a.name], self.net_id[b.name]
        pa, pb = self._pins_of(a), self._pins_of(b)
        if len(pa) != len(pb):
            return f"{a.name} has {len(pa)} pins, {b.name} has {len(pb)} (the nets do not mirror)"
        xs = [2 * g.xs[g.split(n)[1]] - c2 for k in pa for n in self.access[k]]
        if not xs:
            return f"{a.name} has no pin access points"
        if all(x > 0 for x in xs):
            side = 1
        elif all(x < 0 for x in xs):
            side = -1
        else:
            return f"the pins of {a.name} are on both sides of the axis (or on it)"
        used: set[tuple[str, str]] = set()
        new_a: dict[tuple[str, str], list[Node]] = {}
        new_b: dict[tuple[str, str], list[Node]] = {}
        mapping: dict[tuple[str, str], tuple[str, str]] = {}
        for ka in pa:
            sa = [
                n
                for n in self.access[ka]
                if side * (2 * g.xs[g.split(n)[1]] - c2)
                >= 2 * self._side_clearance(ida, g.split(n)[0])
            ]
            mir = {self._mir(n) for n in sa}
            best = max(
                ((len(mir & set(self.access[kb])), kb) for kb in pb if kb not in used),
                default=(0, None),
            )
            if best[1] is None or best[0] == 0:
                return (
                    f"pin {ka[0]}.{ka[1]} of {a.name} has no mirror image pin on {b.name} "
                    "(access points do not mirror: the placement is not mirrored there, or the "
                    "points are blocked)"
                )
            kb = best[1]
            used.add(kb)
            sb = set(self.access[kb])
            new_a[ka] = [n for n in sa if self._mir(n) in sb]
            new_b[kb] = [self._mir(n) for n in new_a[ka]]
            mapping[ka], mapping[kb] = kb, ka
        if any(not v for v in new_a.values()):
            return "no pin access point survives mirroring (blocked or too close to the axis)"
        for k, v in new_a.items():
            self._set_access(k, v)
        for k, v in new_b.items():
            self._set_access(k, v)
        self.pin_map.update(mapping)
        self.twin[ida], self.twin[idb] = idb, ida
        self.leader_of[idb] = ida
        self.unit[ida] = ("pair", idb, side)
        return ""

    def _self_sym(self, net: RoutingNet) -> str:
        g = self.grid
        c2 = self.sym_x2 or 0
        nid = self.net_id[net.name]
        pins = self._pins_of(net)

        def left(n: Node) -> bool:
            return 2 * g.xs[g.split(n)[1]] <= c2

        used: set[tuple[str, str]] = set()
        reps: list[tuple[str, str]] = []
        mapping: dict[tuple[str, str], tuple[str, str]] = {}
        new: dict[tuple[str, str], list[Node]] = {}
        for k in pins:
            if k in used:
                continue
            used.add(k)
            sk = set(self.access[k])
            mir = {self._mir(n) for n in sk}
            if mir & sk:  # a pin that is mirror-symmetric itself (on the axis)
                new[k] = [n for n in self.access[k] if self._mir(n) in sk and left(n)]
                mapping[k] = k
                reps.append(k)
                continue
            best = max(
                ((len(mir & set(self.access[q])), q) for q in pins if q not in used),
                default=(0, None),
            )
            if best[1] is None or best[0] == 0:
                return (
                    f"pin {k[0]}.{k[1]} has no mirror image pin on the net (the pins do not "
                    "mirror about the axis: e.g. a device of the net sits off the axis)"
                )
            q = best[1]
            used.add(q)
            sq = set(self.access[q])
            mean = sum(g.xs[g.split(n)[1]] for n in sk) / len(sk)
            rep, oth = (k, q) if 2 * mean < c2 else (q, k)
            soth = sq if rep == k else sk
            new[rep] = [n for n in self.access[rep] if self._mir(n) in soth and left(n)]
            new[oth] = [self._mir(n) for n in new[rep]]
            mapping[rep], mapping[oth] = oth, rep
            reps.append(rep)
        if any(not v for v in new.values()):
            return "no pin access point survives mirroring on the left half"
        crossing = any(mapping[k] != k for k in reps)
        self.cross_step = not any(2 * x == c2 for x in g.xs)
        if self.cross_step:  # nodes just left of the axis on horizontal layers: a step crosses it
            i0 = g.nx // 2 - 1
            ok = (
                g.nx % 2 == 0
                and g.xs[i0] + g.xs[i0 + 1] == c2
                and g.xs[i0 + 1] - g.xs[i0] >= self.cut_pitch * (2 if nid in self.multi else 1)
            )
            axis = [
                g.node(li, i0, j)
                for li in range(g.nl)
                if self.layers[li].direction == "horizontal"
                for j in range(g.ny)
                if ok
            ]
        else:
            axis = [
                g.node(li, i, j)
                for i, x in enumerate(g.xs)
                if 2 * x == c2
                for li in range(g.nl)
                for j in range(g.ny)
            ]
        if crossing and not axis:
            return (
                "no way across the symmetry axis (no mesh line on it, no mirrored pair next to it)"
            )
        for k, v in new.items():
            self._set_access(k, v)
        self.pin_map.update(mapping)
        self.reps[nid] = reps
        self.unit[nid] = ("self", -1, -1)
        self.axis_nodes |= set(axis)
        return ""

    def _unpair(self, nid: int) -> None:
        """Give up the symmetric routing of a unit: its nets route independently."""
        for k in [nid, self.twin.get(nid)]:
            if k is None:
                continue
            self.unit.pop(k, None)
            self.leader_of.pop(k, None)
            self.reps.pop(k, None)
            self.twin.pop(k, None)
            for key in self._pins_of(self.net_obj[k]):
                if key in self.access_orig:
                    self.access[key] = self.access_orig.pop(key)
                self.pin_map.pop(key, None)

    def run(self) -> Routing:
        p = self.p
        todo: list[RoutingNet] = []
        for net in p.nets:
            distinct = {(r.instance, r.pin) for r in net.pins}
            if len(distinct) < 2:
                continue
            self.net_id[net.name] = len(self.net_id)
            todo.append(net)
        all_nets = list(todo)
        self.net_obj = {self.net_id[n.name]: n for n in todo}
        todo = self._net_settings(todo)
        self._static_blocks()
        for net in todo:
            self._compute_access(net)
        # a pin whose shape no mesh point serves gets a track through the shape's middle
        # (the lattice missed it, or the points it had were too close to other metal)
        bare = [
            (ref, s.rect)
            for net in todo
            for ref in net.pins
            if not self.access.get((ref.instance, ref.pin))
            for s, _ in self._land_shapes(ref)
        ]
        if bare:
            for _, r in bare:
                self.extra_x.add(r.cx2 // 2)
                self.extra_y.add(r.cy2 // 2)
            self._reset()
            self._static_blocks()
            for net in todo:
                self._compute_access(net)
        self._pair_up(todo)

        def hpwl(net: RoutingNet) -> float:
            pts = [self.grid.xy(n) for k in {(r.instance, r.pin) for r in net.pins}
                   for n in self.access.get(k, [])[:1]]  # fmt: skip
            if not pts:
                return 0.0
            return (max(x for x, _ in pts) - min(x for x, _ in pts)) + (
                max(y for _, y in pts) - min(y for _, y in pts)
            )

        key = {
            "hpwl": lambda n: (hpwl(n), n.name),
            "hpwl_desc": lambda n: (-hpwl(n), n.name),
            "fanout": lambda n: (-len(n.pins), hpwl(n), n.name),
        }[self.o.order]
        by_name = {n.name: n for n in todo}
        name_of = {i: n for n, i in self.net_id.items()}
        # a mirrored follower is routed with its leader
        queue = sorted((n for n in todo if self.net_id[n.name] not in self.leader_of), key=key)
        lead = {
            n.name: by_name[name_of[self.leader_of[self.net_id[n.name]]]]
            if self.net_id[n.name] in self.leader_of
            else n
            for n in todo
        }
        tries: dict[str, int] = defaultdict(int)
        failed: dict[str, str] = dict(self.pre_failed)
        ripups = 0
        budget = max(self.o.max_ripups, 0) * max(len(todo), 1)
        done = 0
        while queue:
            net = queue.pop(0)
            ok, _, why = self._route_net(net, soft=False)
            if not ok and tries[net.name] < self.o.max_ripups and ripups < budget:
                tries[net.name] += 1
                ok, victims, why2 = self._route_net(net, soft=True)
                self.ctx.log(
                    f"maze: {net.name} blocked ({why}); rip-up try {tries[net.name]}: "
                    f"{'crossing ' + str([name_of[v] for v in sorted(victims)]) if ok else why2}"
                )
                ripups += len(victims)
                names = [n for n, i in self.net_id.items() if i in victims]
                for vn in sorted({lead[n].name for n in names if n in lead}, reverse=True):
                    queue.insert(0, by_name[vn])
                    failed.pop(vn, None)
                if not ok:
                    why = why2 or why
            if not ok:
                nid = self.net_id[net.name]
                if nid in self.unit:  # symmetric routing failed: route the nets independently
                    twin = self.twin.get(nid)
                    members = [net] + ([by_name[name_of[twin]]] if twin is not None else [])
                    partner = name_of[twin] if twin is not None else None
                    self._sym_fail(net, f"no mirrored route ({why})", partner)
                    self._unpair(nid)
                    for m in members:
                        lead[m.name] = m
                        tries[m.name] = 0
                    for m in reversed(members):
                        queue.insert(0, m)
                    continue
                failed[net.name] = why
            else:
                failed.pop(net.name, None)
                done += 1
                self.ctx.progress(done / max(len(todo), 1), f"routed {net.name}")
        # nets whose routing was ripped up last and never re-routed
        for net in todo:
            nid = self.net_id[net.name]
            if nid not in self.nodes_of and net.name not in failed:
                failed[net.name] = "ripped up and not re-routed"
        out = self._emit(all_nets, failed)
        out.metrics = {
            **routing_metrics(p, out).flat(p.tech.dbu_per_um),
            "ripups": ripups,
            "grid_nodes": self.grid.nx * self.grid.ny * self.grid.nl,
        }
        self._report_symmetry(out)
        out.messages.extend(self.messages)
        out.messages.extend(self.sym_msgs)
        for name, why in sorted(failed.items()):
            out.messages.append(f"unrouted {name}: {why}")
        return out

    def _report_symmetry(self, out: Routing) -> None:
        """Check the mirrored nets numerically on the emitted geometry and report the result."""
        c2 = self.sym_x2
        if c2 is None:
            return
        name_of = {i: n for n, i in self.net_id.items()}

        def geom(net: str, mirror: bool) -> set[tuple[object, ...]]:
            def mx(x: int) -> int:
                return c2 - x if mirror else x

            segs: set[tuple[object, ...]] = set()
            for w in out.wires:
                if w.net == net:
                    pts = sorted((mx(q.x), q.y) for q in w.points)
                    segs.add(("w", w.layer, w.width, pts[0], pts[-1]))
            for v in out.vias:
                if v.net == net:
                    segs.add(("v", v.via, mx(v.x), v.y))
            return segs

        pairs = selfs = 0
        for nid, (kind, partner, _) in sorted(self.unit.items()):
            a = name_of[nid]
            if kind == "pair":
                b = name_of[partner]
                if a in out.unrouted or b in out.unrouted:
                    continue
                exact = geom(a, True) == geom(b, False)
                n = len(geom(a, False))
                pairs += 1
                self.messages.append(
                    f"symmetry {a}/{b}: "
                    + (f"mirrored exactly ({n} shapes)" if exact else "mirror check FAILED")
                )
            else:
                if a in out.unrouted:
                    continue
                exact = geom(a, True) == geom(a, False)
                selfs += 1
                self.messages.append(
                    f"symmetry {a}: "
                    + ("self-symmetric exactly" if exact else "self-symmetry check FAILED")
                )
        out.metrics["symmetric_pairs"] = pairs
        out.metrics["self_symmetric_nets"] = selfs

    # ------------------------------------------------------------ output

    def _emit(self, todo: list[RoutingNet], failed: dict[str, str]) -> Routing:
        g = self.grid
        wires: list[Wire] = []
        vias: list[ViaInst] = []
        for net in todo:
            if net.name in failed:
                continue
            nid = self.net_id[net.name]
            nodes = self.nodes_of.get(nid, set())
            edges = self.edges_of.get(nid, set())
            seen_via: set[tuple[str, int, int]] = set()
            by_layer: dict[int, list[Node]] = defaultdict(list)
            for n in nodes:
                by_layer[g.split(n)[0]].append(n)
            adj: dict[Node, set[Node]] = defaultdict(set)
            for a, b in edges:
                adj[a].add(b)
                adj[b].add(a)
            for li, lnodes in sorted(by_layer.items()):
                lay = self.layers[li]
                width = self.wid.get(nid) or lay.width
                vertical = lay.direction == "vertical"
                visited: set[Node] = set()
                for start in sorted(lnodes, key=lambda n: (g.split(n)[1], g.split(n)[2])):
                    if start in visited:
                        continue
                    # a run: nodes of this layer connected through edges along the track
                    run = [start]
                    visited.add(start)
                    stack = [start]
                    while stack:
                        cur = stack.pop()
                        for nb in adj[cur]:
                            if g.split(nb)[0] == li and nb not in visited:
                                visited.add(nb)
                                run.append(nb)
                                stack.append(nb)
                    pts = sorted((g.xy(n) for n in run), key=lambda t: t[1] if vertical else t[0])
                    seq = [pts[0], pts[-1]] if len(pts) > 1 else [pts[0]]
                    wires.append(
                        Wire(net=net.name, layer=lay.name, width=width,
                             points=[Point(x=x, y=y) for x, y in seq])
                    )  # fmt: skip
            for a, b in sorted(edges):
                la, ia, ja = g.split(a)
                lb, ib, jb = g.split(b)
                if la != lb:
                    lo = min(la, lb)
                    vd = self.vias[lo]
                    key3 = (vd.name if vd else "", ia, ja)
                    if vd and key3 not in seen_via:
                        seen_via.add(key3)
                        # a wide net: two cuts side by side (the wire covers both pads)
                        half = self.cut_pitch // 2
                        for off in (-half, half) if nid in self.multi else (0,):
                            vias.append(
                                ViaInst(net=net.name, via=vd.name, x=g.xs[ia] + off, y=g.ys[ja])
                            )
            for ref, node in self.terms_of.get(nid, []):
                _, i, j = g.split(node)
                land = self.access_via.get((ref.instance, ref.pin, node))
                if land is not None:  # the pin is on another layer than the node: its via
                    key3 = (land.name, i, j)
                    if key3 not in seen_via:
                        seen_via.add(key3)
                        vias.append(
                            ViaInst(
                                net=net.name,
                                via=land.name,
                                x=g.xs[i],
                                y=g.ys[j],
                                landing_layer=self.landing_layer.get((ref.instance, ref.pin, node)),
                            )
                        )
        return Routing(wires=wires, vias=vias, unrouted=sorted(failed))
