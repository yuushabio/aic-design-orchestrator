"""Virtuoso verify.drc / verify.lvs with fake calibre/pvs/strmout/si scripts.

The fixtures under tests/fixtures/virtuoso/verify are hand-written approximations of Calibre/PVS
output; nothing here has run against a real Calibre or PVS.
"""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

import aicdo.backends.virtuoso as vt
from aicdo.backends.base import BackendContext
from aicdo.backends.virtuoso import verify
from aicdo.core.layoutview import load_markers
from aicdo.ir.artifact import ArtifactKind
from aicdo.ops.catalogue import DrcRequest, DrcResult, LvsRequest, LvsResult
from aicdo.pdks.model import PdkDescriptor

FIX = Path(__file__).parent.parent / "fixtures" / "virtuoso" / "verify"


def _ctx(tmp_path: Path, **settings: Any) -> BackendContext:
    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", settings=dict(settings))


def _script(path: Path, body: str) -> Path:
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!{sys.executable}\nimport re, shutil, sys\nfrom pathlib import Path\n{body}")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _fake_calibre(tmp_path: Path, scenario: str, fail: bool = False) -> Path:
    """scenario: drc_clean | drc_viol | lvs_ok | lvs_bad."""
    return _script(
        tmp_path / "fakebin" / "calibre",
        f"""
FIX = Path({str(FIX)!r})
Path("args.txt").write_text(" ".join(sys.argv[1:]))
rules = Path(sys.argv[-1])
Path("rules.txt").write_text(rules.read_text())
txt = rules.read_text()
def target(key):
    return Path(re.search(key + r' "([^"]+)"', txt).group(1))
print("fake calibre")
if {fail!r}:
    print("ERROR: rule file syntax error")
    sys.exit(2)
sc = {scenario!r}
if sc == "drc_clean":
    shutil.copy(FIX / "calibre_drc_clean.summary", target("DRC SUMMARY REPORT"))
elif sc == "drc_viol":
    shutil.copy(FIX / "calibre_drc_viol.summary", target("DRC SUMMARY REPORT"))
    shutil.copy(FIX / "calibre_drc_viol.results", target("DRC RESULTS DATABASE"))
elif sc == "lvs_ok":
    shutil.copy(FIX / "calibre_lvs_correct.report", target("LVS REPORT"))
elif sc == "lvs_bad":
    shutil.copy(FIX / "calibre_lvs_incorrect.report", target("LVS REPORT"))
""",
    )


def _fake_pvs(tmp_path: Path, scenario: str) -> Path:
    """scenario: drc_clean | drc_viol | lvs_ok | lvs_bad."""
    return _script(
        tmp_path / "fakebin" / "pvs",
        f"""
FIX = Path({str(FIX)!r})
args = sys.argv[1:]
Path("args.txt").write_text(" ".join(args))
run = Path(args[args.index("-run_dir") + 1])
run.mkdir(parents=True, exist_ok=True)
sc = {scenario!r}
if sc == "drc_clean":
    shutil.copy(FIX / "pvs_drc_clean.sum", run / "inv.sum")
elif sc == "drc_viol":
    shutil.copy(FIX / "pvs_drc_viol.sum", run / "inv.sum")
    shutil.copy(FIX / "pvs_drc_viol.ascii", run / "inv.drc_errors.ascii")
elif sc == "lvs_ok":
    shutil.copy(FIX / "pvs_lvs_correct.rep", run / "inv.rep")
elif sc == "lvs_bad":
    shutil.copy(FIX / "pvs_lvs_incorrect.rep", run / "inv.rep")
""",
    )


def _fake_strmout(tmp_path: Path) -> Path:
    return _script(
        tmp_path / "fakebin" / "strmout",
        """
a = sys.argv[1:]
Path(a[a.index("-strmFile") + 1]).write_bytes(b"GDS")
Path("strmout_args.txt").write_text(" ".join(a))
""",
    )


def _fake_si(tmp_path: Path) -> Path:
    return _script(
        tmp_path / "fakebin" / "si",
        """
a = sys.argv[1:]
run = Path(a[a.index("-rundir") + 1])
name = re.search(r'hnlNetlistFileName = "([^"]+)"', (run / "si.env").read_text()).group(1)
(run / name).write_text(".SUBCKT inv a y\\n.ENDS\\n")
""",
    )


@pytest.fixture
def work(tmp_path: Path) -> Path:
    (tmp_path / "inv.gds").write_bytes(b"GDS")
    (tmp_path / "inv.cdl").write_text(".SUBCKT inv a y\n.ENDS\n")
    (tmp_path / "deck.rul").write_text((FIX / "deck.rul").read_text())
    return tmp_path


