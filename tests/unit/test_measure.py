"""Measurement evaluator (aicdo.sim.measure): hand-computed values, the supported vocabulary and
its failures, variants, and agreement with ngspice `.meas` on recorded ngspice data."""

from __future__ import annotations

import cmath
import json
import math
from pathlib import Path

import pytest

from aicdo.ops.catalogue import SimMeasure, SimRequest
from aicdo.sim import Dataset, dataset_from_plot, parse_ascii_raw
from aicdo.sim.measure import (
    MeasureError,
    depends_on_variants,
    evaluate_for_backend,
    evaluate_measures,
    parse_measure,
)

FIX = Path(__file__).parent.parent / "fixtures" / "measure"


def tran(x: list[float], **vecs: list[float]) -> Dataset:
    return Dataset(
        analysis="tran", x_label="time", x=x, vectors={k: list(v) for k, v in vecs.items()}
    )


def one(expr: str, ds: Dataset) -> float:
    out = evaluate_measures([SimMeasure(name="m", analysis=ds.analysis, expr=expr)], {None: [ds]})
    assert not out.errors, out.errors
    return out.values["m"]


def err(expr: str, ds: Dataset) -> str:
    out = evaluate_measures([SimMeasure(name="m", analysis=ds.analysis, expr=expr)], {None: [ds]})
    assert "m" not in out.values
    return out.errors["m"]


# a ramp up 0 -> 1 over 0..4 us, held, ramp down 1 -> 0 over 6..8 us, on an uneven time grid
T = [0.0, 1e-6, 3e-6, 4e-6, 6e-6, 7e-6, 8e-6]
Y = [0.0, 0.25, 0.75, 1.0, 1.0, 0.5, 0.0]
DS = tran(T, **{"v(a)": Y, "v(b)": [2 * y for y in Y], "i(vs)": [-y for y in Y]})


def test_find_at_interpolates_on_an_uneven_grid() -> None:
    assert one("FIND v(a) AT=2u", DS) == pytest.approx(0.5)  # midway 1u (0.25) .. 3u (0.75)
    assert one("FIND v(a) AT=3.5u", DS) == pytest.approx(0.875)
    assert one("FIND v(a) AT=0", DS) == 0.0 and one("FIND v(a) AT=8u", DS) == 0.0
    assert one("find v(a) at=1u", DS) == pytest.approx(0.25)  # exactly on a sample, any case
    assert one("FIND i(vs) AT=7.5u", DS) == pytest.approx(-0.25)
    assert one("FIND v(b)-v(a) AT=2u", DS) == pytest.approx(0.5)  # expression arithmetic


def test_find_at_outside_the_data_fails_with_the_range() -> None:
    assert "AT=9e-06 is outside the sweep range 0 to 8e-06" in err("FIND v(a) AT=9u", DS)
    assert "outside" in err("FIND v(a) AT=-1n", DS)


def test_when_rise_fall_cross_and_last() -> None:
    assert one("WHEN v(a)=0.5 RISE=1", DS) == pytest.approx(2e-6)
    assert one("WHEN v(a)=0.5 FALL=1", DS) == pytest.approx(7e-6)
    assert one("WHEN v(a)=0.5", DS) == pytest.approx(2e-6)  # no edge given: the first crossing
    assert one("WHEN v(a)=0.5 CROSS=2", DS) == pytest.approx(7e-6)
    assert one("WHEN v(a)=0.5 CROSS=LAST", DS) == pytest.approx(7e-6)
    assert one("WHEN v(a)=0.875 RISE=1", DS) == pytest.approx(3.5e-6)
    assert one("WHEN v(a)=0.25 FALL=1", DS) == pytest.approx(7.5e-6)


def test_when_that_does_not_happen_says_why() -> None:
    assert "never crosses" in err("WHEN v(a)=2", DS)
    msg = err("WHEN v(a)=0.5 RISE=2", DS)
    assert "RISE=2 asked for" in msg and "1 time" in msg
    assert "never crosses" in err("WHEN v(a)=-1 FALL=1", DS)


