"""Render endpoints: render lists from the job store and cell creation on several backends."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from aicdo.api import create_app
from aicdo.core import runner
from aicdo.core.engine import Engine
from aicdo.core.jobs import Job, JobState
from aicdo.core.renders import snapshot_render
from tests.conftest import make_engine
from tests.unit.test_layoutview import FakeKLayout, reg

V1 = "/api/v1"


@pytest.fixture
def eng(tmp_path: Path) -> Engine:
    return make_engine(tmp_path / "p", reg())


@pytest.fixture
def client(eng: Engine) -> Iterator[TestClient]:
    with TestClient(create_app(eng)) as c:
        yield c


@pytest.fixture
def fake_klayout(monkeypatch: pytest.MonkeyPatch) -> FakeKLayout:
    fk = FakeKLayout()
    monkeypatch.setattr(runner, "run_tool", fk)
    return fk


_seq = [0]


def add_job(
    eng: Engine,
    op: str,
    backend: str,
    tag: dict[str, Any] | None,
    result: dict[str, Any],
    state: JobState = JobState.SUCCEEDED,
    request: dict[str, Any] | None = None,
) -> Job:
    _seq[0] += 1
    jid = f"{_seq[0]:05d}-t{_seq[0]:05d}"
    run = eng.jobs.runs_dir / jid
    run.mkdir(parents=True, exist_ok=True)
    req = dict(request or {})
    if tag:
        req["_stage"] = tag
    # after the design was created (older jobs belong to an earlier design with the same name)
    stamp = (datetime.now(UTC) + timedelta(milliseconds=_seq[0])).isoformat()
    job = Job(
        id=jid, op=op, backend=backend, request=req, state=state, run_dir=str(run), result=result,
        created_at=stamp, finished_at=stamp,
    )  # fmt: skip
    eng.jobs._jobs[jid] = job
    eng.jobs._persist(job, _seq[0])
    return job


def layout_result(gds: Path, metrics: dict[str, Any] | None = None) -> dict[str, Any]:
    ref: dict[str, Any] = {"kind": "gds", "path": str(gds), "cell": "TOP"}
    return {
        "ok": True,
        "layout": ref,
        "artifacts": [{"kind": "gds", "path": str(gds), "metadata": {"cell": "TOP"}}],
        "metrics": metrics or {},
    }


def test_renders_per_backend_newest_first(client: TestClient, eng: Engine, tmp_path: Path) -> None:
    eng.designs.create("d", pdk=None, top="TOP")
    eng.designs.create("other", pdk=None, top="TOP")
    shared = tmp_path / "shared"
    shared.mkdir()
    gds = shared / "placed.gds"
    gds.write_bytes(b"rows")
    tag = {"design": "d", "stage": "placing", "action": "place"}
    res1 = layout_result(gds, {"hpwl_um": 10.5, "bbox_area_um2": 200})
    j1 = add_job(eng, "layout.place", "native", tag, res1)
    snapshot_render(j1, res1)
    gds.write_bytes(b"anneal")  # a later run overwrites the shared file
    res2 = layout_result(gds, {"hpwl_um": 8.0})
    j2 = add_job(eng, "layout.place", "native", tag, res2)
    snapshot_render(j2, res2)
    add_job(eng, "layout.place", "aicl-copilot-studio", tag, layout_result(tmp_path / "missing.gds"))  # noqa: E501
    add_job(eng, "layout.place", "native", {**tag, "design": "other"}, layout_result(gds))
    add_job(eng, "layout.place", "native", tag, {"ok": False}, state=JobState.FAILED)
    add_job(eng, "layout.route", "native", {**tag, "stage": "routing"}, layout_result(gds))

    body = client.get(f"{V1}/designs/d/renders", params={"stage": "placing"}).json()
    assert body["design"] == "d" and body["stage"] == "placing"
    by = {b["backend"]: b["renders"] for b in body["backends"]}
    assert set(by) == {"native", "aicl-copilot-studio"}
    assert [r["job"] for r in by["native"]] == [j2.id, j1.id]  # newest first
    first = by["native"][0]
    assert first["metrics"]["hpwl_um"] == 8.0 and first["action"] == "place"
    assert first["snapshot"] is True and first["gds"] == "placed.gds" and first["viewable"] is True
    assert by["aicl-copilot-studio"][0]["viewable"] is False and by["aicl-copilot-studio"][0]["reason"]  # noqa: E501
    # the snapshot keeps each job's own file
    assert (Path(j1.run_dir) / "render" / "placed.gds").read_bytes() == b"rows"
    assert (Path(j2.run_dir) / "render" / "placed.gds").read_bytes() == b"anneal"


def test_renders_errors_and_untagged_cell_jobs(
    client: TestClient, eng: Engine, tmp_path: Path
) -> None:
    assert client.get(f"{V1}/designs/nope/renders", params={"stage": "cell"}).status_code == 404
    eng.designs.create("d", pdk=None, top="TOP")
    assert client.get(f"{V1}/designs/d/renders", params={"stage": "simulation"}).status_code == 422
    gds = tmp_path / "devices.gds"
    gds.write_bytes(b"x")
    j = add_job(
        eng, "layout.create_from_netlist", "native", None, layout_result(gds), request={"name": "d"}
    )
    body = client.get(f"{V1}/designs/d/renders", params={"stage": "cell"}).json()
    assert [r["job"] for b in body["backends"] for r in b["renders"]] == [j.id]
    assert (
        client.get(f"{V1}/designs/d/renders", params={"stage": "placing"}).json()["backends"] == []
    )


def test_render_view_uses_snapshot_and_nets(
    client: TestClient, eng: Engine, tmp_path: Path, fake_klayout: FakeKLayout
) -> None:
    eng.designs.create("d", pdk=None, top="TOP")
    shared = tmp_path / "shared"
    shared.mkdir()
    gds = shared / "routed.gds"
    gds.write_bytes(b"x")
    routing = shared / "routing.json"
    wire = {
        "net": "vdd",
        "layer": "Metal1",
        "points": [{"x": 0, "y": 0}, {"x": 90, "y": 0}],
        "width": 20,
    }
    routing.write_text(json.dumps({"wires": [wire], "vias": [], "unrouted": ["out"]}))
    res = layout_result(gds, {"unrouted": 1})
    res["artifacts"].append({"kind": "other", "path": str(routing), "metadata": {}})
    tag = {"design": "d", "stage": "routing", "action": "route"}
    j = add_job(eng, "layout.route", "native", tag, res)
    snapshot_render(j, res)
    gds.unlink()
    routing.write_text("{}")  # the shared files change or vanish; the snapshot stays
    r = client.get(f"{V1}/designs/d/renders/{j.id}/view")
    assert r.status_code == 200
    body = r.json()
    assert body["cell"] == "TOP" and body["nets"]["unrouted"] == ["out"]
    assert fake_klayout.calls and "render" in " ".join(fake_klayout.calls[0])
    assert client.get(f"{V1}/designs/d/renders/zzz/view").status_code == 404
    eng.designs.create("e", pdk=None, top="TOP")
    assert client.get(f"{V1}/designs/e/renders/{j.id}/view").status_code == 404  # not e's job


def test_render_drc_count(client: TestClient, eng: Engine, tmp_path: Path) -> None:
    eng.designs.create("d", pdk=None, top="TOP")
    gds = tmp_path / "routed.gds"
    gds.write_bytes(b"x")
    tag = {"design": "d", "stage": "routing", "action": "route"}
    j1 = add_job(eng, "layout.route", "native", tag, layout_result(gds))
    vtag = {"design": "d", "stage": "verification", "action": "drc"}
    add_job(
        eng,
        "verify.drc",
        "klayout",
        vtag,
        {"ok": True, "violations": 3},
        request={"layout_path": str(gds)},
    )
    j2 = add_job(eng, "layout.route", "native", tag, layout_result(gds))  # rewrote the same file
    path = f"{V1}/designs/d/renders"
    by = client.get(path, params={"stage": "routing"}).json()["backends"][0]["renders"]
    assert {r["job"]: r["drc"] for r in by} == {j1.id: 3, j2.id: None}


@pytest.mark.parametrize("dedicated_preview", [True, False])
def test_cell_render_preview_view(
    client: TestClient, eng: Engine, tmp_path: Path, fake_klayout: FakeKLayout,
    dedicated_preview: bool,
) -> None:
    """`preview=true` shows the cell job's own preview layout (what the design showed after the
    job) from the snapshot, even when the design's layout moved on."""
    eng.designs.create("d", pdk=None, top="TOP")
    shared = tmp_path / "shared"
    shared.mkdir()
    dev, prev = shared / "devices.gds", shared / "devices_preview.gds"
    dev.write_bytes(b"d")
    prev.write_bytes(b"p")
    res: dict[str, Any] = {
        "ok": True,
        "layout": {
            "kind": "native", "cell": "TOP", "backend": "native", "run_dir": str(shared),
            "preview_path": str(prev), "preview_cell": "TOP_devices",
        },
        "artifacts": [
            {"kind": "gds", "path": str(dev), "metadata": {}},
            {"kind": "gds", "path": str(prev), "metadata": {}},
        ],
    }  # fmt: skip
    if not dedicated_preview:
        res["layout"] = {
            "kind": "gds", "path": str(prev), "cell": "TOP_devices", "backend": "bag",
        }
    tag = {"design": "d", "stage": "cell", "action": "from_netlist"}
    j = add_job(eng, "layout.create_from_netlist", "native", tag, res)
    snapshot_render(j, res)
    prev.unlink()
    infos = client.get(f"{V1}/designs/d/renders", params={"stage": "cell"}).json()["backends"]
    assert infos[0]["renders"][0]["preview"] is True
    r = client.get(f"{V1}/designs/d/renders/{j.id}/view", params={"preview": "true"})
    assert r.status_code == 200
    assert str(fake_klayout.params[-1]).count("devices_preview.gds") == 1
    assert "TOP_devices" in str(fake_klayout.params[-1])
