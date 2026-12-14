"""GET /api/v1/backends/{name}/templates: generator templates without a job, behind the token."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aicdo.api import create_app
from aicdo.backends.core import CoreBackend
from aicdo.backends.registry import BackendRegistry
from tests.conftest import make_engine


@pytest.fixture
def client(tmp_path: Path, registry: BackendRegistry) -> Iterator[TestClient]:
    registry.register(CoreBackend)  # a backend without generator.list_templates
    with TestClient(create_app(make_engine(tmp_path / "p", registry))) as c:
        yield c


def test_templates_of_a_generator_backend(client: TestClient) -> None:
    r = client.get("/api/v1/backends/fake/templates", params={"pdk": "any"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] and [t["name"] for t in body["templates"]] == ["fake_ota"]
    assert {"package", "label", "params", "schematic_only"} <= set(body["templates"][0])


def test_templates_of_other_backends(client: TestClient) -> None:
    r = client.get("/api/v1/backends/core/templates")
    assert r.status_code == 200 and r.json()["templates"] == []
    assert "no generator templates" in r.json()["messages"][0]
    assert client.get("/api/v1/backends/nosuch/templates").status_code == 404


def test_result_says_whether_templates_are_required_and_files(client: TestClient) -> None:
    """The result carries `template_driven` and `template_files` (false / empty by default), so
    the web knows whether to show the picker without templates and whether a file can be browsed."""
    body = client.get("/api/v1/backends/fake/templates").json()
    assert body["template_driven"] is False and body["template_files"] == []
    assert body["templates"][0]["path"] == ""
    body = client.get("/api/v1/backends/core/templates").json()
    assert body["template_driven"] is False and body["template_files"] == []


def test_template_driven_flag_of_stage_backends() -> None:
    """From template is template-driven on any backend that lists templates; Cell creation only
    on a backend that requires the `template` option (BAG)."""
    from aicdo.backends.bag import BagBackend
    from aicdo.backends.fake import FakeBackend
    from aicdo.core.stages import template_driven

    assert template_driven(BagBackend(), "netlist.from_template")
    assert template_driven(BagBackend(), "layout.create_from_netlist")
    assert template_driven(FakeBackend(), "netlist.from_template")
    assert not template_driven(FakeBackend(), "layout.create_from_netlist")
    assert not template_driven(CoreBackend(), "netlist.from_template")
    assert not template_driven(BagBackend(), "layout.place")


def test_templates_require_the_token(tmp_path: Path, registry: BackendRegistry) -> None:
    with TestClient(create_app(make_engine(tmp_path / "t", registry), token="tok")) as c:
        assert c.get("/api/v1/backends/fake/templates").status_code == 401
        ok = c.get("/api/v1/backends/fake/templates", headers={"Authorization": "Bearer tok"})
        assert ok.status_code == 200


def test_backend_list_carries_title_and_derived_domains(client: TestClient) -> None:
    rows = {b["name"]: b for b in client.get("/api/v1/backends").json()}
    assert rows["core"]["title"] == "aicdo core"
    assert rows["fake"]["title"] == "Fake (tests)"
    assert {"placing", "routing"} <= set(rows["fake"]["domains"])
