"""The multiplier `m` on a subcircuit call: flatten, native specs and LVS netlist, abstracts."""

from __future__ import annotations

from pathlib import Path

import pytest

from aicdo.backends.native import abstracts as ab
from aicdo.backends.native import devices as dev
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.flatten import FlattenError, flatten, forwards_m, library, multiplied_calls
from aicdo.ir.netlist import Netlist, parse_spice
from tests.unit.test_native_abstracts import INV_SP, inv, load  # noqa: F401


def flat(text: str, top: str = "top", **kw: object) -> Netlist:
    return flatten(library(text), top, **kw)  # type: ignore[arg-type]


CELL = ".subckt cell d g s b\nXM1 d g s b sg13_lv_nmos w=2u l=0.5u ng=2 m=1\n.ends\n"


def test_call_multiplier_goes_into_the_leaf_and_names_stay() -> None:
    nl = flat(CELL + ".subckt top d g s b\nX1 d g s b cell m=3\n.ends\n")
    (d,) = nl.devices
    assert d.name == "XX1.M1"[:0] + "XX1.M1"[1:] or d.name.endswith("X1.M1")
    assert d.params["m"] == 3 and list(d.params) == ["w", "l", "ng", "m"]


def test_names_are_the_same_with_and_without_m() -> None:
    a = flat(CELL + ".subckt top d g s b\nX1 d g s b cell m=3\n.ends\n", path_names=True)
    b = flat(CELL + ".subckt top d g s b\nX1 d g s b cell\n.ends\n", path_names=True)
    assert [d.name for d in a.devices] == [d.name for d in b.devices] == ["X1.XM1"]


def test_nested_multipliers_multiply() -> None:
    text = (
        CELL.replace("m=1", "m=2")
        + ".subckt mid d g s b\nXC d g s b cell m=3\n.ends\n"
        + ".subckt top d g s b\nXB d g s b mid m=2\n.ends\n"
    )
    assert flat(text).devices[0].params["m"] == 12


def test_no_m_is_added_without_a_multiplier() -> None:
    text = (
        CELL.replace(" m=1", "")
        + ".subckt top d g s b\nX1 d g s b cell\nX2 d g s b cell m=1\n.ends\n"
    )
    assert all("m" not in d.params for d in flat(text).devices)


def test_uppercase_m_is_one_key() -> None:
    text = CELL.replace("m=1", "M=2") + ".subckt top d g s b\nX1 d g s b cell M=3\n.ends\n"
    (d,) = flat(text).devices
    assert d.params["M"] == 6 and "m" not in d.params


def test_pass_through_m_is_not_counted_twice() -> None:
    text = (
        ".subckt cell d g s b m=1\nXM1 d g s b sg13_lv_nmos w=2u l=0.5u m=m\n.ends\n"
        ".subckt cell2 d g s b m=1\nXN d g s b cell m={m}\n"
        "XM2 d g s b sg13_lv_nmos m='2*m'\n.ends\n"
        ".subckt top d g s b\nX1 d g s b cell m=3\nX2 d g s b cell2 m=2\n.ends\n"
    )
    got = {d.name: d.params["m"] for d in flat(text).devices}
    assert sorted(got.values()) == [2, 3, 4]


def test_outer_multiplier_still_applies_to_a_pass_through_block() -> None:
    text = (
        ".subckt cell d g s b m=1\nXM1 d g s b sg13_lv_nmos w=2u l=0.5u m=m\n.ends\n"
        ".subckt top d g s b\nXA d g s b mid m=2\n.ends\n"
        ".subckt mid d g s b\nX1 d g s b cell m=3\n.ends\n"
    )
    assert flat(text).devices[0].params["m"] == 6


def test_declared_but_unused_m_still_multiplies() -> None:
    text = (
        ".subckt cell d g s b m=1\nXM1 d g s b sg13_lv_nmos w=2u l=0.5u\n.ends\n"
        ".subckt top d g s b\nX1 d g s b cell m=3\n.ends\n"
    )
    assert flat(text).devices[0].params["m"] == 3


@pytest.mark.parametrize("m", ["0", "2.5", "-1", "foo"])
def test_bad_call_multiplier_is_an_error_naming_the_instance(m: str) -> None:
    text = CELL + f".subckt top d g s b\nX1 d g s b cell m={m}\n.ends\n"
    with pytest.raises(FlattenError, match="X1.*positive integer"):
        flat(text)


