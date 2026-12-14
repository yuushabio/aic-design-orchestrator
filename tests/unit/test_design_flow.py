from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.base import BackendContext, CapabilityInfo
from aicdo.backends.core import CoreBackend
from aicdo.backends.fake import FakeBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.core.design import (
    DesignExists,
    DesignNotFound,
    DesignStore,
    InvalidDesignName,
    UnsafePath,
)
from aicdo.core.engine import Engine
from aicdo.core.jobs import JobManager, JobState
from aicdo.core.stages import (
    MissingInputs,
    StageIncompatible,
    UnknownAction,
    UnknownStage,
    compatible,
    stage_statuses,
)
from aicdo.ir import LayoutRef
from aicdo.ops.base import OpRequest, OpResult
from tests.conftest import make_engine

NETLIST = "* ota\n.subckt ota a b\nR1 a b 1k\n.ends\n"


class FailingPlace(FakeBackend):
    name = "failplace"

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op == "layout.place":
            return OpResult(ok=False, messages=["cannot place"])
        return await super().handle(op, request, ctx)


def make(tmp_path: Path, toml: str = "") -> Engine:
    reg = BackendRegistry(discover=False)
    reg.register(CoreBackend)
    reg.register(FakeBackend)
    reg.register(FakeBackend, name="aicl-copilot-studio")
    reg.register(FakeBackend, name="align")
    reg.register(FailingPlace)
    return make_engine(tmp_path / "p", reg, toml)


@pytest.fixture
def eng(tmp_path: Path) -> Engine:
    return make(tmp_path)


# ---------------------------------------------------------------- store


def test_store_crud_and_safety(tmp_path: Path) -> None:
    s = DesignStore(tmp_path / "d")
    d = s.create("ota", pdk="p", netlist_text=NETLIST)
    assert d.netlist == "netlist.sp" and s.read_netlist(d) == NETLIST
    assert s.get("ota").stages["netlist"].status == "done"
    assert [x.name for x in s.list_designs()] == ["ota"]
    with pytest.raises(DesignExists):
        s.create("ota")
    for bad in ("", "../x", "a/b", ".", "..", "-x"):
        with pytest.raises(InvalidDesignName):
            s.create(bad)
    with pytest.raises(DesignNotFound):
        s.get("nope")
    assert s.save_file("ota", "../../evil.txt", b"x") == "evil.txt"
    with pytest.raises(UnsafePath):
        s.save_file("ota", "bad name.txt", b"x")
    for rel in ("../design.json", "/etc/passwd", "", "a/../../design.json"):
        with pytest.raises(UnsafePath):
            s.resolve_file("ota", rel)
    assert {f.name for f in s.list_files("ota")} == {"netlist.sp", "evil.txt"}
    s.delete("ota")
    assert s.list_designs() == []


async def test_store_update_is_serialised(tmp_path: Path) -> None:
    s = DesignStore(tmp_path / "d")
    s.create("a")

    def bump(d: Any) -> None:
        n = int(d.stage("x").params.get("n", 0))
        d.stage("x").params["n"] = n + 1

    await asyncio.gather(*(s.update("a", bump) for _ in range(20)))
    assert s.get("a").stages["x"].params["n"] == 20


async def test_parent_job_takes_no_slot(tmp_path: Path) -> None:
    jm = JobManager(tmp_path, max_concurrent=1)

    async def child(_jc: Any) -> dict[str, Any]:
        return {"ok": True}

    async def parent(_jc: Any) -> dict[str, Any]:
        c = jm.submit("c", "x", {}, child)
        await jm.wait(c.id)
        return {"ok": True}

    p = jm.submit("p", "flow", {}, parent, use_slot=False)
    done = await asyncio.wait_for(jm.wait(p.id), 5)
    assert done.state == JobState.SUCCEEDED
    jm.close()


# ---------------------------------------------------------------- compatibility


