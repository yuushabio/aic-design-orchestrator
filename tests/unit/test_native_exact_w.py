"""Split arithmetic of the native MOS exact-W drawing (`mos_plan`).

The code lives in the pya script text (it runs inside KLayout); the pure function is executed
here from that text.
"""

from __future__ import annotations

from typing import Any

import pytest

from aicdo.backends.native import scripts


def ns() -> dict[str, Any]:
    src = scripts._DEVICES
    a = src.index("MOS_GRID_NM")
    b = src.index("def pcell_tech_nm")
    out: dict[str, Any] = {}
    exec(src[a:b], out)  # noqa: S102
    return out


def plan(w_nm: int, ng: int, **kw: Any) -> list[tuple[int, int]] | None:
    p: list[tuple[int, int]] | None = ns()["mos_plan"](w_nm, ng, **kw)
    return p


def test_grid_and_cap_are_the_probed_ones() -> None:
    n = ns()
    assert n["MOS_GRID_NM"] == 5
    assert n["MOS_NG_MAX"] == 100


@pytest.mark.parametrize(
    ("w_nm", "ng"),
    [(150000, 30), (6000, 2), (100000, 100), (500, 1), (4915 * 38, 38)],
)
def test_on_grid_device_is_untriggered(w_nm: int, ng: int) -> None:
    assert plan(w_nm, ng) is None


def test_187u_ng38_is_30_fingers_of_4920_and_8_of_4925() -> None:
    p = plan(187000, 38)
    assert p == [(8, 4925), (30, 4920)]


def test_ng_above_the_cap_is_split_in_instances_of_at_most_100() -> None:
    p = plan(747800, 152)
    assert p == [(72, 4920), (72, 4920), (8, 4915)]
    assert plan(7500, 150) == [(75, 50), (75, 50)]  # exact on the grid, ng over the cap
    assert plan(500 * 201, 201) == [(67, 500)] * 3


@pytest.mark.parametrize(
    ("w_nm", "ng"), [(187000, 38), (747800, 152), (119500, 24), (341500, 69), (123455, 7)]
)
def test_the_plan_sums_to_the_netlist(w_nm: int, ng: int) -> None:
    p = plan(w_nm, ng)
    assert p is not None
    assert sum(n for n, _ in p) == ng
    assert sum(n * f for n, f in p) == w_nm
    assert all(n <= 100 and f % 5 == 0 for n, f in p)
    assert max(f for _, f in p) - min(f for _, f in p) in (0, 5)


def test_wide_group_first_and_split_is_deterministic() -> None:
    assert plan(119500, 24) == [(20, 4980), (4, 4975)]
    assert plan(341500, 69) == plan(341500, 69)
    p = plan(341500, 69)
    assert p is not None
    assert [f for _, f in p] == sorted((f for _, f in p), reverse=True)


def test_no_exact_drawing_is_left_to_the_single_pcell_path() -> None:
    assert plan(187003, 38) is None  # W off the 5 nm grid: nothing draws it exactly
    assert plan(187000, 38, w_max=4900) is None  # finger wider than the PCell's maximum
    assert plan(1000, 10, w_min=300) is None  # finger narrower than the PCell's minimum