def test_unresolvable_leaf_m_is_an_error() -> None:
    text = CELL.replace("m=1", "m=k") + ".subckt top d g s b\nX1 d g s b cell m=2\n.ends\n"
    with pytest.raises(FlattenError, match=r"X1\.XM1"):
        flat(text)
    # without a multiplier in effect the expression is left alone
    assert flat(text.replace("m=2", "")).devices[0].params["m"] == "k"


def test_mixed_use_of_m_with_m_above_one_is_an_error() -> None:
    cell = (
        ".subckt cell d g s b m=1\nXM1 d g s b sg13_lv_nmos w=2u l=1u m=m\n"
        "XM2 d g s b sg13_lv_nmos w=2u l=1u\n.ends\n"
    )
    with pytest.raises(FlattenError, match="X1.*some devices"):
        flat(cell + ".subckt top d g s b\nX1 d g s b cell m=2\n.ends\n")
    assert len(flat(cell + ".subckt top d g s b\nX1 d g s b cell\n.ends\n").devices) == 2


# ------------------------------------------------------------------ native

RES = ".subckt cell a b\nXR1 a b vss rppd w=1u l=5u m=1\n.ends\n"
CAP = ".subckt cell a b\nXC1 a b cap_cmim w=15u l=15u m=1\n.ends\n"
MOS = CELL
SKY = ".subckt cell d g s b\nXM1 d g s b sky130_fd_pr__nfet_01v8 w=2 l=1 nf=2 mult=2 m=1\n.ends\n"


def native_flat(text: str, ports: str, pdk: str) -> Netlist:
    top = f".subckt top {ports}\nX1 {ports} cell m=3\n.ends\n"
    circuit = parse_spice(text + top).subckts[-1]
    flat_nl, _ = ab.expand_subckts(circuit, text + top, frozenset(dev.device_lib(pdk).models()))
    return flat_nl


def test_native_mos_is_drawn_once_with_the_total_fingers_ihp() -> None:
    nl = native_flat(MOS, "d g s b", "ihp-sg13g2")
    circuit, expanded = dev.expand_multipliers(nl, "ihp-sg13g2")
    assert not expanded
    (spec,) = dev.specs_from_netlist(circuit, "ihp-sg13g2")
    assert spec.params["ng"] == 6 and spec.params["m"] == 3
    assert "m=3" in dev.lvs_spice(circuit, "ihp-sg13g2")


def test_native_mos_sky130_m_and_mult_multiply() -> None:
    nl = native_flat(SKY, "d g s b", "sky130A")
    (spec,) = dev.specs_from_netlist(nl, "sky130A")
    assert spec.params["ng"] == 12  # nf 2 * mult 2 * m 3
    card = dev.lvs_spice(nl, "sky130A")
    assert "w=12u" in card and "mult" not in card and "m=" not in card


@pytest.mark.parametrize("text", [RES, CAP], ids=["res", "cap"])
def test_native_passives_become_m_copies_once(text: str) -> None:
    nl = native_flat(text, "a b", "ihp-sg13g2")
    circuit, expanded = dev.expand_multipliers(nl, "ihp-sg13g2")
    assert len(expanded) == 1 and len(circuit.devices) == 3
    assert all("m" not in d.params for d in circuit.devices)
    assert len(dev.specs_from_netlist(circuit, "ihp-sg13g2")) == 3
    assert dev.lvs_spice(circuit, "ihp-sg13g2").count("_m") >= 3


# ---------------------------------------------------------------- abstracts


def test_abstract_with_m_above_one_is_an_error(inv: AbstractBlock, tmp_path: Path) -> None:  # noqa: F811
    a = load(inv, tmp_path)
    ok = parse_spice(".subckt t a b c d\nXa a b c d inv\nXb a b c d inv m=1\n.ends\n")
    ab.check_abstract_multipliers(ok.subckts[0].devices, {"inv": a})
    bad = parse_spice(".subckt t a b c d\nXa a b c d inv m=3\n.ends\n").subckts[0]
    with pytest.raises(ab.AbstractError, match=r"Xa: m=3.*'inv'.*one call per copy"):
        ab.check_abstract_multipliers(bad.devices, {"inv": a})


