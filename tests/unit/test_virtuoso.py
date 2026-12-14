from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import aicdo.backends.virtuoso as vt
from aicdo.backends.base import BackendContext
from aicdo.backends.virtuoso.common import parse_cellview
from aicdo.backends.virtuoso.layout import orientation
from aicdo.backends.virtuoso.session import SkillError
from aicdo.core.runner import ToolResult
from aicdo.ir.geometry import Box, Instance, Label, Layer, Point, Polygon, Transform
from aicdo.ir.geometry import Path as GPath
from aicdo.ir.netlist import Netlist
from aicdo.ops.catalogue import (
    AddShapesRequest,
    CreateCellRequest,
    ExportLayoutRequest,
    ImportGdsRequest,
    NetlistExportRequest,
    PlaceInstanceRequest,
    SchematicCreateRequest,
)

FIX = Path(__file__).parent.parent / "fixtures" / "virtuoso"
LMAP = {"1/0": ["M1", "drawing"], "2": ["M2", "pin"]}


class FakeSession:
    """Records every call; `returns` maps function name to a value or callable."""

    def __init__(self, returns: dict[str, Any] | None = None) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.returns: dict[str, Any] = {"techGetTechFile": "TF", "techGetDBUPerUU": 1000}
        self.returns.update(returns or {})
        self.closed = False
        self._n = 0

    def call(self, fn: str, *args: Any) -> Any:
        self.calls.append((fn, args))
        if fn in self.returns:
            v = self.returns[fn]
            return v(*args) if callable(v) else v
        if fn == "dbOpenCellViewByType":
            self._n += 1
            return f"cv{self._n}:{args[0]}/{args[1]}/{args[2]}"
        if fn == "schCreateWire":
            return "wire"
        if fn == "schCheck":
            return [0, 0]
        return None

    def close(self) -> None:
        self.closed = True

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]

    def of(self, fn: str) -> list[tuple[Any, ...]]:
        return [a for f, a in self.calls if f == fn]


def _backend(sess: FakeSession) -> vt.VirtuosoBackend:
    return vt.VirtuosoBackend(session_factory=lambda ctx: sess)


def _ctx(tmp_path: Path, **settings: Any) -> BackendContext:
    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", settings=settings)


def test_parse_cellview() -> None:
    assert str(parse_cellview("lib", "c", None, "layout")) == "lib/c/layout"
    assert str(parse_cellview("lib/x/maskLayout", "c", None, "layout")) == "lib/c/maskLayout"
    assert str(parse_cellview("", "c", "dl", "layout")) == "dl/c/layout"
    with pytest.raises(ValueError):
        parse_cellview("a/b", "c", None, "layout")
    with pytest.raises(ValueError):
        parse_cellview("", "c", None, "layout")


def test_orientation() -> None:
    assert orientation(Transform()) == "R0"
    assert orientation(Transform(rotation=90, mirror_x=True)) == "MXR90"
    assert orientation(Transform(rotation=180, mirror_x=True)) == "MY"


def test_capabilities() -> None:
    caps = vt.VirtuosoBackend().capabilities()
    assert set(caps) == {
        "layout.create_cell", "layout.add_shapes", "layout.place_instance", "layout.export_gds",
        "layout.import_gds", "schematic.create", "netlist.export", "sim.run", "verify.drc",
        "verify.lvs",
    }  # fmt: skip


async def test_create_cell(tmp_path: Path) -> None:
    s = FakeSession()
    res = await _backend(s).handle(
        "layout.create_cell", CreateCellRequest(layout_path="mylib", cell="top"), _ctx(tmp_path)
    )
    assert res.ok
    assert s.calls[0] == ("ddGetObj", ("mylib", "top", "layout"))
    assert s.of("dbOpenCellViewByType") == [("mylib", "top", "layout", "maskLayout", "w")]
    assert s.names()[-2:] == ["dbSave", "dbClose"]
    assert s.closed


async def test_create_cell_existing_left_alone(tmp_path: Path) -> None:
    s = FakeSession({"ddGetObj": "obj"})
    res = await _backend(s).handle(
        "layout.create_cell", CreateCellRequest(layout_path="mylib", cell="top"), _ctx(tmp_path)
    )
    assert res.ok and "dbOpenCellViewByType" not in s.names()