def test_find_when_reads_another_signal_at_the_crossing() -> None:
    assert one("FIND v(b) WHEN v(a)=0.5 RISE=1", DS) == pytest.approx(1.0)
    assert one("FIND v(b) WHEN v(a)=0.5 FALL=1", DS) == pytest.approx(1.0)
    assert one("FIND i(vs) WHEN v(a)=0.875 RISE=1", DS) == pytest.approx(-0.875)


def test_trig_targ_counts_edges_from_the_start() -> None:
    assert one("TRIG v(a) VAL=0.5 RISE=1 TARG v(a) VAL=0.5 FALL=1", DS) == pytest.approx(5e-6)
    assert one("TRIG v(a) VAL=0.25 RISE=1 TARG v(b) VAL=1.5 RISE=1", DS) == pytest.approx(2e-6)
    assert one("TRIG v(a) VAL=0.5 FALL=1 TARG v(a) VAL=0.5 RISE=1", DS) == pytest.approx(-5e-6)
    assert one("TRIG AT=1u TARG v(a) VAL=0.5 RISE=1", DS) == pytest.approx(1e-6)


def test_max_min_pp_with_windows() -> None:
    assert one("MAX v(a)", DS) == 1.0 and one("MIN v(a)", DS) == 0.0 and one("PP v(a)", DS) == 1.0
    assert one("MAX v(a) FROM=0 TO=2u", DS) == 0.25  # samples only: 0 and 1u
    assert one("MIN v(a) FROM=2u TO=7u", DS) == 0.5
    assert one("PP v(a) FROM=1u TO=3u", DS) == pytest.approx(0.5)
    assert one("MAX i(vs)", DS) == 0.0 and one("MIN i(vs)", DS) == -1.0
    assert "no data between" in err("MAX v(a) FROM=10u TO=12u", DS)


def test_a_decreasing_sweep_works() -> None:
    ds = Dataset(
        analysis="dc", x_label="v-sweep", x=[1.0, 0.5, 0.0], vectors={"v(o)": [0.0, 0.5, 1.0]}
    )
    assert one("FIND v(o) AT=0.25", ds) == pytest.approx(0.75)
    assert one("WHEN v(o)=0.75 RISE=1", ds) == pytest.approx(0.25)


def test_touching_the_level_follows_ngspice() -> None:
    # a single sample on the level between the same side is a rise and a fall; a signal that
    # starts on the level counts as above; a plateau on the level reached from above is nothing
    touch = tran([0.0, 1.0, 2.0], **{"v(a)": [0.0, 0.5, 0.0]})
    assert one("WHEN v(a)=0.5 RISE=1", touch) == 1.0 and one("WHEN v(a)=0.5 FALL=1", touch) == 1.0
    assert one("WHEN v(a)=0.5 CROSS=2", touch) == 1.0
    start = tran([0.0, 1.0, 2.0], **{"v(a)": [0.5, 0.0, 1.0]})
    assert one("WHEN v(a)=0.5 FALL=1", start) == 0.0 and one("WHEN v(a)=0.5 RISE=1", start) == 1.5
    flat = tran([0.0, 1.0, 2.0, 3.0], **{"v(a)": [1.0, 0.0, 0.0, 1.0]})
    assert "never crosses" in err("WHEN v(a)=0 FALL=1", flat)


# ---------------------------------------------------------------- AC


def pole(f: float) -> complex:
    """One pole at 100 Hz."""
    return 1 / (1 + 1j * f / 100)


def ac_ds() -> Dataset:
    f = [1.0, 10.0, 100.0, 1000.0]
    h: list[float | complex] = [pole(x) for x in f]
    return Dataset(analysis="ac", x_label="frequency", x=f, vectors={"v(out)": h})


