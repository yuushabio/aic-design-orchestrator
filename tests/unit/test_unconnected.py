"""The no-connect convention: `__nc_<device>_<terminal>` placeholder nodes."""

from __future__ import annotations

from pathlib import Path

import pytest

from aicdo.backends.registry import BackendRegistry
from aicdo.core.engine import UnconnectedTerminals
from aicdo.ir import check_spice, is_nc_node, nc_node, nc_terminal, unconnected_report
from aicdo.ir.netlist import parse_spice
from tests.conftest import make_engine

TEXT = """.subckt amp in out vdd vss
XM1 out in vss vss nmos w=1u l=1u
XM6 __nc_XM6_D __nc_XM6_G __nc_XM6_S vdd pmos w=2u l=1u
R7 __NC_R7_1 out 1k
.ends amp
"""
CLEAN = ".subckt amp in out vdd vss\nXM1 out in vss vss nmos w=1u l=1u\n.ends amp\n"


def test_helpers() -> None:
    assert nc_node("XM6", "D") == "__nc_XM6_D"
    assert is_nc_node("__nc_XM6_D") and is_nc_node("__NC_x_1") and not is_nc_node("net1")
    assert nc_terminal("XM6", "__nc_XM6_D") == "D"
    assert nc_terminal("XM6", "__nc_XM7_D") is None


def test_check_warns_per_unconnected_terminal() -> None:
    diags = check_spice(TEXT)
    assert [(d.line, d.severity, d.message) for d in diags] == [
        (3, "warning", "XM6.D is not connected"),
        (3, "warning", "XM6.G is not connected"),
        (3, "warning", "XM6.S is not connected"),
        (4, "warning", "R7.1 is not connected"),
    ]
    assert check_spice(CLEAN) == []
    assert unconnected_report(parse_spice(TEXT)) == ["XM6.D", "XM6.G", "XM6.S", "R7.1"]


async def test_layout_ops_refuse_unconnected_netlists(
    tmp_path: Path, registry: BackendRegistry
) -> None:
    eng = make_engine(tmp_path / "p", registry)
    try:
        with pytest.raises(UnconnectedTerminals, match=r"XM6\.D, XM6\.G, XM6\.S, R7\.1"):
            await eng.submit("layout.create_from_netlist", {"netlist_text": TEXT, "name": "amp"})
        nl = tmp_path / "amp.sp"
        nl.write_text(TEXT)
        with pytest.raises(UnconnectedTerminals):
            await eng.submit("layout.create_from_netlist", {"netlist_path": str(nl), "name": "amp"})
        with pytest.raises(UnconnectedTerminals):
            await eng.submit("verify.lvs", {"layout_path": "x.gds", "netlist_path": str(nl)})
        # a connected netlist is not refused (any other failure here is routing, not under test)
        try:
            await eng.submit("layout.create_from_netlist", {"netlist_text": CLEAN, "name": "amp"})
        except UnconnectedTerminals:
            pytest.fail("a connected netlist must not be refused")
        except Exception:  # noqa: BLE001
            pass
    finally:
        await eng.aclose()
