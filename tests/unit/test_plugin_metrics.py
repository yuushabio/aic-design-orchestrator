"""Metrics with hand-computed values (tiny tech: 1000 dbu per um; block 1000 x 2000)."""

from __future__ import annotations

import pytest

from aicdo.ir.cellspec import (
    Alignment,
    Boundary,
    Constraints,
    FixedPosition,
    Ordering,
    SymmetryPair,
)
from aicdo.ir.physical import (
    Net,
    PinRef,
    PlacedInstance,
    Placement,
    Routing,
    RoutingProblem,
    ViaInst,
    build_routing_problem,
)
from aicdo.plugins.metrics import hpwl, placement_metrics, routing_metrics
from tests.unit.plugin_fixtures import placement, problem, wire


def test_hpwl_bbox_aspect_utilization() -> None:
    p = problem(2)
    m = placement_metrics(p, placement(("a", 0, 0), ("b", 2000, 0)))
    # n1: d centres (200,200) and (2200,200) -> 2000; n2: (800,1800), (2800,1800) -> 2000
    assert m.hpwl == 4000 and m.hpwl_um == 4.0
    assert (m.bbox_width, m.bbox_height, m.bbox_area) == (3000, 2000, 6_000_000)
    assert m.bbox_area_um2 == 6.0 and m.aspect == 1.5
    assert m.block_area == 4_000_000 and m.utilization == pytest.approx(2 / 3)
    assert m.overlap_area == 0 and m.overlap_pairs == 0 and m.violations == []
    flat = m.flat()
    assert flat["hpwl_um"] == 4.0 and flat["violations"] == 0


def test_hpwl_with_mirror_and_offset() -> None:
    p = problem(2)
    # b mirrored in x: pin d centre x = 2000 + (1000 - 200) = 2800, g centre x = 2000 + 200 = 2200
    pl = Placement(
        placements=[
            PlacedInstance(name="a", x=0, y=0),
            PlacedInstance(name="b", x=2000, y=500, orient="MY"),
        ]
    )
    # n1: (200,200)-(2800,700) -> 2600+500 ; n2: (800,1800)-(2200,2300) -> 1400+500
    assert hpwl(p, pl) == 3100 + 1900


def test_hpwl_ignores_single_pin_and_unplaced() -> None:
    p = problem(2)
    p.nets.append(Net(name="solo", pins=[PinRef(instance="a", pin="d")]))
    m = placement_metrics(p, placement(("a", 0, 0)))
    assert m.hpwl == 0 and m.unplaced == ["b"]
    assert "instance b is not placed" in m.violations


def test_overlap() -> None:
    p = problem(3)
    m = placement_metrics(p, placement(("a", 0, 0), ("b", 2000, 0), ("c", 500, 0)))
    # c (500..1500) overlaps a (0..1000) in x by 500, full height 2000
    assert m.overlap_area == 1_000_000 and m.overlap_pairs == 1


def test_symmetry_error() -> None:
    sym = Constraints(symmetry_pairs=[SymmetryPair(a="a", b="b")])
    p = problem(2, sym)
    ok = placement_metrics(p, placement(("a", 0, 0), ("b", 2000, 0)))
    assert ok.symmetry_error == 0 and ok.violations == []
    bad = placement_metrics(p, placement(("a", 0, 0), ("b", 2000, 100)))
    # one pair: centres differ in y by 100; axis = own midpoint so no x error
    assert bad.symmetry_error == 100
    assert bad.violations == ["symmetry a/b (vertical) off by 100"]
    assert (
        placement_metrics(p, placement(("a", 0, 0), ("b", 2000, 100)), tolerance=100).violations
        == []
    )


def test_symmetry_shared_axis_between_pairs() -> None:
    sym = Constraints(symmetry_pairs=[SymmetryPair(a="a", b="b"), SymmetryPair(a="c", b="d")])
    p = problem(4, sym)
    # pair a/b midpoint x = (500+2500)/2 = 1500 ; pair c/d midpoint = (500+3500)/2 = 2000
    # shared axis = 1750 -> each pair is off by 250
    m = placement_metrics(
        p, placement(("a", 0, 0), ("b", 2000, 0), ("c", 0, 3000), ("d", 3000, 3000))
    )
    assert m.symmetry_error == 500


def test_symmetry_groups_have_one_axis_each() -> None:
    from aicdo.ir.cellspec import SymmetryGroup

    g = [
        SymmetryGroup(pairs=[SymmetryPair(a="a", b="b")]),
        SymmetryGroup(pairs=[SymmetryPair(a="c", b="d")]),
    ]
    sym = Constraints(symmetry_pairs=[p for x in g for p in x.pairs], symmetry_groups=g)
    p = problem(4, sym)
    m = placement_metrics(
        p, placement(("a", 0, 0), ("b", 2000, 0), ("c", 0, 3000), ("d", 3000, 3000))
    )
    assert m.symmetry_error == 0  # the flat pairs alone would share one axis (500, above)


