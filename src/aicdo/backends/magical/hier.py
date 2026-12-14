"""Hierarchical IdeaPlace placement: the grouping, sub-problem, top-problem and flatten steps of
`magical.ideaplace_hier` as pure functions on the IR (no worker; the plugin in `plugins.py` calls
the IdeaPlace host for each problem built here). See docs/backends/magical.md."""

from __future__ import annotations

from dataclasses import dataclass, field

from aicdo.ir.cellspec import Constraints, SymmetryPair
from aicdo.ir.physical import (
    Block,
    InstanceDef,
    LayerRect,
    Net,
    Orient,
    Pin,
    PinRef,
    PlacedInstance,
    PlacementProblem,
    Rect,
    placed_rect,
    transform_rect,
)

#: a group above this many cells cannot be placed by IdeaPlaceEx (measured, see plugins.py)
MAX_CELLS = 100
_MIRROR: dict[str, Orient] = {"R0": "MY", "MY": "R0", "MX": "R180", "R180": "MX"}


class HierError(ValueError):
    pass


@dataclass
class TopRule:
    """What the fixed top-level rule makes of the flat constraints."""

    block_pairs: list[tuple[str, str]] = field(default_factory=list)  # (left, right)
    cross_counts: dict[tuple[str, str], int] = field(default_factory=dict)  # sorted group pair
    leaf_pairs: list[tuple[str, str]] = field(default_factory=list)
    dropped: list[tuple[str, str]] = field(default_factory=list)  # leaf <-> group member pairs
    top_self: list[str] = field(default_factory=list)
    group_pairs: dict[str, int] = field(default_factory=dict)  # same-group pairs per group


def check_groups(problem: PlacementProblem, groups: dict[str, str]) -> dict[str, list[str]]:
    """group -> member instances (problem order); fails on an unknown or clashing name."""
    names = [i.name for i in problem.instances]
    known = set(names)
    unknown = sorted(set(groups) - known)
    if unknown:
        raise HierError(f"groups names {len(unknown)} unknown instance(s), e.g. {unknown[:3]}")
    members: dict[str, list[str]] = {}
    for n in names:
        if n in groups:
            members.setdefault(groups[n], []).append(n)
    clash = sorted(set(members) & {n for n in names if n not in groups})
    clash += sorted(set(members) & known)
    if clash:
        raise HierError(f"group name(s) {sorted(set(clash))} are also instance names")
    for g, ms in members.items():
        if len(ms) > MAX_CELLS:
            raise HierError(
                f"group {g} has {len(ms)} cells: IdeaPlaceEx aborts above {MAX_CELLS} cells"
            )
    return members


def top_rule(constraints: Constraints, groups: dict[str, str]) -> TopRule:
    """The fixed top-level constraint rule (docs/backends/magical.md)."""
    rule = TopRule()
    partner: dict[str, str] = {}
    for p in constraints.symmetry_pairs:
        ga, gb = groups.get(p.a), groups.get(p.b)
        if ga is None and gb is None:
            rule.leaf_pairs.append((p.a, p.b))
        elif ga is None or gb is None:
            rule.dropped.append((p.a, p.b))
        elif ga == gb:
            rule.group_pairs[ga] = rule.group_pairs.get(ga, 0) + 1
        else:
            key = (ga, gb) if ga < gb else (gb, ga)
            if key not in rule.cross_counts:
                rule.block_pairs.append((ga, gb))  # left = the group of the first pair's `a`
            rule.cross_counts[key] = rule.cross_counts.get(key, 0) + 1
    for ga, gb in rule.block_pairs:
        for g, other in ((ga, gb), (gb, ga)):
            if partner.setdefault(g, other) != other:
                raise HierError(
                    f"group {g} is cross-paired with more than one group "
                    f"({partner[g]}, {other}): no block pair rule for that"
                )
    in_block = set(partner)
    for n in constraints.self_symmetric:
        if n not in groups:
            rule.top_self.append(n)
    for g in sorted({groups[n] for n in constraints.self_symmetric if n in groups}):
        if g not in in_block:
            rule.top_self.append(g)
    return rule


def sub_problem(problem: PlacementProblem, group: str, members: list[str]) -> PlacementProblem:
    """The group's own problem: its instances, the nets on their pins (kept whatever the pin
    count), the flat pairs inside the group and the flat self-symmetric members."""
    inside = set(members)
    nets = []
    for net in problem.nets:
        refs = [r for r in net.pins if r.instance in inside]
        if refs:
            nets.append(Net(name=net.name, kind=net.kind, pins=refs))
    c = problem.constraints
    cons = Constraints(
        symmetry_pairs=[p for p in c.symmetry_pairs if p.a in inside and p.b in inside],
        self_symmetric=[n for n in c.self_symmetric if n in inside],
    )
    insts = [i for i in problem.instances if i.name in inside]
    blocks = {i.block: problem.blocks[i.block] for i in insts}
    return problem.model_copy(
        update={"name": f"{problem.name}__{group}", "instances": insts, "blocks": blocks,
                "nets": nets, "constraints": cons}
    )  # fmt: skip


