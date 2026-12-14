"""Plugins over the API, the Python client and the CLI (including generated templates)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from aicdo.api import create_app
from aicdo.backends.registry import BackendRegistry
from aicdo.cli import runtime
from aicdo.cli.main import app
from aicdo.client import AicdoClient
from aicdo.core.engine import Engine
from aicdo.core.project import Project
from aicdo.ir.cellspec import Constraints
from aicdo.ir.netlist import parse_spice
from aicdo.ir.physical import build_routing_problem
from aicdo.plugins import PluginContext, PluginRegistry
from aicdo.plugins.metrics import placement_metrics, routing_metrics
from aicdo.plugins.templates import render_template
from tests.conftest import make_engine
from tests.unit.conftest import run_server
from tests.unit.plugin_fixtures import placement, problem
from tests.unit.test_plugins import bump_mtime, write_plugin

runner = CliRunner()


@pytest.fixture(autouse=True)
def _no_entry_points(monkeypatch: pytest.MonkeyPatch) -> None:
    """Installed packages (ALIGN, native engine, ...) register plugins; list project ones only."""
    monkeypatch.setattr("aicdo.plugins.registry._entry_point_entries", lambda: [])


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path / "p"
    write_plugin(r / "plugins" / "mine.py", name="mine", version="1")
    (r / "plugins" / "broken.py").write_text("raise RuntimeError('nope')\n")
    return r


@pytest.fixture
def client(root: Path, registry: BackendRegistry) -> Iterator[TestClient]:
    with TestClient(create_app(make_engine(root, registry))) as c:
        yield c


# ---- API --------------------------------------------------------------------------------


def _own(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Without the reference plugins that ship as entry points."""
    return [r for r in rows if r["origin"] != "entry_point"]


def test_api_plugins_list_and_reload(client: TestClient, root: Path) -> None:
    rows = client.get("/api/v1/plugins").json()
    by = {r["name"]: r for r in rows}
    assert by["mine"]["kind"] == "placer" and by["mine"]["origin"] == "project_file"
    assert by["mine"]["version"] == "1" and by["mine"]["description"] == "file placer"
    assert by["mine"]["options_schema"]["properties"]["gap"]["type"] == "integer"
    assert by["mine"]["error"] is None
    assert "nope" in by["broken"]["error"]  # the broken file is listed, not fatal

    placers = client.get("/api/v1/plugins", params={"kind": "placer"}).json()
    assert [r["name"] for r in _own(placers)] == ["mine", "broken"]
    only = client.get("/api/v1/plugins", params={"kind": "constraint_finder"}).json()
    assert [r["name"] for r in _own(only)] == ["broken"]
    assert client.get("/api/v1/plugins", params={"kind": "nokind"}).status_code == 404

    write_plugin(root / "plugins" / "mine.py", name="mine", version="2")
    bump_mtime(root / "plugins" / "mine.py")
    write_plugin(root / "plugins" / "other.py", name="other")
    r = client.post("/api/v1/plugins/reload")
    assert r.status_code == 200
    got = {x["name"]: x for x in r.json()}
    assert got["mine"]["version"] == "2" and "other" in got


def test_api_plugins_needs_token(root: Path, registry: BackendRegistry) -> None:
    with TestClient(create_app(make_engine(root, registry), token="t")) as c:
        assert c.get("/api/v1/plugins").status_code == 401
        assert c.post("/api/v1/plugins/reload").status_code == 401
        h = {"Authorization": "Bearer t"}
        assert c.get("/api/v1/plugins", headers=h).status_code == 200


def test_api_stages_include_new_actions(client: TestClient) -> None:
    stages = {s["id"]: s for s in client.get("/api/v1/stages").json()}
    assert "analyze" in [a["id"] for a in stages["netlist"]["actions"]]
    d = client.post("/api/v1/designs", json={"name": "x"}).json()
    assert d["constraints"] is None


# ---- Python client ----------------------------------------------------------------------


def test_client_plugins(root: Path, registry: BackendRegistry, tmp_path: Path) -> None:
    from aicdo.client import AsyncAicdoClient

    with run_server(root, registry) as url:
        with AicdoClient(url) as c:
            infos = c.plugins("placer")
            assert "mine" in [i.name for i in infos]
            mine = next(i for i in infos if i.name == "mine")
            assert mine.origin == "project_file" and mine.options_schema
            assert any(i.error for i in infos)
            assert "mine" in [i.name for i in c.reload_plugins()]

        import asyncio

        async def go() -> list[str]:
            async with AsyncAicdoClient(url) as ac:
                await ac.reload_plugins()
                return [i.name for i in await ac.plugins("placer")]

        assert "mine" in asyncio.run(go())


# ---- CLI --------------------------------------------------------------------------------


@pytest.fixture
def proj(tmp_path: Path, registry: BackendRegistry, monkeypatch: pytest.MonkeyPatch) -> Path:
    r = tmp_path / "proj"
    r.mkdir()
    (r / "aicdo.toml").write_text('pdk = "ihp-sg13g2"\n')
    monkeypatch.setattr(runtime, "make_engine", lambda p: Engine(Project.load(p), registry))
    monkeypatch.delenv("AICDO_SERVER", raising=False)
    return r


