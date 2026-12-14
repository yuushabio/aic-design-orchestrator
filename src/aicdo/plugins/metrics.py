"""Quality metrics of placements and routings (geometry only; real DRC/LVS lives in verify).

All lengths are dbu, areas dbu^2, unless the field name ends in `_um` / `_um2`.
"""

from __future__ import annotations

from collections import defaultdict

from pydantic import BaseModel, Field

from aicdo.ir.handoff import entry_of
from aicdo.ir.physical import (
    Placement,
    PlacementProblem,
    Rect,
    Routing,
    RoutingProblem,
    placed_rect,
    transform_rect,
)

# ------------------------------------------------------------------ placement


class PlacementMetrics(BaseModel):
    hpwl: float = Field(0, description="Sum of net half-perimeter wirelengths (dbu)")
    hpwl_um: float = 0
    bbox_width: int = 0
    bbox_height: int = 0
    bbox_area: int = 0
    bbox_area_um2: float = 0
    aspect: float = Field(0, description="bbox width / height")
    block_area: int = 0
    utilization: float = Field(0, description="Sum of block areas / bbox area")
    overlap_area: int = 0
    overlap_pairs: int = 0
    symmetry_error: float = Field(0, description="Sum over symmetry pairs (dbu)")
    unplaced: list[str] = Field(default_factory=list)
    violations: list[str] = Field(default_factory=list)

    @property
    def n_violations(self) -> int:
        return len(self.violations)

    def flat(self) -> dict[str, float | int | str]:
        """Scalars only, for `Placement.metrics` and tables."""
        return {
            "hpwl_um": round(self.hpwl_um, 4),
            "bbox_area_um2": round(self.bbox_area_um2, 4),
            "aspect": round(self.aspect, 4),
            "utilization": round(self.utilization, 4),
            "overlap_area": self.overlap_area,
            "overlap_pairs": self.overlap_pairs,
            "symmetry_error": round(self.symmetry_error, 4),
            "violations": self.n_violations,
            "unplaced": len(self.unplaced),
        }


def instance_rects(problem: PlacementProblem, placement: Placement) -> dict[str, Rect]:
    """Placed (oriented) bbox of every placed instance."""
    placed = placement.by_name()
    out: dict[str, Rect] = {}
    for inst in problem.instances:
        pl = placed.get(inst.name)
        if pl is not None:
            out[inst.name] = placed_rect(problem.blocks[inst.block], pl)
    return out


def pin_center2(
    problem: PlacementProblem, placement: Placement, instance: str, pin: str
) -> tuple[int, int] | None:
    """Twice the centre of a pin's bbox in layout coordinates (None if unplaced/unknown).

    A pin without shapes (or an unknown pin name) falls back to the instance centre.
    """
    placed = placement.by_name().get(instance)
    if placed is None:
        return None
    try:
        blk = problem.block_of(instance)
    except KeyError:
        return None
    p = blk.pin(pin)
    box: Rect | None = None
    if p is not None:
        for s in p.shapes:
            box = s.rect if box is None else box.union(s.rect)
    if box is None:
        box = Rect(x1=0, y1=0, x2=blk.width, y2=blk.height)
    moved = transform_rect(box, placed.orient, blk.width, blk.height, placed.x, placed.y)
    return moved.cx2, moved.cy2


def hpwl(problem: PlacementProblem, placement: Placement) -> float:
    """Half-perimeter wirelength over nets with at least two placed pins (dbu)."""
    total = 0.0
    for net in problem.nets:
        pts = [
            c
            for ref in net.pins
            if (c := pin_center2(problem, placement, ref.instance, ref.pin)) is not None
        ]
        if len(pts) < 2:
            continue
        xs = [c[0] for c in pts]
        ys = [c[1] for c in pts]
        total += ((max(xs) - min(xs)) + (max(ys) - min(ys))) / 2
    return total


def _symmetry(
    problem: PlacementProblem, rects: dict[str, Rect], tol: float
) -> tuple[float, list[str]]:
    """Total mirror error of the symmetry pairs, and the pairs that exceed `tol`.

    Pairs sharing an axis orientation share one axis, taken as the mean of their midpoints.
    For a vertical axis the partners must have equal centre y and mirrored centre x.
    """
    cons = problem.constraints
    # symmetry_groups: every group has its own axis; else the flat pairs are the one group
    sets = [g.pairs for g in cons.symmetry_groups] or [cons.symmetry_pairs]
    total = 0.0
    bad: list[str] = []
    for axis, pairs in (
        (a, [p for p in ps if p.a in rects and p.b in rects])
        for ps in sets
        for a in ("vertical", "horizontal")
    ):
        group = [p for p in pairs if p.axis == axis]
        if not group:
            continue
        # along = coordinate mirrored about the axis, across = coordinate that must be equal
        if axis == "vertical":
            mid = [(rects[p.a].cx2 + rects[p.b].cx2) / 4 for p in group]
        else:
            mid = [(rects[p.a].cy2 + rects[p.b].cy2) / 4 for p in group]
        axis_pos = sum(mid) / len(mid)
        for p, m in zip(group, mid, strict=True):
            a, b = rects[p.a], rects[p.b]
            across = abs(a.cy2 - b.cy2) / 2 if axis == "vertical" else abs(a.cx2 - b.cx2) / 2
            err = across + abs(m - axis_pos)
            total += err
            if err > tol:
                bad.append(f"symmetry {p.a}/{p.b} ({axis}) off by {err:g}")
    return total, bad


