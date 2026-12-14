"""The reference plugins (rows, anneal, maze, pairs) on small synthetic problems."""

from __future__ import annotations

import pytest

from aicdo.ir.cellspec import Constraints, SymmetryPair
from aicdo.ir.netlist import parse_spice
from aicdo.ir.physical import (
    Block,
    InstanceDef,
    LayerRect,
    Net,
    Pin,
    PinRef,
    PlacementProblem,
    Rect,
    RoutingLayer,
    Tech,
    ViaDef,
    build_routing_problem,
)
from aicdo.plugins import PluginContext
from aicdo.plugins.metrics import placement_metrics, routing_metrics
from aicdo.plugins.reference.anneal import AnnealPlacer
from aicdo.plugins.reference.maze import MazeRouter
from aicdo.plugins.reference.pairs import PairsFinder, find_pairs
from aicdo.plugins.reference.rows import RowsPlacer


def ihp_like_tech() -> Tech:
    dirs = ["horizontal", "vertical", "horizontal", "vertical"]
    layers = [
        RoutingLayer(
            name=f"Metal{i + 1}",
            gds_layer=[8, 10, 30, 50][i],
            direction=d,
            pitch=480,
            track_pitch=480,
            width=160 if i == 0 else 200,
            spacing=180 if i == 0 else 210,
        )
        for i, d in enumerate(dirs)
    ]
    vias = [
        ViaDef(name=f"Via{i + 1}", lower=f"Metal{i + 1}", upper=f"Metal{i + 2}", gds_layer=19 + i)
        for i in range(3)
    ]
    return Tech(name="ihp-like", manufacturing_grid=5, layers=layers, vias=vias)


def device_block(name: str = "dev", w: int = 2000, h: int = 3000) -> Block:
    """A transistor-like block: S and D strips, a G pad."""
    return Block(
        name=name,
        width=w,
        height=h,
        pins=[
            Pin(
                name="S",
                shapes=[LayerRect(layer="Metal1", rect=Rect(x1=300, y1=300, x2=460, y2=2700))],
            ),
            Pin(
                name="D",
                shapes=[LayerRect(layer="Metal1", rect=Rect(x1=1500, y1=300, x2=1660, y2=2700))],
            ),
            Pin(
                name="G",
                shapes=[LayerRect(layer="Metal1", rect=Rect(x1=880, y1=2750, x2=1180, y2=3050))],
            ),
        ],
    )


def diffpair_problem(constraints: Constraints | None = None) -> PlacementProblem:
    inst = [
        InstanceDef(name=n, block="dev", params={"polarity": p})
        for n, p in (("M1", "n"), ("M2", "n"), ("M3", "p"), ("M4", "p"), ("M5", "n"))
    ]
    nets = [
        Net(name="inp", pins=[PinRef(instance="M1", pin="G")]),
        Net(name="inn", pins=[PinRef(instance="M2", pin="G")]),
        Net(name="tail", pins=[PinRef(instance="M1", pin="S"), PinRef(instance="M2", pin="S"),
                               PinRef(instance="M5", pin="D")]),
        Net(name="n1", pins=[PinRef(instance="M1", pin="D"), PinRef(instance="M3", pin="D"),
                             PinRef(instance="M3", pin="G"), PinRef(instance="M4", pin="G")]),
        Net(name="out", pins=[PinRef(instance="M2", pin="D"), PinRef(instance="M4", pin="D")]),
    ]  # fmt: skip
    cons = constraints or Constraints(
        symmetry_pairs=[SymmetryPair(a="M1", b="M2"), SymmetryPair(a="M3", b="M4")]
    )
    return PlacementProblem(
        name="dp", tech=ihp_like_tech(), blocks={"dev": device_block()}, instances=inst,
        nets=nets, constraints=cons,
    )  # fmt: skip


# ------------------------------------------------------------------ rows


def test_rows_pairs_mirrored_abutting_no_overlap() -> None:
    prob = diffpair_problem()
    res = RowsPlacer().place(prob, RowsPlacer.Options(), PluginContext())
    by = res.by_name()
    for a, b in (("M1", "M2"), ("M3", "M4")):
        assert by[a].orient == "R0" and by[b].orient == "MY"
        assert by[b].x == by[a].x + 2000 and by[a].y == by[b].y
    m = placement_metrics(prob, res)
    assert m.overlap_pairs == 0 and m.unplaced == [] and m.symmetry_error == 0
    assert res.metrics["overlap_pairs"] == 0


def test_rows_nmos_and_pmos_in_separate_rows_and_deterministic() -> None:
    prob = diffpair_problem()
    a = RowsPlacer().place(prob, RowsPlacer.Options(), PluginContext())
    b = RowsPlacer().place(prob, RowsPlacer.Options(), PluginContext())
    assert a.model_dump() == b.model_dump()
    ys = {p.name: p.y for p in a.placements}
    assert ys["M3"] == ys["M4"] and ys["M3"] != ys["M1"]


# ------------------------------------------------------------------ anneal


