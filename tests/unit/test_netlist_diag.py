from __future__ import annotations

import pytest

from aicdo.ir import (
    Device,
    Netlist,
    check_spice,
    device_table,
    patch_device,
)
from aicdo.ir.netlist import Diagnostic, parse_spice

TEXT = """* five-transistor ota
.subckt ota inp inn out vdd vss
M1 out inp tail vss sg13_lv_nmos w=2u l=130n ; input pair
+ ng=2 $ fingers
* a comment line
M2 out2 inn tail vss sg13_lv_nmos w=2u l=130n
R1 out vss 1k
C1 out vss 10f
.ends ota
"""


def messages(diags: list[Diagnostic]) -> list[str]:
    return [f"{d.line}:{d.severity}:{d.message}" for d in diags]


def test_clean_netlist_has_no_diagnostics_and_lines() -> None:
    diags: list[Diagnostic] = []
    nl = parse_spice(TEXT, diags)
    assert diags == []
    m1 = nl.subckts[0].devices[0]
    assert (m1.line, m1.end_line) == (3, 4)
    assert m1.params["ng"] == 2.0
    # line numbers do not leak into equality or dumps
    assert m1 == Device(name="M1", model=m1.model, terminals=m1.terminals, params=m1.params)
    assert "line" not in m1.model_dump()
    assert parse_spice(TEXT) == nl


def test_existing_callers_unchanged() -> None:
    assert Netlist.from_spice(TEXT).subckts[0].name == "ota"


def test_diagnostics() -> None:
    text = (
        ".subckt a x\nM1 a b\nR3 a\nR1 a b\nR1 b c\nZ9 a b\n? hi\nQ1 a b c m\n"
        ".ends\n.ends\n.subckt b\n"
    )
    out = messages(check_spice(text))
    assert any(m.startswith("2:error:M1: needs 4 nodes") for m in out)
    assert any(m.startswith("3:error:R3: needs 2 nodes") for m in out)
    assert any("duplicate device name 'R1'" in m for m in out)
    assert any(m.startswith("7:error:unrecognized line") for m in out)
    assert any(m.startswith("10:error:.ends without") for m in out)
    assert any(m.startswith("11:error:.subckt b is never closed") for m in out)
    assert not any(m.startswith("8:") for m in out)


def test_unknown_device_letter_is_warning() -> None:
    diags = check_spice("Jxx a b\n")
    assert [(d.severity, d.line) for d in diags] == []  # J is known
    diags = check_spice("1x a b\nLx\n")
    assert diags and diags[0].severity == "error"
    d2 = check_spice("Mq\n")
    assert d2[0].message.startswith("Mq:")


def test_device_table() -> None:
    rows = device_table(parse_spice(TEXT))
    assert [r.name for r in rows] == ["M1", "M2", "R1", "C1"]
    assert rows[0].scope == "ota" and rows[0].line == 3 and rows[0].kind == "M"
    assert rows[2].params["value"] == pytest.approx(1000)


def test_patch_keeps_comments_and_order() -> None:
    out = patch_device(TEXT, "M1", {"params": {"w": 4e-6, "ng": 4.0}, "model": "sg13_lv_pmos"})
    lines = out.split("\n")
    assert lines[2] == "M1 out inp tail vss sg13_lv_pmos w=4u l=130n ; input pair"
    assert lines[3] == "+ ng=4 $ fingers"
    assert lines[4] == "* a comment line"
    assert out.endswith(".ends ota\n")
    nl = parse_spice(out)
    assert nl.subckts[0].devices[0].params["w"] == pytest.approx(4e-6)


def test_patch_add_remove_value_terminals() -> None:
    out = patch_device(TEXT, "M2", {"params": {"nf": 3, "l": None}})
    assert "M2 out2 inn tail vss sg13_lv_nmos w=2u nf=3" in out
    out = patch_device(TEXT, "r1", {"params": {"value": 2200.0}, "terminals": ["a", "b"]})
    assert "R1 a b 2.2k" in out
    out = patch_device(TEXT, "C1", {"name": "C9"})
    assert "C9 out vss 10f" in out
    assert out.count("\n") == TEXT.count("\n")


def test_patch_errors() -> None:
    with pytest.raises(KeyError):
        patch_device(TEXT, "nope", {})
    with pytest.raises(ValueError, match="terminals"):
        patch_device(TEXT, "R1", {"terminals": ["a"]})
    with pytest.raises(ValueError, match="letter"):
        patch_device(TEXT, "R1", {"name": "C7"})


def test_patch_scope() -> None:
    text = ".subckt a x\nR1 x 0 1k\n.ends\n.subckt b y\nR1 y 0 2k\n.ends\n"
    out = patch_device(text, "R1", {"params": {"value": 5000.0}}, scope="b")
    assert "R1 x 0 1k" in out and "R1 y 0 5k" in out


def test_cdl_slash_and_params_header() -> None:
    from aicdo.ir.netlist import parse_spice

    text = (
        ".SUBCKT nmos4_standard B D G S PARAMS: l=130n w=400n nf=1\n"
        "MM0 D G S B sg13_lv_nmos l=l w='w*nf' ng=nf m=1\n.ENDS\n"
        ".SUBCKT inverter in out VDD VSS\n*.PININFO in:I out:O VDD:B VSS:B\n"
        "XN VSS out in VSS / nmos4_standard l=130n nf=3\n"
        "XP VDD out in VDD /pmos4_standard\n.ENDS\n"
    )
    nl = parse_spice(text)
    prim = nl.find_subckt("nmos4_standard")
    assert prim is not None and prim.ports == ["B", "D", "G", "S"]
    assert prim.params.get("nf") == 1
    inv = nl.find_subckt("inverter")
    assert inv is not None
    got = [(d.terminals, d.model, d.params.get("nf")) for d in inv.devices]
    assert got == [
        (["VSS", "out", "in", "VSS"], "nmos4_standard", 3),
        (["VDD", "out", "in", "VDD"], "pmos4_standard", None),
    ]
