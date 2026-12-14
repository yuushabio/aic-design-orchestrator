"""CLI (`routers list`, `--router`) and API surfaces of the router / placer list."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from aicdo.api import create_app
from aicdo.backends.registry import BackendRegistry
from aicdo.cli import runtime
from aicdo.cli.main import app
from aicdo.core.engine import Engine
from aicdo.core.project import Project
from tests.conftest import make_engine
from tests.unit.test_algolist import NETLIST, _Host, _Kernel

runner = CliRunner()


def _P(proj: Path) -> list[str]:
    return ["--project", str(proj)]


def _registry() -> BackendRegistry:
    reg = BackendRegistry(discover=False)
    reg.register(_Host)
    reg.register(_Kernel)
    return reg


@pytest.fixture
def proj(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "aicdo.toml").write_text('pdk = "ihp-sg13g2"\n')
    reg = _registry()
    monkeypatch.setattr(runtime, "make_engine", lambda r: Engine(Project.load(r), reg))
    monkeypatch.delenv("AICDO_SERVER", raising=False)
    return root


def test_routers_list_and_placers_list(proj: Path) -> None:
    r = runner.invoke(app, [*_P(proj), "routers", "list", "--json"])
    assert r.exit_code == 0, r.output
    rows = json.loads(r.output)
    ids = [x["id"] for x in rows]
    assert "maze" in ids and "ATLAS_ROUTER@kern" in ids
    atlas = next(x for x in rows if x["id"] == "ATLAS_ROUTER@kern")
    assert atlas["provider"] == "kern" and atlas["backend"] == "kern" and atlas["kind"] == "engine"
    r = runner.invoke(app, [*_P(proj), "placers", "list"])
    assert r.exit_code == 0 and "rows" in r.output and "RCA" in r.output
    r = runner.invoke(app, [*_P(proj), "routers", "list", "--show", "atlas@kern"])
    assert r.exit_code == 0 and "ATLAS_ROUTER@kern" in r.output


def test_stage_run_resolves_router_ids(proj: Path) -> None:
    (proj / "a.sp").write_text(NETLIST)
    runner.invoke(app, [*_P(proj), "design", "new", "a", "--netlist", str(proj / "a.sp")])
    r = runner.invoke(app, [*_P(proj), "stage", "run", "a", "routing", "--router", "nope"])
    assert r.exit_code == 1 and "no placer or router 'nope'" in r.output
    r = runner.invoke(
        app, [*_P(proj), "stage", "run", "a", "routing", "--router", "maze", "-b", "kern"]
    )
    assert r.exit_code == 1 and "runs on host, not kern" in r.output
    r = runner.invoke(app, [*_P(proj), "stage", "run", "a", "placing", "--router", "maze"])
    assert r.exit_code == 1 and "--placer belongs to the placing stage" in r.output


def test_api_returns_providers_and_entries(tmp_path: Path) -> None:
    eng = make_engine(tmp_path / "p", _registry())
    eng.designs.create("a", pdk="ihp-sg13g2", netlist_text=NETLIST)
    c = TestClient(create_app(eng))
    body = c.get("/api/v1/designs/a/stages/routing/algorithms").json()
    assert [p["id"] for p in body["providers"]][:2] == ["aicdo", "kern"] or {
        p["id"] for p in body["providers"]
    } >= {"aicdo", "kern"}
    maze = next(e for e in body["entries"] if e["id"] == "maze")
    assert set(maze) >= {
        "id", "title", "group", "kind", "backend", "host", "provider", "provider_title",
        "available", "reason", "compatible", "compat_reason", "options_schema",
    }  # fmt: skip
    assert maze["kind"] == "plugin" and maze["backend"] == "host" and maze["host"] == "Host engine"
    free = c.get("/api/v1/stages/placing/algorithms").json()
    assert {e["id"] for e in free["entries"]} >= {"rows", "RCA_PLACER@kern"}
    assert c.get("/api/v1/stages/nope/algorithms").status_code == 404


async def test_bench_resolves_ids_to_backends(tmp_path: Path) -> None:
    from aicdo.cli.runtime import LocalRuntime
    from aicdo.plugins.benchflow import BenchStageError, resolve_bench_ids

    rt = LocalRuntime(make_engine(tmp_path / "p", _registry()))
    got = await resolve_bench_ids(rt, ["rows", "rca@kern"], ["maze", "atlas@kern"])
    assert got[("placing", "rows")] == ("host", "rows")
    assert got[("placing", "rca@kern")] == ("kern", "RCA_PLACER")
    assert got[("routing", "maze")] == ("host", "maze")
    assert got[("routing", "atlas@kern")] == ("kern", "ATLAS_ROUTER")
    forced = await resolve_bench_ids(rt, ["rows"], [], "other")  # --backend: plugins only
    assert forced[("placing", "rows")] == ("other", "rows")
    with pytest.raises(BenchStageError, match="unavailable"):
        await resolve_bench_ids(rt, [], ["bad"])
    # an id no list has stays unresolved: its cases fail (see run_case)
    assert ("routing", "nope") not in await resolve_bench_ids(rt, [], ["nope"])
