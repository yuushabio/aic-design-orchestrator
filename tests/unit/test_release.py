"""layout.release: the API endpoint, the client method and the best-effort release on delete."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aicdo.api import create_app
from aicdo.backends.base import Backend, BackendContext, CapabilityInfo, ProbeResult
from aicdo.backends.core import CoreBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.client import AicdoClient
from aicdo.core.engine import Engine
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import ReleaseRequest
from tests.conftest import make_engine

V1 = "/api/v1"
RELEASED: list[str] = []


class SessionBackend(Backend):
    name = "aicl-copilot-studio"

    def capabilities(self) -> dict[str, CapabilityInfo]:
        return {"layout.release": CapabilityInfo()}

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        return ProbeResult(available=True)

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        assert isinstance(request, ReleaseRequest)
        RELEASED.append(request.layout.canvas or "")
        return OpResult(messages=["closed"])


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    RELEASED.clear()
    reg = BackendRegistry(discover=False)
    reg.register(CoreBackend)
    reg.register(SessionBackend)
    with TestClient(create_app(make_engine(tmp_path / "p", reg))) as c:
        yield c


def engine(client: TestClient) -> Engine:
    eng: Engine = client.app.state.engine  # type: ignore[attr-defined]
    return eng


def with_session(client: TestClient, backend: str = "aicl-copilot-studio") -> None:
    assert client.post(f"{V1}/designs", json={"name": "ota"}).status_code == 200
    d = engine(client).designs.get("ota")
    d.layout = LayoutRef(kind="session", backend=backend, canvas="aicdo_ota")
    engine(client).designs.save(d)


def test_release_endpoint_clears_layout(client: TestClient) -> None:
    with_session(client)
    r = client.post(f"{V1}/designs/ota/release")
    assert r.status_code == 200 and r.json()["layout"] is None
    assert RELEASED == ["aicdo_ota"]
    assert client.get(f"{V1}/designs/ota").json()["layout"] is None


def test_release_without_session_is_409(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "bare"})
    assert client.post(f"{V1}/designs/bare/release").status_code == 409
    assert client.post(f"{V1}/designs/nope/release").status_code == 404


def test_delete_releases_session_best_effort(client: TestClient) -> None:
    with_session(client)
    assert client.delete(f"{V1}/designs/ota").status_code == 200
    assert RELEASED == ["aicdo_ota"]


def test_delete_succeeds_when_release_fails(client: TestClient) -> None:
    with_session(client, backend="missing")
    assert client.delete(f"{V1}/designs/ota").status_code == 200
    assert RELEASED == []
    assert client.get(f"{V1}/designs/ota").status_code == 404


def test_client_release_method(client: TestClient) -> None:
    with_session(client)
    c = AicdoClient("http://testserver", transport=client._transport)
    assert c.release_design("ota").layout is None
    assert RELEASED == ["aicdo_ota"]
