"""The generic netlist converter (`ir/netlist_convert.py`, `ir/expr.py`): no backend involved."""

from __future__ import annotations

from pathlib import Path

import pytest

from aicdo.ir.expr import ExprError, evaluate
from aicdo.ir.netlist import parse_spice
from aicdo.ir.netlist_convert import (
    ConvertError,
    NetlistDialect,
    PrimitiveDef,
    convert_netlist,
    from_lvs_cards,
    port_directions,
    standardize,
    to_lvs_cards,
    to_pdk_form,
)
from aicdo.pdks.model import load_pdk

IHP = load_pdk("ihp-sg13g2").device_cards
SKY = load_pdk("sky130A").device_cards
ROOT = Path(__file__).resolve().parents[2]

CDL = """\
.SUBCKT nmos4_standard B D G S PARAMS: l=130n w=400n nf=1
*.PININFO B:B D:B G:B S:B
MM0 D G S B sg13_lv_nmos l=l w='w*nf' ng=nf m=1
.ENDS
.SUBCKT pmos4_standard B D G S PARAMS: l=130n w=600n nf=1
MM0 D G S B sg13_lv_pmos l=l w='w*nf' ng=nf m=1
.ENDS
.SUBCKT nmos4_standard_w80_l26_seg3 b d g s
XN b d g s / nmos4_standard l=130n nf=3 w=400n
.ENDS
.SUBCKT pmos4_standard_w120_l26_seg3 b d g s
XP b d g s / pmos4_standard l=130n nf=3 w=600n
.ENDS
.SUBCKT inverter in out VDD VSS
*.PININFO in:I out:O VDD:B VSS:B
XN VSS out in VSS / nmos4_standard_w80_l26_seg3
XP VDD out in VDD / pmos4_standard_w120_l26_seg3
.ENDS
"""

WANTED = """\
.subckt inverter in out VDD VSS
*.ipin in
*.opin out
*.iopin VDD
*.iopin VSS
XN out in VSS VSS sg13_lv_nmos w=1.2u l=0.13u ng=3 m=1
XP out in VDD VDD sg13_lv_pmos w=1.8u l=0.13u ng=3 m=1
.ends
"""


def conv(text: str, **kw):  # type: ignore[no-untyped-def]
    return convert_netlist(text, cards=kw.pop("cards", IHP), pdk=kw.pop("pdk", "ihp-sg13g2"), **kw)


# ---------------------------------------------------------------- expressions


def test_expr_si_suffixes_and_arithmetic() -> None:
    assert evaluate("130n", {}) == pytest.approx(130e-9)
    assert evaluate("1.5meg", {}) == pytest.approx(1.5e6)
    assert evaluate("'2*(3+4)'", {}) == 14
    assert evaluate("{2**3}", {}) == 8 and evaluate("2^3", {}) == 8
    assert evaluate("-a + 4", {"a": 1.0}) == 3
    assert evaluate("1.0e6*l", {"l": 2e-6}) == pytest.approx(2.0)
    assert evaluate("max(a, 3)", {"a": 1.0}) == 3
    assert evaluate("W*Nf", {"w": 400e-9, "nf": 3.0}) == pytest.approx(1.2e-6)  # case-insensitive


def test_expr_chain_and_errors() -> None:
    scope: dict[str, float | str] = {"a": "b*2", "b": 3.0}
    assert evaluate("a+1", scope) == 7
    for bad in ("nope", "1/0", "2 +", "(1", "a b", "import os"):
        with pytest.raises(ExprError):
            evaluate(bad, {})
    with pytest.raises(ExprError):
        evaluate("a", {"a": "a"})  # refers to itself
    with pytest.raises(ExprError):
        evaluate("__import__('os')", {})


# ---------------------------------------------------------------- inlining and cards


