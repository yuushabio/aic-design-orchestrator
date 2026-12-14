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
from aicdo.client import AicdoClient, AicdoClientError, AsyncAicdoClient
from aicdo.core.engine import Engine
from aicdo.core.project import Project
from aicdo.ir.constraint_schema import constraint_fields
from tests.conftest import make_engine

NETLIST = "* ota\n.subckt ota a b\nM1 a b 0 0 nm w=1u l=130n ; pair\nR1 a b 1k\n.ends\n"
V1 = "/api/v1"


def reg() -> BackendRegistry:
    r = BackendRegistry(discover=False)
    r.register(CoreBackend)
    r.register(FakeBackend)
    r.register(FakeBackend, name="aicl-copilot-studio")
    return r


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(make_engine(tmp_path / "p", reg()))) as c:
        yield c


def wait(c: TestClient, job_id: str) -> dict[str, Any]:
    for _ in range(200):
        j: dict[str, Any] = c.get(f"{V1}/jobs/{job_id}").json()
        if j["state"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_design_crud(client: TestClient) -> None:
    r = client.post(f"{V1}/designs", json={"name": "ota", "netlist": NETLIST})
    assert r.status_code == 200
    d = r.json()
    assert d["name"] == "ota" and d["netlist"] == "netlist.sp" and d["top"] == "ota"
    assert client.post(f"{V1}/designs", json={"name": "ota"}).status_code == 409
    assert client.post(f"{V1}/designs", json={"name": "../x"}).status_code == 422
    assert [x["name"] for x in client.get(f"{V1}/designs").json()] == ["ota"]
    assert client.get(f"{V1}/designs/ota").json()["name"] == "ota"
    assert client.get(f"{V1}/designs/nope").status_code == 404
    assert client.delete(f"{V1}/designs/ota").json() == {"deleted": "ota"}
    assert client.delete(f"{V1}/designs/ota").status_code == 404


def test_netlist_put_get_and_patch(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "ota"})
    assert client.get(f"{V1}/designs/ota/netlist").json()["text"] == ""
    r = client.put(f"{V1}/designs/ota/netlist", json={"text": NETLIST + "R1 x\nQ\n"})
    body = r.json()
    assert r.status_code == 200 and body["text"].startswith("* ota")
    assert any(d["line"] == 6 and d["severity"] == "error" for d in body["diagnostics"])
    assert [row["name"] for row in body["devices"]] == ["M1", "R1"]
    assert body["devices"][0]["scope"] == "ota" and body["devices"][0]["line"] == 3

    r = client.patch(f"{V1}/designs/ota/netlist/devices/M1", json={"params": {"w": 2e-6, "nf": 2}})
    assert r.status_code == 200
    assert "M1 a b 0 0 nm w=2u l=130n nf=2 ; pair" in r.json()["text"]
    on_disk = client.get(f"{V1}/designs/ota/netlist").json()["text"]
    assert on_disk == r.json()["text"] and "* ota" in on_disk
    assert client.patch(f"{V1}/designs/ota/netlist/devices/ZZ", json={}).status_code == 404
    bad = client.patch(f"{V1}/designs/ota/netlist/devices/R1", json={"terminals": ["a"]})
    assert bad.status_code == 422
    assert client.put(f"{V1}/designs/nope/netlist", json={"text": ""}).status_code == 404


def test_design_data_sidecar(client: TestClient, tmp_path: Path) -> None:
    """GET/PUT/DELETE /designs/{name}/data/{key}: a JSON file per key (the schematic layout)."""
    client.post(f"{V1}/designs", json={"name": "ota", "top": "ota"})
    none = client.get(f"{V1}/designs/ota/data/schematic_layout")
    assert none.status_code == 200 and none.json() is None  # no file yet: null, not an error
    layout = {"version": 1, "scopes": {"ota": {"devices": {"XM1": {"x": 10, "y": 20}}}}}
    r = client.put(f"{V1}/designs/ota/data/schematic_layout", json=layout)
    assert r.status_code == 200 and r.json() == layout
    assert client.get(f"{V1}/designs/ota/data/schematic_layout").json() == layout
    on_disk = tmp_path / "p" / ".aicdo" / "designs" / "ota" / "data" / "schematic_layout.json"
    assert json.loads(on_disk.read_text()) == layout
    assert client.get(f"{V1}/designs/ota/data/..%2Fdesign").status_code in (404, 422)
    assert client.put(f"{V1}/designs/ota/data/.hidden", json={}).status_code == 422
    assert client.get(f"{V1}/designs/nope/data/schematic_layout").status_code == 404
    assert client.delete(f"{V1}/designs/ota/data/schematic_layout").json() == {
        "deleted": "schematic_layout"
    }
    assert client.get(f"{V1}/designs/ota/data/schematic_layout").json() is None


