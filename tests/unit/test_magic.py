from __future__ import annotations

import glob
import shutil
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends import magic as mg
from aicdo.backends.base import BackendContext, UnsupportedOperation
from aicdo.backends.magic import parsers, scripts
from aicdo.core.runner import ToolResult
from aicdo.ir.artifact import ArtifactKind
from aicdo.ops.catalogue import (
    DrcRequest,
    ExportLayoutRequest,
    ImportGdsRequest,
    LvsRequest,
    NetlistExportRequest,
    ScreenshotRequest,
)

FIX = Path(__file__).parent.parent / "fixtures" / "magic"


def _read(name: str) -> str:
    return (FIX / name).read_text()


# ------------------------------------------------------------ scripts


def test_tcl_quote_rejects_braces() -> None:
    assert scripts.tcl_quote("/a b/c.gds") == "{/a b/c.gds}"
    with pytest.raises(ValueError):
        scripts.tcl_quote("bad{name")


def test_drc_script_gds_and_mag() -> None:
    s = scripts.drc_script("/x/a.gds", "top")
    assert "gds read {/x/a.gds}" in s
    assert "set aicdo_top {top}" in s
    assert "drc check" in s and "drc catchup" in s and "drc listall why" in s
    assert s.rstrip().endswith("quit -noprompt")
    m = scripts.drc_script("/x/cell.mag", None)
    assert "load {/x/cell}" in m and "gds read" not in m


def test_extract_script_lvs() -> None:
    s = scripts.extract_script("/x/a.gds", None, "/o/l.spice", lvs_mode=True)
    assert "extract all" in s and "ext2spice lvs" in s and "ext2spice -o {/o/l.spice}" in s
    assert "cellname list top" in s  # auto top
    assert "ext2spice lvs" not in scripts.extract_script("/x/a.gds", "c", "/o/l.spice", False)


def test_export_and_import_scripts() -> None:
    assert "gds write {/o/x.gds}" in scripts.export_gds_script("/x/c.mag", "c", "/o/x.gds")
    imp = scripts.import_gds_script("/x/a.gds", "t")
    assert "gds read {/x/a.gds}" in imp and "writeall force" in imp and "{t}" in imp


def test_argv() -> None:
    argv = mg.MagicBackend.magic_argv("magic", Path("/rc"), Path("/s.tcl"))
    assert argv == ["magic", "-dnull", "-noconsole", "-rcfile", "/rc", "/s.tcl"]
    n = mg.MagicBackend.netgen_argv(
        "netgen", Path("/l.spice"), "T", Path("/s.sp"), "T2", Path("/setup.tcl"), Path("/comp.out")
    )
    assert n == ["netgen", "-batch", "lvs", "/l.spice T", "/s.sp T2", "/setup.tcl", "/comp.out"]


# ------------------------------------------------------------ parsers


def test_parse_drc() -> None:
    s = parsers.parse_drc(_read("drc_violations.log"))
    assert s.total == 10
    assert s.as_dict()["M1.a"] == 5  # merged duplicate rule rows
    assert s.categories[0].rule == "M1.a"
    rpt = parsers.format_drc_report("bad", s)
    assert "Total violations: 10" in rpt and "M2.d" in rpt
    assert parsers.parse_drc("AICDO_DONE\n").total == 0


def test_parse_markers() -> None:
    log = _read("import.log")
    assert parsers.parse_names(log, scripts.CELLS) == ["sg13g2_inv_1", "sg13g2_nand2_1"]
    assert parsers.parse_top(log) == "sg13g2_inv_1"
    assert parsers.script_finished(log)
    assert parsers.script_error("AICDO_ERROR boom here\n") == "boom here"


def test_parse_comp_out() -> None:
    ok = parsers.parse_comp_out(_read("comp_match.out"))
    assert ok.match and ok.final == "Circuits match uniquely."
    bad = parsers.parse_comp_out(_read("comp_mismatch.out"))
    assert not bad.match and "pin matching" in bad.final
    assert not parsers.parse_comp_out("Final result: Netlists do not match.").match
    assert not parsers.parse_comp_out("").match
    assert not parsers.parse_comp_out(
        "Final result: Circuits match uniquely with property errors."
    ).match


def test_property_errors_are_a_mismatch() -> None:
    """Netgen ends 'Final result: Circuits match uniquely.' after 'with property errors'."""
    bad = parsers.parse_comp_out(_read("comp_property_errors.out"))
    assert not bad.match and bad.property_errors
    assert bad.final == "Circuits match uniquely."
    assert bad.differences == [
        "M2 w layout 4e-06 vs reference 9e-06 (delta 76.9%)",
        "M1 w layout 4e-06 vs reference 9e-06 (delta 76.9%)",
    ]
    assert "M2 w layout 4e-06" in bad.summary()
    sky = parsers.parse_comp_out(_read("comp_property_errors_sky130.out"))
    assert not sky.match and len(sky.differences) == 3
    assert "+1 more" in sky.summary(limit=2)


