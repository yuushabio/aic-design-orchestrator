from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.base import BackendContext, UnsupportedOperation
from aicdo.backends.klayout import KLayoutBackend
from aicdo.backends.klayout import backend as kb
from aicdo.backends.klayout.parsers import parse_lvs_log, parse_lvsdb, parse_lyrdb
from aicdo.backends.klayout.scripts import SCRIPT_OPS, build_script
from aicdo.core import runner as runner_mod
from aicdo.core.runner import ToolResult
from aicdo.ir.artifact import ArtifactKind
from aicdo.ir.geometry import Box, Instance, Label, Layer, Point, Polygon, Transform
from aicdo.ops.catalogue import (
    AddShapesRequest,
    CreateCellRequest,
    DrcRequest,
    ExportLayoutRequest,
    ImportGdsRequest,
    LvsRequest,
    PexRequest,
    PlaceInstanceRequest,
    ScreenshotRequest,
)

FIX = Path(__file__).parent.parent / "fixtures" / "klayout"


class FakeRun:
    """Stand-in for run_tool: records argv, writes canned output files."""

    def __init__(self, result: dict[str, Any] | None = None, returncode: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.result = result if result is not None else {"ok": True}
        self.returncode = returncode
        self.files: dict[str, str] = {}  # -rd variable name -> content to write

    async def __call__(self, argv: Any, **kw: Any) -> ToolResult:
        argv = list(argv)
        self.calls.append(argv)
        rd = dict(a.split("=", 1) for i, a in enumerate(argv) if i and argv[i - 1] == "-rd")
        if "result" in rd and self.returncode == 0:
            Path(rd["result"]).write_text(json.dumps(self.result))
        for var, content in self.files.items():
            if var.startswith("_"):
                continue
            Path(rd[var]).write_text(content)
        if kw.get("log_path"):
            Path(kw["log_path"]).write_text(self.files.get("_log", ""))
        return ToolResult(argv=argv, returncode=self.returncode)


@pytest.fixture
def ctx(tmp_path: Path) -> BackendContext:
    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "run")


def patch_run(monkeypatch: pytest.MonkeyPatch, fake: FakeRun) -> FakeRun:
    monkeypatch.setattr(runner_mod, "run_tool", fake)
    return fake


def rd_vars(argv: list[str]) -> dict[str, str]:
    return dict(a.split("=", 1) for i, a in enumerate(argv) if i and argv[i - 1] == "-rd")


# ---------------------------------------------------------------- scripts / argv


@pytest.mark.parametrize("op", SCRIPT_OPS)
def test_scripts_compile(op: str) -> None:
    src = build_script(op)
    compile(src, op, "exec")
    assert "import pya" in src and "main()" in src


def test_unknown_script() -> None:
    with pytest.raises(KeyError):
        build_script("layout.nope")


def test_argv_building() -> None:
    argv = kb.build_script_argv("kl", Path("/s.py"), {"a": "1", "b": "x y"})
    assert argv == ["kl", "-b", "-nc", "-zz", "-r", "/s.py", "-rd", "a=1", "-rd", "b=x y"]


def test_drc_variables(tmp_path: Path) -> None:
    deck_dir = tmp_path / "drc"
    (deck_dir / "rule_decks").mkdir(parents=True)
    (deck_dir / "rule_decks" / "sg13g2_tech_default.json").write_text("{}")
    v = kb.drc_variables(
        deck_dir / "d.drc", "/l.gds", "TOP", Path("/r.lyrdb"), Path("/l.log"), 4, {"density": True}
    )
    assert v["input"] == "/l.gds" and v["topcell"] == "TOP" and v["threads"] == "4"
    assert v["report"] == "/r.lyrdb" and v["density"] == "True" and v["run_mode"] == "deep"
    assert v["drc_json"].endswith("sg13g2_tech_default.json")


def test_lvs_variables() -> None:
    v = kb.lvs_variables("/l.gds", None, "/n.cdl", Path("/r"), Path("/l"), Path("/e"))
    assert v["schematic"] == "/n.cdl" and "topcell" not in v and v["run_mode"] == "flat"


# ---------------------------------------------------------------- parsers