async def test_compat_layout_ref_rules(eng: Engine) -> None:
    d = eng.designs.create("a", netlist_text=NETLIST)
    d.layout = LayoutRef(kind="gds", path="/x.gds")
    c = await compatible(eng, "verification", "drc", "fake", d)
    assert c.ok and not c.needs_export
    assert not (await compatible(eng, "verification", "drc", "core", d)).ok

    d.layout = LayoutRef(kind="session", backend="aicl-copilot-studio", canvas="aicdo_a")
    own = await compatible(eng, "verification", "drc", "aicl-copilot-studio", d)
    other = await compatible(eng, "verification", "drc", "fake", d)
    assert own.ok and not own.needs_export
    assert other.ok and other.needs_export and "aicl-copilot-studio" in other.reason

    d.layout = LayoutRef(kind="align_run", backend="align", run_dir="/r")
    assert (await compatible(eng, "routing", "route", "align", d)).ok
    rej = await compatible(eng, "routing", "route", "fake", d)
    assert not rej.ok and "align" in rej.reason


async def test_stage_statuses_report_reasons(eng: Engine) -> None:
    d = eng.designs.create("a", netlist_text=NETLIST)
    st = {s.id: s for s in await stage_statuses(eng, d)}
    assert list(st) == [
        "netlist", "cell", "placing", "routing", "verification", "simulation", "generation",
    ]  # fmt: skip
    place = st["placing"].actions[0]
    assert place.missing_inputs == ["layout"]
    assert {c.backend for c in place.backends if c.ok} >= {"fake", "aicl-copilot-studio"}
    check = next(a for a in st["netlist"].actions if a.id == "check")
    assert [c.backend for c in check.backends if c.ok] == ["core"]
    assert st["netlist"].state["status"] == "done"


async def test_unknown_stage_and_action(eng: Engine) -> None:
    eng.designs.create("a", netlist_text=NETLIST)
    with pytest.raises(UnknownStage):
        await eng.flow.run_stage("a", "nope")
    with pytest.raises(UnknownAction):
        await eng.flow.run_stage("a", "cell", action="nope")
    with pytest.raises(MissingInputs):
        await eng.flow.run_stage("a", "placing")
    with pytest.raises(StageIncompatible):
        await eng.flow.run_stage("a", "cell", backend="core")


# ---------------------------------------------------------------- running


async def test_run_stage_updates_design_and_staleness(eng: Engine) -> None:
    eng.designs.create("a", netlist_text=NETLIST, top="ota")
    job = await eng.flow.run_stage("a", "cell", backend="fake")
    job = await eng.jobs.wait(job.id)
    assert job.state == JobState.SUCCEEDED
    assert job.request["netlist_path"].endswith("netlist.sp")
    d = eng.designs.get("a")
    assert d.layout is not None and d.layout.kind == "gds" and d.layout.cell == "ota"
    assert d.stages["cell"].status == "done" and d.stages["cell"].last_job == job.id
    assert d.stages["cell"].outputs[0].kind.value == "gds"

    for st in ("placing", "routing", "verification"):
        j = await eng.flow.run_stage("a", st, backend="fake")
        assert (await eng.jobs.wait(j.id)).state == JobState.SUCCEEDED
    d = eng.designs.get("a")
    assert d.stages["verification"].summary.startswith("0 violations")
    assert d.stages["routing"].status == "done"

    j = await eng.flow.run_stage("a", "cell", backend="fake")  # layout replaced
    await eng.jobs.wait(j.id)
    d = eng.designs.get("a")
    assert [d.stages[s].status for s in ("placing", "routing", "verification")] == ["stale"] * 3
    assert d.stages["cell"].status == "done"

    # editing the netlist stales everything downstream
    await eng.designs.update("a", lambda dd: eng.designs.write_netlist(dd, NETLIST + "* x\n"))
    assert eng.designs.get("a").stages["cell"].status == "stale"