def _edge(r: Rect, edge: str) -> float:
    return {
        "left": r.x1,
        "right": r.x2,
        "bottom": r.y1,
        "top": r.y2,
        "center_x": r.cx2 / 2,
        "center_y": r.cy2 / 2,
    }[edge]


def placement_metrics(
    problem: PlacementProblem, placement: Placement, tolerance: float = 0.0
) -> PlacementMetrics:
    """HPWL, bbox area, aspect, overlap, symmetry error and constraint violations.

    `tolerance` (dbu) is the slack for alignment, symmetry and fixed-position checks.
    """
    tech = problem.tech
    rects = instance_rects(problem, placement)
    m = PlacementMetrics()
    m.unplaced = [i.name for i in problem.instances if i.name not in rects]
    m.violations += [f"instance {n} is not placed" for n in m.unplaced]
    if rects:
        box = next(iter(rects.values()))
        for r in rects.values():
            box = box.union(r)
        m.bbox_width, m.bbox_height = box.width, box.height
        m.bbox_area = box.width * box.height
        m.aspect = box.width / box.height if box.height else 0.0
        m.block_area = sum(r.width * r.height for r in rects.values())
        m.utilization = m.block_area / m.bbox_area if m.bbox_area else 0.0
    m.bbox_area_um2 = m.bbox_area / (tech.dbu_per_um**2)
    m.hpwl = hpwl(problem, placement)
    m.hpwl_um = m.hpwl / tech.dbu_per_um
    names = sorted(rects)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            ov = rects[a].overlap_area(rects[b])
            if ov:
                m.overlap_area += ov
                m.overlap_pairs += 1
    m.symmetry_error, sym_bad = _symmetry(problem, rects, tolerance)
    m.violations += sym_bad
    c = problem.constraints
    for al in c.alignment:
        have = [rects[d] for d in al.devices if d in rects]
        vals = [_edge(r, al.edge) for r in have]
        if vals and max(vals) - min(vals) > tolerance:
            m.violations.append(f"alignment {al.edge} of {','.join(al.devices)}")
    for od in c.ordering:
        seq = [(d, rects[d]) for d in od.devices if d in rects]
        for (da, ra), (db, rb) in zip(seq, seq[1:], strict=False):
            behind = rb.x1 < ra.x2 if od.direction == "left_to_right" else rb.y1 < ra.y2
            if behind:
                m.violations.append(f"ordering {od.direction}: {da} before {db}")
    for fx in c.fixed:
        pl = placement.by_name().get(fx.device)
        if pl is None:
            continue
        ex, ey = tech.to_dbu(fx.x_um), tech.to_dbu(fx.y_um)
        if abs(pl.x - ex) > tolerance or abs(pl.y - ey) > tolerance:
            m.violations.append(f"fixed {fx.device} at ({pl.x},{pl.y}) not ({ex},{ey})")
        elif fx.orient and pl.orient != fx.orient:
            m.violations.append(f"fixed {fx.device} orientation {pl.orient} not {fx.orient}")
    if c.boundary is not None and rects:
        bw, bh = tech.to_dbu(c.boundary.width_um), tech.to_dbu(c.boundary.height_um)
        if m.bbox_width > bw or m.bbox_height > bh:
            m.violations.append(f"boundary {bw}x{bh} exceeded by {m.bbox_width}x{m.bbox_height}")
    if c.aspect_ratio is not None and m.aspect:
        off = abs(m.aspect - c.aspect_ratio) / c.aspect_ratio
        if off > c.aspect_tolerance:
            m.violations.append(f"aspect {m.aspect:.3f} not {c.aspect_ratio:.3f}")
    if problem.region is not None:
        reg = problem.region
        for n, r in rects.items():
            if r.x1 < reg.x1 or r.y1 < reg.y1 or r.x2 > reg.x2 or r.y2 > reg.y2:
                m.violations.append(f"{n} outside the region")
    if problem.spacing:
        for i, a in enumerate(names):
            for b in names[i + 1 :]:
                ra, rb = rects[a], rects[b]
                gx = max(rb.x1 - ra.x2, ra.x1 - rb.x2)
                gy = max(rb.y1 - ra.y2, ra.y1 - rb.y2)
                if max(gx, gy) < problem.spacing and ra.overlap_area(rb) == 0:
                    m.violations.append(f"spacing between {a} and {b}")
    return m


