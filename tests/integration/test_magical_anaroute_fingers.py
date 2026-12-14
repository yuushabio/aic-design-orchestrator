"""Anaroute on fingered IHP devices: nets that failed the whole run now route or say why not."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.magical import MagicalBackend
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import CreateFromNetlistRequest, PlaceRequest, RouteRequest

PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"

_ctx0 = BackendContext(project_root=Path("."), run_dir=Path("."))
HAVE_MAGICAL = (
    MagicalBackend.wrapper(_ctx0).is_file() and MagicalBackend.venv_python(_ctx0).is_file()
)

pytestmark = [
    pytest.mark.requires_magical,
    pytest.mark.requires_klayout,
    pytest.mark.slow,
    pytest.mark.skipif(not HAVE_MAGICAL, reason="MAGICAL not installed"),
    pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed"),
    pytest.mark.skipif(
        not (PDK_ROOT / "libs.tech/klayout/python/sg13g2_pycell_lib").is_dir(),
        reason="IHP PDK (with the KLayout PCells) not available",
    ),
]

#: Cross-coupled pair of ng=10 devices: each gate pad sits in a pocket between the source strips
#: of its own device, which Anaroute's default two-cut via pad (twice as wide) cannot land in.
LATCH = """* cross-coupled latch
.subckt latch a b vss
M1 a b vss vss sg13_lv_nmos w=9.6u l=0.13u ng=10 m=1
M2 b a vss vss sg13_lv_nmos w=9.6u l=0.13u ng=10 m=1
.ends latch
"""

#: ng=3 devices: the gate pad is 25 nm from a source strip of the native PCell, so no via pad can
#: keep the 180 nm Metal1 spacing there: that net is reported, the others still route.
ODD = """* odd finger count
.subckt odd g d vss
M1 d g vss vss sg13_lv_nmos w=1.44u l=0.13u ng=3 m=1
M2 d g vss vss sg13_lv_nmos w=1.44u l=0.13u ng=3 m=1
.ends odd
"""


@pytest.fixture(autouse=True)
def _magical_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AICDO_MAGICAL_HOME", str(MagicalBackend.home(_ctx0)))


def ctx(root: Path, name: str) -> BackendContext:
    return BackendContext(
        project_root=root,
        run_dir=root / "runs" / name,
        pdk="ihp-sg13g2",
        pdk_root=str(PDK_ROOT),
    )


async def route(tmp_path: Path, text: str, top: str) -> tuple[dict[str, Any], list[str]]:
    netlist = tmp_path / f"{top}.sp"
    netlist.write_text(text)
    mb = MagicalBackend()
    res = await mb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(netlist), name=top, top=top),
        ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    res = await mb.handle("layout.place", PlaceRequest(layout=ref), ctx(tmp_path, "p"))
    assert res.ok, res.messages
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    res = await mb.handle("layout.route", RouteRequest(layout=ref), ctx(tmp_path, "r"))
    assert res.ok, res.messages
    return res.model_dump(), list(res.messages)


async def test_gate_pads_in_source_drain_pockets_route(tmp_path: Path) -> None:
    out, messages = await route(tmp_path, LATCH, "latch")
    assert out["metrics"]["unrouted"] == 0, messages
    assert out["metrics"]["vias"] > 0


async def test_unreachable_gate_pad_is_named_and_the_rest_routes(tmp_path: Path) -> None:
    out, messages = await route(tmp_path, ODD, "odd")
    # the drain and source nets still route; the gate net is reported with the reason
    assert out["metrics"]["unrouted"] == 1, messages
    text = " ".join(messages)
    assert "unrouted g: pin M" in text and "no via landing site" in text, messages
    assert "failed to route the problem" not in text