async def test_failed_job_marks_stage_failed(eng: Engine) -> None:
    eng.designs.create("a", netlist_text=NETLIST)
    await eng.jobs.wait((await eng.flow.run_stage("a", "cell", backend="fake")).id)
    j = await eng.jobs.wait((await eng.flow.run_stage("a", "placing", backend="failplace")).id)
    assert j.state == JobState.FAILED
    st = eng.designs.get("a").stages["placing"]
    assert st.status == "failed" and "cannot place" in st.summary and st.last_job == j.id


async def test_session_layout_triggers_export(eng: Engine) -> None:
    d = eng.designs.create("a", netlist_text=NETLIST)
    d.layout = LayoutRef(kind="session", backend="aicl-copilot-studio", canvas="aicdo_a", cell="ota")  # noqa: E501
    eng.designs.save(d)
    job = await eng.flow.run_stage("a", "verification", backend="fake")
    assert job.op == "stage.run" and job.backend == "flow"
    job = await eng.jobs.wait(job.id)
    assert job.state == JobState.SUCCEEDED
    kinds = [(e.data.get("role")) for e in job.events if e.kind == "child"]
    assert kinds == ["export", "stage"]
    ops = [j.op for j in eng.jobs.list()]
    assert "layout.export_gds" in ops and "verify.drc" in ops
    drc = next(j for j in eng.jobs.list() if j.op == "verify.drc")
    assert drc.request["layout_path"].endswith(".gds")  # exported file, not the canvas name
    assert eng.designs.get("a").layout is not None
    assert eng.designs.get("a").layout.kind == "session"  # type: ignore[union-attr]

    # the owning backend uses the canvas directly
    direct = await eng.flow.run_stage("a", "verification", backend="aicl-copilot-studio")
    assert direct.op == "verify.drc" and direct.request["layout_path"] == "aicdo_a"
    await eng.jobs.wait(direct.id)


async def test_flow_runs_in_order(eng: Engine) -> None:
    eng.designs.create("a", netlist_text=NETLIST)
    job = await eng.flow.run_flow(
        "a", ["cell", "placing", "routing", "verification:drc"], backends={"cell": "fake"}
    )
    assert job.backend == "flow" and job.op == "flow.run"
    job = await eng.jobs.wait(job.id)
    assert job.state == JobState.SUCCEEDED and job.result is not None
    assert [r["stage"] for r in job.result["stages"]] == [
        "cell", "placing", "routing", "verification",
    ]  # fmt: skip
    children = [e.data["job"] for e in job.events if e.kind == "child"]
    assert children == [r["job"] for r in job.result["stages"]]
    d = eng.designs.get("a")
    assert all(d.stages[s].status == "done" for s in ("cell", "placing", "routing", "verification"))


async def test_flow_stops_at_first_failure(eng: Engine) -> None:
    eng.designs.create("a", netlist_text=NETLIST)
    job = await eng.flow.run_flow(
        "a", ["cell", "placing", "routing"], backends={"placing": "failplace"}
    )
    job = await eng.jobs.wait(job.id)
    assert job.state == JobState.FAILED and job.result is not None
    states = {r["stage"]: r["state"] for r in job.result["stages"]}
    assert states == {"cell": "succeeded", "placing": "failed", "routing": "skipped"}
    d = eng.designs.get("a")
    assert "routing" not in d.stages


async def test_flow_missing_input_fails_cleanly(eng: Engine) -> None:
    eng.designs.create("a", netlist_text=NETLIST)
    job = await eng.jobs.wait((await eng.flow.run_flow("a", ["routing", "cell"])).id)
    assert job.state == JobState.FAILED and job.result is not None
    assert job.result["stages"][0]["state"] == "failed"
    assert job.result["stages"][1]["state"] == "skipped"
    assert "layout" in job.result["messages"][0]