def test_constraint_violations() -> None:
    c = Constraints(
        alignment=[Alignment(devices=["a", "b"], edge="bottom")],
        ordering=[Ordering(devices=["b", "a"], direction="left_to_right")],
        fixed=[FixedPosition(device="a", x_um=1.0, y_um=0.0)],
        boundary=Boundary(width_um=2.0, height_um=1.0),
        aspect_ratio=1.0,
    )
    p = problem(2, c)
    m = placement_metrics(p, placement(("a", 0, 0), ("b", 2000, 100)))
    v = "\n".join(m.violations)
    assert "alignment bottom of a,b" in v
    assert "ordering left_to_right: b before a" in v
    assert "fixed a at (0,0) not (1000,0)" in v
    assert "boundary 2000x1000 exceeded by 3000x2100" in v
    assert "aspect 1.429 not 1.000" in v
    assert m.flat()["violations"] == 5
    good = Constraints(
        alignment=[Alignment(devices=["a", "b"], edge="bottom")],
        ordering=[Ordering(devices=["a", "b"])],
        fixed=[FixedPosition(device="a", x_um=0, y_um=0)],
    )
    assert (
        placement_metrics(problem(2, good), placement(("a", 0, 0), ("b", 2000, 0))).violations == []
    )


def test_region_and_spacing() -> None:
    from aicdo.ir.physical import Rect

    p = problem(2)
    p.region = Rect(x1=0, y1=0, x2=2500, y2=2000)
    p.spacing = 100
    m = placement_metrics(p, placement(("a", 0, 0), ("b", 1050, 0)))
    assert "b outside the region" not in m.violations
    assert "spacing between a and b" in m.violations
    m2 = placement_metrics(p, placement(("a", 0, 0), ("b", 2000, 0)))
    assert m2.violations == ["b outside the region"]


# ---- routing ------------------------------------------------------------------------


def _routing_problem() -> RoutingProblem:
    p = problem(2)
    p.nets.append(
        Net(name="n3", pins=[PinRef(instance="a", pin="d"), PinRef(instance="b", pin="g")])
    )
    return build_routing_problem(p, placement(("a", 0, 0), ("b", 2000, 0)))


def test_routing_metrics_counts() -> None:
    rp = _routing_problem()
    r = Routing(
        wires=[
            wire("n1", "M1", [(0, 5000), (1000, 5000), (1000, 5500)]),
            wire("n1", "M2", [(1000, 5500), (1000, 6500)]),
            wire("n2", "M1", [(0, 7000), (400, 7000)]),
        ],
        vias=[ViaInst(net="n1", via="V1", x=1000, y=5500)],
    )
    m = routing_metrics(rp, r)
    assert m.wirelength == {"M1": 1000 + 500 + 400, "M2": 1000}
    assert m.total_wirelength == 2900 and m.via_count == 1 and m.vias == {"V1": 1}
    assert m.unrouted == ["n3"]  # n1, n2 have wires; n3 has two pins and none
    assert m.shorts == 0
    flat = m.flat(1000)
    assert flat["wirelength_um"] == 2.9 and flat["wl_M1_um"] == 1.9 and flat["unrouted"] == 1


def test_routing_shorts() -> None:
    rp = _routing_problem()
    r = Routing(
        wires=[
            wire("n1", "M1", [(0, 5000), (1000, 5000)]),  # y 4950..5050
            wire("n2", "M1", [(500, 5100), (900, 5100)]),  # y 5050..5150: touches
            wire("n2", "M2", [(500, 5100), (500, 6000)]),  # other layer, no short
        ],
        unrouted=["n3"],
    )
    m = routing_metrics(rp, r)
    assert m.shorts == 1 and m.short_pairs == [("n1", "n2", "M1")]
    assert m.unrouted == ["n3"]


def test_routing_short_to_foreign_pin() -> None:
    rp = _routing_problem()
    # a.g pin (net n2) is at (700..900, 1700..1900); a net-n1 wire crosses it on M1
    r = Routing(wires=[wire("n1", "M1", [(600, 1800), (1000, 1800)])])
    m = routing_metrics(rp, r)
    assert ("n1", "n2", "M1") in m.short_pairs
    # the same wire on the pin's own net is fine
    ok = routing_metrics(rp, Routing(wires=[wire("n2", "M1", [(600, 1800), (1000, 1800)])]))
    assert ok.shorts == 0


def test_empty_routing() -> None:
    rp = _routing_problem()
    m = routing_metrics(rp, Routing())
    assert m.total_wirelength == 0 and m.via_count == 0 and m.shorts == 0
    assert m.unrouted == ["n1", "n2", "n3"]