def test_flattened_subcells_do_not_change_the_verdict() -> None:
    """Unmatched subcells are flattened and compared inside the top cell: a clean run that
    lists them (and their placeholder black boxes) is a match without property errors."""
    ok = parsers.parse_comp_out(_read("comp_hier_match.out"))
    assert "Flattening unmatched subcell" in _read("comp_hier_match.out")
    assert ok.match and not ok.property_errors and ok.differences == [] and ok.summary() == ""


def test_property_errors_without_a_final_line_and_unmatched_subcell_then_match() -> None:
    text = "Netlists do not match.\n\nFinal result: Circuits match uniquely.\n"
    assert parsers.parse_comp_out(text).match  # an earlier subcell failure, resolved by flattening
    assert not parsers.parse_comp_out("Netlists match uniquely with property errors.\n").match


# ------------------------------------------------------------ backend with mocked run_tool


@pytest.fixture
def pdk_root(tmp_path: Path) -> Path:
    root = tmp_path / "pdk"
    for rel in ("libs.tech/magic/ihp-sg13g2.magicrc", "libs.tech/netgen/ihp-sg13g2_setup.tcl"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("# stub\n")
    return root


@pytest.fixture
def ctx(tmp_path: Path, pdk_root: Path) -> BackendContext:
    return BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        pdk="ihp-sg13g2",
        pdk_root=str(pdk_root),
        settings={"binary": "/bin/true", "netgen_binary": "/bin/true"},
    )