def test_cli_plugins_list(proj: Path) -> None:
    write_plugin(proj / "plugins" / "mine.py", name="mine")
    (proj / "plugins" / "broken.py").write_text("raise RuntimeError('kaput')\n")
    base = ["--project", str(proj)]
    r = runner.invoke(app, [*base, "plugins", "list"])
    assert r.exit_code == 0, r.output
    assert "mine" in r.output and "project_file" in r.output and "kaput" in r.output
    r = runner.invoke(app, [*base, "plugins"])  # bare `plugins` lists too
    assert "mine" in r.output
    data = json.loads(runner.invoke(app, [*base, "plugins", "list", "--json"]).output)
    assert {d["name"] for d in _own(data)} == {"mine", "broken"}
    data = json.loads(
        runner.invoke(app, [*base, "plugins", "list", "--kind", "router", "--json"]).output
    )
    assert [d["name"] for d in _own(data)] == ["broken"]
    r = runner.invoke(app, [*base, "plugins", "reload", "--json"])
    assert r.exit_code == 0 and len(_own(json.loads(r.output))) == 2


@pytest.mark.parametrize("kind", ["placer", "router", "constraint_finder"])
def test_cli_plugin_new_loads(proj: Path, kind: str) -> None:
    base = ["--project", str(proj)]
    r = runner.invoke(app, [*base, "plugin", "new", kind, "my-plug"])
    assert r.exit_code == 0, r.output
    path = proj / "plugins" / "my_plug.py"
    assert path.is_file() and "my-plug" in path.read_text()
    again = runner.invoke(app, [*base, "plugin", "new", kind, "my-plug"])
    assert again.exit_code == 1 and "already exists" in again.output
    assert runner.invoke(app, [*base, "plugin", "new", kind, "my-plug", "--force"]).exit_code == 0
    r = runner.invoke(app, [*base, "plugins", "list", "--json"])
    rows = _own(json.loads(r.output))
    assert [(x["name"], x["kind"], x["error"]) for x in rows] == [("my-plug", kind, None)]


def test_cli_plugin_new_errors(proj: Path, tmp_path: Path) -> None:
    base = ["--project", str(proj)]
    assert "unknown kind" in runner.invoke(app, [*base, "plugin", "new", "magic", "x"]).output
    assert runner.invoke(app, [*base, "plugin", "new", "placer", "bad name!"]).exit_code == 1
    r = runner.invoke(app, ["--server", "http://x", "plugin", "new", "placer", "x"])
    assert r.exit_code == 1 and "local project" in r.output


def test_generated_placer_places_in_a_row(proj: Path) -> None:
    runner.invoke(app, ["--project", str(proj), "plugin", "new", "placer", "rowy"])
    reg = PluginRegistry(proj, entry_points_enabled=False)
    p = problem(3)
    out = reg.place("rowy", p, {"gap_um": 0.5}, PluginContext())
    xs = [pl.x for pl in out.placements]
    assert xs == [0, 1500, 3000] and {pl.y for pl in out.placements} == {0}
    m = placement_metrics(p, out)
    assert m.overlap_area == 0 and m.violations == []
    assert out.metrics["overlap_area"] == 0 and out.metrics["hpwl_um"] == m.hpwl_um
    # the options form comes from the schema
    info = next(i for i in reg.list_plugins() if i.name == "rowy")
    assert info.options_schema["properties"]["gap_um"]["default"] == 0.0


def test_generated_router_and_finder_run(proj: Path) -> None:
    base = ["--project", str(proj)]
    runner.invoke(app, [*base, "plugin", "new", "router", "starr"])
    runner.invoke(app, [*base, "plugin", "new", "constraint_finder", "samegate"])
    reg = PluginRegistry(proj, entry_points_enabled=False)
    p = problem(2)
    rp = build_routing_problem(p, placement(("a", 0, 0), ("b", 2000, 500)))
    routing = reg.route("starr", rp)
    assert routing.wires and routing.vias and routing.unrouted == []
    m = routing_metrics(rp, routing)
    assert m.total_wirelength > 0 and m.via_count == 2 and m.unrouted == []
    nl = parse_spice(
        ".subckt t a\nM1 d g s b nmos w=1u\nM2 d2 g s2 b nmos w=1u\nM3 x y z b nmos\n.ends\n"
    )
    found = reg.find("samegate", nl)
    assert isinstance(found, Constraints)
    assert [(s.a, s.b) for s in found.symmetry_pairs] == [("M1", "M2")]


def test_render_template_validation() -> None:
    with pytest.raises(KeyError):
        render_template("nope", "x")
    with pytest.raises(ValueError):
        render_template("placer", "1bad")
    assert "class MyThing(Placer)" in render_template("placer", "my_thing")


# ---- bench CLI ----------------------------------------------------------------------------


def test_cli_bench_empty_matrix(proj: Path, tmp_path: Path) -> None:
    out = tmp_path / "bench"
    r = runner.invoke(app, ["--project", str(proj), "bench", "--out", str(out)])
    assert r.exit_code == 0, r.output
    assert "empty matrix" in r.output
    assert (out / "bench.csv").read_text() == "design,placer,router,ok,runtime_s,error\n"
    assert "(no runs)" in (out / "bench.md").read_text()
    r = runner.invoke(app, ["--project", str(proj), "bench", "--json"])
    assert json.loads(r.output) == {"rows": []}


def test_cli_bench_no_native_engine_reports_errors(proj: Path, tmp_path: Path) -> None:
    runner.invoke(app, ["--project", str(proj), "design", "new", "d1"])
    write_plugin(proj / "plugins" / "mine.py", name="mine")
    out = tmp_path / "b"
    r = runner.invoke(
        app,
        [
            "--project",
            str(proj),
            "bench",
            "--placers",
            "mine",
            "--designs",
            "d1",
            "--out",
            str(out),
        ],
    )
    assert r.exit_code == 1, r.output  # the combination failed: no native engine exists yet
    csv = (out / "bench.csv").read_text().splitlines()
    assert len(csv) == 2 and csv[1].startswith("d1,mine,,False,")
    bad = runner.invoke(app, ["--project", str(proj), "bench", "--placer-opt", "nodot=1"])
    assert bad.exit_code == 1 and "NAME.key=value" in bad.output