def test_upload_and_files(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "ota", "top": "ota"})
    r = client.post(
        f"{V1}/designs/ota/files",
        files={"file": ("my.sp", NETLIST.encode())},
        data={"role": "netlist"},
    )
    assert r.status_code == 200 and r.json()["netlist"]["devices"][0]["name"] == "M1"
    assert r.json()["design"]["netlist"] == "netlist.sp"
    g = client.post(
        f"{V1}/designs/ota/files",
        files={"file": ("lay.gds", b"GDSBYTES")},
        data={"role": "gds", "cell": "ota"},
    )
    assert g.status_code == 200 and g.json()["design"]["layout"]["kind"] == "gds"
    assert g.json()["design"]["stages"]["cell"]["status"] == "done"
    names = {f["name"] for f in client.get(f"{V1}/designs/ota/files").json()}
    assert names == {"netlist.sp", "my.sp", "lay.gds"} or "lay.gds" in names
    assert client.get(f"{V1}/designs/ota/files/lay.gds").content == b"GDSBYTES"
    assert client.get(f"{V1}/designs/ota/files/missing").status_code == 404
    bad = client.post(
        f"{V1}/designs/ota/files", files={"file": ("x", b"1")}, data={"role": "weird"}
    )
    assert bad.status_code == 422


def test_file_traversal(client: TestClient, tmp_path: Path) -> None:
    client.post(f"{V1}/designs", json={"name": "ota", "netlist": NETLIST})
    for evil in ("../design.json", "..%2fdesign.json", "%2e%2e/design.json", "/etc/passwd"):
        r = client.get(f"{V1}/designs/ota/files/{evil}")
        assert r.status_code in (400, 404), evil
        assert "netlist" not in r.text or r.status_code == 404
    # a hostile upload name is reduced to its basename or refused, never written outside files/
    r = client.post(f"{V1}/designs/ota/files", files={"file": ("../../../evil.txt", b"x")})
    assert r.status_code == 200 and r.json()["name"] == "evil.txt"
    assert not (tmp_path / "p" / "evil.txt").exists()
    (tmp_path / "p" / ".aicdo" / "designs" / "ota" / "files" / "link").symlink_to("/etc/hostname")
    assert client.get(f"{V1}/designs/ota/files/link").status_code == 400


def test_stage_backends_endpoint(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "ota", "netlist": NETLIST})
    plain = client.get(f"{V1}/designs/ota/stages/routing/backends").json()
    assert {b["backend"] for b in plain} >= {"fake", "aicl-copilot-studio"}
    handoff = client.get(
        f"{V1}/designs/ota/stages/routing/backends", params={"placement_from": "current"}
    ).json()
    assert handoff and all(not b["ok"] for b in handoff)
    assert any("no placing job" in b["reason"] for b in handoff)
    assert client.get(f"{V1}/designs/ota/stages/zzz/backends").status_code == 404
    assert client.get(f"{V1}/designs/nope/stages/routing/backends").status_code == 404


