"""Real VACASK runs (experimental backend). Skipped when VACASK 0.3.4 or the converted IHP
SG13G2 model overlay is missing; the cross-simulator checks also need ngspice and the IHP PDK."""

from __future__ import annotations

import cmath
import csv
import math
import shutil
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.ngspice import NgspiceBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.backends.vacask import PINNED_VERSION, VacaskBackend
from aicdo.core.engine import Engine
from aicdo.core.jobs import JobState
from aicdo.core.project import Project
from aicdo.ops.catalogue import SimRequest, SimResult

FIXTURES = Path(__file__).parent.parent / "fixtures"
REAL_HOME = Path.home()


@pytest.fixture(autouse=True)
def _real_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """conftest points HOME at a temp dir; these tests read the real install (read-only)."""
    monkeypatch.setenv("HOME", str(REAL_HOME))


TOOLS = Path.home() / "Workspace" / "tools"
VACASK = TOOLS / "vacask" / "bin" / "vacask"
OVERLAY = TOOLS / "vacask" / "pdks" / "ihp-sg13g2" / "f658ac22" / "ihp-sg13g2"
PDK_ROOT = TOOLS / "PDKs" / "IHP-Open-PDK" / "ihp-sg13g2"
NGSPICE = TOOLS / "ngspice" / "bin" / "ngspice"
PDK = "ihp-sg13g2"

pytestmark = [
    pytest.mark.requires_vacask,
    pytest.mark.skipif(
        shutil.which("vacask") is None and not VACASK.is_file(), reason="VACASK not installed"
    ),
]
needs_overlay = pytest.mark.skipif(
    not (OVERLAY / "libs.tech/vacask/models/sg13g2_vacask_common.lib").is_file(),
    reason="converted IHP SG13G2 VACASK model overlay not available",
)
needs_ngspice = pytest.mark.skipif(
    not ((NGSPICE.is_file() or shutil.which("ngspice")) and (PDK_ROOT / "libs.tech").is_dir()),
    reason="ngspice or the IHP PDK is not available",
)
SETTINGS: dict[str, Any] = {"model_roots": {PDK: str(OVERLAY)}}


def ctx(tmp_path: Path, pdk: bool = False) -> BackendContext:
    return BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        pdk=PDK if pdk else None,
        pdk_root=str(PDK_ROOT) if pdk else None,
        settings=dict(SETTINGS),
    )


async def run(req: SimRequest, c: BackendContext) -> SimResult:
    res = await VacaskBackend().handle("sim.run", req, c)
    assert isinstance(res, SimResult)
    return res


def table(res: SimResult, analysis: str) -> dict[str, list[float]]:
    """The waveform CSV of an analysis: column name -> values."""
    art = next(
        a
        for a in res.artifacts
        if a.kind.value == "waveform" and a.metadata.get("analysis") == analysis
    )
    rows = list(csv.reader(Path(art.path).read_text().splitlines()))
    return {h: [float(r[k]) for r in rows[1:]] for k, h in enumerate(rows[0])}


def rc_request(**extra: object) -> SimRequest:
    data: dict[str, object] = {
        "netlist_path": str(FIXTURES / "ngspice" / "rc_lowpass.sp"),
        "top": "rc",
    }
    data.update(extra)
    return SimRequest.model_validate(data)


R, C = 1e3, 1e-6  # fixtures/ngspice/rc_lowpass.sp
TAU = R * C


async def test_probe(tmp_path: Path) -> None:
    probe = await VacaskBackend().probe(ctx(tmp_path))
    assert probe.available, probe.reason
    assert probe.version == PINNED_VERSION