def test_ac_probe_functions_and_units() -> None:
    ds = ac_ds()
    h = pole
    assert one("FIND vdb(out) AT=100", ds) == pytest.approx(20 * math.log10(abs(h(100))))
    assert one("FIND vp(out) AT=100", ds) == pytest.approx(-math.pi / 4)  # radians, like ngspice
    assert one("FIND vm(out) AT=100", ds) == pytest.approx(1 / math.sqrt(2))
    assert one("FIND vr(out) AT=10", ds) == pytest.approx(h(10).real)
    assert one("FIND vi(out) AT=10", ds) == pytest.approx(h(10).imag)
    assert one("FIND db(v(out)) AT=100", ds) == pytest.approx(-3.0103, abs=1e-4)
    assert one("FIND ph(v(out)) AT=100", ds) == pytest.approx(cmath.phase(h(100)))
    assert one("FIND mag(v(out)) AT=1", ds) == pytest.approx(abs(h(1)))
    # interpolation is linear in the sweep value (frequency), not in its logarithm
    d10, d100 = 20 * math.log10(abs(h(10))), 20 * math.log10(abs(h(100)))
    assert one("FIND vdb(out) AT=55", ds) == pytest.approx(d10 + (d100 - d10) * 45 / 90)


def test_ac_crossings_and_a_complex_expression_is_refused() -> None:
    ds = ac_ds()
    f3 = one("WHEN vdb(out)=-3.0103 FALL=1", ds)
    assert 90 < f3 < 110
    assert "never crosses" in err("WHEN vdb(out)=0 FALL=1", ds)
    assert "is complex" in err("MAX v(out)", ds) and "vdb()" in err("MAX v(out)", ds)


def test_zero_in_a_db_is_an_error_not_minus_infinity() -> None:
    ds = Dataset(analysis="ac", x_label="frequency", x=[1.0, 2.0], vectors={"v(o)": [0j, 1 + 0j]})
    assert "db of a zero" in err("MAX vdb(o)", ds)


def test_two_node_probe_is_a_difference() -> None:
    assert one("FIND v(b,a) AT=2u", DS) == pytest.approx(0.5)


# ---------------------------------------------------------------- PARAM


def test_param_expressions_and_dependency_order() -> None:
    ms = [
        SimMeasure(
            name="pm", analysis="ac", expr="PARAM='180+(b-a)*180/3.14159265358979'"
        ),  # first
        SimMeasure(name="a", analysis="tran", expr="FIND v(a) AT=2u"),
        SimMeasure(name="b", analysis="tran", expr="FIND v(a) AT=3.5u"),
        SimMeasure(name="r", analysis="tran", expr="PARAM='sqrt(a^2 + b**2) / 2k * 1meg'"),
        SimMeasure(name="neg", analysis="tran", expr="PARAM=-a+db(b)+1e3+10kHz"),
    ]
    out = evaluate_measures(ms, {None: [DS]})
    assert not out.errors, out.errors
    assert out.values["pm"] == pytest.approx(180 + (0.875 - 0.5) * 180 / math.pi)
    assert out.values["r"] == pytest.approx(math.hypot(0.5, 0.875) / 2e3 * 1e6)
    assert out.values["neg"] == pytest.approx(-0.5 + 20 * math.log10(0.875) + 1e3 + 1e4)


def test_param_failures_name_what_failed() -> None:
    ms = [
        SimMeasure(name="a", analysis="tran", expr="FIND v(a) AT=99u"),
        SimMeasure(name="b", analysis="tran", expr="PARAM='a+1'"),
        SimMeasure(name="c", analysis="tran", expr="PARAM='nosuch*2'"),
        SimMeasure(name="x", analysis="tran", expr="PARAM='y'"),
        SimMeasure(name="y", analysis="tran", expr="PARAM='x'"),
        SimMeasure(name="z", analysis="tran", expr="PARAM='1/0'"),
        SimMeasure(name="ok", analysis="tran", expr="PARAM='2*3'"),
    ]
    out = evaluate_measures(ms, {None: [DS]})
    assert out.values == {"ok": 6.0}
    assert "outside the sweep range" in out.errors["a"]
    assert "depends on measure 'a', which failed" in out.errors["b"]
    assert "unknown name 'nosuch'" in out.errors["c"]
    assert "depends on itself" in out.errors["x"] or "depends on itself" in out.errors["y"]
    assert "division by zero" in out.errors["z"]


# ---------------------------------------------------------------- vocabulary limits


