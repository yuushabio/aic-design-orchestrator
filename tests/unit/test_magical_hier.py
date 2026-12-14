"""magical.ideaplace_hier: grouping, sub-problems, the fixed top rule, flattening, the plugin."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.magical import hier
from aicdo.backends.magical import plugins as mp
from aicdo.ir.cellspec import Constraints, SymmetryPair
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
    PlacementSymmetry,
    Rect,
)
from aicdo.plugins.base import PluginContext

G = {"A1": "g1", "A2": "g1", "A3": "g1", "A4": "g1", "B1": "g2", "B2": "g2", "C1": "g3", "C2": "g3"}
NAMES = [*G, "L1", "L2", "L3", "L4"]


def _pin() -> Pin:
    return Pin(name="P", shapes=[LayerRect(layer="M1", rect=Rect(x1=100, y1=0, x2=300, y2=100))])


def _net(name: str, *refs: str) -> Net:
    return Net(name=name, pins=[PinRef(instance=r, pin="P") for r in refs])


def _cons(pairs: list[tuple[str, str]], selfs: list[str]) -> Constraints:
    return Constraints(
        symmetry_pairs=[SymmetryPair(a=a, b=b) for a, b in pairs], self_symmetric=selfs
    )


PAIRS = [("A1", "B1"), ("A2", "B2"), ("A3", "A4"), ("L1", "L2"), ("L3", "C2")]
SELFS = ["C1", "L4"]


def _problem(pairs: list[tuple[str, str]] | None = None) -> PlacementProblem:
    from aicdo.backends.magical import plugins as p

    return PlacementProblem(
        name="t",
        tech=p.mock_tech(),
        blocks={"b": Block(name="b", width=1000, height=500, pins=[_pin()])},
        instances=[InstanceDef(name=n, block="b") for n in NAMES],
        nets=[
            _net("n1", "A1", "B1"),
            _net("n2", "A1", "A2"),
            _net("n3", "L1", "A3"),
            _net("n4", "C1"),
            _net("n5", "C1", "C2"),
        ],
        constraints=_cons(PAIRS if pairs is None else pairs, SELFS),
    )


def test_check_groups_members_and_errors() -> None:
    prob = _problem()
    assert hier.check_groups(prob, G)["g1"] == ["A1", "A2", "A3", "A4"]
    with pytest.raises(hier.HierError, match="unknown instance"):
        hier.check_groups(prob, {**G, "ZZ": "g1"})
    with pytest.raises(hier.HierError, match="also instance names"):
        hier.check_groups(prob, {**G, "A1": "L1"})
    big = _problem()
    big.instances = [InstanceDef(name=f"I{k}", block="b") for k in range(101)]
    with pytest.raises(hier.HierError, match="101 cells"):
        hier.check_groups(big, {i.name: "g" for i in big.instances})


def test_top_rule_pairs_dropped_and_self() -> None:
    rule = hier.top_rule(_problem().constraints, G)
    assert rule.block_pairs == [("g1", "g2")]  # left = group of the first pair's a
    assert rule.cross_counts == {("g1", "g2"): 2}
    assert rule.leaf_pairs == [("L1", "L2")]
    assert rule.dropped == [("L3", "C2")]  # leaf <-> group member
    assert rule.group_pairs == {"g1": 1}
    assert rule.top_self == ["L4", "g3"]  # leaf self + the unpaired group with a self device


def test_top_rule_group_in_block_pair_is_not_top_self() -> None:
    cons = _cons([("A1", "B1")], ["B2"])
    assert hier.top_rule(cons, G).top_self == []


def test_top_rule_fails_on_two_partners() -> None:
    cons = _cons([("A1", "B1"), ("A2", "C1")], [])
    with pytest.raises(hier.HierError, match="more than one group"):
        hier.top_rule(cons, G)


def test_sub_problem_nets_and_constraints() -> None:
    prob = _problem()
    sub = hier.sub_problem(prob, "g1", ["A1", "A2", "A3", "A4"])
    assert [i.name for i in sub.instances] == ["A1", "A2", "A3", "A4"]
    got = {n.name: [r.instance for r in n.pins] for n in sub.nets}
    assert got == {"n1": ["A1"], "n2": ["A1", "A2"], "n3": ["A3"]}  # one-pin nets kept
    assert [(p.a, p.b) for p in sub.constraints.symmetry_pairs] == [("A3", "A4")]
    assert sub.constraints.self_symmetric == []
    g3 = hier.sub_problem(prob, "g3", ["C1", "C2"])
    assert g3.constraints.self_symmetric == ["C1"] and not g3.constraints.symmetry_pairs


def _subs(prob: PlacementProblem, members: dict[str, list[str]]) -> dict[str, Any]:
    out = {}
    for g, ms in members.items():
        sub = hier.sub_problem(prob, g, ms)
        # members in a row, 1000 wide, from (50, 20): bbox origin is not (0, 0) on purpose
        out[g] = (
            sub,
            {m: PlacedInstance(name=m, x=50 + 1000 * k, y=20) for k, m in enumerate(ms)},
        )
    return out


def test_top_problem_blocks_pins_nets() -> None:
    prob = _problem()
    members = hier.check_groups(prob, G)
    rule = hier.top_rule(prob.constraints, G)
    top = hier.top_problem(prob, G, members, _subs(prob, members), rule)
    assert [i.name for i in top.instances] == ["g1", "g2", "g3", "L1", "L2", "L3", "L4"]
    blk = top.blocks["hier_g1"]
    assert (blk.width, blk.height) == (4000, 500)  # bbox of the placed members
    pins = {p.name: p.shapes[0].rect for p in blk.pins}
    assert set(pins) == {"A1/P", "A3/P"}  # only pins on nets that leave the group
    assert pins["A3/P"] == Rect(x1=2100, y1=0, x2=2300, y2=100)  # member x 2050 - bbox x 50 + 100
    got = {n.name: {(r.instance, r.pin) for r in n.pins} for n in top.nets}
    assert set(got) == {"n1", "n3"}  # n2 (inside g1), n4/n5 (inside g3) are sub-problem nets
    assert got["n1"] == {("g1", "A1/P"), ("g2", "B1/P")}
    assert got["n3"] == {("L1", "P"), ("g1", "A3/P")}
    assert [(p.a, p.b) for p in top.constraints.symmetry_pairs] == [("g1", "g2"), ("L1", "L2")]
    assert top.constraints.self_symmetric == ["L4", "g3"]


def test_flatten_mirror_math() -> None:
    prob = _problem()
    members = {"g1": ["A1", "A2"], "g2": ["B1", "B2"]}
    subs = _subs(prob, members)
    sub1, p1 = subs["g1"]
    p1["A2"] = PlacedInstance(name="A2", x=1050, y=20, orient="MY")
    top = {
        "g1": PlacedInstance(name="g1", x=0, y=0),
        "g2": PlacedInstance(name="g2", x=5000, y=300, orient="MY"),
    }
    leaf = [PlacedInstance(name="L1", x=9000, y=0)]
    frames = hier.block_frames(members, subs, hier.TopRule())
    flat = {p.name: p for p in hier.flatten(members, subs, top, leaf, frames)}
    assert (flat["A1"].x, flat["A1"].y, flat["A1"].orient) == (0, 0, "R0")
    assert (flat["A2"].x, flat["A2"].orient) == (1000, "MY")
    # g2 is 2000 wide and mirrored: B1 (local x 0) -> 2000 - 0 - 1000 = 1000, R0 -> MY
    assert (flat["B1"].x, flat["B1"].y, flat["B1"].orient) == (6000, 300, "MY")
    assert (flat["B2"].x, flat["B2"].orient) == (5000, "MY")
    assert flat["L1"].x == 9000


def test_flatten_rejects_odd_orientations() -> None:
    prob = _problem()
    members = {"g1": ["A1", "A2"]}
    subs = _subs(prob, members)
    top = {"g1": PlacedInstance(name="g1", x=0, y=0, orient="R90")}
    with pytest.raises(hier.HierError, match="came back as R90"):
        hier.flatten(members, subs, top, [], hier.block_frames(members, subs, hier.TopRule()))


def test_plugin_runs_subs_then_top(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[tuple[str, int]] = []

    def fake_place(
        self: mp.IdeaPlace, problem: PlacementProblem, options: Any, ctx: PluginContext
    ) -> Placement:
        calls.append((problem.name, len(problem.instances)))
        assert "groups" not in options  # the host options only
        right = {p.b for p in problem.constraints.symmetry_pairs}
        x = 0
        out = []
        for i in problem.instances:
            out.append(
                PlacedInstance(name=i.name, x=x, y=0, orient="MY" if i.name in right else "R0")
            )
            x += problem.blocks[i.block].width + 100
        return Placement(
            placements=out,
            messages=["fake"],
            symmetry=PlacementSymmetry(axis_um=1.5),
        )

    monkeypatch.setattr(mp.IdeaPlace, "__init__", lambda self: None)
    monkeypatch.setattr(mp.IdeaPlace, "place", fake_place)
    plug = mp.IdeaPlaceHier()
    prob = _problem()
    res = plug.place(prob, {"groups": G, "threads": 2}, PluginContext(run_dir=tmp_path))
    assert [c[0] for c in calls] == ["t__g1", "t__g2", "t__g3", "t__top"]
    assert [c[1] for c in calls] == [4, 2, 2, 7]
    assert [p.name for p in res.placements] == NAMES  # every flat instance, flat order
    report = json.loads(str(res.metrics["hier_report"]))
    assert report["group_cells"] == {"g1": 4, "g2": 2, "g3": 2}
    assert report["block_pairs"] == [["g1", "g2"]] and report["top_cells"] == 7
    assert report["dropped_cross_pairs"] == [["L3", "C2"]]
    assert res.metrics["hier_dropped_cross_pairs"] == 1
    by = res.by_name()
    # g2 is the right block of the block pair: mirrored, its members flipped to MY
    assert by["B1"].orient == "MY" and by["A1"].orient == "R0"
    assert by["A4"].orient == "MY"  # the right member of the in-group pair (A3, A4) stays MY in g1
    sym = res.symmetry
    assert sym and sym.axis_um == 1.5
    assert sym.device_pairs == [("L1", "L2")] and sym.self_devices == ["L4"]


def test_groups_option_takes_a_dict_json_or_a_file(tmp_path: Path) -> None:
    f = tmp_path / "g.json"
    f.write_text(json.dumps(G))
    for raw in (G, json.dumps(G), str(f)):
        assert mp.IdeaPlaceHierOptions.model_validate({"groups": raw}).groups == G


def test_plugin_is_registered_and_inherits_the_host() -> None:
    assert mp.IdeaPlaceHier.name == "magical.ideaplace_hier"
    assert mp.IdeaPlaceHier.host_name == "magical.ideaplace"  # same worker host
    assert "groups" in mp.IdeaPlaceHierOptions.model_fields


def test_block_pair_blocks_get_the_same_width() -> None:
    prob = _problem()
    members = {"g1": ["A1", "A2", "A3"], "g2": ["B1", "B2"]}
    subs = _subs(prob, members)
    rule = hier.TopRule(block_pairs=[("g1", "g2")])
    frames = hier.block_frames(members, subs, rule)
    assert frames["g1"][2] == frames["g2"][2] == 3000  # g2's own bbox is 2000 wide
    top = {
        "g1": PlacedInstance(name="g1", x=0, y=0),
        "g2": PlacedInstance(name="g2", x=4000, y=0, orient="MY"),
    }
    flat = {p.name: p for p in hier.flatten(members, subs, top, [], frames)}
    assert (
        flat["B1"].x == 4000 + 3000 - 0 - 1000
    )  # mirrored about the padded width: padding on the left


# ---- sub-placement reuse: groups that are instances of one subckt

RN = [f"XMx{g}__m{k}" for g in "ab" for k in (1, 2, 3, 4)] + ["XRleaf"]
RG = {n: n[2:4] for n in RN if "__" in n}  # xa / xb
RPAIRS = [("XMxa__m1", "XMxb__m1"), ("XMxa__m2", "XMxb__m2")] + [
    (f"XMx{g}__m3", f"XMx{g}__m4") for g in "ab"
]


def _rproblem(pairs: list[tuple[str, str]] | None = None) -> PlacementProblem:
    prob = _problem()
    prob.instances = [InstanceDef(name=n, block="b") for n in RN]
    prob.nets = [_net("ab", "XMxa__m1", "XMxb__m1"), _net("in_a", "XMxa__m1", "XMxa__m2")]
    prob.constraints = _cons(RPAIRS if pairs is None else pairs, [])
    return prob


def test_member_key_and_reuse_sources() -> None:
    assert hier.member_key("XMxi20__xm7", "xi20") == "XM@xm7"
    with pytest.raises(hier.HierError):
        hier.member_key("XRleaf", "xa")
    members = {"xb": ["x"], "xa": ["y"], "xc": ["z"]}
    # sorted group name decides which one is placed; groups without a subckt place themselves
    assert hier.reuse_sources(members, {"xb": "S", "xa": "S"}) == {"xb": "xa"}


def test_reuse_placement_copies_by_suffix_and_fails_on_mismatch() -> None:
    prob = _rproblem()
    src = {
        "XMxa__m1": PlacedInstance(name="XMxa__m1", x=0, y=0),
        "XMxa__m2": PlacedInstance(name="XMxa__m2", x=1100, y=0, orient="MY"),
        "XMxa__m3": PlacedInstance(name="XMxa__m3", x=0, y=600),
        "XMxa__m4": PlacedInstance(name="XMxa__m4", x=1100, y=600, orient="MY"),
    }
    sa = [n for n in RN if "xa__" in n]
    sb = [n for n in RN if "xb__" in n]
    got = hier.reuse_placement(prob, "xa", sa, src, "xb", sb)
    assert (got["XMxb__m2"].x, got["XMxb__m2"].orient) == (1100, "MY")
    assert got["XMxb__m3"].y == 600
    with pytest.raises(hier.HierError, match="different members"):
        hier.reuse_placement(prob, "xa", sa, src, "xb", sb[:3])
    bad = _rproblem()
    bad.blocks["wide"] = Block(name="wide", width=2000, height=500, pins=[_pin()])
    bad.instances[3] = InstanceDef(name="XMxb__m1", block="wide")
    with pytest.raises(hier.HierError, match="different blocks"):
        hier.reuse_placement(bad, "xa", sa, src, "xb", sb)
    diff = _rproblem(RPAIRS[:3])  # in-group pair only in xa
    with pytest.raises(hier.HierError, match="different symmetry constraints"):
        hier.reuse_placement(diff, "xa", sa, src, "xb", sb)


def test_plugin_reuse_makes_cross_group_pairs_exact_mirrors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[str] = []

    def fake_place(
        self: mp.IdeaPlace, problem: PlacementProblem, options: Any, ctx: PluginContext
    ) -> Placement:
        calls.append(problem.name)
        right = {p.b for p in problem.constraints.symmetry_pairs}
        out, x = [], 0
        for k, i in enumerate(problem.instances):
            out.append(
                PlacedInstance(
                    name=i.name,
                    x=x,
                    y=300 * (k % 2) if not problem.name.endswith("__top") else 0,
                    orient="MY" if i.name in right else "R0",
                )
            )
            x += problem.blocks[i.block].width + 100
        return Placement(placements=out, symmetry=PlacementSymmetry(axis_um=2.0))

    monkeypatch.setattr(mp.IdeaPlace, "__init__", lambda self: None)
    monkeypatch.setattr(mp.IdeaPlace, "place", fake_place)
    prob = _rproblem()
    opts = {"groups": RG, "group_subckt": {"xa": "S", "xb": "S"}}
    res = mp.IdeaPlaceHier().place(prob, opts, PluginContext(run_dir=tmp_path))
    assert calls == ["t__xa", "t__top"]  # xb reuses xa's sub-placement
    report = json.loads(str(res.metrics["hier_report"]))
    assert report["subckt_reuse"] == {"S": {"placed": "xa", "reused_by": ["xb"]}}
    assert report["block_width_padding_dbu"] == {}
    sym = res.symmetry
    assert sym and sym.device_pairs == [("XMxa__m1", "XMxb__m1"), ("XMxa__m2", "XMxb__m2")]
    by = res.by_name()
    # xa is the left block (R0), xb the right one (MY): block axis = middle of the gap
    left, right = by["XMxa__m1"], by["XMxb__m1"]
    for a, b in sym.device_pairs:
        pa, pb = by[a], by[b]
        assert pa.y == pb.y
        assert pa.x + pb.x + 1000 == left.x + right.x + 1000  # same centre sum for every pair
        assert {pa.orient, pb.orient} <= {"R0", "MY"} and pa.orient != pb.orient
    assert ("XMxa__m3", "XMxa__m4") not in sym.device_pairs  # in-group pairs are not claimed
