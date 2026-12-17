"""KLayout LVS of a hierarchical reference whose subcircuit call carries a multiplier `m`.

The layouts are the native engine's (IHP SG13G2): a block called with m=3 is laid out as three
copies of its devices. KLayout's SPICE reader ignores `m` on an X call, so without applying it
the verdicts were backwards (1x layout matched, the correct 3x layout did not).
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.klayout import KLayoutBackend
from aicdo.backends.native import NativeBackend
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    LvsRequest,
    LvsResult,
    PlaceRequest,
    RouteRequest,
)

PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"

pytestmark = [
    pytest.mark.requires_klayout,
    pytest.mark.slow,
    pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed"),
    pytest.mark.skipif(
        not (PDK_ROOT / "libs.tech/klayout/python/sg13g2_pycell_lib").is_dir(),
        reason="IHP PDK (with the KLayout PCells) not available",
    ),
]

CELL = (
    ".subckt cell d1 d2 g s b{hdr}\n"
    "XM1 d1 g s b sg13_lv_nmos w=2u l=0.5u ng=2 m={m}\n"
    "XM2 d2 g s b sg13_lv_nmos w=2u l=0.5u ng=2 m={m}\n.ends\n"
)
TOP = ".subckt top d1 d2 g s b\nX1 d1 d2 g s b cell m={n}\n.ends\n"
M1 = CELL.format(hdr="", m=1) + TOP.format(n=1)
M3 = CELL.format(hdr="", m=1) + TOP.format(n=3)
PASS3 = CELL.format(hdr=" m=1", m="m") + TOP.format(n=3)
RC = (
    ".subckt blk a b c vss\nXR1 a b vss rppd w=1u l=5u m=1\n"
    "XC1 b c cap_cmim w=10u l=10u m=1\n.ends\n"
    ".subckt top a b c vss\nX1 a b c vss blk m={n}\n.ends\n"
)


def ctx(root: Path, name: str) -> BackendContext:
    return BackendContext(
        project_root=root, run_dir=root / "runs" / name, pdk="ihp-sg13g2", pdk_root=str(PDK_ROOT)
    )


async def layout(root: Path, name: str, text: str) -> str:
    """The routed GDS the native engine draws for the netlist `text` (top `top`)."""
    net = root / f"{name}.sp"
    net.write_text(text)
    nb = NativeBackend()
    made = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(net), name=name, top="top"),
        ctx(root, f"{name}_c"),
    )
    assert made.ok, made.messages
    placed = await nb.handle(
        "layout.place",
        PlaceRequest(layout=LayoutRef.model_validate(made.model_dump()["layout"])),
        ctx(root, f"{name}_p"),
    )
    assert placed.ok, placed.messages
    routed = await nb.handle(
        "layout.route",
        RouteRequest(layout=LayoutRef.model_validate(placed.model_dump()["layout"])),
        ctx(root, f"{name}_r"),
    )
    assert routed.ok, routed.messages
    return str(routed.model_dump()["layout"]["path"])


async def lvs(root: Path, gds: str, text: str, tag: str) -> LvsResult:
    net = root / f"ref_{tag}.sp"
    net.write_text(text)
    res = await KLayoutBackend().handle(
        "verify.lvs",
        LvsRequest(layout_path=gds, netlist_path=str(net), cell="top", top="top"),
        ctx(root, f"lvs_{tag}"),
    )
    assert isinstance(res, LvsResult)
    return res


async def test_m_of_a_call_on_mos_devices(tmp_path: Path) -> None:
    gds3 = await layout(tmp_path, "m3", M3)
    gds1 = await layout(tmp_path, "m1", M1)

    ok = await lvs(tmp_path, gds3, M3, "3x_m3")  # 1: correct 3x layout matches
    assert ok.ok and ok.match is True, ok.messages
    assert "LVS: netlists match" in ok.messages
    assert any(
        "m of 1 subcircuit call(s) applied" in m and "X1 (cell) m=3" in m for m in ok.messages
    )

    bad = await lvs(tmp_path, gds1, M3, "1x_m3")  # 2: 1x layout does not match
    assert bad.ok and bad.match is False, bad.messages
    assert "LVS: netlists do not match" in bad.messages

    same = await lvs(tmp_path, gds1, M1, "1x_m1")  # 3: m=1 is passed on as it is
    assert same.ok and same.match is True, same.messages
    assert not any("applied" in m for m in same.messages)  # no flattening

    wrong = await lvs(tmp_path, gds3, M1, "3x_m1")  # and the reverse is a mismatch
    assert wrong.match is False, wrong.messages

    through = await lvs(tmp_path, gds3, PASS3, "3x_pass")  # 4: m=m is counted once
    assert through.ok and through.match is True, through.messages
    assert any("applied" in m for m in through.messages)


async def test_m_of_a_call_on_resistor_and_capacitor(tmp_path: Path) -> None:
    """The native engine draws R and C of a block called with m=2 as two parallel devices."""
    gds = await layout(tmp_path, "rc2", RC.format(n=2))
    ok = await lvs(tmp_path, gds, RC.format(n=2), "rc_m2")
    assert ok.ok and ok.match is True, ok.messages
    for n in (1, 3):
        res = await lvs(tmp_path, gds, RC.format(n=n), f"rc_m{n}")
        assert res.match is False, (n, res.messages)


async def test_m_that_cannot_be_applied_is_a_failure_not_a_verdict(tmp_path: Path) -> None:
    gds = await layout(tmp_path, "m1", M1)
    text = M1.replace("cell m=1", "nodef m=2")
    res = await lvs(tmp_path, gds, text, "undef")
    assert not res.ok and res.match is None
    assert (
        "cannot apply the multiplier m of the reference: X1: m=2 on the call of nodef"
        in (res.messages[-1])
    )