def library_placement_metrics(
    problem: PlacementProblem, placement: Placement
) -> dict[str, float | int | str]:
    """`placement_metrics(...).flat()` of a placement made on a device library's cells.

    For a placement exported by a backend that placed the library's cells (an abstract-cell
    placer): `problem` is the library's problem (device blocks with pin shapes, nets) and
    `placement` is in the library's convention (lower-left of the oriented block box, see
    `handoff.shape_box_to_origin_box`). Entries are matched to the library instances by name
    (an ``X`` prefix on either side is ignored); an instance without an entry of its own is
    counted as unplaced, so the figures are of the matched devices only.
    """
    renamed = []
    for inst in problem.instances:
        found = entry_of(placement, inst.name)
        if found is None or found[1]:
            continue
        mine = placement.by_name().get(found[0])
        if mine is not None:
            renamed.append(mine.model_copy(update={"name": inst.name}))
    placed = placement.model_copy(update={"placements": renamed})
    return dict(placement_metrics(problem, placed).flat())


# ------------------------------------------------------------------ routing


class RoutingMetrics(BaseModel):
    wirelength: dict[str, int] = Field(default_factory=dict, description="dbu per layer")
    total_wirelength: int = 0
    via_count: int = 0
    vias: dict[str, int] = Field(default_factory=dict)
    unrouted: list[str] = Field(default_factory=list)
    shorts: int = 0
    short_pairs: list[tuple[str, str, str]] = Field(
        default_factory=list, description="(net, net, layer) pairs that touch"
    )

    def flat(self, dbu_per_um: int = 1000) -> dict[str, float | int | str]:
        out: dict[str, float | int | str] = {
            "wirelength_um": round(self.total_wirelength / dbu_per_um, 4),
            "vias": self.via_count,
            "unrouted": len(self.unrouted),
            "shorts": self.shorts,
        }
        for layer, wl in sorted(self.wirelength.items()):
            out[f"wl_{layer}_um"] = round(wl / dbu_per_um, 4)
        return out


def _wire_rects(routing: Routing) -> list[tuple[str, str, Rect]]:
    """(net, layer, rect) of every wire segment, widened by half the wire width."""
    out: list[tuple[str, str, Rect]] = []
    for w in routing.wires:
        h = w.width // 2
        rest = w.width - h
        pts = w.points
        if len(pts) == 1:
            out.append(
                (
                    w.net,
                    w.layer,
                    Rect(x1=pts[0].x - h, y1=pts[0].y - h, x2=pts[0].x + rest, y2=pts[0].y + rest),
                )
            )
        for a, b in zip(pts, pts[1:], strict=False):
            out.append(
                (
                    w.net,
                    w.layer,
                    Rect(
                        x1=min(a.x, b.x) - h,
                        y1=min(a.y, b.y) - h,
                        x2=max(a.x, b.x) + rest,
                        y2=max(a.y, b.y) + rest,
                    ),
                )
            )
    return out


def routing_metrics(problem: RoutingProblem, routing: Routing) -> RoutingMetrics:
    """Wirelength per layer, vias, unrouted nets and shorts (touching shapes of two nets).

    Shorts are found geometrically: wire segments of different nets on the same layer that
    overlap or touch, and wires touching a pin of another net. Spacing is not checked.
    """
    m = RoutingMetrics()
    wl: dict[str, int] = defaultdict(int)
    for w in routing.wires:
        for a, b in zip(w.points, w.points[1:], strict=False):
            wl[w.layer] += abs(a.x - b.x) + abs(a.y - b.y)
    m.wirelength = dict(wl)
    m.total_wirelength = sum(wl.values())
    vias: dict[str, int] = defaultdict(int)
    for v in routing.vias:
        vias[v.via] += 1
    m.vias = dict(vias)
    m.via_count = len(routing.vias)

    routed = {w.net for w in routing.wires} | {v.net for v in routing.vias}
    unrouted = set(routing.unrouted)
    for net in problem.nets:
        if net.name not in routed and len({(p.instance, p.pin) for p in net.pins}) >= 2:
            unrouted.add(net.name)
    m.unrouted = sorted(unrouted)

    # pin shapes by layer, owned by their nets
    pin_net: dict[tuple[str, str], str] = {}
    for net in problem.nets:
        for ref in net.pins:
            pin_net[(ref.instance, ref.pin)] = net.name
    shapes: dict[str, list[tuple[str, Rect]]] = defaultdict(list)
    for net_name, layer, r in _wire_rects(routing):
        shapes[layer].append((net_name, r))
    pins: dict[str, list[tuple[str, Rect]]] = defaultdict(list)
    for inst in problem.instances:
        for pin in inst.pins:
            owner = pin_net.get((inst.name, pin.name))
            if owner is None:
                continue
            for s in pin.shapes:
                pins[s.layer].append((owner, s.rect))

    pairs: set[tuple[str, str, str]] = set()
    for layer, items in shapes.items():
        order = sorted(items, key=lambda t: t[1].x1)
        for i, (na, ra) in enumerate(order):
            for nb, rb in order[i + 1 :]:
                if rb.x1 > ra.x2:
                    break
                if na != nb and ra.touches(rb):
                    pairs.add((*sorted((na, nb)), layer))  # type: ignore[arg-type]
        for na, ra in items:
            for nb, rb in pins.get(layer, []):
                if na != nb and ra.touches(rb):
                    pairs.add((*sorted((na, nb)), layer))  # type: ignore[arg-type]
    m.short_pairs = sorted(pairs)
    m.shorts = len(pairs)
    return m
