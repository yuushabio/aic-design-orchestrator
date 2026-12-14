from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

import aicdo.backends.virtuoso as vt
from aicdo.backends.base import BackendContext
from aicdo.backends.virtuoso import spectre
from aicdo.ir.artifact import ArtifactKind
from aicdo.ops.catalogue import (
    AcAnalysis,
    DcAnalysis,
    OpAnalysis,
    SimMeasure,
    SimRequest,
    SimResult,
    SimSource,
    TranAnalysis,
)

FIX = Path(__file__).parent.parent / "fixtures" / "virtuoso" / "spectre"


def _ctx(tmp_path: Path, **settings: object) -> BackendContext:
    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", settings=dict(settings))


def _request(**kw: object) -> SimRequest:
    base: dict[str, object] = {
        "netlist_path": "rc.sp",
        "top": "rc",
        "analyses": [
            OpAnalysis(),
            DcAnalysis(source="in", start=0, stop="1.2", step="100m"),
            AcAnalysis(sweep="dec", points=10, fstart=1, fstop="1meg"),
            TranAnalysis(tstep="1n", tstop="10n", uic=True),
        ],
        "sources": [
            SimSource(name="in", node="in", dc=0.6, ac=1, wave="pulse(0 1.2 0 1n 1n 5n 10n)")
        ],
        "temperature": 27,
        "corner": "tt",
        "save": ["out"],
        "options": {
            "model_files": json.dumps(
                [["/pdk/models.lib", "{corner}"], ["/pdk/extra.scs", "mos_tt"]]
            )
        },
    }
    base.update(kw)
    return SimRequest(**base)


GOLDEN = """\
// aicdo Spectre deck
simulator lang=spectre
include "/pdk/extra.scs" section=mos_tt
simulator lang=spice
.lib "/pdk/models.lib" tt
.include "/w/design.sp"
xdut in out rc
Vin in 0 dc 0.6 ac 1.0 pulse(0 1.2 0 1n 1n 5n 10n)
simulator lang=spectre
options1 options temp=27.0
op1 dc
dc2 dc dev=Vin param=dc start=0.0 stop=1.2 step=0.1
ac3 ac start=1.0 stop=1000000.0 dec=10
tran4 tran stop=1e-08 step=1e-09 ic=node
save out
"""


def test_spice_number() -> None:
    assert spectre.spice_number("1meg") == 1e6
    assert spectre.spice_number("100m") == pytest.approx(0.1)
    assert spectre.spice_number("2.5u") == pytest.approx(2.5e-6)
    assert spectre.spice_number(3) == 3.0
    with pytest.raises(ValueError):
        spectre.spice_number("abc")


def test_deck_golden() -> None:
    req = _request(measures=[SimMeasure(name="vmax", analysis="tran", expr="max v(out)")])
    models = spectre.model_files(req)
    deck = spectre.build_deck(req, (FIX / "rc.sp").read_text(), "/w/design.sp", models)
    assert deck.text == GOLDEN
    assert deck.analyses == [("op1", "dc"), ("dc2", "dc"), ("ac3", "ac"), ("tran4", "tran")]
    assert len(deck.unsupported) == 1 and "vmax" in deck.unsupported[0]


def test_deck_oct_and_control() -> None:
    req = _request(
        analyses=[AcAnalysis(sweep="oct", points=2, fstart=1, fstop=8)],
        control="// raw",
        sources=[],
        options={},
        save=[],
    )
    deck = spectre.build_deck(req, "", "d.sp", spectre.model_files(req))
    assert "ac1 ac start=1.0 stop=8.0 log=7" in deck.text
    assert deck.text.endswith("// raw\n")


def test_model_files_from_pdk_field() -> None:
    req = _request(options={})
    assert spectre.model_files(req, {"spectre": {"libs": [["m.lib", None]]}}, "/root") == [
        spectre.ModelFile("/root/m.lib", "tt")
    ]
    assert spectre.model_files(req, {"spectre": {"libs": []}}) == []
    assert spectre.model_files(req, object()) == []


def test_parse_tran() -> None:
    d = spectre.parse_psf_ascii((FIX / "tran1.tran.tran").read_text())
    assert (d.analysis, d.kind, d.sweep) == ("tran1", "tran", "time")
    assert d.x == [0.0, 2.5e-9, 5e-9, 1e-8]
    assert [v.real for v in d.series["out"]] == [1.2, 1.1, 0.4, 0.01]
    assert set(d.series) == {"in", "out", "vin:p"}
    assert not d.complex_data


def test_parse_ac_complex() -> None:
    d = spectre.parse_psf_ascii((FIX / "ac1.ac").read_text())
    assert d.complex_data and d.x == [1.0, 100.0, 1000.0]
    assert d.series["out"][1] == complex(0.5, -0.5)
    cols = spectre.columns(d)
    assert cols["out"][1] == pytest.approx(0.5**0.5)
    assert cols["out:phase"][1] == pytest.approx(-45.0)


def test_parse_op_single_point() -> None:
    d = spectre.parse_psf_ascii((FIX / "op1.dc").read_text())
    assert d.sweep is None and d.x == [0.0]
    assert d.series["out"] == [0.6 + 0j]


