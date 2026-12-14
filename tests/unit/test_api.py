from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from aicdo.api import app as app_mod
from aicdo.api import create_app
from aicdo.backends.registry import BackendRegistry
from tests.conftest import make_engine

GEN = {"spec": {"name": "n", "pdk": "p"}}


@pytest.fixture
def client(tmp_path: Path, registry: BackendRegistry) -> Iterator[TestClient]:
    with TestClient(create_app(make_engine(tmp_path / "p", registry))) as c:
        yield c


def _wait_job(client: TestClient, op: str, body: dict[str, Any]) -> dict[str, Any]:
    r = client.post(f"/api/v1/ops/{op}", json=body)
    assert r.status_code == 200
    job_id = r.json()["id"]
    for _ in range(100):
        j = client.get(f"/api/v1/jobs/{job_id}").json()
        if j["state"] in ("succeeded", "failed", "cancelled"):
            return j  # type: ignore[no-any-return]
        import time

        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_health_backends_ops(client: TestClient) -> None:
    h = client.get("/api/v1/health").json()
    assert h["status"] == "ok" and h["project"].endswith("p")
    b = client.get("/api/v1/backends", params={"probe": True}).json()
    assert b[0]["name"] == "fake" and b[0]["probe"]["available"] is True
    assert client.get("/api/v1/backends").json()[0]["probe"] is None
    ops = client.get("/api/v1/ops").json()
    assert any(o["name"] == "verify.drc" for o in ops)
    assert "properties" in ops[0]["request"] and "properties" in ops[0]["result"]
    assert {o["domain"] for o in client.get("/api/v1/ops", params={"domain": "verify"}).json()} == {
        "verify"
    }
    assert client.get("/api/v1/ops/verify.drc").json()["name"] == "verify.drc"
    assert client.get("/api/v1/ops/nope").status_code == 404