def _drc(**kw: Any) -> DrcRequest:
    base: dict[str, Any] = {"layout_path": "inv.gds", "cell": "inv", "deck": "deck.rul"}
    base.update(kw)
    return DrcRequest(**base)


def _lvs(**kw: Any) -> LvsRequest:
    base: dict[str, Any] = {
        "layout_path": "inv.gds",
        "cell": "inv",
        "netlist_path": "inv.cdl",
        "deck": "deck.rul",
    }
    base.update(kw)
    return LvsRequest(**base)


# ---------------------------------------------------------------- parsers


def test_parse_summary_clean_and_violating() -> None:
    total, counts = verify.parse_summary((FIX / "calibre_drc_clean.summary").read_text())
    assert total == 0 and counts == {"M1.W.1": 0, "M1.S.1": 0, "M2.S.1": 0}
    total, counts = verify.parse_summary((FIX / "calibre_drc_viol.summary").read_text())
    assert total == 3 and counts["M1.S.1"] == 2 and counts["M2.S.1"] == 1


def test_parse_ascii_rdb_markers() -> None:
    data = verify.parse_ascii_rdb(FIX / "calibre_drc_viol.results")
    assert data["top_cell"] == "inv" and not data["truncated"]
    cats = {c["name"]: c for c in data["categories"]}
    assert cats["M1.S.1"]["count"] == 2 and cats["M1.S.1"]["description"] == "M1 spacing < 0.18um"
    poly = cats["M1.S.1"]["items"][0]
    assert poly["shapes"][0]["kind"] == "polygon"
    assert poly["bbox"] == [10.0, 20.0, 10.1, 20.5]
    edge = cats["M1.S.1"]["items"][1]
    assert edge["shapes"][0] == {"kind": "edge", "points": [[30.0, 40.0], [30.1, 40.0]]}
    assert len(cats["M2.S.1"]["items"][0]["shapes"][0]["points"]) == 5


def test_parse_ascii_rdb_truncates(tmp_path: Path) -> None:
    data = verify.parse_ascii_rdb(FIX / "calibre_drc_viol.results", max_items=1)
    assert data["truncated"]
    assert sum(c["count"] for c in data["categories"]) == 3
    assert sum(len(c["items"]) for c in data["categories"]) == 1


def test_parse_lvs_report() -> None:
    match, mism = verify.parse_lvs_report((FIX / "calibre_lvs_correct.report").read_text())
    assert match is True and mism == []
    match, mism = verify.parse_lvs_report((FIX / "calibre_lvs_incorrect.report").read_text())
    assert match is False
    assert "Nets: layout 5 vs source 4" in mism
    assert any("Net mismatches" in m for m in mism)
    assert verify.parse_lvs_report("nothing useful")[0] is None


def test_engine_selection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.delenv("MGC_HOME", raising=False)
    cal, pvs = _fake_calibre(tmp_path, "drc_clean"), _fake_pvs(tmp_path, "drc_clean")
    with pytest.raises(verify.VerifyError, match="no verification engine"):
        verify.pick_engine({})
    assert verify.pick_engine({"calibre_binary": str(cal)}) == ("calibre", str(cal))
    both = {"calibre_binary": str(cal), "pvs_binary": str(pvs)}
    assert verify.pick_engine(both)[0] == "pvs"  # PVS first
    assert verify.pick_engine({**both, "verify_engine": "calibre"})[0] == "calibre"
    assert verify.pick_engine(both, "calibre")[0] == "calibre"
    with pytest.raises(verify.VerifyError, match="unknown"):
        verify.pick_engine(both, "dracula")
    with pytest.raises(verify.VerifyError, match="pvs not found"):
        verify.pick_engine({"calibre_binary": str(cal), "verify_engine": "pvs"})
    monkeypatch.setenv("PATH", str(cal.parent))  # found on PATH
    assert verify.pick_engine({})[0] == "pvs"  # both on PATH: PVS first


def test_extra_args_and_turbo() -> None:
    s = {"turbo": 8, "extra_args": "-64 -nowait"}
    assert verify.calibre_argv("c", "drc", Path("r"), s) == [
        "c", "-drc", "-hier", "-turbo", "8", "-64", "-nowait", "r"
    ]  # fmt: skip
    assert verify.calibre_argv("c", "lvs", Path("r"), {"extra_args": ["-x"]}) == [
        "c", "-lvs", "-hier", "-x", "r"
    ]  # fmt: skip
    argv = verify.pvs_drc_argv("p", "inv", Path("a.gds"), Path("d"), Path("deck"), s)
    assert argv[:9] == ["p", "-drc", "-top_cell", "inv", "-gds", "a.gds", "-run_dir", "d", "-dp"]
    assert argv[-1] == "deck"


