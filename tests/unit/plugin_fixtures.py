"""Shared fixtures for the plugin tests: a tiny tech, blocks, problems and fake plugins."""

from __future__ import annotations

from pydantic import BaseModel

from aicdo.ir.cellspec import Constraints
from aicdo.ir.geometry import Point
from aicdo.ir.netlist import Netlist
from aicdo.ir.physical import (
    Block,
    InstanceDef,
    LayerRect,
    Net,
    Pin,
    PinRef,
    PlacedInstance,
    Placement,
    PlacementProblem,
    Rect,
    Routing,
    RoutingLayer,
    RoutingProblem,
    Tech,
    ViaDef,
    Wire,
)
from aicdo.plugins import ConstraintFinder, Placer, PluginContext, Router


def tiny_tech() -> Tech:
    return Tech(
        name="tiny",
        dbu_per_um=1000,
        manufacturing_grid=5,
        layers=[
            RoutingLayer(
                name="M1",
                gds_layer=8,
                direction="horizontal",
                pitch=480,
                track_pitch=420,
                width=160,
                spacing=180,
            ),
            RoutingLayer(
                name="M2",
                gds_layer=10,
                direction="vertical",
                pitch=480,
                track_pitch=480,
                width=200,
                spacing=210,
            ),
        ],
        vias=[ViaDef(name="V1", lower="M1", upper="M2", gds_layer=19)],
    )


def dev_block() -> Block:
    """1000 x 2000 dbu, pin d at (100,100)-(300,300), pin g at (700,1700)-(900,1900)."""
    return Block(
        name="dev",
        width=1000,
        height=2000,
        pins=[
            Pin(
                name="d", shapes=[LayerRect(layer="M1", rect=Rect(x1=100, y1=100, x2=300, y2=300))]
            ),
            Pin(
                name="g",
                shapes=[LayerRect(layer="M1", rect=Rect(x1=700, y1=1700, x2=900, y2=1900))],
            ),
        ],
    )


def problem(n: int = 2, constraints: Constraints | None = None) -> PlacementProblem:
    names = [chr(ord("a") + i) for i in range(n)]
    return PlacementProblem(
        name="t",
        tech=tiny_tech(),
        blocks={"dev": dev_block()},
        instances=[InstanceDef(name=x, block="dev") for x in names],
        nets=[
            Net(name="n1", pins=[PinRef(instance=x, pin="d") for x in names]),
            Net(name="n2", pins=[PinRef(instance=x, pin="g") for x in names]),
        ],
        constraints=constraints or Constraints(),
    )


def placement(*items: tuple[str, int, int]) -> Placement:
    return Placement(placements=[PlacedInstance(name=n, x=x, y=y) for n, x, y in items])


class RowPlacer(Placer):
    name = "row"
    version = "1.2.3"
    description = "test row placer"

    class Options(BaseModel):
        gap: int = 0

    def place(self, problem: PlacementProblem, options: Options, ctx: PluginContext) -> Placement:
        x = 0
        out = []
        for inst in problem.instances:
            out.append(PlacedInstance(name=inst.name, x=x, y=0))
            x += problem.blocks[inst.block].width + options.gap
        ctx.log("row placed")
        return Placement(placements=out)


class EmptyRouter(Router):
    name = "noroute"

    def route(self, problem: RoutingProblem, options: BaseModel, ctx: PluginContext) -> Routing:
        return Routing(unrouted=[n.name for n in problem.nets])


class SamePairFinder(ConstraintFinder):
    name = "samepair"
    description = "pairs the first two devices"

    def find(self, netlist: Netlist, ctx: PluginContext) -> Constraints:
        from aicdo.ir.cellspec import SymmetryPair

        names = [d.name for d in netlist.devices][:2]
        return Constraints(symmetry_pairs=[SymmetryPair(a=names[0], b=names[1])])


def wire(net: str, layer: str, pts: list[tuple[int, int]], width: int = 100) -> Wire:
    return Wire(net=net, layer=layer, points=[Point(x=x, y=y) for x, y in pts], width=width)