@pytest.mark.parametrize(
    ("expr", "msg"),
    [
        ("AVG v(a)", "AVG is not supported"),
        ("RMS v(a)", "RMS is not supported"),
        ("INTEG v(a)", "INTEG is not supported"),
        ("DERIV v(a) AT=1u", "DERIV is not supported"),
        ("WHEN v(a)=0.5 RISE=1 TD=1u", "TD"),
        ("FIND v(a) AT=1u RISE=1", "unsupported or misplaced"),
        ("WHEN v(a)=0.5 RISE=1 FALL=1", "one of RISE, FALL and CROSS"),
        ("WHEN v(a)=0.5 RISE=LAST", "LAST goes with CROSS"),
        ("WHEN v(a)=0.5 RISE=0", "count of 1 or more"),
        ("MAX foo(v(a))", "function 'foo' is not supported"),
        ("MAX log(v(a))", "function 'log' is not supported"),
        ("MAX v(zz)", "vector v\\(zz\\) is not in the tran results"),
        ("MAX gain", "unknown name 'gain'"),
        ("MAX v(a", "unexpected end"),
        ("MAX __import__('os')", "not supported"),
        ("MAX [1]", "cannot read"),
        ("TRIG v(a) VAL=0.5 RISE=1", "expected TARG"),
        ("TRIG v(a) VAL=0.5 RISE=1 TARG AT=1u", "TARG AT"),
        ("", "must start with|unexpected end"),
        ("frob v(a)", "frob|not supported"),
    ],
)
def test_outside_the_vocabulary_fails_that_measure_clearly(expr: str, msg: str) -> None:
    import re

    assert re.search(msg, err(expr, DS), re.I), err(expr, DS)


def test_one_bad_measure_does_not_stop_the_others() -> None:
    ms = [
        SimMeasure(name="bad", analysis="tran", expr="AVG v(a)"),
        SimMeasure(name="good", analysis="tran", expr="MAX v(a)"),
    ]
    out = evaluate_measures(ms, {None: [DS]})
    assert out.values == {"good": 1.0} and "AVG" in out.errors["bad"]


def test_parse_measure_is_a_parser_not_an_eval() -> None:
    p = parse_measure("FIND vdb(out) AT=1k")
    assert p.kind == "find_at"
    with pytest.raises(MeasureError):
        parse_measure('PARAM=\'__import__("os").system("true")\'')
    with pytest.raises(MeasureError):
        parse_measure("PARAM='(1).real()'")


# ---------------------------------------------------------------- runs and variants


def test_a_measure_reads_the_last_dataset_of_its_analysis_and_its_variant() -> None:
    first = tran([0.0, 1.0], **{"v(a)": [0.0, 1.0]})
    last = tran([0.0, 1.0], **{"v(a)": [0.0, 3.0]})
    op = Dataset(analysis="op", x_label="op", x=[0.0], vectors={"v(a)": [9.0]})
    alt = tran([0.0, 1.0], **{"v(a)": [0.0, 7.0]})
    alt.variant = "other"
    data = {None: [op, first, last], "other": [alt]}
    ms = [
        SimMeasure(name="base", expr="MAX v(a)"),  # default analysis: the first sweep one
        SimMeasure(name="v", expr="MAX v(a)", variant="other"),
        SimMeasure(name="gone", expr="MAX v(a)", variant="missing"),
        SimMeasure(name="noac", analysis="ac", expr="MAX vdb(a)"),
    ]
    out = evaluate_measures(ms, data)
    assert out.values == {"base": 1.0, "v": 7.0}  # first sweep dataset of the base run
    assert "variant 'missing' has no results" in out.errors["gone"]
    assert "no ac analysis" in out.errors["noac"]
    one_run = evaluate_measures([SimMeasure(name="m", analysis="tran", expr="MAX v(a)")], data)
    assert one_run.values["m"] == 3.0  # the last tran dataset, like ngspice after the last run


def test_depends_on_variants_follows_param_chains() -> None:
    ms = [
        SimMeasure(name="g", analysis="ac", expr="FIND vdb(o) AT=1"),
        SimMeasure(name="gc", analysis="ac", expr="FIND vdb(o) AT=1", variant="cm"),
        SimMeasure(name="cmrr", analysis="ac", expr="PARAM='g-gc'"),
        SimMeasure(name="twice", analysis="ac", expr="PARAM='cmrr*2'"),
        SimMeasure(name="local", analysis="ac", expr="PARAM='g+1'"),
    ]
    assert depends_on_variants(ms) == {"cmrr", "twice"}
    assert depends_on_variants(ms[:2] + ms[4:]) == set()


