"""Routing constraints through the native engine and the reference router `maze` on IHP SG13G2:
per-net wire width (wide supply nets), per-net layer ranges and mirror-symmetric nets about the
placement's symmetry axis. Every case runs create, place, route, KLayout DRC (default and maximal
decks) and LVS (KLayout 0.30.12, density off); the geometry is checked numerically as well.

The constraints are the generic ones of `aicdo.ir.cellspec.Constraints` (`net_constraints`,
`symmetric_nets`, `self_symmetric_nets`, `symmetry_pairs`): any router plugin can honour them,
`maze` is the reference implementation.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.native import NativeBackend
from aicdo.ir.cellspec import Constraints, NetConstraint, SymmetricNets, SymmetryPair
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import CreateFromNetlistRequest, PlaceRequest, RouteRequest

from .test_native_devices import PDK_ROOT, ctx, drc_counts, lvs_match

pytestmark = [
    pytest.mark.requires_klayout,
    pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed"),
    pytest.mark.skipif(
        not (PDK_ROOT / "libs.tech/klayout/python/sg13g2_pycell_lib").is_dir(),
        reason="IHP PDK (with the KLayout PCells) not available",
    ),
]

OTA5 = Path(__file__).parent.parent / "fixtures" / "xschem" / "ota5t.spice"

#: Fully symmetric diff-pair OTA: matched pairs M1/M2 (input pair), M3/M4 (loads), M5a/M5b (tail
#: halves). Nets outp/outn mirror each other; tail, vb, vbn, vdd and vss are self-symmetric.
SYM_OTA = """.subckt sym_ota inp inn outp outn vb vbn vdd vss
M1 outp inp tail vss sg13_lv_nmos w=2u l=0.5u ng=1 m=1
M2 outn inn tail vss sg13_lv_nmos w=2u l=0.5u ng=1 m=1
M3 outp vb vdd vdd sg13_lv_pmos w=3u l=0.5u ng=1 m=1
M4 outn vb vdd vdd sg13_lv_pmos w=3u l=0.5u ng=1 m=1
M5A tail vbn vss vss sg13_lv_nmos w=2u l=1u ng=1 m=1
M5B tail vbn vss vss sg13_lv_nmos w=2u l=1u ng=1 m=1
.ends sym_ota
"""
SYM_PAIRS = [("M1", "M2"), ("M3", "M4"), ("M5A", "M5B")]
SYM_NETS = Constraints(
    symmetry_pairs=[SymmetryPair(a=a, b=b) for a, b in SYM_PAIRS],
    symmetric_nets=[SymmetricNets(net_a="outp", net_b="outn")],
    self_symmetric_nets=["tail", "vb", "vbn", "vdd", "vss"],
)


async def flow(
    tmp: Path,
    text: str,
    top: str,
    placer: str,
    constraints: Constraints | None = None,
    place_options: dict[str, Any] | None = None,
    route_options: dict[str, Any] | None = None,
    place_constraints: Constraints | None = None,
) -> dict[str, Any]:
    """create -> place -> route (maze) -> DRC (default, maximal) -> LVS."""
    nb = NativeBackend()
    made = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=text, name=top, top=top),
        ctx(tmp, "create"),
    )
    assert made.ok, made.messages
    ref = LayoutRef.model_validate(made.model_dump()["layout"])
    placed = await nb.handle(
        "layout.place",
        PlaceRequest(
            layout=ref,
            placer=placer,
            constraints=place_constraints or constraints,
            options=place_options or {},
        ),
        ctx(tmp, "place"),
    )
    assert placed.ok, placed.messages
    routed = await nb.handle(
        "layout.route",
        RouteRequest(
            layout=LayoutRef.model_validate(placed.model_dump()["layout"]),
            router="maze",
            constraints=constraints,
            options=route_options or {},
        ),
        ctx(tmp, "route"),
    )
    assert routed.ok, routed.messages
    out = routed.model_dump()
    gds = Path(out["layout"]["path"])
    run = Path(str(ref.run_dir))
    default = await drc_counts(gds, top, tmp, "default")
    maximal = await drc_counts(gds, top, tmp, "maximal")
    match = await lvs_match(gds, run / "netlist_lvs.sp", top, tmp)
    routing = json.loads((run / "routing.json").read_text())
    print(  # noqa: T201
        f"[{top} {placer}] wire {out['metrics'].get('wirelength_um')} um, "
        f"vias {out['metrics'].get('via_count')}, DRC default {default or 0} "
        f"maximal {maximal or 0}, LVS {match}"
    )
    return {
        "messages": out["messages"],
        "metrics": out["metrics"],
        "default": default,
        "maximal": maximal,
        "lvs": match,
        "routing": routing,
        "run": run,
    }


def wires_of(routing: dict[str, Any], net: str) -> list[dict[str, Any]]:
    return [w for w in routing["wires"] if w["net"] == net]


# ------------------------------------------------------------------ wide supply nets


@pytest.mark.parametrize(("placer", "width_um"), [("rows", 0.6), ("anneal", 0.4)])
async def test_wide_supply_nets_ota5(tmp_path: Path, placer: str, width_um: float) -> None:
    cons = Constraints(
        net_constraints=[
            NetConstraint(net="vdd", width_um=width_um),
            NetConstraint(net="vss", width_um=width_um),
        ]
    )
    r = await flow(tmp_path, OTA5.read_text(), "ota5t", placer, cons, route_options={"layers": 4})
    assert r["metrics"]["unrouted"] == 0 and r["metrics"]["shorts"] == 0, r["messages"]
    for net in ("vdd", "vss"):
        ws = wires_of(r["routing"], net)
        assert ws and all(w["width"] == round(width_um * 1000) for w in ws), net
    others = [w for w in r["routing"]["wires"] if w["net"] not in ("vdd", "vss")]
    assert others and all(w["width"] == 200 for w in others)
    assert r["default"] == {} and r["maximal"] == {} and r["lvs"] is True


async def test_very_wide_net_gets_two_cuts_per_via(tmp_path: Path) -> None:
    """A 1.5 um net is at the tech's minimum-cut width: its inter-layer vias have two cuts."""
    cons = Constraints(net_constraints=[NetConstraint(net="vss", width_um=1.5)])
    r = await flow(tmp_path, OTA5.read_text(), "ota5t", "rows", cons)
    assert r["metrics"]["unrouted"] == 0, r["messages"]
    assert any("two cuts" in m for m in r["messages"]), r["messages"]
    vias = [v for v in r["routing"]["vias"] if v["net"] == "vss" and v["via"] != "Via1"]
    assert vias
    by_pos: dict[tuple[str, int], set[int]] = {}
    for v in vias:
        by_pos.setdefault((v["via"], v["y"]), set()).add(v["x"])
    assert all(len(xs) % 2 == 0 for xs in by_pos.values())
    assert r["default"] == {} and r["maximal"] == {} and r["lvs"] is True


