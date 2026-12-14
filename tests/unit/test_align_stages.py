"""ALIGN stage helpers: topology parsing, .errors, model mapping, binary/home discovery."""

from __future__ import annotations

import json
import stat
import struct
import sys
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.align import AlignBackend, mapping, postprocess, tooling
from aicdo.backends.align import constraints as cmap
from aicdo.backends.base import BackendContext
from aicdo.ir.cellspec import Constraints, SymmetricNets
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import Netlist, parse_spice
from aicdo.ops.catalogue import (
    ImportGdsRequest,
    LayoutCheckRequest,
    LayoutCheckResult,
    NetlistAnalyzeRequest,
    NetlistAnalyzeResult,
)

FIX = Path(__file__).parent.parent / "fixtures" / "align"
OTA_IHP = parse_spice((FIX / "ota_ihp.sp").read_text()).subckts[0]


# ---------------------------------------------------------------- const.json -> Constraints


def test_from_align_ota() -> None:
    got = cmap.read_const_json(FIX / "topology_ota.const.json", OTA_IHP)
    assert {(p.a, p.b) for p in got.symmetry_pairs} == {("mn2", "mn3"), ("mp4", "mp5")}
    assert {tuple(g.devices) for g in got.matching_groups} == {("mp4", "mp5"), ("mn2", "mn3")}
    assert got.symmetric_nets == [SymmetricNets(net_a="VIN", net_b="VIP", axis="vertical")]
    assert all(p.axis == "vertical" for p in got.symmetry_pairs)


def test_from_align_telescopic() -> None:
    got = cmap.read_const_json(FIX / "topology_telescopic.const.json")
    pairs = {(p.a, p.b) for p in got.symmetry_pairs}
    assert pairs == {("M10", "M9"), ("M3", "M4"), ("M5", "M6"), ("M7", "M8")}
    assert len(got.symmetric_nets) == 4
    assert {n.net_a for n in got.symmetric_nets} == {"NET012", "NET014", "VINN", "VOUTN"}
    assert len(got.matching_groups) == 5


def test_from_align_other_constraints() -> None:
    items: list[dict[str, Any]] = [
        {"constraint": "GroupBlocks", "instance_name": "G1", "instances": ["A", "B"],
         "generator": {"name": "MOS", "parameters": {"pattern": "cc"}}},
        {"constraint": "GroupBlocks", "instance_name": "G2", "instances": ["C", "D"]},
        {"constraint": "SymmetricBlocks", "pairs": [["G1", "G2"], ["E"]], "direction": "H"},
        {"constraint": "Order", "instances": ["A", "B", "C"], "direction": "right_to_left"},
        {"constraint": "Order", "instances": ["A", "B"], "direction": "vertical"},
        {"constraint": "Align", "instances": ["A", "B"], "line": "h_bottom"},
        {"constraint": "Align", "instances": ["A", "B"], "line": "h_any"},
        {"constraint": "AlignInOrder", "instances": ["C", "D"], "line": "center",
         "direction": "horizontal"},
        {"constraint": "AspectRatio", "ratio_low": 0.9, "ratio_high": 1.1},
        {"constraint": "Boundary", "max_width": 20, "max_height": 10},
        {"constraint": "PowerPorts", "ports": ["VDD"]},
    ]  # fmt: skip
    got = cmap.from_align(items)
    assert got.matching_groups[0].style.value == "common_centroid"
    assert [(p.a, p.b, p.axis) for p in got.symmetry_pairs] == [
        ("A", "C", "horizontal"), ("B", "D", "horizontal"), ("E", "E", "horizontal"),
    ]  # fmt: skip
    assert [o.devices for o in got.ordering] == [
        ["C", "B", "A"], ["A", "B"], ["C", "D"],
    ]  # fmt: skip
    assert [o.direction for o in got.ordering] == [
        "left_to_right",
        "bottom_to_top",
        "left_to_right",
    ]
    assert [(a.devices, a.edge) for a in got.alignment] == [
        (["A", "B"], "bottom"), (["C", "D"], "center_y"),
    ]  # fmt: skip
    assert got.aspect_ratio == pytest.approx(1.0)
    assert got.aspect_tolerance == pytest.approx(0.1)
    assert got.boundary is not None and (got.boundary.width_um, got.boundary.height_um) == (20, 10)


