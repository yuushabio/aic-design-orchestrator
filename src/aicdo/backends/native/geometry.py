"""Placement legalisation, routing validation and routing -> GDS shapes (pure Python)."""

from __future__ import annotations

from typing import Any

from aicdo.ir.physical import (
    Placement,
    PlacementProblem,
    PlacementSymmetry,
    Rect,
    Routing,
    RoutingLayer,
    RoutingProblem,
    Tech,
    ViaDef,
    pin_encloses_via,
    placed_rect,
)

#: Via defaults for the IHP SG13G2 cuts (DRC deck): Via1..Via4 are 0.19 um squares; the metal
#: around a cut needs 0.005 um on the sides (0.01 for Via1 on Metal1) and 0.05 um at one end.
DEFAULT_CUT = 190
DEFAULT_ENDCAP = 50
DEFAULT_SIDE = 5
VIA1_M1_SIDE = 10  # V1.c: Metal1 enclosure of Via1


class PlacementError(ValueError):
    pass


def legalize(problem: PlacementProblem, placement: Placement) -> tuple[Placement, list[str]]:
    """Validate a placement, snap it to the manufacturing grid and remove overlaps.

    Raises `PlacementError` for unknown or missing instances and disallowed orientations.
    Overlaps (including `problem.spacing`) are removed by pushing later instances (sorted by
    y, x) to the right; the messages say what moved.
    """
    tech = problem.tech
    names = {i.name for i in problem.instances}
    seen: set[str] = set()
    for p in placement.placements:
        if p.name not in names:
            raise PlacementError(f"placement has unknown instance {p.name!r}")
        if p.name in seen:
            raise PlacementError(f"instance {p.name!r} is placed twice")
        seen.add(p.name)
        allowed = problem.block_of(p.name).orientations
        if p.orient not in allowed:
            raise PlacementError(f"{p.name}: orientation {p.orient} not allowed ({allowed})")
    missing = sorted(names - seen)
    if missing:
        raise PlacementError(f"instances not placed: {', '.join(missing)}")
    items = [
        p.model_copy(update={"x": tech.snap(p.x), "y": tech.snap(p.y)})
        for p in placement.placements
    ]
    msgs: list[str] = []
    gap = problem.spacing
    order = sorted(items, key=lambda p: (p.y, p.x, p.name))
    for _ in range(len(order) + 1):
        moved = False
        for i, a in enumerate(order):
            ra = placed_rect(problem.block_of(a.name), a)
            for b in order[:i]:
                rb = placed_rect(problem.block_of(b.name), b)
                grown = Rect(x1=rb.x1 - gap, y1=rb.y1 - gap, x2=rb.x2 + gap, y2=rb.y2 + gap)
                if ra.overlap_area(grown) > 0:
                    new_x = tech.snap(rb.x2 + gap)
                    msgs.append(f"{a.name}: moved right by {new_x - a.x} dbu to clear {b.name}")
                    a.x = new_x
                    ra = placed_rect(problem.block_of(a.name), a)
                    moved = True
        if not moved:
            break
    result = Placement(
        placements=items,
        metrics=dict(placement.metrics),
        messages=[*placement.messages, *msgs],
        source=placement.source,
        symmetry=_kept_symmetry(placement.symmetry, msgs),
    )
    return result, msgs


def _kept_symmetry(sym: PlacementSymmetry | None, moved: list[str]) -> PlacementSymmetry | None:
    """The published symmetry, with a note when the legaliser moved instances."""
    if sym is None or not moved:
        return sym
    note = f"legalisation moved {len(moved)} instance(s): the pairs may no longer mirror exactly"
    return sym.model_copy(update={"notes": [*sym.notes, note]})


def via_geometry(tech: Tech, via: ViaDef) -> tuple[int, int, int]:
    """(cut size, endcap enclosure, side enclosure) in dbu, with IHP defaults for missing data."""
    cut = via.cut_width or DEFAULT_CUT
    endcap = max(via.enclosure_lower or 0, via.enclosure_upper or 0, DEFAULT_ENDCAP)
    side = max(
        min(via.enclosure_lower or DEFAULT_SIDE, via.enclosure_upper or DEFAULT_SIDE), DEFAULT_SIDE
    )
    return cut, endcap, side


def pad_enclosure(via: ViaDef, upper: bool) -> tuple[int, int] | None:
    """(side, end-of-line) enclosure of a via by its lower / upper layer, from the tech LEF.

    None when the tech has no end-of-line data (IHP): the IHP defaults apply then.
    """
    end = via.endcap_upper if upper else via.endcap_lower
    if end is None:
        return None
    side = (via.enclosure_upper if upper else via.enclosure_lower) or 0
    return side, max(end, side)