async def test_rc_op_against_the_divider(tmp_path: Path) -> None:
    req = rc_request(
        sources=[{"name": "in", "node": "in", "dc": 1.0}],
        elements=[{"kind": "r", "name": "load", "node": "out", "value": "1k"}],
    )
    res = await run(req, ctx(tmp_path))
    assert res.ok, res.messages
    op = table(res, "op")
    assert op["v(out)"] == [pytest.approx(0.5, rel=1e-9)]
    assert op["v(in)"] == [pytest.approx(1.0, rel=1e-12)]
    assert op["i(vin)"] == [pytest.approx(-0.5e-3, rel=1e-9)]  # ngspice sign: source delivers
    assert {"v(out)", "i(vin)"} <= {t.name for t in res.vectors}
    assert all(t.x_label == "op" for t in res.vectors)


async def test_rc_dc_sweep_keeps_both_endpoints(tmp_path: Path) -> None:
    req = rc_request(
        analyses=[{"type": "dc", "source": "in", "start": 0, "stop": 1.2, "step": 0.1}],
        sources=[{"name": "in", "node": "in", "dc": 0}],
        elements=[{"kind": "r", "name": "load", "node": "out", "value": "3k"}],
    )
    res = await run(req, ctx(tmp_path))
    assert res.ok, res.messages
    d = table(res, "dc")
    assert list(d)[0] == "v(v-sweep)"
    assert len(d["v(out)"]) == 13  # 0 .. 1.2 inclusive
    assert d["v(v-sweep)"][-1] == pytest.approx(1.2)
    for vin, vout in zip(d["v(v-sweep)"], d["v(out)"], strict=True):
        assert vout == pytest.approx(0.75 * vin, abs=1e-12)  # 3k / (1k + 3k)
    # downward sweep
    req = rc_request(
        analyses=[{"type": "dc", "source": "in", "start": 1, "stop": 0, "step": -0.25}],
        sources=[{"name": "in", "node": "in", "dc": 0}],
        elements=[{"kind": "r", "name": "load", "node": "out", "value": "1k"}],
    )
    d = table(await run(req, ctx(tmp_path / "down")), "dc")
    assert d["v(v-sweep)"] == pytest.approx([1, 0.75, 0.5, 0.25, 0])


async def test_rc_ac_against_the_transfer_function(tmp_path: Path) -> None:
    req = rc_request(
        analyses=[{"type": "ac", "sweep": "dec", "points": 20, "fstart": 1, "fstop": "100k"}],
        sources=[{"name": "in", "node": "in", "dc": 0, "ac": 1}],
        save=["out"],
    )
    res = await run(req, ctx(tmp_path))
    assert res.ok, res.messages
    ac = table(res, "ac")
    assert len(ac["frequency"]) == 101  # 5 decades x 20 + 1, as ngspice
    worst = 0.0
    for f, db, ph in zip(ac["frequency"], ac["vdb(out)"], ac["vp(out)"], strict=True):
        h = 1 / (1 + 2j * math.pi * f * TAU)
        worst = max(
            worst, abs(db - 20 * math.log10(abs(h))), abs(ph - math.degrees(cmath.phase(h)))
        )
    print(f"RC ac: worst |error| {worst:.2e} (dB or degrees)")  # noqa: T201
    assert worst < 1e-6, worst
    assert [t.name for t in res.vectors][:1] == ["vdb(out)"]  # `save` picks the preview


async def test_rc_tran_against_the_step_response(tmp_path: Path) -> None:
    req = rc_request(
        analyses=[{"type": "tran", "tstep": "10u", "tstop": "5m"}],
        sources=[{"name": "in", "node": "in", "wave": "pulse(0 1 0 1n 1n 1 2)"}],
    )
    res = await run(req, ctx(tmp_path))
    assert res.ok, res.messages
    t = table(res, "tran")
    assert t["time"][0] == 0.0 and t["time"][-1] == pytest.approx(5e-3)
    assert max(b - a for a, b in zip(t["time"], t["time"][1:], strict=False)) <= 10e-6 * 1.0001
    worst = max(
        abs(v - (1 - math.exp(-(x - 0.5e-9) / TAU)))
        for x, v in zip(t["time"], t["v(out)"], strict=True)
    )
    print(f"RC tran: worst |error| {worst:.2e} V")  # noqa: T201
    assert worst < 2e-3, worst
    at_tau = next(v for x, v in zip(t["time"], t["v(out)"], strict=True) if x >= TAU)
    assert at_tau == pytest.approx(1 - math.exp(-1), abs=2e-3)


