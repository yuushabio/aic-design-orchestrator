"""Routing constraints in the IR and in the reference router `maze`: per-net wire width, layer
range, mirror-symmetric nets (and what is reported when they cannot be honoured), tool-free on a
small synthetic problem."""

from __future__ import annotations

from typing import Any

from aicdo.ir.cellspec import Constraints, NetConstraint, SymmetricNets, SymmetryPair
from aicdo.ir.physical import (
    InstanceDef,
    Net,
    PinRef,
    Placement,
    PlacementProblem,
    Rect,
    Routing,
    RoutingProblem,
    SpacingTable,
    Tech,
    build_routing_problem,
    parse_tech_lef,
)
from aicdo.plugins import PluginContext
from aicdo.plugins.metrics import routing_metrics
from aicdo.plugins.reference.maze import MazeRouter
from aicdo.plugins.reference.rows import RowsPlacer

from .test_reference_plugins import device_block, ihp_like_tech


def table_tech() -> Tech:
    """The synthetic tech with IHP's Metal2..Metal4 width-dependent spacing."""
    tech = ihp_like_tech()
    table = SpacingTable(
        run_lengths=[0, 1000, 10000],
        rows=[(0, [210, 210, 210]), (390, [210, 240, 240]), (10000, [210, 240, 600])],
    )
    tech.layers = [
        lay.model_copy(update={"spacing_table": table, "max_width": 30000, "min_cut_width": 1400})
        if k > 0
        else lay
        for k, lay in enumerate(tech.layers)
    ]
    return tech


def sym_problem(cons: Constraints | None = None) -> PlacementProblem:
    """M1/M2 and M3/M4 are mirrored pairs; outp/outn mirror each other, tail and vb are
    self-symmetric (M5A/M5B are the mirrored halves of the tail device)."""
    names = [("M1", "n"), ("M2", "n"), ("M3", "p"), ("M4", "p"), ("M5A", "n"), ("M5B", "n")]
    inst = [InstanceDef(name=n, block="dev", params={"polarity": p}) for n, p in names]
    nets = [
        Net(name="outp", pins=[PinRef(instance="M1", pin="D"), PinRef(instance="M3", pin="D")]),
        Net(name="outn", pins=[PinRef(instance="M2", pin="D"), PinRef(instance="M4", pin="D")]),
        Net(name="tail", pins=[PinRef(instance="M1", pin="S"), PinRef(instance="M2", pin="S"),
                               PinRef(instance="M5A", pin="D"), PinRef(instance="M5B", pin="D")]),
        Net(name="vb", pins=[PinRef(instance="M3", pin="G"), PinRef(instance="M4", pin="G")]),
    ]  # fmt: skip
    pairs = [SymmetryPair(a="M1", b="M2"), SymmetryPair(a="M3", b="M4"),
             SymmetryPair(a="M5A", b="M5B")]  # fmt: skip
    cons = cons or Constraints(
        symmetry_pairs=pairs,
        symmetric_nets=[SymmetricNets(net_a="outp", net_b="outn")],
        self_symmetric_nets=["tail", "vb"],
    )
    return PlacementProblem(
        name="sym", tech=table_tech(), blocks={"dev": device_block()}, instances=inst,
        nets=nets, constraints=cons,
    )  # fmt: skip


def place_rows(prob: PlacementProblem) -> Placement:
    return RowsPlacer().place(prob, RowsPlacer.Options(row_width_um=1.0), PluginContext())


def route(
    prob: PlacementProblem, cons: Constraints | None = None, **opts: object
) -> tuple[RoutingProblem, Routing]:
    rp = build_routing_problem(prob, place_rows(prob), margin=4400, constraints=cons)
    return rp, MazeRouter().route(rp, MazeRouter.Options(**opts), PluginContext())


def gap(a: Rect, b: Rect) -> float:
    dx = max(b.x1 - a.x2, a.x1 - b.x2, 0)
    dy = max(b.y1 - a.y2, a.y1 - b.y2, 0)
    return float((dx * dx + dy * dy) ** 0.5)


def wire_rect(w: Any) -> Rect:
    h = w.width // 2
    xs = [p.x for p in w.points]
    ys = [p.y for p in w.points]
    return Rect(x1=min(xs) - h, y1=min(ys) - h, x2=max(xs) + w.width - h, y2=max(ys) + w.width - h)


# ------------------------------------------------------------------ IR