# ------------------------------------------------------------------ layer ranges


async def test_layer_ranges_ota5(tmp_path: Path) -> None:
    """`out` stays on Metal2..Metal3 (max_layer), `tail` on Metal3..Metal4 (min_layer); wires
    of both stay in range (a via stack may pass through Metal2 at a Metal1 pin)."""
    cons = Constraints(
        net_constraints=[
            NetConstraint(net="out", max_layer="Metal3"),
            NetConstraint(net="tail", min_layer="Metal3"),
        ]
    )
    r = await flow(tmp_path, OTA5.read_text(), "ota5t", "rows", cons)
    assert r["metrics"]["unrouted"] == 0 and r["metrics"]["shorts"] == 0, r["messages"]
    assert wires_of(r["routing"], "out")
    assert {w["layer"] for w in wires_of(r["routing"], "out")} <= {"Metal2", "Metal3"}
    tail = wires_of(r["routing"], "tail")
    assert tail
    # beyond pin-access stacks (single points), the tail's wire runs are on Metal3 / Metal4
    assert {w["layer"] for w in tail if len(w["points"]) > 1} <= {"Metal3", "Metal4"}
    assert r["default"] == {} and r["maximal"] == {} and r["lvs"] is True


async def test_impossible_layer_range_is_reported_per_net(tmp_path: Path) -> None:
    cons = Constraints(
        net_constraints=[
            NetConstraint(net="out", min_layer="Metal5"),
            NetConstraint(net="tail", max_layer="Metal2"),
            NetConstraint(net="n1", min_layer="Nonsense"),
            NetConstraint(net="nonet", width_um=1.0),
        ]
    )
    r = await flow(tmp_path, OTA5.read_text(), "ota5t", "rows", cons)
    msgs = " | ".join(r["messages"])
    assert "unrouted out: constraint not honoured: min_layer Metal5 is above the routed" in msgs
    assert "unrouted n1: constraint not honoured: min_layer 'Nonsense' is not a layer" in msgs
    assert "net 'nonet' is not in the netlist" in msgs
    assert {"out", "n1"} <= set(r["routing"]["unrouted"])