def test_inlines_wrappers_into_the_ihp_card_form() -> None:
    res = conv(CDL)
    assert res.text.split("\n", 1)[1] == WANTED
    assert res.top == "inverter" and res.primitives == 2 and res.inlined == 4
    assert res.warnings == []
    nl = parse_spice(res.text)
    assert [s.name for s in nl.subckts] == ["inverter"]
    xn = nl.subckts[0].devices[0]
    assert xn.model == "sg13_lv_nmos" and xn.terminals == ["out", "in", "VSS", "VSS"]
    assert xn.params == {"w": pytest.approx(1.2e-6), "l": pytest.approx(0.13e-6), "ng": 3, "m": 1}


def test_parameter_chain_instance_defaults_enclosing() -> None:
    text = """\
.param wf=1u
.subckt leaf d g s b PARAMS: nf=1 w=wf
M1 d g s b sg13_lv_nmos w=w*nf l=0.5u ng=nf
.ends
.subckt mid d g s b PARAMS: k=2
X1 d g s b / leaf nf=k
.ends
.subckt top d g s b
X1 d g s b / mid k=4
X2 d g s b / mid
.ends
"""
    res = conv(text)
    cards = [ln for ln in res.text.splitlines() if ln.startswith("X")]
    assert cards[0] == "X1 d g s b sg13_lv_nmos w=4u l=0.5u ng=4 m=1"
    assert cards[1] == "X2 d g s b sg13_lv_nmos w=2u l=0.5u ng=2 m=1"


def test_internal_nets_get_hierarchical_names_and_ports_map() -> None:
    text = """\
.subckt pair a b vss
M1 a n1 vss vss sg13_lv_nmos w=1u l=1u
M2 b n1 vss vss sg13_lv_nmos w=1u l=1u
.ends
.subckt top x y gnd!
Xp x y gnd! pair
Xq x y gnd! pair
.ends
"""
    res = conv(text)
    lines = [ln for ln in res.text.splitlines() if ln.startswith("X")]
    assert lines[0].startswith("Xp.M1 x Xp.n1 gnd! gnd! sg13_lv_nmos")
    assert lines[3].startswith("Xq.M2 y Xq.n1 gnd! gnd!")
    assert len({ln.split()[0] for ln in lines}) == 4


def test_instance_multiplier_scales_m() -> None:
    text = """\
.subckt cell d g s b
M1 d g s b sg13_lv_nmos w=1u l=1u m=2
.ends
.subckt top d g s b
X1 d g s b cell m=3
.ends
"""
    assert " m=6" in conv(text).text


def test_direct_x_form_and_m_card_round_trip() -> None:
    text = (
        ".subckt t d g s b\nM1 d g s b sg13_lv_pmos w=1u l=130n nf=2\n"
        "XM2 d g s b sg13_lv_nmos w=2u l=1u ng=1 m=1\n.ends\n"
    )
    res = conv(text)
    assert "XM1 d g s b sg13_lv_pmos w=1u l=0.13u ng=2 m=1" in res.text  # nf spelled ng
    assert "XM2 d g s b sg13_lv_nmos w=2u l=1u ng=1 m=1" in res.text
    assert res.warnings == []


def test_resistor_card_gets_body_net() -> None:
    text = ".subckt t a b\nR1 a b rsil w=0.5u l=2u\n.ends\n"
    assert "XR1 a b sub! rsil w=0.5u l=2u m=1" in conv(text).text


# ---------------------------------------------------------------- ports, keep, directions


def test_port_directions() -> None:
    d = port_directions(CDL)
    assert d["inverter"] == {"in": "ipin", "out": "opin", "VDD": "iopin", "VSS": "iopin"}
    xs = "**.subckt a\n*.ipin x\n*.opin y\n*.iopin z\n"
    assert port_directions(xs)[""] == {"x": "ipin", "y": "opin", "z": "iopin"}