# ---------------------------------------------------------------- Calibre DRC


async def test_calibre_drc_clean(work: Path) -> None:
    ctx = _ctx(work, calibre_binary=str(_fake_calibre(work, "drc_clean")), turbo=4)
    res = await vt.VirtuosoBackend().handle("verify.drc", _drc(), ctx)
    assert isinstance(res, DrcResult) and res.ok, res.messages
    assert res.violations == 0 and res.engine == "calibre" and res.runtime_s is not None
    out = ctx.run_dir / "calibre_drc"
    assert (out / "args.txt").read_text() == f"-drc -hier -turbo 4 {out / 'inv_drc.rules'}"
    rules = (out / "rules.txt").read_text()
    assert f'LAYOUT PATH "{work / "inv.gds"}"' in rules and 'LAYOUT PRIMARY "inv"' in rules
    assert "DRC RESULTS DATABASE" in rules and "ASCII" in rules and "DRC SUMMARY REPORT" in rules
    assert f'INCLUDE "{work / "deck.rul"}"' in rules
    assert res.categories == {} and not (out / verify.MARKERS_FILE).exists()
    kinds = {a.kind for a in res.artifacts}
    assert ArtifactKind.DRC_REPORT in kinds and ArtifactKind.LOG in kinds


async def test_calibre_drc_violations_and_markers(work: Path) -> None:
    ctx = _ctx(work, calibre_binary=str(_fake_calibre(work, "drc_viol")))
    res = await vt.VirtuosoBackend().handle("verify.drc", _drc(), ctx)
    assert isinstance(res, DrcResult) and res.ok
    assert res.violations == 3 and res.categories == {"M1.S.1": 2, "M2.S.1": 1}
    assert "M1.S.1: 2" in res.messages
    # the layout viewer's marker endpoint reads the written file
    ms = load_markers("j1", ctx.run_dir)
    assert ms.file == verify.MARKERS_FILE and ms.top_cell == "inv"
    assert {c.name: c.count for c in ms.categories} == {"M1.S.1": 2, "M2.S.1": 1}
    assert ms.categories[0].items[0].bbox == [10.0, 20.0, 10.1, 20.5]
    assert json.loads((ctx.run_dir / "calibre_drc" / verify.MARKERS_FILE).read_text())["categories"]


async def test_calibre_drc_tool_failure(work: Path) -> None:
    ctx = _ctx(work, calibre_binary=str(_fake_calibre(work, "drc_clean", fail=True)))
    res = await vt.VirtuosoBackend().handle("verify.drc", _drc(), ctx)
    assert not res.ok and "exit code 2" in res.messages[0]
    assert any("syntax error" in m for m in res.messages)


async def test_calibre_drc_no_results(work: Path) -> None:
    ctx = _ctx(work, calibre_binary=str(_fake_calibre(work, "none")))
    res = await vt.VirtuosoBackend().handle("verify.drc", _drc(), ctx)
    assert not res.ok and "no summary or results" in res.messages[0]


async def test_drc_streams_cellview_through_strmout(work: Path) -> None:
    ctx = _ctx(
        work,
        calibre_binary=str(_fake_calibre(work, "drc_clean")),
        strmout_binary=str(_fake_strmout(work)),
        default_lib="mylib",
    )
    req = _drc(layout_path="mylib", cell="inv")
    res = await vt.VirtuosoBackend().handle("verify.drc", req, ctx)
    assert res.ok, res.messages
    gds = ctx.run_dir / "calibre_drc" / "inv.gds"
    assert gds.is_file()
    assert f'LAYOUT PATH "{gds}"' in (ctx.run_dir / "calibre_drc" / "rules.txt").read_text()


# ---------------------------------------------------------------- Calibre LVS


async def test_calibre_lvs_correct(work: Path) -> None:
    ctx = _ctx(work, calibre_binary=str(_fake_calibre(work, "lvs_ok")))
    res = await vt.VirtuosoBackend().handle("verify.lvs", _lvs(), ctx)
    assert isinstance(res, LvsResult) and res.ok, res.messages
    assert res.match is True and res.engine == "calibre" and res.mismatches == []
    out = ctx.run_dir / "calibre_lvs"
    assert (out / "args.txt").read_text() == f"-lvs -hier {out / 'inv_lvs.rules'}"
    rules = (out / "rules.txt").read_text()
    assert f'LVS SOURCE PATH "{work / "inv.cdl"}"' in rules and 'LVS SOURCE PRIMARY "inv"' in rules
    assert "LVS REPORT" in rules and "LVS SOURCE SYSTEM SPICE" in rules
    rep = next(a for a in res.artifacts if a.kind == ArtifactKind.LVS_REPORT)
    assert rep.metadata["match"] is True


