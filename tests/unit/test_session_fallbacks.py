"""The flow hands a session layout's saved data to ops as generic fallbacks: the saved GDS to
checks (`fallback_gds`) and the current placement to routing (`fallback_placement`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from aicdo.backends.base import BackendContext, CapabilityInfo
from aicdo.backends.fake import FakeBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.core.jobs import JobState
from aicdo.ir import LayoutRef
from aicdo.ir.physical import Placement
from aicdo.ops.base import OpRequest, OpResult
from tests.conftest import make_engine

NETLIST = "* x\n.subckt a b\nR1 b 0 1k\n.ends\n"


class _Sess(FakeBackend):
    """A backend with session layouts, named like no real one."""

    name = "sess"

    def capabilities(self) -> dict[str, CapabilityInfo]:
        return super().capabilities()

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        return OpResult(messages=[f"{op} ok"])


def _engine(tmp_path: Path) -> Any:
    reg = BackendRegistry(discover=False)
    reg.register(_Sess)
    return make_engine(tmp_path / "p", reg)


async def _setup(eng: Any, tmp_path: Path, preview: str | None, placed: bool) -> None:
    eng.designs.create("a", pdk="ihp-sg13g2", netlist_text=NETLIST)
    layout = LayoutRef(kind="session", backend="sess", canvas="c1", preview_path=preview)
    f = tmp_path / "placement.json"
    f.write_text(Placement().model_dump_json())
    job_id = ""
    if placed:

        async def run(_jc: Any) -> dict[str, Any]:
            return {"ok": True, "messages": [], "artifacts": [
                {"kind": "placement", "path": str(f), "metadata": {}}
            ]}  # fmt: skip

        job = eng.jobs.submit("layout.place", "sess", {}, run)
        await eng.jobs.wait(job.id)
        job_id = job.id

    def setup(d: Any) -> None:
        d.layout = layout
        if job_id:
            st = d.stage("placing")
            st.last_job, st.status, st.backend = job_id, "done", "sess"

    await eng.designs.update("a", setup)


async def test_checks_get_the_saved_gds_of_a_session_layout(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    await _setup(eng, tmp_path, "/saved/7-route/c1.gds", placed=False)
    for stage in ("drc", "lvs"):
        job = await eng.flow.run_stage("a", "verification", action=stage, backend="sess")
        done = await eng.jobs.wait(job.id)
        assert done.state == JobState.SUCCEEDED, done.error
        assert done.request["fallback_gds"] == "/saved/7-route/c1.gds"
        assert done.request["layout_path"] == "c1"


async def test_checks_get_no_fallback_without_a_saved_gds(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    await _setup(eng, tmp_path, None, placed=False)
    job = await eng.flow.run_stage("a", "verification", action="drc", backend="sess")
    done = await eng.jobs.wait(job.id)
    assert done.request.get("fallback_gds") is None


async def test_routing_gets_the_current_placement_of_a_session_layout(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    await _setup(eng, tmp_path, None, placed=True)
    job = await eng.flow.run_stage("a", "routing", backend="sess")
    done = await eng.jobs.wait(job.id)
    assert done.state == JobState.SUCCEEDED, done.error
    assert done.request["fallback_placement"] == str(tmp_path / "placement.json")
    assert done.request.get("placement_path") is None  # the backend's own route, not a handoff


async def test_routing_without_a_placing_job_has_no_fallback(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    await _setup(eng, tmp_path, None, placed=False)
    job = await eng.flow.run_stage("a", "routing", backend="sess")
    done = await eng.jobs.wait(job.id)
    assert done.request.get("fallback_placement") is None


class _Layouts(_Sess):
    """Each layout stage leaves its own saved GDS on the session ref."""

    name = "sesl"

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        from aicdo.ops.catalogue import LayoutRefResult

        if op in ("layout.place", "layout.route"):
            gds = f"/saved/{op.split('.')[1]}.gds"
            ref = LayoutRef(kind="session", backend=self.name, canvas="c1", preview_path=gds)
            return LayoutRefResult(layout=ref)
        return OpResult(messages=[f"{op} ok"])


async def test_checks_use_the_gds_of_the_latest_layout_stage(tmp_path: Path) -> None:
    reg = BackendRegistry(discover=False)
    reg.register(_Layouts)
    eng = make_engine(tmp_path / "p", reg)
    await _setup(eng, tmp_path, None, placed=False)
    for stage in ("placing", "routing"):
        job = await eng.flow.run_stage("a", stage, backend="sesl")
        assert (await eng.jobs.wait(job.id)).state == JobState.SUCCEEDED
    job = await eng.flow.run_stage("a", "verification", action="drc", backend="sesl")
    done = await eng.jobs.wait(job.id)
    assert done.request["fallback_gds"] == "/saved/route.gds"  # routing's, not placing's
