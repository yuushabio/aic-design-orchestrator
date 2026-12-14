from __future__ import annotations

from pathlib import Path

import pytest

import aicdo.backends.xschem as xs
from aicdo.backends.base import BackendContext, UnsupportedOperation
from aicdo.backends.xschem.cli import export_argv, netlist_argv
from aicdo.backends.xschem.connectivity import compare
from aicdo.backends.xschem.sch import UnmappedDevice, port_direction, render_project
from aicdo.core.runner import ToolResult
from aicdo.ir.netlist import Device, Netlist
from aicdo.ops.catalogue import (
    NetlistExportRequest,
    NetlistImportRequest,
    SchematicCreateRequest,
    SchematicExportRequest,
)

FIX = Path(__file__).parent.parent / "fixtures" / "xschem"


def _ota() -> Netlist:
    return Netlist.from_spice((FIX / "ota5t.spice").read_text())


def _ctx(tmp_path: Path, **kw: object) -> BackendContext:
    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", **kw)  # type: ignore[arg-type]


def test_argv_netlist_plain() -> None:
    argv = netlist_argv("xschem", "a.sch", "/r", "/pdk/xschemrc")
    assert argv == [
        "xschem", "-x", "-q", "-r", "--rcfile", "/pdk/xschemrc",
        "-o", "/r", "-n", "-s", "a.sch",
    ]  # fmt: skip


def test_argv_netlist_lvs() -> None:
    argv = netlist_argv("xschem", "a.sch", "/r", None, lvs=True)
    assert "--rcfile" not in argv
    assert argv[argv.index("--tcl") + 1] == "set top_is_subckt 1; set lvs_netlist 1"
    assert argv[-3:] == ["-n", "-s", "a.sch"]


def test_argv_export() -> None:
    argv = export_argv("xschem", "a.sch", "svg", "/o/a.svg", "/r")
    assert argv[:3] == ["xschem", "-x", "-q"]
    assert argv[-3:] == ["--command", "xschem print svg {/o/a.svg} 1600 1000", "a.sch"]
    assert "-x" not in export_argv("xschem", "a.sch", "png", "/o/a.png", "/r")
    with pytest.raises(ValueError):
        export_argv("xschem", "a.sch", "gif", "x", "/r")


def test_sch_writer_ota() -> None:
    top, files = render_project(_ota(), "ota5t", "ihp-sg13g2")
    assert top.name == "ota5t"
    text = files["ota5t.sch"]
    assert text.startswith("v {xschem version=3.4.7")
    assert text.count("C {sg13g2_pr/sg13_lv_nmos.sym}") == 3
    assert text.count("C {sg13g2_pr/sg13_lv_pmos.sym}") == 2
    assert text.count("devices/lab_pin.sym") == 20
    assert "devices/ipin.sym" in text and "devices/iopin.sym" in text
    assert "{name=XM1 model=sg13_lv_nmos ng=1 m=1 spiceprefix=X mm_ok=1 w=4u" not in text
    assert "name=M1 " in text and "w=4u" in text and "lab=tail" in text
    # nmos D pin of the first device at (20,-30)+origin
    assert "C {devices/lab_pin.sym} 20 0 0 0 {name=l1 lab=n1}" in text
    assert set(files) == {"ota5t.sch"}


def test_sch_writer_subckt_and_generic() -> None:
    nl = Netlist.from_spice(
        ".subckt inv a y vdd vss\nXM1 y a vss vss sg13_lv_nmos w=1u l=0.13u\n.ends inv\n"
        ".subckt top in out vdd vss\nX1 in out vdd vss inv\nR1 out vss 10k\nC1 out vss 1p\n.ends\n"
    )
    nl.subckts[1].name = "top"
    _, files = render_project(nl, "top", "ihp-sg13g2")
    assert set(files) == {"top.sch", "inv.sym", "inv.sch"}
    assert "C {inv.sym}" in files["top.sch"]
    assert "devices/res.sym" in files["top.sch"] and "value=10k" in files["top.sch"]
    assert "devices/capa.sym" in files["top.sch"]
    assert "type=subcircuit" in files["inv.sym"]
    assert files["inv.sym"].count("B 5 ") == 4


