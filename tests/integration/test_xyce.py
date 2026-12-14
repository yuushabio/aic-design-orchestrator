"""Real Xyce runs. Skipped when Xyce, its PSP103 plugin or the IHP PDK is missing."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.xyce import DEFAULT_PLUGINS, XyceBackend
from aicdo.ops.catalogue import SimRequest, SimResult

FIXTURES = Path(__file__).parent.parent / "fixtures"
PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"


def make_ctx(tmp_path: Path, pdk: str | None = None) -> BackendContext:
    return BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        pdk=pdk,
        pdk_root=str(PDK_ROOT) if pdk else None,
    )


pytestmark = [
    pytest.mark.requires_xyce,
    pytest.mark.skipif(
        XyceBackend.binary(make_ctx(Path("."))) is None, reason="Xyce not installed"
    ),
]
needs_pdk = pytest.mark.skipif(
    not (PDK_ROOT / "libs.tech/xyce/models/cornerMOSlv.lib").is_file()
    or not all(p.is_file() for p in DEFAULT_PLUGINS),
    reason="IHP PDK or the Xyce PSP103 plugin is not available",
)


async def run(req: SimRequest, ctx: BackendContext) -> SimResult:
    res = await XyceBackend().handle("sim.run", req, ctx)
    assert isinstance(res, SimResult)
    return res


def rc_request(**extra: object) -> SimRequest:
    data: dict[str, object] = {
        "netlist_path": str(FIXTURES / "ngspice" / "rc_lowpass.sp"),
        "top": "rc",
    }
    data.update(extra)
    return SimRequest.model_validate(data)


async def test_probe(tmp_path: Path) -> None:
    probe = await XyceBackend().probe(make_ctx(tmp_path))
    assert probe.available
    assert probe.version


async def test_rc_lowpass_ac(tmp_path: Path) -> None:
    req = rc_request(
        analyses=[{"type": "ac", "sweep": "dec", "points": 50, "fstart": 1, "fstop": "100k"}],
        sources=[{"name": "in", "node": "in", "ac": 1}],
        measures=[{"name": "fc", "expr": "when vdb(out)=-3.0103"}],
    )
    res = await run(req, make_ctx(tmp_path))
    assert res.ok, res.messages
    fc = res.measures["fc"]
    assert isinstance(fc, float)
    print("Xyce RC fc:", fc, "n_points", res.n_points)
    assert fc == pytest.approx(1 / (2 * math.pi * 1e3 * 1e-6), rel=0.03)
    assert {"vdb(out)", "vp(out)"} <= {t.name for t in res.vectors}
    assert len(res.vectors) <= 8
    assert {a.kind.value for a in res.artifacts} >= {"waveform", "spice", "log"}
    wave = next(a for a in res.artifacts if a.kind.value == "waveform")
    assert Path(wave.path).read_text().splitlines()[0].startswith("frequency,")
    assert res.n_points == 251


async def test_rc_tran_measure(tmp_path: Path) -> None:
    req = rc_request(
        analyses=[{"type": "tran", "tstep": "10u", "tstop": "5m"}],
        sources=[{"name": "in", "node": "in", "wave": "pulse(0 1 0 1n 1n 10m 20m)"}],
        measures=[{"name": "v1", "expr": "find v(out) at=1m"}],
    )
    res = await run(req, make_ctx(tmp_path))
    assert res.ok, res.messages
    print("Xyce RC tran v(1ms):", res.measures["v1"])
    assert res.measures["v1"] == pytest.approx(1 - math.exp(-1), rel=0.02)


async def test_multi_analysis_op_dc_temp(tmp_path: Path) -> None:
    req = rc_request(
        analyses=[
            {"type": "op"},
            {"type": "dc", "source": "in", "start": 0, "stop": 1, "step": 0.5},
            {"type": "ac", "sweep": "dec", "points": 5, "fstart": 1, "fstop": 1000},
        ],
        sources=[{"name": "in", "node": "in", "dc": 1, "ac": 1}],
        temperature=50,
    )
    res = await run(req, make_ctx(tmp_path))
    assert res.ok, res.messages
    assert {a.metadata["analysis"] for a in res.artifacts if a.kind.value == "waveform"} == {
        "op",
        "dc",
        "ac",
    }
    dc = next(t for t in res.vectors if t.analysis == "dc" and t.name == "v(out)")
    assert dc.x_label == "vin"
    assert dc.y == pytest.approx([0.0, 0.5, 1.0])


async def test_errors(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    res = await run(rc_request(netlist_path=str(tmp_path / "missing.sp")), ctx)
    assert not res.ok
    assert "netlist not found" in res.messages[0]
    net = tmp_path / "bad.sp"
    net.write_text("* bad\nR1 a b 1k\nXfoo a b nosuchsubckt\n")
    res = await run(SimRequest(netlist_path=str(net)), ctx)
    assert not res.ok
    assert any("NOSUCHSUBCKT" in m.upper() for m in res.messages)


@needs_pdk
async def test_ihp_ota5_ac(tmp_path: Path) -> None:
    ota = FIXTURES / "xschem" / "ota5t.spice"
    bench = tmp_path / "ota_bench.sp"
    bench.write_text(
        f"""* OTA bench: 20 uA bias through a diode-connected mirror, 1 pF load
.include {ota}
.subckt bench inp inn out vdd vss
Xota inp inn out vb vdd vss ota5t
Ib vdd vb 20u
XMref vb vb vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1
Cl out vss 1p
.ends bench
"""
    )
    req = SimRequest.model_validate(
        {
            "netlist_path": str(bench),
            "top": "bench",
            "analyses": [
                {"type": "op"},
                {"type": "ac", "sweep": "dec", "points": 20, "fstart": 1, "fstop": "10g"},
            ],
            "sources": [
                {"name": "vdd", "node": "vdd", "dc": 1.2},
                {"name": "vss", "node": "vss", "dc": 0},
                {"name": "inp", "node": "inp", "dc": 0.6, "ac": 0.5},
                {"name": "inn", "node": "inn", "dc": 0.6, "ac": -0.5},
            ],
            "measures": [
                {"name": "dcgain", "analysis": "ac", "expr": "max vdb(out)"},
                {"name": "gbw", "analysis": "ac", "expr": "when vdb(out)=0 fall=1"},
            ],
            "save": ["out", "inp"],
        }
    )
    res = await run(req, make_ctx(tmp_path, "ihp-sg13g2"))
    assert res.ok, res.messages
    dcgain, gbw = res.measures["dcgain"], res.measures["gbw"]
    print("Xyce OTA5 IHP tt:", res.measures, "n_points", res.n_points)
    assert isinstance(dcgain, float) and isinstance(gbw, float)
    assert dcgain == pytest.approx(25.07, abs=0.5)  # ngspice: 25.07 dB
    assert 1e5 < gbw < 1e10
    op = next(t for t in res.vectors if t.analysis == "op" and t.name == "v(out)")
    assert 0.1 < op.y[0] < 1.1