def test_symmetric_nets_translate_back() -> None:
    c = Constraints(symmetric_nets=[SymmetricNets(net_a="vin", net_b="vip")])
    assert cmap.translate(c) == [
        {"constraint": "SymmetricNets", "net1": "VIN", "net2": "VIP", "direction": "V"}
    ]


def test_find_const_json(tmp_path: Path) -> None:
    (tmp_path / "ota.const.json").write_text("[]")
    assert cmap.find_const_json(tmp_path, "OTA") == tmp_path / "ota.const.json"
    assert cmap.find_const_json(tmp_path, "other") == tmp_path / "ota.const.json"
    (tmp_path / "x.const.json").write_text("[]")
    assert cmap.find_const_json(tmp_path, "other") is None


# ---------------------------------------------------------------- .errors


def test_parse_errors() -> None:
    summary = postprocess.read_errors(FIX / "routed.errors")
    assert summary.categories == {
        "short": 2, "open": 1, "different_width": 1, "drc": 3, "postprocessor": 1,
    }  # fmt: skip
    assert summary.total == 8
    assert summary.metrics() == {"errors": 8, "shorts": 2, "opens": 1, "drc_errors": 3}
    assert "2 short" in summary.text()
    assert postprocess.parse_errors("").total == 0


def _routed_run(tmp_path: Path) -> LayoutRef:
    pnr = tmp_path / "run" / "work" / "3_pnr"
    pnr.mkdir(parents=True)
    (pnr / "OTA_0.errors").write_text((FIX / "routed.errors").read_text())
    (tmp_path / "run" / "aicdo_align_run.json").write_text(
        json.dumps({"pdk_dir": "/x/Bulk65nm_Mock_PDK"})
    )
    return LayoutRef(kind="align_run", run_dir=str(tmp_path / "run"), cell="OTA")


async def test_layout_check_align_run(tmp_path: Path) -> None:
    ref = _routed_run(tmp_path)
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "r")
    res = await AlignBackend().handle("layout.check", LayoutCheckRequest(layout=ref), ctx)
    assert isinstance(res, LayoutCheckResult)
    assert res.ok and res.violations == 8  # violations are the verdict, not a failed job
    assert res.categories["short"] == 2 and res.categories["drc"] == 3
    assert any("mock PDK, not manufacturable" in m for m in res.messages)
    assert res.artifacts[0].path.endswith("OTA_0.errors")


async def test_layout_check_gds_ref_and_missing(tmp_path: Path) -> None:
    _routed_run(tmp_path)
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "r")
    gds = tmp_path / "run" / "work" / "OTA_0.gds"
    ref = LayoutRef(kind="gds", path=str(gds), cell="OTA_0")
    res = await AlignBackend().handle("layout.check", LayoutCheckRequest(layout=ref), ctx)
    assert isinstance(res, LayoutCheckResult) and res.violations == 8
    clean = tmp_path / "run" / "work" / "3_pnr" / "OTA_0.errors"
    clean.write_text("")
    res = await AlignBackend().handle("layout.check", LayoutCheckRequest(layout=ref), ctx)
    assert res.ok and isinstance(res, LayoutCheckResult) and res.violations == 0
    empty = LayoutRef(kind="gds", path=str(tmp_path / "nowhere" / "X.gds"))
    res = await AlignBackend().handle("layout.check", LayoutCheckRequest(layout=empty), ctx)
    assert not res.ok and "no ALIGN .errors" in res.messages[0]


# ---------------------------------------------------------------- GDS helpers + import