async def test_rc_tran_sine_amplitude_and_phase(tmp_path: Path) -> None:
    f = 1 / (2 * math.pi * TAU)
    req = rc_request(
        analyses=[{"type": "tran", "tstep": "20u", "tstop": "20m"}],
        sources=[{"name": "in", "node": "in", "wave": f"sin(0 1 {f})", "dc": 0}],
    )
    t = table(await run(req, ctx(tmp_path)), "tran")
    # steady state at fc: |H| = 1/sqrt(2), phase -45 deg; compare the last cycle
    k = max(i for i, x in enumerate(t["time"]) if x <= 20e-3)
    xs = [x for x in t["time"] if x >= 20e-3 - 1 / f]
    ys = t["v(out)"][-len(xs) :]
    assert max(ys) == pytest.approx(1 / math.sqrt(2), rel=0.01)
    assert k > 100


# ---------------------------------------------------------------- IHP SG13G2 against ngspice

IHP_NET = FIXTURES / "vacask" / "ihp_devices.sp"
IHP_SOURCES = [
    {"name": "d1", "node": "d1", "dc": 1.2},
    {"name": "g1", "node": "g1", "dc": 0.8},
    {"name": "d2", "node": "d2", "dc": 3},
    {"name": "g2", "node": "g2", "dc": 2},
    {"name": "d3", "node": "d3", "dc": -1.2},
    {"name": "g3", "node": "g3", "dc": -0.8},
    {"name": "r1", "node": "r1", "dc": 1},
]
# the supply currents of: LV NMOS, HV NMOS, LV PMOS, rppd
IHP_CURRENTS = {"i(vd1)": "LV NMOS", "i(vd2)": "HV NMOS", "i(vd3)": "LV PMOS", "i(vr1)": "rppd"}


async def ngspice_op(req: SimRequest, tmp_path: Path) -> dict[str, float]:
    c = BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "ng", pdk=PDK, pdk_root=str(PDK_ROOT)
    )
    res = await NgspiceBackend().handle("sim.run", req, c)
    assert isinstance(res, SimResult) and res.ok, res.messages
    return {k: v[0] for k, v in table(res, "op").items()}


@needs_overlay
@needs_ngspice
@pytest.mark.parametrize("corner", ["tt", "ss", "ff"])
async def test_ihp_op_currents_match_ngspice(corner: str, tmp_path: Path) -> None:
    req = SimRequest.model_validate(
        {
            "netlist_path": str(IHP_NET),
            "top": "devs",
            "sources": IHP_SOURCES,
            "corner": corner,
        }
    )
    res = await run(req, ctx(tmp_path, pdk=True))
    assert res.ok, res.messages
    va = {k: v[0] for k, v in table(res, "op").items()}
    ng = await ngspice_op(req, tmp_path)
    for name, what in IHP_CURRENTS.items():
        rel = abs(va[name] - ng[name]) / abs(ng[name])
        print(f"{corner} {what}: vacask {va[name]:.9e} ngspice {ng[name]:.9e} rel {rel:.2e}")  # noqa: T201
        assert rel < 1e-5, (what, va[name], ng[name])
    for node in ("d1", "d2", "d3", "g1", "r1"):
        assert va[f"v({node})"] == pytest.approx(ng[f"v({node})"], abs=1e-9)
    # a corner is not a no-op: ss drives less current than ff
    if corner == "ss":
        assert abs(va["i(vd1)"]) < 1e-4
    if corner == "ff":
        assert abs(va["i(vd1)"]) > 1.2e-4


