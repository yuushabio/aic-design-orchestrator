"""Maze router: pins on any routing layer, foreign pin metal as obstacle, thin pins keep tracks.

Small synthetic `RoutingProblem`s; geometry is checked from the routing itself (wire rectangles
against the pin shapes of other nets) so the tests do not depend on how the mesh is built.
"""

from __future__ import annotations

import math

from aicdo.backends.native.geometry import routing_shapes
from aicdo.ir.physical import (
    LayerRect,
    Pin,
    PinRef,
    PlacedBlock,
    Rect,
    Routing,
    RoutingNet,
    RoutingProblem,
    Tech,
)
from aicdo.plugins import PluginContext
from aicdo.plugins.metrics import routing_metrics
from aicdo.plugins.reference.maze import MazeRouter, _Maze
from tests.unit.test_reference_plugins import ihp_like_tech


def rect(x1: int, y1: int, x2: int, y2: int) -> Rect:
    return Rect(x1=x1, y1=y1, x2=x2, y2=y2)


def inst(
    name: str, pins: dict[str, tuple[str, Rect]], obs: list[LayerRect] | None = None
) -> PlacedBlock:
    allr = [r for _, r in pins.values()]
    bbox = allr[0]
    for r in allr[1:]:
        bbox = bbox.union(r)
    return PlacedBlock(
        name=name, block="b", x=bbox.x1, y=bbox.y1, bbox=bbox,
        pins=[Pin(name=n, shapes=[LayerRect(layer=ly, rect=r)]) for n, (ly, r) in pins.items()],
        obstructions=obs or [],
    )  # fmt: skip


def problem(
    insts: list[PlacedBlock], nets: dict[str, list[tuple[str, str]]], tech: Tech | None = None
) -> RoutingProblem:
    return RoutingProblem(
        name="t", tech=tech or ihp_like_tech(), instances=insts,
        nets=[
            RoutingNet(name=n, pins=[PinRef(instance=i, pin=p) for i, p in pins])
            for n, pins in nets.items()
        ],
        region=rect(-2000, -2000, 9000, 7000),
    )  # fmt: skip


def route(rp: RoutingProblem) -> Routing:
    return MazeRouter().route(rp, MazeRouter.Options(), PluginContext())


def gap(a: Rect, b: Rect) -> float:
    dx = max(a.x1 - b.x2, b.x1 - a.x2, 0)
    dy = max(a.y1 - b.y2, b.y1 - a.y2, 0)
    return math.hypot(dx, dy)


def wire_rects(out: Routing) -> list[tuple[str, str, Rect]]:
    res = []
    for w in out.wires:
        h = w.width // 2
        for a, b in (
            zip(w.points, w.points[1:], strict=False)
            if len(w.points) > 1
            else [(w.points[0], w.points[0])]
        ):
            res.append((w.net, w.layer, rect(min(a.x, b.x) - h, min(a.y, b.y) - h,
                                            max(a.x, b.x) + h, max(a.y, b.y) + h)))  # fmt: skip
    return res


def assert_clear_of_foreign_pins(rp: RoutingProblem, out: Routing) -> None:
    owner = {(r.instance, r.pin): n.name for n in rp.nets for r in n.pins}
    spacing = {lay.name: lay.spacing for lay in rp.tech.layers}
    for net, layer, wr in wire_rects(out):
        for i in rp.instances:
            for p in i.pins:
                if owner.get((i.name, p.name)) == net:
                    continue
                for s in p.shapes:
                    if s.layer == layer:
                        assert gap(wr, s.rect) >= spacing[layer], (net, layer, i.name, p.name)


# ------------------------------------------------------------------ foreign pin metal


def strap_field() -> RoutingProblem:
    """Three devices whose Metal3 straps (0.2 x 1.2, vertical) of different nets sit close
    to each other, as in a BAG device cell: the routes must pass them at the layer spacing."""

    def dev(name: str, x: int, y: int) -> PlacedBlock:
        return inst(name, {
            "D": ("Metal3", rect(x + 780, y + 400, x + 980, y + 1600)),
            "G": ("Metal3", rect(x + 270, y + 0, x + 470, y + 1200)),
            "S": ("Metal3", rect(x + 1290, y + 800, x + 1490, y + 2000)),
            "B": ("Metal2", rect(x + 0, y + 2300, x + 1700, y + 2500)),
        })  # fmt: skip

    insts = [dev("A", 0, 0), dev("B", 3000, 200), dev("C", 1500, 3500)]
    nets = {
        "n1": [("A", "D"), ("B", "G")],
        "n2": [("A", "S"), ("C", "G")],
        "n3": [("B", "D"), ("C", "S")],
        "bulk": [("A", "B"), ("B", "B"), ("C", "B")],
    }
    return problem(insts, nets)


