"""Xyce backend: deck golden, CSV / measure / error parsing, binary and plugin resolution."""

from __future__ import annotations

from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.xyce import XyceBackend
from aicdo.backends.xyce.deck import build_deck
from aicdo.backends.xyce.output import parse_csv, parse_errors
from aicdo.ops.catalogue import SimRequest
from aicdo.pdks.model import load_pdk
from aicdo.sim import expand_complex, parse_meas_log

HEAD = """* aicdo sim.run ota
.lib /pdk/models/cornerMOSlv.lib mos_ss
.include /pdk/extra.lib
.include /work/ota.sp
Xdut inp inn out vb vdd vss ota
Vvdd vdd 0 dc 1.2
Vinp inp 0 dc 0.6 ac 0.5
Vpulse vb 0 pulse(0 1.2 0 1n 1n 5n 10n)
.options timeint reltol=0.0001
.options nonlin maxstep
.options device abstol=1e-12
.options device temp=85
"""


def make_request() -> SimRequest:
    return SimRequest.model_validate(
        {
            "netlist_path": "ota.sp",
            "top": "ota",
            "analyses": [
                {"type": "op"},
                {"type": "dc", "source": "inp", "start": 0, "stop": 1.2, "step": 0.1},
                {"type": "ac", "sweep": "dec", "points": 10, "fstart": 1, "fstop": "1g"},
                {"type": "tran", "tstep": "1n", "tstop": "100n"},
            ],
            "sources": [
                {"name": "vdd", "node": "vdd", "dc": 1.2},
                {"name": "inp", "node": "inp", "dc": 0.6, "ac": 0.5},
                {"name": "pulse", "node": "vb", "wave": "pulse(0 1.2 0 1n 1n 5n 10n)"},
            ],
            "temperature": 85,
            "measures": [
                {"name": "gain", "analysis": "ac", "expr": "max vdb(out)"},
                {"name": "vmax", "analysis": "tran", "expr": "max v(out)"},
            ],
            "save": ["out", "vdb(out)", "v(inp)"],
            "control": "* extra",
            "options": {
                "timeint.reltol": 0.0001,
                "nonlin.maxstep": True,
                "abstol": 1e-12,
                "noop": False,
            },
        }
    )


def test_deck_golden() -> None:
    deck = build_deck(
        make_request(),
        "/work/ota.sp",
        ["inp", "inn", "out", "vb", "vdd", "vss"],
        libs=[("/pdk/models/cornerMOSlv.lib", "mos_ss")],
        includes=["/pdk/extra.lib"],
        title="aicdo sim.run ota",
    )
    assert [(r.deck, r.csv, r.sweep) for r in deck.runs] == [
        ("0_op.cir", "0_op.csv", None),
        ("1_dc.cir", "1_dc.csv", "Vinp"),
        ("2_ac.cir", "2_ac.csv", None),
        ("3_tran.cir", "3_tran.csv", None),
    ]
    assert deck.texts["0_op.cir"] == (
        HEAD + ".print dc format=csv file=0_op.csv v(out) v(inp)\n.op\n* extra\n.end\n"
    )
    assert deck.texts["1_dc.cir"] == (
        HEAD + ".print dc format=csv file=1_dc.csv Vinp v(out) v(inp)\n"
        ".dc Vinp 0 1.2 0.1\n* extra\n.end\n"
    )
    # vdb(out) is requested as the complex v(out); measures only go to their own analysis
    assert deck.texts["2_ac.cir"] == (
        HEAD + ".print ac format=csv file=2_ac.csv v(out) v(inp)\n"
        ".ac dec 10 1 1g\n.meas ac gain max vdb(out)\n* extra\n.end\n"
    )
    assert deck.texts["3_tran.cir"] == (
        HEAD + ".print tran format=csv file=3_tran.csv v(out) v(inp)\n"
        ".tran 1n 100n\n.meas tran vmax max v(out)\n* extra\n.end\n"
    )


def test_deck_defaults_and_errors() -> None:
    req = SimRequest.model_validate(
        {
            "netlist_path": "x.sp",
            "analyses": [
                {"type": "tran", "tstep": "1u", "tstop": "1m", "tstart": "10u", "uic": True}
            ],
            "sources": [{"name": "in", "node": "in", "dc": 1}],
        }
    )
    deck = build_deck(req, "x.sp", None)
    assert deck.texts["0_tran.cir"].endswith(
        ".print tran format=csv file=0_tran.csv v(*) i(Vin)\n.tran 1u 1m 10u uic\n.end\n"
    )
    bad = SimRequest.model_validate(
        {"netlist_path": "x.sp", "measures": [{"name": "m", "expr": "x"}]}
    )
    with pytest.raises(ValueError, match="measures need"):
        build_deck(bad, "x.sp", None)
    bad = SimRequest.model_validate(
        {
            "netlist_path": "x.sp",
            "analyses": [{"type": "ac", "sweep": "dec", "points": 5, "fstart": 1, "fstop": 10}],
            "measures": [{"name": "m", "analysis": "tran", "expr": "max v(a)"}],
        }
    )
    with pytest.raises(ValueError, match="no tran analysis"):
        build_deck(bad, "x.sp", None)