def test_lef_spacing_table_gives_wide_metal_spacing() -> None:
    lef = parse_tech_lef(
        "UNITS\n DATABASE MICRONS 1000 ;\nEND UNITS\n"
        "LAYER Metal2\n TYPE ROUTING ;\n DIRECTION VERTICAL ;\n PITCH 0.48 0.42 ;\n WIDTH 0.20 ;\n"
        " MAXWIDTH 30 ;\n SPACINGTABLE\n PARALLELRUNLENGTH 0.00 1.00 10.00\n"
        " WIDTH 0.00 0.21 0.21 0.21\n WIDTH 0.39 0.21 0.24 0.24\n WIDTH 10.0 0.21 0.24 0.60 ;\n"
        " MINIMUMCUT 2 WIDTH 1.4 ;\n AREA 0.144 ;\nEND Metal2\n"
    )
    from aicdo.ir.physical import tech_from_lef

    tech = tech_from_lef("t", lef, {"Metal2": (10, 0)})
    lay = tech.layers[0]
    assert (lay.spacing, lay.max_width, lay.min_cut_width) == (210, 30000, 1400)
    assert lay.spacing_for(200) == 210 and lay.spacing_for(390) == 240
    assert lay.spacing_for(600, run=500) == 210 and lay.spacing_for(600, run=1000) == 240
    assert lay.spacing_for(10000) == 600


def test_routing_problem_carries_constraints_axis_and_notes() -> None:
    prob = sym_problem()
    cons = prob.constraints.model_copy(
        update={
            "net_constraints": [
                NetConstraint(net="outp", width_um=0.435, min_layer="Metal3"),
                NetConstraint(net="ghost", width_um=1.0),
            ],
            "symmetric_nets": [
                SymmetricNets(net_a="outp", net_b="outn"),
                SymmetricNets(net_a="tail", net_b="nope"),
            ],
        }
    )
    rp = build_routing_problem(prob, place_rows(prob), constraints=cons)
    by = {n.name: n for n in rp.nets}
    assert by["outp"].width == 440 and by["outp"].min_layer == "Metal3"  # on the 2 x grid
    assert by["outp"].symmetric_with == "outn" and by["outn"].symmetric_with == "outp"
    assert by["vb"].self_symmetric and not by["tail"].symmetric_with
    notes = " | ".join(rp.notes)
    assert "net 'ghost' is not in the netlist" in notes and "net 'nope'" in notes
    assert "width 0.435 um rounded up to 0.44 um" in notes
    pl = place_rows(prob).by_name()
    assert rp.symmetry_axis is not None and rp.symmetry_axis.orientation == "vertical"
    assert rp.symmetry_axis.position == pl["M1"].x + 2000  # the pair abuts on the axis
    assert rp.symmetry_axis.mirror(pl["M1"].x + 100, 5) == (pl["M1"].x + 3900, 5)


def test_unmirrored_pair_gives_no_axis_and_a_note() -> None:
    prob = sym_problem()
    pl = place_rows(prob)
    for p in pl.placements:
        p.orient = "R0"
    rp = build_routing_problem(prob, pl)
    assert rp.symmetry_axis is None
    assert any("not placed mirrored" in n for n in rp.notes)


# ------------------------------------------------------------------ widths


def test_wide_net_is_drawn_wide_with_wide_metal_spacing() -> None:
    prob = sym_problem(Constraints())
    cons = Constraints(net_constraints=[NetConstraint(net="tail", width_um=0.5)])
    rp, out = route(prob, cons)
    assert out.unrouted == []
    wide = [w for w in out.wires if w.net == "tail"]
    assert wide and all(w.width == 500 for w in wide)
    assert all(w.width == 200 for w in out.wires if w.net != "tail")
    assert routing_metrics(rp, out).shorts == 0
    lay = {lay.name: lay for lay in rp.tech.layers}
    for a in wide:
        for b in out.wires:
            if b.net != "tail" and a.layer == b.layer:
                assert gap(wire_rect(a), wire_rect(b)) >= lay[a.layer].spacing_for(500), (a, b)
    # no cut pair of one net closer than the cut pitch (410) unless it is the same place
    for net in {v.net for v in out.vias}:
        cuts = [(v.via, v.x, v.y) for v in out.vias if v.net == net]
        for i, (n1, x1, y1) in enumerate(cuts):
            for n2, x2, y2 in cuts[i + 1 :]:
                if n1 == n2:
                    assert (x1 - x2) ** 2 + (y1 - y2) ** 2 >= 410**2 or (x1, y1) == (x2, y2)


def test_width_beyond_the_layer_maximum_is_reported_not_routed() -> None:
    cons = Constraints(net_constraints=[NetConstraint(net="tail", width_um=40.0)])
    _, out = route(sym_problem(Constraints()), cons)
    assert "tail" in out.unrouted
    assert any("unrouted tail: constraint not honoured: width" in m for m in out.messages)
    assert not any(w.net == "tail" for w in out.wires)


def test_min_cut_width_gives_two_cuts_per_via() -> None:
    cons = Constraints(net_constraints=[NetConstraint(net="vb", width_um=1.4)])
    _, out = route(sym_problem(Constraints()), cons)
    assert "vb" not in out.unrouted
    assert any("needs two cuts per via" in m for m in out.messages)
    upper = [v for v in out.vias if v.net == "vb" and v.via != "Via1"]
    assert upper and len(upper) % 2 == 0


# ------------------------------------------------------------------ layer ranges


