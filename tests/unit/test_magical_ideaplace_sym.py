"""IdeaPlace host symmetry files: .sym lines and MAGICAL's symNet rule (S3DET.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

import aicdo.backends.magical as mg
from aicdo.ir.cellspec import Constraints


def _host() -> ModuleType:
    path = Path(mg.__file__).parent / "plugin_host.py"
    spec = importlib.util.spec_from_file_location("ph_sym_under_test", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _net(name: str, kind: str, *insts: str) -> dict[str, Any]:
    return {"name": name, "kind": kind, "pins": [{"instance": i, "pin": "P"} for i in insts]}


def test_sym_lines_pairs_and_self_only() -> None:
    ph = _host()
    assert ph.magical_sym_lines([("M1", "M2")], ["M5"]) == ["M1 M2", "M5"]
    assert ph.magical_sym_lines([], []) == []


def test_sym_nets_rule() -> None:
    ph = _host()
    problem = {
        "nets": [
            _net("VDD", "power", "M1", "M2"),
            _net("VSS", "ground", "M1", "M2"),
            _net("D1", "signal", "M1"),
            _net("D2", "signal", "M2"),
            _net("TAIL", "signal", "M1", "M2", "M5"),  # unequal count with others: no partner
            _net("G1", "signal", "M1"),  # D1 is taken: nothing left to pair with
            _net("OPEN", "signal"),  # empty: never paired
        ]
    }
    got = ph.magical_sym_nets(problem, [("M1", "M2")])
    assert got == [("D1", "D2")]  # first match, each net once, no self nets


def test_sym_nets_bidirectional_and_self_symmetric() -> None:
    ph = _host()
    problem = {
        "constraints": {"self_symmetric": ["M5"]},
        "nets": [
            _net("B", "signal", "M2", "M5"),
            _net("A", "signal", "M1", "M5"),
            _net("C", "signal", "M5"),
        ],
    }
    # A has M1 (partner M2) and M5 (its own partner): both on B -> pair (B, A) in net order
    assert ph.magical_sym_nets(problem, [("M1", "M2")]) == [("B", "A")]
    other = {"nets": [_net("X", "signal", "M1"), _net("Y", "signal", "M3")]}
    assert ph.magical_sym_nets(other, [("M1", "M2")]) == []


def test_constraints_self_symmetric_round_trip() -> None:
    assert Constraints().self_symmetric == []
    c = Constraints(self_symmetric=["M5", "M6"])
    assert not c.is_empty()
    assert Constraints.model_validate(c.model_dump()).self_symmetric == ["M5", "M6"]
    assert ph_self(c.model_dump()) == ["M5", "M6"]


def ph_self(problem: dict[str, Any]) -> list[str]:
    return list(_host().self_symmetric({"constraints": problem}))


@pytest.mark.parametrize("empty", [None, {}])
def test_self_symmetric_missing(empty: Any) -> None:
    assert _host().self_symmetric({"constraints": empty}) == []


# ---------------------------------------------- several symmetry roots (symmetry_groups)

GROUPS = {
    "constraints": {
        "symmetry_groups": [
            {"pairs": [{"a": "A", "b": "B"}], "self_symmetric": ["S"]},
            {"pairs": [{"a": "C", "b": "D"}, {"a": "E", "b": "F"}], "self_symmetric": []},
        ]
    }
}


def test_groups_flat_views_are_the_union() -> None:
    ph = _host()
    assert (
        ph.symmetry_groups({}) is None
        and ph.symmetry_groups({"constraints": {"symmetry_pairs": []}}) is None
    )
    assert ph.symmetric_pairs(GROUPS) == [("A", "B"), ("C", "D"), ("E", "F")]
    assert ph.self_symmetric(GROUPS) == ["S"]


def test_sym_text_groups_are_blank_line_separated() -> None:
    ph = _host()
    text = ph.magical_sym_text(ph.symmetry_groups(GROUPS))
    assert text == "A B\nS\n\nC D\nE F\n"
    assert (
        ph.magical_sym_text([([], []), ([("A", "B")], [])]) == "A B\n"
    )  # an empty group is left out
    # the .symnet stays blank-line free: ParserSymNet asserts on an empty line
    nets = [
        _net("n1", "signal", "A"),
        _net("n2", "signal", "B"),
        _net("m1", "signal", "C"),
        _net("m2", "signal", "D"),
    ]
    pairs = ph.symmetric_pairs(GROUPS)
    got = ph.magical_sym_nets({**GROUPS, "nets": nets}, pairs)
    assert got == [("n1", "n2"), ("m1", "m2")]
    assert "".join(f"{a} {b}\n" for a, b in got).count("\n\n") == 0


def _cen(**x: tuple[int, int]) -> dict[str, tuple[int, int]]:
    return dict(x)  # name -> (2 x centre x, 2 x centre y) in nm


def test_select_most_pairs_first_on_tie() -> None:
    ph = _host()
    c = _cen(
        A=(0, 10),
        B=(200, 10),
        C=(1000, 4),
        D=(1400, 4),
        E=(1100, 8),
        F=(1300, 8),
        S=(100, 2),
        T=(900, 0),
    )
    sel = ph.select_published_symmetry([([("A", "B")], ["S"]), ([("C", "D"), ("E", "F")], [])], c)
    assert sel["chosen"] == 1 and sel["axis_nm"] == 600.0  # (1000 + 1400) / 4
    assert (
        sel["pairs"] == [("C", "D"), ("E", "F")]
        and sel["dropped_pairs"] == []
        and sel["selfs"] == []
    )
    assert sel["others"] == [{"group": 0, "pairs": [["A", "B"]], "self": ["S"]}]
    tie = ph.select_published_symmetry([([("A", "B")], []), ([("C", "D")], [])], c)
    assert tie["chosen"] == 0  # the first root on a tie
    assert ph.select_published_symmetry([], c)["chosen"] is None


def test_select_keeps_only_pairs_that_mirror_about_the_axis() -> None:
    ph = _host()
    # axis 50 nm: A/B and C/D mirror (sum of doubled centres 200 = 4 x 50); E/F (other midpoint) and
    # G/H (different y) do not
    c = _cen(
        A=(0, 4),
        B=(200, 4),
        C=(60, 6),
        D=(140, 6),
        E=(0, 4),
        F=(300, 4),
        G=(80, 2),
        H=(120, 4),
        S=(100, 0),
        T=(120, 0),
    )
    sel = ph.select_published_symmetry(
        [([("A", "B"), ("C", "D"), ("E", "F"), ("G", "H")], ["S", "T"])], c
    )
    assert sel["axis_nm"] == 50.0
    assert sel["pairs"] == [("A", "B"), ("C", "D")] and sel["dropped_pairs"] == [
        ["E", "F"],
        ["G", "H"],
    ]
    assert sel["selfs"] == ["S"] and sel["dropped_selfs"] == [
        "T"
    ]  # on-axis cell: 2 x 100 == 4 x 50
    rep = sel["groups"][0]
    assert rep["axis_nm"] == 50.0 and rep["pairs_mirrored"] == [["A", "B"], ["C", "D"]]
    # exact: a pair one nm off the axis (the first midpoint wins the tie) does not hold
    c["D"] = (141, 6)
    one = ph.select_published_symmetry([([("A", "B"), ("C", "D")], [])], c)
    assert one["pairs"] == [("A", "B")] and one["dropped_pairs"] == [["C", "D"]]


def test_select_axis_comes_from_the_pairs_not_the_self_cells() -> None:
    ph = _host()
    # two self cells at 150 (4 x axis = 300) would outvote the pair (midpoint 200) if counted
    c = _cen(A=(0, 4), B=(200, 4), S=(150, 0), T=(150, 0), U=(80, 0), V=(80, 0))
    sel = ph.select_published_symmetry([([("A", "B")], ["S", "T"])], c)
    assert sel["axis_nm"] == 50.0 and sel["pairs"] == [("A", "B")] and sel["selfs"] == []
    assert sel["dropped_selfs"] == ["S", "T"]
    # a root without pairs: its self cells give the axis (most frequent centre)
    only = ph.select_published_symmetry([([], ["S", "T", "U"])], c)
    assert (
        only["axis_nm"] == 75.0 and only["selfs"] == ["S", "T"] and only["dropped_selfs"] == ["U"]
    )
