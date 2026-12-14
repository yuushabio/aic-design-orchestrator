"""Every netlist template's suggested testbench runs in ngspice (IHP) and yields its metrics."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.ngspice import NgspiceBackend
from aicdo.ops.catalogue import SimRequest, SimResult
from aicdo.sim import testbench as tb
from aicdo.templates import list_templates, render_template

PDK = "ihp-sg13g2"
PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"
NGSPICE = Path.home() / "Workspace" / "tools" / "ngspice" / "bin" / "ngspice"

pytestmark = [
    pytest.mark.requires_ngspice,
    pytest.mark.skipif(
        shutil.which("ngspice") is None and not NGSPICE.is_file(), reason="ngspice not installed"
    ),
    pytest.mark.skipif(
        not (PDK_ROOT / "libs.tech/ngspice/osdi/psp103.osdi").is_file(),
        reason="IHP PDK not available",
    ),
]

#: metric -> (low, high) sanity window per template (IHP SG13G2, 1.2 V)
EXPECT: dict[str, dict[str, tuple[float, float] | float]] = {
    "inverter": {"vsw": (0.45, 0.75), "voh": (1.1, 1.3), "vol": (-0.05, 0.05)},
    "inv_chain": {"tpd_hl": (1e-11, 5e-9), "tpd_lh": (1e-11, 5e-9)},
    "ota_5t": {"gain_db": 15, "pm_deg": (30, 120), "ugbw_hz": (1e6, 1e10)},
    "ota_two_stage": {"gain_db": (30, 90), "pm_deg": (20, 120), "ugbw_hz": (1e6, 1e10)},
    "diff_pair": {"gain_db": (0, 30), "ugbw_hz": (1e6, 1e10)},
    "current_mirror_nmos": {"iout": (-15e-6, -7e-6)},
    "comparator_strongarm": {"tdec": (1e-11, 5e-9), "vout_final": (-0.05, 0.3)},
    "ring_oscillator": {"freq_hz": (1e8, 2e10)},
}


def _window(v: tuple[float, float] | float) -> tuple[float, float]:
    return (v, float("inf")) if isinstance(v, int | float) else v


@pytest.mark.parametrize("tid", [t.id for t in list_templates()])
async def test_suggested_testbench_runs(tid: str, tmp_path: Path) -> None:
    t = next(x for x in list_templates() if x.id == tid)
    r = render_template(tid, PDK)
    net = tmp_path / f"{tid}.sp"
    net.write_text(r.text)
    params = {"vdd": str(r.vdd), **t.testbench_params}
    gen = tb.generate(t.testbench, t.testbench_roles, params, t.testbench_bias)
    assert gen.request["testbench"]["kind"] == gen.kind == t.testbench  # the job records its class
    req = SimRequest.model_validate({**gen.request, "netlist_path": str(net), "top": r.top})
    ctx = BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run", pdk=PDK, pdk_root=str(PDK_ROOT)
    )
    res = await NgspiceBackend().handle("sim.run", req, ctx)
    assert isinstance(res, SimResult) and res.ok, res.messages
    kind = tb.get_kind(t.testbench)
    for metric in kind.metrics:
        if tid in EXPECT and metric.name in EXPECT[tid]:
            lo, hi = _window(EXPECT[tid][metric.name])
            val = res.measures.get(metric.name)
            assert isinstance(val, float), f"{tid}.{metric.name} = {val!r}"
            assert lo <= val <= hi, f"{tid}.{metric.name} = {val} not in [{lo}, {hi}]"
    if tid in EXPECT:
        assert any(m.name in res.measures for m in kind.metrics)


# ---------------------------------------------------------------- amplifier configurations

_VB = {"vb": "bias_v", "VDD": "supply", "VSS": "ground"}
AMP_CASES: dict[
    str, tuple[str, str, dict[str, str], dict[str, str], dict[str, tuple[float, float]]]
] = {
    # id: (class, template, roles, params, metric windows) on IHP SG13G2 at 1.2 V
    "5t_diff_in_single_out": (
        "amp_open",
        "ota_5t",
        {"inp": "input+", "inn": "input-", "out": "output", **_VB},
        {"input": "differential", "output": "single-ended", "cmrr": "yes", "psrr": "yes"},
        {
            "gain_db": (20, 30),
            "ugbw_hz": (1e8, 1e9),
            "pm_deg": (50, 90),
            "cmrr_db": (20, 60),
            "psrr_db": (10, 60),
        },
    ),
    "diff_pair_diff_in_diff_out": (
        "amp_open",
        "diff_pair",
        {"inp": "input+", "inn": "input-", "outp": "output", "outn": "output-", **_VB},
        {"input": "differential", "output": "differential", "cmrr": "yes", "psrr": "yes"},
        {
            "gain_db": (0, 10),
            "vout_cm": (0.3, 0.9),
            "ugbw_hz": (1e8, 1e9),
            "cmrr_db": (30, 80),
            "psrr_db": (30, 80),
        },
    ),
    "5t_buffer": (
        "amp_buffer",
        "ota_5t",
        {"inp": "input+", "inn": "input-", "out": "output", **_VB},
        {},
        {"gain_db": (-3, 0.5), "bw3db_hz": (1e8, 2e9)},
    ),
    "two_stage_single_ended_in": (
        "amp_open",
        "ota_two_stage",
        {"inp": "input", "inn": "bias_v", "out": "output", **_VB},
        {"input": "single-ended", "output": "single-ended", "cload": "1p"},
        {"gain_db": (40, 70), "ugbw_hz": (2e7, 5e8), "pm_deg": (20, 90)},
    ),
}


@pytest.mark.parametrize("case", list(AMP_CASES))
async def test_amp_configuration_runs(case: str, tmp_path: Path) -> None:
    kind, tid, roles, params, windows = AMP_CASES[case]
    r = render_template(tid, PDK)
    net = tmp_path / f"{tid}.sp"
    net.write_text(r.text)
    bias = {"vb": "0.6", "inn": "0.6"}
    gen = tb.generate(kind, roles, {"vdd": str(r.vdd), **params}, bias)
    req = SimRequest.model_validate({**gen.request, "netlist_path": str(net), "top": r.top})
    ctx = BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run", pdk=PDK, pdk_root=str(PDK_ROOT)
    )
    res = await NgspiceBackend().handle("sim.run", req, ctx)
    assert isinstance(res, SimResult) and res.ok, res.messages
    assert not res.messages, res.messages  # no stray measure errors from the extra AC runs
    print(case, {k: v for k, v in res.measures.items() if not k.startswith("ph_")})
    for metric, (lo, hi) in windows.items():
        val = res.measures.get(metric)
        assert isinstance(val, float), f"{case}.{metric} = {val!r}"
        assert lo <= val <= hi, f"{case}.{metric} = {val} not in [{lo}, {hi}]"


# ---------------------------------------------------------------- extra ports


async def _run_5t(
    tmp_path: Path,
    roles: dict[str, str],
    bias: dict[str, str],
    extra: list[dict[str, object]] | None = None,
) -> SimResult:
    from aicdo.core.engine import _expose_request
    from aicdo.sim.deck import internal_nets

    tmp_path.mkdir(parents=True, exist_ok=True)
    r = render_template("ota_5t", PDK)
    net = tmp_path / "ota_5t.sp"
    net.write_text(r.text)
    gen = tb.generate(
        "amp_open",
        roles,
        {"vdd": str(r.vdd), "input": "differential", "output": "single-ended"},
        bias,
        extra=extra,
        nets=internal_nets(r.text, r.top),
    )
    req = SimRequest.model_validate({**gen.request, "netlist_path": str(net), "top": r.top})
    run = tmp_path / "run"
    run.mkdir()
    req = _expose_request(req, run, tmp_path)  # type: ignore[assignment]
    ctx = BackendContext(project_root=tmp_path, run_dir=run, pdk=PDK, pdk_root=str(PDK_ROOT))
    res = await NgspiceBackend().handle("sim.run", req, ctx)
    assert isinstance(res, SimResult) and res.ok, res.messages
    return res


_ROLES = {"inp": "input+", "inn": "input-", "out": "output", "VDD": "supply", "VSS": "ground"}


async def test_extra_current_bias_and_load_cap_on_the_5t_ota(tmp_path: Path) -> None:
    """The tail bias is an extra current source into `vb` (with a resistor to ground that turns
    10 uA into 0.6 V) instead of the bias role, plus an extra load capacitor on `out`."""
    base = await _run_5t(tmp_path / "base", {**_ROLES, "vb": "bias_v"}, {"vb": "0.6", "inn": "0"})
    extra: list[dict[str, object]] = [
        {"node": "vb", "kind": "i", "dc": "10u"},
        {"node": "vb", "kind": "r", "value": "60k"},
        {"node": "out", "kind": "c", "value": "5p"},
    ]
    res = await _run_5t(tmp_path / "extra", {**_ROLES, "vb": "none"}, {}, extra)
    gain, gain0 = res.measures["gain_db"], base.measures["gain_db"]
    assert isinstance(gain, float) and isinstance(gain0, float)
    assert 20 <= gain <= 30 and abs(gain - gain0) < 1.0  # the same bias point
    # the extra 5 pF lowers the unity-gain bandwidth against the default load
    assert res.measures["ugbw_hz"] < base.measures["ugbw_hz"]  # type: ignore[operator]


async def test_extra_load_on_an_internal_net(tmp_path: Path) -> None:
    """A capacitor on the mirror node `n1` (no port): exposed through the engine's netlist copy."""
    res = await _run_5t(
        tmp_path,
        {**_ROLES, "vb": "bias_v"},
        {"vb": "0.6", "inn": "0"},
        [{"node": "n1", "kind": "c", "value": "5p"}],
    )
    assert isinstance(res.measures["gain_db"], float)