def test_stages_and_run(client: TestClient) -> None:
    defs = client.get(f"{V1}/stages").json()
    assert [s["id"] for s in defs] == [
        "netlist", "cell", "placing", "routing", "verification", "simulation", "generation",
    ]  # fmt: skip
    client.post(f"{V1}/designs", json={"name": "ota", "netlist": NETLIST})
    st = {s["id"]: s for s in client.get(f"{V1}/designs/ota/stages").json()}
    cell = st["cell"]["actions"][0]
    assert cell["id"] == "from_netlist" and cell["missing_inputs"] == []
    assert {b["backend"] for b in cell["backends"] if b["ok"]} == {"fake", "aicl-copilot-studio"}
    assert st["placing"]["actions"][0]["missing_inputs"] == ["layout"]

    r = client.post(f"{V1}/designs/ota/stages/cell/run", json={"backend": "fake"})
    assert r.status_code == 200
    job = wait(client, r.json()["id"])
    assert job["state"] == "succeeded" and job["op"] == "layout.create_from_netlist"
    d = client.get(f"{V1}/designs/ota").json()
    assert d["layout"]["kind"] == "gds" and d["stages"]["cell"]["status"] == "done"

    assert client.post(f"{V1}/designs/ota/stages/zzz/run", json={}).status_code == 404
    assert (
        client.post(f"{V1}/designs/ota/stages/cell/run", json={"action": "zzz"}).status_code == 404
    )
    assert (
        client.post(f"{V1}/designs/ota/stages/cell/run", json={"backend": "core"}).status_code
        == 409
    )
    assert client.post(f"{V1}/designs/nope/stages/cell/run", json={}).status_code == 404
    # no body at all runs the default action on a routed backend
    nb = client.post(f"{V1}/designs/ota/stages/placing/run")
    assert nb.status_code == 200 and wait(client, nb.json()["id"])["state"] == "succeeded"


def test_flow_endpoint(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "ota", "netlist": NETLIST})
    r = client.post(
        f"{V1}/designs/ota/flow",
        json={"stages": ["cell", "placing", "routing", "verification:drc"]},
    )
    assert r.status_code == 200 and r.json()["op"] == "flow.run"
    job = wait(client, r.json()["id"])
    assert job["state"] == "succeeded"
    assert [s["stage"] for s in job["result"]["stages"]] == [
        "cell", "placing", "routing", "verification",
    ]  # fmt: skip
    children = [e["data"]["job"] for e in job["events"] if e["kind"] == "child"]
    assert len(children) == 4
    assert client.post(f"{V1}/designs/ota/flow", json={"stages": ["nope"]}).status_code == 404
    jobs = client.get(f"{V1}/jobs").json()
    assert {j["backend"] for j in jobs} >= {"flow", "aicl-copilot-studio"}


def test_backends_expose_capabilities(client: TestClient) -> None:
    b = {x["name"]: x for x in client.get(f"{V1}/backends").json()}
    assert b["core"]["capabilities"]["netlist.check"]["features"] == {"diagnostics": True}
    assert "note" in b["fake"]["capabilities"]["sim.run"]


def test_token_protects_designs(tmp_path: Path) -> None:
    app = create_app(make_engine(tmp_path / "p", reg()), token="t")
    with TestClient(app) as c:
        assert c.get(f"{V1}/designs").status_code == 401
        assert c.get(f"{V1}/designs", headers={"Authorization": "Bearer t"}).status_code == 200


# ---------------------------------------------------------------- python client


def test_sync_client_designs(tmp_path: Path) -> None:
    from tests.unit.conftest import run_server

    with run_server(tmp_path / "srv", reg()) as url, AicdoClient(url) as c:
        d = c.create_design("ota", netlist=NETLIST)
        assert d.top == "ota" and [x.name for x in c.designs()] == ["ota"]
        assert c.netlist("ota").devices[0].name == "M1"
        ns = c.put_netlist("ota", NETLIST.replace("1k", "2k"))
        assert "R1 a b 2k" in ns.text
        ns = c.patch_device("ota", "R1", {"params": {"value": 5000.0}})
        assert "R1 a b 5k" in ns.text
        f = tmp_path / "in.gds"
        f.write_bytes(b"abc")
        up2 = c.upload_file("ota", f, role="gds", cell="ota")
        assert up2.design.layout is not None
        assert c.download_design_file("ota", "in.gds") == b"abc"
        assert {x.name for x in c.design_files("ota")} >= {"in.gds", "netlist.sp"}
        assert [s.id for s in c.stage_defs()][0] == "netlist"
        stages = c.design_stages("ota")
        assert stages[0].actions[0].id == "edit"
        job = c.run_stage("ota", "verification", backend="fake")
        assert [e.data for e in c.events(job.id)][-1] == {"state": "succeeded"}
        flow = c.run_flow("ota", ["verification"])
        assert flow.op == "flow.run"
        list(c.events(flow.id))
        assert c.job(flow.id).state.value == "succeeded"
        with pytest.raises(AicdoClientError) as ei:
            c.run_stage("ota", "nope")
        assert ei.value.status == 404
        c.delete_design("ota")
        assert c.designs() == []