async def test_add_shapes_converts_dbu(tmp_path: Path) -> None:
    s = FakeSession({"techGetDBUPerUU": 2000})
    shapes = [
        Box(layer=Layer(layer=1), x1=2000, y1=0, x2=0, y2=1000),
        Polygon(
            layer=Layer(layer=1), points=[Point(x=0, y=0), Point(x=2000, y=0), Point(x=0, y=4000)]
        ),
        GPath(
            layer=Layer(layer=2, datatype=5),
            points=[Point(x=0, y=0), Point(x=1000, y=0)],
            width=200,
        ),
        Label(layer=Layer(layer=1), text="vdd", x=1000, y=1000),
    ]
    res = await _backend(s).handle(
        "layout.add_shapes",
        AddShapesRequest(layout_path="lib/old/maskLayout", cell="top", shapes=shapes),
        _ctx(tmp_path, layer_map=LMAP),
    )
    assert res.ok and res.added == 4  # type: ignore[attr-defined]
    cv = "cv1:lib/top/maskLayout"
    assert s.of("dbOpenCellViewByType") == [("lib", "top", "maskLayout", "maskLayout", "a")]
    assert s.of("dbCreateRect") == [(cv, ["M1", "drawing"], [[0.0, 0.0], [1.0, 0.5]])]
    assert s.of("dbCreatePolygon")[0][2] == [[0.0, 0.0], [1.0, 0.0], [0.0, 2.0]]
    assert s.of("dbCreatePath") == [(cv, ["M2", "pin"], [[0.0, 0.0], [0.5, 0.0]], 0.1)]
    assert s.of("dbCreateLabel")[0][2:4] == ([0.5, 0.5], "vdd")
    assert s.names()[-2:] == ["dbSave", "dbClose"]


async def test_add_shapes_unmapped_layer_touches_nothing(tmp_path: Path) -> None:
    s = FakeSession()
    res = await _backend(s).handle(
        "layout.add_shapes",
        AddShapesRequest(
            layout_path="lib",
            cell="top",
            shapes=[Box(layer=Layer(layer=9), x1=0, y1=0, x2=1, y2=1)],
        ),
        _ctx(tmp_path, layer_map=LMAP),
    )
    assert not res.ok and "layer 9/0" in res.messages[0]
    assert s.calls == []


async def test_place_instance(tmp_path: Path) -> None:
    s = FakeSession()
    inst = Instance(
        cell="nch", name="I0", transform=Transform(dx=1000, dy=2000, rotation=90, mirror_x=True)
    )
    res = await _backend(s).handle(
        "layout.place_instance",
        PlaceInstanceRequest(layout_path="lib", cell="top", instance=inst),
        _ctx(tmp_path),
    )
    assert res.ok
    assert s.of("dbOpenCellViewByType") == [
        ("lib", "top", "layout", "maskLayout", "a"),
        ("lib", "nch", "layout", None, "r"),
    ]
    assert s.of("dbCreateInst") == [
        ("cv1:lib/top/layout", "cv2:lib/nch/layout", "I0", [1.0, 2.0], "MXR90")
    ]


async def test_skill_error_is_failed_result(tmp_path: Path) -> None:
    s = FakeSession({"dbOpenCellViewByType": None})
    res = await _backend(s).handle(
        "layout.create_cell", CreateCellRequest(layout_path="lib", cell="t"), _ctx(tmp_path)
    )
    assert not res.ok and "cannot open lib/t/layout" in res.messages[0]
    assert s.closed


def _inv() -> Netlist:
    return Netlist.from_spice((FIX / "inv.spice").read_text())


SYMS = {
    "pmos": {
        "lib": "pdk",
        "cell": "pfet",
        "pin_offsets": {"D": [0, 1], "G": [-1, 0], "S": [0, -1], "B": [1, 0]},
    },
    "nmos": {
        "lib": "pdk",
        "cell": "nfet",
        "pin_offsets": {"D": [0, 1], "G": [-1, 0], "S": [0, -1], "B": [1, 0]},
    },
}