async def test_flow_cancel_cancels_child(eng: Engine) -> None:
    eng.designs.create("a", netlist_text=NETLIST)
    job = await eng.flow.run_flow(
        "a", ["generation"], params={"generation": {"options": {"delay": 30}}}
    )
    for _ in range(100):
        if any(e.kind == "child" for e in eng.jobs.get(job.id).events):
            break
        await asyncio.sleep(0.02)
    eng.jobs.cancel(job.id)
    done = await eng.jobs.wait(job.id)
    assert done.state == JobState.CANCELLED
    await asyncio.sleep(0.1)
    child = next(j for j in eng.jobs.list() if j.op == "generator.generate")
    assert child.state == JobState.CANCELLED


async def test_stage_default_backend_from_config(tmp_path: Path) -> None:
    eng = make(tmp_path, '[stages.cell]\nbackend = "aicl-copilot-studio"\n')
    eng.designs.create("a", netlist_text=NETLIST)
    job = await eng.jobs.wait((await eng.flow.run_stage("a", "cell")).id)
    assert job.backend == "aicl-copilot-studio"
    st = {s.id: s for s in await stage_statuses(eng, eng.designs.get("a"))}
    assert st["cell"].actions[0].default_backend == "aicl-copilot-studio"
    # an incompatible config default falls back instead of failing
    eng2 = make(tmp_path / "x", '[stages.cell]\nbackend = "core"\n')
    eng2.designs.create("a", netlist_text=NETLIST)
    job2 = await eng2.jobs.wait((await eng2.flow.run_stage("a", "cell")).id)
    assert job2.state == JobState.SUCCEEDED and job2.backend != "core"


async def test_netlist_actions_use_core(eng: Engine) -> None:
    eng.designs.create("a", netlist_text=NETLIST)
    j = await eng.jobs.wait((await eng.flow.run_stage("a", "netlist")).id)  # default: check
    assert j.backend == "core" and j.result is not None and j.result["errors"] == 0
    assert eng.designs.get("a").stages["netlist"].summary.startswith("0 errors")
    conv = await eng.jobs.wait((await eng.flow.run_stage("a", "netlist", "convert_cdl")).id)
    assert conv.result is not None and conv.result["artifacts"][0]["kind"] == "cdl"
    other = Path(eng.project.root / "other.sp")
    other.write_text("R9 a b 2k\n")
    imp = await eng.jobs.wait(
        (await eng.flow.run_stage("a", "netlist", "import", params={"path": str(other)})).id
    )
    assert imp.state == JobState.SUCCEEDED
    assert eng.designs.read_netlist(eng.designs.get("a")) == "R9 a b 2k\n"


class ShotBackend(FakeBackend):
    name = "klayout"

    def capabilities(self) -> dict[str, Any]:
        from aicdo.backends.base import CapabilityInfo

        return {"layout.screenshot": CapabilityInfo()}

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op != "layout.screenshot":
            return await super().handle(op, request, ctx)
        from aicdo.ir import Artifact, ArtifactKind

        ctx.run_dir.mkdir(parents=True, exist_ok=True)
        png = ctx.run_dir / "shot.png"
        png.write_bytes(b"png")
        assert request.layout_path.endswith(".gds")  # type: ignore[attr-defined]
        return OpResult(artifacts=[Artifact(kind=ArtifactKind.PNG, path=str(png))])


async def test_preview_session_exports_once(tmp_path: Path) -> None:
    reg = BackendRegistry(discover=False)
    reg.register(CoreBackend)
    reg.register(FakeBackend, name="aicl-copilot-studio")
    reg.register(ShotBackend)
    eng = make_engine(tmp_path / "p", reg)
    d = eng.designs.create("a", netlist_text=NETLIST)
    d.layout = LayoutRef(kind="session", backend="aicl-copilot-studio", canvas="aicdo_a", cell="ota")  # noqa: E501
    eng.designs.save(d)
    for _ in range(2):
        job = await eng.jobs.wait((await eng.flow.preview("a")).id)
        assert job.state == JobState.SUCCEEDED and job.result
        assert job.result["ok"] and job.result["artifact"] == "shot.png"
        assert eng.jobs.get(job.result["job"]).op == "layout.screenshot"
    assert len([j for j in eng.jobs.list() if j.op == "layout.export_gds"]) == 1  # cached
    await eng.designs.update("a", lambda x: setattr(x, "top", "other"))  # invalidates the cache
    await eng.jobs.wait((await eng.flow.preview("a")).id)
    assert len([j for j in eng.jobs.list() if j.op == "layout.export_gds"]) == 2


