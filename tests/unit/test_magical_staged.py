"""MAGICAL staged ops, driver.py and the plugin host, with MAGICAL itself mocked."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends import magical as mg
from aicdo.backends.base import BackendContext
from aicdo.backends.magical import staged
from aicdo.core.runner import ToolResult
from aicdo.ir.cellspec import Constraints, SymmetryPair
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    LayoutCheckRequest,
    LayoutCheckResult,
    LayoutRefResult,
    NetlistAnalyzeRequest,
    NetlistAnalyzeResult,
    PlaceRequest,
    RouteRequest,
)

FIX = Path(__file__).parent.parent / "fixtures" / "magical"
SRC = Path(mg.__file__).parent

OTA5 = """.subckt ota5 inp inn out vbn vdd vss
M1 d1 inp tail vss nmos w=4u l=180n nf=4
M2 out inn tail vss nmos w=4u l=180n nf=4
M3 d1 d1 vdd vdd pmos w=8u l=180n nf=8
M4 out d1 vdd vdd pmos w=8u l=180n nf=8
M5 tail vbn vss vss nmos w=8u l=360n nf=8
.ends ota5
"""
PAIRS = [SymmetryPair(a="M1", b="M2"), SymmetryPair(a="M3", b="M4")]


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def driver() -> Any:
    return _load("magical_driver_under_test", SRC / "driver.py")


@pytest.fixture
def host() -> Any:
    return _load("magical_plugin_host_under_test", SRC / "plugin_host.py")


# ---------------------------------------------------------------- constraint files


def test_parse_sym_fixture() -> None:
    c = staged.parse_sym((FIX / "ota5.golden.sym").read_text(), "ota5")
    assert [(p.a, p.b) for p in c.symmetry_pairs] == [("M1", "M2"), ("M3", "M4")]
    assert staged.parse_symnet((FIX / "ota5.golden.symnet").read_text()) == [
        ("d1", "out"),
        ("inp", "inn"),
    ]


# ---------------------------------------------------------------- staged ops with a fake driver


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "src/examples/mockPDK").mkdir(parents=True)
    for n in ("mock.techfile", "techfile.simple", "mock.lef"):
        (home / "src/examples/mockPDK" / n).write_text("x")
    (home / "run_magical.sh").write_text("#!/bin/sh\n")
    (home / "venv/bin").mkdir(parents=True)
    (home / "venv/bin/python").write_text("")
    return home


def _ctx(tmp_path: Path) -> BackendContext:
    return BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        settings={"magical_home": str(_home(tmp_path))},
    )


class FakeDriver:
    """Stands in for `run_tool(wrapper driver.py MODE request result)`."""

    def __init__(self, fail: str | None = None, nodes: list[dict[str, Any]] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail = fail
        self.nodes = nodes

    async def __call__(self, argv: Any, cwd: Any = None, **kw: Any) -> ToolResult:
        _wrapper, script, mode, req_path, res_path = argv
        assert Path(script).name == "driver.py"
        req = json.loads(Path(req_path).read_text())
        self.calls.append((mode, req))
        run = Path(cwd)
        if self.fail == mode:
            Path(res_path).write_text(json.dumps({"ok": False, "error": "RuntimeError: boom"}))
            return ToolResult(argv=list(argv), returncode=1)
        out: dict[str, Any] = {"ok": True, "error": None, "messages": [], "top": "ota5"}
        if mode == "analyze":
            (run / "ota5.sym").write_text((FIX / "ota5.golden.sym").read_text())
            (run / "ota5.symnet").write_text((FIX / "ota5.golden.symnet").read_text())
        elif mode == "devices":
            (run / "gds").mkdir(exist_ok=True)
            out["devices"] = []
            for n in ("M1", "M2", "M3", "M4", "M5"):
                g = run / "gds" / f"ota5_{n}.gds"
                g.write_bytes(b"G")
                out["devices"].append({"name": f"ota5_{n}", "gds": str(g)})
        elif mode == "place":
            (run / "ota5.place.gds").write_bytes(b"P")
            state = run / "route_state.json"
            state.write_text((FIX / "ota5.route_state.json").read_text())
            out.update(
                place_gds=str(run / "ota5.place.gds"),
                state=str(state),
                metrics={"hpwl_um": 40.5, "area_um2": 120.0, "circuits": 1},
                nodes=self.nodes or [],
            )
        elif mode == "route":
            (run / "ota5.route.gds").write_bytes(b"R")
            fixture = json.loads((FIX / "ota5.route_metrics.json").read_text())
            (run / "route_metrics.json").write_text(json.dumps(fixture))
            out.update(route_gds=str(run / "ota5.route.gds"), metrics=fixture["metrics"])
        elif mode == "check":
            fixture = json.loads((run / "route_metrics.json").read_text())
            out.update(metrics=fixture["metrics"], metrics_file=str(run / "route_metrics.json"))
        Path(res_path).write_text(json.dumps(out))
        return ToolResult(argv=list(argv), returncode=0)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeDriver:
    drv = FakeDriver()
    monkeypatch.setattr(staged, "run_tool", drv)
    return drv


async def test_staged_flow_with_mocked_driver(tmp_path: Path, fake: FakeDriver) -> None:
    ctx = _ctx(tmp_path)
    be = mg.MagicalBackend()
    run = tmp_path / "r"
    res = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=OTA5,
            name="ota5",
            out_dir=str(run),
            constraints=Constraints(symmetry_pairs=PAIRS),
        ),
        ctx,
    )
    assert isinstance(res, LayoutRefResult) and res.ok, res.messages
    assert res.layout == LayoutRef(
        kind="magical_run", backend="magical", run_dir=str(run), cell="ota5"
    )
    assert any("mock PDK, not manufacturable" in m for m in res.messages)
    # netlist, flow json and the constraint files MAGICAL reads
    sp = (run / "ota5.sp").read_text()
    assert "M1 (d1 inp tail vss) nch" in sp and "nf=4" in sp
    flow = json.loads((run / "flow.json").read_text())
    assert flow["spectre_netlist"] == "ota5.sp" and flow["resultDir"] == "./"
    assert (run / "ota5.sym").read_text() == (FIX / "ota5.golden.sym").read_text()
    assert (run / "ota5.symnet").read_text() == (FIX / "ota5.golden.symnet").read_text()
    assert [a.metadata.get("role") for a in res.artifacts if a.kind.value == "gds"] == [
        "device"
    ] * 5

    placed = await be.handle("layout.place", PlaceRequest(layout=res.layout), ctx)
    assert isinstance(placed, LayoutRefResult) and placed.ok, placed.messages
    assert placed.layout is not None and placed.layout.kind == "magical_run"
    assert placed.layout.preview_path == str(run / "ota5.place.gds")
    assert placed.metrics["hpwl_um"] == 40.5

    routed = await be.handle("layout.route", RouteRequest(layout=placed.layout), ctx)
    assert isinstance(routed, LayoutRefResult) and routed.ok, routed.messages
    assert routed.layout == LayoutRef(
        kind="gds", path=str(run / "ota5.route.gds"), cell="ota5", backend="magical"
    )
    assert routed.metrics["wire_length_um"] == 30.6 and routed.metrics["via_count"] == 0

    chk = await be.handle("layout.check", LayoutCheckRequest(layout=routed.layout), ctx)
    assert isinstance(chk, LayoutCheckResult) and chk.ok
    assert "wire_length_um=30.6" in chk.messages[0]
    assert [m for m, _ in fake.calls] == ["devices", "place", "route", "check"]
    assert all(r["flow"].endswith("flow.json") for _, r in fake.calls)


async def test_analyze_parses_sym(tmp_path: Path, fake: FakeDriver) -> None:
    res = await mg.MagicalBackend().handle(
        "netlist.analyze",
        NetlistAnalyzeRequest(
            netlist_text=OTA5, top="ota5", name="ota5", out_dir=str(tmp_path / "a")
        ),
        _ctx(tmp_path),
    )
    assert isinstance(res, NetlistAnalyzeResult) and res.ok, res.messages
    assert res.constraints is not None
    assert [(p.a, p.b) for p in res.constraints.symmetry_pairs] == [("M1", "M2"), ("M3", "M4")]
    assert fake.calls[0][0] == "analyze"


async def test_place_rewrites_constraints(tmp_path: Path, fake: FakeDriver) -> None:
    ctx = _ctx(tmp_path)
    be = mg.MagicalBackend()
    run = tmp_path / "r"
    created = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=OTA5, name="ota5", out_dir=str(run)),
        ctx,
    )
    assert isinstance(created, LayoutRefResult) and created.layout is not None
    assert not (run / "ota5.sym").exists()  # no constraints: MAGICAL finds them itself
    res = await be.handle(
        "layout.place",
        PlaceRequest(
            layout=created.layout, constraints=Constraints(symmetry_pairs=[PAIRS[0]]), placer="x"
        ),
        ctx,
    )
    assert res.ok
    assert (run / "ota5.sym").read_text().splitlines()[0] == "ota5_M1 ota5_M2"
    assert any("placer 'x' ignored" in m for m in res.messages)


async def test_errors_are_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _ctx(tmp_path)
    be = mg.MagicalBackend()
    # place/route need a magical_run ref
    res = await be.handle(
        "layout.place", PlaceRequest(layout=LayoutRef(kind="gds", path="x.gds")), ctx
    )
    assert not res.ok and "magical_run" in res.messages[0]
    monkeypatch.setattr(staged, "run_tool", FakeDriver(fail="devices"))
    res = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=OTA5, name="ota5", out_dir=str(tmp_path / "e")),
        ctx,
    )
    assert not res.ok and "boom" in res.messages[0]
    # route without a placement
    ref = LayoutRef(kind="magical_run", backend="magical", run_dir=str(tmp_path / "e"))
    res = await be.handle("layout.route", RouteRequest(layout=ref), ctx)
    assert not res.ok and "layout.place first" in res.messages[0]


def test_capabilities_cover_the_new_ops() -> None:
    caps = mg.MagicalBackend().capabilities()
    for op in (
        "netlist.analyze",
        "layout.create_from_netlist",
        "layout.place",
        "layout.route",
        "layout.check",
    ):
        assert op in caps


# ---------------------------------------------------------------- driver.py (py3.8 script)


class FakeAnaroute:
    log: list[tuple[str, tuple[Any, ...]]] = []

    def __init__(self) -> None:
        self.log = []
        FakeAnaroute.last = self

    last: FakeAnaroute

    def __getattr__(self, name: str) -> Any:
        def call(*args: Any) -> Any:
            self.log.append((name, args))
            if name == "solve":
                return True
            if name in ("computeTotalWireLength", "computeTotalSymWireLength"):
                return 61200
            if name == "computeTotalViaCnt":
                return 3
            if name == "computeTotalWireArea":
                return 35_720_000.0
            if name in ("computeTotalDegSym", "computeAvgDegSym"):
                return 0.5
            return None

        return call


def _install_fake_anaroute(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    mod = types.ModuleType("anaroutePy")
    mod.AnaroutePy = FakeAnaroute  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "anaroutePy", mod)
    return mod


def test_recording_router_records_until_solve(driver: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _install_fake_anaroute(monkeypatch)
    driver.RecordingRouter.real_class = mod.AnaroutePy
    driver.RecordingRouter.instances = []
    driver.RecordingRouter.stop_at_solve = True
    r = driver.RecordingRouter()
    r.setCircuitName("top")
    r.addPin("0", False, False)
    r.addShape2Pin(0, 0, 1, 2, 3, 4)
    with pytest.raises(driver.StopRoute):
        r.solve(False)
    assert r.calls == [
        ["setCircuitName", ["top"]],
        ["addPin", ["0", False, False]],
        ["addShape2Pin", [0, 0, 1, 2, 3, 4]],
    ]
    assert r.solve_args == [False] and r.circuit == "top"
    json.dumps(r.calls)  # the recording is JSON


def test_route_replays_the_recorded_calls(
    driver: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # the driver changes into the run dir
    _install_fake_anaroute(monkeypatch)
    state = json.loads((FIX / "ota5.route_state.json").read_text())
    circ = state["circuits"][0]
    (tmp_path / "route_state.json").write_text(json.dumps(state))
    res = driver.run_mode("route", {"run_dir": str(tmp_path)})
    assert res["ok"], res
    log = FakeAnaroute.last.log
    names = [n for n, _ in log]
    assert names[: len(circ["calls"])] == [c[0] for c in circ["calls"]]  # same order
    assert [list(a) for _, a in log[: len(circ["calls"])]] == [c[1] for c in circ["calls"]]
    assert names[len(circ["calls"]) :][:2] == ["solve", "evaluate"]
    assert ("writeLayoutGds", (circ["place_gds"], circ["route_gds"], True)) in log
    assert res["metrics"]["wire_length_um"] == 30.6 and res["metrics"]["via_count"] == 3
    saved = json.loads((tmp_path / "route_metrics.json").read_text())
    assert saved["metrics"]["wire_length_um"] == 30.6
    chk = driver.run_mode("check", {"run_dir": str(tmp_path)})
    assert chk["ok"] and chk["metrics"]["via_count"] == 3


def test_route_needs_a_placement_and_reports_failures(
    driver: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # the driver changes into the run dir
    res = driver.run_mode("route", {"run_dir": str(tmp_path)})
    assert not res["ok"] and "place mode first" in res["error"]
    assert not driver.run_mode("nope", {})["ok"]
    _install_fake_anaroute(monkeypatch)
    monkeypatch.setattr(FakeAnaroute, "solve", lambda self, *a: False, raising=False)
    (tmp_path / "route_state.json").write_text((FIX / "ota5.route_state.json").read_text())
    res = driver.run_mode("route", {"run_dir": str(tmp_path)})
    assert not res["ok"] and "routing failed" in res["error"]


def test_driver_metric_helpers(driver: Any) -> None:
    items = [
        {"wire_length_um": 1.0, "sym_wire_length_um": 0.5, "via_count": 2, "wire_area_um2": 0.1,
         "avg_degree_symmetry": 0.3},
        {"wire_length_um": 2.0, "sym_wire_length_um": 0.5, "via_count": 1, "wire_area_um2": 0.2,
         "avg_degree_symmetry": 0.9},
    ]  # fmt: skip
    total = driver.sum_metrics(items)
    assert total["wire_length_um"] == 3.0 and total["via_count"] == 3 and total["circuits"] == 2


# ---------------------------------------------------------------- plugin host (py3.8 script)


def test_techfile_and_lef_from_tech(host: Any) -> None:
    from aicdo.backends.magical.plugins import mock_tech

    tech = mock_tech().model_dump(mode="json")
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        host.write_techfile(tech, d + "/t.techfile")
        host.write_lef(tech, d + "/t.lef")
        techfile = Path(d, "t.techfile").read_text()
        lef = Path(d, "t.lef").read_text()
    assert techfile.startswith("techLayers(\n") and techfile.rstrip().endswith(")")
    assert "( M1" in techfile and " 31 " in techfile and "( OD" in techfile
    assert "( VIA1" in techfile and " 51 " in techfile
    # LEF starts with the PO/CO layers (Anaroute's layer index 0), then M1 horizontal
    assert lef.index("LAYER PO") < lef.index("LAYER CO") < lef.index("LAYER M1")
    assert "DIRECTION HORIZONTAL" in lef and "DIRECTION VERTICAL" in lef
    for name in ("VIA12_1C", "VIA12_1C_H", "VIA12_1C_V", "VIA67_1C"):
        assert f"VIA {name} DEFAULT" in lef


def test_net_pairs_from_instance_pairs(host: Any) -> None:
    problem = {
        "nets": [
            {"name": "a", "pins": [{"instance": "M1", "pin": "G"}]},
            {"name": "b", "pins": [{"instance": "M2", "pin": "G"}]},
            {"name": "t", "pins": [{"instance": "M1", "pin": "S"}, {"instance": "M2", "pin": "S"}]},
        ]
    }
    assert host.derive_net_pairs(problem, [("M1", "M2")]) == [("a", "b")]


class StubIdeaPlace:
    """IdeaPlaceExPy stand-in: cells in a row, records the calls."""

    last: StubIdeaPlace

    def __init__(self) -> None:
        self.cells: list[str] = []
        self.pins: dict[int, tuple[int, ...]] = {}
        self.shapes: list[tuple[Any, ...]] = []
        self.files: dict[str, str] = {}
        StubIdeaPlace.last = self

    def readTechSimpleFile(self, path: str) -> None: ...
    def allocateCell(self) -> int:
        self.cells.append("")
        return len(self.cells) - 1

    def setCellName(self, i: int, name: str) -> None:
        self.cells[i] = name

    def allocatePin(self, cell: int) -> int:
        self.pins[len(self.pins)] = ()
        return len(self.pins) - 1

    def setPinName(self, p: int, name: str) -> None: ...
    def addPinShape(self, p: int, *box: int) -> None:
        self.pins[p] = box

    def addCellShape(self, cell: int, layer: int, *box: int) -> None:
        self.shapes.append((cell, *box))

    def allocateNet(self) -> int:
        return 0

    def setNetName(self, *a: Any) -> None: ...
    def setNetWgt(self, *a: Any) -> None: ...
    def addPinToNet(self, *a: Any) -> None: ...
    def markAsVddNet(self, *a: Any) -> None: ...
    def markAsVssNet(self, *a: Any) -> None: ...
    def openVirtualPinAssignment(self) -> None: ...
    def setIoPinBoundaryExtension(self, v: int) -> None: ...
    def setIoPinInterval(self, v: int) -> None: ...
    def numThreads(self, n: int) -> None: ...
    def readSymFile(self, path: str) -> None:
        self.files["sym"] = Path(path).read_text()

    def readSymNetFile(self, path: str) -> None:
        self.files["symnet"] = Path(path).read_text()

    def solve(self, grid: int) -> int:
        self.grid = grid
        return 777

    def xCellLoc(self, i: int) -> int:
        return 1000 + 3000 * i

    def yCellLoc(self, i: int) -> int:
        return 500


def _placement_problem() -> dict[str, Any]:
    from aicdo.backends.magical.plugins import mock_tech
    from aicdo.ir.physical import (
        Block,
        InstanceDef,
        LayerRect,
        Net,
        Pin,
        PinRef,
        PlacementProblem,
        Rect,
    )

    pin = Pin(name="G", shapes=[LayerRect(layer="M1", rect=Rect(x1=100, y1=0, x2=300, y2=100))])
    blocks = {"nch": Block(name="nch", width=2000, height=1000, pins=[pin])}
    prob = PlacementProblem(
        name="t",
        tech=mock_tech(),
        blocks=blocks,
        instances=[InstanceDef(name="A", block="nch"), InstanceDef(name="B", block="nch")],
        nets=[
            Net(name="x", pins=[PinRef(instance="A", pin="G")]),
            Net(name="y", pins=[PinRef(instance="B", pin="G")]),
        ],
        constraints=Constraints(symmetry_pairs=[SymmetryPair(a="A", b="B")]),
    )
    return prob.model_dump(mode="json")


def test_ideaplace_translates_the_problem(
    host: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = types.ModuleType("IdeaPlaceExPy")
    mod.IdeaPlaceEx = StubIdeaPlace  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "IdeaPlaceExPy", mod)
    tech_dir = tmp_path / "tech"
    tech_dir.mkdir()
    (tech_dir / "techfile.simple").write_text("M1 31\n")
    out = host.run_ideaplace(
        _placement_problem(),
        {},
        {"run_dir": str(tmp_path / "w"), "settings": {"tech_dir": str(tech_dir)}},
        lambda *a: None,
    )
    stub = StubIdeaPlace.last
    assert stub.grid == 200
    assert stub.files["sym"].splitlines() == ["A B"]
    assert stub.files["symnet"].splitlines() == ["x y"]
    # the right half of the pair gets mirrored pins: x 100..300 in a 2000 wide block -> 1700..1900
    assert stub.pins[0] == (100, 0, 300, 100) and stub.pins[1] == (1700, 0, 1900, 100)
    assert [(p["name"], p["orient"]) for p in out["placements"]] == [("A", "R0"), ("B", "MY")]
    # anchored at the origin
    assert out["placements"][0]["x"] == 0 and out["placements"][1]["x"] == 3000
    assert "mock PDK" in " ".join(out["messages"])


def test_ideaplace_self_cells_centred_others_unchanged(
    host: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = types.ModuleType("IdeaPlaceExPy")
    mod.IdeaPlaceEx = StubIdeaPlace  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "IdeaPlaceExPy", mod)
    tech_dir = tmp_path / "tech"
    tech_dir.mkdir()
    (tech_dir / "techfile.simple").write_text("M1 31\n")
    prob = _placement_problem()
    prob["blocks"]["nch"]["width"] = 2360  # cell 2400: 40 nm of grid padding
    prob["instances"] += [{"name": "S", "block": "nch"}, {"name": "F", "block": "nch"}]
    prob["constraints"]["self_symmetric"] = ["S"]

    def run(sub: str) -> tuple[dict[str, Any], StubIdeaPlace]:
        out = host.run_ideaplace(
            prob,
            {},
            {"run_dir": str(tmp_path / sub), "settings": {"tech_dir": str(tech_dir)}},
            lambda *a: None,
        )
        return out, StubIdeaPlace.last

    new, sn = run("new")
    real = host.halo_cell_geometry
    monkeypatch.setattr(host, "halo_cell_geometry", lambda *a, **k: real(*a))  # centring off
    old, so = run("old")
    def pos(o: dict[str, Any]) -> dict[str, Any]:
        return {p["name"]: (p["x"], p["y"], p["orient"]) for p in o["placements"]}

    pn, po = pos(new), pos(old)
    for n in ("A", "B", "F"):  # pair members and the free cell: identical
        assert pn[n] == po[n]
    # the self cell: block centre == cell centre within 1 dbu (cell i sits at 1000 + 3000 i, A at 0)
    assert abs((pn["S"][0] + 2360 / 2) - (3000 * 2 + 2400 / 2)) <= 1
    assert po["S"][0] == 3000 * 2  # before: block at the cell's left edge
    # its pin moved by the same ox (20); the other cells' pins are untouched
    assert sn.pins[2][0] - so.pins[2][0] == 20 and sn.pins[2][2] - so.pins[2][2] == 20
    for i in (0, 1, 3):
        assert sn.pins[i] == so.pins[i]
    assert sn.shapes == so.shapes  # cell shapes identical
    assert new["symmetry"]["self_padding"] == "centred"


def test_host_json_rpc(host: Any) -> None:
    out = io.BytesIO()
    h = host.Host("magical.ideaplace", out)
    h.handle({"id": 1, "method": "describe"})
    h.handle({"id": 2, "method": "bogus"})
    h.handle({"id": 3, "method": "run", "params": {"request": {}}})
    assert not h.handle({"id": 4, "method": "shutdown"})
    msgs = [json.loads(line) for line in out.getvalue().splitlines()]
    assert (
        msgs[0]["result"]["kind"] == "placer" and msgs[0]["result"]["name"] == "magical.ideaplace"
    )
    assert msgs[1]["error"]["code"] == -32601
    assert msgs[2]["error"]["code"] == -32000  # the run failed (no IdeaPlaceExPy here)
    assert msgs[3]["result"] is True
    with pytest.raises(host.HostError):
        host.Host("nope", out)


def test_wires_get_the_net_of_the_pins_they_touch(host: Any) -> None:
    from aicdo.backends.magical.plugins import mock_tech

    tech = mock_tech().model_dump(mode="json")
    pins = [
        ("a", "M1", {"x1": 0, "y1": 0, "x2": 100, "y2": 100}),
        ("a", "M2", {"x1": 1000, "y1": 0, "x2": 1100, "y2": 100}),
        ("b", "M1", {"x1": 0, "y1": 2000, "x2": 100, "y2": 2100}),
    ]
    wires = [
        {
            "net": "",
            "layer": "M1",
            "points": [{"x": 50, "y": 50}, {"x": 500, "y": 50}],
            "width": 70,
        },
        {
            "net": "",
            "layer": "M2",
            "points": [{"x": 500, "y": 50}, {"x": 1050, "y": 50}],
            "width": 70,
        },
        {
            "net": "",
            "layer": "M1",
            "points": [{"x": 5000, "y": 0}, {"x": 5000, "y": 400}],
            "width": 70,
        },
    ]
    vias = [{"net": "", "via": "VIA1", "x": 500, "y": 50}]
    host.attribute_nets(tech, wires, vias, pins)
    # the M1 wire touches pin a; the via joins it to the M2 wire, which touches the other a pin
    assert [w["net"] for w in wires] == ["a", "a", ""]
    assert vias[0]["net"] == "a"


NODES = [
    {"name": "M1", "block": "nch", "x": 1000, "y": 2000, "w": 3000, "h": 1500, "flip": False},
    {"name": "M2", "block": "nch", "x": 4500, "y": 2000, "w": 3000, "h": 1500, "flip": True},
]


async def test_place_exports_the_placement_for_the_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """layout.place writes placement.json (Placement IR + source) and returns it as an artifact."""
    from aicdo.ir.physical import Placement

    monkeypatch.setattr(staged, "run_tool", FakeDriver(nodes=NODES))
    ctx, be, run = _ctx(tmp_path), mg.MagicalBackend(), tmp_path / "r"
    made = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=OTA5, name="ota5", out_dir=str(run)),
        ctx,
    )
    assert isinstance(made, LayoutRefResult) and made.layout is not None
    placed = await be.handle("layout.place", PlaceRequest(layout=made.layout), ctx)
    assert placed.ok, placed.messages
    art = next(a for a in placed.artifacts if a.kind.value == "placement")
    assert Path(art.path) == run / "placement.json"
    pl = Placement.model_validate_json((run / "placement.json").read_text())
    assert [(p.name, p.x, p.y, p.orient) for p in pl.placements] == [
        ("M1", 1000, 2000, "R0"),
        ("M2", 4500, 2000, "MX"),
    ]
    assert pl.source is not None and pl.source.backend == "magical"
    assert pl.source.dbu_per_um == 1000 and pl.source.sizes["M1"] == (3000, 1500)
    assert pl.metrics["hpwl_um"] == 40.5


async def test_place_without_positions_says_so(tmp_path: Path, fake: FakeDriver) -> None:
    ctx, be, run = _ctx(tmp_path), mg.MagicalBackend(), tmp_path / "r"
    made = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=OTA5, name="ota5", out_dir=str(run)),
        ctx,
    )
    assert isinstance(made, LayoutRefResult) and made.layout is not None
    placed = await be.handle("layout.place", PlaceRequest(layout=made.layout), ctx)
    assert placed.ok and not [a for a in placed.artifacts if a.kind.value == "placement"]
    assert any("placement.json not written" in m for m in placed.messages)


def test_ideaplace_halo_geometry(host: Any) -> None:
    g = host.halo_cell_geometry
    assert g(2360, 790, 0, 200, False) == (2400, 800, 0, 0)          # no halo: plain grid growth
    assert g(2360, 790, 0, 200, True) == (2400, 800, 40, 0)          # mirrored: padded on the left
    cw, ch, ox, oy = g(2000, 1000, 1000, 200, False)                 # 1 um halo on all sides
    assert (cw, ch, ox, oy) == (4000, 3000, 1000, 1000)
    mcw, mch, mox, moy = g(2360, 790, 1000, 200, True)
    pcw, pch, pox, poy = g(2360, 790, 1000, 200, False)
    assert (mcw, mch) == (pcw, pch) == (4400, 2800)                  # mirror images: same shape
    # block stays 1 um inside, mirrored on the right
    assert pox == 1000 and mox + 2360 + 1000 == mcw and moy == poy == 1000


def test_ideaplace_halo_geometry_centred(host: Any) -> None:
    g = host.halo_cell_geometry
    for bw, halo in ((2360, 0), (2360, 1000), (2001, 0), (1500, 300)):
        cw, ch, ox, oy = g(bw, 790, halo, 200, False, centred=True)
        assert abs(ox + bw / 2 - cw / 2) <= 0.5 and oy == halo
        pcw, pch, pox, poy = g(bw, 790, halo, 200, False)
        assert (cw, ch) == (pcw, pch) and poy == oy                  # same cell shape
        # a pin box shifts by exactly the same ox as the block
        assert ox - pox == (cw - bw - 2 * halo) // 2
    assert g(2360, 790, 0, 200, False, centred=True) == (2400, 800, 20, 0)
    # default (non-self) unchanged
    assert g(2360, 790, 0, 200, False) == (2400, 800, 0, 0)
    assert g(2360, 790, 0, 200, True) == (2400, 800, 40, 0)


def test_ideaplace_halo_grows_shapes_shifts_pins_maps_back(
    host: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = types.ModuleType("IdeaPlaceExPy")
    mod.IdeaPlaceEx = StubIdeaPlace  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "IdeaPlaceExPy", mod)
    tech_dir = tmp_path / "tech"
    tech_dir.mkdir()
    (tech_dir / "techfile.simple").write_text("M1 31\n")

    def run(opts: dict[str, Any], sub: str) -> tuple[dict[str, Any], StubIdeaPlace]:
        out = host.run_ideaplace(
            _placement_problem(),
            opts,
            {"run_dir": str(tmp_path / sub), "settings": {"tech_dir": str(tech_dir)}},
            lambda *a: None,
        )
        return out, StubIdeaPlace.last

    base, sb = run({}, "w0")
    zero, sz = run({"halo_um": 0.0}, "w1")
    # halo 0: unchanged
    assert sz.shapes == sb.shapes == [(0, 0, 0, 2000, 1000), (1, 0, 0, 2000, 1000)]
    assert sz.pins == sb.pins and zero["placements"] == base["placements"]
    assert sz.files == sb.files and "halo_um" not in zero["metrics"]
    out, s = run({"halo_um": 1.0}, "w2")
    assert s.shapes == [(0, 0, 0, 4000, 3000), (1, 0, 0, 4000, 3000)]
    # shifted by the halo, mirrored
    assert s.pins[0] == (1100, 1000, 1300, 1100) and s.pins[1] == (2700, 1000, 2900, 1100)
    assert out["metrics"]["halo_um"] == 1.0 and any("halo_um=1" in m for m in out["messages"])
    # the blocks' own lower-left
    assert [(p["x"], p["y"]) for p in out["placements"]] == [(0, 0), (3000, 0)]