def test_keep_leaves_hierarchy_and_converts_inside() -> None:
    res = conv(CDL, keep=["nmos4_standard_w80_l26_seg3"])
    nl = parse_spice(res.text)
    assert [s.name for s in nl.subckts] == ["nmos4_standard_w80_l26_seg3", "inverter"]
    assert nl.subckts[0].devices[0].model == "sg13_lv_nmos"
    inv = nl.subckts[1]
    assert inv.devices[0].model == "nmos4_standard_w80_l26_seg3"  # instance kept
    assert inv.devices[1].model == "sg13_lv_pmos"
    assert res.kept == ["nmos4_standard_w80_l26_seg3"]
    nope = conv(CDL, keep=["nope"]).warnings
    assert nope == ["warning: keep: no subcircuit 'nope' in the netlist; ignored"]


def test_kept_instance_parameters_are_reported() -> None:
    text = (
        ".subckt cell d g s b PARAMS: nf=1\nM1 d g s b sg13_lv_nmos w=1u l=1u ng=nf\n.ends\n"
        ".subckt top d g s b\nX1 d g s b cell nf=2\n.ends\n"
    )
    res = conv(text, keep=["cell"])
    assert any("not passed" in w for w in res.warnings)


def test_top_selection() -> None:
    res = conv(CDL + ".SUBCKT other a b\nR1 a b 1k\n.ENDS\n", top="inverter")
    assert res.top == "inverter"
    with pytest.raises(ConvertError, match="not found"):
        conv(CDL, top="missing")


def test_flat_netlist_without_subckt_becomes_one() -> None:
    res = conv("**.subckt amp a b\nM1 a b b b sg13_lv_nmos w=1u l=1u\n")
    assert res.top == "amp" and ".subckt amp a b" in res.text
    assert any("no .subckt" in w for w in res.warnings)


# ---------------------------------------------------------------- problems are reported


def test_unresolved_model_and_black_box_are_warned_and_kept() -> None:
    text = """\
.subckt top a b
X1 a b mystery_cell w=1
M1 a b b b weird_model w=1u
M2 a b b b sg13_lv_nmos w=1u l=1u
.ends
"""
    res = conv(text)
    assert "X1 a b mystery_cell w=1" in res.text
    assert "M1 a b b b weird_model w=1u" in res.text
    assert sum("is not a primitive" in w for w in res.warnings) == 2


def test_no_primitive_at_all_is_an_error() -> None:
    with pytest.raises(ConvertError, match="no primitive device"):
        conv(".subckt top a b\nR1 a b 1k\n.ends\n")


def test_subckt_without_primitive_is_copied_with_a_warning() -> None:
    text = """\
.subckt opaque a b
R1 a b 1k
.ends
.subckt top a b
X1 a b opaque
M1 a b b b sg13_lv_nmos w=1u l=1u
.ends
"""
    res = conv(text)
    nl = parse_spice(res.text)
    assert [s.name for s in nl.subckts] == ["opaque", "top"]
    assert res.verbatim == ["opaque"]
    assert any("no primitive device" in w for w in res.warnings)


def test_unknown_parameter_and_unevaluable_expression() -> None:
    text = ".subckt t d g s b\nM1 d g s b sg13_lv_nmos w='q*2' l=1u mm_ok=1 foo=3\n.ends\n"
    res = conv(text)
    assert any("'q*2'" in w and "unknown parameter" in w for w in res.warnings)
    assert any("'foo'" in w and "dropped" in w for w in res.warnings)
    assert any("'mm_ok'" in w for w in res.warnings)
    assert "w='q*2'" in res.text  # kept as written, not silently replaced


def test_missing_required_parameter_is_warned() -> None:
    res = conv(".subckt t d g s b\nM1 d g s b sg13_lv_nmos l=1u\n.ends\n")
    assert any("required parameter 'w'" in w for w in res.warnings)


def test_recursive_subckt_does_not_hang() -> None:
    text = ".subckt a x y\nX1 x y a\nM1 x y y y sg13_lv_nmos w=1u l=1u\n.ends\n"
    res = conv(text)
    assert any("recursive" in w for w in res.warnings)


def test_pdk_without_device_cards() -> None:
    with pytest.raises(ConvertError, match="no device cards"):
        convert_netlist(CDL, cards=[], pdk="x")


# ---------------------------------------------------------------- per-PDK card form