def test_docs_and_root(
    client: TestClient,
    tmp_path: Path,
    registry: BackendRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Independent of a locally built web bundle.
    monkeypatch.setattr(app_mod, "STATIC_DIR", tmp_path / "nostatic")
    with TestClient(create_app(make_engine(tmp_path / "p2", registry))) as c:
        assert c.get("/").json()["docs"] == "/api/docs"
    assert client.get("/api/docs").status_code == 200
    spec = client.get("/api/openapi.json").json()
    assert "/api/v1/jobs/{job_id}" in spec["paths"]


def test_static_spa(
    tmp_path: Path, registry: BackendRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<h1>spa</h1>")
    monkeypatch.setattr(app_mod, "STATIC_DIR", static)
    with TestClient(create_app(make_engine(tmp_path / "p", registry))) as c:
        assert "spa" in c.get("/").text
        assert c.get("/api/v1/health").status_code == 200


def test_explain_and_errors(client: TestClient) -> None:
    d = client.post("/api/v1/explain/verify.drc").json()
    assert d["backend"] == "fake"
    assert (
        client.post("/api/v1/explain/verify.drc", params={"backend": "fake"}).json()["source"]
        == "explicit"
    )
    assert client.post("/api/v1/explain/nope").status_code == 404
    r = client.post("/api/v1/explain/verify.pex")
    assert r.status_code == 409 and "cannot route" in r.json()["detail"]
    assert client.post("/api/v1/ops/verify.drc", json={}).status_code == 422
    assert (
        client.post("/api/v1/ops/verify.drc", json={"layout_path": "x", "bogus": 1}).status_code
        == 422
    )
    assert client.get("/api/v1/jobs/nope").status_code == 404


def test_run_wait_and_job_listing(client: TestClient) -> None:
    r = client.post("/api/v1/ops/verify.drc", params={"wait": True}, json={"layout_path": "x"})
    assert r.status_code == 200
    assert r.json()["violations"] == 0 and r.json()["ok"] is True
    job_id = r.headers["x-aicdo-job"]
    job = client.get(f"/api/v1/jobs/{job_id}").json()
    assert job["state"] == "succeeded" and job["backend"] == "fake"
    assert [j["id"] for j in client.get("/api/v1/jobs").json()] == [job_id]
    assert client.get("/api/v1/jobs", params={"state": "failed"}).json() == []


def test_submit_async(client: TestClient) -> None:
    job = _wait_job(client, "verify.drc", {"layout_path": "x"})
    assert job["state"] == "succeeded" and job["result"]["artifacts"]


def test_websocket_events(client: TestClient) -> None:
    job = _wait_job(client, "verify.drc", {"layout_path": "x"})
    with client.websocket_connect(f"/api/v1/jobs/{job['id']}/events") as ws:
        events = []
        with pytest.raises(WebSocketDisconnect) as ei:
            while True:
                events.append(ws.receive_json())
    assert ei.value.code == 1000
    assert [e["seq"] for e in events] == list(range(len(events)))
    assert {e["kind"] for e in events} == {"state", "progress", "log"}
    assert events[-1]["data"] == {"state": "succeeded"}
    with client.websocket_connect(f"/api/v1/jobs/{job['id']}/events?from_seq=2") as ws:
        first = ws.receive_json()
    assert first["seq"] == 2
    with (
        pytest.raises(WebSocketDisconnect) as ei2,
        client.websocket_connect("/api/v1/jobs/nope/events"),
    ):
        pass
    assert ei2.value.code == 4404


def test_websocket_live_stream_and_cancel(client: TestClient) -> None:
    body = {**GEN, "options": {"delay": 30}}
    job_id = client.post("/api/v1/ops/generator.generate", json=body).json()["id"]
    with client.websocket_connect(f"/api/v1/jobs/{job_id}/events") as ws:
        seen: list[dict[str, Any]] = []
        while not any(e["kind"] == "progress" for e in seen):
            seen.append(ws.receive_json())
        r = client.post(f"/api/v1/jobs/{job_id}/cancel")
        assert r.json()["cancelled"] is True and r.json()["job"]["state"] == "cancelled"
        with pytest.raises(WebSocketDisconnect):
            while True:
                seen.append(ws.receive_json())
    assert seen[-1]["data"] == {"state": "cancelled"}
    again = client.post(f"/api/v1/jobs/{job_id}/cancel").json()
    assert again["cancelled"] is False
    assert client.post("/api/v1/jobs/nope/cancel").status_code == 404


def test_artifacts_and_traversal(client: TestClient, tmp_path: Path) -> None:
    job = _wait_job(client, "verify.drc", {"layout_path": "x"})
    jid = job["id"]
    names = [a["name"] for a in client.get(f"/api/v1/jobs/{jid}/artifacts").json()]
    assert "drc.rpt" in names
    r = client.get(f"/api/v1/jobs/{jid}/artifacts/drc.rpt")
    assert r.status_code == 200 and r.text == "fake drc_report\n"
    assert client.get(f"/api/v1/jobs/{jid}/artifacts/missing").status_code == 404
    (tmp_path / "p" / "aicdo.toml").write_text("secret = 1")
    (tmp_path / "p" / ".aicdo" / "runs" / "other.txt").write_text("other")
    for evil in (
        "../../../aicdo.toml",
        "..%2f..%2f..%2faicdo.toml",
        "%2e%2e/%2e%2e/%2e%2e/aicdo.toml",
        "../other.txt",
        "/etc/passwd",
        "%2fetc%2fpasswd",
    ):
        r = client.get(f"/api/v1/jobs/{jid}/artifacts/{evil}")
        assert r.status_code in (400, 404), evil
        assert "secret" not in r.text and "other" not in r.text
    # a symlink escaping the run dir is not served
    run_dir = Path(job["run_dir"])
    (run_dir / "link.txt").symlink_to(tmp_path / "p" / "aicdo.toml")
    assert client.get(f"/api/v1/jobs/{jid}/artifacts/link.txt").status_code == 400
    assert "link.txt" not in [a["name"] for a in client.get(f"/api/v1/jobs/{jid}/artifacts").json()]


def test_token_auth(tmp_path: Path, registry: BackendRegistry) -> None:
    app = create_app(make_engine(tmp_path / "p", registry), token="tok")
    with TestClient(app) as c:
        assert c.get("/api/v1/health").status_code == 200
        assert c.get("/api/v1/ops").status_code == 401
        assert c.get("/api/v1/ops", headers={"Authorization": "Bearer bad"}).status_code == 401
        ok = {"Authorization": "Bearer tok"}
        assert c.get("/api/v1/ops", headers=ok).status_code == 200
        r = c.post("/api/v1/ops/verify.drc", params={"wait": True}, json={"layout_path": "x"})
        assert r.status_code == 401
        r = c.post(
            "/api/v1/ops/verify.drc", params={"wait": True}, headers=ok, json={"layout_path": "x"}
        )
        jid = r.headers["x-aicdo-job"]
        with (
            pytest.raises(WebSocketDisconnect) as ei,
            c.websocket_connect(f"/api/v1/jobs/{jid}/events"),
        ):
            pass
        assert ei.value.code == 4401
        with c.websocket_connect(f"/api/v1/jobs/{jid}/events?token=tok") as ws:
            assert ws.receive_json()["seq"] == 0
        with c.websocket_connect(f"/api/v1/jobs/{jid}/events", headers=ok) as ws:
            assert ws.receive_json()["seq"] == 0


def test_token_from_env_and_config(
    tmp_path: Path, registry: BackendRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AICDO_API_TOKEN", "envtok")
    with TestClient(create_app(make_engine(tmp_path / "a", registry))) as c:
        assert c.get("/api/v1/ops").status_code == 401
        assert c.get("/api/v1/ops", headers={"Authorization": "Bearer envtok"}).status_code == 200
    monkeypatch.delenv("AICDO_API_TOKEN")
    eng = make_engine(tmp_path / "b", registry, '[server]\ntoken = "cfgtok"\n')
    with TestClient(create_app(eng)) as c:
        assert c.get("/api/v1/ops").status_code == 401
        assert c.get("/api/v1/ops", headers={"Authorization": "Bearer cfgtok"}).status_code == 200


def test_cors(client: TestClient) -> None:
    r = client.get("/api/v1/health", headers={"Origin": "http://localhost:5173"})
    assert r.headers["access-control-allow-origin"] == "http://localhost:5173"
    r = client.get("/api/v1/health", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in r.headers


def test_app_from_project_dir(tmp_path: Path, registry: BackendRegistry) -> None:
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "aicdo.toml").write_text('pdk = "ihp-sg13g2"\n')
    with TestClient(create_app(tmp_path / "proj")) as c:
        assert c.get("/api/v1/health").json()["pdk"] == "ihp-sg13g2"
