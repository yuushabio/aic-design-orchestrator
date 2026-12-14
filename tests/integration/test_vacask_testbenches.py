"""The testbench classes on VACASK against ngspice (IHP SG13G2 LV/HV MOS and passives).

Every class with an IHP example is generated, run on both simulators and every metric compared.
The tolerance of each metric is stated with its reason; AC and DC metrics are interpolations of
smooth curves on identical grids and agree to ~1e-6 relative, transient timing metrics differ by
the two simulators' step control (up to ~0.6 % observed).
"""

from __future__ import annotations

import bisect
import csv
import shutil
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.ngspice import NgspiceBackend
from aicdo.backends.vacask import VacaskBackend
from aicdo.ops.catalogue import SimRequest, SimResult
from aicdo.sim import testbench as tb
from aicdo.templates import render_template

PDK = "ihp-sg13g2"
REAL_HOME = Path.home()


@pytest.fixture(autouse=True)
def _real_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """conftest points HOME at a temp dir; these tests read the real install (read-only)."""
    monkeypatch.setenv("HOME", str(REAL_HOME))


TOOLS = Path.home() / "Workspace" / "tools"
PDK_ROOT = TOOLS / "PDKs" / "IHP-Open-PDK" / "ihp-sg13g2"
OVERLAY = TOOLS / "vacask" / "pdks" / "ihp-sg13g2" / "f658ac22" / "ihp-sg13g2"
VACASK = TOOLS / "vacask" / "bin" / "vacask"
NGSPICE = TOOLS / "ngspice" / "bin" / "ngspice"

pytestmark = [
    pytest.mark.requires_vacask,
    pytest.mark.requires_ngspice,
    pytest.mark.skipif(
        shutil.which("vacask") is None and not VACASK.is_file(), reason="VACASK not installed"
    ),
    pytest.mark.skipif(
        shutil.which("ngspice") is None and not NGSPICE.is_file(), reason="ngspice not installed"
    ),
    pytest.mark.skipif(
        not (OVERLAY / "libs.tech/vacask/models/sg13g2_vacask_common.lib").is_file(),
        reason="converted IHP SG13G2 VACASK model overlay not available",
    ),
    pytest.mark.skipif(
        not (PDK_ROOT / "libs.tech/ngspice/osdi/psp103.osdi").is_file(),
        reason="IHP PDK not available",
    ),
]

_VB = {"vb": "bias_v", "VDD": "supply", "VSS": "ground"}
_BIAS = {"vb": "0.6", "inn": "0.6"}
_ROLES_5T = {"inp": "input+", "inn": "input-", "out": "output", **_VB}


class Case:
    def __init__(
        self,
        template: str,
        kind: str,
        roles: dict[str, str],
        params: dict[str, str] | None = None,
        bias: dict[str, str] | None = None,
    ) -> None:
        self.template, self.kind, self.roles = template, kind, roles
        self.params, self.bias = params or {}, bias or {}


def _suggested(template: str) -> Case:
    from aicdo.templates import list_templates

    t = next(x for x in list_templates() if x.id == template)
    return Case(template, t.testbench, t.testbench_roles, t.testbench_params, t.testbench_bias)


#: one case per testbench class (inv_vtc, inv_tran, mirror_iv, comparator, osc_freq, op, dc, ac,
#: tran) and per amplifier configuration (open loop, buffer, differential output, single-ended
#: input, CMRR/PSRR)
CASES: dict[str, Case] = {
    "inv_vtc": _suggested("inverter"),
    "inv_tran": _suggested("inv_chain"),
    "mirror_iv": _suggested("current_mirror_nmos"),
    "comparator": _suggested("comparator_strongarm"),
    "osc_freq": _suggested("ring_oscillator"),
    "tran": _suggested("nand2"),
    "op": Case("ota_5t", "op", _ROLES_5T, {}, _BIAS),
    "dc": Case("ota_5t", "dc", _ROLES_5T, {}, _BIAS),
    "ac": Case("ota_5t", "ac", _ROLES_5T, {}, _BIAS),
    "amp_open_5t": _suggested("ota_5t"),
    "amp_open_two_stage": _suggested("ota_two_stage"),
    "amp_open_diff_out": _suggested("diff_pair"),
    "amp_open_cmrr_psrr": Case(
        "ota_5t",
        "amp_open",
        _ROLES_5T,
        {"input": "differential", "output": "single-ended", "cmrr": "yes", "psrr": "yes"},
        _BIAS,
    ),  # fmt: skip
    "amp_open_diff_out_cmrr_psrr": Case(
        "diff_pair",
        "amp_open",
        {"inp": "input+", "inn": "input-", "outp": "output", "outn": "output-", **_VB},
        {"input": "differential", "output": "differential", "cmrr": "yes", "psrr": "yes"},
        _BIAS,
    ),  # fmt: skip
    "amp_buffer": Case("ota_5t", "amp_buffer", _ROLES_5T, {}, _BIAS),
    "amp_buffer_psrr": Case("ota_5t", "amp_buffer", _ROLES_5T, {"psrr": "yes"}, _BIAS),
    "amp_single_ended_in": Case(
        "ota_two_stage",
        "amp_open",
        {"inp": "input", "inn": "bias_v", "out": "output", **_VB},
        {"input": "single-ended", "output": "single-ended", "cload": "1p"},
        _BIAS,
    ),  # fmt: skip
}