def test_sky130_card_form_and_per_finger_width() -> None:
    text = ".subckt t d g s b\nM1 d g s b sky130_fd_pr__nfet_01v8 w=1u l=150n m=2 nf=4\n.ends\n"
    res = conv(text, cards=SKY, pdk="sky130A")
    assert "XM1 d g s b sky130_fd_pr__nfet_01v8 w=1 l=0.15 nf=4 mult=2" in res.text
    plain = ".subckt t d g s b\nM1 d g s b sky130_fd_pr__nfet_01v8 w=1 l=0.15\n.ends\n"
    assert "w=1 l=0.15 nf=1 mult=1" in conv(plain, cards=SKY, pdk="sky130A").text


class _Wrap(NetlistDialect):
    """Primitive models `nsmall` / `psmall` stand for PDK models; w there is per finger, in um."""

    name = "wrap"

    def primitives(self, pdk: str):  # type: ignore[no-untyped-def]
        return {
            "nsmall": PrimitiveDef("sg13_lv_nmos", length_unit=1e-6, w_total=False),
            "junk": PrimitiveDef("sg13_lv_pmos", drop_params=("area",)),
        }

    def ignored_directives(self) -> tuple[str, ...]:
        return (r"\.options\b",)


def test_dialect_primitives_units_and_total_width() -> None:
    text = (
        ".options scale=1\n.subckt t d g s b\n"
        "M1 d g s b nsmall w=0.4 l=0.13 ng=3\n"
        "M2 d g s b junk w=1u l=1u area=3\n.ends\n"
    )
    res = conv(text, dialect=_Wrap())
    assert "XM1 d g s b sg13_lv_nmos w=1.2u l=0.13u ng=3 m=1" in res.text  # per finger -> total
    assert "XM2 d g s b sg13_lv_pmos w=1u l=1u ng=1 m=1" in res.text
    assert res.warnings == []  # the directive and `area` are the dialect's to drop


def test_total_width_to_per_finger_for_a_pdk_with_per_finger_w() -> None:
    class Total(NetlistDialect):
        name = "total"

        def primitives(self, pdk: str):  # type: ignore[no-untyped-def]
            return {"nt": PrimitiveDef("sky130_fd_pr__nfet_01v8", w_total=True)}

    text = ".subckt t d g s b\nM1 d g s b nt w=4u l=150n nf=4\n.ends\n"
    res = conv(text, cards=SKY, pdk="sky130A", dialect=Total())
    assert "w=1 l=0.15 nf=4 mult=1" in res.text


def test_dropped_directive_is_reported() -> None:
    res = conv(".lib x.lib tt\n" + CDL)
    assert any("directive dropped: .lib" in w for w in res.warnings)


# ---------------------------------------------------------------- standardize


def test_standardize_finds_pdk_and_reports_a_mismatch() -> None:
    assert standardize(CDL).pdk == "ihp-sg13g2"
    res = standardize(CDL, pdk="sky130A")
    assert res.pdk == "ihp-sg13g2" and "belong to ihp-sg13g2, not sky130A" in res.warnings[0]
    with pytest.raises(ConvertError, match="cannot tell the PDK"):
        standardize(".subckt a b\nM1 b b b b weird w=1\n.ends\n")
    with pytest.raises(ConvertError, match="unknown netlist dialect"):
        standardize(CDL, dialect="nope")


def test_lvs_cards_rewrite_x_calls_to_plain_cards() -> None:
    text = (
        ".subckt t d g s b\nXN d g s b sg13_lv_nmos w=1u l=0.13u ng=1 m=1\n"
        "XR1 d g sub! rsil w=1u l=1u m=1\nXR2 d g sub! rppd w=1u l=1u m=1\n"
        "XC1 d g cap_cmim w=15u l=15u m=1\nXC d g sub_cell\n+ k=1\n.ends\n"
    )
    out, n = to_lvs_cards(text, IHP)
    assert n == 4
    assert "MN d g s b sg13_lv_nmos w=1u l=0.13u ng=1 m=1" in out
    assert "RR1 d g sub! rsil w=1u l=1u m=1" in out and "RR2 d g sub! rppd" in out
    assert "CC1 d g cap_cmim w=15u l=15u m=1" in out
    assert "XC d g sub_cell\n+ k=1" in out  # a subcircuit call is untouched
    assert to_lvs_cards(text, [])[1] == 0