def test_parse_csv_tran() -> None:
    ds = parse_csv("TIME,V(IN),V(OUT),I(V1)\n0,0,0,0\n1e-3,1,0.5,-1e-3\n", "tran")
    assert (ds.analysis, ds.x_label, ds.x) == ("tran", "time", [0.0, 1e-3])
    assert ds.vectors == {"v(in)": [0.0, 1.0], "v(out)": [0.0, 0.5], "i(v1)": [0.0, -1e-3]}


def test_parse_csv_ac_complex() -> None:
    text = "FREQ,Re(V(OUT)),Im(V(OUT))\n1.0,0.0,-1.0\n10.0,0.6,-0.8\n"
    ds = parse_csv(text, "ac")
    assert ds.x_label == "frequency"
    assert ds.vectors == {"v(out)": [complex(0, -1), complex(0.6, -0.8)]}
    (db, ph), *_ = [expand_complex("v(out)", ds.vectors["v(out)"])]
    assert db[0] == "vdb(out)" and db[1] == pytest.approx([0.0, 0.0])
    assert ph[0] == "vp(out)" and ph[1][0] == pytest.approx(-90.0)


def test_parse_csv_dc_and_op() -> None:
    ds = parse_csv("VIN,V(OUT)\n0,0\n0.5,0.25\n", "dc")
    assert ds.x_label == "vin" and ds.x == [0.0, 0.5] and ds.vectors["v(out)"] == [0.0, 0.25]
    op = parse_csv("V(OUT),I(V1)\n5.0e-01,-5.0e-04\n", "op")
    assert op.x_label == "op" and op.x == [0.0] and op.vectors["v(out)"] == [0.5]
    with pytest.raises(ValueError):
        parse_csv("", "tran")
    with pytest.raises(ValueError):
        parse_csv("TIME,V(A)\n", "tran")


def test_parse_measure_file() -> None:
    text = "GMAX = -1.714492e-04\nF3 = 1.591608e+02\nBAD = FAILED\n"
    out = parse_meas_log(text, ["gmax", "f3", "bad", "missing"])
    assert out == {
        "gmax": pytest.approx(-1.714492e-4),
        "f3": pytest.approx(159.1608),
        "bad": "FAILED",
    }


def test_parse_errors() -> None:
    log = """***** Reading and parsing netlist...
Netlist warning in file x.cir at or near line 5
Netlist error in file /tmp/some/long/path/bad.sp
 at or near line 3
 Subcircuit NOSUCHSUBCKT has not been defined for instance XFOO
Netlist error in file e.cir at or near line 4
 Not enough fields on input line for device R2
Simulation aborted due to error.  There are 0 MSG_FATAL errors and 2 MSG_ERROR
 errors
*** Xyce Abort ***
"""
    errs = parse_errors(log)
    assert errs == [
        "Netlist error in file /tmp/some/long/path/bad.sp at or near line 3: "
        "Subcircuit NOSUCHSUBCKT has not been defined for instance XFOO",
        "Netlist error in file e.cir at or near line 4: "
        "Not enough fields on input line for device R2",
    ]
    assert parse_errors("Simulation aborted due to error.  There are 1 MSG_FATAL errors\n") == [
        "Simulation aborted due to error.  There are 1 MSG_FATAL errors"
    ]
    assert parse_errors("***** all fine\n") == []


def test_binary_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "myxyce"
    fake.write_text("#!/bin/sh\n")
    other = tmp_path / "envxyce"
    other.write_text("#!/bin/sh\n")
    monkeypatch.setenv("AICDO_XYCE_BIN", str(other))
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path, settings={"binary": str(fake)})
    assert XyceBackend.binary(ctx) == str(fake)
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path)
    assert XyceBackend.binary(ctx) == str(other)
    monkeypatch.setenv("AICDO_XYCE_BIN", str(tmp_path / "nope"))
    assert XyceBackend.binary(ctx) is None


def test_plugin_resolution(tmp_path: Path) -> None:
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path, settings={"plugins": ["a.so"]})
    assert XyceBackend.plugins(ctx, ["/pdk/p.so"], True) == ["/pdk/p.so", str(tmp_path / "a.so")]
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path, settings={"plugins": []})
    assert XyceBackend.plugins(ctx, [], True) == []
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path)
    assert XyceBackend.plugins(ctx, [], False) == []  # no PDK setup: no default plugin


def test_pdk_xyce_setup() -> None:
    desc = load_pdk("ihp-sg13g2", "/pdk")
    setup = desc.sim_setup("xyce")
    assert setup is not None and setup.plugins == []
    libs = desc.sim_libs("xyce", "ss")
    assert libs[0] == (Path("/pdk/libs.tech/xyce/models/cornerMOSlv.lib"), "mos_ss")