async def test_schematic_create(tmp_path: Path) -> None:
    s = FakeSession()
    res = await _backend(s).handle(
        "schematic.create",
        SchematicCreateRequest(name="inv", netlist=_inv(), out_path="dl"),
        _ctx(tmp_path, symbol_map=SYMS, port_directions={"in": "input", "out": "output"}),
    )
    assert res.ok, res.messages
    assert s.of("dbOpenCellViewByType")[0] == ("dl", "inv", "schematic", "schematic", "w")
    insts = s.of("schCreateInst")
    assert [(a[2], a[3], a[4]) for a in insts] == [("M1", [0, 0], "R0"), ("M2", [5.0, 0], "R0")]
    wires = s.of("schCreateWire")
    # 2 devices x 4 terminals + 4 ports
    assert len(wires) == 12
    assert wires[0][3] == [[0.0, 1.0], [0.5, 1.0]]  # M1.D stub
    assert wires[1][3] == [[-1.0, 0.0], [-1.5, 0.0]]  # M1.G stub leftwards
    labels = [a[3] for a in s.of("schCreateWireLabel")]
    assert labels[:4] == ["out", "in", "vdd", "vdd"]
    pins = s.of("schCreatePin")
    assert [(p[2], p[3]) for p in pins] == [
        ("in", "input"), ("out", "output"), ("vdd", "inputOutput"), ("vss", "inputOutput")
    ]  # fmt: skip
    names = s.names()
    assert names.index("schCheck") < names.index("dbSave") < len(names) - 1
    assert s.closed


async def test_schematic_queries_pin_when_no_offsets(tmp_path: Path) -> None:
    s = FakeSession({"evalstring": [0.5, 0.25]})
    syms = {k: {"lib": "pdk", "cell": "x"} for k in ("pmos", "nmos")}
    res = await _backend(s).handle(
        "schematic.create",
        SchematicCreateRequest(name="inv", netlist=_inv()),
        _ctx(tmp_path, symbol_map=syms, default_lib="dl"),
    )
    assert res.ok
    assert 'dbOpenCellViewByType("pdk" "x" "symbol" nil "r")' in s.of("evalstring")[0][0]


async def test_schematic_unmapped_device_and_check_errors(tmp_path: Path) -> None:
    s = FakeSession()
    res = await _backend(s).handle(
        "schematic.create",
        SchematicCreateRequest(name="inv", netlist=_inv(), out_path="dl"),
        _ctx(tmp_path),
    )
    assert not res.ok and "no symbol for device M1" in res.messages[0]
    assert s.calls == []

    s2 = FakeSession({"schCheck": [3, 0]})
    res = await _backend(s2).handle(
        "schematic.create",
        SchematicCreateRequest(name="inv", netlist=_inv(), out_path="dl"),
        _ctx(tmp_path, symbol_map=SYMS),
    )
    assert not res.ok and "schCheck: 3 error" in res.messages[-1]
    assert "dbSave" in s2.names()


class ToolRecorder:
    def __init__(self, tmp: Path, produce: str | None = None, rc: int = 0) -> None:
        self.calls: list[dict[str, Any]] = []
        self.produce, self.rc, self.tmp = produce, rc, tmp

    async def __call__(self, argv: list[str], **kw: Any) -> ToolResult:
        self.calls.append({"argv": list(argv), **kw})
        if self.produce:
            Path(self.produce).parent.mkdir(parents=True, exist_ok=True)
            Path(self.produce).write_text("data")
        return ToolResult(argv=list(argv), returncode=self.rc)


