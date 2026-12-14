"""New ops, design constraints, LayoutRef compatibility and the bench runner."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.base import BackendContext, CapabilityInfo
from aicdo.backends.fake import FakeBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.core import stages as stages_mod
from aicdo.core.design import DesignStore
from aicdo.core.engine import Engine
from aicdo.core.jobs import JobState
from aicdo.core.stages import (
    StageDef,
    all_stages,
    build_request,
    compatible,
    get_stage,
    register_stage,
    stage_statuses,
)
from aicdo.ir import LayoutRef
from aicdo.ir.cellspec import Constraints, SymmetryPair
from aicdo.ir.netlist import Netlist
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import (
    LayoutCheckResult,
    LayoutRefResult,
    NetlistAnalyzeRequest,
    NetlistAnalyzeResult,
    PlaceRequest,
    get_op,
)
from aicdo.plugins import PluginContext, get_plugin_registry
from aicdo.plugins.bench import (
    BenchCase,
    BenchReport,
    expand_matrix,
    run_cases,
    run_matrix,
)
from tests.conftest import make_engine

NETLIST = ".subckt ota a b\nM1 d g s b nmos\nM2 d2 g s b nmos\n.ends\n"
FINDER = """
from aicdo.ir.cellspec import Constraints, SymmetryPair
from aicdo.plugins import ConstraintFinder, constraint_finder

@constraint_finder("firstpair")
class FirstPair(ConstraintFinder):
    description = "pairs the first two devices"
    def find(self, netlist, ctx):
        top = netlist.subckts[0] if netlist.subckts else netlist
        a, b = [d.name for d in top.devices][:2]
        return Constraints(symmetry_pairs=[SymmetryPair(a=a, b=b)])