def test_foreign_pin_metal_is_an_obstacle_on_every_layer() -> None:
    rp = strap_field()
    out = route(rp)
    assert out.unrouted == [], out.messages
    m = routing_metrics(rp, out)
    assert m.shorts == 0
    assert_clear_of_foreign_pins(rp, out)
    assert {w.layer for w in out.wires} & {"Metal2", "Metal3"}


def test_a_net_may_use_its_own_pin_metal() -> None:
    rp = strap_field()
    out = route(rp)
    # the bulk rails are Metal2 pins of one net: it lands on them directly (no Via1 at them)
    assert "bulk" not in out.unrouted
    assert not [v for v in out.vias if v.net == "bulk" and v.via == "Via1"]
    rails = [s.rect for i in rp.instances for p in i.pins if p.name == "B" for s in p.shapes]
    for r in rails:
        assert any(
            wr.x1 < r.x2 and r.x1 < wr.x2 and wr.y1 < r.y2 and r.y1 < wr.y2
            for n, ly, wr in wire_rects(out)
            if n == "bulk" and ly == "Metal2"
        ), r


def test_unconnected_pin_metal_is_also_an_obstacle() -> None:
    a = inst(
        "A", {"P": ("Metal3", rect(0, 0, 200, 1200)), "Q": ("Metal2", rect(0, 1500, 200, 2700))}
    )
    b = inst(
        "B",
        {"P": ("Metal3", rect(4000, 0, 4200, 1200)), "Q": ("Metal2", rect(2000, 800, 2200, 2000))},
    )
    c = inst("C", {"X": ("Metal2", rect(2000, 2400, 2200, 3000))})  # in no net
    rp = problem([a, b, c], {"n": [("A", "P"), ("B", "P")], "m": [("A", "Q"), ("B", "Q")]})
    out = route(rp)
    assert out.unrouted == [], out.messages
    assert routing_metrics(rp, out).shorts == 0
    for net, layer, wr in wire_rects(out):
        if layer == "Metal2":
            assert gap(wr, rect(2000, 2400, 2200, 3000)) >= 210, net


# ------------------------------------------------------------------ access per pin layer


def test_access_lands_directly_on_metal3_pins() -> None:
    a = inst("A", {"P": ("Metal3", rect(0, 0, 200, 1200))})
    b = inst("B", {"P": ("Metal1", rect(3000, 0, 3160, 1200))})
    rp = problem([a, b], {"n": [("A", "P"), ("B", "P")]})
    mz = _Maze(rp, MazeRouter.Options(), PluginContext())
    mz.run()
    nodes = mz.access[("A", "P")]
    assert nodes
    for n in nodes:
        li, i, j = mz.grid.split(n)
        assert mz.layers[li].name == "Metal3"  # on the pin's own layer
        assert 0 <= mz.grid.xs[i] <= 200 and 0 <= mz.grid.ys[j] <= 1200
    out = route(rp)
    assert out.unrouted == []
    # a Metal3 wire ends inside the pin, with no via stack needed to reach it
    pin = rect(0, 0, 200, 1200)
    ends = [
        (p.x, p.y) for w in out.wires if w.layer == "Metal3" for p in w.points
        if pin.x1 <= p.x <= pin.x2 and pin.y1 <= p.y <= pin.y2
    ]  # fmt: skip
    assert ends
    assert not [v for v in out.vias if pin.x1 - 150 <= v.x <= pin.x2 + 150 and v.via == "Via1"
                and pin.y1 <= v.y <= pin.y2]  # fmt: skip


def test_metal2_pins_need_no_metal1_pad() -> None:
    """A Metal2 pin next to a Metal1 obstruction: it has no Metal1 via pad and needs none."""
    a = inst("A", {"P": ("Metal2", rect(0, 0, 200, 1200))})
    b = inst("B", {"P": ("Metal2", rect(3000, 0, 3200, 1200))})
    obs = [LayerRect(layer="Metal1", rect=rect(-300, -300, 500, 1500))]  # covers A.P
    b.obstructions = obs
    rp = problem([a, b], {"n": [("A", "P"), ("B", "P")]})
    out = route(rp)
    assert out.unrouted == [], out.messages
    assert not [v for v in out.vias if v.via == "Via1"]


