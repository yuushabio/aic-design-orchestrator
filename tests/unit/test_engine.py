from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from aicdo.backends.registry import BackendRegistry
from aicdo.core.engine import Engine
from aicdo.core.jobs import JobState
from aicdo.core.router import RoutingError
from aicdo.ir import CellSpec
from aicdo.ops.catalogue import DrcRequest, DrcResult, GenerateRequest
from tests.conftest import make_engine


async def test_end_to_end_in_process(tmp_path: Path, registry: BackendRegistry) -> None:
    eng = make_engine(tmp_path / "p", registry)
    try:
        infos = await eng.list_backends(probe=True)
        assert infos[0].name == "fake" and infos[0].probe and infos[0].probe.available
        assert not infos[0].worker
        assert any(o.name == "verify.drc" for o in eng.list_ops())
        d = await eng.explain("verify.drc")
        assert d.backend == "fake" and d.source == "fallback"
        res = await eng.run("verify.drc", DrcRequest(layout_path="x.gds"))
        assert isinstance(res, DrcResult) and res.violations == 0
        assert Path(res.artifacts[0].path).parent.parent == tmp_path / "p" / ".aicdo" / "runs"
        job = eng.jobs.list()[0]
        assert job.state == JobState.SUCCEEDED and job.backend == "fake"
        assert any("routing:" in line for line in job.log_lines)
        res2 = await eng.run("verify.drc", {"layout_path": "x"}, backend="fake")
        assert res2.ok
        with pytest.raises(RoutingError):
            await eng.run("verify.pex", {"layout_path": "x"})
    finally:
        await eng.aclose()


async def test_defaults_and_worker_mode(tmp_path: Path, registry: BackendRegistry) -> None:
    import sys

    toml = f'''
[defaults]
verify = "fake"
[backends.fake]
python = "{sys.executable}"
'''
    eng = make_engine(tmp_path / "p", registry, toml)
    try:
        infos = await eng.list_backends()
        assert infos[0].worker and "verify.drc" in infos[0].ops
        assert (await eng.explain("verify.drc")).source == "default"
        res = await eng.run("verify.drc", {"layout_path": "x"})
        assert res.ok and res.artifacts
        job = eng.jobs.list()[0]
        assert "fake: handling verify.drc" in job.log_lines
        assert [e.data["fraction"] for e in job.progress_events] == [0.0]
    finally:
        await eng.aclose()


async def test_submit_events_and_cancel(tmp_path: Path, registry: BackendRegistry) -> None:
    eng = make_engine(tmp_path / "p", registry)
    try:
        req = GenerateRequest(spec=CellSpec(name="n", pdk="p"), options={"delay": 30})
        job = await eng.submit("generator.generate", req)
        await asyncio.sleep(0.2)
        assert eng.jobs.cancel(job.id)
        job = await eng.jobs.wait(job.id)
        assert job.state == JobState.CANCELLED
        job2 = await eng.submit("generator.generate", GenerateRequest(spec=req.spec))
        evs = [e async for e in eng.jobs.subscribe(job2.id)]
        assert any(e.kind == "progress" for e in evs)
        assert (await eng.jobs.wait(job2.id)).state == JobState.SUCCEEDED
    finally:
        await eng.aclose()


async def test_invalid_request_rejected(tmp_path: Path, registry: BackendRegistry) -> None:
    eng = make_engine(tmp_path / "p", registry)
    try:
        with pytest.raises(ValueError):
            await eng.submit("verify.drc", {"bogus": 1})
    finally:
        await eng.aclose()


def test_from_dir(tmp_path: Path, registry: BackendRegistry) -> None:
    (tmp_path / "aicdo.toml").write_text('pdk = "ihp-sg13g2"\n')
    (tmp_path / "sub").mkdir()
    eng = Engine.from_dir(tmp_path / "sub", registry)
    assert eng.project.root == tmp_path.resolve() and eng.project.config.pdk == "ihp-sg13g2"
    eng.jobs.close()