def request_with(measures: list[dict[str, object]]) -> SimRequest:
    return SimRequest.model_validate(
        {
            "netlist_path": "x.sp",
            "sources": [{"name": "in", "node": "in", "dc": 0, "ac": 1}],
            "analyses": [{"type": "ac", "points": 2, "fstart": 1, "fstop": 10}],
            "variants": [{"name": "cm", "overrides": [{"source": "in", "ac": 0}]}],
            "measures": measures,
        }
    )


def test_evaluate_for_backend_aicdo_engine_computes_everything() -> None:
    base = ac_ds()
    cm = ac_ds()
    cm.variant = "cm"
    cm.vectors["v(out)"] = [v / 10 for v in cm.vectors["v(out)"]]
    req = request_with(
        [
            {"name": "g", "analysis": "ac", "expr": "FIND vdb(out) AT=1"},
            {"name": "gc", "analysis": "ac", "expr": "FIND vdb(out) AT=1", "variant": "cm"},
            {"name": "diff", "analysis": "ac", "expr": "PARAM='g-gc'"},
            {"name": "bad", "analysis": "ac", "expr": "AVG vdb(out)"},
        ]
    )
    values, msgs = evaluate_for_backend(req, [base, cm], {"measure_engine": "aicdo"})
    assert values["diff"] == pytest.approx(20.0)
    assert values["bad"] == "failed" and any("measure bad failed" in m for m in msgs)


def test_evaluate_for_backend_native_engine_only_combines_runs() -> None:
    req = request_with(
        [
            {"name": "g", "analysis": "ac", "expr": "FIND vdb(out) AT=1"},
            {"name": "gc", "analysis": "ac", "expr": "FIND vdb(out) AT=1", "variant": "cm"},
            {"name": "diff", "analysis": "ac", "expr": "PARAM='g-gc'"},
            {"name": "nat", "analysis": "ac", "expr": "WHEN vdb(out)=0 FALL=1"},
        ]
    )
    native: dict[str, float | str] = {"g": 24.8, "gc": -11.7, "nat": "failed"}
    values, msgs = evaluate_for_backend(req, [], {"measure_engine": "native"}, native)
    assert values == {"g": 24.8, "gc": -11.7, "nat": "failed", "diff": pytest.approx(36.5)}
    assert msgs == []
    # a measure that failed in the simulator makes the combination fail, with the reason
    values, msgs = evaluate_for_backend(req, [], {"measure_engine": "native"}, {"g": 1.0})
    assert values["diff"] == "failed" and "which has no value" in msgs[0]
    # no combination in the request: the native values pass through untouched
    plain = request_with([{"name": "g", "analysis": "ac", "expr": "FIND vdb(out) AT=1"}])
    assert evaluate_for_backend(plain, [], {}, {"g": 1.0}) == ({"g": 1.0}, [])


# ---------------------------------------------------------------- agreement with ngspice

RECORDED = json.loads((FIX / "ngspice_meas.json").read_text())


@pytest.mark.parametrize("name", list(RECORDED))
def test_values_agree_with_ngspice_meas_on_the_same_data(name: str) -> None:
    """Every case: the value ngspice's `.meas` printed for this raw file, or None where ngspice
    failed the measure (no crossing, AT outside the data), which must fail here too."""
    rec = RECORDED[name]
    ds = dataset_from_plot(parse_ascii_raw((FIX / rec["raw"]).read_text())[-1], rec["analysis"])
    for case in rec["cases"]:
        out = evaluate_measures(
            [SimMeasure(name="m", analysis=rec["analysis"], expr=case["expr"])], {None: [ds]}
        )
        want = case["ngspice"]
        if want is None:
            assert "m" not in out.values, (case["expr"], out.values)
            assert out.errors["m"]
        else:
            # ngspice prints 7 significant digits
            assert out.values.get("m") == pytest.approx(want, rel=2e-5, abs=1e-18), case["expr"]