async def test_calibre_lvs_incorrect(work: Path) -> None:
    ctx = _ctx(work, calibre_binary=str(_fake_calibre(work, "lvs_bad")))
    res = await vt.VirtuosoBackend().handle("verify.lvs", _lvs(), ctx)
    assert isinstance(res, LvsResult) and res.ok and res.match is False
    assert "Nets: layout 5 vs source 4" in res.mismatches
    assert "do not match" in res.messages[0]


async def test_lvs_exports_cdl_with_si(work: Path) -> None:
    ctx = _ctx(
        work,
        calibre_binary=str(_fake_calibre(work, "lvs_ok")),
        strmout_binary=str(_fake_strmout(work)),
        si_binary=str(_fake_si(work)),
        default_lib="mylib",
    )
    req = _lvs(layout_path="mylib/inv/layout", netlist_path="")
    res = await vt.VirtuosoBackend().handle("verify.lvs", req, ctx)
    assert res.ok, res.messages
    out = ctx.run_dir / "calibre_lvs"
    assert (out / "inv.cdl").read_text().startswith(".SUBCKT")
    assert f'LVS SOURCE PATH "{out / "inv.cdl"}"' in (out / "rules.txt").read_text()
    assert 'simViewName = "schematic"' in (ctx.run_dir / "si_inv" / "si.env").read_text()


# ---------------------------------------------------------------- PVS


async def test_pvs_drc_violations(work: Path) -> None:
    ctx = _ctx(work, pvs_binary=str(_fake_pvs(work, "drc_viol")), turbo=2)
    res = await vt.VirtuosoBackend().handle("verify.drc", _drc(), ctx)
    assert isinstance(res, DrcResult) and res.ok
    assert res.engine == "pvs" and res.violations == 3 and res.categories["M1.S.1"] == 2
    out = ctx.run_dir / "pvs_drc"
    args = (out / "args.txt").read_text()
    assert args == (
        f"-drc -top_cell inv -gds {work / 'inv.gds'} -run_dir {out / 'pvs_run'} -dp 2 "
        f"{work / 'deck.rul'}"
    )
    assert load_markers("j", ctx.run_dir).categories


async def test_pvs_drc_clean(work: Path) -> None:
    ctx = _ctx(work, pvs_binary=str(_fake_pvs(work, "drc_clean")))
    res = await vt.VirtuosoBackend().handle("verify.drc", _drc(), ctx)
    assert res.ok and isinstance(res, DrcResult) and res.violations == 0


@pytest.mark.parametrize(("scenario", "match"), [("lvs_ok", True), ("lvs_bad", False)])
async def test_pvs_lvs(work: Path, scenario: str, match: bool) -> None:
    ctx = _ctx(work, pvs_binary=str(_fake_pvs(work, scenario)))
    res = await vt.VirtuosoBackend().handle("verify.lvs", _lvs(), ctx)
    assert isinstance(res, LvsResult) and res.match is match and res.ok
    args = (ctx.run_dir / "pvs_lvs" / "args.txt").read_text()
    assert f"-lvs -top_cell inv -gds {work / 'inv.gds'} -source_cdl {work / 'inv.cdl'}" in args
    assert "-source_top_cell inv" in args
    if not match:
        assert "Net mismatches: 1" in res.mismatches


async def test_engine_chosen_by_setting_and_option(work: Path) -> None:
    ctx = _ctx(
        work,
        calibre_binary=str(_fake_calibre(work, "drc_clean")),
        pvs_binary=str(_fake_pvs(work, "drc_clean")),
        verify_engine="calibre",
    )
    be = vt.VirtuosoBackend()
    assert (await be.handle("verify.drc", _drc(), ctx)).engine == "calibre"  # type: ignore[attr-defined]
    res = await be.handle("verify.drc", _drc(options={"engine": "pvs"}), ctx)
    assert res.engine == "pvs"  # type: ignore[attr-defined]


# ---------------------------------------------------------------- errors, decks, probe


async def test_missing_binary(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(work / "empty"))
    monkeypatch.delenv("MGC_HOME", raising=False)
    res = await vt.VirtuosoBackend().handle("verify.drc", _drc(), _ctx(work))
    assert not res.ok and "no verification engine found" in res.messages[0]
    ctx = _ctx(work, verify_engine="calibre")
    res = await vt.VirtuosoBackend().handle("verify.lvs", _lvs(), ctx)
    assert not res.ok and "calibre not found" in res.messages[0]


