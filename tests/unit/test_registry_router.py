from __future__ import annotations

import pytest

from aicdo.backends import (
    Backend,
    BackendContext,
    BackendRegistry,
    CapabilityInfo,
    ProbeResult,
    UnsupportedOperation,
)
from aicdo.backends.fake import FakeBackend
from aicdo.backends.registry import UnknownBackend
from aicdo.core.router import Router, RoutingError
from aicdo.ops.base import OpRequest, OpResult


class Stub(Backend):
    available = True

    def __init__(self, name: str, ops: list[str], available: bool = True) -> None:
        self.name = name
        self._ops = ops
        self._avail = available

    def capabilities(self) -> dict[str, CapabilityInfo]:
        return {o: CapabilityInfo() for o in self._ops}

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        return ProbeResult(available=self._avail, version="1.0" if self._avail else None)

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        raise UnsupportedOperation(self.name, op)


def make_router(backends: list[Stub], defaults: dict[str, str] | None = None) -> Router:
    reg = BackendRegistry(discover=False)
    for b in backends:
        reg.register(b)

    async def get(n: str) -> Backend:
        return reg.get(n)

    async def probe(n: str) -> ProbeResult:
        return await reg.get(n).probe(None)  # type: ignore[arg-type]

    return Router(reg.names, get, probe, defaults)


def test_registry_programmatic_and_unknown() -> None:
    reg = BackendRegistry(discover=False)
    reg.register(FakeBackend)
    assert reg.names() == ["fake"]
    assert reg.get("fake") is reg.get("fake")
    with pytest.raises(UnknownBackend):
        reg.get("zzz")


def test_registry_entry_point_discovery() -> None:
    reg = BackendRegistry()
    assert "fake" in reg.names()
    assert isinstance(reg.get("fake"), FakeBackend)


async def test_explicit() -> None:
    r = make_router([Stub("a", ["verify.drc"]), Stub("b", ["verify.drc"])], {"verify": "a"})
    d = await r.route("verify.drc", "b")
    assert d.backend == "b" and d.source == "explicit"


async def test_default() -> None:
    r = make_router([Stub("a", ["verify.drc"]), Stub("b", ["verify.drc"])], {"verify": "b"})
    d = await r.route("verify.drc")
    assert d.backend == "b" and d.source == "default" and "project default" in d.explanation


async def test_fallback_first_capable_available() -> None:
    r = make_router(
        [
            Stub("a", ["layout.export_gds"]),
            Stub("b", ["verify.drc"], available=False),
            Stub("c", ["verify.drc"]),
        ]
    )
    d = await r.route("verify.drc")
    assert d.backend == "c" and d.source == "fallback"
    assert [c.backend for c in d.candidates] == ["a", "b", "c"]


async def test_default_unavailable_falls_back_with_note() -> None:
    r = make_router(
        [Stub("a", ["verify.drc"], available=False), Stub("b", ["verify.drc"])], {"verify": "a"}
    )
    d = await r.route("verify.drc")
    assert d.backend == "b" and "default 'a' rejected" in d.explanation


async def test_error_lists_candidates() -> None:
    r = make_router([Stub("a", ["layout.export_gds"]), Stub("b", ["verify.drc"], available=False)])
    with pytest.raises(RoutingError) as ei:
        await r.route("verify.drc")
    msg = str(ei.value)
    assert "a: does not support verify.drc" in msg and "b: unavailable" in msg


async def test_explicit_errors() -> None:
    r = make_router([Stub("a", ["layout.export_gds"])])
    with pytest.raises(RoutingError, match="not registered"):
        await r.route("verify.drc", "nope")
    with pytest.raises(RoutingError, match="does not support"):
        await r.route("verify.drc", "a")


async def test_defaults_resolve_by_domain_with_placing_and_routing() -> None:
    ops = ["layout.place", "layout.route", "layout.create_from_netlist"]
    a, b, c = Stub("a", ops), Stub("b", ops), Stub("c", ops)
    # the layout default covers every layout op (the existing key keeps working)
    r = make_router([a, b, c], {"layout": "b"})
    for op in ops:
        assert (await r.route(op)).backend == "b"
    # placing / routing defaults beat the layout default for their op only
    r = make_router([a, b, c], {"layout": "b", "placing": "c", "routing": "a"})
    assert (await r.route("layout.place")).backend == "c"
    assert (await r.route("layout.route")).backend == "a"
    assert (await r.route("layout.create_from_netlist")).backend == "b"
    d = await r.route("layout.place")
    assert d.source == "default" and "'placing'" in d.explanation