#: metric -> (relative tolerance, absolute tolerance, why). A metric passes when
#: |vacask - ngspice| <= abs + rel * |ngspice|.
SMOOTH = "interpolation of smooth curves on identical grids and the same device models"
TOL: dict[str, tuple[float, float, str]] = {
    # AC: observed worst relative difference 4e-6 (ugbw: its curve is interpolated linearly in
    # frequency between grid points); both solve the same linear problem at the same operating
    # point, so the limit only covers the two solvers' operating-point tolerances
    "gain_db": (1e-5, 1e-5, SMOOTH),
    "cm_gain_db": (1e-5, 1e-5, SMOOTH),
    "ps_gain_db": (1e-5, 1e-5, SMOOTH),
    "cmrr_db": (1e-5, 1e-5, "difference of two AC gains"),
    "psrr_db": (1e-5, 1e-5, "difference of two AC gains"),
    "ugbw_hz": (2e-5, 0, SMOOTH),
    "bw3db_hz": (2e-5, 0, SMOOTH),
    "peak_db": (1e-5, 1e-5, SMOOTH),
    # phases are radians near 0 or pi: an absolute floor (the DC phase of an ideal amplifier is
    # a numerical zero, ~1e-8 rad in either simulator)
    "ph_dc_rad": (1e-5, 1e-6, "radians; ~0 or ~pi, numerical noise floor"),
    "ph_ugbw_rad": (1e-5, 1e-5, SMOOTH),
    "pm_deg": (1e-5, 1e-3, "degrees from the two phases above"),
    "vout_cm": (1e-5, 1e-6, "DC operating point (volts), Newton tolerance of each solver"),
    # DC sweeps: same sweep grid, operating points solved to reltol 1e-3 by each simulator
    "vsw": (1e-4, 1e-5, "switching threshold, interpolated on the DC sweep"),
    "voh": (1e-5, 1e-6, "volts, DC sweep maximum"),
    "vol": (1e-3, 1e-7, "volts, DC sweep minimum (~66 nV: leakage)"),
    "iout": (1e-5, 1e-9, "amperes (10 uA scale), DC sweep"),
    "iout_max": (1e-3, 1e-11, "amperes, leakage-level maximum of the sweep"),
    "iout_min": (1e-5, 1e-9, "amperes, DC sweep minimum"),
    # transient: ngspice and VACASK choose different internal time steps, and the edge times are
    # linear interpolations between those points. Observed worst 0.6 % (tpd_hl of inv_chain);
    # 1.5 % allows for corner-case step placement
    "tpd_hl": (1.5e-2, 0, "transient timing: step control"),
    "tpd_lh": (1.5e-2, 0, "transient timing: step control"),
    "t_rise": (1.5e-2, 0, "transient timing: step control"),
    "t_fall": (1.5e-2, 0, "transient timing: step control"),
    "tdec": (1.5e-2, 0, "transient timing: step control"),
    "period_s": (1.5e-2, 0, "oscillation period: step control"),
    "freq_hz": (1.5e-2, 0, "oscillation frequency: step control"),
    # value of a still-settling node at the end of the run (observed 0.46 mV of 1.2 V)
    "vout_final": (0, 2e-3, "volts at the end of the run: step control, node still settling"),
}


def _request(case: Case, tmp: Path) -> SimRequest:
    r = render_template(case.template, PDK)
    net = tmp / f"{case.template}.sp"
    net.write_text(r.text)
    gen = tb.generate(case.kind, case.roles, {"vdd": str(r.vdd), **case.params}, case.bias)
    return SimRequest.model_validate({**gen.request, "netlist_path": str(net), "top": r.top})


