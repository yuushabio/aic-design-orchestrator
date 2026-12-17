"""Placement handoff: apply a placement made by one backend to another backend's devices.

Pure functions on the neutral IR (`Placement`, `PlacementSource`, `PlacementProblem`), shared by
the native router (`apply_to_problem`) and the AICL router (`group_positions`).

Positions are the lower-left corner of the oriented box. Device sizes differ between generators
(an AICL cell is not a native PCell), so after applying a foreign placement the boxes of the
target's own devices can overlap; `overlaps` lists them and the caller reports (and, for the
native engine, legalises) them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from aicdo.ir.physical import (
    PlacedInstance,
    Placement,
    PlacementGroup,
    PlacementProblem,
    PlacementSource,
    Rect,
    oriented_size,
    placed_rect,
    transform_rect,
)


class HandoffError(ValueError):
    """The placement cannot be applied to the target; the message says why."""


GROUP_POLICIES = ("refuse", "estimate")


def _key(name: str) -> str:
    return name.strip().lower()


def _spellings(device: str) -> list[str]:
    """A device's names as a producer may spell it: a subcircuit call carries an ``X`` the
    library instance lacks (instance `nrow` is called `Xnrow`), and the other way round."""
    low = _key(device)
    return [low, "x" + low, low.removeprefix("x")]


def entry_of(placement: Placement, device: str) -> tuple[str, bool] | None:
    """(placements entry holding `device`, whether that entry is a group), or None."""
    src = placement.source
    names = {_key(p.name): p.name for p in placement.placements}
    for cand in _spellings(device):
        if src is not None:
            for dev, entry in src.devices.items():
                if _key(dev) == cand:
                    return entry, entry != dev and any(g.name == entry for g in src.groups)
        if cand in names:
            return names[cand], False
    return None


def hierarchical_groups(problem: PlacementProblem, foreign: Placement) -> list[PlacementGroup]:
    """Groups for the problem's path-named devices (`XN1.XM1`, a subcircuit the target expanded)
    whose path prefix is one cell of the foreign placement (`XN1`: the producer placed the whole
    subcircuit as one cell). One unresolved group per such cell, holding every device of its
    subtree; empty when the foreign placement already has a group or an entry per device."""
    src = foreign.source
    known = {g.name for g in (src.groups if src else [])}
    found: dict[str, list[str]] = {}
    for inst in problem.instances:
        if "." not in inst.name or entry_of(foreign, inst.name) is not None:
            continue
        parts = inst.name.split(".")
        for n in range(len(parts) - 1, 0, -1):
            hit = entry_of(foreign, ".".join(parts[:n]))
            if hit is not None:
                if hit[0] not in known:
                    found.setdefault(hit[0], []).append(inst.name)
                break
    by_name = foreign.by_name()
    out: list[PlacementGroup] = []
    for entry, members in found.items():
        pl = by_name[entry]
        w, h = src.sizes.get(entry, (0, 0)) if src else (0, 0)
        out.append(
            PlacementGroup(
                name=entry, devices=members, x=pl.x, y=pl.y, w=w, h=h, orient=pl.orient,
                resolved=False, method="unresolved",
            )
        )  # fmt: skip
    return out


@dataclass
class Applied:
    """Result of `apply_to_problem`."""

    placement: Placement
    messages: list[str] = field(default_factory=list)
    overlaps: list[tuple[str, str]] = field(default_factory=list)
    #: True when `overlaps` are shape-box overlaps (no overlap then means nothing to legalise).
    shape_checked: bool = False


def overlaps(problem: PlacementProblem, placement: Placement) -> list[tuple[str, str]]:
    """Pairs of instances whose placed boxes overlap (positive area)."""
    items = [(p.name, placed_rect(problem.block_of(p.name), p)) for p in placement.placements]
    out: list[tuple[str, str]] = []
    for i, (a, ra) in enumerate(items):
        for b, rb in items[i + 1 :]:
            if ra.overlap_area(rb) > 0:
                out.append((a, b))
    return out


def shape_overlaps(
    problem: PlacementProblem, placement: Placement, shape_boxes: Mapping[str, Rect]
) -> list[tuple[str, str]]:
    """Pairs of instances whose device *shape* boxes overlap; `shape_boxes` maps an instance to
    the box of its drawn shapes in block coordinates (problem dbu)."""
    items: list[tuple[str, Rect]] = []
    for p in placement.placements:
        sb = shape_boxes.get(p.name)
        if sb is None:
            continue
        blk = problem.block_of(p.name)
        items.append((p.name, transform_rect(sb, p.orient, blk.width, blk.height, p.x, p.y)))
    return [
        (a, b)
        for i, (a, ra) in enumerate(items)
        for b, rb in items[i + 1 :]
        if ra.overlap_area(rb) > 0
    ]


def apply_to_problem(
    problem: PlacementProblem,
    foreign: Placement,
    group_policy: str = "refuse",
    shape_boxes: Mapping[str, Rect] | None = None,
) -> Applied:
    """Per-device positions of `problem`'s instances taken from a placement of another backend.

    An instance that is the placed entry itself (the whole group as one cell) takes the entry's
    position and orientation exactly. Devices the foreign placement holds in a group whose
    members it could not resolve are refused (`group_policy="refuse"`) or spread over the group's
    box in listed order (`"estimate"`, marked in the messages). Orientations the target block
    does not allow become R0. Raises `HandoffError` listing everything that cannot be mapped.

    When the foreign `source.shapes_checked` is set and `shape_boxes` are given, overlaps are
    those of the device shape boxes (the producer already keeps the shapes apart), not of the
    boxes with margin.
    """
    if group_policy not in GROUP_POLICIES:
        raise HandoffError(f"group_policy must be one of {', '.join(GROUP_POLICIES)}")
    src = foreign.source
    scale = problem.tech.dbu_per_um / (src.dbu_per_um if src else problem.tech.dbu_per_um)
    entries = {_key(p.name): p for p in foreign.placements}
    groups = {g.name: g for g in (src.groups if src else [])}
    hier_entry: dict[str, str] = {}
    for g in hierarchical_groups(problem, foreign):
        groups[g.name] = g
        hier_entry.update({d: g.name for d in g.devices})
    placed: list[PlacedInstance] = []
    msgs: list[str] = []
    missing: list[str] = []
    refused: list[str] = []
    for inst in problem.instances:
        found = entry_of(foreign, inst.name)
        if found is None and inst.name in hier_entry:
            found = hier_entry[inst.name], True
        if found is None:
            missing.append(inst.name)
            continue
        entry, is_group = found
        pl = entries.get(_key(entry))
        if pl is None:
            missing.append(inst.name)
            continue
        x, y, orient = pl.x, pl.y, pl.orient
        grp = groups.get(entry)
        spell = _spellings(inst.name)
        slots = [_key(d) for d in grp.devices] if grp is not None else []
        # An instance that is the placed entry itself (the producer placed the whole group as
        # one cell and the target adopted that cell) takes the entry's position as it is, unless
        # it is also a member of the group (a group named like one of its devices).
        whole = _key(entry) in spell and not any(c in slots for c in spell)
        if grp is not None and not grp.resolved and not whole:
            if group_policy == "refuse":
                refused.append(f"{inst.name} (in group {grp.name})")
                continue
            n = max(len(grp.devices), 1)
            idx = next((slots.index(c) for c in spell if c in slots), 0)
            x, y, orient = pl.x + round(idx * (grp.w or 0) / n), pl.y, pl.orient
            msgs.append(
                f"{inst.name}: position estimated inside group {grp.name} "
                f"(slot {idx + 1} of {n}); the backend gives no per-device offsets"
            )
        allowed = problem.blocks[inst.block].orientations
        if orient not in allowed:
            msgs.append(f"{inst.name}: orientation {orient} not allowed here, used R0")
            orient = "R0"
        placed.append(
            PlacedInstance(name=inst.name, x=round(x * scale), y=round(y * scale), orient=orient)
        )
    if missing or refused:
        parts = []
        if missing:
            parts.append(f"no position for {', '.join(missing)}")
        if refused:
            parts.append(
                f"{', '.join(refused)} sit in a group of {src.backend if src else 'the source'} "
                "whose per-device positions are not known; give "
                "group_policy=estimate to spread them over the group's box"
            )
        raise HandoffError("cannot apply the placement: " + "; ".join(parts))
    srcname = src.backend if src else "a foreign placement"
    out = Placement(
        placements=placed,
        messages=[f"placement taken from {srcname}", *msgs],
        source=PlacementSource(
            backend="native",
            pdk=src.pdk if src else None,
            cell=problem.name,
            dbu_per_um=problem.tech.dbu_per_um,
            devices={i.name: i.name for i in problem.instances},
            notes=[f"positions imported from {srcname}"],
        ),
    )
    if src is not None and src.shapes_checked and shape_boxes:
        ov = shape_overlaps(problem, out, shape_boxes)
        shape_checked = True
    else:
        ov = overlaps(problem, out)
        shape_checked = False
    return Applied(out, [*out.messages], ov, shape_checked)


def source_for_problem(
    problem: PlacementProblem, placement: Placement, backend: str, pdk: str | None = None
) -> PlacementSource:
    """The `source` block of a placement made on `problem` itself (one entry per device)."""
    sizes: dict[str, tuple[int, int]] = {}
    for p in placement.placements:
        blk = problem.block_of(p.name)
        sizes[p.name] = oriented_size(p.orient, blk.width, blk.height)
    return PlacementSource(
        backend=backend,
        pdk=pdk,
        cell=problem.name,
        dbu_per_um=problem.tech.dbu_per_um,
        devices={i.name: i.name for i in problem.instances},
        sizes=sizes,
    )


# ---------------------------------------------------------------- per-device -> group cells


def members_of(cell: str, known: set[str]) -> list[str] | None:
    """Netlist devices an AICL cell name stands for: ``XM1`` itself, or ``XM1_XM2`` split at
    underscores (a device name may contain underscores). None when the name does not decompose
    into known devices."""
    low = {_key(k): k for k in known}
    if _key(cell) in low:
        return [low[_key(cell)]]
    toks = cell.split("_")

    def walk(i: int) -> list[str] | None:
        if i == len(toks):
            return []
        for j in range(len(toks), i, -1):
            cand = _key("_".join(toks[i:j]))
            if cand in low:
                rest = walk(j)
                if rest is not None:
                    return [low[cand], *rest]
        return None

    return walk(0)


#: Orientations that differ only by a left-right flip (a mirrored pair side by side) -> the one
#: without the flip. A group cell is one device block; its members' mirror symmetry is inside it.
_MIRROR_PAIR = {"MY": "R0", "R180": "MX"}


@dataclass
class GroupPosition:
    cell: str
    devices: list[str]
    x: int
    y: int
    orient: str
    note: str = ""


def _rect(foreign: Placement, entry: str) -> Rect | None:
    src = foreign.source
    pl = foreign.by_name().get(entry)
    if pl is None or src is None or entry not in src.sizes:
        return None
    w, h = src.sizes[entry]
    return Rect(x1=pl.x, y1=pl.y, x2=pl.x + w, y2=pl.y + h)


def group_positions(
    foreign: Placement, cells: dict[str, list[str]], tol_um: float = 0.5
) -> tuple[list[GroupPosition], list[str]]:
    """Position of each target cell (name -> member devices) from per-device positions.

    A one-device cell takes its device's position. A group cell takes the lower-left corner of
    its members' union box when the members are consistent: one orientation, boxes touching
    (within `tol_um`) in a connected chain and compact (the union box is at most 1.5 times the
    members' area). Anything else is returned in the problem list (the caller refuses).
    """
    src = foreign.source
    dbu = src.dbu_per_um if src else 1000
    tol = round(tol_um * dbu)
    out: list[GroupPosition] = []
    problems: list[str] = []
    for cell, devs in cells.items():
        found = [entry_of(foreign, d) for d in devs]
        if any(f is None for f in found):
            gone = [d for d, f in zip(devs, found, strict=True) if f is None]
            problems.append(f"{cell}: no position for {', '.join(gone)}")
            continue
        entries = list(dict.fromkeys(f[0] for f in found if f is not None))
        pls = foreign.by_name()
        if len(devs) == 1 or len(entries) == 1:
            pl = pls.get(entries[0])
            if pl is None:
                problems.append(f"{cell}: entry {entries[0]} missing from the placement")
                continue
            out.append(GroupPosition(cell, devs, pl.x, pl.y, pl.orient))
            continue
        rects = [_rect(foreign, e) for e in entries]
        if any(r is None for r in rects):
            problems.append(
                f"{cell}: the placement has no box sizes for {', '.join(entries)}, so the "
                "group's members cannot be checked for adjacency"
            )
            continue
        boxes = [r for r in rects if r is not None]
        orients = {_MIRROR_PAIR.get(pls[e].orient, pls[e].orient) for e in entries}
        if len(orients) != 1:
            problems.append(f"{cell}: members {', '.join(entries)} have different orientations")
            continue
        grown = [Rect(x1=r.x1 - tol, y1=r.y1 - tol, x2=r.x2 + tol, y2=r.y2 + tol) for r in boxes]
        seen = {0}
        todo = [0]
        while todo:
            i = todo.pop()
            for j in range(len(boxes)):
                if j not in seen and grown[i].touches(boxes[j]):
                    seen.add(j)
                    todo.append(j)
        if len(seen) != len(boxes):
            problems.append(
                f"{cell}: members {', '.join(entries)} are not adjacent "
                f"(more than {tol_um} um apart), so the group has no single position"
            )
            continue
        union = boxes[0]
        for b in boxes[1:]:
            union = union.union(b)
        area = sum(b.width * b.height for b in boxes)
        if union.width * union.height > 1.5 * area:
            problems.append(f"{cell}: members {', '.join(entries)} do not form a compact block")
            continue
        out.append(
            GroupPosition(
                cell,
                devs,
                union.x1,
                union.y1,
                next(iter(orients)),
                note=f"group {cell}: position from the union box of {', '.join(entries)}",
            )
        )
    return out, problems


def box_overlaps(
    boxes: dict[str, tuple[float, float, float, float]],
) -> list[tuple[str, str]]:
    """Overlapping pairs of (x, y, w, h) boxes (any unit)."""
    names = list(boxes)
    out: list[tuple[str, str]] = []
    for i, a in enumerate(names):
        ax, ay, aw, ah = boxes[a]
        for b in names[i + 1 :]:
            bx, by, bw, bh = boxes[b]
            if (
                min(ax + aw, bx + bw) - max(ax, bx) > 1e-9
                and min(ay + ah, by + bh) - max(ay, by) > 1e-9
            ):
                out.append((a, b))
    return out


__all__ = [
    "Applied",
    "GroupPosition",
    "HandoffError",
    "apply_to_problem",
    "box_overlaps",
    "entry_of",
    "group_positions",
    "members_of",
    "overlaps",
    "shape_box_to_origin_box",
    "shape_overlaps",
    "source_for_problem",
]


def shape_box_to_origin_box(
    problem: PlacementProblem,
    placement: Placement,
    cell_of: Mapping[str, str],
    boxes: Mapping[str, tuple[int, int, int, int]],
    box_dbu_per_um: int,
) -> Placement:
    """Convert a placement whose positions are the lower-left of each device's *shape* box (AICL
    positions an abstract that way) into the producer's convention: the lower-left of the
    oriented box ``[0, w] x [0, h]`` measured from the device cell origin (margin included).

    `problem` is the device library's problem, `cell_of` maps a lower-case instance name to its
    GDS cell, `boxes` are the shape boxes of the cells (dbu `box_dbu_per_um`). Entries that are
    not library instances (unresolved groups) are kept as they are. Inverse of what the AICL
    ``place --from`` rows do (`AiclBackend._library_rows`), so native -> AICL -> native keeps
    every position.
    """
    src = placement.source
    dbu = src.dbu_per_um if src else problem.tech.dbu_per_um
    k = dbu / box_dbu_per_um
    sizes = dict(src.sizes) if src else {}
    out: list[PlacedInstance] = []
    for p in placement.placements:
        cell = cell_of.get(_key(p.name)) or cell_of.get(_key(p.name).removeprefix("x"))
        # the entry may carry the X of a subcircuit call (`XM1`) the library instance lacks (`M1`)
        spellings = set(_spellings(p.name))
        inst = next((i for i in problem.instances if _key(i.name) in spellings), None)
        if cell is None or cell not in boxes or inst is None:
            out.append(p)
            continue
        blk = problem.blocks[inst.block]
        w, h = round(blk.width * k), round(blk.height * k)
        b = boxes[cell]
        shape = Rect(x1=round(b[0] * k), y1=round(b[1] * k), x2=round(b[2] * k), y2=round(b[3] * k))
        off = transform_rect(shape, p.orient, w, h, 0, 0)
        out.append(p.model_copy(update={"x": p.x - off.x1, "y": p.y - off.y1}))
        sizes[p.name] = oriented_size(p.orient, w, h)
    note = (
        "positions are converted from the lower-left of the AICL shape boxes to the lower-left "
        "of the oriented box [0,w]x[0,h] from the device cell origin (library cells)"
    )
    new_src = (
        src.model_copy(
            update={
                "sizes": sizes,
                "origin": "lower-left of each instance's oriented box, from the device cell origin",
                "notes": [*src.notes, note],
                "shapes_checked": True,
            }
        )
        if src
        else None
    )
    return placement.model_copy(update={"placements": out, "source": new_src})


def library_fits(problem: PlacementProblem, placement: Placement) -> str | None:
    """None when `placement` was made on the device cells of `problem` (a device library's
    problem): every library instance has its own entry whose box has the library block's size
    (either way round). Otherwise the reason it does not."""
    src = placement.source
    if src is None:
        return "the placement has no source block"
    for inst in problem.instances:
        found = entry_of(placement, inst.name)
        if found is None:
            return f"no position for {inst.name}"
        size = src.sizes.get(found[0])
        blk = problem.block_of(inst.name)
        if found[1] or size is None:
            return f"{inst.name} has no box of its own in the placement"
        if tuple(size) not in ((blk.width, blk.height), (blk.height, blk.width)):
            return f"{inst.name} is {size[0]} x {size[1]} in the placement, not the library's cell"
    return None
