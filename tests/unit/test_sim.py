"""Simulator-neutral helpers and the ngspice deck/log parsing."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from aicdo.backends.ngspice import parse_errors
from aicdo.backends.ngspice.deck import build_deck
from aicdo.ops.catalogue import SimRequest
from aicdo.pdks.model import load_pdk
from aicdo.sim import (
    Dataset,
    dataset_from_plot,
    downsample,
    expand_complex,
    parse_ascii_raw,
    parse_meas_log,
    preview_traces,
    subckt_ports,
    write_csv,
)

AC_RAW = """Title: rc
Date: today
Plotname: AC Analysis
Flags: complex
No. Variables: 3
No. Points: 3
Variables:
\t0\tfrequency\tfrequency grid=3
\t1\tv(in)\tvoltage
\t2\tv(out)\tvoltage
Values:
 0\t1.0e+00,0.0e+00
\t1.0e+00,0.0e+00
\t1.0e+00,-1.0e-03
 1\t1.0e+02,0.0e+00
\t1.0e+00,0.0e+00
\t7.07e-01,-7.07e-01
 2\t1.0e+04,0.0e+00
\t1.0e+00,0.0e+00
\t0.0e+00,-1.0e-02
"""

OP_RAW = """Title: t
Plotname: Operating Point
Flags: real
No. Variables: 2
No. Points: 1
Variables:
\t0\tv(a)\tvoltage
\t1\ti(v1)\tcurrent
Values:
 0\t6.0e-01
\t-1.0e-05
"""


def test_parse_ac_raw_complex() -> None:
    (plot,) = parse_ascii_raw(AC_RAW)
    assert plot.is_complex and plot.n_points == 3
    assert [v[0] for v in plot.variables] == ["frequency", "v(in)", "v(out)"]
    ds = dataset_from_plot(plot, "ac")
    assert ds.x_label == "frequency"
    assert ds.x == [1.0, 100.0, 10000.0]
    assert ds.vectors["v(out)"][1] == complex(0.707, -0.707)
    ((db, dbv), (ph, phv)) = expand_complex("v(out)", ds.vectors["v(out)"])
    assert (db, ph) == ("vdb(out)", "vp(out)")
    assert dbv[1] == pytest.approx(20 * math.log10(math.hypot(0.707, 0.707)))
    assert phv[1] == pytest.approx(-45.0)


def test_parse_op_raw_and_truncated() -> None:
    (plot,) = parse_ascii_raw(OP_RAW)
    ds = dataset_from_plot(plot, "op")
    assert ds.x_label == "op" and ds.x == [0.0]
    assert ds.vectors == {"v(a)": [0.6], "i(v1)": [-1.0e-5]}
    with pytest.raises(ValueError, match="truncated"):
        parse_ascii_raw(AC_RAW.rsplit("\n", 3)[0])


def test_parse_meas_log() -> None:
    log = """Doing analysis at TEMP = 27.000000 and TNOM = 27.000000