async def test_missing_deck(work: Path) -> None:
    ctx = _ctx(work, calibre_binary=str(_fake_calibre(work, "drc_clean")))
    res = await vt.VirtuosoBackend().handle("verify.drc", _drc(deck=None), ctx)
    assert not res.ok and "no DRC deck" in res.messages[0]
    res = await vt.VirtuosoBackend().handle("verify.drc", _drc(deck="nope.rul"), ctx)
    assert not res.ok and "DRC deck not found" in res.messages[0]


async def test_pdk_without_deck_field(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdk = PdkDescriptor(name="ihp-sg13g2", drc_deck_pvs="drc.pvl")
    monkeypatch.setattr(
        "aicdo.pdks.load_pdk",
        lambda name, root=None, roots=None: pdk.with_root(work),
    )
    ctx = _ctx(work, calibre_binary=str(_fake_calibre(work, "drc_clean")))
    req = _drc(deck=None, pdk="ihp-sg13g2")
    res = await vt.VirtuosoBackend().handle("verify.drc", req, ctx)
    assert not res.ok and "has no drc_deck_calibre" in res.messages[0]
    res = await vt.VirtuosoBackend().handle("verify.lvs", _lvs(deck=None, pdk="ihp-sg13g2"), ctx)
    assert not res.ok and "has no lvs_deck_calibre" in res.messages[0]


async def test_deck_precedence(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for n in ("pdk.rul", "setting.rul", "opt.rul"):
        (work / n).write_text("//")
    pdk = PdkDescriptor(name="p", drc_deck_calibre="pdk.rul", lvs_deck_pvs="pdk.rul")
    monkeypatch.setattr(
        "aicdo.pdks.load_pdk",
        lambda name, root=None, roots=None: pdk.with_root(work),
    )
    cal = str(_fake_calibre(work, "drc_clean"))
    be = vt.VirtuosoBackend()
    ctx = _ctx(work, calibre_binary=cal)
    await be.handle("verify.drc", _drc(deck=None, pdk="p"), ctx)
    assert f'INCLUDE "{work / "pdk.rul"}"' in (ctx.run_dir / "calibre_drc/rules.txt").read_text()
    ctx = _ctx(work, calibre_binary=cal, drc_deck="setting.rul")
    await be.handle("verify.drc", _drc(deck=None, pdk="p"), ctx)
    assert 'setting.rul"' in (ctx.run_dir / "calibre_drc/rules.txt").read_text()
    await be.handle("verify.drc", _drc(deck=None, options={"deck": "opt.rul"}), ctx)
    assert 'opt.rul"' in (ctx.run_dir / "calibre_drc/rules.txt").read_text()


async def test_gds_needs_cell_and_existing_files(work: Path) -> None:
    ctx = _ctx(work, calibre_binary=str(_fake_calibre(work, "drc_clean")))
    be = vt.VirtuosoBackend()
    res = await be.handle("verify.drc", _drc(cell=None), ctx)
    assert not res.ok and "'cell' is required" in res.messages[0]
    res = await be.handle("verify.drc", _drc(layout_path="gone.gds"), ctx)
    assert not res.ok and "GDS not found" in res.messages[0]
    res = await be.handle("verify.lvs", _lvs(netlist_path="gone.cdl"), ctx)
    assert not res.ok and "netlist not found" in res.messages[0]


def test_capabilities_and_pdk_fields() -> None:
    caps = vt.VirtuosoBackend().capabilities()
    assert {"verify.drc", "verify.lvs"} <= set(caps)
    assert "calibre" in caps["verify.drc"].features["engines"]
    d = PdkDescriptor(name="x")
    assert d.drc_deck_calibre is None and d.lvs_deck_pvs is None


async def test_probe_reports_engines(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    monkeypatch.setenv("PATH", str(work / "empty"))
    monkeypatch.delenv("MGC_HOME", raising=False)
    be = vt.VirtuosoBackend()
    res = await be.probe(_ctx(work))
    assert not res.available and res.details["verify"] == {
        "engines": {"pvs": None, "calibre": None},
        "selected": None,
    }
    cal = str(_fake_calibre(work, "drc_clean"))
    res = await be.probe(_ctx(work, calibre_binary=cal))
    assert res.available and "error" not in res.details
    assert res.details["verify"]["engines"] == {"pvs": None, "calibre": cal}
    assert res.details["verify"]["selected"] == "calibre"
