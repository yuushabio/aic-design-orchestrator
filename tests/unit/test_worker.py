from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from aicdo.backends import BackendContext
from aicdo.backends.base import UnsupportedOperation
from aicdo.core.worker import WorkerError, WorkerProxy
from aicdo.ir import CellSpec
from aicdo.ops.catalogue import (
    DrcRequest,
    GenerateRequest,
    ListTemplatesRequest,
    NetlistImportRequest,
    PexRequest,
)


def ctx(tmp_path: Path) -> BackendContext:
    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "run")


async def test_round_trip(tmp_path: Path) -> None:
    proxy = WorkerProxy("fake", python=sys.executable)
    try:
        await proxy.ensure_ready()
        assert proxy.title == "Fake (tests)"
        want = {"layout", "placing", "routing", "generator", "netlist", "verify", "sim"}
        assert proxy.domains == want
        assert "verify.drc" in proxy.capabilities()
        c = ctx(tmp_path)
        logs: list[str] = []
        prog: list[float] = []
        c.on_log = logs.append
        c.on_progress = lambda f, m: prog.append(f)
        pr = await proxy.probe(c)
        assert pr.available and pr.version == "0.1"
        res = await proxy.handle("verify.drc", DrcRequest(layout_path="x.gds"), c)
        assert res.ok and res.artifacts[0].kind == "drc_report"
        assert (tmp_path / "run" / "drc.rpt").exists()
        assert logs == ["fake: handling verify.drc"]
        res2 = await proxy.handle("generator.list_templates", ListTemplatesRequest(), c)
        assert res2.templates[0].name == "fake_ota"  # type: ignore[attr-defined]
        spice = tmp_path / "a.sp"
        spice.write_text(".subckt a x y\nR1 x y 1k\n.ends\n")
        res3 = await proxy.handle("netlist.import", NetlistImportRequest(path=str(spice)), c)
        assert res3.netlist.subckts[0].name == "a"  # type: ignore[attr-defined]
        # generate emits progress
        g = GenerateRequest(spec=CellSpec(name="n", pdk="p", netlist_path="a.sp"))
        prog.clear()
        await proxy.handle("generator.generate", g, c)
        assert prog == [0.0, 1.0]
        with pytest.raises(UnsupportedOperation):
            await proxy.handle("verify.pex", PexRequest(layout_path="x"), c)
    finally:
        await proxy.aclose()


async def test_worker_cancel(tmp_path: Path) -> None:
    proxy = WorkerProxy("fake", python=sys.executable)
    try:
        await proxy.ensure_ready()
        g = GenerateRequest(spec=CellSpec(name="n", pdk="p"), options={"delay": 30})
        task = asyncio.create_task(proxy.handle("generator.generate", g, ctx(tmp_path)))
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # worker still usable
        res = await proxy.handle("verify.drc", DrcRequest(layout_path="x"), ctx(tmp_path))
        assert res.ok
    finally:
        await proxy.aclose()


async def test_bad_interpreter() -> None:
    proxy = WorkerProxy("fake", python="/nonexistent/python")
    with pytest.raises(WorkerError):
        await proxy.ensure_ready()


async def test_unknown_backend_reports_stderr() -> None:
    proxy = WorkerProxy("does-not-exist", python=sys.executable)
    with pytest.raises(WorkerError, match="exited"):
        await proxy.ensure_ready()