def _snap_up(v: int, grid: int) -> int:
    return -(-v // grid) * grid


def validate_routing(problem: RoutingProblem, routing: Routing) -> list[str]:
    """Problems that make a routing unusable (unknown layers or vias, diagonal wires)."""
    tech = problem.tech
    layers = {lay.name for lay in tech.layers}
    vias = {v.name for v in tech.vias}
    nets = {n.name for n in problem.nets}
    errs: list[str] = []
    for w in routing.wires:
        if w.layer not in layers:
            errs.append(f"wire of net {w.net!r} on unknown layer {w.layer!r}")
        if w.net not in nets:
            errs.append(f"wire of unknown net {w.net!r}")
        for a, b in zip(w.points, w.points[1:], strict=False):
            if a.x != b.x and a.y != b.y:
                errs.append(f"diagonal segment in net {w.net!r}")
                break
    for v in routing.vias:
        if v.via not in vias:
            errs.append(f"via of net {v.net!r} uses unknown via {v.via!r}")
    for sh in routing.shapes:
        if sh.layer not in layers and sh.layer not in vias:
            errs.append(f"routed shape on unknown layer {sh.layer!r}")
    return errs


def _box(
    layer: tuple[int, int], x1: int, y1: int, x2: int, y2: int, net: str | None = None
) -> dict[str, Any]:
    box: dict[str, Any] = {"l": layer[0], "d": layer[1], "x1": x1, "y1": y1, "x2": x2, "y2": y2}
    if net is not None:
        box["net"] = net
    return box


def close_spacing(tech: Tech) -> dict[str, int]:
    """Routing layers (`"layer:datatype"` -> spacing) whose same-net notches the assemble script
    closes. Only for techs that size via pads from the LEF (sky130): the pads of nearby vias
    leave notches narrower than the spacing next to a thin wire."""
    if not any(via.endcap_lower is not None or via.endcap_upper is not None for via in tech.vias):
        return {}
    return {f"{lay.gds_layer}:{lay.gds_datatype}": lay.spacing for lay in tech.layers[1:]}


def _extend_via_pads(
    problem: RoutingProblem,
    boxes: list[dict[str, Any]],
    pads: list[tuple[int, RoutingLayer]],
    warnings: list[str] | None = None,
) -> None:
    """Lengthen small pads along their track, preserving clearance to existing metal.

    A pad that no extension leaves clear stays as it is; when the same-net metal it touches does
    not reach the layer minimum area either, a warning is added to `warnings`."""
    grid = max(problem.tech.manufacturing_grid, 1)
    pin_nets = {(r.instance, r.pin): n.name for n in problem.nets for r in n.pins}
    for idx, layer in pads:
        pad = boxes[idx]
        axis, across = ("y", "x") if layer.direction == "vertical" else ("x", "y")
        lo, hi = axis + "1", axis + "2"
        width = pad[across + "2"] - pad[across + "1"]
        extra = _snap_up(-(-layer.min_area // width) - (pad[hi] - pad[lo]), grid)
        if extra <= 0:
            continue
        obstacles = [
            (Rect(x1=b["x1"], y1=b["y1"], x2=b["x2"], y2=b["y2"]), b.get("net"))
            for j, b in enumerate(boxes)
            if j != idx and (b["l"], b["d"]) == (pad["l"], pad["d"])
        ]
        for inst in problem.instances:
            obstacles.extend((s.rect, None) for s in inst.obstructions if s.layer == layer.name)
            for pin in inst.pins:
                net = pin_nets.get((inst.name, pin.name))
                obstacles.extend((s.rect, net) for s in pin.shapes if s.layer == layer.name)
        obstacles.extend((s.rect, None) for s in problem.obstructions if s.layer == layer.name)

        # Try balanced extensions first, then move the extra length away from a neighbour.
        offsets = sorted(range(0, extra + 1, grid), key=lambda left: abs(2 * left - extra))
        for left in offsets:
            grown = {**pad, lo: pad[lo] - left, hi: pad[hi] + extra - left}
            if _pad_extension_clear(grown, obstacles, layer.spacing):
                boxes[idx] = grown
                break
        else:
            area = _connected_area(boxes, idx)
            if warnings is not None and area < layer.min_area:
                scale = problem.tech.dbu_per_um
                cx, cy = (pad["x1"] + pad["x2"]) / 2 / scale, (pad["y1"] + pad["y2"]) / 2 / scale
                warnings.append(
                    f"warning: via pad of net {pad.get('net')} on {layer.name} at "
                    f"({cx:g}, {cy:g}) um stays below the minimum area "
                    f"({area / scale**2:g} < {layer.min_area / scale**2:g} um2): "
                    "no clear extension"
                )


def _connected_area(boxes: list[dict[str, Any]], idx: int) -> int:
    """Union area of the boxes of one layer and net that touch box `idx`, directly or through
    each other."""
    start = boxes[idx]
    same = [
        b for b in boxes
        if (b["l"], b["d"], b.get("net")) == (start["l"], start["d"], start.get("net"))
    ]  # fmt: skip
    group = [start]
    rest = [b for b in same if b is not start]
    grew = True
    while grew:
        grew = False
        for b in list(rest):
            if any(
                b["x1"] <= g["x2"]
                and g["x1"] <= b["x2"]
                and b["y1"] <= g["y2"]
                and g["y1"] <= b["y2"]
                for g in group
            ):
                group.append(b)
                rest.remove(b)
                grew = True
    xs = sorted({v for g in group for v in (g["x1"], g["x2"])})
    ys = sorted({v for g in group for v in (g["y1"], g["y2"])})
    area = 0
    for x1, x2 in zip(xs, xs[1:], strict=False):
        for y1, y2 in zip(ys, ys[1:], strict=False):
            if any(
                g["x1"] <= x1 and x2 <= g["x2"] and g["y1"] <= y1 and y2 <= g["y2"] for g in group
            ):
                area += (x2 - x1) * (y2 - y1)
    return area


def _pad_extension_clear(
    box: dict[str, Any], obstacles: list[tuple[Rect, str | None]], spacing: int
) -> bool:
    for other, net in obstacles:
        dx = max(other.x1 - box["x2"], box["x1"] - other.x2, 0)
        dy = max(other.y1 - box["y2"], box["y1"] - other.y2, 0)
        distance = dx * dx + dy * dy
        if (distance == 0 and net != box.get("net")) or 0 < distance < spacing * spacing:
            return False
    return True


def routing_shapes(
    problem: RoutingProblem,
    routing: Routing,
    ports: list[str] | None = None,
    warnings: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Boxes and pin labels for the assemble script.

    Wires become boxes (half a width of extension at the ends). A via becomes the cut plus a
    pad on both metals: along the track of the layer a cut plus the endcap enclosure, across it
    the layer width; pads on the first metal (pin strips) are square. Pads of the other metals
    below the minimum area are lengthened afterwards where clear; `warnings` collects those that
    stay short.
    """
    tech = problem.tech
    boxes: list[dict[str, Any]] = []
    if routing.shapes:  # the router drew the geometry itself (Anaroute): write it as is
        by_name = {lay.name: (lay.gds_layer, lay.gds_datatype) for lay in tech.layers}
        by_name.update({v.name: (v.gds_layer, v.gds_datatype) for v in tech.vias})
        for sh in routing.shapes:
            rc = sh.rect
            boxes.append(_box(by_name[sh.layer], rc.x1, rc.y1, rc.x2, rc.y2))
        return boxes, _labels(problem, boxes, ports)
    for w in routing.wires:
        lay = tech.layer(w.layer)
        key = (lay.gds_layer, lay.gds_datatype)
        h = w.width // 2
        r = w.width - h
        pts = w.points
        if len(pts) == 1:
            boxes.append(_box(key, pts[0].x - h, pts[0].y - h, pts[0].x + r, pts[0].y + r, w.net))
        for a, b in zip(pts, pts[1:], strict=False):
            boxes.append(
                _box(
                    key,
                    min(a.x, b.x) - h,
                    min(a.y, b.y) - h,
                    max(a.x, b.x) + r,
                    max(a.y, b.y) + r,
                    w.net,
                )
            )
    first = tech.layers[0].name if tech.layers else ""
    small_pads: list[tuple[int, RoutingLayer]] = []
    placed_vias: list[tuple[str, str | None, int, int]] = []
    for v in routing.vias:
        vd = next(d for d in tech.vias if d.name == v.via)
        cut, endcap, side = via_geometry(tech, vd)
        if any(
            n == v.via and nt == v.net and abs(x - v.x) < cut and abs(y - v.y) < cut
            for n, nt, x, y in placed_vias
        ):  # two cuts of one net overlapping merge into an off-size cut (V2.a): the pads of the
            continue  # first one already connect both
        placed_vias.append((v.via, v.net, v.x, v.y))
        c = cut // 2
        boxes.append(
            _box(
                (vd.gds_layer, vd.gds_datatype),
                v.x - c,
                v.y - c,
                v.x + cut - c,
                v.y + cut - c,
                v.net,
            )
        )
        for lname in (vd.lower, vd.upper):
            if lname == v.landing_layer and any(
                sh.layer == lname and pin_encloses_via(sh.rect, lname, vd, v.x, v.y)
                for net in problem.nets if net.name == v.net
                for ref in net.pins for sh in problem.pin_shapes(ref)
            ):
                continue
            lay = tech.layer(lname)
            enc = pad_enclosure(vd, lname == vd.upper)
            if enc is not None:  # tech LEF enclosures (sky130): side / end-of-line, min area
                along = cut + 2 * enc[1]
                across = max(lay.width, cut + 2 * enc[0])
                if lname == first and lay.min_area and along * across < lay.min_area:
                    along = -(-lay.min_area // across)
                g2 = 2 * max(tech.manufacturing_grid, 1)  # keep the half sizes on the grid
                along, across = _snap_up(along, g2), _snap_up(across, g2)
                if lname != first and lay.min_area and along * across < lay.min_area:
                    small_pads.append((len(boxes), lay))  # lengthened later, where clear
            else:
                along = cut + 2 * endcap
                across = max(
                    lay.width, cut + 2 * (max(side, VIA1_M1_SIDE) if lname == first else side)
                )
                if lname != first and lay.min_area and along * across < lay.min_area:
                    small_pads.append((len(boxes), lay))
            if lname == first:
                # long along the pin shape under the via, so the pad hardly sticks out of it
                hit = _pin_shape_at(problem, lname, v.x, v.y)
                if hit is not None and hit.width > hit.height:
                    wx, wy = along, across
                elif hit is not None:
                    wx, wy = across, along
                else:
                    wx, wy = along, along
            elif lay.direction == "vertical":
                wx, wy = across, along
            else:
                wx, wy = along, across
            boxes.append(
                _box(
                    (lay.gds_layer, lay.gds_datatype),
                    v.x - wx // 2,
                    v.y - wy // 2,
                    v.x - wx // 2 + wx,
                    v.y - wy // 2 + wy,
                    v.net,
                )
            )
    _extend_via_pads(problem, boxes, small_pads, warnings)
    return boxes, _labels(problem, boxes, ports)


def _pin_shape_at(problem: RoutingProblem, layer: str, x: int, y: int) -> Rect | None:
    for inst in problem.instances:
        for pin in inst.pins:
            for sh in pin.shapes:
                r = sh.rect
                if sh.layer == layer and r.x1 <= x <= r.x2 and r.y1 <= y <= r.y2:
                    return r
    return None


def _labels(
    problem: RoutingProblem, boxes: list[dict[str, Any]], ports: list[str] | None
) -> list[dict[str, Any]]:
    """Net labels: with `tech.label_ports_only`, one per port on its topmost routed metal.

    A cell used as an abstract block is accessed through its port shapes. A port labelled only on
    its first-metal pin strip can sit under the cell's own routing, where a router of the
    enclosing layout finds no access, so the label goes on the highest metal the net's routing
    has (falling back to the pin strips for a net without routing).
    """
    if not (ports and problem.tech.label_ports_only):
        return pin_labels(problem, ports)
    order = {(lay.gds_layer, lay.gds_datatype): i for i, lay in enumerate(problem.tech.layers)}
    texts: list[dict[str, Any]] = []
    unplaced: list[str] = []
    for port in ports:
        mine = [
            b
            for b in boxes
            if str(b.get("net", "")).lower() == port.lower() and (b["l"], b["d"]) in order
        ]
        if not mine:
            unplaced.append(port)
            continue
        top = max(order[(b["l"], b["d"])] for b in mine)
        best = max(
            (b for b in mine if order[(b["l"], b["d"])] == top),
            key=lambda b: (b["x2"] - b["x1"]) * (b["y2"] - b["y1"]),
        )
        lay = problem.tech.layers[top]
        net = next((n.name for n in problem.nets if n.name.lower() == port.lower()), port)
        texts.append(
            {
                "l": lay.gds_layer,
                "d": problem.tech.label_datatype,
                "text": net,
                "x": (best["x1"] + best["x2"]) // 2,
                "y": (best["y1"] + best["y2"]) // 2,
            }
        )
    return texts + pin_labels(problem, unplaced) if unplaced else texts


def pin_labels(problem: RoutingProblem, ports: list[str] | None = None) -> list[dict[str, Any]]:
    """One text per pin, naming the net on the pin's first shape (for LVS net names).

    With `tech.label_ports_only` (and the circuit's `ports`) only the port nets are labelled.
    """
    texts: list[dict[str, Any]] = []
    only = {p.lower() for p in ports} if ports and problem.tech.label_ports_only else None
    for net in problem.nets:
        if only is not None and net.name.lower() not in only:
            continue
        for ref in net.pins:
            shapes = problem.pin_shapes(ref)
            if not shapes:
                continue
            s = shapes[0]
            lay = problem.tech.layer(s.layer)
            texts.append(
                {
                    "l": lay.gds_layer,
                    "d": problem.tech.label_datatype,
                    "text": net.name,
                    "x": s.rect.cx2 // 2,
                    "y": s.rect.cy2 // 2,
                }
            )
    return texts
