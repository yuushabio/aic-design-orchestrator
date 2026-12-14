"""Placer `rows`: deterministic row placement.

Instances are grouped into units (a symmetric pair is one unit: the left device as given, the
right one mirrored about the vertical axis, both abutting), the units are ordered so that
neighbours share nets, and the units are filled into rows left to right. Rows are bottom
aligned and stacked upwards. With `group_by` set (default: the `polarity` device parameter) each
group (e.g. all NMOS, then all PMOS) gets its own rows.
"""

from __future__ import annotations

from math import sqrt

from pydantic import BaseModel, Field

from aicdo.ir.physical import Orient, PlacedInstance, Placement, PlacementProblem
from aicdo.plugins.base import Placer, PluginContext, placer
from aicdo.plugins.metrics import placement_metrics
from aicdo.plugins.reference import REFERENCE_GROUP, REFERENCE_PROVIDER
from aicdo.plugins.reference.common import allowed, mirror_of, shared_nets, symmetry_pairs


class RowsOptions(BaseModel):
    gap_um: float = Field(0.0, ge=0, description="Extra gap between neighbouring units (um)")
    aspect: float = Field(1.0, gt=0, description="Target width / height of the placement")
    row_width_um: float | None = Field(None, gt=0, description="Row width limit; default: auto")
    group_by: str | None = Field(
        "polarity", description="Device parameter whose values get separate rows ('' = none)"
    )
    flip_rows: bool = Field(False, description="Mirror every second row about the x axis")


class _Unit:
    def __init__(self, members: list[str]) -> None:
        self.members = members
        self.width = 0
        self.height = 0


@placer("rows")
class RowsPlacer(Placer):
    version = "0.1.0"
    title = "Row-based placer"
    group = REFERENCE_GROUP
    provider = REFERENCE_PROVIDER
    description = (
        "Row-based placer, a minimal reference: "
        "deterministic rows, symmetric pairs mirrored, adjacent and abutting"
    )
    Options = RowsOptions
    constraints = ("symmetry_pairs", "matching_groups")

    def place(
        self, problem: PlacementProblem, options: RowsOptions, ctx: PluginContext
    ) -> Placement:
        tech = problem.tech
        gap = tech.snap(tech.to_dbu(options.gap_um)) + problem.spacing
        by_name = {i.name: i for i in problem.instances}
        size = {n: (problem.blocks[i.block].width, problem.blocks[i.block].height)
                for n, i in by_name.items()}  # fmt: skip
        nets = shared_nets(problem)

        # ---- units: pairs first, then matching groups, then singles
        units: list[_Unit] = []
        taken: set[str] = set()
        for a, b in symmetry_pairs(problem):
            units.append(_Unit([a, b]))
            taken.update((a, b))
        for g in problem.constraints.matching_groups:
            members = [d for d in g.devices if d in by_name and d not in taken]
            if len(members) >= 2:
                units.append(_Unit(members))
                taken.update(members)
        for inst in problem.instances:
            if inst.name not in taken:
                units.append(_Unit([inst.name]))
        order = {i.name: k for k, i in enumerate(problem.instances)}
        units.sort(key=lambda u: min(order[m] for m in u.members))
        for u in units:
            u.width = sum(size[m][0] for m in u.members)
            u.height = max(size[m][1] for m in u.members)

        # ---- groups (separate rows) and ordering by shared nets
        def group_of(u: _Unit) -> str:
            if not options.group_by:
                return ""
            return str(by_name[u.members[0]].params.get(options.group_by, ""))

        groups: dict[str, list[_Unit]] = {}
        for u in units:
            groups.setdefault(group_of(u), []).append(u)

        def unit_nets(u: _Unit) -> set[str]:
            return set().union(*(nets[m] for m in u.members))

        def chain(us: list[_Unit]) -> list[_Unit]:
            left = list(us)
            out = [left.pop(0)]
            while left:
                recent = set().union(*(unit_nets(x) for x in out[-2:]))
                best = max(range(len(left)), key=lambda k: (len(recent & unit_nets(left[k])), -k))
                out.append(left.pop(best))
            return out

        total_area = sum(u.width * u.height for u in units) or 1
        target = (
            tech.to_dbu(options.row_width_um)
            if options.row_width_um
            else round(sqrt(total_area * options.aspect * 1.3))
        )
        target = max(target, max((u.width for u in units), default=0))

        # ---- fill rows
        x0 = problem.region.x1 if problem.region else 0
        y = problem.region.y1 if problem.region else 0
        placed: list[PlacedInstance] = []
        messages: list[str] = []
        row_no = 0
        for key in sorted(groups):
            ordered = chain(groups[key])
            rows: list[list[_Unit]] = [[]]
            width = 0
            for u in ordered:
                add = u.width + (gap if rows[-1] else 0)
                if rows[-1] and width + add > target:
                    rows.append([])
                    width = 0
                    add = u.width
                rows[-1].append(u)
                width += add
            for row in rows:
                flip = options.flip_rows and row_no % 2 == 1
                x = x0
                for u in row:
                    first: Orient = "MX" if flip else "R0"
                    for k, m in enumerate(u.members):
                        orient: Orient = first if k % 2 == 0 else mirror_of(first)
                        if not allowed(problem, m, orient):
                            orient = "R0" if allowed(problem, m, "R0") else orient
                            messages.append(f"{m}: orientation {first} not allowed, using {orient}")
                        placed.append(PlacedInstance(name=m, x=x, y=y, orient=orient))
                        x += size[m][0]
                    x += gap
                y += max(u.height for u in row) + gap
                row_no += 1
        # rows with symmetric pairs: slide each row so the pair axes coincide
        by_name_pl = {p.name: p for p in placed}
        axis: float | None = None
        for row_y in sorted({p.y for p in placed}):
            same_row = [p for p in placed if p.y == row_y]
            mids = [
                (by_name_pl[a].x + by_name_pl[b].x + size[b][0]) / 2
                for a, b in symmetry_pairs(problem)
                if by_name_pl[a].y == row_y and by_name_pl[b].y == row_y
            ]
            if not mids:
                continue
            if axis is None:
                axis = mids[0]
                continue
            shift = tech.snap(round(axis - mids[0]))
            for p in same_row:
                p.x += shift
        if placed:
            low = min(p.x for p in placed) - x0
            if low:
                for p in placed:
                    p.x -= low
        result = Placement(placements=placed, messages=messages)
        result.metrics = placement_metrics(problem, result).flat()
        return result