def _gds(cells: list[str], dbu_m: float = 1e-9) -> bytes:
    def rec(rtype: int, dtype: int, payload: bytes = b"") -> bytes:
        return struct.pack(">HBB", 4 + len(payload), rtype, dtype) + payload

    def real8(v: float) -> bytes:
        exp = 0
        while v >= 1:
            v /= 16
            exp += 1
        while v < 1 / 16:
            v *= 16
            exp -= 1
        return bytes([exp + 64]) + int(v * (1 << 56)).to_bytes(7, "big")

    out = rec(0, 2, struct.pack(">H", 600)) + rec(1, 2, bytes(24)) + rec(2, 6, b"lib\x00")
    out += rec(3, 5, real8(1e-3) + real8(dbu_m))
    for c in cells:
        name = c.encode() + (b"\x00" if len(c) % 2 else b"")
        out += rec(5, 2, bytes(24)) + rec(6, 6, name) + rec(7, 0)
    return out + rec(4, 0)


def test_gds_helpers(tmp_path: Path) -> None:
    f = tmp_path / "a.gds"
    f.write_bytes(_gds(["LEAF", "TOP"]))
    assert postprocess.gds_cells(f) == ["LEAF", "TOP"]
    assert postprocess.gds_dbu_um(f) == pytest.approx(1e-3)


async def test_import_gds_black_box(tmp_path: Path) -> None:
    src = tmp_path / "NAND.gds"
    src.write_bytes(_gds(["NAND2"]))
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "r")
    res = await AlignBackend().handle("layout.import_gds", ImportGdsRequest(gds_path=str(src)), ctx)
    assert res.ok, res.messages
    assert res.cells == ["NAND2"] and res.top_cell == "NAND2"  # type: ignore[attr-defined]
    assert (tmp_path / ".aicdo/align/blackbox/NAND.gds").is_file()  # file name = subckt name
    assert "blackbox_dir" in res.messages[0]
    bad = await AlignBackend().handle(
        "layout.import_gds", ImportGdsRequest(gds_path=str(src), top_cell="NOPE"), ctx
    )
    assert not bad.ok


def test_best_variant() -> None:
    dump = [
        "top",
        {},
        [["A_0", {"v": 1}], ["A_1", {"v": 2}]],
        {"A_0": {"cost": 5}, "A_1": {"cost": 2}},
    ]
    assert postprocess.best_variant(dump) == ("A_1", {"v": 2})
    assert postprocess.best_variant([]) is None


# ---------------------------------------------------------------- model mapping


def _mock_pdk(tmp_path: Path, nfin: bool = False) -> Path:
    pdk = tmp_path / "pdks" / "Fake_Mock_PDK"
    pdk.mkdir(parents=True)
    (pdk / "layers.json").write_text("{}")
    fin = "nfin=1 " if nfin else ""
    (pdk / "models.sp").write_text(
        f".model n nmos {fin}w=1 nf=1 l=1 m=1\n.model p pmos {fin}w=1 nf=1 l=1 m=1\n"
    )
    return pdk


def test_map_to_pdk_ihp(tmp_path: Path) -> None:
    text = (FIX / "ota_ihp.sp").read_text().replace("m=8", "m=8 mm_ok=1")
    out, msgs = mapping.map_to_pdk(text, _mock_pdk(tmp_path))
    nl = parse_spice(out).subckts[0]
    dev = {d.name: d for d in nl.devices}
    assert dev["mn1"].model == "n" and dev["mp4"].model == "p"
    assert dev["mn1"].params["nf"] == 2 and "ng" not in dev["mn1"].params
    assert "mm_ok" not in dev["mn1"].params and dev["mn1"].params["m"] == 8
    assert any("mm_ok" in m for m in msgs)
    assert "Fake_Mock_PDK: mock PDK, not manufacturable" in msgs


def test_map_to_pdk_finfet_adds_nfin(tmp_path: Path) -> None:
    out, msgs = mapping.map_to_pdk((FIX / "ota_ihp.sp").read_text(), _mock_pdk(tmp_path, True))
    params = parse_spice(out).subckts[0].devices[0].params
    assert params["nfin"] == 12  # 1 um / 67.5 nm clamped to the unit cell
    assert any("nfin" in m for m in msgs)


