from __future__ import annotations

from aicdo.backends.native.devices import remap_constraints
from aicdo.ir.cellspec import (
    Alignment,
    Constraints,
    FixedPosition,
    MatchingGroup,
    Ordering,
    SymmetryPair,
)

INST = ["XC2_m0", "XC2_m1", "XC3_m0", "XC3_m1", "XR1_m0", "XR1_m1", "XR1_m2", "M1", "M2"]


def test_no_copies_is_identity() -> None:
    c = Constraints(symmetry_pairs=[SymmetryPair(a="M1", b="M2")])
    out, warns = remap_constraints(c, ["M1", "M2"])
    assert out is c and warns == []
    assert remap_constraints(None, INST) == (None, [])


def test_pair_with_equal_copies() -> None:
    c = Constraints(symmetry_pairs=[SymmetryPair(a="XC2", b="XC3"), SymmetryPair(a="M1", b="M2")])
    out, warns = remap_constraints(c, INST)
    assert out is not None
    assert [(p.a, p.b) for p in out.symmetry_pairs] == [
        ("XC2_m0", "XC3_m0"),
        ("XC2_m1", "XC3_m1"),
        ("M1", "M2"),
    ]
    assert len(warns) == 1
    assert [(p.a, p.b) for p in c.symmetry_pairs][0] == ("XC2", "XC3")  # input untouched


def test_pair_with_unequal_copies_warns() -> None:
    c = Constraints(symmetry_pairs=[SymmetryPair(a="XC2", b="XR1")])
    out, warns = remap_constraints(c, INST)
    assert out is not None
    assert [(p.a, p.b) for p in out.symmetry_pairs] == [("XC2_m0", "XR1_m0"), ("XC2_m1", "XR1_m1")]
    assert warns and warns[0].startswith("warning:")


def test_self_symmetric_and_other_constraints() -> None:
    c = Constraints(
        symmetry_pairs=[SymmetryPair(a="XR1", b="XR1")],
        matching_groups=[MatchingGroup(devices=["XC2", "M1"])],
        alignment=[Alignment(devices=["XC3", "M2"])],
        ordering=[Ordering(devices=["M1", "XC2"])],
        fixed=[
            FixedPosition(device="XC2", x_um=0, y_um=0),
            FixedPosition(device="M1", x_um=1, y_um=1),
        ],
    )
    out, warns = remap_constraints(c, INST)
    assert out is not None
    assert [(p.a, p.b) for p in out.symmetry_pairs] == [(f"XR1_m{k}",) * 2 for k in range(3)]
    assert out.matching_groups[0].devices == ["XC2_m0", "XC2_m1", "M1"]
    assert out.alignment[0].devices == ["XC3_m0", "XC3_m1", "M2"]
    assert out.ordering[0].devices == ["M1", "XC2_m0", "XC2_m1"]
    assert [f.device for f in out.fixed] == ["M1"]
    assert any("fixed position of XC2 dropped" in w for w in warns)


def test_unknown_names_stay() -> None:
    c = Constraints(symmetry_pairs=[SymmetryPair(a="XC2", b="NOPE")])
    out, _ = remap_constraints(c, INST)
    assert out is not None
    assert [(p.a, p.b) for p in out.symmetry_pairs] == [("XC2", "NOPE")]


def test_symmetry_groups_are_remapped_like_the_flat_fields() -> None:
    from aicdo.ir.cellspec import SymmetryGroup

    c = Constraints(
        symmetry_pairs=[SymmetryPair(a="XC2", b="XC3")],
        symmetry_groups=[
            SymmetryGroup(pairs=[SymmetryPair(a="XC2", b="XC3")], self_symmetric=["XR1"]),
            SymmetryGroup(pairs=[SymmetryPair(a="M1", b="M2"), SymmetryPair(a="XR1", b="XR1")]),
        ],
    )
    out, _ = remap_constraints(c, INST)
    assert out is not None
    g0, g1 = out.symmetry_groups
    assert [(p.a, p.b) for p in g0.pairs] == [("XC2_m0", "XC3_m0"), ("XC2_m1", "XC3_m1")]
    assert g0.self_symmetric == ["XR1_m0", "XR1_m1", "XR1_m2"]
    assert [(p.a, p.b) for p in g1.pairs] == [
        ("M1", "M2"),
        ("XR1_m0", "XR1_m0"),
        ("XR1_m1", "XR1_m1"),
        ("XR1_m2", "XR1_m2"),
    ]
    assert [g.pairs[0].a for g in c.symmetry_groups][0] == "XC2"  # input untouched