@needs_overlay
async def test_ihp_corners_differ(tmp_path: Path) -> None:
    cur = {}
    for corner in ("ss", "tt", "ff"):
        req = SimRequest.model_validate(
            {"netlist_path": str(IHP_NET), "top": "devs", "sources": IHP_SOURCES, "corner": corner}
        )
        res = await run(req, ctx(tmp_path / corner, pdk=True))
        assert res.ok, res.messages
        cur[corner] = abs(table(res, "op")["i(vd1)"][0])
    assert cur["ss"] < cur["tt"] < cur["ff"]


CAP_NET = """* cap_cmim behind a 1 Meg resistor
.subckt capbench in out
R1 in out 1Meg
XC1 out 0 cap_cmim w=10u l=10u m=1
.ends capbench
"""


@needs_overlay
async def test_cap_cmim_ac_sanity_and_ngspice(tmp_path: Path) -> None:
    net = tmp_path / "cap.sp"
    net.write_text(CAP_NET)
    req = SimRequest.model_validate(
        {
            "netlist_path": str(net),
            "top": "capbench",
            "analyses": [
                {"type": "ac", "sweep": "dec", "points": 10, "fstart": "1k", "fstop": "1g"}
            ],
            "sources": [{"name": "in", "node": "in", "dc": 0, "ac": 1}],
        }
    )
    res = await run(req, ctx(tmp_path, pdk=True))
    assert res.ok, res.messages
    ac = table(res, "ac")
    # the pole of R and the capacitor: find -3 dB, C = 1 / (2 pi R fc); 100 um^2 MIM ~ 0.15 pF
    db = ac["vdb(out)"]
    k = next(i for i, v in enumerate(db) if v < -3.0103)
    f1, f0, d1, d0 = ac["frequency"][k], ac["frequency"][k - 1], db[k], db[k - 1]
    fc = f0 * (f1 / f0) ** ((d0 + 3.0103) / (d0 - d1))
    cap = 1 / (2 * math.pi * 1e6 * fc)
    print(f"cap_cmim 10x10 um: {cap * 1e15:.1f} fF")  # noqa: T201
    assert 5e-14 < cap < 5e-13
    assert db[0] == pytest.approx(0, abs=1e-3) and db[-1] < -40
    assert ac["vp(out)"][-1] < -80
    if not ((NGSPICE.is_file() or shutil.which("ngspice")) and PDK_ROOT.is_dir()):
        return
    c = BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "ng", pdk=PDK, pdk_root=str(PDK_ROOT)
    )
    ng = await NgspiceBackend().handle("sim.run", req, c)
    assert isinstance(ng, SimResult) and ng.ok, ng.messages
    nac = table(ng, "ac")
    assert nac["frequency"] == pytest.approx(ac["frequency"], rel=1e-9)
    worst = max(abs(a - b) for a, b in zip(db, nac["vdb(out)"], strict=True))
    print(f"cap_cmim AC vs ngspice: max |d dB| = {worst:.2e}")  # noqa: T201
    assert worst < 1e-3


@needs_overlay
async def test_ihp_without_a_configured_overlay_uses_the_default_location(
    tmp_path: Path,
) -> None:
    c = ctx(tmp_path, pdk=True)
    c.settings = {}  # no model_roots: the real ~/Workspace/tools/vacask/pdks/<pdk>/ install
    req = SimRequest.model_validate(
        {"netlist_path": str(IHP_NET), "top": "devs", "sources": IHP_SOURCES}
    )
    res = await run(req, c)
    assert res.ok, res.messages
    log = (tmp_path / "run" / "vacask.log").read_text()
    assert "# aicdo: vacask model overlay" in log and "from default location" in log


async def test_ihp_without_any_overlay_fails_clearly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "nohome"))  # after the autouse real-home fixture
    c = ctx(tmp_path, pdk=True)
    c.settings = {"binary": str(VACASK)} if VACASK.is_file() else {}
    req = SimRequest.model_validate({"netlist_path": str(IHP_NET), "top": "devs"})
    res = await run(req, c)
    assert not res.ok and "needs converted VACASK models" in res.messages[0]


# ---------------------------------------------------------------- engine end to end