def group_bbox(
    sub: PlacementProblem, placed: dict[str, PlacedInstance]
) -> tuple[int, int, int, int]:
    """(x1, y1, x2, y2) of the placed members."""
    rects = [placed_rect(sub.blocks[i.block], placed[i.name]) for i in sub.instances]
    return (
        min(r.x1 for r in rects),
        min(r.y1 for r in rects),
        max(r.x2 for r in rects),
        max(r.y2 for r in rects),
    )


def block_frames(
    members: dict[str, list[str]],
    subs: dict[str, tuple[PlacementProblem, dict[str, PlacedInstance]]],
    rule: TopRule,
) -> dict[str, tuple[int, int, int, int]]:
    """group -> (x0, y0, width, height): sub-placement bbox corner and block size. IdeaPlaceEx
    asserts that the two cells of a symmetry pair have the same x length, so the two blocks of a
    block pair both get the wider width (the narrower one is padded on the right of its own
    frame; a mirrored block then carries the padding on its left)."""
    out = {}
    for g in members:
        x0, y0, x1, y1 = group_bbox(*subs[g])
        out[g] = (x0, y0, x1 - x0, y1 - y0)
    for a, b in rule.block_pairs:
        w = max(out[a][2], out[b][2])
        for g in (a, b):
            out[g] = (*out[g][:2], w, out[g][3])
    return out


def top_problem(
    problem: PlacementProblem,
    groups: dict[str, str],
    members: dict[str, list[str]],
    subs: dict[str, tuple[PlacementProblem, dict[str, PlacedInstance]]],
    rule: TopRule,
) -> PlacementProblem:
    """Group blocks (sized by `block_frames`) plus the leaf instances. A block has one pin per
    (member instance, member pin) on a net that also touches something outside the group, named
    "<inst>/<pin>", with the member pin's first shape moved into the block's frame (origin = the
    sub-placement bbox corner; the host mirrors the pins of a right block itself)."""
    ent = {i.name: groups.get(i.name, i.name) for i in problem.instances}
    crossing = [n for n in problem.nets if len({ent[r.instance] for r in n.pins}) >= 2]
    wanted: dict[str, set[tuple[str, str]]] = {}
    for net in crossing:
        for r in net.pins:
            if r.instance in groups:
                wanted.setdefault(groups[r.instance], set()).add((r.instance, r.pin))
    blocks: dict[str, Block] = {}
    frames = block_frames(members, subs, rule)
    for g in members:
        _sub, placed = subs[g]
        x0, y0, bw, bh = frames[g]
        pins = []
        for inst, pin in sorted(wanted.get(g, ())):
            blk = problem.block_of(inst)
            p = blk.pin(pin)
            if p is None or not p.shapes:
                continue
            moved = _move_pin_rect(p.shapes[0], blk, placed[inst], x0, y0)
            pins.append(Pin(name=f"{inst}/{pin}", shapes=[moved]))
        blocks[f"hier_{g}"] = Block(
            name=f"hier_{g}", width=bw, height=bh, pins=pins, orientations=["R0", "MY"]
        )
    insts: list[InstanceDef] = []
    seen: set[str] = set()
    for i in problem.instances:
        e = ent[i.name]
        if e in seen:
            continue
        seen.add(e)
        if i.name in groups:
            insts.append(InstanceDef(name=e, block=f"hier_{e}"))
        else:
            insts.append(i)
            blocks[i.block] = problem.blocks[i.block]
    have = {(g, p.name) for g in members for p in blocks[f"hier_{g}"].pins}
    nets = []
    for net in problem.nets:
        refs = []
        for r in net.pins:
            if r.instance in groups:
                if (groups[r.instance], f"{r.instance}/{r.pin}") in have:
                    refs.append(PinRef(instance=groups[r.instance], pin=f"{r.instance}/{r.pin}"))
            else:
                refs.append(r)
        touched = {ent[r.instance] for r in net.pins}
        if len(touched) >= 2 or (touched and not (touched & set(members))):
            nets.append(Net(name=net.name, kind=net.kind, pins=refs))
    pairs = [SymmetryPair(a=a, b=b) for a, b in [*rule.block_pairs, *rule.leaf_pairs]]
    cons = Constraints(symmetry_pairs=pairs, self_symmetric=list(rule.top_self))
    return problem.model_copy(
        update={"name": f"{problem.name}__top", "instances": insts, "blocks": blocks,
                "nets": nets, "constraints": cons}
    )  # fmt: skip