def test_layer_range_keeps_wires_inside() -> None:
    cons = Constraints(
        net_constraints=[
            NetConstraint(net="outp", max_layer="Metal3"),
            NetConstraint(net="tail", min_layer="Metal3"),
        ]
    )
    rp, out = route(sym_problem(Constraints()), cons)
    assert out.unrouted == []
    assert {w.layer for w in out.wires if w.net == "outp"} <= {"Metal2", "Metal3"}
    # a Metal1 pin is reached by a via stack through Metal2 (single point); runs are Metal3+
    assert {w.layer for w in out.wires if w.net == "tail" and len(w.points) > 1} <= {
        "Metal3",
        "Metal4",
    }
    assert routing_metrics(rp, out).shorts == 0


def test_unhonourable_layer_range_is_reported_per_net() -> None:
    cons = Constraints(
        net_constraints=[
            NetConstraint(net="outp", min_layer="Metal9"),
            NetConstraint(net="outn", min_layer="Nope"),
            NetConstraint(net="tail", max_layer="Metal1"),
            NetConstraint(net="vb", min_layer="Metal4", max_layer="Metal3"),
        ]
    )
    _, out = route(sym_problem(Constraints()), cons)
    msg = " | ".join(out.messages)
    assert set(out.unrouted) == {"outp", "outn", "tail", "vb"}
    assert "unrouted outp: constraint not honoured: min_layer 'Metal9' is not a layer" in msg
    assert "unrouted outn: constraint not honoured: min_layer 'Nope' is not a layer" in msg
    assert "unrouted tail: constraint not honoured: max_layer Metal1 is below" in msg
    assert "unrouted vb: constraint not honoured: layer range Metal4..Metal3 is empty" in msg


def test_min_layer_above_the_routed_layers_is_reported() -> None:
    cons = Constraints(net_constraints=[NetConstraint(net="vb", min_layer="Metal4")])
    _, out = route(sym_problem(Constraints()), cons, layers=2)
    assert "vb" in out.unrouted
    assert any(
        "min_layer Metal4 is above the routed layers (Metal2..Metal3" in m for m in out.messages
    )


# ------------------------------------------------------------------ symmetry


def geometry(out: Routing, net: str, x2: int | None) -> set[tuple[Any, ...]]:
    res: set[tuple[Any, ...]] = set()
    for w in out.wires:
        if w.net == net:
            pts = sorted(((x2 - p.x) if x2 is not None else p.x, p.y) for p in w.points)
            res.add(("w", w.layer, w.width, pts[0], pts[-1]))
    for v in out.vias:
        if v.net == net:
            res.add(("v", v.via, (x2 - v.x) if x2 is not None else v.x, v.y))
    return res


def test_symmetric_pair_and_self_symmetric_nets_are_exact_mirrors() -> None:
    prob = sym_problem()
    rp, out = route(prob)
    assert rp.symmetry_axis is not None
    x2 = round(2 * rp.symmetry_axis.position)
    msg = " | ".join(out.messages)
    assert out.unrouted == [] and "not honoured" not in msg, msg
    assert routing_metrics(rp, out).shorts == 0
    assert geometry(out, "outp", x2) == geometry(out, "outn", None) != set()
    for net in ("tail", "vb"):
        assert geometry(out, net, x2) == geometry(out, net, None) != set(), net
    assert "symmetry outp/outn: mirrored exactly" in msg and "symmetry vb: self-symmetric" in msg
    assert out.metrics["symmetric_pairs"] == 1 and out.metrics["self_symmetric_nets"] == 2


def test_symmetry_off_reports_and_routes_independently() -> None:
    _, out = route(sym_problem(), symmetry=False)
    msg = " | ".join(out.messages)
    assert out.unrouted == []
    assert "symmetry outp/outn: not honoured, routed independently: options.symmetry is off" in msg
    assert "symmetry vb: not honoured, routed independently: options.symmetry is off" in msg


def test_symmetry_without_axis_is_reported() -> None:
    prob = sym_problem(
        Constraints(
            symmetric_nets=[SymmetricNets(net_a="outp", net_b="outn")],
            self_symmetric_nets=["vb"],
        )
    )  # no symmetry pairs: the placement has no axis
    _, out = route(prob)
    msg = " | ".join(out.messages)
    assert out.unrouted == []
    assert "symmetry outp/outn: not honoured, routed independently: the problem has no" in msg


def test_pair_whose_pins_do_not_mirror_is_reported() -> None:
    prob = sym_problem()
    prob.nets[1].pins = [PinRef(instance="M2", pin="D")]  # outn has one pin, outp has two
    _, out = route(prob)
    msg = " | ".join(out.messages)
    assert "symmetry outp: not honoured, routed independently: partner net outn is not a net" in msg
    assert out.unrouted == []


def test_self_symmetric_net_with_unmirrored_pin_is_reported() -> None:
    prob = sym_problem()
    prob.nets[2].pins.append(PinRef(instance="M3", pin="S"))  # M4.S is not on the net
    _, out = route(prob)
    msg = " | ".join(out.messages)
    assert "symmetry tail: not honoured, routed independently: pin" in msg
    assert out.unrouted == []