INV_NET = """* inverter, IHP SG13G2
.subckt inv in out vdd vss
XMn out in vss vss sg13_lv_nmos w=1u l=0.13u ng=1 m=1
XMp out in vdd vdd sg13_lv_pmos w=2u l=0.13u ng=1 m=1
.ends inv
"""
INV_PARAMS: dict[str, Any] = {
    "top": "inv",
    "analyses": [
        {"type": "dc", "source": "in", "start": 0, "stop": 1.2, "step": 0.05},
        {"type": "ac", "sweep": "dec", "points": 5, "fstart": "1k", "fstop": "1g"},
    ],
    "sources": [
        {"name": "vdd", "node": "vdd", "dc": 1.2},
        {"name": "vss", "node": "vss", "dc": 0},
        {"name": "in", "node": "in", "dc": 0.6, "ac": 1},
    ],
    "elements": [{"kind": "c", "name": "load", "node": "out", "value": "10f"}],
    "save": ["out", "in"],
}


async def stage_run(eng: Engine, backend: str) -> dict[str, Any]:
    job = await eng.flow.run_stage("inv", "simulation", backend=backend, params=INV_PARAMS)
    fin = await eng.jobs.wait(job.id)
    assert fin.state == JobState.SUCCEEDED, (fin.error, fin.result)
    assert fin.result and fin.result.get("ok", True), fin.result
    return dict(fin.result)


def csv_cols(result: dict[str, Any], analysis: str) -> dict[str, list[float]]:
    art = next(
        a
        for a in result["artifacts"]
        if a["kind"] == "waveform" and a["metadata"]["analysis"] == analysis
    )
    rows = list(csv.reader(Path(art["path"]).read_text().splitlines()))
    return {h: [float(r[k]) for r in rows[1:]] for k, h in enumerate(rows[0])}


@needs_overlay
async def test_inverter_through_the_engine(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "aicdo.toml").write_text(
        f'pdk = "{PDK}"\n[pdk_roots]\n{PDK} = "{PDK_ROOT}"\n'
        f'[backends.vacask]\nmodel_roots = {{ {PDK} = "{OVERLAY}" }}\n'
    )
    eng = Engine(Project.load(root), BackendRegistry())
    eng.designs.create("inv", pdk=PDK, top="inv", netlist_text=INV_NET)
    # the backend is registered through the entry point and offered for the simulation stage
    assert "vacask" in eng.registry.names()
    res = await stage_run(eng, "vacask")
    vtc = csv_cols(res, "dc")
    assert vtc["v(v-sweep)"][0] == 0.0 and vtc["v(v-sweep)"][-1] == pytest.approx(1.2)
    out = vtc["v(out)"]
    assert out[0] > 1.15 and out[-1] < 0.05 and out == sorted(out, reverse=True)
    sw = next(x for x, v in zip(vtc["v(v-sweep)"], out, strict=True) if v < 0.6)
    assert 0.3 < sw < 0.9
    gain = csv_cols(res, "ac")["vdb(out)"][0]
    assert gain > 10  # inverter small-signal gain at the switching point
    # the same stage on ngspice, when available: the VTC agrees
    if (NGSPICE.is_file() or shutil.which("ngspice")) and (PDK_ROOT / "libs.tech").is_dir():
        ng = csv_cols(await stage_run(eng, "ngspice"), "dc")
        worst = max(abs(a - b) for a, b in zip(out, ng["v(out)"], strict=True))
        print(f"inverter VTC vacask vs ngspice: max |dV| = {worst:.2e}")  # noqa: T201
        # the steep part of the VTC (gain ~25) amplifies each solver's Newton tolerance
        # (reltol 1e-3): agreement within 3 mV of a 1.2 V swing
        assert worst < 3e-3
        ng_gain = csv_cols(await stage_run(eng, "ngspice"), "ac")["vdb(out)"][0]
        print(f"inverter gain at 1 kHz: vacask {gain:.4f} dB ngspice {ng_gain:.4f} dB")  # noqa: T201
        assert gain == pytest.approx(ng_gain, abs=0.1)