async def test_preview_requires_layout(eng: Engine) -> None:
    eng.designs.create("a", netlist_text=NETLIST)
    with pytest.raises(MissingInputs):
        await eng.flow.preview("a")


def test_summary_dedupes() -> None:
    from aicdo.core.stages import _summary

    r = {"match": True, "messages": ["LVS match", "x"]}
    assert _summary("verify.lvs", r, None) == "LVS match; x"


# ---------------------------------------------------------------- place on another backend's cell


def _magical_cell() -> LayoutRef:
    return LayoutRef(
        kind="native", backend="magical", run_dir="/r", cell="ota",
        preview_path="/r/devices_preview.gds", preview_cell="ota_devices",
    )  # fmt: skip


def make_pb(tmp_path: Path) -> Engine:
    reg = BackendRegistry(discover=False)
    reg.register(CoreBackend)
    for n in ("aicl-copilot-studio", "align", "native", "magical"):
        reg.register(FakeBackend, name=n)
    return make_engine(tmp_path / "pb", reg, "")


async def test_place_on_foreign_cell_recreates(tmp_path: Path) -> None:
    eng = make_pb(tmp_path)
    d = eng.designs.create("a", netlist_text=NETLIST)
    d.layout = _magical_cell()
    for b in ("aicl-copilot-studio", "align", "native"):
        c = await compatible(eng, "placing", "place", b, d)
        assert c.ok and c.recreates_cell and "rebuilds the cell" in c.reason
    own = await compatible(eng, "placing", "place", "magical", d)
    assert own.ok and not own.recreates_cell
    # no router routes another backend's run by its preview; verification still reads it
    r = await compatible(eng, "routing", "route", "aicl-copilot-studio", d)
    assert not r.ok and "only its own placement" in r.reason
    v = await compatible(eng, "verification", "drc", "aicl-copilot-studio", d)
    assert v.ok and not v.recreates_cell

    d.netlist = None
    c = await compatible(eng, "placing", "place", "aicl-copilot-studio", d)
    assert not c.ok and "netlist" in c.reason


async def test_auto_choice_prefers_owner(tmp_path: Path) -> None:
    eng = make_pb(tmp_path)
    d = eng.designs.create("a", netlist_text=NETLIST)
    await eng.designs.update("a", lambda x: setattr(x, "layout", _magical_cell()))
    plan = await eng.flow.plan("a", "placing", "place")
    assert plan.backend == "magical" and not plan.compat.recreates_cell
    plan = await eng.flow.plan("a", "placing", "place", "aicl-copilot-studio")
    assert plan.compat.recreates_cell
    del d


async def test_run_stage_creates_cell_then_places(tmp_path: Path) -> None:
    eng = make_pb(tmp_path)
    eng.designs.create("a", netlist_text=NETLIST)
    await eng.designs.update("a", lambda x: setattr(x, "layout", _magical_cell()))
    job = await eng.flow.run_stage("a", "placing", "place", "aicl-copilot-studio")
    done = await asyncio.wait_for(eng.jobs.wait(job.id), 10)
    assert done.state == JobState.SUCCEEDED
    assert done.result is not None and any(
        "creating the cell from the netlist first" in m for m in done.result["messages"]
    )
    d = eng.designs.get("a")
    assert d.stage("cell").backend == "aicl-copilot-studio" and d.stage("cell").status == "done"
    assert d.stage("placing").backend == "aicl-copilot-studio" and d.stage("placing").status == "done"  # noqa: E501
    assert d.layout is not None and d.layout.backend == "fake"


