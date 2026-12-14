"""Placement handoff on ota5 IHP with real tools (KLayout + a served AICL editor).

a. native anneal placement -> AICL route (ATLAS) via placement JSON -> AICL `export gds` ->
   KLayout DRC and LVS.
b. AICL place (RCA) -> native maze route of that placement -> KLayout DRC and LVS.
c. AICL `verify lvs` / `verify drc` on a native-routed GDS (attached as base64).
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import httpx
import pytest

from aicdo.backends.aicl import AiclBackend
from aicdo.backends.base import BackendContext
from aicdo.backends.klayout import KLayoutBackend
from aicdo.backends.native import NativeBackend
from aicdo.ir.artifact import ArtifactKind
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    LvsRequest,
    PlaceRequest,
    RouteRequest,
)

PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"
NETLIST = Path(__file__).parent.parent / "fixtures" / "xschem" / "ota5t.spice"
URL = os.environ.get("AICDO_AICL_URL", "")
TOKEN = os.environ.get("AICDO_AICL_TOKEN", "")


def _aicl_healthy() -> bool:
    if not (URL and TOKEN):
        return False
    try:
        return httpx.get(f"{URL.rstrip('/')}/api/health", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


pytestmark = [
    pytest.mark.requires_klayout,
    pytest.mark.requires_aicl_copilot_studio,
    pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed"),
    pytest.mark.skipif(
        not (PDK_ROOT / "libs.tech/klayout/python/sg13g2_pycell_lib").is_dir(),
        reason="IHP PDK (with the KLayout PCells) not available",
    ),
    pytest.mark.skipif(not _aicl_healthy(), reason="AICL editor not configured or not reachable"),
]


def ctx(root: Path, name: str, aicl: bool = False) -> BackendContext:
    return BackendContext(
        project_root=root,
        run_dir=root / "runs" / name,
        pdk="ihp-sg13g2",
        pdk_root=str(PDK_ROOT),
        settings={"url": URL, "token": TOKEN} if aicl else {},
    )


async def _close_canvas(tmp: Path, canvas: str) -> None:
    async with AiclBackend.client(ctx(tmp, "close", True)) as c:
        await c.run(f"close '{canvas}'", stop_on_error=False)


async def _klayout_checks(gds: str, cell: str, lvs_netlist: Path, tmp: Path) -> tuple[int, bool]:
    kb = KLayoutBackend()
    out = str(tmp / "v")
    drc = await kb.handle(
        "verify.drc",
        DrcRequest(layout_path=gds, cell=cell, pdk="ihp-sg13g2", out_dir=out),
        ctx(tmp, "d"),
    )
    lvs = await kb.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=gds, cell=cell, pdk="ihp-sg13g2", netlist_path=str(lvs_netlist), out_dir=out
        ),
        ctx(tmp, "l"),
    )
    return int(drc.model_dump()["violations"]), bool(lvs.model_dump()["match"])


async def test_a_native_place_aicl_route(tmp_path: Path) -> None:
    nb, ab = NativeBackend(), AiclBackend()
    res = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(NETLIST), name="ota5t", top="ota5t"),
        ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    placed = await nb.handle(
        "layout.place", PlaceRequest(layout=ref, placer="anneal"), ctx(tmp_path, "p")
    )
    assert placed.ok, placed.messages
    plc = next(a for a in placed.artifacts if a.kind == ArtifactKind.PLACEMENT)
    run = Path(str(ref.run_dir))

    canvas = "ota5t"  # the exported GDS top cell is the canvas name, as the LVS netlist's top
    await _close_canvas(tmp_path, canvas)
    try:
        routed = await ab.handle(
            "layout.route",
            RouteRequest(
                layout=LayoutRef.model_validate(placed.model_dump()["layout"]),
                netlist_path=str(NETLIST),
                placement_path=plc.path,
                name="ota5t",
                options={"canvas": canvas, "legalize": True, "export_gds": True},
            ),
            ctx(tmp_path, "r", True),
        )
        assert routed.ok, routed.messages
        text = "\n".join(routed.messages)
        assert "routes the native placement on a fresh AICL canvas" in text
        gds = next(a for a in routed.artifacts if a.kind == ArtifactKind.GDS)
        viol, match = await _klayout_checks(gds.path, canvas, run / "netlist_lvs.sp", tmp_path)
        print(f"[native place -> AICL route] DRC {viol}, LVS match {match}")  # noqa: T201
        assert match and viol == 0
    finally:
        await _close_canvas(tmp_path, canvas)


async def test_b_aicl_place_native_route_and_aicl_verify(tmp_path: Path) -> None:
    nb, ab = NativeBackend(), AiclBackend()
    canvas = "aicdo_ho_b"
    await _close_canvas(tmp_path, canvas)
    try:
        made = await ab.handle(
            "layout.create_from_netlist",
            CreateFromNetlistRequest(
                netlist_path=str(NETLIST), name="ota5t", top="ota5t", options={"canvas": canvas}
            ),
            ctx(tmp_path, "c", True),
        )
        assert made.ok, made.messages
        placed = await ab.handle(
            "layout.place",
            PlaceRequest(
                layout=LayoutRef.model_validate(made.model_dump()["layout"]),
                netlist_path=str(NETLIST),
            ),
            ctx(tmp_path, "p", True),
        )
        assert placed.ok, placed.messages
        plc = next(a for a in placed.artifacts if a.kind == ArtifactKind.PLACEMENT)
    finally:
        await _close_canvas(tmp_path, canvas)

    # per-device positions: AICL's XM1_XM2 / XM3_XM4 groups were split on a scratch canvas
    import json

    data = json.loads(Path(plc.path).read_text())
    assert {p["name"] for p in data["placements"]} == {"XM1", "XM2", "XM3", "XM4", "XM5"}
    assert all(g["resolved"] for g in data["source"]["groups"])

    routed = await nb.handle(
        "layout.route",
        RouteRequest(
            layout=LayoutRef(kind="session", backend="aicl-copilot-studio", canvas=canvas),
            netlist_path=str(NETLIST),
            placement_path=plc.path,
            name="ota5t",
            top="ota5t",
        ),
        ctx(tmp_path, "r"),
    )
    assert routed.ok, routed.messages
    out = routed.model_dump()
    assert out["metrics"]["unrouted"] == 0 and out["metrics"]["shorts"] == 0
    assert any("placement taken from aicl" in m for m in routed.messages)
    gds = out["layout"]["path"]
    lvs_net = Path(gds).parent / "netlist_lvs.sp"
    viol, match = await _klayout_checks(gds, "ota5t", lvs_net, tmp_path)
    print(f"[AICL place -> native maze] KLayout DRC {viol}, LVS match {match}")  # noqa: T201
    assert match

    # c. AICL verifies the native GDS (attached as base64) and agrees on LVS
    lvs = await ab.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=gds, netlist_path=str(lvs_net), cell="ota5t", pdk="ihp-sg13g2",
            options={"on": "runner"},
        ),
        ctx(tmp_path, "al", True),
    )  # fmt: skip
    assert lvs.ok and lvs.model_dump()["match"] is True, lvs.messages
    drc = await ab.handle(
        "verify.drc",
        DrcRequest(layout_path=gds, cell="ota5t", pdk="ihp-sg13g2", options={"on": "runner"}),
        ctx(tmp_path, "ad", True),
    )
    assert drc.ok, drc.messages
    n = drc.model_dump()["violations"]
    print(f"[AICL verify of the native GDS] DRC {n} (KLayout default deck: {viol}); {lvs.messages}")  # noqa: T201
    assert re.search(r"on (runner|server)", " ".join(drc.messages + lvs.messages))