fc                  =  1.591550e+02
dcgain              =  2.50708e+01 at=  1.0e+00
bad                 =  failed
No. of Data Rows : 91
"""
    assert parse_meas_log(log) == {"fc": 159.155, "dcgain": 25.0708, "bad": "failed"}
    assert parse_meas_log(log, ["FC", "missing"]) == {"FC": 159.155}


def test_downsample() -> None:
    x = [float(i) for i in range(10_000)]
    xs, ys = downsample(x, x, 400)
    assert len(xs) <= 400 and xs[0] == 0.0 and xs[-1] == 9999.0
    assert xs == ys
    assert downsample([1.0, 2.0], [3.0, 4.0], 400) == ([1.0, 2.0], [3.0, 4.0])


def test_preview_selection_and_csv(tmp_path: Path) -> None:
    x = [float(i) for i in range(1000)]
    vecs: dict[str, list[float | complex]] = {f"v(n{i})": [float(i)] * 1000 for i in range(10)}
    vecs["v(xdut.n1)"] = [0.0] * 1000
    vecs["v(n.xdut.xm1.nsg13_lv_nmos#gp)"] = [0.0] * 1000
    ds = Dataset("tran", "time", x, vecs)
    traces = preview_traces(ds)
    assert len(traces) == 8
    assert all(len(t.x) <= 400 for t in traces)
    assert all("." not in t.name and "#" not in t.name for t in traces)
    assert [t.name for t in preview_traces(ds, ["n3", "v(n1)"])] == ["v(n3)", "v(n1)"]
    assert write_csv(ds, tmp_path / "w.csv") == 1000
    header = (tmp_path / "w.csv").read_text().splitlines()[0].split(",")
    assert header[0] == "time" and len(header) == 1 + len(vecs)


def test_complex_preview_budget() -> None:
    n = 5
    ds = Dataset("ac", "frequency", [1.0 * i for i in range(n)])
    for k in range(6):
        ds.vectors[f"v(n{k})"] = [complex(1, k)] * n
    names = [t.name for t in preview_traces(ds)]
    assert len(names) == 8
    assert names[:6] == [f"vdb(n{k})" for k in range(6)]
    assert names[6:] == ["vp(n0)", "vp(n1)"]


def test_subckt_ports() -> None:
    text = "* t\n.subckt ota a b\n+ out vdd params: w=1\nR1 a b 1\n.ends\n"
    assert subckt_ports(text, "OTA") == ["a", "b", "out", "vdd"]
    assert subckt_ports(text, "other") is None


def test_pdk_sim_setup() -> None:
    desc = load_pdk("ihp-sg13g2", "/pdk")
    libs = desc.sim_libs("ngspice", "ss")
    assert (Path("/pdk/libs.tech/ngspice/models/cornerMOSlv.lib"), "mos_ss") in libs
    assert (Path("/pdk/libs.tech/ngspice/models/cornerRES.lib"), "res_wcs") in libs
    assert dict(desc.sim_libs("ngspice"))[
        Path("/pdk/libs.tech/ngspice/models/cornerMOSlv.lib")
    ] == ("mos_tt")
    with pytest.raises(ValueError, match="no corner 'zz'"):
        desc.sim_libs("ngspice", "zz")
    with pytest.raises(ValueError, match="no spectre"):
        desc.sim_libs("spectre")
    assert any(p.name == "cornerMOSlv.lib" for p, _ in desc.sim_libs("xyce"))
    assert load_pdk("sky130A", "/p").sim_libs("ngspice", "ff")[0][1] == "ff"


GOLDEN = """* aicdo sim.run ota
.lib /pdk/models/cornerMOSlv.lib mos_ss
.include /pdk/extra.lib
.include /work/ota.sp
Xdut inp inn out vb vdd vss ota5t
Vvdd vdd 0 dc 1.2
Vinp inp 0 dc 0.6 ac 0.5
Vpulse vb 0 pulse(0 1.2 0 1n 1n 5n 10n)
.options reltol=0.0001
.options savecurrents
.temp 85
.save v(out) v(inp)
.meas ac gain max vdb(out)
.meas tran vmax max v(out)
.control
set filetype=ascii
op
write 0_op.raw
dc Vvdd 0 1.2 0.1
write 1_dc.raw
ac dec 10 1 1g
write 2_ac.raw
tran 1n 100n 0 uic
write 3_tran.raw
echo done
.endc
.end
"""


def test_build_deck_golden() -> None:
    req = SimRequest.model_validate(
        {
            "netlist_path": "ota.sp",
            "top": "ota5t",
            "analyses": [
                {"type": "op"},
                {"type": "dc", "source": "vdd", "start": 0, "stop": 1.2, "step": 0.1},
                {"type": "ac", "sweep": "dec", "points": 10, "fstart": 1, "fstop": "1g"},
                {"type": "tran", "tstep": "1n", "tstop": "100n", "uic": True},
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
            "save": ["out", "v(inp)"],
            "control": "echo done",
            "options": {"reltol": 0.0001, "savecurrents": True, "noopiter": False},
        }
    )
    deck = build_deck(
        req,
        "/work/ota.sp",
        ["inp", "inn", "out", "vb", "vdd", "vss"],
        libs=[("/pdk/models/cornerMOSlv.lib", "mos_ss")],
        includes=["/pdk/extra.lib"],
        osdi=["/pdk/psp103.osdi", "/pdk/my dir/r3.osdi"],
        init=["set ngbehavior=hsa"],
        title="aicdo sim.run ota",
    )
    assert deck.text == GOLDEN
    assert deck.spiceinit == (
        '* generated by aicdo\nosdi /pdk/psp103.osdi\nosdi "/pdk/my dir/r3.osdi"\n'
        "set ngbehavior=hsa\n"
    )
    assert [r.raw for r in deck.runs] == ["0_op.raw", "1_dc.raw", "2_ac.raw", "3_tran.raw"]


def test_deck_defaults() -> None:
    req = SimRequest.model_validate(
        {"netlist_path": "x.sp", "measures": [{"name": "m", "expr": "x"}]}
    )
    with pytest.raises(ValueError, match="measures need"):
        build_deck(req, "x.sp", None)
    req = SimRequest.model_validate(
        {
            "netlist_path": "x.sp",
            "analyses": [{"type": "ac", "sweep": "dec", "points": 5, "fstart": 1, "fstop": 10}],
            "measures": [{"name": "m", "expr": "max vdb(out)"}],
            "control": ".control\nplot v(out)\n.endc",
        }
    )
    deck = build_deck(req, "x.sp", None)
    assert ".meas ac m max vdb(out)" in deck.text
    assert deck.text.endswith(".endc\n.control\nplot v(out)\n.endc\n.end\n")
    assert deck.spiceinit is None


def test_parse_errors() -> None:
    log = """Warning: Model issue on line 5
Error on line 12 :
  xfoo a b nosuchsubckt
  unknown subckt: xfoo a b nosuchsubckt
Error: no such vector v(zzz)
run simulation(s) aborted
tran: Timestep too small; time = 1e-9
"""
    errs = parse_errors(log)
    assert errs[0].startswith("Error on line 12 : xfoo a b nosuchsubckt")
    assert "Error: no such vector v(zzz)" in errs
    assert "run simulation(s) aborted" in errs
    assert any("Timestep too small" in e for e in errs)
    assert not any(e.startswith("Warning") for e in errs)
