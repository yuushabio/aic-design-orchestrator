"""POST/PUT/DELETE /api/v1/backends/{name}/templates: user generator templates over the API."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from aicdo.api import create_app
from aicdo.backends.bag import BagBackend
from aicdo.backends.core import CoreBackend
from aicdo.backends.registry import BackendRegistry
from tests.conftest import make_engine
from tests.unit.test_bag_template_dirs import make_home

URL = "/api/v1/backends/bag/templates"
PDK = {"pdk": "ihp-sg13g2"}
INV = "aicdo_bag_analog/inv_analog"


@pytest.fixture
def client(tmp_path: Path, registry: BackendRegistry) -> Iterator[TestClient]:
    registry.register(BagBackend)
    registry.register(CoreBackend)
    toml = f'[backends.bag]\nbag_home = "{make_home(tmp_path)}"\n'
    with TestClient(create_app(make_engine(tmp_path / "p", registry, toml))) as c:
        yield c


def listing(client: TestClient) -> dict[str, dict[str, Any]]:
    r = client.get(URL, params=PDK)
    assert r.status_code == 200
    return {f"{t['package']}/{t['label']}": t for t in r.json()["templates"]}


def test_list_has_source_and_default_user_dir(client: TestClient, tmp_path: Path) -> None:
    body = client.get(URL, params=PDK).json()
    assert body["user_template_dir"] == str((tmp_path / "p" / ".aicdo/templates/bag").resolve())
    inv = listing(client)[INV]
    assert inv["source"] == "bundled" and inv["readonly"] is True


def test_copy_save_delete_flow(client: TestClient) -> None:
    inv = listing(client)[INV]
    body = {"template": inv["name"], "name": "inv_left", "params": {"tap_side": "left"}, **PDK}
    r = client.post(URL, json=body)
    assert r.status_code == 201, r.text
    new = r.json()
    assert new["source"] == "user" and new["readonly"] is False
    assert new["params"]["tap_side"] == "left"
    assert listing(client)["user/inv_left"]["name"] == new["name"]

    r = client.put(URL, json={"template": new["name"], "params": {"tap_side": "right"}, **PDK})
    assert r.status_code == 200 and r.json()["params"]["tap_side"] == "right"

    r = client.delete(URL, params={"template": new["name"], **PDK})
    assert r.status_code == 204
    assert "user/inv_left" not in listing(client)


def test_errors(client: TestClient) -> None:
    inv = listing(client)[INV]
    assert client.put(URL, json={"template": inv["name"], "params": {}, **PDK}).status_code == 403
    assert client.delete(URL, params={"template": inv["name"], **PDK}).status_code == 403
    for bad in ("../x", "a/b", "", "x.yaml"):
        r = client.post(URL, json={"template": inv["name"], "name": bad, **PDK})
        assert r.status_code == 422, bad
    r = client.post(URL, json={"template": inv["name"], "name": "inv_analog", **PDK})
    assert r.status_code == 409 and "already exists" in r.json()["detail"]
    r = client.post(URL, json={"template": "/etc/passwd", "name": "z", **PDK})
    assert r.status_code == 404
    assert client.delete(URL, params={"template": "/etc/passwd", **PDK}).status_code == 404
    r = client.post("/api/v1/backends/nosuch/templates", json={"template": "a", "name": "b"})
    assert r.status_code == 404
    r = client.post("/api/v1/backends/core/templates", json={"template": "a", "name": "b"})
    assert r.status_code == 422 and "no user templates" in r.json()["detail"]
    assert client.put(URL, json={"template": inv["name"], "name": "q", **PDK}).status_code == 422


def test_config_sets_the_directory(tmp_path: Path, registry: BackendRegistry) -> None:
    registry.register(BagBackend)
    toml = f'[templates]\ndir = "shared"\n[backends.bag]\nbag_home = "{make_home(tmp_path)}"\n'
    with TestClient(create_app(make_engine(tmp_path / "p", registry, toml))) as c:
        got = c.get(URL, params=PDK).json()["user_template_dir"]
    assert got == str((tmp_path / "p" / "shared" / "bag").resolve())
