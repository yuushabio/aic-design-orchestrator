"""analace-kernel `route_symmetry`: the placer's published symmetry as ATLAS router options."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.analace_kernel import AnalaceKernelBackend, symroute
from aicdo.backends.analace_kernel import algorithms as algos
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.physical import PlacedInstance, Placement, PlacementSource, PlacementSymmetry
from aicdo.ops.catalogue import RouteRequest
from tests.unit.test_analace_kernel import Fx


@pytest.fixture
async def fx(tmp_path: Path) -> AsyncIterator[Fx]:
    be = AnalaceKernelBackend()
    yield Fx(tmp_path, be, {})
    await be.aclose()


def placement(sym: PlacementSymmetry | None) -> Placement:
    """Two devices whose lower-left is (1 um, 0): the design's origin moves by 1 um."""
    return Placement(
        placements=[
            PlacedInstance(name="XM1", x=1000, y=0, orient="MX"),
            PlacedInstance(name="XM2", x=4000, y=0, orient="R270"),
        ],
        source=PlacementSource(
            backend="native", pdk="ihp-sg13g2", cell="ota", dbu_per_um=1000,
            devices={"XM1": "XM1", "XM2": "XM2"}, sizes={"XM1": (2000, 3000), "XM2": (2000, 3000)},
        ),
        symmetry=sym,
    )  # fmt: skip


def symmetric(**kw: Any) -> Placement:
    base: dict[str, Any] = {
        "axis_um": 3.5, "device_pairs": [("XM1", "XM2")], "net_pairs": [("a", "b")],
    }  # fmt: skip
    return placement(PlacementSymmetry(**{**base, **kw}))


async def route_with(
    fx: Fx, pl: Placement, options: dict[str, Any] | None = None, **settings: Any
) -> Any:
    plc = fx.tmp / "sym.json"
    plc.write_text(json.dumps(pl.model_dump(mode="json")))
    return await fx.be.handle(
        "layout.route",
        RouteRequest(
            layout=LayoutRef(kind="native", run_dir=str(fx.tmp)), netlist_path=str(fx.netlist),
            placement_path=str(plc), name="ota", top="ota", options=options or {},
        ),
        fx.ctx("r", **settings),
    )  # fmt: skip


def record(res: Any) -> dict[str, Any]:
    path = next(a.path for a in res.artifacts if a.path.endswith("route_stats.json"))
    return json.loads(Path(path).read_text())  # type: ignore[no-any-return]


async def test_none_sends_no_symmetry_and_keeps_the_stats(fx: Fx) -> None:
    res = await route_with(fx, symmetric())
    assert res.ok, res.messages
    (call,) = fx.calls("route")
    assert "options" not in call
    m = res.model_dump()["metrics"]
    assert m["route_stat_nets"] == 3 and m["route_stat_detail_vias"] == 4
    assert record(res)["stats"]["nets"] == 3


async def test_placer_maps_cells_nets_and_axis_into_the_design_frame(fx: Fx) -> None:
    res = await route_with(fx, symmetric(), {"route_symmetry": "placer"})
    assert res.ok, res.messages
    (call,) = fx.calls("route")
    opts = call["options"]
    assert opts["symmetric_cells"] == [["XM1", "XM2"]]
    assert opts["symmetric_nets"] == [["a", "b"]]
    assert opts["symmetry_axis"] == pytest.approx(2.5)  # 3.5 um minus the 1 um the design moved
    m = res.model_dump()["metrics"]
    assert m["route_symmetry_cell_pairs"] == 1 and m["route_symmetry_net_pairs"] == 1
    rec = record(res)
    assert rec["route_symmetry"] == "placer" and rec["passed"]["symmetry_axis"] == 2.5
    (apply,) = fx.calls("placement.apply")
    xs = {i["name"]: i["x"] for i in apply["placement"]["instances"]}
    assert min(xs.values()) == 0  # the design starts at the placement's lower-left (the offset)


async def test_backend_setting_default_and_bad_value(fx: Fx) -> None:
    res = await route_with(fx, symmetric(), None, route_symmetry="placer")
    assert res.ok and "symmetric_cells" in fx.calls("route")[0]["options"]
    bad = await route_with(fx, symmetric(), {"route_symmetry": "both"})
    assert not bad.ok and "route_symmetry='both' is not one of none, placer" in bad.messages[0]


async def test_a_placement_without_symmetry_warns(fx: Fx) -> None:
    res = await route_with(fx, placement(None), {"route_symmetry": "placer"})
    assert res.ok
    assert any(
        "route_symmetry=placer: the placement published no symmetry; routed without" in m
        for m in res.messages
    )
    assert "options" not in fx.calls("route")[0]


