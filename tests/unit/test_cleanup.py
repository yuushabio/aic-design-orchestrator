"""Deleting jobs: filters, in-use protection, dry run, the API and the CLI."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from aicdo.api import create_app
from aicdo.backends.core import CoreBackend
from aicdo.backends.fake import FakeBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.cli import runtime
from aicdo.cli.main import app as cli_app
from aicdo.cli.main import parse_older_than
from aicdo.core.cleanup import JobFilter, JobInUse, clear_jobs, delete_job, in_use_jobs
from aicdo.core.design import Design
from aicdo.core.engine import Engine
from aicdo.core.jobs import JobContext, JobState
from aicdo.core.project import Project
from aicdo.ir.artifact import Artifact
from aicdo.ir.layoutref import LayoutRef
from tests.conftest import make_engine

NETLIST = "* ota\n.subckt ota a b\nM1 a b 0 0 nm w=1u l=130n\nR1 a b 1k\n.ends\n"
V1 = "/api/v1"


def reg() -> BackendRegistry:
    r = BackendRegistry(discover=False)
    r.register(CoreBackend)
    r.register(FakeBackend)
    return r


async def ok(jc: JobContext) -> dict[str, Any]:
    (jc.run_dir / "out.gds").write_bytes(b"x" * 100)
    return {"ok": True}


async def bad(jc: JobContext) -> dict[str, Any]:
    return {"ok": False}


async def tagged(eng: Engine, design: str, stage: str, action: str = "a", good: bool = True) -> str:
    req = {"_stage": {"design": design, "stage": stage, "action": action}}
    job = eng.jobs.submit("x.op", "fake", req, ok if good else bad)
    await eng.jobs.wait(job.id)
    return job.id


def run_path(eng: Engine, job_id: str, name: str = "out.gds") -> str:
    return str(eng.jobs.runs_dir / job_id / name)


# ---------------------------------------------------------------- filters


async def test_filters_and_dry_run(tmp_path: Path, registry: BackendRegistry) -> None:
    eng = make_engine(tmp_path / "p", registry)
    eng.designs.create("d1", netlist_text=NETLIST)
    a = await tagged(eng, "d1", "cell")
    b = await tagged(eng, "d1", "placing", good=False)
    c = await tagged(eng, "d2", "cell")
    plain = eng.jobs.submit("verify.drc", "fake", {"layout_path": "x"}, ok)
    await eng.jobs.wait(plain.id)

    dry = clear_jobs(eng, JobFilter(), dry_run=True)
    assert dry.dry_run and set(dry.deleted) == {a, b, c, plain.id} and dry.bytes == 300
    assert all((eng.jobs.runs_dir / j).is_dir() for j in (a, b, c, plain.id))  # nothing went

    assert clear_jobs(eng, JobFilter(design="d1", stage="placing"), dry_run=True).deleted == [b]
    assert clear_jobs(eng, JobFilter(design="d1", action="a"), dry_run=True).deleted == [a, b]
    assert clear_jobs(eng, JobFilter(states=[JobState.FAILED]), dry_run=True).deleted == [b]
    assert clear_jobs(eng, JobFilter(ids=[c, "nope"]), dry_run=True).model_dump() == {
        "dry_run": True,
        "deleted": [c],
        "skipped": [{"id": "nope", "reason": "unknown job"}],
        "bytes": 100,
    }
    far = "2000-01-01T00:00:00+00:00"
    assert clear_jobs(eng, JobFilter(older_than=far), dry_run=True).deleted == []
    soon = "2999-01-01T00:00:00Z"
    assert len(clear_jobs(eng, JobFilter(older_than=soon), dry_run=True).deleted) == 4

    rep = clear_jobs(eng, JobFilter(states=[JobState.FAILED]))
    assert rep.deleted == [b] and rep.bytes == 0 and not (eng.jobs.runs_dir / b).exists()
    with pytest.raises(KeyError):
        eng.jobs.get(b)
    assert {j.id for j in eng.jobs.list()} == {a, c, plain.id}
    rep = clear_jobs(eng)  # everything finished
    assert set(rep.deleted) == {a, c, plain.id} and rep.bytes == 300
    assert eng.jobs.list() == []
    await eng.aclose()


async def test_design_filter_skips_jobs_of_an_earlier_design(
    tmp_path: Path, registry: BackendRegistry
) -> None:
    eng = make_engine(tmp_path / "p", registry)
    old = await tagged(eng, "d1", "cell")
    time.sleep(0.01)
    eng.designs.create("d1", netlist_text=NETLIST)
    new = await tagged(eng, "d1", "cell")
    assert clear_jobs(eng, JobFilter(design="d1"), dry_run=True).deleted == [new]
    eng.designs.delete("d1")  # the design is gone: all of its jobs are orphans
    assert clear_jobs(eng, JobFilter(design="d1"), dry_run=True).deleted == [old, new]
    await eng.aclose()


async def test_running_jobs_are_kept(tmp_path: Path, registry: BackendRegistry) -> None:
    import asyncio

    eng = make_engine(tmp_path / "p", registry)

    async def slow(jc: JobContext) -> dict[str, Any]:
        await asyncio.sleep(30)
        return {}

    job = eng.jobs.submit("x", "fake", {}, slow)
    await asyncio.sleep(0.05)
    rep = clear_jobs(eng)
    assert rep.deleted == [] and rep.skipped[0].reason == "still running"
    with pytest.raises(ValueError, match="running"):
        eng.jobs.delete(job.id)
    with pytest.raises(JobInUse, match="still running"):
        delete_job(eng, job.id)
    eng.jobs.cancel(job.id)
    await eng.jobs.wait(job.id)
    assert clear_jobs(eng).deleted == [job.id]
    await eng.aclose()


# ---------------------------------------------------------------- in-use protection


async def test_in_use_layout_last_job_and_inputs(tmp_path: Path) -> None:
    eng = make_engine(tmp_path / "p", reg())
    eng.designs.create("ota", netlist_text=NETLIST)
    cell = await eng.flow.run_stage("ota", "cell", backend="fake")
    await eng.jobs.wait(cell.id)
    place = await eng.flow.run_stage("ota", "placing", backend="fake")
    await eng.jobs.wait(place.id)
    d = eng.designs.get("ota")
    assert d.layout is not None and d.layout.path == run_path(eng, place.id, "place.gds")

    used = in_use_jobs(eng)
    assert used[place.id] == "in use by design ota: current layout (path)"
    assert used[cell.id] == "in use by design ota: last cell job"

    # history of the stage: an older placing run is free to go, the current one is not
    other = await eng.flow.run_stage("ota", "placing", backend="fake")
    await eng.jobs.wait(other.id)
    rep = clear_jobs(eng, JobFilter(design="ota", stage="placing"), dry_run=True)
    assert rep.deleted == [place.id]
    assert [s.model_dump() for s in rep.skipped] == [
        {"id": other.id, "reason": "in use by design ota: current layout (path)"}
    ]
    with pytest.raises(JobInUse, match="current layout"):
        delete_job(eng, other.id)
    assert delete_job(eng, place.id) > 0
    assert eng.designs.get("ota").layout is not None  # untouched
    assert Path(str(eng.designs.get("ota").layout.path)).is_file()  # type: ignore[union-attr]
    await eng.aclose()


async def test_in_use_run_dir_preview_device_lib_outputs_and_placement(
    tmp_path: Path, registry: BackendRegistry
) -> None:
    eng = make_engine(tmp_path / "p", registry)
    d = eng.designs.create("d", netlist_text=NETLIST)
    j_run = await tagged(eng, "d", "cell")
    j_prev = await tagged(eng, "d", "placing")
    j_lib = await tagged(eng, "d", "cell")
    j_out = await tagged(eng, "d", "verification")
    j_pl = await tagged(eng, "d", "placing")
    j_in = await tagged(eng, "d", "placing")
    j_route = await tagged(eng, "d", "routing")
    j_free = await tagged(eng, "d", "routing")
    (eng.jobs.runs_dir / j_in / "render").mkdir()
    (eng.jobs.runs_dir / j_in / "render" / "placement.json").write_text("{}")

    def edit(x: Design) -> None:
        x.layout = LayoutRef(
            kind="native",
            run_dir=run_path(eng, j_run, "native"),
            preview_path=run_path(eng, j_prev, "render/placed.gds"),
            device_lib=run_path(eng, j_lib, "device_lib.json"),
            cell="ota",
        )
        x.stage("verification").outputs = [
            Artifact(kind="drc_report", path=run_path(eng, j_out, "drc.rpt"))
        ]
        x.stage("routing").last_job = j_route
        x.stage("routing").params = {"placement_from": j_pl}

    await eng.designs.update("d", edit)
    job = eng.jobs.get(j_route)
    job.request["placement_path"] = run_path(eng, j_in, "render/placement.json")
    eng.jobs._persist(job)

    used = in_use_jobs(eng)
    assert used == {
        j_run: "in use by design d: current layout (run_dir)",
        j_prev: "in use by design d: current layout (preview_path)",
        j_lib: "in use by design d: current layout (device_lib)",
        j_out: "in use by design d: output of verification",
        j_pl: "in use by design d: placement source of routing",
        j_route: "in use by design d: last routing job",
        j_in: "in use by design d: placement_path of the last routing job",
    }
    rep = clear_jobs(eng, JobFilter(design="d"))
    assert rep.deleted == [j_free] and len(rep.skipped) == 7
    assert d.name == "d"
    await eng.aclose()


async def test_flow_parent_stays_while_a_child_is_in_use(tmp_path: Path) -> None:
    eng = make_engine(tmp_path / "p", reg())
    eng.designs.create("ota", netlist_text=NETLIST)
    parent = await eng.flow.run_flow(
        "ota", ["cell", "placing"], {"cell": "fake", "placing": "fake"}
    )
    parent = await eng.jobs.wait(parent.id)
    assert parent.state == JobState.SUCCEEDED
    kids = [str(e.data["job"]) for e in parent.events if e.kind == "child"]
    assert len(kids) == 2
    used = in_use_jobs(eng)
    assert used[kids[1]] == "in use by design ota: current layout (path)"
    assert used[parent.id] in {f"parent flow of in-use job {k}" for k in kids}
    assert clear_jobs(eng, dry_run=True).deleted == []
    # once the design no longer needs the children, the parent goes too
    eng.designs.delete("ota")
    rep = clear_jobs(eng, JobFilter(design="ota"))
    assert set(rep.deleted) == {parent.id, *kids} and rep.skipped == []
    await eng.aclose()


async def test_sync_drops_rows_deleted_elsewhere(tmp_path: Path, registry: BackendRegistry) -> None:
    eng = make_engine(tmp_path / "p", registry)
    jid = await tagged(eng, "d", "cell")
    other = Engine(Project.load(tmp_path / "p"), registry)  # a CLI next to the server
    assert other.jobs.get(jid).state == JobState.SUCCEEDED
    assert other.jobs.delete(jid) == 100
    assert [j.id for j in eng.jobs.list()] == []
    with pytest.raises(KeyError):
        eng.jobs.get(jid)
    await other.aclose()
    await eng.aclose()


# ---------------------------------------------------------------- API


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(make_engine(tmp_path / "p", reg()), token="t")) as c:
        c.headers["Authorization"] = "Bearer t"
        yield c


def wait(c: TestClient, job_id: str) -> dict[str, Any]:
    for _ in range(200):
        j: dict[str, Any] = c.get(f"{V1}/jobs/{job_id}").json()
        if j["state"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_api_delete_clear_and_in_use(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "ota", "netlist": NETLIST})
    cell = wait(
        client,
        client.post(f"{V1}/designs/ota/stages/cell/run", json={"backend": "fake"}).json()["id"],
    )
    p1 = wait(
        client,
        client.post(f"{V1}/designs/ota/stages/placing/run", json={"backend": "fake"}).json()["id"],
    )
    p2 = wait(
        client,
        client.post(f"{V1}/designs/ota/stages/placing/run", json={"backend": "fake"}).json()["id"],
    )
    failed = wait(
        client,
        client.post(f"{V1}/ops/netlist.import", json={"path": "/nonexistent.sp"}).json()["id"],
    )
    assert failed["state"] == "failed"

    act = {r["id"]: r for r in client.get(f"{V1}/jobs/activity").json()}
    assert act[p2["id"]]["state"] == "succeeded" and act[p2["id"]]["design"] == "ota"
    assert act[p2["id"]]["stage"] == "placing" and "events" not in act[p2["id"]]
    assert act[failed["id"]]["state"] == "failed" and act[failed["id"]]["design"] is None

    used = client.get(f"{V1}/jobs/in-use").json()
    assert used == {
        cell["id"]: "in use by design ota: last cell job",
        p2["id"]: "in use by design ota: current layout (path)",
    }
    r = client.delete(f"{V1}/jobs/{p2['id']}")
    assert r.status_code == 409 and "current layout" in r.json()["detail"]
    assert client.delete(f"{V1}/jobs/nope").status_code == 404

    dry = client.post(f"{V1}/jobs/clear", json={"dry_run": True}).json()
    assert set(dry["deleted"]) == {p1["id"], failed["id"]} and dry["dry_run"] is True
    assert {s["id"] for s in dry["skipped"]} == {cell["id"], p2["id"]}
    assert client.get(f"{V1}/jobs/{p1['id']}").status_code == 200  # a dry run deletes nothing

    r = client.post(f"{V1}/jobs/clear", json={"states": ["failed", "cancelled"]})
    assert r.json()["deleted"] == [failed["id"]]
    assert client.get(f"{V1}/jobs/{failed['id']}").status_code == 404

    r = client.delete(f"{V1}/jobs/{p1['id']}")
    assert r.status_code == 200 and r.json()["deleted"] == p1["id"] and r.json()["freed"] > 0
    assert client.get(f"{V1}/jobs/{p1['id']}").status_code == 404
    assert client.get(f"{V1}/designs/ota/layout/view").status_code != 404  # design intact
    assert (
        client.get(f"{V1}/designs/ota/renders", params={"stage": "placing"}).json()["backends"][0][
            "renders"
        ][0]["job"]
        == p2["id"]
    )

    assert client.post(f"{V1}/jobs/clear", json={"older_than": "yesterday"}).status_code == 422

    # token applies
    bare = TestClient(client.app)
    assert bare.post(f"{V1}/jobs/clear", json={"dry_run": True}).status_code == 401
    assert bare.delete(f"{V1}/jobs/{p2['id']}").status_code == 401


def test_api_delete_design_with_jobs(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "ota", "netlist": NETLIST})
    client.post(f"{V1}/designs", json={"name": "keep", "netlist": NETLIST})
    cell = wait(
        client,
        client.post(f"{V1}/designs/ota/stages/cell/run", json={"backend": "fake"}).json()["id"],
    )
    kept = wait(
        client,
        client.post(f"{V1}/designs/keep/stages/cell/run", json={"backend": "fake"}).json()["id"],
    )
    r = client.delete(f"{V1}/designs/ota", params={"jobs": "true"})
    assert r.status_code == 200
    assert r.json()["deleted"] == "ota" and r.json()["jobs"]["deleted"] == [cell["id"]]
    assert client.get(f"{V1}/jobs/{cell['id']}").status_code == 404
    assert client.get(f"{V1}/jobs/{kept['id']}").status_code == 200
    r = client.delete(f"{V1}/designs/keep")
    assert "jobs" not in r.json() and client.get(f"{V1}/jobs/{kept['id']}").status_code == 200


# ---------------------------------------------------------------- CLI

runner = CliRunner()


@pytest.fixture
def proj(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "aicdo.toml").write_text('pdk = "ihp-sg13g2"\n')
    monkeypatch.setattr(runtime, "make_engine", lambda r: Engine(Project.load(r), reg()))
    monkeypatch.delenv("AICDO_SERVER", raising=False)
    return root


def test_parse_older_than() -> None:
    from datetime import UTC, datetime, timedelta

    t = datetime.fromisoformat(parse_older_than("7d"))
    assert abs((datetime.now(UTC) - t) - timedelta(days=7)) < timedelta(seconds=5)
    assert parse_older_than("2026-01-02") == "2026-01-02T00:00:00+00:00"
    assert parse_older_than("2026-01-02T03:04:05Z") == "2026-01-02T03:04:05+00:00"
    from aicdo.cli.main import CliError

    with pytest.raises(CliError, match="neither"):
        parse_older_than("yesterday")


def test_cli_clear_and_rm(proj: Path, tmp_path: Path) -> None:
    base = ["--project", str(proj)]
    nl = tmp_path / "ota.sp"
    nl.write_text(NETLIST)
    assert (
        runner.invoke(cli_app, [*base, "design", "new", "ota", "--netlist", str(nl)]).exit_code == 0
    )
    assert (
        runner.invoke(cli_app, [*base, "stage", "run", "ota", "cell", "-b", "fake"]).exit_code == 0
    )
    assert (
        runner.invoke(cli_app, [*base, "stage", "run", "ota", "placing", "-b", "fake"]).exit_code
        == 0
    )
    assert (
        runner.invoke(cli_app, [*base, "stage", "run", "ota", "placing", "-b", "fake"]).exit_code
        == 0
    )
    r = runner.invoke(cli_app, [*base, "run", "netlist.import", "-p", "path=/nonexistent.sp"])
    assert r.exit_code == 1
    jobs = json.loads(runner.invoke(cli_app, [*base, "jobs", "--json"]).output)
    assert len(jobs) == 4
    ids = [j["id"] for j in jobs]
    cell, old_place, cur_place, failed = ids

    assert runner.invoke(cli_app, [*base, "jobs", "clear"]).exit_code == 2  # no filter
    r = runner.invoke(cli_app, [*base, "jobs", "clear", "--all", "--dry-run"])
    assert r.exit_code == 0, r.output
    assert "would delete 2 jobs" in r.output and old_place in r.output and failed in r.output
    assert f"{cur_place}: in use by design ota: current layout (path)" in r.output
    assert f"{cell}: in use by design ota: last cell job" in r.output
    assert len(json.loads(runner.invoke(cli_app, [*base, "jobs", "--json"]).output)) == 4

    r = runner.invoke(cli_app, [*base, "jobs", "clear", "--all"], input="n\n")
    assert r.exit_code == 1 and "aborted" in r.output
    assert len(json.loads(runner.invoke(cli_app, [*base, "jobs", "--json"]).output)) == 4

    r = runner.invoke(cli_app, [*base, "jobs", "clear", "--failed", "--yes"])
    assert r.exit_code == 0 and "deleted 1 job" in r.output and failed in r.output
    r = runner.invoke(cli_app, [*base, "jobs", "clear", "--older-than", "30d", "--yes"])
    assert r.exit_code == 0 and "nothing to delete" in r.output

    r = runner.invoke(cli_app, [*base, "jobs", "rm", cur_place])
    assert r.exit_code == 1 and "current layout" in r.output
    r = runner.invoke(cli_app, [*base, "jobs", "rm", old_place])
    assert r.exit_code == 0 and f"deleted {old_place}" in r.output
    assert runner.invoke(cli_app, [*base, "jobs", "rm", old_place]).exit_code == 1
    r = runner.invoke(
        cli_app, [*base, "jobs", "clear", "--design", "ota", "--stage", "placing"], input="y\n"
    )
    assert r.exit_code == 0 and "nothing to delete" in r.output  # the current one is kept
    assert (
        runner.invoke(cli_app, [*base, "jobs", "clear", "--all", "--yes", "--json"]).exit_code == 0
    )
    assert {
        j["id"] for j in json.loads(runner.invoke(cli_app, [*base, "jobs", "--json"]).output)
    } == {cell, cur_place}

    r = runner.invoke(cli_app, [*base, "design", "delete", "ota", "--jobs"])
    assert r.exit_code == 0 and "deleted ota" in r.output and "deleted 2 jobs" in r.output
    assert json.loads(runner.invoke(cli_app, [*base, "jobs", "--json"]).output) == []