def test_downsample() -> None:
    x = [float(i) for i in range(10000)]
    xs, ys = spectre.downsample(x, x)
    assert len(xs) <= 400 and xs[0] == 0 and xs[-1] == 9999 and xs == ys
    assert spectre.downsample([1.0], [2.0]) == ([1.0], [2.0])


def test_find_spectre(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AICDO_SPECTRE_BIN", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert spectre.find_spectre(None) is None
    exe = tmp_path / "spectre"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    assert spectre.find_spectre(None) == str(exe)
    assert spectre.find_spectre("/nonexistent/spectre") is None
    monkeypatch.setenv("AICDO_SPECTRE_BIN", str(exe))
    assert spectre.find_spectre(None) == str(exe)


def _fake_spectre(tmp_path: Path, fail: bool = False) -> Path:
    script = tmp_path / "fakebin" / "spectre"
    script.parent.mkdir(exist_ok=True)
    script.write_text(
        f"""#!{sys.executable}
import shutil, sys
from pathlib import Path
args = sys.argv[1:]
Path("args.txt").write_text(" ".join(args))
print("fake spectre")
if {fail!r}:
    print("ERROR (SFE-23): bad deck")
    sys.exit(1)
raw = Path(args[args.index("-raw") + 1])
raw.mkdir(parents=True, exist_ok=True)
for f in Path({str(FIX)!r}).iterdir():
    if f.name != "rc.sp":
        shutil.copy(f, raw / f.name)
(raw / "logFile").write_text("not psf")
"""
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


async def test_sim_run_full_path(tmp_path: Path) -> None:
    (tmp_path / "rc.sp").write_text((FIX / "rc.sp").read_text())
    ctx = _ctx(tmp_path, spectre_binary=str(_fake_spectre(tmp_path)))
    res = await vt.VirtuosoBackend().handle("sim.run", _request(), ctx)
    assert isinstance(res, SimResult) and res.ok, res.messages
    out = ctx.run_dir / "spectre"
    assert (out / "args.txt").read_text() == (
        f"+escchars -format psfascii -raw {out / 'psf'} deck.scs"
    )
    deck = (out / "deck.scs").read_text()
    assert "xdut in out rc" in deck and f'.include "{out / "design.sp"}"' in deck
    assert ".end\n" not in (out / "design.sp").read_text()
    by_an = {(t.analysis, t.name) for t in res.vectors}
    assert ("tran1", "out") in by_an and ("ac1", "out:phase") in by_an and ("op1", "out") in by_an
    assert all(len(t.x) == len(t.y) <= 400 for t in res.vectors)
    wf = [a for a in res.artifacts if a.kind == ArtifactKind.WAVEFORM]
    assert {a.metadata["analysis"] for a in wf} == {"tran1", "ac1", "op1"}
    csv = Path(next(a.path for a in wf if a.metadata["analysis"] == "tran1")).read_text()
    assert csv.splitlines()[0] == "time,in,out,vin:p" and len(csv.splitlines()) == 5
    assert any(a.kind == ArtifactKind.LOG for a in res.artifacts)
    assert any(a.metadata.get("role") == "deck" for a in res.artifacts)
    assert res.n_points == 4


async def test_sim_run_unsupported_measure_message(tmp_path: Path) -> None:
    (tmp_path / "rc.sp").write_text((FIX / "rc.sp").read_text())
    ctx = _ctx(tmp_path, spectre_binary=str(_fake_spectre(tmp_path)))
    req = _request(measures=[SimMeasure(name="vmax", expr="max v(out)")])
    res = await vt.VirtuosoBackend().handle("sim.run", req, ctx)
    assert res.ok and any("vmax" in m and "not evaluated" in m for m in res.messages)
    assert isinstance(res, SimResult) and res.measures == {}


async def test_sim_run_tool_failure(tmp_path: Path) -> None:
    (tmp_path / "rc.sp").write_text((FIX / "rc.sp").read_text())
    ctx = _ctx(tmp_path, spectre_binary=str(_fake_spectre(tmp_path, fail=True)))
    res = await vt.VirtuosoBackend().handle("sim.run", _request(), ctx)
    assert not res.ok and any("SFE-23" in m for m in res.messages)
    assert isinstance(res, SimResult)


async def test_sim_run_missing_binary_and_netlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AICDO_SPECTRE_BIN", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    res = await vt.VirtuosoBackend().handle("sim.run", _request(), _ctx(tmp_path))
    assert not res.ok and "spectre not found" in res.messages[0]
    ctx = _ctx(tmp_path, spectre_binary=str(_fake_spectre(tmp_path)))
    res = await vt.VirtuosoBackend().handle("sim.run", _request(), ctx)
    assert not res.ok and "netlist not found" in res.messages[0]


async def test_probe_reports_spectre(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AICDO_SPECTRE_BIN", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    b = vt.VirtuosoBackend()
    res = await b.probe(_ctx(tmp_path))
    assert not res.available and res.details["spectre"]["available"] is False
    res = await b.probe(_ctx(tmp_path, spectre_binary=str(_fake_spectre(tmp_path))))
    assert res.available and res.details["skill"]["available"] is False
    assert "sim.run" in b.capabilities() and "sim" in b.domains