class FakeRun:
    """Stands in for run_tool: records argv, writes canned log/output files."""

    def __init__(self, magic_log: str, comp: str | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.magic_log = magic_log
        self.comp = comp

    async def __call__(self, argv: list[str], **kw: Any) -> ToolResult:
        self.calls.append({"argv": list(argv), **kw})
        if "-dnull" in argv:
            Path(kw["log_path"]).write_text(self.magic_log)
            script = Path(argv[-1]).read_text()
            for line in script.splitlines():
                if line.startswith(("gds write", "ext2spice -o")):
                    out = Path(line.split("{", 1)[1].rstrip("}"))
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text("* stub\n")
            if "writeall" in script:
                (Path(kw["cwd"]) / "sg13g2_inv_1.mag").write_text("magic\n")
        else:
            Path(argv[-1]).write_text(self.comp or "")
            Path(kw["log_path"]).write_text("")
        return ToolResult(argv=list(argv), returncode=0, log_path=str(kw.get("log_path")))


def _patch(monkeypatch: pytest.MonkeyPatch, fake: FakeRun) -> None:
    monkeypatch.setattr(mg, "run_tool", fake)


def _gds(tmp_path: Path) -> Path:
    g = tmp_path / "a.gds"
    g.write_bytes(b"\0")
    return g


async def test_screenshot_unsupported(ctx: BackendContext) -> None:
    with pytest.raises(UnsupportedOperation):
        await mg.MagicBackend().handle("layout.screenshot", ScreenshotRequest(layout_path="x"), ctx)


def test_capabilities() -> None:
    caps = mg.MagicBackend().capabilities()
    assert set(caps) == {
        "layout.import_gds", "layout.export_gds", "netlist.export", "verify.drc", "verify.lvs",
    }  # fmt: skip


async def test_drc(monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path) -> None:
    fake = FakeRun(_read("drc_violations.log"))
    _patch(monkeypatch, fake)
    res = await mg.MagicBackend().handle(
        "verify.drc", DrcRequest(layout_path=str(_gds(tmp_path)), cell="bad"), ctx
    )
    assert res.ok and res.violations == 10  # type: ignore[attr-defined]
    call = fake.calls[0]
    assert call["cwd"] == ctx.run_dir
    assert call["argv"][:5] == ["/bin/true", "-dnull", "-noconsole", "-rcfile",
                                f"{ctx.pdk_root}/libs.tech/magic/ihp-sg13g2.magicrc"]  # fmt: skip
    rpt = next(a for a in res.artifacts if a.kind is ArtifactKind.DRC_REPORT)
    assert rpt.metadata["categories"]["M1.a"] == 5
    assert "Total violations: 10" in Path(rpt.path).read_text()


async def test_script_error_is_failure(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    _patch(monkeypatch, FakeRun("AICDO_ERROR no such cell\n"))
    res = await mg.MagicBackend().handle(
        "verify.drc", DrcRequest(layout_path=str(_gds(tmp_path))), ctx
    )
    assert not res.ok and "no such cell" in res.messages[0]


async def test_missing_pdk(ctx: BackendContext, tmp_path: Path) -> None:
    ctx.pdk = None
    res = await mg.MagicBackend().handle(
        "verify.drc", DrcRequest(layout_path=str(_gds(tmp_path))), ctx
    )
    assert not res.ok and "PDK" in res.messages[0]


async def test_lvs_match_and_mismatch(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    sch = tmp_path / "s.spice"
    sch.write_text(".subckt t a\n.ends\n")
    for comp, expect in (("comp_match.out", True), ("comp_mismatch.out", False)):
        fake = FakeRun("AICDO_TOP t\nAICDO_DONE\n", _read(comp))
        _patch(monkeypatch, fake)
        res = await mg.MagicBackend().handle(
            "verify.lvs",
            LvsRequest(layout_path=str(_gds(tmp_path)), netlist_path=str(sch), cell="t"),
            ctx,
        )
        assert res.ok and res.match is expect  # type: ignore[attr-defined]
        kinds = {a.kind for a in res.artifacts}
        assert {ArtifactKind.SPICE, ArtifactKind.LVS_REPORT} <= kinds
        n = fake.calls[1]["argv"]
        assert n[1:4] == ["-batch", "lvs", f"{ctx.run_dir}/layout.spice t"]
        assert n[4] == f"{sch.resolve()} t"
        assert n[5].endswith("ihp-sg13g2_setup.tcl") and n[6] == f"{ctx.run_dir}/comp.out"


async def test_import_export_netlist(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    be = mg.MagicBackend()
    _patch(monkeypatch, FakeRun(_read("import.log")))
    imp = await be.handle("layout.import_gds", ImportGdsRequest(gds_path=str(_gds(tmp_path))), ctx)
    assert imp.ok and imp.top_cell == "sg13g2_inv_1"  # type: ignore[attr-defined]
    assert imp.cells == ["sg13g2_inv_1", "sg13g2_nand2_1"]  # type: ignore[attr-defined]
    assert Path(imp.artifacts[0].path).name == "sg13g2_inv_1.mag"

    out = tmp_path / "o" / "x.gds"
    _patch(monkeypatch, FakeRun("AICDO_TOP c\nAICDO_DONE\n"))
    exp = await be.handle(
        "layout.export_gds",
        ExportLayoutRequest(layout_path=str(_gds(tmp_path)), cell="c", out_path=str(out)),
        ctx,
    )
    assert exp.ok and out.is_file() and exp.artifacts[0].kind is ArtifactKind.GDS

    net = await be.handle(
        "netlist.export", NetlistExportRequest(source_path=str(_gds(tmp_path)), top="c"), ctx
    )
    assert net.ok and net.artifacts[0].kind is ArtifactKind.SPICE
    with pytest.raises(UnsupportedOperation):
        await be.handle(
            "netlist.export",
            NetlistExportRequest(source_path=str(_gds(tmp_path)), format="cdl"),
            ctx,
        )


async def test_probe_without_binary(ctx: BackendContext, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx.settings = {"binary": "/nonexistent/magic"}
    monkeypatch.setattr(shutil, "which", lambda *_a, **_k: None)
    monkeypatch.setattr(glob, "glob", lambda *_a, **_k: [])
    res = await mg.MagicBackend().probe(ctx)
    assert not res.available


async def test_lvs_reference_is_written_in_the_pdk_form(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    """The reference a native run writes (M cards, `500n`) is not what the extractor writes
    (X calls, `0.5u`): Netgen gets a copy in the PDK's form, and says so."""
    sch = tmp_path / "s.sp"
    sch.write_text(".subckt t a b\nM1 a b b b sg13_lv_nmos w=4u l=500n ng=2 m=1\n.ends\n")
    fake = FakeRun("AICDO_TOP t\nAICDO_DONE\n", _read("comp_property_errors.out"))
    _patch(monkeypatch, fake)
    res = await mg.MagicBackend().handle(
        "verify.lvs",
        LvsRequest(layout_path=str(_gds(tmp_path)), netlist_path=str(sch), cell="t"),
        ctx,
    )
    assert res.ok and res.match is False  # type: ignore[attr-defined]
    copy = Path(fake.calls[1]["argv"][4].rsplit(" ", 1)[0])
    assert copy.name == "s_pdk_form.sp" and sch.read_text().count("M1 ") == 1
    assert "XM1 a b b b sg13_lv_nmos w=4u l=500n ng=2 m=1" in copy.read_text()
    assert res.messages[0].startswith("LVS: 1 ihp-sg13g2 device(s) of the reference")
    assert "property errors: M2 w layout 4e-06 vs reference 9e-06" in res.messages[-1]
    meta = next(a for a in res.artifacts if a.kind is ArtifactKind.LVS_REPORT).metadata
    assert meta["property_errors"] is True and len(meta["property_differences"]) == 2

    # a reference already in the PDK's form is passed on untouched
    own = tmp_path / "own.sp"
    own.write_text(".subckt t a b\nXM1 a b b b sg13_lv_nmos w=4u l=0.5u ng=2 m=1\n.ends\n")
    fake = FakeRun("AICDO_TOP t\nAICDO_DONE\n", _read("comp_match.out"))
    _patch(monkeypatch, fake)
    res = await mg.MagicBackend().handle(
        "verify.lvs",
        LvsRequest(layout_path=str(_gds(tmp_path)), netlist_path=str(own), cell="t"),
        ctx,
    )
    assert res.match is True  # type: ignore[attr-defined]
    assert fake.calls[1]["argv"][4] == f"{own.resolve()} t"
    assert not any("PDK's own form" in m for m in res.messages)


def test_ihp_extracts_with_ports() -> None:
    from aicdo.pdks.model import load_pdk

    assert load_pdk("ihp-sg13g2").magic_ports and load_pdk("sky130A").magic_ports