def test_sch_writer_unmapped() -> None:
    nl = Netlist(name="t", devices=[Device(name="M1", terminals=list("dgsb"), model="nch")])
    with pytest.raises(UnmappedDevice):
        render_project(nl, "t", "ihp-sg13g2")


def test_port_direction() -> None:
    assert port_direction("VDD") == "inout"
    assert port_direction("inp") == "in"
    assert port_direction("out") == "out"


def test_compare() -> None:
    a = _ota()
    assert compare(a, _ota()) == []
    b = _ota()
    b.subckts[0].devices[0].terminals[1] = "inn"
    assert compare(a, b)


async def test_netlist_export_mocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    async def fake_run(argv: list[str], **kw: object) -> ToolResult:
        calls.append(argv)
        nd = Path(argv[argv.index("-o") + 1])
        nd.mkdir(parents=True, exist_ok=True)
        (nd / "ota5t.spice").write_text((FIX / "ota5t.spice").read_text())
        return ToolResult(argv=argv, returncode=0, duration=0.1)

    monkeypatch.setattr(xs, "run_tool", fake_run)
    sch = tmp_path / "ota5t.sch"
    sch.write_text("v {}\n")
    ctx = _ctx(tmp_path, settings={"binary": "/x/xschem"})
    res = await xs.XschemBackend().handle(
        "netlist.export", NetlistExportRequest(source_path=str(sch), lvs_mode=True), ctx
    )
    assert res.ok
    assert (
        calls[0][0] == "/x/xschem" and "set lvs_netlist 1" in calls[0][calls[0].index("--tcl") + 1]
    )
    meta = res.artifacts[0].metadata
    assert meta["device_count"] == 5
    assert meta["ports"] == ["inp", "inn", "out", "vb", "vdd", "vss"]


async def test_netlist_export_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_run(argv: list[str], **kw: object) -> ToolResult:
        return ToolResult(argv=argv, returncode=1, log_path=str(tmp_path / "l.log"))

    monkeypatch.setattr(xs, "run_tool", fake_run)
    sch = tmp_path / "a.sch"
    sch.write_text("v {}\n")
    res = await xs.XschemBackend().handle(
        "netlist.export", NetlistExportRequest(source_path=str(sch)), _ctx(tmp_path)
    )
    assert not res.ok and "exit code 1" in res.messages[0]


async def test_unsupported(tmp_path: Path) -> None:
    be = xs.XschemBackend()
    sch = tmp_path / "a.sch"
    with pytest.raises(UnsupportedOperation):
        await be.handle(
            "netlist.export",
            NetlistExportRequest(source_path=str(sch), format="cdl"),
            _ctx(tmp_path),
        )
    with pytest.raises(UnsupportedOperation):
        await be.handle(
            "schematic.export",
            SchematicExportRequest(schematic_path=str(sch), format="cdl"),
            _ctx(tmp_path),
        )
    with pytest.raises(UnsupportedOperation):
        await be.handle("verify.drc", NetlistImportRequest(path="x"), _ctx(tmp_path))


async def test_schematic_create_and_import(tmp_path: Path) -> None:
    be = xs.XschemBackend()
    ctx = _ctx(tmp_path, pdk="ihp-sg13g2", pdk_root=str(tmp_path / "pdk" / "ihp-sg13g2"))
    res = await be.handle(
        "schematic.create", SchematicCreateRequest(name="ota5t", netlist=_ota()), ctx
    )
    assert res.ok
    assert Path(res.artifacts[0].path).read_text().count("sg13_lv") >= 5
    imp = await be.handle(
        "netlist.import", NetlistImportRequest(path=str(FIX / "ota5t.spice")), ctx
    )
    assert imp.ok and imp.netlist is not None  # type: ignore[attr-defined]


async def test_probe_missing(tmp_path: Path) -> None:
    res = await xs.XschemBackend().probe(_ctx(tmp_path, settings={"binary": "/nonexistent/xschem"}))
    assert not res.available


def test_capabilities() -> None:
    assert set(xs.XschemBackend().capabilities()) == {
        "netlist.export", "netlist.import", "schematic.create", "schematic.export",
    }  # fmt: skip
