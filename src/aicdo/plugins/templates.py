"""Source templates written by `aicdo plugin new`. Each one is a working plugin."""

from __future__ import annotations

import re
from pathlib import Path

NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")

PLACER = '''"""Placer plugin "__NAME__": a starting point. Edit `place`, then `aicdo plugins list`.

This one puts the instances in a single row, left to right, in netlist order. A placer gets
the whole problem (tech, block abstracts, nets, constraints) and returns where each instance
goes. Coordinates are integers in database units (`problem.tech.dbu_per_um` per micrometre).
The file is reloaded whenever you save it; no packaging needed.

Worked examples to copy (the reference placers use this same API and import no backend):
`rows` = aicdo/plugins/reference/rows.py (deterministic rows), `anneal` = .../anneal.py
(simulated annealing over HPWL). Compare yours with them: `aicdo bench --placers rows,__NAME__`.
Dump a problem to solve it elsewhere: `-p dump_problem=true`, `-p load_solution=<file>`.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from aicdo.ir.physical import PlacedInstance, Placement, PlacementProblem
from aicdo.plugins import Placer, PluginContext, placer
from aicdo.plugins.metrics import placement_metrics


class Options(BaseModel):
    """Settings shown in the UI and passed as `-p options.gap_um=1.0` on the command line."""

    gap_um: float = Field(0.0, ge=0, description="Extra gap between neighbours (um)")


@placer("__NAME__")
class __CLASS__(Placer):
    version = "0.1.0"
    title = "Single-row placer (template)"
    description = "Single row, netlist order (template)"
    Options = Options

    def place(self, problem: PlacementProblem, options: Options, ctx: PluginContext) -> Placement:
        tech = problem.tech
        gap = tech.snap(tech.to_dbu(options.gap_um)) + problem.spacing
        x = problem.region.x1 if problem.region else 0
        y = problem.region.y1 if problem.region else 0
        placed: list[PlacedInstance] = []
        for inst in problem.instances:
            block = problem.blocks[inst.block]
            placed.append(PlacedInstance(name=inst.name, x=x, y=y, orient="R0"))
            x += block.width + gap
            ctx.log(f"placed {inst.name} ({inst.block})")
        result = Placement(placements=placed)
        # Metrics are optional, but they make runs comparable (`aicdo bench` shows them).
        result.metrics = placement_metrics(problem, result).flat()
        return result
'''

ROUTER = '''"""Router plugin "__NAME__": a starting point. Edit `route`, then `aicdo plugins list`.

This one is naive: every net is a star of L-shaped connections from its first pin to the
others, horizontal parts on the lowest horizontal layer, vertical parts on the lowest vertical
layer, with a via at each corner. It ignores obstructions and other nets (so it can short):
replace it with your algorithm. The problem has the pins already moved into place.

Worked example to copy: `maze` = aicdo/plugins/reference/maze.py (grid A* with vias, rip-up and
retry; it uses only the public IR). Compare yours with it: `aicdo bench --routers maze,__NAME__`.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from aicdo.ir.geometry import Point
from aicdo.ir.physical import PinRef, Rect, Routing, RoutingProblem, ViaInst, Wire
from aicdo.plugins import PluginContext, Router, router


class Options(BaseModel):
    width_factor: float = Field(1.0, gt=0, description="Wire width / minimum width")


def _center(problem: RoutingProblem, inst: str, pin: str) -> Point | None:
    box: Rect | None = None
    for s in problem.pin_shapes(PinRef(instance=inst, pin=pin)):
        box = s.rect if box is None else box.union(s.rect)
    if box is None:
        return None
    return Point(x=box.cx2 // 2, y=box.cy2 // 2)


@router("__NAME__")
class __CLASS__(Router):
    version = "0.1.0"
    title = "Star router (template)"
    description = "Star of L-shaped connections (template)"
    Options = Options

    def route(self, problem: RoutingProblem, options: Options, ctx: PluginContext) -> Routing:
        tech = problem.tech
        horiz = next((x for x in tech.layers if x.direction == "horizontal"), None)
        vert = next((x for x in tech.layers if x.direction == "vertical"), None)
        out = Routing()
        if horiz is None or vert is None:
            out.messages.append("tech has no horizontal and vertical layer")
            out.unrouted = [n.name for n in problem.nets]
            return out
        for net in problem.nets:
            pts = [c for ref in net.pins if (c := _center(problem, ref.instance, ref.pin))]
            if len(pts) < 2:
                continue
            w = net.width or max(round(horiz.width * options.width_factor), horiz.width)
            a = pts[0]
            for b in pts[1:]:
                corner = Point(x=b.x, y=a.y)
                out.wires.append(Wire(net=net.name, layer=horiz.name, points=[a, corner], width=w))
                out.wires.append(Wire(net=net.name, layer=vert.name, points=[corner, b], width=w))
                via = tech.via_between(horiz.name, vert.name) or tech.via_between(
                    vert.name, horiz.name
                )
                if via is not None:
                    out.vias.append(ViaInst(net=net.name, via=via.name, x=corner.x, y=corner.y))
        return out
'''

