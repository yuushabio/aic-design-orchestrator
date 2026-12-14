"""Routing an AICL session whose canvas the editor lost: rebuilt from the flow's placement."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import respx

from aicdo.backends.aicl import AiclBackend
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.physical import Placement
from aicdo.ops.catalogue import RouteRequest
from tests.unit.test_aicl_route_library import (
    Editor,
    ctx,
    fake_create,
    make_lib,
    placement,
    route_request,
)

ROWS = "cell kind x y w h orient\nXM1 Cell 0 0 2.96 3.08 R0\nXM2 Cell 5 5 3.51 4.21 R0\n"


def lost_route(tmp_path: Path, device_lib: str | None, plc: Placement) -> RouteRequest:
    """A plain route of an AICL session whose canvas the editor no longer has."""
    base = route_request(tmp_path, device_lib, plc)
    layout = LayoutRef(kind="session", backend="aicl-copilot-studio", canvas="aicdo_ota", device_lib=device_lib)  # noqa: E501
    run = tmp_path / "7-place" / "render"
    run.mkdir(parents=True)
    saved = run / "placement.json"
    saved.write_text(plc.model_dump_json())
    return base.model_copy(
        update={"layout": layout, "placement_path": None, "fallback_placement": str(saved)}
    )


@respx.mock
async def test_route_of_a_lost_canvas_rebuilds_it_from_the_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(AiclBackend, "_create", fake_create(seen))
    ed = Editor(ROWS)
    req = lost_route(tmp_path, make_lib(tmp_path / "lib"), placement())
    res = await AiclBackend().handle("layout.route", req, ctx(tmp_path))
    assert res.ok, res.messages
    assert res.messages[0] == (
        "warning: canvas aicdo_ota was gone; rebuilt it from the placement of job 7-place "
        "(positions as placed; AICL re-imports the cells)"
    )
    assert seen["create"].options["canvas"] == "aicdo_ota"  # same canvas name as before
    assert [b.cell for b in seen["create"].abstracts] == ["nmos_c", "pmos_c"]
    rows = {r["name"]: r for r in json.loads(ed.files["aicdo_placement.json"])["instances"]}
    assert (rows["XM1"]["x"], rows["XM1"]["y"]) == (1150, 2150)
    assert "route" in ed.cmds
    assert res.layout.canvas == "aicdo_ota"  # type: ignore[attr-defined]


@respx.mock
async def test_route_of_a_lost_canvas_rebuilds_it_without_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(AiclBackend, "_create", fake_create(seen))
    ed = Editor(ROWS)
    req = lost_route(tmp_path, None, placement("aicl-copilot-studio"))
    res = await AiclBackend().handle("layout.route", req, ctx(tmp_path))
    assert res.ok, res.messages
    assert res.messages[0].startswith("warning: canvas aicdo_ota was gone; rebuilt it")
    assert seen["create"].options["canvas"] == "aicdo_ota"
    assert "route" in ed.cmds and "place --from aicdo_placement.json" in ed.cmds


@respx.mock
async def test_route_of_a_lost_canvas_without_placement_fails_clearly(tmp_path: Path) -> None:
    ed = Editor("")
    req = lost_route(tmp_path, None, placement("aicl-copilot-studio")).model_copy(
        update={"fallback_placement": None}
    )
    res = await AiclBackend().handle("layout.route", req, ctx(tmp_path))
    assert not res.ok and "run Placing again" in res.messages[0]
    assert "route" not in ed.cmds
