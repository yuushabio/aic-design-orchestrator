"""The magical.ideaplace / magical.anaroute plugins against a real MAGICAL install."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.magical import MagicalBackend
from aicdo.backends.magical.plugins import Anaroute, IdeaPlace, problem_from_abstract
from aicdo.ir.cellspec import Constraints, SymmetryPair
from aicdo.ir.physical import PlacementProblem, build_routing_problem
from aicdo.ops.catalogue import CreateFromNetlistRequest
from aicdo.plugins.base import PluginContext
from aicdo.plugins.metrics import placement_metrics

_ctx0 = BackendContext(project_root=Path("."), run_dir=Path("."))
HAVE = MagicalBackend.wrapper(_ctx0).is_file() and MagicalBackend.venv_python(_ctx0).is_file()

pytestmark = [
    pytest.mark.requires_magical,
    pytest.mark.slow,
    pytest.mark.skipif(not HAVE, reason="MAGICAL not installed"),
]

OTA5 = """.subckt ota5 inp inn out vbn vdd vss
M1 d1 inp tail vss nmos w=4u l=180n nf=4
M2 out inn tail vss nmos w=4u l=180n nf=4
M3 d1 d1 vdd vdd pmos w=8u l=180n nf=8
M4 out d1 vdd vdd pmos w=8u l=180n nf=8
M5 tail vbn vss vss nmos w=8u l=360n nf=8
.ends ota5
"""
PAIRS = [SymmetryPair(a="M1", b="M2"), SymmetryPair(a="M3", b="M4")]


@pytest.fixture
async def problem(tmp_path: Path) -> PlacementProblem:
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "run")
    res = await MagicalBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=OTA5,
            name="ota5",
            out_dir=str(tmp_path / "devices"),
            constraints=Constraints(symmetry_pairs=PAIRS),
            options={"abstract": True},
        ),
        ctx,
    )
    assert res.ok, res.messages
    abstract = json.loads((tmp_path / "devices" / "abstract.json").read_text())
    return problem_from_abstract(abstract, Constraints(symmetry_pairs=PAIRS))


def test_ideaplace_then_anaroute(problem: PlacementProblem, tmp_path: Path) -> None:
    pctx = PluginContext(run_dir=tmp_path / "plug")
    t0 = time.monotonic()
    placer = IdeaPlace()
    try:
        placement = placer.place(problem, {}, pctx)
        t1 = time.monotonic()
        assert {p.name for p in placement.placements} == {i.name for i in problem.instances}
        m = placement_metrics(problem, placement)
        assert m.overlap_pairs == 0
        by = placement.by_name()
        assert by["M2"].orient == "MY" and by["M1"].orient == "R0"
        assert "mock PDK" in " ".join(placement.messages)
        print(
            f"ideaplace: {t1 - t0:.1f}s hpwl {m.hpwl_um:.2f} um symmetry_error {m.symmetry_error}"
        )

        rproblem = build_routing_problem(problem, placement)
        router = Anaroute()
        try:
            routing = router.route(
                rproblem, {"io_nets": ["inp", "inn", "out", "vbn", "vdd", "vss"]}, pctx
            )
        finally:
            router.close()
        print(
            f"anaroute: {time.monotonic() - t1:.1f}s wires {len(routing.wires)} "
            f"vias {len(routing.vias)} metrics {routing.metrics}"
        )
        assert routing.metrics.get("solver") == "anaroute"
        assert routing.wires
    finally:
        placer.close()


def test_ideaplace_odd_sized_block(problem: PlacementProblem, tmp_path: Path) -> None:
    """Odd-nm block sizes used to abort IdeaPlaceEx (Cell::forceExtendToGrid assert, SIGABRT)."""
    dbu = problem.tech.dbu_per_um
    odd = problem.model_copy(deep=True)
    for b in odd.blocks.values():
        b.width = b.width + 1 if _nm_of(b.width, dbu) % 2 == 0 else b.width
        b.height = b.height + 1 if _nm_of(b.height, dbu) % 2 == 0 else b.height
        assert _nm_of(b.height, dbu) % 2 == 1
    placer = IdeaPlace()
    try:
        placement = placer.place(odd, {}, PluginContext(run_dir=tmp_path / "plug"))
    finally:
        placer.close()
    assert {p.name for p in placement.placements} == {i.name for i in odd.instances}
    assert placement_metrics(odd, placement).overlap_pairs == 0
    assert min(p.x for p in placement.placements) == 0


def _nm_of(v: int, dbu: int) -> int:
    return round(v * 1000.0 / dbu)


def _synthetic_problem(n: int, width: int, height: int) -> PlacementProblem:
    from aicdo.backends.magical.plugins import mock_tech
    from aicdo.ir.physical import Block, InstanceDef, LayerRect, Net, Pin, PinRef, Rect

    pin = Pin(name="A", shapes=[LayerRect(layer="M1", rect=Rect(x1=10, y1=10, x2=110, y2=110))])
    block = Block(name="b", width=width, height=height, pins=[pin], cell="b")
    return PlacementProblem(
        name="t",
        tech=mock_tech(),
        blocks={"b": block},
        instances=[InstanceDef(name=f"X{i}", block="b") for i in range(n)],
        nets=[
            Net(
                name=f"n{i}",
                pins=[PinRef(instance=f"X{i}", pin="A"), PinRef(instance=f"X{i + 1}", pin="A")],
            )
            for i in range(n - 1)
        ],
        constraints=Constraints(symmetry_pairs=[SymmetryPair(a="X0", b="X1")]),
    )


def test_ideaplace_off_grid_cells_map_back(tmp_path: Path) -> None:
    """Blocks whose size is not a multiple of the grid (2361 x 20791 nm) place without
    overlap, the grid growth is reported, and the mirrored cell maps back exactly."""
    problem = _synthetic_problem(4, 2361, 20791)
    placer = IdeaPlace()
    try:
        placement = placer.place(problem, {}, PluginContext(run_dir=tmp_path / "plug"))
    finally:
        placer.close()
    assert placement.metrics["grid_step_nm"] == 200
    assert any("grown to the 200 nm placement grid" in m for m in placement.messages)
    assert placement_metrics(problem, placement).overlap_pairs == 0
    by = placement.by_name()
    assert by["X0"].orient == "R0" and by["X1"].orient == "MY"
    assert by["X0"].y == by["X1"].y  # symmetric pair shares its row


def test_ideaplace_two_symmetry_groups(tmp_path: Path) -> None:
    """Two symmetry roots (one .sym group each) through IdeaPlaceEx: the published symmetry is the
    root with the most pairs (its mirroring pairs only) and the report lists both roots."""
    from aicdo.ir.cellspec import SymmetryGroup

    problem = _synthetic_problem(6, 2000, 4000)
    g0 = SymmetryGroup(pairs=[SymmetryPair(a="X0", b="X1"), SymmetryPair(a="X2", b="X3")])
    g1 = SymmetryGroup(pairs=[SymmetryPair(a="X4", b="X5")])
    problem.constraints = Constraints(
        symmetry_pairs=[*g0.pairs, *g1.pairs], symmetry_groups=[g0, g1]
    )
    placer = IdeaPlace()
    try:
        placement = placer.place(problem, {}, PluginContext(run_dir=tmp_path / "plug"))
    finally:
        placer.close()
    assert placement_metrics(problem, placement).overlap_pairs == 0
    assert (tmp_path / "plug" / "ideaplace.sym").read_text().split("\n\n")[1].strip() == "X4 X5"
    symnet = (tmp_path / "plug" / "ideaplace.symnet").read_text()
    assert "\n\n" not in symnet
    sym = placement.symmetry
    assert sym is not None and sym.selection is not None and len(sym.groups) == 2
    assert sym.selection["chosen"] == 0 and sym.selection["others"][0]["group"] == 1
    assert sorted(sym.device_pairs) == [("X0", "X1"), ("X2", "X3")]
    assert sym.groups[1]["pairs"] == [["X4", "X5"]] and sym.groups[1]["axis_nm"] is not None
    by = placement.by_name()
    for a, b in ((p.a, p.b) for g in (g0, g1) for p in g.pairs):
        assert by[a].orient == "R0" and by[b].orient == "MY" and by[a].y == by[b].y


def test_ideaplace_abort_is_clear(tmp_path: Path) -> None:
    """More than 100 cells abort IdeaPlaceEx itself: the error says so with its last output."""
    from aicdo.plugins.worker import PluginWorkerError

    placer = IdeaPlace()
    try:
        with pytest.raises(PluginWorkerError) as err:
            placer.place(_synthetic_problem(101, 1000, 1000), {}, PluginContext(run_dir=tmp_path))
    finally:
        placer.close()
    text = str(err.value)
    assert "IdeaPlaceEx aborted while placing 101 cells" in text
    assert "last IdeaPlaceEx output" in text


def test_ideaplace_hier_places_more_than_100_cells(tmp_path: Path) -> None:
    """Three groups of 40 cells plus 4 leaves (124 cells; the flat IdeaPlaceEx aborts) place
    hierarchically: block pair (g0, g1), g2 self-symmetric, a leaf pair; no overlaps."""
    from aicdo.backends.magical.plugins import IdeaPlaceHier
    from aicdo.ir.physical import Net, PinRef

    problem = _synthetic_problem(124, 2000, 1600)
    names = [i.name for i in problem.instances]
    groups = {n: f"g{k // 40}" for k, n in enumerate(names[:120])}  # X120..X123: leaves
    problem.nets += [
        Net(
            name=f"x{k}",
            pins=[PinRef(instance=names[k], pin="A"), PinRef(instance=names[k + 40], pin="A")],
        )
        for k in range(0, 80, 8)
    ]
    problem.constraints = Constraints(
        symmetry_pairs=[
            SymmetryPair(a="X0", b="X40"),  # block pair (g0, g1)
            SymmetryPair(a="X1", b="X2"),  # inside g0
            SymmetryPair(a="X120", b="X121"),  # leaf pair
        ],
        self_symmetric=["X80", "X122"],  # g2 -> top self, leaf self
    )
    placer = IdeaPlaceHier()
    try:
        pctx = PluginContext(run_dir=tmp_path / "plug")
        placement = placer.place(problem, {"groups": groups}, pctx)
    finally:
        placer.close()
    assert {p.name for p in placement.placements} == set(names)
    assert placement_metrics(problem, placement).overlap_pairs == 0
    report = json.loads(str(placement.metrics["hier_report"]))
    assert report["group_cells"] == {"g0": 40, "g1": 40, "g2": 40} and report["top_cells"] == 7
    assert report["block_pairs"] == [["g0", "g1"]] and report["top_self"] == ["X122", "g2"]
    by = placement.by_name()
    assert by["X121"].orient == "MY" and by["X120"].orient == "R0"  # leaf pair: right one mirrored
    # g1 is the right block: every member is the mirror image of the sub-placement, flipped
    assert all(by[f"X{k}"].orient in ("R0", "MY") for k in range(120))
    assert placement.symmetry and placement.symmetry.device_pairs == [("X120", "X121")]