def test_map_to_pdk_native_names_untouched(tmp_path: Path) -> None:
    text = (FIX / "ota.sp").read_text()
    out, msgs = mapping.map_to_pdk(text, _mock_pdk(tmp_path, True))
    assert out == text
    assert msgs == ["Fake_Mock_PDK: mock PDK, not manufacturable"]


# ---------------------------------------------------------------- binary / home discovery


def _fake_pyenv(root: Path, real: Path) -> Path:
    """A pyenv whose `which` prints `real`, plus a shim for the tool."""
    (root / "bin").mkdir(parents=True)
    pyenv = root / "bin" / "pyenv"
    pyenv.write_text(f'#!/bin/sh\necho "{real}"\n')
    pyenv.chmod(pyenv.stat().st_mode | stat.S_IXUSR)
    shim = root / "shims" / "schematic2layout.py"
    shim.parent.mkdir(parents=True)
    shim.write_text("#!/usr/bin/env bash\nexec pyenv exec python\n")
    return shim


def test_resolve_pyenv_shim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = tmp_path / "versions" / "3.13" / "bin" / "schematic2layout.py"
    real.parent.mkdir(parents=True)
    real.write_text(f"#!{sys.executable}\nimport align\n")
    shim = _fake_pyenv(tmp_path / "pyenv", real)
    monkeypatch.delenv("PYENV_ROOT", raising=False)  # root comes from the shim's location
    monkeypatch.setenv("HOME", str(tmp_path / "nohome"))
    assert tooling.resolve_binary(str(shim)) == real.resolve()
    assert tooling.align_python(str(shim)) == sys.executable


def test_resolve_symlink(tmp_path: Path) -> None:
    real = tmp_path / "opt" / "venv" / "bin" / "schematic2layout.py"
    real.parent.mkdir(parents=True)
    real.write_text("#!/bin/sh\n")
    link = tmp_path / "bin" / "schematic2layout.py"
    link.parent.mkdir()
    link.symlink_to(real)
    assert tooling.resolve_binary(str(link)) == real.resolve()


def test_align_home_follows_shim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "tools" / "ALIGN-public"
    pdk = home / "pdks" / "Bulk65nm_Mock_PDK"
    pdk.mkdir(parents=True)
    (pdk / "layers.json").write_text("{}")
    real = tmp_path / "tools" / "venv" / "bin" / "schematic2layout.py"
    real.parent.mkdir(parents=True)
    real.write_text("#!/bin/sh\n")
    shim = _fake_pyenv(tmp_path / "pyenv", real)
    monkeypatch.setenv("PYENV_ROOT", str(tmp_path / "pyenv"))
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path, settings={"binary": str(shim)})
    assert AlignBackend.align_home(ctx) == home
    assert list(AlignBackend.available_pdks(ctx)) == ["Bulk65nm_Mock_PDK"]


