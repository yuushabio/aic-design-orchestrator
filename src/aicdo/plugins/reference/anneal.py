"""Placer `anneal`: simulated annealing on HPWL + area + symmetry penalty.

The state is an instance order, an orientation per instance and a row width; every state is
packed into overlap-free rows (the same packing for all states, groups such as NMOS/PMOS keep
separate rows). Moves swap or relocate instances, flip orientations, pull a symmetry partner
next to its twin and rescale the row width. Everything is driven by `random.Random(seed)`, so
a run is deterministic for a given problem, seed and iteration count.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from pydantic import BaseModel, Field

from aicdo.ir.physical import (
    Orient,
    PlacedInstance,
    Placement,
    PlacementProblem,
    Rect,
    transform_rect,
)
from aicdo.plugins.base import Placer, PluginContext, placer
from aicdo.plugins.metrics import placement_metrics
from aicdo.plugins.reference import REFERENCE_GROUP, REFERENCE_PROVIDER
from aicdo.plugins.reference.common import mirror_of, symmetry_pairs

_FLIPS: tuple[Orient, ...] = ("R0", "MY", "MX", "R180")


class AnnealOptions(BaseModel):
    seed: int = Field(1, description="Random seed (runs are deterministic)")
    iterations: int = Field(4000, ge=0, description="Number of moves")
    t_start: float = Field(1.0, gt=0, description="Start temperature (cost is normalised to ~1)")
    t_end: float = Field(0.005, gt=0, description="End temperature")
    area_weight: float = Field(1.0, ge=0)
    hpwl_weight: float = Field(1.0, ge=0)
    symmetry_weight: float = Field(2.0, ge=0)
    aspect: float = Field(1.0, gt=0, description="Target width / height (area term uses it)")
    gap_um: float = Field(0.0, ge=0, description="Extra gap between neighbours (um)")
    max_instances: int = Field(5000, ge=1, description="Refuse bigger problems (memory/time)")
    group_by: str | None = Field("polarity", description="Device parameter for separate rows")


@dataclass
class _State:
    order: list[str]
    orient: dict[str, Orient]
    width: int

    def copy(self) -> _State:
        return _State(list(self.order), dict(self.orient), self.width)


class _Model:
    def __init__(self, problem: PlacementProblem, opts: AnnealOptions) -> None:
        self.p = problem
        tech = problem.tech
        self.gap = tech.snap(tech.to_dbu(opts.gap_um)) + problem.spacing
        self.names = [i.name for i in problem.instances]
        self.block = {i.name: problem.blocks[i.block] for i in problem.instances}
        self.group = {
            i.name: str(i.params.get(opts.group_by, "")) if opts.group_by else ""
            for i in problem.instances
        }
        self.pairs = symmetry_pairs(problem)
        self.partner = {a: b for a, b in self.pairs} | {b: a for a, b in self.pairs}
        # size and pin offsets (x2 of the centre, relative to the placed lower-left) per orient
        self.size: dict[tuple[str, Orient], tuple[int, int]] = {}
        self.pin: dict[tuple[str, Orient], dict[str, tuple[int, int]]] = {}
        for n in self.names:
            blk = self.block[n]
            for o in blk.orientations or ["R0"]:
                full = transform_rect(
                    Rect(x1=0, y1=0, x2=blk.width, y2=blk.height), o, blk.width, blk.height, 0, 0
                )
                self.size[(n, o)] = (full.width, full.height)
                pins: dict[str, tuple[int, int]] = {}
                for pin in blk.pins:
                    box: Rect | None = None
                    for s in pin.shapes:
                        box = s.rect if box is None else box.union(s.rect)
                    if box is None:
                        continue
                    m = transform_rect(box, o, blk.width, blk.height, 0, 0)
                    pins[pin.name] = (m.cx2, m.cy2)
                self.pin[(n, o)] = pins
        self.nets = [
            [(r.instance, r.pin) for r in net.pins if r.instance in self.block]
            for net in problem.nets
            if net.kind == "signal"
        ]
        self.nets = [n for n in self.nets if len(n) >= 2]
        self.max_w = max((self.size[(n, "R0")][0] for n in self.names), default=0)
        self.aspect = opts.aspect

    def pack(self, st: _State) -> dict[str, tuple[int, int]]:
        pos: dict[str, tuple[int, int]] = {}
        seq = sorted(st.order, key=lambda n: self.group[n])  # stable: keeps the order inside
        x0 = self.p.region.x1 if self.p.region else 0
        y = self.p.region.y1 if self.p.region else 0
        x, row_h, last_group = x0, 0, None
        for n in seq:
            w, h = self.size[(n, st.orient[n])]
            new_row = (last_group is not None and self.group[n] != last_group) or (
                x > x0 and x - x0 + w > st.width
            )
            if new_row:
                y += row_h + self.gap
                x, row_h = x0, 0
            pos[n] = (x, y)
            x += w + self.gap
            row_h = max(row_h, h)
            last_group = self.group[n]
        self._align_axes(st, pos)
        return pos

    def _align_axes(self, st: _State, pos: dict[str, tuple[int, int]]) -> None:
        """Slide rows holding an abutting mirrored pair so all pair axes coincide."""
        axis: float | None = None
        done: set[int] = set()
        for a, b in self.pairs:
            ya = pos[a][1]
            if ya != pos[b][1] or pos[b][0] != pos[a][0] + self.size[(a, st.orient[a])][0]:
                continue
            mid = (pos[a][0] + pos[b][0] + self.size[(b, st.orient[b])][0]) / 2
            if axis is None:
                axis = mid
                done.add(ya)
            elif ya not in done:
                done.add(ya)
                shift = round(axis - mid)
                for n, (px, py) in pos.items():
                    if py == ya:
                        pos[n] = (px + shift, py)

    def cost_parts(self, st: _State, pos: dict[str, tuple[int, int]]) -> tuple[float, float, float]:
        hp = 0.0
        for net in self.nets:
            xs: list[float] = []
            ys: list[float] = []
            for inst, pin in net:
                o = st.orient[inst]
                off = self.pin[(inst, o)].get(pin)
                if off is None:
                    w, h = self.size[(inst, o)]
                    off = (w, h)
                xs.append(pos[inst][0] + off[0] / 2)
                ys.append(pos[inst][1] + off[1] / 2)
            hp += (max(xs) - min(xs)) + (max(ys) - min(ys))
        x2 = max(pos[n][0] + self.size[(n, st.orient[n])][0] for n in pos)
        y2 = max(pos[n][1] + self.size[(n, st.orient[n])][1] for n in pos)
        x1 = min(pos[n][0] for n in pos)
        y1 = min(pos[n][1] for n in pos)
        w, h = x2 - x1, y2 - y1
        area = float(w * h)
        sym = 0.0
        mids: list[float] = []
        for a, b in self.pairs:
            wa, ha = self.size[(a, st.orient[a])]
            wb, hb = self.size[(b, st.orient[b])]
            ca = (pos[a][0] + wa / 2, pos[a][1] + ha / 2)
            cb = (pos[b][0] + wb / 2, pos[b][1] + hb / 2)
            sym += abs(ca[1] - cb[1]) + abs(abs(cb[0] - ca[0]) - (wa + wb) / 2)
            if ca[0] > cb[0]:  # b must be the right one, mirrored
                sym += abs(ca[0] - cb[0]) + wa
            if st.orient[b] != mirror_of(st.orient[a]):
                sym += max(ha, hb)
            mids.append((ca[0] + cb[0]) / 2)
        if len(mids) > 1:
            mean = sum(mids) / len(mids)
            sym += sum(abs(m - mean) for m in mids)
        # aspect deviation keeps the outline close to the target ratio
        aspect_pen = 0.0
        if w > 0 and h > 0:
            aspect_pen = abs(math.log((w / h) / self.aspect)) * math.sqrt(area)
        return hp, area + aspect_pen * math.sqrt(area) * 0.5, sym


@placer("anneal")
class AnnealPlacer(Placer):
    version = "0.1.0"
    title = "Simulated annealing over HPWL"
    group = REFERENCE_GROUP
    provider = REFERENCE_PROVIDER
    description = (
        "Simulated annealing over HPWL + area + symmetry (seeded, deterministic): "
        "a stochastic placer to compare against rows"
    )
    Options = AnnealOptions
    constraints = ("symmetry_pairs",)

    def place(
        self, problem: PlacementProblem, options: AnnealOptions, ctx: PluginContext
    ) -> Placement:
        if len(problem.instances) > options.max_instances:
            raise ValueError(
                f"{len(problem.instances)} instances > max_instances={options.max_instances}"
            )
        m = _Model(problem, options)
        rng = random.Random(options.seed)
        n = len(m.names)
        if n == 0:
            return Placement()
        st = _State(
            order=list(m.names),
            orient={x: "R0" for x in m.names},
            width=max(m.max_w, round(math.sqrt(sum(
                m.size[(x, "R0")][0] * m.size[(x, "R0")][1] for x in m.names) * 1.3))),
        )  # fmt: skip
        for a, b in m.pairs:  # start with every pair mirrored and adjacent
            if "MY" in m.block[b].orientations:
                st.orient[b] = "MY"
            st.order.remove(b)
            st.order.insert(st.order.index(a) + 1, b)
        hp0, ar0, sy0 = m.cost_parts(st, m.pack(st))
        hp0, ar0 = max(hp0, 1.0), max(ar0, 1.0)
        sym_norm = math.sqrt(ar0)

        def total(parts: tuple[float, float, float]) -> float:
            return (
                options.hpwl_weight * parts[0] / hp0
                + options.area_weight * parts[1] / ar0
                + options.symmetry_weight * parts[2] / sym_norm
            )

        cur = total(m.cost_parts(st, m.pack(st)))
        best, best_cost = st.copy(), cur
        iters = options.iterations
        ratio = (options.t_end / options.t_start) ** (1.0 / max(iters, 1))
        temp = options.t_start
        accepted = 0
        for it in range(iters):
            cand = st.copy()
            r = rng.random()
            if r < 0.30 and n > 1:
                i, j = rng.sample(range(n), 2)
                cand.order[i], cand.order[j] = cand.order[j], cand.order[i]
            elif r < 0.55 and n > 1:
                i = rng.randrange(n)
                item = cand.order.pop(i)
                cand.order.insert(rng.randrange(n), item)
            elif r < 0.75:
                x = m.names[rng.randrange(n)]
                allowed = [o for o in _FLIPS if (x, o) in m.size]
                cand.orient[x] = allowed[rng.randrange(len(allowed))]
            elif r < 0.90 and m.pairs:
                a, b = m.pairs[rng.randrange(len(m.pairs))]
                cand.order.remove(b)
                cand.order.insert(cand.order.index(a) + 1, b)
                if (b, mirror_of(cand.orient[a])) in m.size:
                    cand.orient[b] = mirror_of(cand.orient[a])
            else:
                f = rng.uniform(0.75, 1.35)
                total_w = sum(m.size[(x, cand.orient[x])][0] + m.gap for x in m.names)
                cand.width = int(min(max(cand.width * f, m.max_w), total_w))
            new = total(m.cost_parts(cand, m.pack(cand)))
            d = new - cur
            if d <= 0 or rng.random() < math.exp(-d / max(temp, 1e-9)):
                st, cur = cand, new
                accepted += 1
                if cur < best_cost:
                    best, best_cost = st.copy(), cur
            temp *= ratio
            if it % 500 == 0:
                ctx.progress(it / max(iters, 1), f"cost {cur:.4f}")
        pos = m.pack(best)
        placed = [PlacedInstance(name=x, x=pos[x][0], y=pos[x][1], orient=best.orient[x])
                  for x in m.names]  # fmt: skip
        result = Placement(
            placements=placed,
            messages=[f"anneal: {iters} moves, {accepted} accepted, cost {best_cost:.4f}"],
        )
        result.metrics = placement_metrics(problem, result).flat()
        return result