async def test_export_gds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = ToolRecorder(tmp_path, produce=str(tmp_path / "run" / "top.gds"))
    monkeypatch.setattr("aicdo.core.runner.run_tool", rec)
    cds = tmp_path / "work"
    res = await vt.VirtuosoBackend().handle(
        "layout.export_gds",
        ExportLayoutRequest(layout_path="mylib", cell="top"),
        _ctx(
            tmp_path, cds_lib_dir=str(cds), stream_layer_map="/m/map", strmout_binary="/x/strmout"
        ),
    )
    assert res.ok and res.artifacts[0].kind == "gds"
    c = rec.calls[0]
    assert c["argv"] == [
        "/x/strmout", "-library", "mylib", "-topCell", "top", "-view", "layout",
        "-strmFile", str(tmp_path / "run" / "top.gds"), "-layerMap", "/m/map",
        "-logFile", str(tmp_path / "run" / "strmout.run.log"),
    ]  # fmt: skip
    assert c["cwd"] == cds


async def test_export_gds_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("aicdo.core.runner.run_tool", ToolRecorder(tmp_path, rc=1))
    res = await vt.VirtuosoBackend().handle(
        "layout.export_gds", ExportLayoutRequest(layout_path="l", cell="c"), _ctx(tmp_path)
    )
    assert not res.ok and "exit code 1" in res.messages[0]


async def test_import_gds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = ToolRecorder(tmp_path)
    monkeypatch.setattr("aicdo.core.runner.run_tool", rec)
    res = await vt.VirtuosoBackend().handle(
        "layout.import_gds",
        ImportGdsRequest(gds_path="/g/a.gds", top_cell="top", layout_path="newlib"),
        _ctx(tmp_path, tech_lib="techlib"),
    )
    assert res.ok and res.top_cell == "top"  # type: ignore[attr-defined]
    assert rec.calls[0]["argv"] == [
        "strmin", "-library", "newlib", "-strmFile", "/g/a.gds", "-topCell", "top",
        "-attachTechFileOfLib", "techlib", "-logFile", str(tmp_path / "run" / "strmin.run.log"),
    ]  # fmt: skip
    assert rec.calls[0]["cwd"] == tmp_path


@pytest.mark.parametrize(
    ("fmt", "sim", "name"), [("cdl", "auCdl", "inv.cdl"), ("spice", "spectre", "inv.scs")]
)
async def test_netlist_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fmt: str, sim: str, name: str
) -> None:
    rundir = tmp_path / "run" / "si_inv"
    rec = ToolRecorder(tmp_path, produce=str(rundir / name))
    monkeypatch.setattr("aicdo.core.runner.run_tool", rec)
    res = await vt.VirtuosoBackend().handle(
        "netlist.export",
        NetlistExportRequest(source_path="dl/inv/schematic", format=fmt, out_path="out/inv.net"),
        _ctx(tmp_path, cds_lib_dir=str(tmp_path / "w"), si_binary="/x/si"),
    )
    assert res.ok, res.messages
    assert rec.calls[0]["argv"] == [
        "/x/si", "-batch", "-command", "nl", "-cdslib", str(tmp_path / "w" / "cds.lib"),
        "-rundir", str(rundir),
    ]  # fmt: skip
    env = (rundir / "si.env").read_text()
    assert f'simSimulator = "{sim}"' in env
    assert 'simLibName = "dl"' in env and 'simCellName = "inv"' in env
    assert f'hnlNetlistFileName = "{name}"' in env
    assert (tmp_path / "out" / "inv.net").read_text() == "data"
    assert res.artifacts[0].path == str(tmp_path / "out" / "inv.net")


async def test_probe_ok_and_failure(tmp_path: Path) -> None:
    s = FakeSession()
    res = await _backend(s).probe(_ctx(tmp_path))
    assert res.available and s.closed

    def boom(ctx: BackendContext) -> Any:
        raise SkillError("no server")

    res = await vt.VirtuosoBackend(session_factory=boom).probe(_ctx(tmp_path))
    assert not res.available and res.details["error"] == "no server"


async def test_probe_timeout(tmp_path: Path) -> None:
    import time

    def slow(ctx: BackendContext) -> Any:
        time.sleep(1)
        return FakeSession()

    res = await vt.VirtuosoBackend(session_factory=slow).probe(_ctx(tmp_path, probe_timeout=0.1))
    assert not res.available and "timed out" in res.details["error"]


async def test_probe_without_skillbridge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    res = await vt.VirtuosoBackend().probe(_ctx(tmp_path))
    assert not res.available and "skillbridge" in res.details["error"]
