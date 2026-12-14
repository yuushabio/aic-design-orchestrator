"""Request variants (CMRR/PSRR as structured runs): validation, the source-change plan, and how the
ngspice, Xyce, VACASK and Spectre writers turn them into their own mechanism."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.ngspice.deck import build_deck as ngspice_deck
from aicdo.backends.vacask.deck import UnsupportedRequest
from aicdo.backends.vacask.deck import build_deck as vacask_deck
from aicdo.backends.virtuoso.spectre import build_deck as spectre_deck
from aicdo.backends.xyce.deck import build_deck as xyce_deck
from aicdo.ops.catalogue import SimRequest
from aicdo.sim import Dataset
from aicdo.sim.result import build_result
from aicdo.sim.variants import check_variants, plan_variants, run_stem

NET = ".subckt amp inp inn out vdd\nR1 inp out 1k\nR2 inn out 1k\nR3 vdd out 1k\n.ends amp\n"
AC = {"type": "ac", "sweep": "dec", "points": 20, "fstart": 1, "fstop": "10g"}


def request(**over: Any) -> SimRequest:
    """A CMRR/PSRR-shaped request: three AC drives, two variants that switch them."""
    data: dict[str, Any] = {
        "netlist_path": "amp.sp",
        "top": "amp",
        "analyses": [{"type": "op"}, AC],
        "sources": [
            {"name": "tb_cm", "node": "tb_cm", "dc": 0, "ac": 0},
            {"name": "tb_inp", "node": "inp", "dc": "0.6", "ac": 0.5, "ref": "tb_cm"},
            {"name": "tb_vdd", "node": "vdd", "dc": 1.2, "ac": 0},
        ],
        "variants": [
            {
                "name": "cmrr",
                "overrides": [
                    {"source": "tb_cm", "ac": 1},
                    {"source": "tb_inp", "ac": 0},
                    {"source": "tb_vdd", "ac": 0},
                ],
                "analyses": [AC],
            },
            {
                "name": "psrr",
                "overrides": [
                    {"source": "tb_cm", "ac": 0},
                    {"source": "tb_inp", "ac": 0},
                    {"source": "tb_vdd", "ac": 1},
                ],
                "analyses": [AC],
            },
        ],
        "measures": [
            {"name": "gain_db", "analysis": "ac", "expr": "FIND vdb(out) AT=1"},
            {
                "name": "cm_gain_db",
                "analysis": "ac",
                "expr": "FIND vdb(out) AT=1",
                "variant": "cmrr",
            },
            {
                "name": "ps_gain_db",
                "analysis": "ac",
                "expr": "FIND vdb(out) AT=1",
                "variant": "psrr",
            },
            {"name": "cmrr_db", "analysis": "ac", "expr": "PARAM='gain_db-cm_gain_db'"},
            {"name": "psrr_db", "analysis": "ac", "expr": "PARAM='gain_db-ps_gain_db'"},
        ],
    }
    data.update(over)
    return SimRequest.model_validate(data)


# ---------------------------------------------------------------- plan and validation


def test_plan_gives_the_minimal_changes_between_runs_and_the_restore() -> None:
    plans, restore = plan_variants(request())
    first, second = plans
    # cmrr: the common-mode drive on, the differential one and the supply off
    assert [(c.source, c.field, c.value) for c in first.changes] == [
        ("tb_cm", "ac", 1),
        ("tb_inp", "ac", 0),
    ]  # tb_vdd is 0 in the base run already
    # psrr is relative to the base run, not to cmrr: cm back to 0, supply on; inp stays 0
    assert [(c.source, c.field, c.value) for c in second.changes] == [
        ("tb_cm", "ac", 0),
        ("tb_vdd", "ac", 1),
    ]
    assert [(c.source, c.field, c.value) for c in restore] == [
        ("tb_inp", "ac", 0.5),
        ("tb_vdd", "ac", 0),
    ]
    assert first.effective[("tb_inp", "ac")] == 0 and first.effective[("tb_vdd", "ac")] == 0


def test_a_missing_source_value_counts_as_zero() -> None:
    r = request(
        sources=[{"name": "a", "node": "a"}],
        variants=[{"name": "v", "overrides": [{"source": "a", "ac": 1, "dc": 0.5}]}],
        measures=[],
    )
    plans, restore = plan_variants(r)
    assert {(c.field, c.value) for c in plans[0].changes} == {("ac", 1), ("dc", 0.5)}
    assert {(c.field, c.value) for c in restore} == {("ac", 0), ("dc", 0)}


@pytest.mark.parametrize(
    ("over", "msg"),
    [
        ({"variants": [{"name": "v", "overrides": [{"source": "zz", "ac": 1}]}]}, "not a source"),
        ({"variants": [{"name": "v", "overrides": [{"source": "tb_cm"}]}]}, "sets nothing"),
        ({"variants": [{"name": "1bad", "overrides": []}]}, "variant name"),
        ({"variants": [{"name": "v", "analyses": []}]}, "no analysis"),
        (
            {"variants": [{"name": "v"}, {"name": "V"}]},
            "two variants are named",
        ),
        (
            {"measures": [{"name": "m", "expr": "MAX v(a)", "variant": "nope"}]},
            "variant 'nope', which is not defined",
        ),
        (
            {
                "measures": [
                    {"name": "m", "analysis": "tran", "expr": "MAX v(a)", "variant": "cmrr"}
                ]
            },
            "has no tran analysis",
        ),
    ],
)
def test_invalid_variants_are_rejected_with_a_reason(over: dict[str, Any], msg: str) -> None:
    with pytest.raises(ValueError, match=msg):
        check_variants(request(**over))


def test_a_waveform_source_cannot_have_its_dc_overridden() -> None:
    r = request(
        sources=[{"name": "p", "node": "p", "wave": "pulse(0 1 0 1n 1n 1u 2u)"}],
        variants=[{"name": "v", "overrides": [{"source": "p", "dc": 1}]}],
        measures=[],
    )
    with pytest.raises(ValueError, match="has a waveform"):
        check_variants(r)


def test_run_stem() -> None:
    assert run_stem("", 1, "ac") == "1_ac" and run_stem("cmrr", 0, "ac") == "cmrr_0_ac"


# ---------------------------------------------------------------- ngspice


def test_ngspice_runs_variants_as_alter_and_meas() -> None:
    deck = ngspice_deck(request(), "amp.sp", ["inp", "inn", "out", "vdd"])
    ctrl = deck.text.split(".control")[1].split(".endc")[0].strip().splitlines()
    assert ctrl == [
        "set filetype=ascii",
        "op",
        "write 0_op.raw",
        "ac dec 20 1 10g",
        "write 1_ac.raw",
        "alter vtb_cm ac = 1",
        "alter vtb_inp ac = 0",
        "ac dec 20 1 10g",
        "write cmrr_0_ac.raw",
        "meas ac cm_gain_db FIND vdb(out) AT=1",
        "alter vtb_cm ac = 0",
        "alter vtb_vdd ac = 1",
        "ac dec 20 1 10g",
        "write psrr_0_ac.raw",
        "meas ac ps_gain_db FIND vdb(out) AT=1",
        "alter vtb_inp ac = 0.5",  # back to the base values ...
        "alter vtb_vdd ac = 0",
        "ac dec 20 1 10g",  # ... and the base AC run again, so its `.meas` results are the last
    ]
    cards = [ln for ln in deck.text.splitlines() if ln.startswith(".meas")]
    assert cards == [".meas ac gain_db FIND vdb(out) AT=1"]  # no card for variant or cross measures
    assert [(r.variant, r.raw) for r in deck.runs] == [
        ("", "0_op.raw"),
        ("", "1_ac.raw"),
        ("cmrr", "cmrr_0_ac.raw"),
        ("psrr", "psrr_0_ac.raw"),
    ]


def test_ngspice_without_variants_is_unchanged() -> None:
    deck = ngspice_deck(
        request(variants=[], measures=[request().measures[0].model_dump()]), "a.sp", None
    )
    ctrl = deck.text.split(".control")[1].split(".endc")[0].strip().splitlines()
    assert ctrl == [
        "set filetype=ascii",
        "op",
        "write 0_op.raw",
        "ac dec 20 1 10g",
        "write 1_ac.raw",
    ]


def test_ngspice_keeps_raw_control_text_after_the_variants() -> None:
    deck = ngspice_deck(request(control="echo done"), "amp.sp", None)
    assert deck.text.split(".endc")[0].rstrip().endswith("echo done")


# ---------------------------------------------------------------- Xyce


def test_xyce_runs_each_variant_analysis_with_the_overridden_sources() -> None:
    deck = xyce_deck(request(), "amp.sp", ["inp", "inn", "out", "vdd"])
    assert [(r.variant, r.deck) for r in deck.runs] == [
        ("", "0_op.cir"),
        ("", "1_ac.cir"),
        ("cmrr", "cmrr_0_ac.cir"),
        ("psrr", "psrr_0_ac.cir"),
    ]
    base, cm, ps = (deck.texts[n] for n in ("1_ac.cir", "cmrr_0_ac.cir", "psrr_0_ac.cir"))
    assert "Vtb_cm tb_cm 0 dc 0 ac 0" in base and "Vtb_inp inp tb_cm dc 0.6 ac 0.5" in base
    assert "Vtb_cm tb_cm 0 dc 0 ac 1" in cm and "Vtb_inp inp tb_cm dc 0.6 ac 0" in cm
    assert "Vtb_vdd vdd 0 dc 1.2 ac 1" in ps and "Vtb_cm tb_cm 0 dc 0 ac 0" in ps
    # measure cards: the base measure in the base run, each variant measure in its own run
    assert ".meas ac gain_db FIND vdb(out) AT=1" in base and "cm_gain_db" not in base
    assert ".meas ac cm_gain_db" in cm and "gain_db FIND" not in cm.replace("cm_gain_db", "")
    assert ".meas ac ps_gain_db" in ps
    assert "cmrr_db" not in base + cm + ps  # computed from the runs' values by the backend
    runs = {r.deck: r.measures for r in deck.runs}
    assert runs["1_ac.cir"] == ("gain_db",) and runs["cmrr_0_ac.cir"] == ("cm_gain_db",)


# ---------------------------------------------------------------- VACASK


def test_vacask_alters_the_sources_between_analyses() -> None:
    deck = vacask_deck(request(), NET)
    ctrl = deck.text.split("control\n")[1].split("endc")[0]
    lines = [ln.strip() for ln in ctrl.splitlines()]
    i = lines.index('analysis an1_ac ac from=1 to=10000000000.0 mode="dec" points=20')
    assert lines[i + 1 :] == [
        'alter instance("vtb_cm") mag=1',
        'alter instance("vtb_inp") mag=0',
        'analysis an2_ac ac from=1 to=10000000000.0 mode="dec" points=20',
        'alter instance("vtb_cm") mag=0',
        'alter instance("vtb_vdd") mag=1',
        'analysis an3_ac ac from=1 to=10000000000.0 mode="dec" points=20',
    ]
    assert [(r.variant, r.name) for r in deck.runs] == [
        ("", "an0_op"),
        ("", "an1_ac"),
        ("cmrr", "an2_ac"),
        ("psrr", "an3_ac"),
    ]
    assert "measure" not in deck.text.lower()


def test_vacask_rejects_an_invalid_variant_before_running() -> None:
    bad = request(variants=[{"name": "v", "overrides": [{"source": "zz", "ac": 1}]}], measures=[])
    with pytest.raises(UnsupportedRequest, match="not a source of the request"):
        vacask_deck(bad, NET)


# ---------------------------------------------------------------- Spectre, results


def test_spectre_reports_variants_as_not_run() -> None:
    deck = spectre_deck(request(), NET, "amp.sp", [])
    msgs = " ".join(deck.unsupported)
    assert "variant 'cmrr' not run" in msgs and "variant 'psrr' not run" in msgs


def test_build_result_labels_variant_waveforms_and_previews_the_base_run(tmp_path: Path) -> None:
    base = Dataset(
        analysis="ac", x_label="frequency", x=[1.0, 2.0], vectors={"v(out)": [1 + 0j, 0.5j]}
    )
    cm = Dataset(
        analysis="ac",
        x_label="frequency",
        x=[1.0, 2.0],
        vectors={"v(out)": [0.1 + 0j, 0.05j]},
        variant="cmrr",
    )
    res = build_result([base, cm], tmp_path, measures={"cmrr_db": 20.0})
    waves = [a for a in res.artifacts if a.kind.value == "waveform"]
    assert [Path(a.path).name for a in waves] == ["waveform_0_ac.csv", "waveform_1_cmrr_ac.csv"]
    assert waves[0].metadata.get("variant") is None and waves[1].metadata["variant"] == "cmrr"
    assert {t.name for t in res.vectors} == {"vdb(out)", "vp(out)"}  # previews: the base run only
    assert len(res.vectors) == 2 and res.measures == {"cmrr_db": 20.0}