def test_align_home_falls_back_to_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A shim target whose computed home has no pdks/ falls back to ~/Workspace/tools."""
    tools = tmp_path / "tools_home"
    (tools / "pdks" / "Bulk65nm_Mock_PDK").mkdir(parents=True)
    (tools / "pdks" / "Bulk65nm_Mock_PDK" / "layers.json").write_text("{}")
    monkeypatch.setattr(tooling, "TOOLS_HOME", tools)
    odd = tmp_path / "somewhere" / "else" / "schematic2layout.py"
    odd.parent.mkdir(parents=True)
    odd.write_text("#!/bin/sh\n")
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path, settings={"binary": str(odd)})
    assert AlignBackend.align_home(ctx) == tools
    assert "Bulk65nm_Mock_PDK" in AlignBackend.available_pdks(ctx)


# ---------------------------------------------------------------- analyze op + plugin


def _fake_align(tmp_path: Path, design_pdk: str = "ihp-sg13g2") -> BackendContext:
    """A fake schematic2layout.py that writes the topology const.json fixture."""
    home = tmp_path / "home"
    pdk = home / "pdks" / "Bulk65nm_Mock_PDK"
    pdk.mkdir(parents=True)
    (pdk / "layers.json").write_text("{}")
    (pdk / "models.sp").write_text(".model n nmos w=1 nf=1 l=1 m=1\n.model p pmos w=1 nf=1 l=1\n")
    fake = tmp_path / "schematic2layout.py"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import sys, shutil, pathlib\n"
        "a = sys.argv\n"
        "work = pathlib.Path(a[a.index('-w') + 1])\n"
        "top = a[a.index('-s') + 1]\n"
        "assert '--flow_stop' in a and a[a.index('--flow_stop') + 1] == '1_topology'\n"
        "(work / '1_topology').mkdir(parents=True)\n"
        f"shutil.copy({str(FIX / 'topology_ota.const.json')!r},"
        " work / '1_topology' / (top + '.const.json'))\n"
    )
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    return BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        pdk=design_pdk,
        settings={"binary": str(fake), "align_home": str(home)},
    )


async def test_analyze_op_ihp(tmp_path: Path) -> None:
    """ihp-sg13g2 resolves to the in-repo IHP ALIGN PDK: IHP names kept, ng -> nf, no mock note."""
    ctx = _fake_align(tmp_path)
    req = NetlistAnalyzeRequest(netlist_text=(FIX / "ota_ihp.sp").read_text())
    res = await AlignBackend().handle("netlist.analyze", req, ctx)
    assert isinstance(res, NetlistAnalyzeResult) and res.ok, res.messages
    assert res.constraints is not None
    assert {(p.a, p.b) for p in res.constraints.symmetry_pairs} == {("mn2", "mn3"), ("mp4", "mp5")}
    staged = tmp_path / "run" / "align_analyze" / "netlist" / "five_transistor_ota_ihp.sp"
    assert "sg13_lv_nmos" in staged.read_text()
    assert not any("not manufacturable" in m for m in res.messages)


async def test_analyze_op(tmp_path: Path) -> None:
    ctx = _fake_align(tmp_path, design_pdk="gf180mcu")
    req = NetlistAnalyzeRequest(netlist_text=(FIX / "ota_ihp.sp").read_text())
    res = await AlignBackend().handle("netlist.analyze", req, ctx)
    assert isinstance(res, NetlistAnalyzeResult) and res.ok, res.messages
    assert res.constraints is not None
    assert {(p.a, p.b) for p in res.constraints.symmetry_pairs} == {("mn2", "mn3"), ("mp4", "mp5")}
    assert res.artifacts[0].metadata["role"] == "align_constraints"
    staged = tmp_path / "run" / "align_analyze" / "netlist" / "five_transistor_ota_ihp.sp"
    assert " n w=1u" in staged.read_text()  # IHP names mapped to the mock PDK's n
    assert any("not manufacturable" in m for m in res.messages)
    assert any("topology run on Bulk65nm_Mock_PDK" in m for m in res.messages)


async def test_analyze_rejects_other_finder(tmp_path: Path) -> None:
    ctx = _fake_align(tmp_path)
    req = NetlistAnalyzeRequest(netlist_text=".subckt a b\n.ends\n", finder="pairs")
    res = await AlignBackend().handle("netlist.analyze", req, ctx)
    assert not res.ok and "align.topology" in res.messages[0]


def test_topology_plugin(tmp_path: Path) -> None:
    from aicdo.backends.align.plugin import AlignTopology
    from aicdo.plugins import PluginContext

    bctx = _fake_align(tmp_path)
    ctx = PluginContext(
        project_root=tmp_path, run_dir=tmp_path / "plug", pdk="Bulk65nm", settings=bctx.settings
    )
    found = AlignTopology().find(Netlist.from_spice((FIX / "ota_ihp.sp").read_text()), ctx)
    assert {(p.a, p.b) for p in found.symmetry_pairs} == {("mn2", "mn3"), ("mp4", "mp5")}
    assert found.symmetric_nets[0].net_a == "VIN"


def test_topology_plugin_entry_point() -> None:
    from aicdo.plugins.registry import find_in_entry_points

    plug = find_in_entry_points("align.topology", "constraint_finder")
    assert plug is not None and plug.kind == "constraint_finder"
    assert plug.name == "align.topology"
