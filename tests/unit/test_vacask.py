# ruff: noqa: E501
"""VACASK backend: deck emission (golden), rejections, raw normalization, probe and run handling
with fake binaries. No VACASK needed; tests/integration/test_vacask.py has the real runs."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.vacask import PINNED_VERSION, VacaskBackend
from aicdo.backends.vacask.deck import (
    UnsupportedRequest,
    build_deck,
    build_toml,
    parse_save,
)
from aicdo.backends.vacask.output import dataset_from_raw, normalize_name, parse_errors
from aicdo.ops.catalogue import SimRequest, SimResult
from aicdo.pdks.model import available_pdks, load_pdk, overlay_root, resolve_overlay
from aicdo.sim import RawPlot, parse_ascii_raw


@pytest.fixture(autouse=True)
def _fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`~` is a temp dir: the default overlay location never reads the real ~/Workspace/tools."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


def make_overlay(home: Path, rev: str, pdk: str = "ihp-sg13g2") -> Path:
    """A converted overlay under the default location, with every file the descriptor names."""
    root = home / "Workspace" / "tools" / "vacask" / "pdks" / pdk / rev / pdk
    desc = load_pdk(pdk)
    setup = desc.sim_setup("vacask")
    assert setup is not None
    for rel in [lib.file for lib in setup.libs] + setup.includes:
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("* x\n")
    return root


FIX = Path(__file__).parent.parent / "fixtures" / "vacask"

NET = """* test
.param vdd=1.2
.subckt amp in out vdd vss w=2u
.param wn={w*2}
XM1 out in vss vss sg13_lv_nmos w={wn} l=0.13u ng=1 m=1
R1 vdd out 10k
C1 out vss 1p
L1 in x 1n
Vb x 0 dc 0.5 ac 1 pulse(0 1 0 1n 1n 5n 10n)
.ends
Cx a 0 1p
Rx a b {r1}
"""


def req(**kw: object) -> SimRequest:
    return SimRequest.model_validate({"netlist_path": "x.sp", **kw})


def deck(r: SimRequest, net: str = NET, **kw: object) -> str:
    return build_deck(r, net, **kw).text  # type: ignore[arg-type]


# ---------------------------------------------------------------- golden deck

GOLDEN = """aicdo sim.run
include "/m/cornerMOSlv.lib" section=mos_ss
include "/m/common.lib"
load "capacitor.osdi"
load "resistor.osdi"
load "inductor.osdi"
model aicdo_c capacitor
model aicdo_r resistor
model aicdo_l inductor
model aicdo_v vsource
model aicdo_i isource
model aicdo_e vcvs
parameters vdd=1.2
cx (a 0) aicdo_c c=1e-12
rx (a b) aicdo_r r=r1
subckt amp (in out vdd vss)
  parameters w=2e-06
  parameters wn=w*2
  l1 (in x) aicdo_l l=1e-09
  vb (x 0) aicdo_v type="pulse" val0=0 val1=1 delay=0 rise=1e-09 fall=1e-09 width=5e-09 period=1e-08 mag=1
  xm1 (out in vss vss) sg13_lv_nmos w=wn l=1.3e-07 ng=1 m=1
  r1 (vdd out) aicdo_r r=10000
  c1 (out vss) aicdo_c c=1e-12
ends
xdut (in out vdd vss) amp
vvin (in 0) aicdo_v dc=0.6 mag=1
vdd (vdd 0) aicdo_v dc=1.2
vss (vss 0) aicdo_v dc=0
iib (vdd out) aicdo_i dc=1e-05
vclk (clk 0) aicdo_v type="pulse" val0=0 val1=1.2 delay=0 rise=1e-09 fall=1e-09 width=5e-09 period=1e-08
cl1 (out 0) aicdo_c c=1e-12
ed (dif 0 out in) aicdo_e gain=0.5
control
  options rawfile="ascii"
  options reltol=0.0001 tran_method="trap" temp=85
  clear saves
  save v(out) v(in) i(vdd) v('x1:n1')
  analysis an0_op op
  clear saves
  save v(out) v(in) i(vdd) v('x1:n1')
  sweep dcsweep instance="vvin" parameter="dc" from=0 to=1.2 mode="lin" points=12
    analysis an1_dc op
  clear saves
  save dv(out) dv(in) di(vdd) dv('x1:n1')
  analysis an2_ac ac from=1 to=1000000 mode="dec" points=5
  clear saves
  save v(out) v(in) i(vdd) v('x1:n1')
  analysis an3_tran tran stop=1e-08 step=1e-11 maxstep=1e-11 start=1e-09 icmode="uic"