async def test_explicit_router_options_win(fx: Fx) -> None:
    res = await route_with(
        fx, symmetric(),
        {"route_symmetry": "placer", "router.symmetry_axis": 9.0,
         "router.symmetric_nets": "c,d; e,f"},
    )  # fmt: skip
    assert res.ok, res.messages
    opts = fx.calls("route")[0]["options"]
    assert opts["symmetry_axis"] == 9.0 and opts["symmetric_nets"] == [["c", "d"], ["e", "f"]]
    assert opts["symmetric_cells"] == [["XM1", "XM2"]]
    text = "\n".join(res.messages)
    assert "explicit router option symmetry_axis wins" in text
    assert "explicit router option symmetric_nets wins" in text


async def test_an_engine_without_the_options_routes_without(fx: Fx) -> None:
    res = await route_with(fx, symmetric(), {"route_symmetry": "placer", "router": "RMST_ROUTER"})
    assert res.ok
    assert any("does not declare the router option(s)" in m for m in res.messages)
    assert "options" not in fx.calls("route")[0]


def test_plan_drops_what_atlas_rejects() -> None:
    sym = PlacementSymmetry(
        axis_um=5.0,
        device_pairs=[("M1", "M2"), ("M3", "M3"), ("M4", "M2"), ("M5", "GONE")],
        self_devices=["M6"],
        net_pairs=[("a", "b"), ("b", "c"), ("d", "d"), ("vdd", "x"), ("vss", "y"), ("n1", "n2")],
    )
    cells = {"M1": "XM1", "M2": "XM2", "M3": "XM3", "M4": "XM4", "M5": "XM5", "M6": "XM6"}
    plan = symroute.plan(sym, cells.get, offset_um=2.0, supply=["n2"])
    assert plan.axis == 3.0
    assert plan.cells == [["XM1", "XM2"], ["XM3", "XM3"], ["XM6", "XM6"]]
    assert plan.nets == [["a", "b"]]
    text = "\n".join(plan.messages)
    assert "M4/M2 (cell already paired)" in text and "M5/GONE (no cell)" in text
    for part in (
        "b/c (net already paired)", "d/d (a net with itself)", "vdd/x (supply net)",
        "vss/y (supply net)", "n1/n2 (supply net)",
    ):  # fmt: skip
        assert part in text


def test_a_horizontal_axis_is_refused() -> None:
    plan = symroute.plan(
        PlacementSymmetry(axis_orientation="horizontal", axis_um=1.0, device_pairs=[("a", "b")]),
        lambda n: n,
    )
    assert plan.options() == {} and "vertical axis only" in plan.messages[0]


def test_pairs_options_take_lists_and_text() -> None:
    prop = {"type": "array", "items": {"type": "string"}, "x-aicl-kind": "pairs"}
    assert algos._coerce("k", [["a", "b"], ("c", "c")], prop) == [["a", "b"], ["c", "c"]]
    assert algos._coerce("k", "a,b; c,c", prop) == [["a", "b"], ["c", "c"]]
    assert algos._coerce("k", '[["a","b"]]', prop) == [["a", "b"]]
    with pytest.raises(algos.AlgorithmOptionError):
        algos._coerce("k", [["a"]], prop)


def test_canvas_names_are_kernel_safe_and_unique() -> None:
    from aicdo.backends.analace_kernel import canvas_part

    assert canvas_part("ota5t") == "ota5t"
    a, b = canvas_part("my-ota.v1"), canvas_part("my_ota_v1")
    assert a.startswith("my_ota_v1_") and a != b
    assert canvas_part("a-b") != canvas_part("a.b")
    assert all(c.isalnum() or c == "_" for c in a)


async def test_handoff_canvas_of_a_dashed_design_name(fx: Fx) -> None:
    plc = fx.tmp / "p.json"
    plc.write_text(json.dumps(placement(None).model_dump(mode="json")))
    res = await fx.be.handle(
        "layout.route",
        RouteRequest(
            layout=LayoutRef(kind="native", run_dir=str(fx.tmp)), netlist_path=str(fx.netlist),
            placement_path=str(plc), name="my-ota.v1", top="ota",
        ),
        fx.ctx("r"),
    )  # fmt: skip
    assert res.ok, res.messages
    canvas = res.model_dump()["layout"]["canvas"]
    assert canvas.startswith("aicdo_my_ota_v1_") and canvas.endswith("_ho")
    assert canvas.replace("_", "").isalnum()


# ---- the placer's report and its published symmetry survive into a route in another process