# ------------------------------------------------------------------ symmetry


def mirrored(routing: dict[str, Any], a: str, b: str, x2: int) -> bool:
    """Whether net b's wires and vias are net a's mirrored about x = x2 / 2."""

    def geom(net: str, flip: bool) -> set[tuple[Any, ...]]:
        out: set[tuple[Any, ...]] = set()
        for w in routing["wires"]:
            if w["net"] == net:
                pts = sorted(((x2 - p["x"]) if flip else p["x"], p["y"]) for p in w["points"])
                out.add(("w", w["layer"], w["width"], pts[0], pts[-1]))
        for v in routing["vias"]:
            if v["net"] == net:
                out.add(("v", v["via"], (x2 - v["x"]) if flip else v["x"], v["y"]))
        return out

    return geom(a, True) == geom(b, False) and bool(geom(a, False))


def axis_x2(run: Path) -> int:
    """Twice the axis of the placement: the pairs' boxes mirror about it."""
    from aicdo.ir.physical import Placement, PlacementProblem, placed_rect

    prob = PlacementProblem.model_validate(
        json.loads((run / "problem.json").read_text())["problem"]
    )
    pl = Placement.model_validate_json((run / "placement.json").read_text()).by_name()
    blk = {i.name: prob.blocks[i.block] for i in prob.instances}
    ra, rb = placed_rect(blk["M1"], pl["M1"]), placed_rect(blk["M2"], pl["M2"])
    return (ra.cx2 + rb.cx2) // 2


async def test_symmetric_diff_pair_ota_is_mirrored(tmp_path: Path) -> None:
    r = await flow(
        tmp_path,
        SYM_OTA,
        "sym_ota",
        "rows",
        SYM_NETS,
        place_options={"row_width_um": 1},
    )
    msgs = " | ".join(r["messages"])
    assert r["metrics"]["unrouted"] == 0 and r["metrics"]["shorts"] == 0, msgs
    assert "symmetry outp/outn: mirrored exactly" in msgs, msgs
    assert not any("not honoured" in m for m in r["messages"]), msgs
    x2 = axis_x2(r["run"])
    assert mirrored(r["routing"], "outp", "outn", x2)
    for net in ("tail", "vb", "vbn", "vdd", "vss"):
        assert mirrored(r["routing"], net, net, x2), net
    assert r["metrics"]["symmetric_pairs"] == 1 and r["metrics"]["self_symmetric_nets"] == 5
    assert r["default"] == {} and r["maximal"] == {} and r["lvs"] is True


async def test_symmetry_that_cannot_be_honoured_is_reported(tmp_path: Path) -> None:
    """The 5T OTA's n1/out are not mirror images (n1 has the diode connection): reported with
    the reason, routed independently. `inp`/`inn` have one pin each and are only labelled."""
    cons = Constraints(
        symmetry_pairs=[SymmetryPair(a="XM1", b="XM2"), SymmetryPair(a="XM3", b="XM4")],
        symmetric_nets=[SymmetricNets(net_a="n1", net_b="out")],
        self_symmetric_nets=["tail"],
    )
    r = await flow(tmp_path, OTA5.read_text(), "ota5t", "rows", cons)
    msgs = " | ".join(r["messages"])
    assert r["metrics"]["unrouted"] == 0, msgs
    assert "symmetry n1/out: not honoured, routed independently" in msgs, msgs
    assert "symmetry tail: not honoured, routed independently" in msgs, msgs
    assert r["default"] == {} and r["maximal"] == {} and r["lvs"] is True