def _ctx(tmp: Path, name: str, vacask: bool) -> BackendContext:
    return BackendContext(
        project_root=tmp,
        run_dir=tmp / name,
        pdk=PDK,
        pdk_root=str(PDK_ROOT),
        settings={},  # no model_roots: the default overlay location (~/Workspace/tools/vacask/pdks)
    )


async def _both(case: Case, tmp: Path) -> tuple[SimResult, SimResult]:
    req = _request(case, tmp)
    ng = await NgspiceBackend().handle("sim.run", req, _ctx(tmp, "ng", False))
    va = await VacaskBackend().handle("sim.run", req, _ctx(tmp, "va", True))
    assert isinstance(ng, SimResult) and isinstance(va, SimResult)
    assert ng.ok, ng.messages
    assert va.ok, va.messages
    return ng, va


def _table(res: SimResult, analysis: str, variant: str = "") -> dict[str, list[float]]:
    art = next(
        a
        for a in res.artifacts
        if a.kind.value == "waveform"
        and a.metadata.get("analysis") == analysis
        and a.metadata.get("variant", "") == variant
    )
    rows = list(csv.reader(Path(art.path).read_text().splitlines()))
    return {h: [float(r[k]) for r in rows[1:]] for k, h in enumerate(rows[0])}


@pytest.mark.parametrize(
    "name", [n for n in CASES if CASES[n].kind not in ("op", "dc", "ac", "tran")]
)
async def test_every_metric_agrees_with_ngspice(name: str, tmp_path: Path) -> None:
    case = CASES[name]
    ng, va = await _both(case, tmp_path)
    kind = tb.get_kind(case.kind)
    expected = [m.name for m in kind.metrics if m.name in ng.measures]
    assert expected, "the class produced no metric"
    report: list[str] = []
    for metric in ng.measures:
        a, b = ng.measures[metric], va.measures.get(metric)
        assert isinstance(a, float), f"ngspice {metric} = {a!r}"
        assert isinstance(b, float), f"vacask {metric} = {b!r}"
        rel, absolute, why = TOL[metric]
        diff = b - a
        report.append(
            f"{name:28s} {metric:12s} ngspice={a:<13.6g} vacask={b:<13.6g} diff={diff:.3g}"
        )
        assert abs(diff) <= absolute + rel * abs(a), (metric, a, b, why)
    print("\n".join(report))  # noqa: T201
    assert set(va.measures) == set(ng.measures)
    assert not va.messages, va.messages  # no failed measure
    # every metric of the class that ngspice produced is also in the VACASK result
    assert set(expected) <= set(va.measures)


async def test_cmrr_and_psrr_variants_leave_their_own_waveforms(tmp_path: Path) -> None:
    ng, va = await _both(CASES["amp_open_cmrr_psrr"], tmp_path)
    for res in (ng, va):
        waves = {
            (a.metadata.get("variant", ""), a.metadata["analysis"])
            for a in res.artifacts
            if a.kind.value == "waveform"
        }
        assert {("", "ac"), ("cmrr", "ac"), ("psrr", "ac")} <= waves
    for variant in ("cmrr", "psrr"):
        a, b = _table(ng, "ac", variant), _table(va, "ac", variant)
        assert a["frequency"] == pytest.approx(b["frequency"], rel=1e-9)
        worst = max(abs(x - y) for x, y in zip(a["vdb(out)"], b["vdb(out)"], strict=True))
        print(f"{variant} ac vdb(out) vs ngspice: max |d dB| = {worst:.2e}")  # noqa: T201
        assert worst < 1e-3  # whole curve, dB: both solve the same linear circuit
    # the variants really changed the drive: the differential gain dominates the common-mode one
    gain = va.measures["gain_db"]
    assert isinstance(gain, float) and gain > va.measures["cm_gain_db"] + 20  # type: ignore[operator]


# ---------------------------------------------------------------- generic classes (no metrics)


def _at(xs: list[float], ys: list[float], x: float) -> float:
    k = bisect.bisect_left(xs, x)
    if k == 0:
        return ys[0]
    if k >= len(xs):
        return ys[-1]
    f = (x - xs[k - 1]) / (xs[k] - xs[k - 1])
    return ys[k - 1] + f * (ys[k] - ys[k - 1])


async def test_generic_op_matches(tmp_path: Path) -> None:
    ng, va = await _both(CASES["op"], tmp_path)
    a, b = _table(ng, "op"), _table(va, "op")
    common = [k for k in a if k in b and k.startswith("v(") and "." not in k]
    assert {"v(out)", "v(inp)"} <= set(common)
    worst = max(abs(a[k][0] - b[k][0]) for k in common)
    print(f"op: {len(common)} node voltages, max |dV| = {worst:.2e}")  # noqa: T201
    assert worst < 1e-5  # operating points of the same circuit; Newton tolerances