def test_parse_lyrdb() -> None:
    assert parse_lyrdb(FIX / "drc_two_cats.lyrdb") == {"M1.a": 2, "M1.b": 1}
    assert parse_lyrdb(FIX / "drc_clean.lyrdb") == {}


def test_parse_lvs() -> None:
    assert parse_lvsdb(FIX / "lvs_match.lvsdb") is True
    assert parse_lvsdb(FIX / "lvs_mismatch.lvsdb") is False
    assert parse_lvs_log((FIX / "lvs_match.log").read_text()) is True
    assert parse_lvs_log((FIX / "lvs_mismatch.log").read_text()) is False
    assert parse_lvs_log("nothing") is None


# ---------------------------------------------------------------- backend


def test_capabilities() -> None:
    caps = KLayoutBackend().capabilities()
    assert {"layout.screenshot", "verify.drc", "verify.lvs", "layout.export_oasis"} <= set(caps)
    assert KLayoutBackend().supports("layout.create_cell")


async def test_unsupported(ctx: BackendContext) -> None:
    with pytest.raises(UnsupportedOperation, match="verify.pex"):
        await KLayoutBackend().handle("verify.pex", PexRequest(layout_path="x"), ctx)


async def test_probe(monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path) -> None:
    seen: list[Any] = []

    async def fake_probe(binary: str, args: Any = (), regex: str = "", timeout: float = 0) -> Any:
        seen.append((binary, list(args)))
        return runner_mod.VersionProbe("0.30.12")

    monkeypatch.setattr(runner_mod, "probe_version_detail", fake_probe)
    monkeypatch.setattr("aicdo.core.binaries.probe_version_detail", fake_probe)
    mykl = tmp_path / "mykl"
    mykl.write_text("#!/bin/sh\n")
    mykl.chmod(0o755)
    ctx.settings["binary"] = str(mykl)
    r = await KLayoutBackend().probe(ctx)
    assert r.available and r.version == "0.30.12"
    assert seen == [(str(mykl), ["-b", "-v"])]


async def test_probe_unavailable_has_reason(ctx: BackendContext) -> None:
    ctx.settings["binary"] = "/no/such/klayout"
    r = await KLayoutBackend().probe(ctx)
    assert not r.available and "[backends.klayout] binary" in r.reason


async def test_import_gds(monkeypatch: pytest.MonkeyPatch, ctx: BackendContext) -> None:
    fake = patch_run(
        monkeypatch,
        FakeRun(
            {"ok": True, "cells": ["A", "T"], "top_cells": ["T"], "top_cell": "T", "dbu_um": 0.001}
        ),
    )
    res = await KLayoutBackend().handle(
        "layout.import_gds", ImportGdsRequest(gds_path="in.gds"), ctx
    )
    assert res.ok and res.cells == ["A", "T"] and res.top_cell == "T"  # type: ignore[attr-defined]
    argv = fake.calls[0]
    assert argv[:5] == ["klayout", "-b", "-nc", "-zz", "-r"]
    params = json.loads(Path(rd_vars(argv)["params"]).read_text())
    assert params == {"gds_path": str(ctx.project_root / "in.gds")}
    assert (ctx.run_dir / "layout_import_gds.py").is_file()


async def test_export_oasis_default_out(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext
) -> None:
    out = str(ctx.run_dir / "a.oas")
    fake = patch_run(monkeypatch, FakeRun({"ok": True, "written": out, "top_cells": ["T"]}))
    res = await KLayoutBackend().handle(
        "layout.export_oasis", ExportLayoutRequest(layout_path="/abs/a.gds", cell="T"), ctx
    )
    params = json.loads(Path(rd_vars(fake.calls[0])["params"]).read_text())
    assert (
        params["out_path"] == out
        and params["cell"] == "T"
        and params["layout_path"] == "/abs/a.gds"
    )
    assert res.artifacts[0].kind == ArtifactKind.OASIS


