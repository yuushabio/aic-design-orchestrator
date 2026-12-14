"""Native engine on IHP SG13G2: the two-stage OTA template (MIM Miller capacitor) through
create, place (rows), route (maze), KLayout DRC and LVS."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.klayout import KLayoutBackend
from aicdo.backends.native import NativeBackend
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    LvsRequest,
    PlaceRequest,
    RouteRequest,
)
from aicdo.templates import render_template

PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"

pytestmark = [
    pytest.mark.requires_klayout,
    pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed"),
    pytest.mark.skipif(
        not (PDK_ROOT / "libs.tech/klayout/python/sg13g2_pycell_lib").is_dir(),
        reason="IHP PDK (with the KLayout PCells) not available",
    ),
]


def ctx(root: Path, name: str) -> BackendContext:
    return BackendContext(
        project_root=root, run_dir=root / "runs" / name, pdk="ihp-sg13g2", pdk_root=str(PDK_ROOT)
    )


async def test_ota_two_stage_cap_pins_and_flow(tmp_path: Path) -> None:
    text = render_template("ota_two_stage", "ihp-sg13g2").text
    assert "cap_cmim" in text
    nb, kb = NativeBackend(), KLayoutBackend()
    res = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=text, name="ota2", top="ota_two_stage"),
        ctx(tmp_path, "create"),
    )
    assert res.ok, res.messages
    created = LayoutRef.model_validate(res.model_dump()["layout"])
    run = Path(str(created.run_dir))
    prob = json.loads((run / "problem.json").read_text())["problem"]
    cap = next(b for k, b in prob["blocks"].items() if k.startswith("cmim_"))
    assert {p["name"] for p in cap["pins"]} == {"PLUS", "MINUS"}
    # both terminals are on Metal5, the top layer of the default router stack
    assert {s["layer"] for p in cap["pins"] for s in p["shapes"]} == {"Metal5"}

    res = await nb.handle(
        "layout.place", PlaceRequest(layout=created, placer="rows"), ctx(tmp_path, "p")
    )
    assert res.ok, res.messages
    placed = res.model_dump()["layout"]
    res = await nb.handle(
        "layout.route",
        RouteRequest(layout=LayoutRef.model_validate(placed), router="maze"),
        ctx(tmp_path, "r"),
    )
    assert res.ok, res.messages
    out = res.model_dump()
    m = out["metrics"]
    print(f"[rows+maze] metrics: {m}")  # noqa: T201
    assert m["unrouted"] == 0 and m["shorts"] == 0, res.messages
    gds = out["layout"]["path"]
    drc = await kb.handle(
        "verify.drc",
        DrcRequest(
            layout_path=gds, cell="ota_two_stage", pdk="ihp-sg13g2", out_dir=str(tmp_path / "v")
        ),
        ctx(tmp_path, "d"),
    )
    print(f"[rows+maze] DRC violations: {drc.model_dump()['violations']} {drc.messages}")  # noqa: T201
    # netlist_lvs.sp keeps the X call: verify.lvs writes it as the C card KLayout's reader takes
    lvs_sp = Path(gds).parent / "netlist_lvs.sp"
    lvs = await kb.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=gds,
            cell="ota_two_stage",
            pdk="ihp-sg13g2",
            netlist_path=str(lvs_sp),
            out_dir=str(tmp_path / "v"),
        ),
        ctx(tmp_path, "l"),
    )
    print(f"[rows+maze] LVS: {lvs.model_dump()['match']} {lvs.messages}")  # noqa: T201
    assert drc.model_dump()["violations"] == 0, drc.messages
    assert lvs.model_dump()["match"] is True, lvs.messages