async def test_generic_dc_matches(tmp_path: Path) -> None:
    ng, va = await _both(CASES["dc"], tmp_path)
    a, b = _table(ng, "dc"), _table(va, "dc")
    xa, xb = a[next(iter(a))], b[next(iter(b))]
    assert xa == pytest.approx(xb, abs=1e-12)  # the same sweep grid
    worst = max(abs(p - q) for p, q in zip(a["v(out)"], b["v(out)"], strict=True))
    print(f"dc: v(out) max |dV| = {worst:.2e}")  # noqa: T201
    assert worst < 3e-3  # steep part of the transfer curve amplifies each Newton tolerance


async def test_generic_ac_matches(tmp_path: Path) -> None:
    ng, va = await _both(CASES["ac"], tmp_path)
    a, b = _table(ng, "ac"), _table(va, "ac")
    assert a["frequency"] == pytest.approx(b["frequency"], rel=1e-9)
    db = max(abs(p - q) for p, q in zip(a["vdb(out)"], b["vdb(out)"], strict=True))
    ph = max(abs(p - q) for p, q in zip(a["vp(out)"], b["vp(out)"], strict=True))
    print(f"ac: max |d dB| = {db:.2e}, max |d phase| = {ph:.2e} deg")  # noqa: T201
    assert db < 1e-3 and ph < 1e-2  # same linear circuit and operating point


def _crossings(res: SimResult, node: str, level: float) -> list[float]:
    """Times the node crosses `level` (aicdo's evaluator on the full waveform CSV)."""
    from aicdo.ops.catalogue import SimMeasure
    from aicdo.sim import Dataset
    from aicdo.sim.measure import evaluate_measures

    t = _table(res, "tran")
    ds = Dataset(
        analysis="tran", x_label="time", x=t["time"], vectors={f"v({node})": list(t[f"v({node})"])}
    )
    out: list[float] = []
    for k in range(1, 50):
        m = SimMeasure(name="c", analysis="tran", expr=f"WHEN v({node})={level} CROSS={k}")
        v = evaluate_measures([m], {None: [ds]}).values.get("c")
        if v is None:
            break
        out.append(v)
    return out


async def test_generic_tran_matches(tmp_path: Path) -> None:
    ng, va = await _both(CASES["tran"], tmp_path)
    a, b = _table(ng, "tran"), _table(va, "tran")
    nodes = [k[2:-1] for k in a if k.startswith("v(") and k in b and "." not in k]
    assert {"a", "out"} <= set(nodes)
    worst = 0.0
    for node in nodes:
        ca, cb = _crossings(ng, node, 0.6), _crossings(va, node, 0.6)
        assert ca and len(ca) == len(cb), (node, ca, cb)  # the same edges
        worst = max(worst, *(abs(x - y) for x, y in zip(ca, cb, strict=True)))
        # settled levels agree (the extremes of the run)
        assert max(b[f"v({node})"]) == pytest.approx(max(a[f"v({node})"]), abs=5e-3)
        assert min(b[f"v({node})"]) == pytest.approx(min(a[f"v({node})"]), abs=5e-3)
    print(f"tran: {len(nodes)} nodes, worst 50 % crossing time difference = {worst:.2e} s")  # noqa: T201
    # the edges last ~100 ps and the simulators place their steps differently: sample-by-sample
    # voltages on one grid differ by a third of the swing on an edge, but the crossing times
    # agree to a few ps
    assert worst < 2e-11


async def test_failed_measures_are_reported_not_hidden(tmp_path: Path) -> None:
    """A measure that cannot be evaluated is `failed` with a message, never NaN or zero."""
    req = _request(CASES["inv_vtc"], tmp_path)
    data: dict[str, Any] = req.model_dump()
    data["measures"] = [
        *data["measures"],
        {"name": "nope", "analysis": "dc", "expr": "WHEN v(out)=9 RISE=1"},
        {"name": "unsupported", "analysis": "dc", "expr": "AVG v(out)"},
    ]
    res = await VacaskBackend().handle(
        "sim.run", SimRequest.model_validate(data), _ctx(tmp_path, "va", True)
    )
    assert isinstance(res, SimResult) and res.ok
    assert res.measures["nope"] == "failed" and res.measures["unsupported"] == "failed"
    assert any("measure nope failed" in m and "never crosses" in m for m in res.messages)
    assert any(
        "measure unsupported failed" in m and "AVG is not supported" in m for m in res.messages
    )
    assert isinstance(res.measures["vsw"], float)  # the others are fine