async def test_shapes_and_instance_params(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext
) -> None:
    fake = patch_run(monkeypatch, FakeRun({"ok": True, "added": 3, "written": "/x.gds"}))
    shapes = [
        Box(layer=Layer(layer=8), x1=0, y1=0, x2=10, y2=10),
        Polygon(layer=Layer(layer=8), points=[Point(x=0, y=0), Point(x=1, y=0), Point(x=0, y=1)]),
        Label(layer=Layer(layer=8, datatype=2), text="a", x=1, y=2),
    ]
    res = await KLayoutBackend().handle(
        "layout.add_shapes", AddShapesRequest(layout_path="x.gds", cell="T", shapes=shapes), ctx
    )
    assert res.added == 3  # type: ignore[attr-defined]
    params = json.loads(Path(rd_vars(fake.calls[0])["params"]).read_text())
    assert [s["kind"] for s in params["shapes"]] == ["box", "polygon", "label"]

    inst = Instance(cell="C", transform=Transform(dx=5, rotation=90, mirror_x=True))
    await KLayoutBackend().handle(
        "layout.place_instance",
        PlaceInstanceRequest(layout_path="x.gds", cell="T", instance=inst),
        ctx,
    )
    params = json.loads(Path(rd_vars(fake.calls[1])["params"]).read_text())
    assert params["instance"]["transform"] == {"dx": 5, "dy": 0, "rotation": 90, "mirror_x": True}


async def test_create_cell_failure(monkeypatch: pytest.MonkeyPatch, ctx: BackendContext) -> None:
    patch_run(monkeypatch, FakeRun({"ok": False, "error": "RuntimeError: exists"}, returncode=1))
    res = await KLayoutBackend().handle(
        "layout.create_cell", CreateCellRequest(layout_path="x.gds", cell="T"), ctx
    )
    assert not res.ok and "klayout failed" in res.messages[0]