def test_anneal_deterministic_for_a_seed_and_legal() -> None:
    prob = diffpair_problem()
    opts = AnnealPlacer.Options(seed=7, iterations=800)
    a = AnnealPlacer().place(prob, opts, PluginContext())
    b = AnnealPlacer().place(prob, opts, PluginContext())
    assert a.model_dump() == b.model_dump()
    m = placement_metrics(prob, a)
    assert m.overlap_pairs == 0 and m.unplaced == []
    assert m.symmetry_error == 0  # pairs end up mirrored and abutting


def test_anneal_beats_a_row_in_netlist_order_on_hpwl() -> None:
    prob = diffpair_problem(Constraints())
    res = AnnealPlacer().place(prob, AnnealPlacer.Options(seed=3, iterations=2500), PluginContext())
    rows = RowsPlacer().place(prob, RowsPlacer.Options(group_by=""), PluginContext())
    assert placement_metrics(prob, res).hpwl <= placement_metrics(prob, rows).hpwl * 1.05


def test_anneal_refuses_huge_problems() -> None:
    prob = diffpair_problem()
    with pytest.raises(ValueError, match="max_instances"):
        AnnealPlacer().place(prob, AnnealPlacer.Options(max_instances=2), PluginContext())


# ------------------------------------------------------------------ maze


def routed(prob: PlacementProblem, **opts: object):  # type: ignore[no-untyped-def]
    pl = RowsPlacer().place(prob, RowsPlacer.Options(), PluginContext())
    rp = build_routing_problem(prob, pl, margin=4400)
    out = MazeRouter().route(rp, MazeRouter.Options(**opts), PluginContext())
    return rp, out


def test_maze_routes_all_nets_without_shorts() -> None:
    rp, out = routed(diffpair_problem())
    assert out.unrouted == []
    m = routing_metrics(rp, out)
    assert m.shorts == 0 and m.unrouted == []
    assert out.metrics["unrouted"] == 0
    # every pin of a multi-pin net got a Via1
    vias = {(v.net, v.x, v.y) for v in out.vias if v.via == "Via1"}
    for net in rp.nets:
        if len(net.pins) > 1:
            assert len([v for v in vias if v[0] == net.name]) >= len(net.pins)
    layers = {w.layer for w in out.wires}
    assert layers <= {"Metal2", "Metal3", "Metal4"}  # Metal1 is only used by the pins


def test_maze_wires_are_manhattan_and_vias_known() -> None:
    rp, out = routed(diffpair_problem())
    names = {v.name for v in rp.tech.vias}
    assert all(v.via in names for v in out.vias)
    for w in out.wires:
        for a, b in zip(w.points, w.points[1:], strict=False):
            assert a.x == b.x or a.y == b.y


def test_maze_reports_unreachable_pins_honestly() -> None:
    prob = diffpair_problem()
    rp, _ = routed(prob)
    # cover the G pad of M5-free net 'inp' with a foreign Metal1 obstruction: no via fits
    m1 = rp.instance("M1")
    assert m1 is not None
    g = next(p for p in m1.pins if p.name == "G").shapes[0].rect
    rp.nets.append(
        rp.nets[0].model_copy(
            update={
                "name": "dead",
                "pins": [PinRef(instance="M1", pin="G"), PinRef(instance="M2", pin="G")],
            }
        )
    )
    rp.obstructions.append(
        LayerRect(
            layer="Metal1", rect=Rect(x1=g.x1 - 100, y1=g.y1 - 100, x2=g.x2 + 100, y2=g.y2 + 100)
        )
    )
    out = MazeRouter().route(rp, MazeRouter.Options(), PluginContext())
    assert "dead" in out.unrouted
    assert not any(w.net == "dead" for w in out.wires)  # no partial geometry
    assert any("dead" in m for m in out.messages)


def test_maze_refuses_oversized_grids() -> None:
    rp, _ = routed(diffpair_problem())
    with pytest.raises(ValueError, match="too large"):
        MazeRouter().route(rp, MazeRouter.Options(max_nodes=100), PluginContext())


# ------------------------------------------------------------------ pairs

OTA = """
.subckt ota inp inn out vb vdd vss
XM1 n1 inp tail vss sg13_lv_nmos w=4u l=0.5u ng=2
XM2 out inn tail vss sg13_lv_nmos w=4u l=0.5u ng=2
XM3 n1 n1 vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2
XM4 out n1 vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2
XM5 tail vb vss vss sg13_lv_nmos w=8u l=1u ng=4
.ends ota
"""


def test_pairs_finds_diff_pair_and_mirror() -> None:
    nl = parse_spice(OTA)
    pairs, _ = find_pairs(nl)
    assert pairs == [("XM1", "XM2", "diff_pair"), ("XM3", "XM4", "mirror")]
    cons = PairsFinder().find(nl, PluginContext())
    assert [(p.a, p.b) for p in cons.symmetry_pairs] == [("XM1", "XM2"), ("XM3", "XM4")]
    assert len(cons.matching_groups) == 2


def test_pairs_ignores_different_sizes() -> None:
    nl = parse_spice(
        OTA.replace(
            "XM2 out inn tail vss sg13_lv_nmos w=4u", "XM2 out inn tail vss sg13_lv_nmos w=5u"
        )
    )
    pairs, notes = find_pairs(nl)
    assert ("XM1", "XM2", "diff_pair") not in pairs