# ---------------------------------------------------------------- options of the cell rebuild


class RecordingCell(FakeBackend):
    """Records the options of every cell creation; fails when `options.fail` is set."""

    requests: list[dict[str, Any]] = []

    def capabilities(self) -> dict[str, Any]:
        caps = super().capabilities()
        caps["layout.create_from_netlist"] = CapabilityInfo(
            features={"rebuild_hint": "Snap devices to the grid"}
        )
        return caps

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op == "layout.create_from_netlist":
            opts = dict(getattr(request, "options", {}) or {})
            RecordingCell.requests.append(opts)
            if opts.get("fail"):
                return OpResult(ok=False, messages=["w=3780 nm is not a multiple of 260 nm"])
        return await super().handle(op, request, ctx)


def make_rc(tmp_path: Path) -> Engine:
    RecordingCell.requests = []
    reg = BackendRegistry(discover=False)
    reg.register(CoreBackend)
    reg.register(RecordingCell, name="align")
    reg.register(FakeBackend, name="magical")
    eng = make_engine(tmp_path / "rc", reg, "")
    eng.designs.create("a", netlist_text=NETLIST)
    return eng


async def test_cell_options_reach_the_rebuild_only(tmp_path: Path) -> None:
    eng = make_rc(tmp_path)
    await eng.designs.update("a", lambda x: setattr(x, "layout", _magical_cell()))
    params = {"cell_options": {"quantize": True}, "options": {"effort": 2}}
    job = await eng.flow.run_stage("a", "placing", "place", "align", params)
    done = await asyncio.wait_for(eng.jobs.wait(job.id), 10)
    assert done.state == JobState.SUCCEEDED and done.result and done.result["ok"]
    assert RecordingCell.requests == [{"quantize": True}]  # the rebuild got them as its options
    place = eng.jobs.get(done.result["stages"][0]["job"])
    assert place.op == "layout.place"
    # the stage's own request carries neither planner param
    assert "cell_options" not in place.request and "foreign_cell" not in place.request
    assert place.request["options"] == {"effort": 2}
    d = eng.designs.get("a")
    assert d.stage("cell").params == {"options": {"quantize": True}}
    assert d.stage("placing").params == params  # remembered for the next run (the GUI form)


async def test_rebuild_failure_names_the_rebuild_and_its_options(tmp_path: Path) -> None:
    eng = make_rc(tmp_path)
    await eng.designs.update("a", lambda x: setattr(x, "layout", _magical_cell()))
    job = await eng.flow.run_stage(
        "a", "placing", "place", "align", {"cell_options": {"fail": True}}
    )
    done = await asyncio.wait_for(eng.jobs.wait(job.id), 10)
    assert done.result is not None and not done.result["ok"]
    msg = done.result["messages"][-1]
    assert msg.startswith("align could not create the cell (the placing stage rebuilds it first)")
    assert "w=3780 nm is not a multiple of 260 nm" in msg
    assert "set the cell rebuild options (e.g. Snap devices to the grid)" in msg
    assert "stage param cell_options" in msg and "run Cell creation with align" in msg
    assert eng.designs.get("a").stage("placing").status == "failed"


async def test_cell_options_must_be_an_object(tmp_path: Path) -> None:
    from aicdo.core.stages import StageError

    eng = make_rc(tmp_path)
    await eng.designs.update("a", lambda x: setattr(x, "layout", _magical_cell()))
    with pytest.raises(StageError, match="cell_options must be an object"):
        await eng.flow.plan("a", "placing", "place", "align", {"cell_options": "quantize"})


def test_cli_stage_params_accept_cell_options() -> None:
    from aicdo.cli.main import _stage_params

    got = _stage_params("placing", None, ['cell_options={"quantize": true}', "foreign_cell=error"])
    assert got == {"cell_options": {"quantize": True}, "foreign_cell": "error"}
    assert _stage_params("routing", None, ["cell_options.quantize=true"]) == {
        "cell_options": {"quantize": True}
    }
