from __future__ import annotations

import pytest

from aicdo.ir import Box, CellSpec, Geometry, Layer, Netlist, Transform, format_value, parse_value

SPICE = """* comment
.subckt inv in out vdd vss w=2u
M1 out in vdd vdd sg13_lv_pmos w=2u l=130n
+ ng=1
M2 out in vss vss sg13_lv_nmos w=1u l=130n
R1 in x 1k
C1 out vss 10f
XL a b leaf m=2
.ends inv
.subckt leaf a b
R1 a b rmod 2.5k
.ends
"""


def test_parse_values() -> None:
    assert parse_value("2u") == pytest.approx(2e-6)
    assert parse_value("180n") == pytest.approx(180e-9)
    assert parse_value("1meg") == pytest.approx(1e6)
    assert parse_value("{w}") == "{w}"


def test_format_value() -> None:
    assert format_value(2e-6) == "2u"
    assert format_value(1e6) == "1meg"
    assert format_value(0.0) == "0"


def test_parse_structure() -> None:
    nl = Netlist.from_spice(SPICE)
    assert [s.name for s in nl.subckts] == ["inv", "leaf"]
    inv = nl.subckts[0]
    assert inv.ports == ["in", "out", "vdd", "vss"]
    assert inv.params == {"w": pytest.approx(2e-6)}
    m1 = inv.devices[0]
    assert m1.model == "sg13_lv_pmos" and m1.terminals == ["out", "in", "vdd", "vdd"]
    assert m1.params["ng"] == 1.0  # continuation line joined
    assert m1.params["l"] == pytest.approx(130e-9)
    assert inv.devices[2].params["value"] == pytest.approx(1000)
    assert inv.devices[4].model == "leaf" and inv.devices[4].terminals == ["a", "b"]
    assert nl.subckts[1].devices[0].model == "rmod"
    assert nl.find_subckt("LEAF") is nl.subckts[1]


def test_round_trip() -> None:
    nl = Netlist.from_spice(SPICE)
    text = nl.to_spice()
    assert Netlist.from_spice(text) == nl
    assert ".subckt inv in out vdd vss w=2u" in text
    assert "M1 out in vdd vdd sg13_lv_pmos" in text


def test_nested_subckt() -> None:
    nl = Netlist.from_spice(".subckt a x\n.subckt b y\nR1 y 0 1k\n.ends b\n.ends a\n")
    assert nl.subckts[0].subckts[0].name == "b"
    assert Netlist.from_spice(nl.to_spice()) == nl


def test_named_netlist_writes_one_subckt() -> None:
    nl = Netlist.from_spice(SPICE).subckts[1]
    assert nl.to_spice().startswith(".subckt leaf a b")


def test_geometry_and_cellspec() -> None:
    t = Transform(dx=10, dy=5, rotation=90)
    assert t.apply(1, 0) == (10, 6)
    g = Geometry(cell="c", shapes=[Box(layer=Layer(layer=1), x1=0, y1=0, x2=5, y2=5)])
    assert Geometry.model_validate(g.model_dump()) == g
    spec = CellSpec(name="ota", pdk="ihp-sg13g2", netlist_path="ota.spice")
    assert spec.constraints.matching_groups == []


def test_matching_group_style_path_and_checks() -> None:
    from aicdo.ir.cellspec import (
        Constraints,
        MatchingGroup,
        PlacementStyle,
        matching_group_errors,
        matching_group_notes,
    )

    assert PlacementStyle.LINEAR.value == "linear"
    assert MatchingGroup(devices=["a", "b"]).path == ""
    g = MatchingGroup(devices=["a", "b"], style=PlacementStyle.LINEAR, path="x/y")
    assert MatchingGroup.model_validate(g.model_dump(mode="json")) == g
    assert matching_group_errors([g, MatchingGroup(devices=["a", "b"], path="/x/y")]) == [
        "matching group #2: device a in x/y is already in group #1",
        "matching group #2: device b in x/y is already in group #1",
    ]
    # the same devices under another path are different devices
    assert matching_group_errors([g, MatchingGroup(devices=["a", "b"], path="z")]) == []
    assert matching_group_errors([MatchingGroup(name="one", devices=["a", "a"])]) == [
        "matching group one: needs at least 2 devices"
    ]
    cons = Constraints(matching_groups=[g])
    notes = matching_group_notes(cons, styles={PlacementStyle.NONE}, path=False)
    assert len(notes) == 2 and all(n.startswith("warning:") for n in notes)
    assert matching_group_notes(cons, styles=set(PlacementStyle), path=True) == []