CONSTRAINT_FINDER = '''"""Constraint finder "__NAME__": a starting point. Edit `find`, then list it.

A finder reads a netlist and returns layout constraints. This one marks two transistors of the
same model and size that share a gate net as a matched, symmetric pair. The result is stored
on the design (`netlist.analyze`) and passed to the placer.

Worked example to copy: `pairs` = aicdo/plugins/reference/pairs.py (differential pairs and
current mirrors).
"""

from __future__ import annotations

from aicdo.ir.cellspec import Constraints, MatchingGroup, PlacementStyle, SymmetryPair
from aicdo.ir.netlist import Device, Netlist
from aicdo.plugins import ConstraintFinder, PluginContext, constraint_finder


def _devices(nl: Netlist) -> list[Device]:
    return [*nl.devices, *(d for sub in nl.subckts for d in _devices(sub))]


@constraint_finder("__NAME__")
class __CLASS__(ConstraintFinder):
    version = "0.1.0"
    title = "Same-gate matcher (template)"
    description = "Same model and size, same gate net (template)"

    def find(self, netlist: Netlist, ctx: PluginContext) -> Constraints:
        found = Constraints()
        seen: dict[tuple[object, ...], str] = {}
        for dev in _devices(netlist):
            if dev.model is None or len(dev.terminals) < 4:  # MOS: drain gate source bulk
                continue
            key = (dev.model, dev.terminals[1], tuple(sorted(dev.params.items())))
            if key in seen:
                a, b = seen[key], dev.name
                found.symmetry_pairs.append(SymmetryPair(a=a, b=b))
                found.matching_groups.append(
                    MatchingGroup(name=f"{a}_{b}", devices=[a, b], style=PlacementStyle.NONE)
                )
                ctx.log(f"matched {a} and {b}")
            else:
                seen[key] = dev.name
        return found
'''

TEMPLATES: dict[str, str] = {
    "placer": PLACER,
    "router": ROUTER,
    "constraint_finder": CONSTRAINT_FINDER,
}


def class_name(name: str) -> str:
    parts = re.split(r"[^A-Za-z0-9]+", name)
    return "".join(p[:1].upper() + p[1:] for p in parts if p) or "MyPlugin"


def file_stem(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", name)


def render_template(kind: str, name: str) -> str:
    if kind not in TEMPLATES:
        raise KeyError(f"no template for kind {kind!r}; known: {', '.join(TEMPLATES)}")
    if not NAME_RE.match(name):
        raise ValueError(f"invalid plugin name {name!r} (letters, digits, '_', '-', '.')")
    return TEMPLATES[kind].replace("__CLASS__", class_name(name)).replace("__NAME__", name)


def write_template(project_root: Path, kind: str, name: str, force: bool = False) -> Path:
    """Write `<project>/plugins/<name>.py`; refuses to overwrite unless `force`."""
    text = render_template(kind, name)
    path = project_root / "plugins" / f"{file_stem(name)}.py"
    if path.exists() and not force:
        raise FileExistsError(f"{path} already exists (use --force to overwrite)")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path