def test_lvs_cards_roundtrip_for_caps() -> None:
    text = "C$1 a b cap_cmim w=15u l=15u A=225p P=60u m=1\n"
    out, n = from_lvs_cards(text, IHP)
    assert n == 1 and out.startswith("XC_1 a b cap_cmim")


# ---------------------------------------------------------------- the core stays generic


def test_generic_modules_have_no_backend_names() -> None:
    for rel in (
        "src/aicdo/ir/netlist_convert.py",
        "src/aicdo/ir/expr.py",
        "src/aicdo/backends/core/standard.py",
        "src/aicdo/pdks/model.py",
    ):
        text = (ROOT / rel).read_text().lower()
        for name in ("bag", "native", "align", "magical", "aicl-copilot-studio"):
            assert name not in text.replace("package", "").replace("diagnostic", ""), (rel, name)


def test_netlist_for_canvas_writes_every_primitive_as_its_lvs_card(tmp_path: Path) -> None:
    from aicdo.backends.aicl.shared import netlist_for_canvas
    from aicdo.ops.catalogue import LvsRequest

    net = tmp_path / "ota.sp"
    net.write_text(
        ".subckt ota a b vss\nXM1 a b vss vss sg13_lv_nmos w=1u l=0.13u ng=1 m=1\n"
        "XR1 a b vss rsil w=1u l=1u m=1\nXC1 a b cap_cmim w=15u l=15u m=1\n.ends\n"
    )
    req = LvsRequest(layout_path="x.gds", netlist_path=str(net), top="ota", pdk="ihp-sg13g2")
    out = Path(netlist_for_canvas(req, "canvas", tmp_path / "run") or "").read_text()
    assert ".subckt canvas" in out.lower()
    for card in ("MM1 ", "RR1 ", "CC1 "):
        assert card in out


def test_netlist_for_canvas_applies_the_m_of_a_call(tmp_path: Path) -> None:
    """The AICL / ANALACE LVS reference is flattened with `ir.flatten.flatten`, which applies m."""
    from aicdo.backends.aicl.shared import netlist_for_canvas
    from aicdo.ops.catalogue import LvsRequest

    net = tmp_path / "ota.sp"
    net.write_text(
        ".subckt cell a b vss\nXM1 a b vss vss sg13_lv_nmos w=1u l=0.13u ng=1 m=2\n.ends\n"
        ".subckt ota a b vss\nX1 a b vss cell m=3\n.ends\n"
    )
    req = LvsRequest(layout_path="x.gds", netlist_path=str(net), top="ota", pdk="ihp-sg13g2")
    out = Path(netlist_for_canvas(req, "canvas", tmp_path / "run") or "").read_text()
    assert out.lower().count("m=6") == 1 and "m=2" not in out


# ------------------------------------------------ the multiplier m on a subcircuit call

_LEAF = "XM1 d g s b sg13_lv_nmos w=2u l=0.5u ng=2 m={m}\n"


def _top(*blocks: str, call: str) -> str:
    return "".join(blocks) + f".subckt top d g s b\n{call}\n.ends\n"


def _std_m(text: str) -> list[float]:
    """The effective m of every device of the standardized netlist, in order."""
    res = standardize(text, pdk="ihp-sg13g2", top="top")
    nl = parse_spice(res.text)
    top = nl.find_subckt("top")
    assert top is not None
    return [float(d.params.get("m", 1)) for d in top.devices]


def _flat_m(text: str) -> list[float]:
    from aicdo.ir.flatten import flatten, library

    return [float(d.params.get("m", 1)) for d in flatten(library(text), "top").devices]


