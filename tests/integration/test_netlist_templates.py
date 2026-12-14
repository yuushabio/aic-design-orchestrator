"""The netlist templates in real ngspice with the PDK models (op / dc / ac / tran sanity).

Measured values are printed (run with `-s`). Skipped when ngspice or the PDK is missing.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.ngspice import NgspiceBackend
from aicdo.ops.catalogue import SimRequest, SimResult
from aicdo.pdks import load_pdk, pdk_roots_of
from aicdo.templates import list_templates, render_template

PDKS = Path.home() / "Workspace/tools/PDKs"
NGSPICE = Path.home() / "Workspace" / "tools" / "ngspice" / "bin" / "ngspice"
PDK_MARK = {
    "ihp-sg13g2": PDKS / "IHP-Open-PDK/ihp-sg13g2/libs.tech/ngspice/osdi/psp103.osdi",
    "sky130A": PDKS / "sky130A/libs.tech/ngspice/sky130.lib.spice",
}

pytestmark = [
    pytest.mark.requires_ngspice,
    pytest.mark.skipif(
        shutil.which("ngspice") is None and not NGSPICE.is_file(), reason="ngspice not installed"
    ),
]
PDK_PARAMS = [
    pytest.param(
        pdk,
        marks=pytest.mark.skipif(not marker.is_file(), reason=f"PDK {pdk} not available"),
    )
    for pdk, marker in PDK_MARK.items()
]


def make_ctx(tmp_path: Path, pdk: str) -> BackendContext:
    return BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        pdk=pdk,
        pdk_root=load_pdk(pdk, PDKS).pdk_root,
        pdk_roots=pdk_roots_of(PDKS),
    )


async def sim(tmp_path: Path, pdk: str, deck: str, **req: object) -> SimResult:
    """Simulate the bench subcircuit `bench` of `deck` (which `.include`s the rendered template)."""
    net = tmp_path / "bench.sp"
    net.write_text(deck)
    request = SimRequest.model_validate({"netlist_path": str(net), "top": "bench", **req})
    res = await NgspiceBackend().handle("sim.run", request, make_ctx(tmp_path, pdk))
    assert isinstance(res, SimResult)
    assert res.ok, res.messages
    return res


def rendered(tmp_path: Path, template: str, pdk: str) -> tuple[Path, float]:
    r = render_template(template, pdk)
    path = tmp_path / f"{template}.sp"
    path.write_text(r.text)
    return path, r.vdd


def trace(res: SimResult, name: str, analysis: str) -> tuple[list[float], list[float]]:
    t = next(t for t in res.vectors if t.name == name and t.analysis == analysis)
    return t.x, t.y


def num(res: SimResult, name: str) -> float:
    """A measure that must have been computed."""
    v = res.measures[name]
    assert isinstance(v, float), f"{name} = {v!r}"
    return v


def crossing(x: list[float], y: list[float], level: float) -> float:
    """The first x where y crosses `level` (linear interpolation)."""
    for i in range(1, len(x)):
        if (y[i - 1] - level) * (y[i] - level) <= 0 and y[i] != y[i - 1]:
            return x[i - 1] + (level - y[i - 1]) * (x[i] - x[i - 1]) / (y[i] - y[i - 1])
    raise AssertionError(f"no crossing of {level}")


BENCHES = {
    "inverter",
    "nand2",
    "ota_5t",
    "current_mirror_nmos",
    "diff_pair",
    "ota_two_stage",
    "comparator_strongarm",
    "inv_chain",
    "ring_oscillator",
}


def test_every_template_has_a_bench() -> None:
    assert {t.id for t in list_templates()} == BENCHES


@pytest.mark.parametrize("pdk", PDK_PARAMS)
async def test_inverter_switching_point(tmp_path: Path, pdk: str) -> None:
    path, vdd = rendered(tmp_path, "inverter", pdk)
    deck = f".include {path}\n.subckt bench vdd vin vout\nXi vin vout vdd 0 inv\n.ends bench\n"
    res = await sim(
        tmp_path,
        pdk,
        deck,
        analyses=[{"type": "dc", "source": "vin", "start": 0, "stop": vdd, "step": vdd / 120}],
        sources=[
            {"name": "vdd", "node": "vdd", "dc": vdd},
            {"name": "vin", "node": "vin", "dc": 0},
        ],
        save=["vout"],
    )
    x, y = trace(res, "v(vout)", "dc")
    vsw = crossing(x, y, vdd / 2)
    print(
        f"INVERTER {pdk}: VDD {vdd} V, switching point {vsw:.3f} V, "
        f"vout(0)={y[0]:.3f} vout(end)={y[-1]:.3f}"
    )
    assert y[0] > 0.95 * vdd and y[-1] < 0.05 * vdd
    assert 0.35 * vdd < vsw < 0.65 * vdd


def include(tmp_path: Path, pdk: str, *templates: str) -> tuple[str, float]:
    lines, vdd = [], 0.0
    for t in templates:
        path, vdd = rendered(tmp_path, t, pdk)
        lines.append(f".include {path}")
    return "\n".join(lines) + "\n", vdd


@pytest.mark.parametrize("pdk", PDK_PARAMS)
async def test_nand2_truth_table(tmp_path: Path, pdk: str) -> None:
    inc, vdd = include(tmp_path, pdk, "nand2")
    deck = inc + ".subckt bench vdd a b y\nXn a b y vdd 0 nand2\n.ends bench\n"
    out = {}
    for a, b in [(0, 0), (0, 1), (1, 0), (1, 1)]:
        res = await sim(
            tmp_path,
            pdk,
            deck,
            sources=[
                {"name": "vdd", "node": "vdd", "dc": vdd},
                {"name": "a", "node": "a", "dc": a * vdd},
                {"name": "b", "node": "b", "dc": b * vdd},
            ],
            save=["y"],
        )
        out[a, b] = next(t for t in res.vectors if t.name == "v(y)").y[0]
    print(f"NAND2 {pdk}: y(00,01,10,11) = {[round(v, 3) for v in out.values()]}")
    assert all(out[k] > 0.95 * vdd for k in [(0, 0), (0, 1), (1, 0)]) and out[1, 1] < 0.05 * vdd


def amp_bench(subckt: str, outs: str) -> str:
    """20 uA into a diode-connected mirror makes vb. A two-output amplifier also gets the node `od`,
    its differential output."""
    diff = len(outs.split()) == 2
    ports = outs + (" od" if diff else "")
    return (
        f".subckt bench vdd inp inn {ports}\n"
        "Ib vdd vb 20u\nXbias vb vbo 0 current_mirror_nmos\nVbo vdd vbo 0\n"
        f"Xdut inp inn {outs} vb vdd 0 {subckt}\n"
        + ("Eod od 0 outp outn 1\n" if diff else "")
        + "".join(f"Cl{n} {n} 0 1p\n" for n in outs.split())
        + ".ends bench\n"
    )


async def amp_ac(
    tmp_path: Path, pdk: str, template: str, outs: str, gain: str, vcm_frac: float = 0.55
) -> tuple[SimResult, float]:
    inc, vdd = include(tmp_path, pdk, "current_mirror_nmos", template)
    vcm = round(vcm_frac * vdd, 3)
    return await sim(
        tmp_path,
        pdk,
        inc + amp_bench(template, outs),
        analyses=[
            {"type": "op"},
            {"type": "ac", "sweep": "dec", "points": 20, "fstart": 10, "fstop": "10g"},
        ],
        sources=[
            {"name": "vdd", "node": "vdd", "dc": vdd},
            {"name": "inp", "node": "inp", "dc": vcm, "ac": 0.5},
            {"name": "inn", "node": "inn", "dc": vcm, "ac": -0.5},
        ],
        measures=[
            {"name": "dcgain", "analysis": "ac", "expr": f"max {gain}"},
            {"name": "gbw", "analysis": "ac", "expr": f"when {gain}=0 fall=1"},
        ],
        save=[*outs.split(), "od"] if len(outs.split()) == 2 else outs.split(),
    ), vdd


@pytest.mark.parametrize("pdk", PDK_PARAMS)
async def test_ota_5t(tmp_path: Path, pdk: str) -> None:
    res, vdd = await amp_ac(tmp_path, pdk, "ota_5t", "out", "vdb(out)")
    op = next(t for t in res.vectors if t.analysis == "op" and t.name == "v(out)").y[0]
    g, f = res.measures["dcgain"], res.measures["gbw"]
    print(f"OTA_5T {pdk}: op(out)={op:.3f} V, DC gain {g:.1f} dB, GBW {f:.3g} Hz")
    assert isinstance(g, float) and g > 20
    assert isinstance(f, float) and 1e5 < f < 1e10
    assert 0.05 * vdd < op < 0.95 * vdd


@pytest.mark.parametrize("pdk", PDK_PARAMS)
async def test_diff_pair(tmp_path: Path, pdk: str) -> None:
    res, vdd = await amp_ac(tmp_path, pdk, "diff_pair", "outp outn", "vdb(od)")
    ops = [
        next(t for t in res.vectors if t.analysis == "op" and t.name == f"v({n})").y[0]
        for n in ("outp", "outn")
    ]
    g = res.measures["dcgain"]
    print(
        f"DIFF_PAIR {pdk}: op(outp,outn)={[round(v, 3) for v in ops]} V, "
        f"differential gain {g:.1f} dB"
    )
    assert isinstance(g, float) and g > 0
    assert all(0.2 * vdd < v < 0.95 * vdd for v in ops) and abs(ops[0] - ops[1]) < 0.05 * vdd


@pytest.mark.parametrize("pdk", PDK_PARAMS)
async def test_ota_two_stage(tmp_path: Path, pdk: str) -> None:
    res, vdd = await amp_ac(tmp_path, pdk, "ota_two_stage", "out", "vdb(out)")
    op = next(t for t in res.vectors if t.analysis == "op" and t.name == "v(out)").y[0]
    g, f = res.measures["dcgain"], res.measures["gbw"]
    print(f"OTA_TWO_STAGE {pdk}: op(out)={op:.3f} V, DC gain {g:.1f} dB, GBW {f:.3g} Hz")
    assert isinstance(g, float) and g > 40
    assert isinstance(f, float) and 1e5 < f < 1e10


@pytest.mark.parametrize("pdk", PDK_PARAMS)
async def test_current_mirror(tmp_path: Path, pdk: str) -> None:
    inc, vdd = include(tmp_path, pdk, "current_mirror_nmos")
    deck = (
        inc + ".subckt bench vdd vo\nIb vdd iin 20u\nXm iin vo 0 current_mirror_nmos\n.ends bench\n"
    )
    res = await sim(
        tmp_path,
        pdk,
        deck,
        analyses=[{"type": "dc", "source": "vo", "start": 0, "stop": vdd, "step": vdd / 60}],
        sources=[{"name": "vdd", "node": "vdd", "dc": vdd}, {"name": "vo", "node": "vo", "dc": 0}],
        save=["i(vvo)"],
    )
    x, y = trace(res, "i(vvo)", "dc")
    iout = -y[min(range(len(x)), key=lambda i: abs(x[i] - 0.6 * vdd))]
    print(f"CURRENT_MIRROR {pdk}: Iref 20 uA, Iout at Vo={0.6 * vdd:.2f} V is {iout * 1e6:.2f} uA")
    assert 15e-6 < iout < 26e-6


@pytest.mark.parametrize("pdk", PDK_PARAMS)
async def test_comparator_strongarm(tmp_path: Path, pdk: str) -> None:
    inc, vdd = include(tmp_path, pdk, "comparator_strongarm")
    deck = (
        inc
        + ".subckt bench vdd inp inn clk outp outn\n"
        + "Xc inp inn clk outp outn vdd 0 comparator_strongarm\nCp outp 0 5f\nCn outn 0 5f\n"
        + ".ends bench\n"
    )
    vcm = round(0.6 * vdd, 3)
    got = {}
    for sign in (+1, -1):
        run = tmp_path / ("p" if sign > 0 else "n")
        run.mkdir()
        res = await sim(
            run,
            pdk,
            deck,
            analyses=[{"type": "tran", "tstep": "10p", "tstop": "3n"}],
            sources=[
                {"name": "vdd", "node": "vdd", "dc": vdd},
                {"name": "inp", "node": "inp", "dc": vcm + sign * 0.01},
                {"name": "inn", "node": "inn", "dc": vcm - sign * 0.01},
                {"name": "clk", "node": "clk", "wave": f"pulse(0 {vdd} 1n 50p 50p 1.5n 4n)"},
            ],
            measures=[
                {"name": "vp", "analysis": "tran", "expr": "find v(outp) at=2.4n"},
                {"name": "vn", "analysis": "tran", "expr": "find v(outn) at=2.4n"},
                {"name": "vp0", "analysis": "tran", "expr": "find v(outp) at=0.9n"},
            ],
        )
        got[sign] = (num(res, "vp"), num(res, "vn"), num(res, "vp0"))
    print(
        f"STRONGARM {pdk}: +10 mV -> (outp, outn) = {got[1][:2]}, -10 mV -> {got[-1][:2]}, "
        f"reset level {got[1][2]}"
    )
    assert got[1][0] > 0.9 * vdd and got[1][1] < 0.1 * vdd  # inp > inn: outn low
    assert got[-1][1] > 0.9 * vdd and got[-1][0] < 0.1 * vdd
    assert got[1][2] > 0.9 * vdd  # reset while clk is low


@pytest.mark.parametrize("pdk", PDK_PARAMS)
async def test_inv_chain_buffer(tmp_path: Path, pdk: str) -> None:
    inc, vdd = include(tmp_path, pdk, "inv_chain")
    deck = (
        inc
        + ".subckt bench vdd vin vout\nXb vin vout vdd 0 inv_chain\nCl vout 0 10f\n.ends bench\n"
    )
    res = await sim(
        tmp_path,
        pdk,
        deck,
        analyses=[{"type": "tran", "tstep": "5p", "tstop": "2n"}],
        sources=[
            {"name": "vdd", "node": "vdd", "dc": vdd},
            {"name": "vin", "node": "vin", "wave": f"pulse(0 {vdd} 0.5n 20p 20p 5n 10n)"},
        ],
        measures=[
            {
                "name": "tpd",
                "analysis": "tran",
                "expr": f"trig v(vin) val={vdd / 2} rise=1 targ v(vout) val={vdd / 2} rise=1",
            },
            {"name": "vhi", "analysis": "tran", "expr": "find v(vout) at=1.9n"},
            {"name": "vlo", "analysis": "tran", "expr": "find v(vout) at=0.4n"},
        ],
    )
    tpd = res.measures["tpd"]
    print(
        f"INV_CHAIN {pdk}: buffer delay {float(tpd) * 1e12:.1f} ps, "
        f"low {res.measures['vlo']}, high {res.measures['vhi']}"
    )
    assert isinstance(tpd, float) and 0 < tpd < 1e-9
    assert num(res, "vhi") > 0.95 * vdd and num(res, "vlo") < 0.05 * vdd  # non-inverting


@pytest.mark.parametrize("pdk", PDK_PARAMS)
async def test_ring_oscillator(tmp_path: Path, pdk: str) -> None:
    inc, vdd = include(tmp_path, pdk, "ring_oscillator")
    deck = inc + ".subckt bench vdd en out\nXr en out vdd 0 ring_oscillator\n.ends bench\n"
    res = await sim(
        tmp_path,
        pdk,
        deck,
        analyses=[{"type": "tran", "tstep": "2p", "tstop": "10n"}],
        sources=[
            {"name": "vdd", "node": "vdd", "dc": vdd},
            {"name": "en", "node": "en", "wave": f"pulse(0 {vdd} 1n 20p 20p 20n 40n)"},
        ],
        measures=[
            {
                "name": "per",
                "analysis": "tran",
                "expr": f"trig v(out) val={vdd / 2} rise=3 targ v(out) val={vdd / 2} rise=6",
            },
            {"name": "parked", "analysis": "tran", "expr": "find v(out) at=0.9n"},
        ],
    )
    per = res.measures["per"]
    assert isinstance(per, float) and per > 0, res.measures
    freq = 3 / per
    print(f"RING_OSC {pdk}: 5 stages, f = {freq / 1e9:.3f} GHz (period {per / 3 * 1e12:.1f} ps)")
    assert 1e7 < freq < 1e11
    assert isinstance(res.measures["parked"], float) and res.measures["parked"] > 0.9 * vdd
