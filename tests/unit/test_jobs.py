from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from aicdo.core.jobs import JobContext, JobManager, JobState


async def ok_exec(jc: JobContext) -> dict[str, Any]:
    jc.log("hello")
    jc.progress(0.5, "half")
    return {"ok": True, "messages": []}


async def test_lifecycle_and_events(tmp_path: Path) -> None:
    jm = JobManager(tmp_path)
    job = jm.submit("verify.drc", "fake", {"a": 1}, ok_exec)
    assert job.state == JobState.QUEUED
    events = [e async for e in jm.subscribe(job.id)]
    kinds = [(e.kind, e.data.get("state")) for e in events if e.kind == "state"]
    assert kinds == [("state", "queued"), ("state", "running"), ("state", "succeeded")]
    job = await jm.wait(job.id)
    assert job.state == JobState.SUCCEEDED and job.result == {"ok": True, "messages": []}
    assert job.log_lines == ["hello"]
    assert job.progress_events[0].data["fraction"] == 0.5
    assert (Path(job.run_dir) / "job.log").read_text() == "hello\n"
    assert job.started_at and job.finished_at
    jm.close()


async def test_failure_and_not_ok(tmp_path: Path) -> None:
    jm = JobManager(tmp_path)

    async def boom(jc: JobContext) -> dict[str, Any]:
        raise RuntimeError("bad")

    async def notok(jc: JobContext) -> dict[str, Any]:
        return {"ok": False}

    j1 = await jm.wait(jm.submit("x", "b", {}, boom).id)
    j2 = await jm.wait(jm.submit("x", "b", {}, notok).id)
    assert j1.state == JobState.FAILED and "bad" in (j1.error or "")
    assert j2.state == JobState.FAILED
    jm.close()


async def test_persistence(tmp_path: Path) -> None:
    jm = JobManager(tmp_path)
    j = await jm.wait(jm.submit("verify.drc", "fake", {"a": 1}, ok_exec).id)
    jm.close()
    assert (tmp_path / ".aicdo" / "jobs.db").exists()
    jm2 = JobManager(tmp_path)
    j2 = jm2.get(j.id)
    assert j2.state == JobState.SUCCEEDED and j2.request == {"a": 1} and j2.log_lines == ["hello"]
    assert [x.id for x in jm2.list()] == [j.id]
    assert [e.kind async for e in jm2.subscribe(j.id)][-1] == "state"
    j3 = jm2.submit("x", "b", {}, ok_exec)
    assert j3.id != j.id
    await jm2.wait(j3.id)
    jm2.close()


async def test_interrupted_job_marked_failed(tmp_path: Path) -> None:
    jm = JobManager(tmp_path)

    async def slow(jc: JobContext) -> dict[str, Any]:
        await asyncio.sleep(30)
        return {}

    j = jm.submit("x", "b", {}, slow)
    await asyncio.sleep(0.1)
    jm2 = JobManager(tmp_path)  # a second manager sees the unfinished job as interrupted
    assert jm2.get(j.id).state == JobState.FAILED
    jm.cancel(j.id)
    await jm.wait(j.id)
    jm.close()
    jm2.close()


async def test_cancel_running_and_queued(tmp_path: Path) -> None:
    jm = JobManager(tmp_path, max_concurrent=1)

    async def slow(jc: JobContext) -> dict[str, Any]:
        await asyncio.sleep(30)
        return {}

    running = jm.submit("x", "b", {}, slow)
    queued = jm.submit("x", "b", {}, slow)
    await asyncio.sleep(0.1)
    assert jm.get(running.id).state == JobState.RUNNING
    assert jm.get(queued.id).state == JobState.QUEUED
    assert jm.cancel(queued.id)
    assert jm.cancel(running.id)
    await jm.wait(queued.id)
    await jm.wait(running.id)
    assert jm.get(running.id).state == JobState.CANCELLED
    assert jm.get(queued.id).state == JobState.CANCELLED
    assert not jm.cancel(running.id)
    jm.close()
