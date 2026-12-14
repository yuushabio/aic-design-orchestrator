"""Create the cell on several backends without replacing the design's layout."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aicdo.api import create_app
from aicdo.core.engine import Engine
from aicdo.core.renders import cell_badges
from tests.conftest import make_engine
from tests.unit.test_layoutview import reg

V1 = "/api/v1"


@pytest.fixture
def eng(tmp_path: Path) -> Engine:
    return make_engine(tmp_path / "p", reg())


@pytest.fixture
def client(eng: Engine) -> Iterator[TestClient]:
    with TestClient(create_app(eng)) as c:
        yield c


def test_create_cell_on_backends_does_not_touch_the_design(client: TestClient, eng: Engine) -> None:
    eng.designs.create("d", pdk=None, top="TOP")
    client.put(f"{V1}/designs/d/netlist", json={"text": ".subckt TOP a b\nR1 a b 1k\n.ends TOP\n"})
    before = eng.designs.get("d").layout
    r = client.post(f"{V1}/designs/d/renders/cell", json={"backends": ["fake"]})
    assert r.status_code == 200, r.text
    parent = r.json()
    for _ in range(300):
        j = client.get(f"{V1}/jobs/{parent['id']}").json()
        if j["state"] in ("succeeded", "failed", "cancelled"):
            break
        time.sleep(0.02)
    assert j["state"] == "succeeded", j
    assert [(x["backend"], x["ok"]) for x in j["result"]["runs"]] == [("fake", True)]
    assert eng.designs.get("d").layout == before  # not applied
    body = client.get(f"{V1}/designs/d/renders", params={"stage": "cell"}).json()
    (render,) = [x for b in body["backends"] for x in b["renders"]]
    assert render["backend"] == "fake" and render["render_only"] is True
    assert render["current"] is False and render["viewable"] is True
    # the create ran in its own directory (out_dir)
    req = client.get(f"{V1}/jobs/{render['job']}").json()["request"]
    assert "renders/d/fake-" in req["out_dir"]


def test_create_cell_needs_a_netlist(client: TestClient, eng: Engine) -> None:
    eng.designs.create("d", pdk=None, top="TOP")
    assert client.post(f"{V1}/designs/d/renders/cell", json={}).status_code >= 400


def test_cell_badges_come_from_the_render_badges_feature() -> None:
    always = {"render_badges": [{"label": "mock PDK"}]}
    unless_ihp = {"render_badges": [{"label": "mock PDK", "unless_pdk": "ihp"}]}
    assert cell_badges(always, "ihp") == ["mock PDK"]
    assert cell_badges(unless_ihp, "ihp-sg13g2") == []
    assert cell_badges(unless_ihp, None) == ["mock PDK"]
    assert cell_badges({"render_badges": [{"label": "template cell"}]}, "sky130A") == [
        "template cell"
    ]
    assert cell_badges({}, "ihp-sg13g2") == []


def test_cell_catalogues(client: TestClient) -> None:
    # the fake backend lists none; the endpoint accepts kind=cell
    assert client.get(f"{V1}/backends/fake/algorithms", params={"kind": "cell"}).json() == []
    assert client.get(f"{V1}/backends/fake/algorithms", params={"kind": "bogus"}).status_code == 422


def test_a_recreated_design_does_not_inherit_the_old_designs_renders(
    client: TestClient, eng: Engine
) -> None:
    eng.designs.create("d", pdk=None, top="TOP")
    client.put(f"{V1}/designs/d/netlist", json={"text": ".subckt TOP a b\nR1 a b 1k\n.ends TOP\n"})
    r = client.post(f"{V1}/designs/d/renders/cell", json={"backends": ["fake"]})
    parent = r.json()
    for _ in range(300):
        if client.get(f"{V1}/jobs/{parent['id']}").json()["state"] == "succeeded":
            break
        time.sleep(0.02)
    body = client.get(f"{V1}/designs/d/renders", params={"stage": "cell"}).json()
    assert [x for b in body["backends"] for x in b["renders"]]
    # delete and create a design with the same name: the old cell is not this design's
    eng.designs.delete("d")
    time.sleep(0.01)
    eng.designs.create("d", pdk=None, top="TOP")
    body = client.get(f"{V1}/designs/d/renders", params={"stage": "cell"}).json()
    assert [x for b in body["backends"] for x in b["renders"]] == []


def test_magical_badge_is_for_the_mock_flow_only() -> None:
    from aicdo.backends.magical import MagicalBackend

    feats = MagicalBackend().capabilities()["layout.create_from_netlist"].features
    assert cell_badges(feats, "ihp-sg13g2") == [] and cell_badges(feats, "sky130A") == []
    assert cell_badges(feats, None) == ["mock PDK"]
    assert cell_badges({"render_badges": [{"label": "x", "unless_pdk": ["a", "b"]}]}, "b") == []