async def test_screenshot_uses_pdk_lyp(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    root = tmp_path / "pdk"
    lyp = root / "libs.tech/klayout/tech/sg13g2.lyp"
    lyp.parent.mkdir(parents=True)
    lyp.write_text("<x/>")
    ctx.pdk, ctx.pdk_root = "ihp-sg13g2", str(root)
    fake = patch_run(monkeypatch, FakeRun({"ok": True, "written": str(ctx.run_dir / "a.png")}))
    res = await KLayoutBackend().handle(
        "layout.screenshot", ScreenshotRequest(layout_path="a.gds", width=200, height=100), ctx
    )
    params = json.loads(Path(rd_vars(fake.calls[0])["params"]).read_text())
    assert params["layer_properties"] == str(lyp) and params["width"] == 200
    assert res.artifacts[0].kind == ArtifactKind.PNG


def _pdk_with_decks(tmp_path: Path) -> Path:
    root = tmp_path / "pdk"
    for rel in (
        "libs.tech/klayout/tech/drc/ihp-sg13g2.drc",
        "libs.tech/klayout/tech/lvs/sg13g2.lvs",
    ):
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("# deck")
    return root


async def test_drc(monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path) -> None:
    ctx.pdk, ctx.pdk_root = "ihp-sg13g2", str(_pdk_with_decks(tmp_path))
    fake = FakeRun()
    fake.files = {"report": (FIX / "drc_two_cats.lyrdb").read_text()}
    patch_run(monkeypatch, fake)
    res = await KLayoutBackend().handle(
        "verify.drc", DrcRequest(layout_path="a.gds", cell="T"), ctx
    )
    # violations are the verdict of a completed run, not a failed job
    assert res.ok and res.violations == 3  # type: ignore[attr-defined]
    assert "M1.a: 2" in res.messages
    assert res.artifacts[0].kind == ArtifactKind.DRC_REPORT
    argv = fake.calls[0]
    assert argv[5].endswith("drc/ihp-sg13g2.drc")
    v = rd_vars(argv)
    assert v["topcell"] == "T" and v["input"] == str(ctx.project_root / "a.gds")


async def test_drc_clean_and_failures(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    ctx.pdk, ctx.pdk_root = "ihp-sg13g2", str(_pdk_with_decks(tmp_path))
    fake = FakeRun()
    fake.files = {"report": (FIX / "drc_clean.lyrdb").read_text()}
    patch_run(monkeypatch, fake)
    res = await KLayoutBackend().handle("verify.drc", DrcRequest(layout_path="a.gds"), ctx)
    assert res.ok and res.violations == 0  # type: ignore[attr-defined]

    patch_run(monkeypatch, FakeRun(returncode=2))
    res = await KLayoutBackend().handle("verify.drc", DrcRequest(layout_path="a.gds"), ctx)
    assert not res.ok and res.violations is None  # type: ignore[attr-defined]

    ctx.pdk = None
    res = await KLayoutBackend().handle("verify.drc", DrcRequest(layout_path="a.gds"), ctx)
    assert not res.ok and "no PDK" in res.messages[0]


@pytest.mark.parametrize(
    ("log", "db", "match"),
    [
        ("lvs_match.log", "lvs_match.lvsdb", True),
        ("lvs_mismatch.log", "lvs_mismatch.lvsdb", False),
    ],
)
async def test_lvs(
    monkeypatch: pytest.MonkeyPatch,
    ctx: BackendContext,
    tmp_path: Path,
    log: str,
    db: str,
    match: bool,
) -> None:
    ctx.pdk, ctx.pdk_root = "ihp-sg13g2", str(_pdk_with_decks(tmp_path))
    net = tmp_path / "n.cdl"
    net.write_text(".SUBCKT T\n.ENDS\n")
    fake = FakeRun()
    fake.files = {"report": (FIX / db).read_text(), "_log": (FIX / log).read_text()}
    patch_run(monkeypatch, fake)
    res = await KLayoutBackend().handle(
        "verify.lvs", LvsRequest(layout_path="a.gds", netlist_path=str(net), cell="T"), ctx
    )
    assert res.ok and res.match is match  # type: ignore[attr-defined]
    assert res.artifacts[0].kind == ArtifactKind.LVS_REPORT
    assert rd_vars(fake.calls[0])["schematic"] == str(net)


@pytest.mark.parametrize(("log", "ok", "match"), [
    ("lvs_mismatch.log", True, False),  # the sky130 deck exits 1 after "Netlists don't match"
    ("lvs_match.log", False, None),  # a failed run is never reported as a match
])  # fmt: skip
async def test_lvs_nonzero_exit_with_a_stated_mismatch(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path,
    log: str, ok: bool, match: bool | None,
) -> None:  # fmt: skip
    ctx.pdk, ctx.pdk_root = "ihp-sg13g2", str(_pdk_with_decks(tmp_path))
    net = tmp_path / "n.cdl"
    net.write_text(".SUBCKT T\n.ENDS\n")
    fake = FakeRun(returncode=1)
    fake.files = {
        "report": (FIX / "lvs_mismatch.lvsdb").read_text(),
        "_log": (FIX / log).read_text(),
    }
    patch_run(monkeypatch, fake)
    res = await KLayoutBackend().handle(
        "verify.lvs", LvsRequest(layout_path="a.gds", netlist_path=str(net), cell="T"), ctx
    )
    assert res.ok is ok and getattr(res, "match", None) is match


async def test_lvs_missing_netlist(ctx: BackendContext, tmp_path: Path) -> None:
    ctx.pdk, ctx.pdk_root = "ihp-sg13g2", str(_pdk_with_decks(tmp_path))
    res = await KLayoutBackend().handle(
        "verify.lvs", LvsRequest(layout_path="a.gds", netlist_path="nope.cdl"), ctx
    )
    assert not res.ok and "netlist not found" in res.messages[0]


_OTA = ".subckt ota5t a b\nXM1 a b vss vss nmos\n.ends ota5t\n"


def test_resolve_schematic_top() -> None:
    two = _OTA + ".subckt other a\n.ends other\n"
    assert kb.resolve_schematic_top(_OTA, "aicdo_ota_ho", None) == "ota5t"
    assert kb.resolve_schematic_top(two, "aicdo_ota_ho", "ota5t") == "ota5t"  # request top
    assert kb.resolve_schematic_top(two, "aicdo_ota_ho", None) == "other"  # last
    assert kb.resolve_schematic_top(two, "OTA5T", "other") == "ota5t"  # layout top is a subckt
    assert kb.resolve_schematic_top(two, "x", "nope") is None
    assert kb.resolve_schematic_top("M1 a b c d nmos\n", "x", None) is None


def test_rename_subckt() -> None:
    out = kb.rename_subckt(_OTA + ".subckt ota5t2 a\n.ends ota5t2\n", "ota5t", "top_x")
    assert ".subckt top_x a b" in out and ".ends top_x\n" in out
    assert "ota5t2" in out and "XM1 a b" in out


async def test_lvs_maps_layout_top(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    ctx.pdk, ctx.pdk_root = "ihp-sg13g2", str(_pdk_with_decks(tmp_path))
    net = tmp_path / "n.spice"
    net.write_text(_OTA)
    fake = FakeRun()
    fake.files = {
        "report": (FIX / "lvs_match.lvsdb").read_text(),
        "_log": (FIX / "lvs_match.log").read_text(),
    }
    patch_run(monkeypatch, fake)
    res = await KLayoutBackend().handle(
        "verify.lvs",
        LvsRequest(layout_path="a.gds", netlist_path=str(net), cell="aicdo_ota_ho"),
        ctx,
    )
    assert res.ok
    assert "LVS: layout top aicdo_ota_ho compared as schematic top ota5t" in res.messages
    v = rd_vars(fake.calls[0])
    assert v["schematic"] != str(net) and v["topcell"] == "aicdo_ota_ho"
    assert ".subckt aicdo_ota_ho a b" in Path(v["schematic"]).read_text()
    assert net.read_text() == _OTA  # the original is untouched


async def test_lvs_top_options(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    ctx.pdk, ctx.pdk_root = "ihp-sg13g2", str(_pdk_with_decks(tmp_path))
    net = tmp_path / "n.spice"
    net.write_text(_OTA + ".subckt other a\n.ends other\n")
    fake = FakeRun()
    fake.files = {
        "report": (FIX / "lvs_match.lvsdb").read_text(),
        "_log": (FIX / "lvs_match.log").read_text(),
    }
    patch_run(monkeypatch, fake)
    req = LvsRequest(
        layout_path="a.gds",
        netlist_path=str(net),
        options={"layout_top": "LTOP", "schematic_top": "ota5t"},
    )
    res = await KLayoutBackend().handle("verify.lvs", req, ctx)
    assert "LVS: layout top LTOP compared as schematic top ota5t" in res.messages
    v = rd_vars(fake.calls[0])
    assert v["topcell"] == "LTOP" and ".subckt LTOP a b" in Path(v["schematic"]).read_text()


# ---------------------------------------------------------------- m on a subcircuit call (LVS)

_CELL_M = (
    ".subckt cell d1 d2 g s b\n"
    "XM1 d1 g s b sg13_lv_nmos w=2u l=0.5u ng=2 m=1\n"
    "XM2 d2 g s b sg13_lv_nmos w=2u l=0.5u ng=2 m=1\n"
    ".ends\n"
)


async def _lvs_reference(
    monkeypatch: pytest.MonkeyPatch,
    ctx: BackendContext,
    tmp_path: Path,
    text: str,
    **opts: Any,
) -> tuple[Any, FakeRun, Path]:
    ctx.pdk, ctx.pdk_root = "ihp-sg13g2", str(_pdk_with_decks(tmp_path))
    net = tmp_path / "ref.sp"
    net.write_text(text)
    fake = FakeRun()
    fake.files = {
        "report": (FIX / "lvs_match.lvsdb").read_text(),
        "_log": (FIX / "lvs_match.log").read_text(),
    }
    patch_run(monkeypatch, fake)
    res = await KLayoutBackend().handle(
        "verify.lvs",
        LvsRequest(layout_path="a.gds", netlist_path=str(net), cell="top", **opts),
        ctx,
    )
    return res, fake, net


def _top(call: str) -> str:
    return _CELL_M + f".subckt top d1 d2 g s b\n{call}\n.ends\n"


async def test_lvs_applies_m_of_a_call_to_the_devices(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    text = _top("X1 d1 d2 g s b cell m=3")
    res, fake, net = await _lvs_reference(monkeypatch, ctx, tmp_path, text)
    assert res.ok and res.match is True
    schematic = Path(rd_vars(fake.calls[0])["schematic"])
    body = schematic.read_text().lower()
    assert schematic != net and net.read_text() == text  # a copy; the original is untouched
    assert ".subckt cell" not in body and "x1 " not in body  # hierarchy flattened
    assert body.count("m=3") == 2 and "m=1" not in body  # each device once, not 3*3
    assert "mx1.m1 d1 g s b sg13_lv_nmos" in body  # and written as the PDK's M cards
    assert any(
        "m of 1 subcircuit call(s) applied" in m and "X1 (cell) m=3" in m for m in res.messages
    )


async def test_lvs_nested_m_multiplies_through_the_levels(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    text = (
        _CELL_M
        + ".subckt mid d1 d2 g s b\nXC d1 d2 g s b cell m=2\n.ends\n"
        + ".subckt top d1 d2 g s b\nXB d1 d2 g s b mid m=3\n.ends\n"
    )
    _, fake, _ = await _lvs_reference(monkeypatch, ctx, tmp_path, text)
    assert Path(rd_vars(fake.calls[0])["schematic"]).read_text().lower().count("m=6") == 2


async def test_lvs_pass_through_m_is_counted_once(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    text = (
        ".subckt cell d1 d2 g s b m=1\n"
        "XM1 d1 g s b sg13_lv_nmos w=2u l=0.5u ng=2 m=m\n"
        "XM2 d2 g s b sg13_lv_nmos w=2u l=0.5u ng=2 m=m\n.ends\n"
        ".subckt top d1 d2 g s b\nX1 d1 d2 g s b cell m=3\n.ends\n"
    )
    _, fake, _ = await _lvs_reference(monkeypatch, ctx, tmp_path, text)
    assert Path(rd_vars(fake.calls[0])["schematic"]).read_text().lower().count("m=3") == 2


async def test_lvs_resistor_and_capacitor_get_m(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    text = (
        ".subckt blk a b c vss\nXR1 a b vss rppd w=1u l=5u m=1\n"
        "XC1 b c cap_cmim w=10u l=10u m=1\n.ends\n"
        ".subckt top a b c vss\nX1 a b c vss blk m=2\n.ends\n"
    )
    res, fake, _ = await _lvs_reference(monkeypatch, ctx, tmp_path, text)
    body = Path(rd_vars(fake.calls[0])["schematic"]).read_text().lower()
    assert "rx1.r1 a b vss rppd" in body and "cx1.c1 b c cap_cmim" in body
    assert body.count("m=2") == 2


async def test_lvs_reference_without_a_multiplied_call_is_passed_on_as_it_is(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    for call in ("X1 d1 d2 g s b cell m=1", "X1 d1 d2 g s b cell"):
        text = _top(call)
        res, fake, net = await _lvs_reference(monkeypatch, ctx, tmp_path, text)
        assert res.ok and not any("applied" in m for m in res.messages)
        # only the X -> M card rewrite of the PDK devices happens: the hierarchy stays
        body = Path(rd_vars(fake.calls[0])["schematic"]).read_text()
        assert ".subckt cell" in body and call in body


@pytest.mark.parametrize(
    ("call", "why"),
    [
        ("X1 d1 d2 g s b nodef m=2", "does not define"),  # no definition in the reference
        ("X1 d1 d2 g s b cell m=1.5", "not a positive integer"),
        ("X1 d1 d2 g s b cell m=n", "not a positive integer"),
    ],
)
async def test_lvs_refuses_an_m_it_cannot_apply(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path, call: str, why: str
) -> None:
    res, fake, _ = await _lvs_reference(monkeypatch, ctx, tmp_path, _top(call))
    assert not res.ok and res.match is None
    assert "cannot apply the multiplier m of the reference" in res.messages[-1]
    assert "X1" in res.messages[-1] and why in res.messages[-1]
    assert not fake.calls  # KLayout never ran against a wrong reference


async def test_lvs_m_on_a_device_call_is_left_alone(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    text = ".subckt top d g s b\nXM1 d g s b sg13_lv_nmos w=2u l=0.5u ng=2 m=3\n.ends\n"
    res, fake, _ = await _lvs_reference(monkeypatch, ctx, tmp_path, text)
    assert res.ok and not any("applied" in m for m in res.messages)


async def test_lvs_m_applied_after_the_top_is_renamed(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    res, fake, _ = await _lvs_reference(
        monkeypatch, ctx, tmp_path, _top("X1 d1 d2 g s b cell m=3"), options={"layout_top": "LT"}
    )
    body = Path(rd_vars(fake.calls[0])["schematic"]).read_text()
    assert ".subckt LT d1 d2 g s b" in body and body.lower().count("m=3") == 2
    assert "LVS: layout top LT compared as schematic top top" in res.messages
