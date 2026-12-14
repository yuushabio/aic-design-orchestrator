"""Segment arithmetic of the native device library for resistors above the PCell maximum.

The code lives in the pya script text (it runs inside KLayout); the pure helpers are executed
here from that text.
"""

from __future__ import annotations

from typing import Any

from aicdo.backends.native import scripts


def helpers() -> dict[str, Any]:
    src = scripts._DEVICES
    a = src.index("RES_MAX_L_NM")
    b = src.index("def pcell_max_l")
    c = src.index("def res_segment_count")
    d = src.index("def res_segment(")
    ns: dict[str, Any] = {}
    exec(src[a:b] + src[c:d], ns)  # noqa: S102
    return ns


def test_the_table_holds_the_pdk_maximum() -> None:
    assert helpers()["RES_MAX_L_NM"] == {"rppd": 1000000, "rsil": 1000000, "rhigh": 1000000}


def test_at_or_under_the_maximum_is_one_body() -> None:
    f = helpers()["res_segment_count"]
    assert f(5000, 1000000) == 1
    assert f(1000000, 1000000) == 1
    assert f(5000, None) == 1


def test_segment_count_is_the_ceiling() -> None:
    f = helpers()["res_segment_count"]
    assert f(1000010, 1000000) == 2
    assert f(2000000, 1000000) == 2
    assert f(9038000, 1000000) == 10


def test_segments_are_equal_and_on_the_grid() -> None:
    ns = helpers()
    f, grid = ns["next_segment_nm"], ns["RES_GRID_NM"]
    assert f(9038000, 10) == 903800
    assert f(2500000, 3) == 833330
    assert f(5, 1) % grid == 0


def test_a_rounded_segment_is_taken_off_the_remainder() -> None:
    """The PCell draws 904 um for 903.8 um: the later segments shrink so the sum stays on l."""
    f = helpers()["next_segment_nm"]
    l_nm, n, drawn, got = 9038000, 10, 0, []
    for i in range(n):
        req = f(l_nm - drawn, n - i)
        got.append(round(req / 1000.0) * 1000)  # the PCell's 1 um rounding
        drawn += got[-1]
    assert abs(drawn - l_nm) <= 1000
    assert max(got) - min(got) <= 2000


def test_exact_limit_table_holds_the_probed_pcells() -> None:
    assert helpers()["RES_EXACT_L_NM"] == {"rppd": 90000, "rhigh": 90000}  # rsil: exact everywhere


def split(l_nm: int, name: str = "rppd") -> list[int] | None:
    ns = helpers()
    return ns["res_split"](l_nm, 1000000, ns["RES_EXACT_L_NM"].get(name))  # type: ignore[no-any-return]


def test_a_fraction_from_the_limit_on_is_one_fractional_plus_whole_um_segments() -> None:
    assert split(121900) == [50900, 71000]
    assert split(351900) == [50900, 301000]
    assert split(1500500) == [50500, 725000, 725000]
    assert split(90500) == [50500, 40000]


def test_split_segments_sum_to_l_and_stay_exact() -> None:
    for l_nm in (90010, 99990, 121900, 351900, 903800, 1000500, 1500500, 2999990, 9038010):
        segs = split(l_nm)
        assert segs is not None
        assert sum(segs) == l_nm
        assert 50000 <= segs[0] < 90000 and segs[0] % 1000 == l_nm % 1000
        assert all(s % 1000 == 0 and 0 < s <= 1000000 for s in segs[1:])
        assert max(segs[1:]) - min(segs[1:]) <= 1000


def test_other_lengths_keep_the_one_body_or_the_equal_split() -> None:
    assert split(5000) is None
    assert split(87975) is None  # under the limit: exact
    assert split(89990) is None
    assert split(122000) is None  # a whole um is exact
    assert split(1000000) is None
    assert split(9038000) is None  # whole um over the maximum: the 5150a2c equal split
    assert split(121900, "rsil") is None  # the rsil PCell draws every length exactly