def test_compact_pin_uses_existing_metal_to_enclose_a_via() -> None:
    tech = ihp_like_tech()
    via = tech.vias[1]
    via.cut_width = 190
    via.enclosure_lower = 5
    # Direct vertical access here would grow the pin towards the neighbouring
    # metal, which already sits at the minimum track spacing.
    pin = rect(0, 0, 1000, 200)
    obs = [
        LayerRect(layer="Metal2", rect=rect(0, y, 1000, y + 200))
        for y in (-420, 420)
    ]
    a = inst("A", {"P": ("Metal2", pin)}, obs)
    b = inst("B", {"P": ("Metal3", rect(4000, 0, 5000, 200))})
    rp = problem([a, b], {"n": [("A", "P"), ("B", "P")]}, tech)
    out = route(rp)
    assert out.unrouted == [], out.messages
    landing = next(v for v in out.vias if v.landing_layer == "Metal2")
    assert landing.via == "Via2"
    assert landing.y == 100 and 145 <= landing.x <= 855
    boxes, _ = routing_shapes(rp, out)
    assert not any(
        b["l"] == tech.layer("Metal2").gds_layer
        and b["x1"] <= landing.x <= b["x2"]
        and b["y1"] <= landing.y <= b["y2"]
        for b in boxes
    )


def test_pin_on_the_layer_above_the_routed_ones_is_reached_by_a_via() -> None:
    a = inst("A", {"P": ("Metal4", rect(0, 0, 200, 1200))})
    b = inst("B", {"P": ("Metal1", rect(3000, 0, 3160, 1200))})
    rp = problem([a, b], {"n": [("A", "P"), ("B", "P")]})
    out = MazeRouter().route(rp, MazeRouter.Options(layers=2), PluginContext())
    assert out.unrouted == [], out.messages
    assert {w.layer for w in out.wires} <= {"Metal2", "Metal3"}
    vias = [v for v in out.vias if v.via == "Via3"]  # Metal3 -> Metal4 at the pin
    assert len(vias) == 1 and 0 <= vias[0].x <= 200 and 0 <= vias[0].y <= 1200


# ------------------------------------------------------------------ thin pins and tracks


def test_thin_metal2_pins_keep_the_tracks_they_do_not_block() -> None:
    """A pin narrower than 0.6 um used to get a track through its middle and lose every lattice
    line within a track distance of it, even the line inside the pin itself. Now the lattice
    line that reaches the pin serves it and nothing else is dropped."""
    probe = problem([inst("A", {"P": ("Metal2", rect(0, 0, 200, 900))})], {})
    pitch = _Maze(probe, MazeRouter.Options(), PluginContext()).pitch
    lat = -2000 + 8 * pitch  # a lattice line (region starts at x = -2000, snapped to 5)
    lat = round(lat / 5) * 5
    pin = rect(lat - 150, 0, lat + 250, 900)  # 0.4 wide, centre 50 nm off the line
    far = rect(5000, 0, 5200, 900)
    rp = problem(
        [inst("A", {"P": ("Metal2", pin)}), inst("B", {"P": ("Metal2", far)})],
        {"n": [("A", "P"), ("B", "P")]},
    )
    mz = _Maze(rp, MazeRouter.Options(), PluginContext())
    xs = mz.grid.xs
    assert lat in xs and (lat + 50) not in xs
    assert all(lat + k * pitch in xs for k in (-3, -2, -1, 1, 2, 3))
    out = route(rp)
    assert out.unrouted == [], out.messages


def test_thin_pin_between_lattice_lines_gets_access_on_a_track() -> None:
    a = inst("A", {"P": ("Metal2", rect(100, 0, 160, 900))})  # 60 nm wide, off the lattice
    b = inst("B", {"P": ("Metal2", rect(3030, 0, 3090, 900))})
    rp = problem([a, b], {"n": [("A", "P"), ("B", "P")]})
    out = route(rp)
    assert out.unrouted == [], out.messages
    assert routing_metrics(rp, out).shorts == 0


def test_many_thin_metal2_pins_all_route() -> None:
    """Rows of thin Metal2 pins of different nets at an awkward pitch: every net routes."""
    a_pins = {f"P{k}": ("Metal2", rect(700 * k, 0, 700 * k + 80, 1000)) for k in range(5)}
    b_pins = {f"P{k}": ("Metal2", rect(700 * k + 20, 4000, 700 * k + 100, 5000)) for k in range(5)}
    rp = problem(
        [inst("A", a_pins), inst("B", b_pins)],
        {f"n{k}": [("A", f"P{k}"), ("B", f"P{k}")] for k in range(5)},
    )
    out = route(rp)
    assert out.unrouted == [], out.messages
    assert routing_metrics(rp, out).shorts == 0
    assert_clear_of_foreign_pins(rp, out)