PUBLISHED = {
    "cell_name": "ota", "axis": {"orientation": "vertical", "position": 3.5},
    "device_pairs": [{"left": "XM1", "right": "XM2"}], "self_devices": [],
    "net_pairs": [["a", "b"]], "self_nets": [], "sub_levels": {}, "groups": [],
}  # fmt: skip


async def place_it(fx: Fx) -> Any:
    from aicdo.ops.catalogue import PlaceRequest

    ref = await fx.create()
    res = await fx.be.handle(
        "layout.place", PlaceRequest(layout=ref, netlist_path=str(fx.netlist)), fx.ctx("place")
    )
    assert res.ok, res.messages
    return res


async def test_place_saves_the_reply_without_cell_geometry(fx: Fx) -> None:
    res = await place_it(fx)
    art = next(a for a in res.artifacts if a.metadata.get("what") == "place_reply")
    rep = json.loads(Path(art.path).read_text())
    assert rep["placer"] == "RCA_PLACER" and rep["cells"] == {"count": 2}
    assert "symmetry" not in rep  # the fake placer published none here


async def test_published_symmetry_is_written_and_routed_in_a_new_process(tmp_path: Path) -> None:
    be1, be2 = AnalaceKernelBackend(), AnalaceKernelBackend()
    try:
        placer = Fx(tmp_path, be1, {"FAKE_SYMMETRY": json.dumps(PUBLISHED)})
        res = await place_it(placer)
        plc = next(a.path for a in res.artifacts if a.kind == "placement")
        sym = Placement.model_validate_json(Path(plc).read_text()).symmetry
        assert sym is not None and sym.axis_um == 3.5
        assert sym.device_pairs == [("XM1", "XM2")] and sym.net_pairs == [("a", "b")]
        rep_path = next(a.path for a in res.artifacts if a.metadata.get("what") == "place_reply")
        rep = json.loads(Path(rep_path).read_text())
        assert rep["symmetry"]["axis"]["position"] == 3.5  # kept as the worker sent it
        # a second worker process (the route stage's) gets the design from placement.json alone
        (tmp_path / "r").mkdir()
        router = Fx(tmp_path / "r", be2, {})
        out = await be2.handle(
            "layout.route",
            RouteRequest(
                layout=LayoutRef(kind="native", run_dir=str(router.tmp)),
                netlist_path=str(router.netlist), placement_path=plc, name="ota", top="ota",
                options={"route_symmetry": "placer"},
            ),
            router.ctx("r"),
        )  # fmt: skip
        assert out.ok, out.messages
        (call,) = router.calls("route")
        assert call["options"]["symmetric_cells"] == [["XM1", "XM2"]]
        assert call["options"]["symmetric_nets"] == [["a", "b"]]
        assert any("passed 1 cell pair(s)" in m for m in out.messages)
    finally:
        await be1.aclose()
        await be2.aclose()


def test_symmetry_from_reply_shapes() -> None:
    from aicdo.backends.analace_kernel import placement as lp

    assert lp.symmetry_from_reply(None) is None and lp.symmetry_from_reply({"axis": 3}) is None
    s = lp.symmetry_from_reply(
        {"device_pairs": [["a", "b"]], "self_devices": ["c"], "sub_levels": {"x": {}}}
    )
    assert s is not None and s.axis_um is None and s.device_pairs == [("a", "b")] and s.notes
    boxes = {"cells": [{"name": "a", "x": 1, "y": 2, "w": 3, "h": 4}], "n": [1, 2]}
    assert lp.slim_reply(boxes) == {"cells": {"count": 1}, "n": [1, 2]}


def test_slim_reply_keeps_unmatched() -> None:
    from aicdo.backends.analace_kernel import placement as lp

    reply = {
        "abstract_units": {"cells": 3, "units": 1, "unmatched": {"abs_inv": "no matching device"}},
        "cells": [{"name": "a", "x": 1, "y": 2, "w": 3, "h": 4}],
    }
    got = lp.slim_reply(reply)
    assert got["abstract_units"]["unmatched"] == {"abs_inv": "no matching device"}
    assert got["cells"] == {"count": 1}


def test_worker_trace_is_opt_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aicdo.backends.analace_kernel import worker as wk

    monkeypatch.delenv("AICDO_ANALACE_TRACE", raising=False)
    wk._trace({"op": "route", "args": {"name": "c"}})          # off: nothing written anywhere
    path = tmp_path / "t.jsonl"
    monkeypatch.setenv("AICDO_ANALACE_TRACE", str(path))
    wk._trace({"id": 3, "op": "route", "args": {"name": "c"}})
    assert path.read_text() == '{"op": "route", "args": {"name": "c"}}\n'