NESTED = _top(
    ".subckt cell d g s b\n" + _LEAF.format(m=2) + ".ends\n",
    ".subckt mid d g s b\nXC d g s b cell m=3\n.ends\n",
    call="X1 d g s b mid m=5",
)
PASS_THROUGH = _top(
    ".subckt blk d g s b PARAMS: m=1\n" + _LEAF.format(m="m") + ".ends\n",
    call="X1 d g s b blk m=3",
)
DECLARED_UNUSED = _top(
    ".subckt blk d g s b PARAMS: m=1\n" + _LEAF.format(m=2) + ".ends\n",
    call="X1 d g s b blk m=3",
)
UNDECLARED_USED = _top(
    ".subckt blk d g s b\n" + _LEAF.format(m="m") + ".ends\n",
    call="X1 d g s b blk m=3",
)
UNDECLARED_EXPR = _top(
    ".subckt blk d g s b\n" + _LEAF.format(m="'2*m'") + ".ends\n",
    call="X1 d g s b blk m=3",
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (NESTED, [30.0]),
        (PASS_THROUGH, [3.0]),
        (DECLARED_UNUSED, [6.0]),
        (UNDECLARED_USED, [3.0]),
        (UNDECLARED_EXPR, [6.0]),
    ],
)
def test_standardize_and_flatten_agree_on_the_effective_m(text: str, expected: list[float]) -> None:
    assert _std_m(text) == expected
    assert _flat_m(text) == expected


def test_multiplier_applied_outside_is_not_counted_again_in_nested_blocks() -> None:
    # outer does not use m (multiplied in: 2); the nested block reads m=m with no m on its call:
    # the inherited scope must not hand it the already applied 2 a second time
    text = _top(
        ".subckt inner d g s b\n" + _LEAF.format(m="m") + ".ends\n",
        ".subckt outer d g s b\nXI d g s b inner\n.ends\n",
        call="X1 d g s b outer m=2",
    )
    assert _std_m(text) == [2.0]


def test_inherited_parameters_still_reach_nested_blocks() -> None:
    text = _top(
        ".subckt inner d g s b\nXM1 d g s b sg13_lv_nmos w=wf l=0.5u ng=2 m=1\n.ends\n",
        ".subckt outer d g s b PARAMS: wf=1u\nXI d g s b inner\n.ends\n",
        call="X1 d g s b outer m=4 wf=3u",
    )
    res = standardize(text, pdk="ihp-sg13g2", top="top")
    (d,) = parse_spice(res.text).find_subckt("top").devices  # type: ignore[union-attr]
    assert d.params["m"] == 4 and d.params["w"] == pytest.approx(3e-6)


def test_a_call_without_m_keeps_the_leaf_m() -> None:
    text = _top(".subckt blk d g s b\n" + _LEAF.format(m=2) + ".ends\n", call="X1 d g s b blk")
    assert _std_m(text) == [2.0]


@pytest.mark.parametrize("m", ["0", "1.5", "-2", "foo"])
def test_bad_call_multiplier_is_a_convert_error_naming_the_instance(m: str) -> None:
    text = _top(
        ".subckt blk d g s b\n" + _LEAF.format(m=1) + ".ends\n", call=f"XA d g s b blk m={m}"
    )
    with pytest.raises(ConvertError, match=r"XA.*m=.*blk"):
        standardize(text, pdk="ihp-sg13g2", top="top")


def test_m_used_by_only_some_lines_with_m_above_one_is_an_error() -> None:
    blk = (
        ".subckt blk d g s b\n"
        + _LEAF.format(m="m")
        + "XM2 d g s b sg13_lv_nmos w=2u l=0.5u ng=2 m=1\n.ends\n"
    )
    with pytest.raises(ConvertError, match=r"XA.*some devices"):
        standardize(_top(blk, call="XA d g s b blk m=2"), pdk="ihp-sg13g2", top="top")
    # m=1 is harmless
    assert _std_m(_top(blk, call="XA d g s b blk m=1")) == [1.0, 1.0]