def test_nested_abstract_inherits_the_multiplier(inv: AbstractBlock, tmp_path: Path) -> None:  # noqa: F811
    a = load(inv, tmp_path)
    text = (
        INV_SP
        + ".subckt grp a b c d\nXi a b c d inv\n.ends\n"
        + ".subckt t a b c d\nXg a b c d grp m=2\n.ends\n"
    )
    circuit = parse_spice(text).subckts[-1]
    nl, _ = ab.expand_subckts(circuit, text, frozenset({"inv"}))
    with pytest.raises(ab.AbstractError, match="m=2"):
        ab.check_abstract_multipliers(nl.devices, {"inv": a})


# ---------------------------------------------------------------- multiplied_calls


def calls(text: str, top: str = "top", **kw: object):  # type: ignore[no-untyped-def]
    return multiplied_calls(library(text), top, **kw)  # type: ignore[arg-type]


def test_multiplied_calls_lists_only_m_above_one() -> None:
    text = CELL + (
        ".subckt top d g s b\nX1 d g s b cell m=3\nX2 d g s b cell m=1\nX3 d g s b cell\n.ends\n"
    )
    (c,) = calls(text)
    assert (c.path, c.instance, c.block, c.m, c.defined, c.forwarded) == (
        "X1", "X1", "cell", 3, True, False,
    )  # fmt: skip


def test_multiplied_calls_follow_nesting_and_paths() -> None:
    text = (
        CELL
        + ".subckt mid d g s b\nXC d g s b cell m=2\n.ends\n"
        + ".subckt top d g s b\nXB d g s b mid m=4\nXD d g s b mid\n.ends\n"
    )
    assert [(c.path, c.block, c.m) for c in calls(text)] == [
        ("XB", "mid", 4), ("XB.XC", "cell", 2), ("XD.XC", "cell", 2),
    ]  # fmt: skip


def test_multiplied_calls_see_a_pass_through_m() -> None:
    text = (
        ".subckt cell d g s b m=1\nXM1 d g s b sg13_lv_nmos w=2u m=m\n.ends\n"
        ".subckt mid d g s b m=1\nXC d g s b cell m=m\n.ends\n"
        ".subckt top d g s b\nXB d g s b mid m=3\nXE d g s b mid\n.ends\n"
    )
    got = calls(text, is_device=lambda model: model.startswith("sg13"))
    assert [(c.path, c.m, c.forwarded) for c in got] == [("XB", 3, True), ("XB.XC", 3, True)]


def test_forwards_m_needs_the_declaration_and_a_bare_m_on_every_line() -> None:
    def block(head: str, *lines: str) -> Netlist:
        return library(f".subckt b a {head}\n" + "\n".join(lines) + "\n.ends\n")["b"]

    assert forwards_m(block("m=1", "XM1 a a a a mod m=m"))
    assert not forwards_m(block("", "XM1 a a a a mod m=m"))
    assert not forwards_m(block("m=1", "XM1 a a a a mod m=1"))
    assert not forwards_m(block("m=1", "XM1 a a a a mod m='2*m'"))
    assert not forwards_m(block("m=1", "XM1 a a a a mod m=m", "XM2 a a a a mod w=1u"))


def test_undefined_block_is_reported_but_a_device_is_not() -> None:
    text = ".subckt top a b\nXA a b blk m=2\nXM a b nmos_dev m=5\n.ends\n"
    got = calls(text, is_device=lambda model: model == "nmos_dev")
    assert [(c.path, c.block, c.m, c.defined) for c in got] == [("XA", "blk", 2, False)]
    assert [c.block for c in calls(text)] == ["blk", "nmos_dev"]  # no device predicate


def test_multiplied_calls_errors() -> None:
    with pytest.raises(FlattenError, match="not found"):
        calls(CELL, "nope")
    bad = CELL + ".subckt top d g s b\nX1 d g s b cell m=1.5\n.ends\n"
    with pytest.raises(FlattenError, match="X1.*not a positive integer"):
        calls(bad)
    # a device named like its wrapper subcircuit is not a recursion here
    assert calls(".subckt a x\nX1 x a m=2\n.ends\n", "a") == []
