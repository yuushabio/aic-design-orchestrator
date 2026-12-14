"""An AICL route that leaves a net open is a failed route, with the nets named."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from aicdo.backends.aicl import AiclBackend, parsers
from aicdo.backends.aicl.client import CommandReply
from aicdo.ir.layoutref import LayoutRef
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


class OpenNetEditor(Editor):
    """An editor whose ``route`` says it left VDD and N1 open (and still replies ok)."""

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["command"] == "ls canvases":
            lines = [{"kind": "plain", "text": "canvas process cells"}]
            lines.append({"kind": "plain", "text": "aicdo_ota ihp 2"})
            return httpx.Response(
                200, json={"session": "a" * 32, "files": [], "ok": True, "lines": lines}
            )
        if body["command"] != "route":
            return super().handle(request)
        self.cmds.append("route")
        lines = [
            {"kind": "plain", "text": "routed 6 terminal(s) with ATLAS_ROUTER"},
            {"kind": "info", "text": "not routed: VDD, N1"},
        ]
        return httpx.Response(
            200, json={"session": "a" * 32, "files": [], "ok": True, "lines": lines}
        )


def _reply(command: str, *texts: str) -> CommandReply:
    return CommandReply.from_json(
        command, {"ok": True, "lines": [{"kind": "plain", "text": t} for t in texts]}
    )


def test_unrouted_nets_are_read_from_the_route_reply() -> None:
    assert parsers.unrouted_nets(
        [_reply("route", "routed 3 terminal(s)", "not routed: VDD, N1")]
    ) == [
        "VDD",
        "N1",
    ]
    assert parsers.unrouted_nets([_reply("route", "Not routed VDD")]) == ["VDD"]
    assert parsers.unrouted_nets([_reply("route", "routed 3 terminal(s)")]) == []
    assert parsers.unrouted_nets([_reply("drc", "not routed: VDD")]) == []  # only `route` replies


@respx.mock
async def test_handoff_route_with_an_open_net_is_not_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(AiclBackend, "_create", fake_create({}))
    OpenNetEditor(ROWS)
    req = route_request(tmp_path, make_lib(tmp_path / "lib"), placement())
    res = await AiclBackend().handle("layout.route", req, ctx(tmp_path))
    assert not res.ok
    assert res.messages[0].startswith("aicl route failed: 2 net(s) not routed: VDD, N1")
    assert res.metrics["unrouted"] == 2  # type: ignore[attr-defined]
    assert getattr(res, "layout", None) is not None  # the canvas is kept for inspection


@respx.mock
async def test_plain_route_with_an_open_net_is_not_ok(tmp_path: Path) -> None:
    OpenNetEditor(ROWS)
    base = route_request(tmp_path, None, placement("aicl-copilot-studio"))
    layout = LayoutRef(kind="session", backend="aicl-copilot-studio", canvas="aicdo_ota")
    req: RouteRequest = base.model_copy(update={"layout": layout, "placement_path": None})
    res = await AiclBackend().handle("layout.route", req, ctx(tmp_path))
    assert not res.ok and "not routed: VDD, N1" in res.messages[0]