def test_apply_call_multipliers_folds_the_card_multiplier_into_m() -> None:
    """sky130 devices spell the multiplier `mult` (`mf` for a MIM cap); KLayout's reader only
    applies `m`, so a flattened reference carries the product in `m`, once."""
    from aicdo.ir.netlist_convert import apply_call_multipliers
    from aicdo.pdks.model import load_pdk

    cards = load_pdk("sky130A").device_cards
    text = (
        ".subckt cell d g s b\nXM1 d g s b sky130_fd_pr__nfet_01v8 w=1u l=150n nf=1 mult=2\n"
        "XM2 d g s b sky130_fd_pr__nfet_01v8 w=1u l=150n nf=1\n.ends\n"
        ".subckt top d g s b\nX1 d g s b cell m=3\n.ends\n"
    )
    out, calls = apply_call_multipliers(text, "top", cards)
    assert [(c.path, c.m) for c in calls] == [("X1", 3)]
    lines = [ln.lower() for ln in out.splitlines() if "sky130_fd_pr" in ln]
    assert "m=6" in lines[0] and "mult" not in lines[0]
    assert "m=3" in lines[1] and "mult" not in lines[1]


def test_apply_call_multipliers_keeps_the_outside_text_and_is_a_noop_without_m() -> None:
    from aicdo.ir.netlist_convert import apply_call_multipliers
    from aicdo.pdks.model import load_pdk

    cards = load_pdk("ihp-sg13g2").device_cards
    plain = ".subckt c d g s b\nXM1 d g s b sg13_lv_nmos w=2u l=0.5u ng=2 m=1\n.ends\n"
    top = ".subckt top d g s b\nX1 d g s b c m=2\n.ends\n"
    same = apply_call_multipliers(plain + top.replace("m=2", "m=1"), "top", cards)
    assert same == (plain + top.replace("m=2", "m=1"), [])
    out, calls = apply_call_multipliers(
        "* title\n.include models.lib\n.param k=2\n+ j=3\n" + plain + top + ".end\n", "top", cards
    )
    assert len(calls) == 1
    assert out.splitlines()[:4] == ["* title", ".include models.lib", ".param k=2", "+ j=3"]
    assert out.rstrip().endswith(".end") and ".subckt c " not in out


# ------------------------------- the multiplier `mult` of a sky130 device, LVS reference forms

_SKY_DEV = "XM1 d g s b sky130_fd_pr__nfet_01v8 w=4 l=0.5 nf=2 mult={mult}\n"


def test_to_lvs_cards_writes_the_card_multiplier_as_m() -> None:
    """KLayout's reader applies only `m`: a sky130 `mult` above 1 is folded into it, once."""
    out, n = to_lvs_cards(_SKY_DEV.format(mult=2), SKY)
    assert n == 1 and out == "MM1 d g s b sky130_fd_pr__nfet_01v8 w=4u l=0.5u nf=2 m=2\n"
    out, _ = to_lvs_cards("XM1 d g s b sky130_fd_pr__nfet_01v8 w=4 l=0.5 mult=2 m=3\n", SKY)
    assert out.split().count("m=6") == 1 and "mult" not in out  # both spellings multiply once
    out, _ = to_lvs_cards(_SKY_DEV.format(mult=1), SKY)  # mult=1: nothing to fold
    assert out == "MM1 d g s b sky130_fd_pr__nfet_01v8 w=4u l=0.5u nf=2 mult=1\n"
    out, n = to_lvs_cards("MM1 d g s b sky130_fd_pr__nfet_01v8 w=4 l=0.5 mult=2\n", SKY)
    assert n == 1 and out.endswith(" m=2\n")  # a plain M card with mult reads the same
    out, _ = to_lvs_cards("XM1 d g s b sg13_lv_nmos w=4u l=0.5u ng=2 m=3\n", IHP)
    assert out.endswith("m=3\n")  # IHP's multiplier is m already