endc
"""


def full_request() -> SimRequest:
    return req(
        top="amp",
        analyses=[
            {"type": "op"},
            {"type": "dc", "source": "vin", "start": 0, "stop": 1.2, "step": 0.1},
            {"type": "ac", "sweep": "dec", "points": 5, "fstart": 1, "fstop": "1meg"},
            {"type": "tran", "tstep": "10p", "tstop": "10n", "tstart": "1n", "uic": True},
        ],
        sources=[
            {"name": "vin", "node": "in", "dc": 0.6, "ac": 1},
            {"name": "dd", "node": "vdd", "dc": 1.2},
            {"name": "ss", "node": "vss", "dc": 0},
            {"name": "ib", "kind": "i", "node": "vdd", "ref": "out", "dc": "10u"},
            {"name": "clk", "node": "clk", "wave": "pulse(0 1.2 0 1n 1n 5n 10n)", "dc": 0},
        ],
        elements=[
            {"kind": "c", "name": "l1", "node": "out", "value": "1p"},
            {"kind": "e", "name": "d", "node": "dif", "value": "out in 0.5"},
        ],
        save=["out", "v(in)", "i(vdd)", "x1.n1"],
        temperature=85,
        options={"reltol": 1e-4, "tran_method": "trap"},
    )


def test_golden_deck() -> None:
    d = build_deck(
        full_request(), NET, libs=[("/m/cornerMOSlv.lib", "mos_ss")], includes=["/m/common.lib"]
    )
    assert d.text == GOLDEN
    # the netlist source Vb has dc=0.5 next to a waveform: reported, not dropped silently
    assert len(d.warnings) == 1 and "Vb" in d.warnings[0] or "vb" in d.warnings[0]
    assert [(r.index, r.kind, r.raw) for r in d.runs] == [
        (0, "op", "an0_op.raw"),
        (1, "dc", "an1_dc.raw"),
        (2, "ac", "an2_ac.raw"),
        (3, "tran", "an3_tran.raw"),
    ]
    assert d.runs[1].sweep == "dcsweep" and d.runs[1].x_label == "v(v-sweep)"
    assert d.expected[0] == ["v(out)", "v(in)", "i(vdd)", "v(x1.n1)"]


def test_no_save_means_no_save_lines() -> None:
    text = deck(req(top="amp"))
    assert "save" not in text and "clear saves" not in text
    assert text.endswith('control\n  options rawfile="ascii"\n  analysis an0_op op\nendc\n')


def test_dut_only_when_top_is_a_subckt() -> None:
    assert "xdut" not in deck(req(top="missing"))
    assert "xdut (in out vdd vss) amp" in deck(req(top="AMP"))


def test_identifiers_are_lowercased_and_odd_ones_quoted() -> None:
    net = ".subckt T A B\nR1 A net.1 1k\nR2 net.1 B 1k\n.ends\n"
    text = deck(req(top="T"), net)
    assert "subckt t (a b)" in text
    assert "r1 (a 'net.1') aicdo_r r=1000" in text
    assert "r2 ('net.1' b) aicdo_r" in text
    # a name equal to a reserved word is quoted
    assert "xa ('load' b) foo" in deck(req(), "* x\nXa load b foo\n")


def test_libs_and_includes_come_first() -> None:
    lines = deck(req(), libs=[("/a b/x.lib", "s1")], includes=["/a/y.lib"]).splitlines()
    assert lines[1:3] == ['include "/a b/x.lib" section=s1', 'include "/a/y.lib"']


# ---------------------------------------------------------------- sources


def _src(**kw: object) -> str:
    text = deck(req(sources=[{"name": "s", "node": "n", **kw}]), "* x\n")
    return next(ln for ln in text.splitlines() if ln.startswith(("vs", "is")))


def test_source_forms() -> None:
    assert _src() == "vs (n 0) aicdo_v dc=0"
    assert _src(dc=1.5, ac=1) == "vs (n 0) aicdo_v dc=1.5 mag=1"
    assert _src(ac="0.5") == "vs (n 0) aicdo_v dc=0 mag=0.5"
    assert _src(kind="i", dc="1u", ref="b") == "is (n b) aicdo_i dc=1e-06"


def test_waveforms() -> None:
    assert _src(wave="pulse(0 1 0 1n 1n 5n 10n)") == (
        'vs (n 0) aicdo_v type="pulse" val0=0 val1=1 delay=0 rise=1e-09 fall=1e-09 width=5e-09 '
        "period=1e-08"
    )
    assert _src(wave="sin(0.6 0.1 1meg 0 0 90)") == (
        'vs (n 0) aicdo_v type="sine" sinedc=0.6 ampl=0.1 freq=1000000 delay=0 theta=0 tdphase=90'
    )
    assert _src(wave="pwl(0 0 1u 1 2u 0)") == (
        'vs (n 0) aicdo_v type="pwl" wave=[0, 0, 1e-06, 1, 2e-06, 0]'
    )
    assert _src(wave="exp(0 1 1u 2u 5u 3u)") == (
        'vs (n 0) aicdo_v type="exp" val0=0 val1=1 delay=1e-06 td2=4e-06 tau1=2e-06 tau2=3e-06'
    )
    # an AC magnitude rides along with a waveform
    assert _src(wave="pwl(0 0 1u 1)", ac=1).endswith("mag=1")


def test_pulse_zero_rise_fall_default_to_tstep_like_spice() -> None:
    r = req(
        analyses=[{"type": "tran", "tstep": "2n", "tstop": "1u"}],
        sources=[{"name": "s", "node": "n", "wave": "pulse(0 1 0 0 0 5n 10n)", "dc": 0}],
    )
    text = deck(r, "* x\n")
    assert "rise=2e-09 fall=2e-09 width=5e-09" in text
    # missing rise/fall without a transient analysis: 1n
    assert "rise=1e-09 fall=1e-09" in _src(wave="pulse(0 1)")


def test_dc_with_waveform_warns_unless_it_matches_t0() -> None:
    r = req(sources=[{"name": "s", "node": "n", "wave": "pulse(0 1 0 1n 1n 5n 10n)", "dc": 0.3}])
    d = build_deck(r, "* x\n")
    assert d.warnings and "dc=0.3 is ignored" in d.warnings[0]
    r = req(sources=[{"name": "s", "node": "n", "wave": "pulse(0 1 0 1n 1n 5n 10n)", "dc": 0}])
    assert build_deck(r, "* x\n").warnings == []


def test_netlist_source_cards() -> None:
    net = "* x\nVdd vdd 0 1.2\nI1 a b dc 1u ac 1\nVs s 0 dc 0 sin(0 1 1k)\n"
    text = deck(req(), net)
    assert "vdd (vdd 0) aicdo_v dc=1.2" in text
    assert "i1 (a b) aicdo_i dc=1e-06 mag=1" in text
    assert 'vs (s 0) aicdo_v type="sine" sinedc=0 ampl=1 freq=1000' in text


# ---------------------------------------------------------------- analyses


def test_dc_sweep_keeps_the_endpoint_and_direction() -> None:
    def sweep(**kw: object) -> str:
        r = req(
            analyses=[{"type": "dc", "source": "vin", **kw}],
            sources=[{"name": "vin", "node": "a", "dc": 0}],
        )
        return next(ln for ln in deck(r, "* x\n").splitlines() if ln.startswith("  sweep"))

    assert 'from=0 to=1.2 mode="lin" points=12' in sweep(start=0, stop=1.2, step=0.1)
    assert 'from=1 to=0 mode="lin" points=4' in sweep(start=1, stop=0, step=-0.25)
    # a span that is not a whole number of steps ends on the last full step, like SPICE
    assert 'from=0 to=0.9 mode="lin" points=3' in sweep(start=0, stop=1, step=0.3)
    assert "values=[0.5]" in sweep(start=0.5, stop=0.5, step=0.1)
    assert 'from=0 to=3 mode="lin" points=3' in sweep(start=0, stop="3", step="1")
    # a source that is not a request source is swept by its own name
    r = req(analyses=[{"type": "dc", "source": "vsup", "start": 0, "stop": 1, "step": 1}])
    assert 'instance="vsup"' in deck(r, "* x\n")
    with pytest.raises(UnsupportedRequest, match="step must move"):
        sweep(start=0, stop=1, step=-0.1)
    with pytest.raises(UnsupportedRequest, match="step must move"):
        sweep(start=0, stop=1, step=0)


def test_dc_sweep_of_a_current_source_and_of_a_waveform_source() -> None:
    r = req(
        analyses=[{"type": "dc", "source": "ib", "start": 0, "stop": 1e-3, "step": 5e-4}],
        sources=[{"name": "ib", "kind": "i", "node": "a", "dc": 0}],
    )
    d = build_deck(r, "* x\n")
    assert 'instance="iib"' in d.text and d.runs[0].x_label == "i(i-sweep)"
    r = req(
        analyses=[{"type": "dc", "source": "clk", "start": 0, "stop": 1, "step": 1}],
        sources=[{"name": "clk", "node": "a", "wave": "pwl(0 0 1 1)"}],
    )
    with pytest.raises(UnsupportedRequest, match="has a waveform"):
        build_deck(r, "* x\n")


def test_ac_sweeps() -> None:
    def ac(**kw: object) -> str:
        r = req(analyses=[{"type": "ac", "fstart": 10, "fstop": "1k", **kw}])
        return next(ln for ln in deck(r, "* x\n").splitlines() if "analysis" in ln)

    assert ac(sweep="dec", points=7).endswith('ac from=10 to=1000 mode="dec" points=7')
    assert ac(sweep="oct", points=3).endswith('mode="oct" points=3')
    # SPICE counts points, VACASK intervals
    assert ac(sweep="lin", points=11).endswith('mode="lin" points=10')
    assert ac(sweep="lin", points=1).endswith("ac values=[10]")


def test_tran_step_semantics() -> None:
    def tran(**kw: object) -> str:
        r = req(analyses=[{"type": "tran", **kw}])
        return next(ln for ln in deck(r, "* x\n").splitlines() if "analysis" in ln)

    # TSTEP bounds the internal step; with a short run the 1/50 rule of ngspice applies
    assert tran(tstep="1u", tstop="10u").endswith("tran stop=1e-05 step=2e-07 maxstep=2e-07")
    assert tran(tstep="1n", tstop="1u").endswith("tran stop=1e-06 step=1e-09 maxstep=1e-09")
    assert tran(tstep="1n", tstop="1u", tstart="100n").endswith("start=1e-07")
    assert tran(tstep="1n", tstop="1u", uic=True).endswith('icmode="uic"')
    # expressions stay symbolic
    assert tran(tstep="tp", tstop="10*tp").endswith("tran stop=10*tp step=tp maxstep=tp")


def test_spice_si_suffixes_become_plain_floats() -> None:
    """SPICE suffixes are case-insensitive (1M = 1e-3, 1g = 1e9); VACASK reads `M` as mega and
    knows no lowercase `g`: nothing scaled may reach VACASK as text."""
    from aicdo.backends.vacask.deck import _val

    assert _val("1M") == "0.001" and _val("1Meg") == "1000000" and _val("1g") == "1000000000"
    assert _val("100nF") == "1e-07" and _val("{2*1u+w}") == "2*1e-06+w"
    assert _val("vdd/2") == "vdd/2" and _val("tp") == "tp" and _val("a1k") == "a1k"
    r = req(analyses=[{"type": "ac", "fstart": "1M", "fstop": "1g"}])
    assert 'ac from=0.001 to=1000000000 mode="dec"' in deck(r)


def test_options_and_temperature() -> None:
    text = deck(req(options={"a": True, "b": False, "c": 3, "d": 1e-3, "e": "x"}, temperature=-20))
    assert 'options a=1 b=0 c=3 d=0.001 e="x" temp=-20' in text


# ---------------------------------------------------------------- save


def test_save_parsing() -> None:
    assert parse_save("out") == ("v", "out")
    assert parse_save("V(OUT)") == ("v", "out")
    assert parse_save("i(vdd)") == ("i", "vdd")
    assert parse_save("v(x1.n1)") == ("v", "x1.n1")
    for bad in ("vdb(out)", "@m1[gm]", "v(a,b)", "ix(vdd)"):
        with pytest.raises(UnsupportedRequest, match="only node voltages"):
            parse_save(bad)


# ---------------------------------------------------------------- rejections


def test_measures_do_not_reach_the_deck() -> None:
    """aicdo evaluates them from the results: the deck is the same with or without."""
    m = [{"name": "gain", "expr": "max vdb(out)"}]
    assert build_deck(req(measures=m), "* x\n").text == build_deck(req(), "* x\n").text


def test_large_whole_numbers_are_written_as_reals() -> None:
    """VACASK parses a digits-only literal as a 32-bit integer; 1 TF would be out of bounds."""
    r = req(elements=[{"kind": "c", "name": "big", "node": "out", "value": "1T"}])
    assert "c=1000000000000.0" in build_deck(r, "* x\n").text


def test_rejects_raw_control_text_and_rawfile_option() -> None:
    with pytest.raises(UnsupportedRequest, match="raw `control` text"):
        build_deck(req(control="alter vin = 1"), "* x\n")
    with pytest.raises(UnsupportedRequest, match="rawfile"):
        build_deck(req(options={"rawfile": "binary"}), "* x\n")


@pytest.mark.parametrize(
    ("net", "match"),
    [
        ("* x\nM1 d g s b nmos w=1u l=1u\n", "MOS transistors are X"),
        ("* x\nD1 a b dmod\n", r"device letter D is not translated"),
        ("* x\nQ1 c b e bjt\n", r"device letter Q"),
        ("* x\nR1 a b rppd w=1u l=1u\n", "R card with model 'rppd'"),
        ("* x\nR1 a b 1k m=2\n", "parameter.*m"),
        ("* x\nC1 a b 1p ic=0\n", "parameter.*ic"),
        ("* x\n.model nmos nmos level=1\n", r"directive \.model"),
        ("* x\n.include foo.lib\n", r"directive \.include"),
        ("* x\n.global vdd\n", r"directive \.global"),
        ("* x\n.options reltol=1e-4\n", r"directive \.options"),
        ("* x\nG1 a b c d 1m\n", "device letter G"),
        ("* x\nL1 a b 1n ic=1\n", "expected `L<name>"),
        ("* x\nV1 a 0 sffm(0 1 1k 1 1k)\n", "cannot read|not supported"),
        ("* x\nV1 a 0 ac 1 90\n", "AC phase"),
        ("* x\n.subckt a b\nR1 a b 1k\n", "never closed"),
        ("#bad\n", "unrecognized line"),
    ],
)
def test_rejects_unsupported_cards(net: str, match: str) -> None:
    with pytest.raises(UnsupportedRequest, match=match):
        build_deck(req(), net)


def test_rejects_bad_waveforms_and_elements() -> None:
    for wave, match in [
        ("sffm(0 1 1k 1 1k)", "not supported"),
        ("pulse(0)", "2 to 7"),
        ("pwl(0 0 1u)", "pairs"),
        ("exp(0 1)", "numeric times"),
        ("exp(0 1 2u 1u 1u 1u)", "td2 > td1"),
        ("1.2", "expected pulse"),
    ]:
        r = req(sources=[{"name": "s", "node": "n", "wave": wave}])
        with pytest.raises(UnsupportedRequest, match=match):
            build_deck(r, "* x\n")
    r = req(elements=[{"kind": "e", "name": "d", "node": "a", "value": "only two"}])
    with pytest.raises(UnsupportedRequest, match="ctrl\\+ ctrl- gain"):
        build_deck(r, "* x\n")


def test_toml() -> None:
    assert build_toml([], []) is None
    t = build_toml(["/m/a", "/m/b"], ["/m/osdi"])
    assert t == (
        '# generated by aicdo\n[Paths]\ninclude_path_prefix = ["/m/a", "/m/b"]\n'
        'module_path_prefix = ["/m/osdi"]\n'
    )


# ---------------------------------------------------------------- raw normalization


def _plot(name: str) -> RawPlot:
    return parse_ascii_raw((FIX / name).read_text())[-1]


def test_normalize_name() -> None:
    assert normalize_name("out") == "v(out)"
    assert normalize_name("vin:flow(br)") == "i(vin)"
    assert normalize_name("xdut:mid") == "v(xdut.mid)"
    assert normalize_name("xdut:l1:flow(br)") == "i(xdut.l1)"
    assert normalize_name("xn1:nsg13_lv_nmos:flow(noii)") == "i(xn1.nsg13_lv_nmos#noii)"


def test_op_dataset() -> None:
    ds = dataset_from_raw(_plot("rc_op.raw"), "op", "op", None)
    assert (ds.analysis, ds.x_label, ds.x) == ("op", "op", [0.0])
    assert set(ds.vectors) == {"v(in)", "v(out)", "i(vin)"}
    assert ds.vectors["v(out)"] == [1.0]


def test_dc_sweep_plot_is_named_operating_point_but_keeps_its_axis() -> None:
    plot = _plot("rc_dc.raw")
    assert "operating" in plot.plotname.lower()
    ds = dataset_from_raw(plot, "dc", "v(v-sweep)", "dcsweep")
    assert ds.analysis == "dc" and ds.x_label == "v(v-sweep)"
    assert ds.x == [0.0, 0.5, 1.0]
    assert ds.vectors["v(out)"] == pytest.approx([0.0, 0.5, 1.0])
    assert "dcsweep" not in "".join(ds.vectors)


def test_ac_dataset_is_complex_with_a_real_frequency_axis() -> None:
    ds = dataset_from_raw(_plot("rc_ac.raw"), "ac", "frequency", None)
    assert ds.x_label == "frequency" and ds.x[0] == 1.0 and ds.x[-1] == 100.0
    out = ds.vectors["v(out)"]
    assert all(isinstance(v, complex) for v in out)
    assert abs(out[0]) == pytest.approx(1.0, rel=1e-3)  # far below fc = 159 Hz
    assert ds.vectors["i(vin)"][0].real < 0  # current into the source: ngspice sign


def test_tran_dataset() -> None:
    ds = dataset_from_raw(_plot("rc_tran.raw"), "tran", "time", None)
    assert ds.x_label == "time" and ds.x[0] == 0.0 and ds.x[-1] == pytest.approx(3e-3)
    assert len(ds.x) == len(ds.vectors["v(out)"]) == 54


def test_malformed_plots_fail() -> None:
    plot = _plot("rc_op.raw")
    with pytest.raises(ValueError, match="no data"):
        dataset_from_raw(type(plot)(), "op", "op", None)
    with pytest.raises(ValueError, match="expected sweep vector 'frequency'"):
        dataset_from_raw(_plot("rc_tran.raw"), "ac", "frequency", None)
    with pytest.raises(ValueError, match="operating point has"):
        dataset_from_raw(_plot("rc_tran.raw"), "op", "op", None)
    with pytest.raises(ValueError, match="truncated"):
        parse_ascii_raw((FIX / "rc_tran.raw").read_text()[:2000])


def test_parse_errors_drops_banner_and_progress() -> None:
    log = (FIX / "error.log").read_text()
    assert parse_errors(log) == [
        "Master 'vsource' not found. | v1 (a 0) vsource dc=1 | ^ | 4:1 (0x28) in /x/c.sim"
    ]
    assert parse_errors("This is vacask 0.3.4.\nRunning analysis 'a'.\n  Elapsed time: 1\n") == []


# ---------------------------------------------------------------- PDK descriptor


def test_ihp_descriptor_has_an_overlay_setup() -> None:
    desc = load_pdk("ihp-sg13g2")
    setup = desc.sim_setup("vacask")
    assert setup is not None and setup.overlay
    assert setup.corners() == ["ff", "fs", "sf", "ss", "tt"]
    libs = desc.sim_libs("vacask", "ss", root="/ov/ihp-sg13g2")
    assert [(str(p), s) for p, s in libs] == [
        ("/ov/ihp-sg13g2/libs.tech/vacask/models/cornerMOSlv.lib", "mos_ss"),
        ("/ov/ihp-sg13g2/libs.tech/vacask/models/cornerMOShv.lib", "mos_ss"),
        ("/ov/ihp-sg13g2/libs.tech/vacask/models/cornerRES.lib", "res_wcs"),
        ("/ov/ihp-sg13g2/libs.tech/vacask/models/cornerCAP.lib", "cap_wcs"),
    ]
    # the other simulators' setups are not overlays
    assert not desc.sim_setup("ngspice").overlay  # type: ignore[union-attr]


def test_overlay_root_setting() -> None:
    assert overlay_root({}, "p") is None
    assert overlay_root({"model_root": "/a"}, "p") == "/a"
    assert overlay_root({"model_root": "/a", "model_roots": {"p": "/b"}}, "p") == "/b"
    assert overlay_root({"model_roots": {"q": "/b"}}, "p") is None
    assert overlay_root({"model_root": "~/x"}, "p") == str(Path("~/x").expanduser())


# ---------------------------------------------------------------- backend


def fake_vacask(tmp_path: Path, version: str = PINNED_VERSION, body: str = "") -> str:
    p = tmp_path / "fakevacask"
    p.write_text(f'#!/bin/sh\necho "This is vacask {version}."\n{body}')
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)


def ctx(tmp_path: Path, **kw: object) -> BackendContext:
    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", **kw)  # type: ignore[arg-type]


def netlist(tmp_path: Path) -> str:
    p = tmp_path / "rc.sp"
    p.write_text(".subckt rc in out\nR1 in out 1k\nC1 out 0 1u\n.ends rc\n")
    return str(p)


def test_capabilities_and_pdk_table() -> None:
    b = VacaskBackend()
    f = b.capabilities()["sim.run"].features
    assert f["analyses"] == ["op", "dc", "ac", "tran"]
    assert f["measures"] is True and f["measure_engine"] == "aicdo"
    assert f["variants"] is True and f["corners"] is True
    assert b.domains == {"sim"}
    assert b.pdk_table() == {"ihp-sg13g2": None}
    assert "ihp-sg13g2" in available_pdks()
    assert b.pdk_support("sim.run", "ihp-sg13g2") is None
    assert b.pdk_support("sim.run", "sky130A")


async def test_probe(tmp_path: Path) -> None:
    b = VacaskBackend()
    p = await b.probe(ctx(tmp_path, settings={"binary": fake_vacask(tmp_path)}))
    assert p.available and p.version == PINNED_VERSION
    p = await b.probe(ctx(tmp_path, settings={"binary": fake_vacask(tmp_path, "0.4.0")}))
    assert not p.available and p.version == "0.4.0" and "qualified for 0.3.4" in p.reason
    s = {"binary": fake_vacask(tmp_path, "0.4.0"), "unpinned": True}
    assert (await b.probe(ctx(tmp_path, settings=s))).available
    p = await b.probe(ctx(tmp_path, settings={"binary": str(tmp_path / "nope")}))
    assert not p.available and "does not exist" in p.reason


async def run(r: SimRequest, c: BackendContext) -> SimResult:
    res = await VacaskBackend().handle("sim.run", r, c)
    assert isinstance(res, SimResult)
    return res


async def test_rejections_come_back_as_failed_results(tmp_path: Path) -> None:
    c = ctx(tmp_path, settings={"binary": fake_vacask(tmp_path)})
    r = SimRequest(
        netlist_path=netlist(tmp_path),
        variants=[{"name": "v1", "overrides": [{"source": "nope", "ac": 1}]}],
    )
    res = await run(r, c)
    assert not res.ok and "rejected by vacask" in res.messages[0]
    assert "not a source of the request" in res.messages[0]
    assert not (tmp_path / "run" / "deck.sim").exists()  # nothing was run
    res = await run(SimRequest(netlist_path=netlist(tmp_path), control="x"), c)
    assert not res.ok and "raw `control` text" in res.messages[0]


async def test_missing_binary_netlist_and_corner(tmp_path: Path) -> None:
    res = await run(
        SimRequest(netlist_path=netlist(tmp_path)),
        ctx(tmp_path, settings={"binary": "/nope/vacask"}),
    )
    assert not res.ok and "[backends.vacask] binary" in res.messages[0]
    c = ctx(tmp_path, settings={"binary": fake_vacask(tmp_path)})
    res = await run(SimRequest(netlist_path=str(tmp_path / "missing.sp")), c)
    assert not res.ok and "netlist not found" in res.messages[0]
    res = await run(SimRequest(netlist_path=netlist(tmp_path), corner="ss"), c)
    assert not res.ok and "a corner needs a PDK" in res.messages[0]


async def test_overlay_not_configured_is_a_clear_error(tmp_path: Path) -> None:
    c = ctx(
        tmp_path,
        pdk="ihp-sg13g2",
        pdk_root=str(tmp_path / "pdk"),
        settings={"binary": fake_vacask(tmp_path)},
    )
    res = await run(SimRequest(netlist_path=netlist(tmp_path)), c)
    assert not res.ok
    assert "needs converted VACASK models" in res.messages[0]
    assert "model_roots.ihp-sg13g2" in res.messages[0]
    # configured, but not an overlay
    c.settings["model_roots"] = {"ihp-sg13g2": str(tmp_path / "empty")}
    res = await run(SimRequest(netlist_path=netlist(tmp_path)), c)
    assert not res.ok and "is not a converted overlay" in res.messages[0]


async def test_no_raw_file_fails_the_run(tmp_path: Path) -> None:
    c = ctx(tmp_path, settings={"binary": fake_vacask(tmp_path)})
    res = await run(SimRequest(netlist_path=netlist(tmp_path)), c)
    assert not res.ok and "no raw file an0_op.raw was written" in " ".join(res.messages)
    assert (tmp_path / "run" / "deck.sim").is_file() and (tmp_path / "run" / "vacask.log").is_file()


async def test_malformed_raw_fails_the_run(tmp_path: Path) -> None:
    raw = (FIX / "rc_op.raw").read_text()
    body = f"cat > an0_op.raw <<'EOF'\n{raw[: len(raw) // 2]}\nEOF\n"
    c = ctx(tmp_path, settings={"binary": fake_vacask(tmp_path, body=body)})
    res = await run(SimRequest(netlist_path=netlist(tmp_path)), c)
    assert not res.ok and "an0_op.raw" in " ".join(res.messages)


async def test_good_raw_through_a_fake_binary_and_a_failing_one(tmp_path: Path) -> None:
    body = f"cp {FIX / 'rc_op.raw'} an0_op.raw\n"
    c = ctx(tmp_path, settings={"binary": fake_vacask(tmp_path, body=body)})
    res = await run(SimRequest(netlist_path=netlist(tmp_path), top="rc"), c)
    assert res.ok, res.messages
    assert {a.kind.value for a in res.artifacts} == {"spice", "log", "waveform"}
    assert [t.name for t in res.vectors] == ["v(in)", "v(out)", "i(vin)"]
    # a requested vector that the results do not hold fails the run
    r = SimRequest(netlist_path=netlist(tmp_path), top="rc", save=["v(nothere)"])
    res = await run(r, c)
    assert not res.ok and "requested vector(s) not in the results: v(nothere)" in res.messages[-1]
    # a non-zero exit with diagnostics reports them
    body = 'echo "Master \'vsource\' not found."\necho "  v1 (a 0) vsource"\nexit 1\n'
    c = ctx(tmp_path / "x", settings={"binary": fake_vacask(tmp_path, body=body)})
    res = await run(SimRequest(netlist_path=netlist(tmp_path)), c)
    assert not res.ok and any("Master 'vsource' not found." in m for m in res.messages)


def test_overlay_configured_wins_over_default(_fake_home: Path) -> None:
    make_overlay(_fake_home, "r1")
    desc = load_pdk("ihp-sg13g2")
    got = resolve_overlay({"model_roots": {"ihp-sg13g2": "/cfg"}}, desc, "vacask")
    assert got.root == "/cfg" and got.source == "config" and not got.error


def test_overlay_default_single_revision(_fake_home: Path) -> None:
    root = make_overlay(_fake_home, "r1")
    got = resolve_overlay({}, load_pdk("ihp-sg13g2"), "vacask")
    assert got.root == str(root) and got.source.startswith("default location ")
    # a revision dir without a converted overlay is not a candidate
    (root.parent.parent / "r0" / "ihp-sg13g2").mkdir(parents=True)
    assert resolve_overlay({}, load_pdk("ihp-sg13g2"), "vacask").root == str(root)


def test_overlay_default_none(_fake_home: Path) -> None:
    got = resolve_overlay({}, load_pdk("ihp-sg13g2"), "vacask")
    assert got.root is None and not got.error
    (_fake_home / "Workspace/tools/vacask/pdks/ihp-sg13g2/r0/ihp-sg13g2").mkdir(parents=True)
    got = resolve_overlay({}, load_pdk("ihp-sg13g2"), "vacask")
    assert got.root is None and not got.error


def test_overlay_default_multiple_is_an_error(_fake_home: Path) -> None:
    make_overlay(_fake_home, "r1")
    make_overlay(_fake_home, "r2")
    got = resolve_overlay({}, load_pdk("ihp-sg13g2"), "vacask")
    assert got.root is None
    assert "r1" in got.error and "r2" in got.error and "model_roots.ihp-sg13g2" in got.error


async def test_run_uses_default_overlay_and_records_it(tmp_path: Path, _fake_home: Path) -> None:
    root = make_overlay(_fake_home, "r1")
    c = ctx(
        tmp_path,
        pdk="ihp-sg13g2",
        pdk_root=str(tmp_path / "pdk"),
        settings={"binary": fake_vacask(tmp_path)},
    )
    notes: list[str] = []
    deck, _ = VacaskBackend()._plan(SimRequest(netlist_path=netlist(tmp_path)), c, notes)
    assert deck.text and any(str(root) in n and "default location" in n for n in notes)
    c.settings["model_roots"] = {"ihp-sg13g2": str(root)}
    notes = []
    VacaskBackend()._plan(SimRequest(netlist_path=netlist(tmp_path)), c, notes)
    assert any(str(root) in n and "from config" in n for n in notes)
    make_overlay(_fake_home, "r2")
    del c.settings["model_roots"]
    res = await run(SimRequest(netlist_path=netlist(tmp_path)), c)
    assert not res.ok and "several converted vacask model overlays" in res.messages[0]