def _move_pin_rect(shape: LayerRect, blk: Block, pl: PlacedInstance, x0: int, y0: int) -> LayerRect:
    r = transform_rect(shape.rect, pl.orient, blk.width, blk.height, pl.x - x0, pl.y - y0)
    return LayerRect(layer=shape.layer, rect=Rect(x1=r.x1, y1=r.y1, x2=r.x2, y2=r.y2))


def flatten(
    members: dict[str, list[str]],
    subs: dict[str, tuple[PlacementProblem, dict[str, PlacedInstance]]],
    top_placed: dict[str, PlacedInstance],
    top_leaf: list[PlacedInstance],
    frames: dict[str, tuple[int, int, int, int]],
) -> list[PlacedInstance]:
    """Flat placements: block position + sub-placement position, the block's mirror applied
    (x' = block width - x - instance width, the orientation flipped R0 <-> MY)."""
    out = list(top_leaf)
    for g, ms in members.items():
        sub, placed = subs[g]
        x0, y0, bw, _bh = frames[g]
        blk = top_placed[g]
        for name in ms:
            p = placed[name]
            w = sub.block_of(name).width
            x, y = p.x - x0, p.y - y0
            orient = p.orient
            if blk.orient == "MY":
                x = bw - x - w
                if orient not in _MIRROR:
                    raise HierError(f"cannot mirror {name} with orientation {orient}")
                orient = _MIRROR[orient]
            elif blk.orient != "R0":
                raise HierError(f"block {g} came back as {blk.orient}")
            out.append(PlacedInstance(name=name, x=blk.x + x, y=blk.y + y, orient=orient))
    return out


def member_key(name: str, group: str) -> str:
    """The member's name with its group replaced: XMxi20__xm7 -> XM@xm7 (path suffix match)."""
    i = name.find(f"{group}__")
    if i < 0:
        raise HierError(f"member {name} does not contain its group {group!r} and '__'")
    return f"{name[:i]}@{name[i + len(group) + 2 :]}"


def reuse_sources(members: dict[str, list[str]], group_subckt: dict[str, str]) -> dict[str, str]:
    """group -> the group whose sub-placement it reuses: of the groups that are instances of the
    same source subckt only the first (sorted group name) is placed; the others map to it."""
    first: dict[str, str] = {}
    out: dict[str, str] = {}
    for g in sorted(members):
        sc = group_subckt.get(g)
        if sc is None:
            continue
        if sc in first:
            out[g] = first[sc]
        else:
            first[sc] = g
    return out


def _block_sig(problem: PlacementProblem, inst: str) -> tuple[object, ...]:
    b = problem.block_of(inst)
    return (b.width, b.height, [p.model_dump() for p in b.pins])


def reuse_placement(
    problem: PlacementProblem,
    src: str,
    src_members: list[str],
    src_placed: dict[str, PlacedInstance],
    g: str,
    ms: list[str],
) -> dict[str, PlacedInstance]:
    """Group g's placement = group src's, member by member on the path suffix. Fails when the member
    sets differ, a corresponding member's block (size, pins) differs, or the in-group constraints
    differ."""
    by_key = {member_key(m, src): m for m in src_members}
    mine = {member_key(m, g): m for m in ms}
    if set(by_key) != set(mine):
        diff = sorted(set(by_key) ^ set(mine))
        raise HierError(
            f"groups {src} and {g} (same subckt) have different members, e.g. {diff[:3]}"
        )
    out = {}
    for k, m in mine.items():
        s = by_key[k]
        if _block_sig(problem, s) != _block_sig(problem, m):
            raise HierError(f"members {s} and {m} (same subckt) have different blocks")
        p = src_placed[s]
        out[m] = PlacedInstance(name=m, x=p.x, y=p.y, orient=p.orient)
    c = problem.constraints
    shape = []
    for gr, mem in ((src, set(src_members)), (g, set(ms))):
        pairs = {
            frozenset((member_key(p.a, gr), member_key(p.b, gr)))
            for p in c.symmetry_pairs
            if p.a in mem and p.b in mem
        }
        selfs = {member_key(n, gr) for n in c.self_symmetric if n in mem}
        shape.append((pairs, selfs))
    if shape[0] != shape[1]:
        raise HierError(f"groups {src} and {g} (same subckt) have different symmetry constraints")
    return out