async def test_async_client_designs(tmp_path: Path) -> None:
    from tests.unit.conftest import run_server

    with run_server(tmp_path / "srv", reg()) as url:
        async with AsyncAicdoClient(url) as c:
            await c.create_design("ota", netlist=NETLIST)
            assert (await c.design("ota")).name == "ota"
            assert "R1 a b 3k" in (await c.put_netlist("ota", NETLIST.replace("1k", "3k"))).text
            job = await c.run_stage("ota", "cell", backend="fake")
            events = [e async for e in c.events(job.id)]
            assert events[-1].data == {"state": "succeeded"}
            flow = await c.run_flow("ota", ["placing"])
            _ = [e async for e in c.events(flow.id)]
            assert (await c.job(flow.id)).result is not None
            assert len(await c.design_stages("ota")) == 7
            assert len(await c.stage_defs()) == 7
            await c.delete_design("ota")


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


def test_cli_design_stage_flow(proj: Path, tmp_path: Path) -> None:
    base = ["--project", str(proj)]
    nl = tmp_path / "ota.sp"
    nl.write_text(NETLIST)
    r = runner.invoke(cli_app, [*base, "design", "new", "ota", "--netlist", str(nl)])
    assert r.exit_code == 0, r.output
    assert "ota" in r.output and "netlist.sp" in r.output
    assert runner.invoke(cli_app, [*base, "design", "new", "ota"]).exit_code == 1
    assert "ota" in runner.invoke(cli_app, [*base, "design", "list"]).output
    assert "ota" in runner.invoke(cli_app, [*base, "design"]).output  # bare group lists
    shown = json.loads(runner.invoke(cli_app, [*base, "design", "show", "ota", "--json"]).output)
    assert shown["top"] == "ota" and shown["pdk"] == "ihp-sg13g2"

    r = runner.invoke(cli_app, [*base, "stage", "run", "ota", "netlist"])
    assert r.exit_code == 0, r.output
    assert "netlist.check" in r.output
    r = runner.invoke(cli_app, [*base, "stage", "run", "ota", "cell", "-b", "fake"])
    assert r.exit_code == 0 and "layout.create_from_netlist" in r.output
    r = runner.invoke(cli_app, [*base, "stage", "run", "ota", "placing", "-b", "core"])
    assert r.exit_code == 1 and "core" in r.output

    r = runner.invoke(
        cli_app,
        [*base, "flow", "run", "ota", "--stages", "cell,placing,routing", "-b", "cell=fake"],
    )
    assert r.exit_code == 0, r.output
    assert "flow.run" in r.output and "-> job" in r.output
    r = runner.invoke(cli_app, [*base, "flow", "run", "ota", "-s", "nope"])
    assert r.exit_code == 1 and "unknown stage" in r.output
    d = json.loads(runner.invoke(cli_app, [*base, "design", "show", "ota", "--json"]).output)
    assert d["stages"]["routing"]["status"] == "done"

    assert runner.invoke(cli_app, [*base, "design", "delete", "ota"]).exit_code == 0
    assert runner.invoke(cli_app, [*base, "design", "show", "ota"]).exit_code == 1


def test_preview_endpoint_needs_a_layout(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "ota", "netlist": NETLIST})
    r = client.post(f"{V1}/designs/ota/preview")
    assert r.status_code == 409
    assert client.post(f"{V1}/designs/nope/preview").status_code == 404


def test_put_constraints_saves_validates_and_clears(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "ota", "netlist": NETLIST})
    group = {"name": "dp", "devices": ["M1", "R1"], "style": "linear", "path": "x1"}
    r = client.put(f"{V1}/designs/ota/constraints", json={"matching_groups": [group]})
    assert r.status_code == 200
    assert r.json()["constraints"]["matching_groups"] == [group]
    assert client.get(f"{V1}/designs/ota").json()["constraints"]["matching_groups"] == [group]
    bad = client.put(
        f"{V1}/designs/ota/constraints",
        json={"matching_groups": [group, {"devices": ["M1", "R1"], "path": "x1"}]},
    )
    assert bad.status_code == 422 and "already in group dp" in bad.json()["detail"]
    one = client.put(
        f"{V1}/designs/ota/constraints", json={"matching_groups": [{"devices": ["M1"]}]}
    )
    assert one.status_code == 422 and "at least 2 devices" in one.json()["detail"]
    nostyle = client.put(
        f"{V1}/designs/ota/constraints",
        json={"matching_groups": [{"devices": ["M1", "R1"], "style": "zigzag"}]},
    )
    assert nostyle.status_code == 422
    assert client.put(f"{V1}/designs/nope/constraints", json={}).status_code == 404
    cleared = client.put(f"{V1}/designs/ota/constraints", json={})
    assert cleared.status_code == 200 and cleared.json()["constraints"] is None


