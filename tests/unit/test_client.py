from __future__ import annotations

from pathlib import Path

import pytest

from aicdo.client import AicdoClient, AicdoClientError, AsyncAicdoClient
from aicdo.core.engine import OperationFailed
from aicdo.core.jobs import JobState
from aicdo.ir import CellSpec
from aicdo.ops.catalogue import DrcRequest, DrcResult, GenerateRequest


def test_sync_client(live_server: str, tmp_path: Path) -> None:
    with AicdoClient(live_server) as c:
        assert c.health().status == "ok"
        b = c.backends(probe=True)
        assert b[0].name == "fake" and b[0].probe is not None and b[0].probe.available
        assert any(o.name == "verify.drc" for o in c.ops())
        assert [o.domain for o in c.ops("verify")] == ["verify"] * 3
        assert "layout_path" in c.op("verify.drc").request["properties"]
        assert c.explain("verify.drc").backend == "fake"
        res = c.run("verify.drc", DrcRequest(layout_path="x.gds"))
        assert isinstance(res, DrcResult) and res.violations == 0
        job = c.run("verify.drc", {"layout_path": "x"}, backend="fake", wait=False)
        assert job.op == "verify.drc"
        evs = list(c.events(job.id))
        assert evs[-1].data == {"state": "succeeded"}
        assert [e.seq for e in list(c.events(job.id, from_seq=3))][0] == 3
        done = c.job(job.id)
        assert done.state == JobState.SUCCEEDED
        assert len(c.jobs()) == 2 and len(c.jobs(JobState.FAILED)) == 0
        assert c.cancel(job.id) is False
        assert [a.name for a in c.artifacts(job.id)] == ["drc.rpt", "job.log"]
        dest = tmp_path / "got.rpt"
        assert c.download_artifact(job.id, "drc.rpt", dest) == b"fake drc_report\n"
        assert dest.read_text() == "fake drc_report\n"
        with pytest.raises(AicdoClientError) as ei:
            c.download_artifact(job.id, "../../x")
        assert ei.value.status in (400, 404)
        with pytest.raises(AicdoClientError) as ei:
            c.run("verify.drc", {})
        assert ei.value.status == 422
        with pytest.raises(AicdoClientError) as ei:
            c.job("nope")
        assert ei.value.status == 404


def test_sync_cancel(live_server: str) -> None:
    with AicdoClient(live_server) as c:
        req = GenerateRequest(spec=CellSpec(name="n", pdk="p"), options={"delay": 30})
        job = c.submit("generator.generate", req)
        it = c.events(job.id)
        while next(it).kind != "progress":
            pass
        assert c.cancel(job.id) is True
        assert c.job(job.id).state == JobState.CANCELLED
        assert list(it)[-1].data == {"state": "cancelled"}


def test_token(live_server_token: str) -> None:
    with AicdoClient(live_server_token) as c:
        assert c.health().status == "ok"
        with pytest.raises(AicdoClientError) as ei:
            c.ops()
        assert ei.value.status == 401
    with AicdoClient(live_server_token, token="s3cret") as c:
        assert c.ops()
        job = c.submit("verify.drc", {"layout_path": "x"})
        assert list(c.events(job.id))[-1].kind == "state"


async def test_async_client(live_server: str, tmp_path: Path) -> None:
    async with AsyncAicdoClient(live_server) as c:
        assert (await c.health()).status == "ok"
        assert (await c.backends())[0].name == "fake"
        assert await c.ops("verify")
        assert (await c.op("verify.drc")).domain == "verify"
        assert (await c.explain("verify.drc", "fake")).source == "explicit"
        res = await c.run("verify.drc", {"layout_path": "x"})
        assert isinstance(res, DrcResult) and res.ok
        job = await c.run("verify.drc", {"layout_path": "x"}, None, False)
        evs = [e async for e in c.events(job.id)]
        assert evs[-1].data == {"state": "succeeded"}
        assert (await c.job(job.id)).state == JobState.SUCCEEDED
        assert len(await c.jobs()) == 2
        assert await c.cancel(job.id) is False
        assert (
            await c.download_artifact(job.id, "drc.rpt", tmp_path / "a")
        ) == b"fake drc_report\n"
        assert [a.name for a in await c.artifacts(job.id)] == ["drc.rpt", "job.log"]
        slow = await c.submit(
            "generator.generate",
            GenerateRequest(spec=CellSpec(name="n", pdk="p"), options={"delay": 30}),
        )
        assert await c.cancel(slow.id) is True
        with pytest.raises(AicdoClientError):
            await c.job("nope")


async def test_async_failed_job_raises(live_server: str) -> None:
    async with AsyncAicdoClient(live_server) as c:
        # netlist.import of a missing file makes the backend raise: no result, job failed
        with pytest.raises(OperationFailed) as ei:
            await c.run("netlist.import", {"path": "/nonexistent/x.sp"})
        assert ei.value.job.state == JobState.FAILED
