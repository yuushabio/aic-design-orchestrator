"""Re-quantisation of ALIGN primitive groups with differing fin counts (no ALIGN needed)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from aicdo.backends.align import ihp, requantize
from aicdo.backends.align.requantize import Dev, choose_group
from aicdo.ir.netlist import device_table, parse_spice

FIX = Path(__file__).parent.parent / "fixtures" / "align" / "requantize"
TOP = "ota_se_telescopic_resistor_reference"


def _total(d: Dev) -> int:
    return d.nfin * d.nf * d.m


def test_resistor_reference_numbers() -> None:
    xm21, xm9 = Dev("XM21", 7, 6, 2), Dev("XM9", 9, 14, 2)  # 84 and 252 fins
    plan = choose_group([xm21, xm9], 12)
    assert plan == [(7, 6, 2), (7, 12, 3)]  # U=7; XM21 unchanged; XM9 NF 12, M 3
    for d, (u, nf, m) in zip([xm21, xm9], plan or [], strict=True):
        assert u * nf * m == _total(d)


def test_replica_bias_has_no_solution() -> None:
    # XMPM / XMPB2: 18 vs 16 fins (9 x 2 x 1 and 8 x 2 x 1) need U=1
    assert choose_group([Dev("XMPM", 9, 2, 1), Dev("XMPB2", 8, 2, 1)], 12) is None


def test_equal_nfin_is_left_alone() -> None:
    assert choose_group([Dev("A", 7, 4, 2), Dev("B", 7, 6, 1)], 12) is None
    assert choose_group([Dev("A", 7, 4, 2)], 12) is None


def test_u_minimises_distance_to_the_current_nfin() -> None:
    # totals 100 and 60; common U with an even quotient: 2, 5 (20 and 12), 10 (10 and 6)
    # (U=4: 25 odd). NFIN 5 and 3: cost U=2 -> 4, U=5 -> 2, U=10 -> 12
    plan = choose_group([Dev("A", 5, 10, 2), Dev("B", 3, 10, 2)], 12)  # totals 100 and 60
    assert plan is not None and {p[0] for p in plan} == {5}
    assert [u * nf * m for u, nf, m in plan] == [100, 60]


def test_u_tie_goes_to_the_larger_unit() -> None:
    # totals 48 and 48, NFIN 3 and 6: U = 3, 4 and 6 are all valid and all cost 3
    plan = choose_group([Dev("A", 3, 16, 1), Dev("B", 6, 8, 1)], 12)
    assert plan is not None and {p[0] for p in plan} == {6}
    assert [u * nf * m for u, nf, m in plan] == [48, 48]


def test_u_is_limited_to_max_fins() -> None:
    # totals 120 and 120, NFIN 12 and 10: U=10 and U=12 tie at cost 2 (larger wins); with
    # max_fins 6 only U<=6 is allowed and U=6 is the closest
    devs = [Dev("A", 12, 10, 1), Dev("B", 10, 12, 1)]
    plan = choose_group(devs, 12)
    assert plan is not None and {p[0] for p in plan} == {12}
    plan = choose_group(devs, 6)
    assert plan is not None and {p[0] for p in plan} == {6}
    assert [u * nf * m for u, nf, m in plan] == [120, 120]


def test_nf_is_the_nearest_even_divisor() -> None:
    assert requantize._nf_for(12, 7) == 6
    assert requantize._nf_for(12, 3) == 4  # 2 and 4 are both 1 away: the larger
    assert requantize._nf_for(36, 14) == 12  # the XM9 case: 12 (2 away) beats 18 (4 away)
    assert requantize._nf_for(7, 2) is None  # odd product: no even NF'


def test_nf_tie_goes_to_the_larger_nf() -> None:
    assert requantize._nf_for(12, 9) == 12  # 6 and 12 are both 3 away
    assert requantize._nf_for(12, 5) == 6  # 4 and 6 are both 1 away
    # inside a group: totals 72 and 72, NFIN 4 and 6 -> U=6 (tie with U=4), quotient 12
    plan = choose_group([Dev("A", 4, 9, 2), Dev("B", 6, 12, 1)], 12)
    assert plan == [(6, 12, 1), (6, 12, 1)]


def test_group_with_unreachable_even_nf_is_unsolvable() -> None:
    # totals 63 and 126 share U=7 / 9 / 3, but 63/U is odd for every one of them
    assert choose_group([Dev("A", 9, 7, 1), Dev("B", 7, 18, 1)], 12) is None


def _stage(tmp_path: Path) -> Path:
    topo = tmp_path / "work" / "1_topology"
    topo.mkdir(parents=True)
    for n in ("OTA_SE_TELESCOPIC_RESISTOR_REFERENCE.verilog.json", "__primitives_library__.json"):
        shutil.copy(FIX / n, topo / n)
    return tmp_path / "work"


def test_requantize_groups_on_real_topology_of_resistor_reference(tmp_path: Path) -> None:
    text = (FIX / "resistor_reference_quantised.sp").read_text()
    work = _stage(tmp_path)
    new, msgs = requantize.requantize_groups(text, work, TOP, ihp.IHP_RULES)
    assert msgs == [
        "widths adjusted: SCM group re-quantised: XM9 w=2.34u nf=14 m=2 -> w=1.82u nf=12 m=3 "
        "(total 65.52u unchanged)"
    ]
    old_lines, new_lines = text.splitlines(), new.splitlines()
    changed = [(a, b) for a, b in zip(old_lines, new_lines, strict=True) if a != b]
    assert len(old_lines) == len(new_lines) and len(changed) == 1
    assert changed[0][0].startswith("XM9 ") and "w=1.82u" in changed[0][1]
    assert "nf=12" in changed[0][1] and "m=3" in changed[0][1]
    rows = {r.name: r.params for r in device_table(parse_spice(new))}
    xm21 = rows["XM21"]
    assert xm21["w"] == pytest.approx(1.82e-6) and (xm21["nf"], xm21["m"]) == (6, 2)