def test_uploaded_gds_is_a_cell_render_and_the_current_layout(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "ota", "top": "ota"})
    g = client.post(
        f"{V1}/designs/ota/files",
        files={"file": ("lay.gds", b"GDSBYTES")},
        data={"role": "gds", "cell": "ota"},
    )
    design = g.json()["design"]
    job = design["stages"]["cell"]["last_job"]
    assert job and design["layout"]["kind"] == "gds"
    rend = client.get(f"{V1}/designs/ota/renders", params={"stage": "cell"}).json()
    (b,) = rend["backends"]
    (r,) = b["renders"]
    assert r["job"] == job and r["op"] == "layout.import_gds" and r["action"] == "import_gds"
    assert r["viewable"] is True and r["current"] is True and r["cell"] == "ota"
    # the job keeps its own copy of the file
    run_dir = client.get(f"{V1}/jobs/{job}").json()["run_dir"]
    assert Path(run_dir, "render", "lay.gds").read_bytes() == b"GDSBYTES"
    # a later import replaces the current layout; the first one stays a (not current) render
    g2 = client.post(
        f"{V1}/designs/ota/files",
        files={"file": ("lay2.gds", b"MORE")},
        data={"role": "gds"},
    )
    job2 = g2.json()["design"]["stages"]["cell"]["last_job"]
    rend = client.get(f"{V1}/designs/ota/renders", params={"stage": "cell"}).json()
    by_job = {x["job"]: x for x in rend["backends"][0]["renders"]}
    assert by_job[job2]["current"] is True and by_job[job]["current"] is False


class _OptsA(FakeBackend):
    name = "opts-a"

    def capabilities(self) -> dict[str, Any]:
        caps = super().capabilities()
        caps["layout.create_from_netlist"].features.update(
            options_schema={
                "type": "object",
                "properties": {
                    "size_scale": {"type": "number"},
                    **constraint_fields(
                        ["matching_groups"], styles=["linear", "interdigitated"], path=True
                    ),
                },
            },
        )
        caps["layout.place"].features.update(dump_problem=True)
        return caps


class _OptsB(FakeBackend):
    name = "opts-b"

    def capabilities(self) -> dict[str, Any]:
        caps = super().capabilities()
        caps["layout.create_from_netlist"].features.update(
            options_schema={"type": "object", "properties": {"quantize": {"type": "boolean"}}}
        )
        return caps


def test_cell_options_and_group_support_are_per_backend(tmp_path: Path) -> None:
    r = reg()
    r.register(_OptsA)
    r.register(_OptsB)
    with TestClient(create_app(make_engine(tmp_path / "p", r))) as c:
        c.post(f"{V1}/designs", json={"name": "ota", "netlist": NETLIST})
        rows = c.get(f"{V1}/designs/ota/stages/cell/backends", params={"action": "from_netlist"})
        by = {b["backend"]: b for b in rows.json()}
        props_a = by["opts-a"]["options_schema"]["properties"]
        assert set(props_a) == {"size_scale", "matching_groups"}
        groups = props_a["matching_groups"]
        assert groups["x-bind"] == "constraints.matching_groups" and groups["x-widget"] == "rows"
        assert groups["items"]["properties"]["style"]["enum"] == ["linear", "interdigitated"]
        assert "path" in groups["items"]["properties"]
        # a backend that declares no constraint kind gets no constraint field
        assert set(by["opts-b"]["options_schema"]["properties"]) == {"quantize"}
        assert by["fake"]["options_schema"] == {}
        assert "matching_styles" not in by["opts-a"]
        # request fields only some backends take: listed for the backend that declares the feature
        rows = c.get(f"{V1}/designs/ota/stages/placing/backends", params={"action": "place"})
        by = {b["backend"]: b for b in rows.json()}
        assert by["opts-a"]["takes"] == ["dump_problem"]
        assert by["opts-b"]["takes"] == [] and by["fake"]["takes"] == []