"""


class Spy(FakeBackend):
    """Fake backend with netlist.analyze (via a finder plugin) that records placing requests."""

    name = "spy"
    seen: list[OpRequest] = []

    def capabilities(self) -> Any:
        caps = super().capabilities()
        for op in ("netlist.analyze", "netlist.from_template", "layout.check"):
            caps[op] = caps["layout.place"]
        return caps

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op == "netlist.analyze":
            assert isinstance(request, NetlistAnalyzeRequest)
            text = request.netlist_text or Path(str(request.netlist_path)).read_text()
            reg = get_plugin_registry(ctx.project_root)
            found = reg.find(
                request.finder or "firstpair",
                Netlist.from_spice(text),
                None,
                PluginContext.from_backend(ctx),
            )
            return NetlistAnalyzeResult(constraints=found, messages=["analysed"])
        if op == "netlist.from_template":
            out = Path(ctx.run_dir)
            out.mkdir(parents=True, exist_ok=True)
            (out / "t.sp").write_text(NETLIST)
            from aicdo.ir.artifact import Artifact, ArtifactKind

            return OpResult(artifacts=[Artifact(kind=ArtifactKind.SPICE, path=str(out / "t.sp"))])
        if op == "layout.check":
            return LayoutCheckResult(violations=2, categories={"short": 2})
        if op in ("layout.create_from_netlist", "layout.place", "layout.route"):
            self.seen.append(request)
        res = await super().handle(op, request, ctx)
        if op == "layout.place" and isinstance(res, LayoutRefResult):
            res.metrics = {"hpwl_um": 1.5}
        return res


@pytest.fixture
def eng(tmp_path: Path) -> Engine:
    reg = BackendRegistry(discover=False)
    reg.register(Spy)
    root = tmp_path / "p"
    (root / "plugins").mkdir(parents=True)
    (root / "plugins" / "fp.py").write_text(FINDER)
    Spy.seen = []
    return make_engine(root, reg)


async def run(
    eng: Engine, design: str, stage: str, action: str | None = None, **params: Any
) -> Any:
    job = await eng.flow.run_stage(design, stage, action, "spy", params)
    return await eng.jobs.wait(job.id)


# ---- ops ---------------------------------------------------------------------------------


def test_new_ops_registered() -> None:
    for name in ("netlist.analyze", "netlist.from_template", "layout.check", "layout.import_gds"):
        assert get_op(name).name == name
    assert "constraints" in get_op("netlist.analyze").result_model.model_fields
    assert "metrics" in get_op("layout.place").result_model.model_fields
    with pytest.raises(ValueError):
        NetlistAnalyzeRequest()  # needs a netlist source


def test_new_stage_actions() -> None:
    assert get_stage("netlist").action("analyze").op == "netlist.analyze"
    assert get_stage("netlist").action("analyze").writes == ["constraints"]
    assert get_stage("netlist").action("from_template").writes == ["netlist"]
    assert get_stage("verification").action("check").op == "layout.check"


# ---- analyze -> design.constraints -> place ------------------------------------------------


async def test_analyze_feeds_placing(eng: Engine) -> None:
    eng.designs.create("a", netlist_text=NETLIST, top="ota")
    job = await run(eng, "a", "netlist", "analyze")
    assert job.state == JobState.SUCCEEDED, job.error
    d = eng.designs.get("a")
    assert d.constraints is not None and d.constraints.symmetry_pairs[0].a == "M1"
    assert d.stages["netlist"].action == "analyze" and d.stages["netlist"].status == "done"

    assert (await run(eng, "a", "cell")).state == JobState.SUCCEEDED
    assert (await run(eng, "a", "placing")).state == JobState.SUCCEEDED
    place = next(r for r in Spy.seen if isinstance(r, PlaceRequest))
    assert place.constraints is not None and place.constraints.symmetry_pairs[0].b == "M2"
    create = Spy.seen[0]
    assert create.constraints is not None  # type: ignore[attr-defined]
    assert eng.jobs.get(job.id).result["constraints"]["symmetry_pairs"]  # type: ignore[index]


async def test_params_override_design_constraints(eng: Engine) -> None:
    eng.designs.create("a", netlist_text=NETLIST, top="ota")
    await run(eng, "a", "netlist", "analyze")
    await run(eng, "a", "cell")
    override = {"aspect_ratio": 2.0}
    await run(eng, "a", "placing", constraints=override)
    place = next(r for r in Spy.seen if isinstance(r, PlaceRequest))
    assert place.constraints is not None
    assert place.constraints.aspect_ratio == 2.0 and place.constraints.symmetry_pairs == []


def test_build_request_constraints_and_generate(tmp_path: Path) -> None:
    store = DesignStore(tmp_path / "d")
    d = store.create("x", pdk="p", netlist_text=NETLIST, top="ota")
    act = get_stage("generation").action("generate")
    assert "constraints" not in build_request(store, d, act, {}, None)["spec"]
    d.constraints = Constraints(symmetry_pairs=[SymmetryPair(a="M1", b="M2")])
    req = build_request(store, d, act, {}, None)
    assert req["spec"]["constraints"]["symmetry_pairs"][0]["a"] == "M1"
    d.constraints = Constraints()  # empty constraints add nothing
    assert "constraints" not in build_request(store, d, act, {}, None)["spec"]


async def test_from_template_and_check(eng: Engine) -> None:
    eng.designs.create("a")
    job = await run(eng, "a", "netlist", "from_template", template="x")
    assert job.state == JobState.SUCCEEDED, job.error
    assert eng.designs.read_netlist(eng.designs.get("a")) == NETLIST
    await run(eng, "a", "cell")
    chk = await run(eng, "a", "verification", "check")
    assert (
        chk.result["violations"] == 2
        and "2 violations" in eng.designs.get("a").stages["verification"].summary
    )


async def test_place_metrics_in_result(eng: Engine) -> None:
    eng.designs.create("a", netlist_text=NETLIST, top="ota")
    await run(eng, "a", "cell")
    job = await run(eng, "a", "placing")
    assert job.result is not None and job.result["metrics"] == {"hpwl_um": 1.5}


# ---- layout ref compatibility ----------------------------------------------------------------


def _run_owner(ref: str, label: str, no_gds: str | None = None) -> type[FakeBackend]:
    """A backend owning the run-directory layout kind `ref` (its `ref*` features)."""

    class Owner(FakeBackend):
        def capabilities(self) -> Any:
            caps = super().capabilities()
            feats: dict[str, Any] = {"ref": ref, "ref_label": label}
            if no_gds:
                feats["ref_no_gds"] = no_gds
            caps["layout.create_from_netlist"] = CapabilityInfo(features=feats)
            return caps

    return Owner


async def test_run_directory_layouts_belong_to_the_backend_declaring_the_kind(
    eng: Engine,
) -> None:
    eng.registry.register(_run_owner("native", "native engine"), name="nat")
    eng.registry.register(_run_owner("magical_run", "MAGICAL"), name="mag")
    eng.registry.register(
        _run_owner("align_run", "ALIGN", "layout is an ALIGN placement run: only align can "
                   "continue it (route first)"), name="align",
    )
    d = eng.designs.create("a", netlist_text=NETLIST)
    d.layout = LayoutRef(kind="native", backend="nat", run_dir="/r", cell="top")
    rej = await compatible(eng, "routing", "route", "spy", d)
    assert not rej.ok and "nat" in rej.reason and "only nat" in rej.reason
    d.layout = LayoutRef(kind="native", backend="spy", run_dir="/r")
    assert (await compatible(eng, "routing", "route", "spy", d)).ok
    d.layout = LayoutRef(kind="native", backend="nat", run_dir="/r", preview_path="/r/p.gds")
    other = await compatible(eng, "verification", "drc", "spy", d)
    assert other.ok and not other.needs_export and "native engine run's GDS preview" in other.reason
    # a ref that names no owner: the backend declaring its kind owns it
    d.layout = LayoutRef(kind="magical_run", run_dir="/m")
    rej = await compatible(eng, "verification", "drc", "spy", d)
    assert not rej.ok and "MAGICAL" in rej.reason and "only mag can continue" in rej.reason
    d.layout = LayoutRef(kind="magical_run", run_dir="/m", preview_path="/m/p.gds")
    assert (await compatible(eng, "verification", "drc", "spy", d)).ok
    d.layout = LayoutRef(kind="align_run", backend="align", run_dir="/a")
    rej = await compatible(eng, "routing", "route", "spy", d)
    assert not rej.ok and "only align can continue" in rej.reason
    d.layout = LayoutRef(kind="align_run", backend="align", run_dir="/a", preview_path="/a/p.gds")
    assert (await compatible(eng, "verification", "drc", "spy", d)).ok


def test_build_request_uses_preview_for_layout_path(tmp_path: Path) -> None:
    store = DesignStore(tmp_path / "d")
    d = store.create("x", netlist_text=NETLIST)
    d.layout = LayoutRef(kind="native", backend="native", run_dir="/r", preview_path="/r/p.gds")
    req = build_request(store, d, get_stage("verification").action("drc"), {}, None)
    assert req["layout_path"] == "/r/p.gds"


# ---- extra stages -----------------------------------------------------------------------------


async def test_extra_stage_registration(eng: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stages_mod, "_EXTRA", {})
    sd = StageDef.model_validate(
        {
            "id": "legalize",
            "label": "Legalize",
            "default_action": "run",
            "actions": [{"id": "run", "label": "Run", "op": None}],
        }
    )
    register_stage(sd)
    assert get_stage("legalize") is sd
    assert [s.id for s in all_stages()][-1] == "legalize"
    with pytest.raises(ValueError):
        register_stage(StageDef(id="cell", label="x", default_action="a", actions=[]))
    d = eng.designs.create("a", netlist_text=NETLIST)
    assert "legalize" in [s.id for s in await stage_statuses(eng, d)]


def test_stage_entry_points(monkeypatch: pytest.MonkeyPatch) -> None:
    from importlib.metadata import EntryPoint

    monkeypatch.setattr(stages_mod, "_EXTRA", {})
    monkeypatch.setattr(stages_mod, "_stage_eps_loaded", False)
    monkeypatch.setattr(stages_mod, "stage_load_errors", {})
    eps = [
        EntryPoint("good", "tests.unit.test_plugins_core:EXTRA_STAGE", "aicdo.stages"),
        EntryPoint("bad", "tests.unit.nowhere:X", "aicdo.stages"),
    ]
    monkeypatch.setattr(stages_mod, "entry_points", lambda group: eps)
    assert [s.id for s in all_stages()][-1] == "extra"
    assert "bad" in stages_mod.stage_load_errors


EXTRA_STAGE = StageDef.model_validate(
    {"id": "extra", "label": "Extra", "default_action": "go", "actions": []}
)


# ---- bench ------------------------------------------------------------------------------------


def test_expand_matrix() -> None:
    cases = expand_matrix(["p1", "p2"], ["r1"], ["d1", "d2"], {"p1": {"k": 1}}, {"r1": {"w": 2}})
    assert len(cases) == 4
    assert cases[0] == BenchCase(
        design="d1", placer="p1", router="r1", placer_options={"k": 1}, router_options={"w": 2}
    )
    assert [(c.design, c.placer) for c in cases] == [
        ("d1", "p1"), ("d1", "p2"), ("d2", "p1"), ("d2", "p2")
    ]  # fmt: skip
    place_only = expand_matrix(["p"], [], ["d"])
    assert [(c.placer, c.router) for c in place_only] == [("p", None)]
    assert expand_matrix([], ["r"], ["d"]) == [] and expand_matrix(["p"], [], []) == []


async def test_run_matrix_with_fakes(tmp_path: Path) -> None:
    calls: list[BenchCase] = []

    def run_one(case: BenchCase) -> dict[str, Any]:
        calls.append(case)
        if case.placer == "bad":
            raise RuntimeError("boom")
        if case.router == "err":
            return {"error": "no route", "hpwl_um": 1.0}
        return {"hpwl_um": 2.5 if case.placer == "rows" else 3.5, "shorts": 0}

    rep = await run_matrix(["rows", "anneal", "bad"], ["maze", "err"], ["ota"], run_one)
    assert len(calls) == 6 and len(rep.rows) == 6
    ok = [r for r in rep.rows if r.ok]
    assert len(ok) == 2 and {r.placer for r in ok} == {"rows", "anneal"}
    bad = [r for r in rep.rows if r.placer == "bad"]
    assert all(r.error == "RuntimeError: boom" for r in bad)
    assert next(r for r in rep.rows if r.router == "err").error == "no route"
    csv = rep.to_csv().splitlines()
    assert csv[0] == "design,placer,router,ok,runtime_s,error,hpwl_um,shorts"
    assert csv[1].startswith("ota,rows,maze,True,") and csv[1].endswith(",,2.5,0")
    md = rep.to_markdown().splitlines()
    assert md[0].startswith("| design | placer | router |") and md[1].startswith("|---|")
    assert len(md) == 8
    csv_path, md_path = rep.write(tmp_path / "out")
    assert csv_path.read_text() == rep.to_csv() and md_path.read_text() == rep.to_markdown()


async def test_run_matrix_async_hook_and_empty() -> None:
    async def run_one(case: BenchCase) -> dict[str, Any]:
        return {"area": 1}

    rep = await run_matrix(["p"], [], ["d"], run_one)
    assert [r.metrics for r in rep.rows] == [{"area": 1}]
    empty = await run_matrix([], ["r"], ["d"], run_one)
    assert empty.rows == []
    assert empty.to_csv() == "design,placer,router,ok,runtime_s,error\n"
    assert "(no runs)" in empty.to_markdown()
    assert (await run_cases([], run_one)).rows == []
    assert isinstance(BenchReport().model_dump(), dict)


def test_build_request_lvs_uses_library_netlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LVS of a library-built layout compares against the library's M-card netlist, top = cell."""
    from aicdo.ir.devicelib import DeviceLibrary

    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    (lib_dir / "netlist_lvs.sp").write_text(".subckt ota5t a\n.ends\n")
    lib = DeviceLibrary(producer="native", pdk="ihp-sg13g2", cell="ota5t", dir=str(lib_dir))
    monkeypatch.setattr(stages_mod, "_library_of", lambda ref: lib if ref.device_lib else None)
    store = DesignStore(tmp_path / "d")
    d = store.create("x", netlist_text=NETLIST)
    d.top = None
    d.layout = LayoutRef(kind="session", backend="aicl-copilot-studio", canvas="aicdo_x", device_lib="/l.json")  # noqa: E501
    export = LayoutRef(kind="gds", path="/e/aicdo_x.gds", cell="aicdo_x")
    act = get_stage("verification").action("lvs")
    req = build_request(store, d, act, {}, None, export)
    assert req["netlist_path"] == str(lib_dir / "netlist_lvs.sp") and req["top"] == "ota5t"
    assert req["layout_path"] == "/e/aicdo_x.gds"
    own = build_request(store, d, act, {"netlist_path": "/mine.sp"}, None, export)
    assert own["netlist_path"] == "/mine.sp"