def test_multiplier_is_counted_once_with_and_without_call_multipliers() -> None:
    from aicdo.ir.netlist_convert import apply_call_multipliers

    leaf = ".subckt cell d g s b\n" + _SKY_DEV.format(mult=2) + ".ends\n"
    plain = leaf + ".subckt top d g s b\nX1 d g s b cell\n.ends\n"
    out, calls = apply_call_multipliers(plain, "top", SKY)
    assert not calls  # no call m above 1: the device step folds it
    assert to_lvs_cards(plain, SKY)[0].count("m=2") == 1
    called = leaf + ".subckt top d g s b\nX1 d g s b cell m=3\n.ends\n"
    flat, calls = apply_call_multipliers(called, "top", SKY)
    assert len(calls) == 1 and "mult" not in flat and flat.count("m=6") == 1
    final = to_lvs_cards(flat, SKY)[0]
    assert final.count("m=6") == 1 and "m=12" not in final  # 2 * 3, once


def test_to_pdk_form_units_calls_and_multiplier() -> None:
    native = (
        ".subckt t d g s b\nM1 d g s b sky130_fd_pr__nfet_01v8 w=2.5u l=500n nf=2 mult=2\n"
        "XM2 d g s b sky130_fd_pr__nfet_01v8 w=2.5 l=0.5 nf=2 mult=1\n.ends\n"
    )
    out, n = to_pdk_form(native, SKY)
    assert n == 1  # the second line is in the PDK's form already
    assert "XM1 d g s b sky130_fd_pr__nfet_01v8 w=2.5 l=0.5 nf=2 m=2\n" in out
    assert to_pdk_form("M1 d g s b sky130_fd_pr__nfet_01v8 w=2.5e-06 l=5e-07\n", SKY)[0] == (
        "XM1 d g s b sky130_fd_pr__nfet_01v8 w=2.5 l=0.5\n"
    )
    assert "XM2 d g s b sky130_fd_pr__nfet_01v8 w=2.5 l=0.5 nf=2 mult=1\n" in out
    ihp, n = to_pdk_form("M1 d g s b sg13_lv_nmos w=4u l=500n ng=2 m=1\n", IHP)
    # SI lengths read alike in any spelling: left as written
    assert n == 1 and ihp == "XM1 d g s b sg13_lv_nmos w=4u l=500n ng=2 m=1\n"


def test_to_pdk_form_leaves_a_reference_in_the_pdk_form_alone() -> None:
    for text, cards in (
        (SKY_OTA := (ROOT / "tests/fixtures/sky130/ota5t.spice").read_text(), SKY),
        ((ROOT / "tests/fixtures/xschem/ota5t.spice").read_text(), IHP),
    ):
        out, n = to_pdk_form(text, cards)
        assert n == 0 and out == text
    assert SKY_OTA  # both fixtures read
    inv = "XN0 Y A VSS VSS sg13_lv_nmos w=740.00n l=130.00n ng=1 ad=2.5e-13 m=1\n"
    assert to_pdk_form(inv, IHP) == (inv, 0)  # a stdcell library spelling is left alone
    other, n = to_pdk_form(".subckt t a\nR1 a b 10k\nC1 a b 1p\n.ends\n", SKY)
    assert n == 0 and "R1 a b 10k" in other  # not a device of the PDK


def test_to_pdk_form_keeps_two_terminal_resistor_cards() -> None:
    text = "R1 a b rppd w=1u l=5u m=1\n"
    assert to_pdk_form(text, IHP)[1] == 0  # an R card has no bulk: not renamed to the X form


def test_to_lvs_cards_spells_plain_micrometres_in_si() -> None:
    """KLayout reads a bare `4` as 4 m: a sky130 reference in the PDK's plain form needs `4u`."""
    out, _ = to_lvs_cards("XM1 d g s b sky130_fd_pr__nfet_01v8 w=4 l=0.5 nf=2 mult=1\n", SKY)
    assert out == "MM1 d g s b sky130_fd_pr__nfet_01v8 w=4u l=0.5u nf=2 mult=1\n"
    out, _ = to_lvs_cards("XM1 d g s b sky130_fd_pr__nfet_01v8 w=4u l=500n nf=2\n", SKY)
    assert "w=4u l=500n" in out  # SI is kept
