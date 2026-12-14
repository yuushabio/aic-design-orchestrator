"""Trigger and contact arithmetic of the native MOS latch-up ties (LU.a / LU.b, 20 um).

The code lives in the pya script text (it runs inside KLayout); the pure helpers are executed
here from that text.
"""

from __future__ import annotations

from typing import Any

from aicdo.backends.native import scripts


def helpers() -> dict[str, Any]:
    src = scripts._DEVICES
    a = src.index("def snap5")
    b = src.index("class Dev")
    c = src.index("LU_MAX_NM")
    d = src.index("def build_mos(")
    ns: dict[str, Any] = {}
    exec(src[a:b] + src[c:d], ns)  # noqa: S102
    return ns


def test_the_limit_is_the_rule() -> None:
    assert helpers()["LU_MAX_NM"] == 20000


def test_far_is_from_the_tie_to_the_farthest_diffusion_end() -> None:
    far = helpers()["lu_far_nm"]
    assert far(0, 10000, 10360, 10720) == 10360  # tie on the right
    assert far(1000, 10000, -720, -360) == 10360  # tie on the left
    assert far(0, 10000, 4000, 4360) == 5640  # tie inside: the farther end counts


def test_trigger_is_strictly_beyond_20_um() -> None:
    needs = helpers()["lu_needs_strip"]
    assert not needs(0, 19000, 19360, 19720)  # 19.36 um
    assert not needs(0, 19640, 20000, 20360)  # exactly 20 um
    assert needs(0, 19650, 20005, 20365)  # 20.005 um
    assert needs(430, 218300, 218300 + 360, 218300 + 720)  # nmoshv w=747.8u ng=100


def test_small_devices_are_not_triggered() -> None:
    needs = helpers()["lu_needs_strip"]
    # the widest benchmark cell that is not triggered has 13.4 um to its tie
    assert not needs(430, 12100 + 430, 12100 + 430 + 360, 12100 + 430 + 720)


def test_contacts_cover_the_strip_within_the_pitch() -> None:
    ns = helpers()
    f, pitch = ns["lu_cont_xs"], ns["LU_CONT_PITCH_NM"]
    for x1, x2 in ((0, 28000), (430, 220090), (0, 900), (0, 360)):
        xs = f(x1, x2)
        assert xs == sorted(xs)
        assert all(x % 5 == 0 for x in xs)
        assert xs[0] >= x1 + 180 - 5 and xs[-1] <= x2 - 180 + 5
        assert all(b - a <= pitch + 5 for a, b in zip(xs, xs[1:], strict=False))
        assert xs[0] - x1 <= 6000 and x2 - xs[-1] <= 6000  # LU.d / LU.d1: a Cont within 6 um


def test_a_strip_shorter_than_two_enclosures_gets_one_contact() -> None:
    f = helpers()["lu_cont_xs"]
    assert f(0, 360) == [180]
    assert len(f(0, 300)) == 1
