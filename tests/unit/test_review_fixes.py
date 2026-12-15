"""Regression tests for the end-to-end review fixes (design PDK, preview cell, bench, ...)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from aicdo.backends.base import BackendContext
from aicdo.backends.fake import FakeBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.cli.main import app
from aicdo.cli.params import build_stage_params
from aicdo.core.jobs import Job, JobManager, JobState
from aicdo.core.layoutview import resolve_gds, routing_nets
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.physical import Routing, ViaInst, Wire
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import PlaceRequest
from aicdo.plugins.bench import BenchCase
from aicdo.plugins.benchflow import run_case
from tests.conftest import make_engine

NETLIST = "* ota\n.subckt ota a b\nR1 a b 1k\n.ends\n"
runner = CliRunner()


# ---- A: the design PDK reaches the backend -------------------------------------------------


class PdkSpy(FakeBackend):
    name = "fake"
    seen: list[str | None] = []

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op.startswith("layout."):
            PdkSpy.seen.append(ctx.pdk)
        return await super().handle(op, request, ctx)


async def test_design_pdk_overrides_project_pdk(tmp_path: Path) -> None:
    reg = BackendRegistry(discover=False)
    reg.register(PdkSpy)
    eng = make_engine(tmp_path / "p", reg, 'pdk = "ihp-sg13g2"\n')
    eng.designs.create("d", pdk="Bulk65nm", netlist_text=NETLIST)
    eng.designs.create("e", pdk=None, netlist_text=NETLIST)
    PdkSpy.seen.clear()
    for name in ("d", "e"):
        job = await eng.flow.run_stage(name, "cell", backend="fake")
        await eng.jobs.wait(job.id)
        job = await eng.flow.run_stage(name, "placing", backend="fake")
        await eng.jobs.wait(job.id)
    assert PdkSpy.seen == ["Bulk65nm", "Bulk65nm", "ihp-sg13g2", "ihp-sg13g2"]
    await eng.aclose()


# ---- B / D: preview cell, per-net colours ---------------------------------------------------


async def test_resolve_gds_uses_preview_cell(tmp_path: Path) -> None:
    gds = tmp_path / "OTA_0.placement.gds"
    gds.write_bytes(b"x")
    ref = LayoutRef(
        kind="align_run", run_dir=str(tmp_path), cell="ota", preview_path=str(gds),
        preview_cell="OTA_0",
    )  # fmt: skip
    design = SimpleNamespace(layout=ref)
    eng: Any = None
    assert await resolve_gds(eng, design) == (str(gds), "OTA_0")  # type: ignore[arg-type]
    plain = LayoutRef(kind="align_run", run_dir=str(tmp_path), cell="ota", preview_path=str(gds))
    assert await resolve_gds(eng, SimpleNamespace(layout=plain)) == (str(gds), "ota")  # type: ignore[arg-type]


def test_view_script_falls_back_to_top_cell() -> None:
    from aicdo.backends.klayout.scripts import build_script

    script = build_script("layout.view_dump")
    assert "ly.cell(want) is not None" in script and "tops[0]" in script
    compile(script, "view.py", "exec")


def _routing() -> Routing:
    return Routing(
        wires=[
            Wire(net="n1", layer="Metal2", width=100, points=[{"x": 0, "y": 0}, {"x": 10, "y": 0}])
        ],
        vias=[ViaInst(net="n1", via="Via1", x=0, y=0)],
    )


def test_routing_nets_for_routed_gds_and_stale(tmp_path: Path) -> None:
    import os

    run = tmp_path / "native"
    run.mkdir()
    (run / "problem.json").write_text("{}")
    (run / "routed.gds").write_bytes(b"x")
    (run / "placement.json").write_text("{}")
    (run / "routing.json").write_text(_routing().model_dump_json())
    os.utime(run / "placement.json", (1, 1))
    routed = LayoutRef(kind="gds", path=str(run / "routed.gds"), cell="ota", backend="native")
    nets = routing_nets(routed)
    assert nets is not None and nets.wires[0].net == "n1" and len(nets.vias) == 1
    placed = LayoutRef(kind="native", run_dir=str(run), cell="ota", backend="native")
    assert routing_nets(placed) is not None
    os.utime(run / "routing.json", (1, 1))  # re-placed after routing: the routing is stale
    os.utime(run / "placement.json", (5, 5))
    assert routing_nets(placed) is None and routing_nets(routed) is None
    # a GDS outside a native run dir has no nets
    other = tmp_path / "x.gds"
    other.write_bytes(b"x")
    assert routing_nets(LayoutRef(kind="gds", path=str(other))) is None


def test_native_place_deletes_stale_routing() -> None:
    src = Path("src/aicdo/backends/native/__init__.py").read_text()
    assert '(run / "routing.json").unlink(missing_ok=True)' in src


# ---- C: MAGICAL one-shot maps IHP models ---------------------------------------------------


def test_magical_generate_maps_ihp_models(tmp_path: Path) -> None:
    from aicdo.backends.magical import MagicalBackend
    from aicdo.ir.cellspec import CellSpec
    from aicdo.ops.catalogue import GenerateRequest

    nl = Path("tests/fixtures/xschem/ota5t.spice")
    req = GenerateRequest(spec=CellSpec(name="ota5t", pdk="mockPDK", netlist_path=str(nl)))
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", settings={})
    (tmp_path / "run").mkdir()
    be = MagicalBackend()
    flow, top = be._stage_netlist(req, ctx, tmp_path / "run")
    text = (tmp_path / "run" / "ota5t.sp").read_text()
    assert "sg13_lv" not in text and "nch" in text and "pch" in text
    assert top == "ota5t" and flow.is_file()


# ---- E: dotted -p keys nest -----------------------------------------------------------------


def test_stage_params_nest_and_type() -> None:
    from aicdo.cli.main import _stage_params

    got = _stage_params("placing", None, ["placer=rows", "options.iters=3", "options.a.b=x"])
    assert got == {"placer": "rows", "options": {"iters": 3, "a": {"b": "x"}}}
    assert build_stage_params(None, ["k.j=1"]) == {"k": {"j": 1}}
    assert _stage_params("nope", None, ["a.b=1"]) == {"a": {"b": 1}}
    assert "options" in PlaceRequest.model_fields


# ---- F / G: bench on scratch designs with DRC/LVS columns ------------------------------------


class FakeRuntime:
    """Just enough Runtime for run_case, recording what happens."""

    remote = False

    def __init__(self, drc_fail: bool = False) -> None:
        self.designs: dict[str, SimpleNamespace] = {
            "real": SimpleNamespace(name="real", pdk="ihp", top="ota")
        }
        self.calls: list[tuple[str, str, str | None, dict[str, Any]]] = []
        self.deleted: list[str] = []
        self.jobs: dict[str, Job] = {}
        self.drc_fail = drc_fail

    async def design_get(self, name: str) -> Any:
        return self.designs[name]

    async def design_netlist(self, name: str) -> str:
        return NETLIST

    async def design_new(self, name: str, pdk: Any, top: Any, netlist: Any) -> Any:
        self.designs[name] = SimpleNamespace(name=name, pdk=pdk, top=top)
        return self.designs[name]

    async def design_delete(self, name: str) -> None:
        self.deleted.append(name)
        del self.designs[name]

    async def stage_run(
        self, design: str, stage: str, action: str | None, backend: str | None, params: Any
    ) -> Job:
        self.calls.append((design, stage, action, params if stage != "cell" else {}))
        job = Job(id=f"j{len(self.calls)}", op=stage, backend=backend or "", request={}, run_dir="")
        job.state = JobState.SUCCEEDED
        res: dict[str, Any] = {"ok": True}
        if stage == "cell":
            res["layout"] = {"kind": "native", "run_dir": "/run/x", "cell": "ota"}
        if stage == "placing":
            res["metrics"] = {"hpwl_um": 5.0}
        if stage == "routing":
            res["metrics"] = {"wirelength_um": 9.0}
        if action == "drc":
            if self.drc_fail:
                job.state = JobState.FAILED
                job.error = "klayout crashed"
            res["violations"] = 3
        if action == "lvs":
            res["match"] = True
        job.result = res
        self.jobs[job.id] = job
        return job

    async def events(self, job_id: str) -> Any:
        for _ in ():
            yield _

    async def job(self, job_id: str) -> Job:
        return self.jobs[job_id]


async def test_bench_runs_on_scratch_copy_with_verify() -> None:
    rt = FakeRuntime()
    case = BenchCase(design="real", placer="rows", router="maze", placer_options={"k": 1})
    m = await run_case(rt, case, "native", True, "t")  # type: ignore[arg-type]
    assert m["hpwl_um"] == 5.0 and m["wirelength_um"] == 9.0
    assert m["drc_violations"] == 3 and m["lvs_match"] is True
    names = {c[0] for c in rt.calls}
    assert "real" not in names and len(names) == 1  # the real design is never run on
    scratch = names.pop()
    assert (
        scratch.startswith("bench-t-") and rt.deleted == [scratch] and list(rt.designs) == ["real"]
    )
    stages = [(c[1], c[2]) for c in rt.calls]
    assert stages == [
        ("cell", None), ("placing", None), ("routing", None),
        ("verification", "drc"), ("verification", "lvs"),
    ]  # fmt: skip
    lvs = rt.calls[-1][3]
    assert lvs == {"netlist_path": "/run/x/netlist_lvs.sp"}  # native: M-card netlist


async def test_bench_no_verify_and_verify_error() -> None:
    rt = FakeRuntime()
    m = await run_case(rt, BenchCase(design="real", placer="rows", router="maze"), "native", False)  # type: ignore[arg-type]
    assert "drc_violations" not in m and len(rt.calls) == 3
    rt = FakeRuntime(drc_fail=True)
    m = await run_case(rt, BenchCase(design="real", placer="rows", router="maze"), "native", True)  # type: ignore[arg-type]
    assert m["drc_violations"] is None and "klayout crashed" in m["verify_error"]
    rt = FakeRuntime()  # placement only: nothing to verify
    m = await run_case(rt, BenchCase(design="real", placer="rows"), "native", True)  # type: ignore[arg-type]
    assert "lvs_match" not in m


def test_cli_bench_leaves_design_untouched(
    tmp_path: Path, registry: BackendRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aicdo.cli import runtime
    from aicdo.core.engine import Engine
    from aicdo.core.project import Project

    monkeypatch.setattr("aicdo.plugins.registry._entry_point_entries", lambda: [])
    r = tmp_path / "proj"
    r.mkdir()
    (r / "aicdo.toml").write_text('pdk = "ihp-sg13g2"\n')
    monkeypatch.setattr(runtime, "make_engine", lambda p: Engine(Project.load(p), registry))
    monkeypatch.delenv("AICDO_SERVER", raising=False)
    nl = tmp_path / "n.sp"
    nl.write_text(NETLIST)
    base = ["--project", str(r)]
    assert runner.invoke(app, [*base, "design", "new", "d1", "-n", str(nl)]).exit_code == 0
    before = (r / ".aicdo" / "designs" / "d1" / "design.json").read_text()
    res = runner.invoke(app, [*base, "bench", "--placers", "x", "--designs", "d1", "--no-verify"])
    assert res.exit_code == 1  # no native backend in the test registry: the row fails
    assert (r / ".aicdo" / "designs" / "d1" / "design.json").read_text() == before
    designs = sorted(p.name for p in (r / ".aicdo" / "designs").iterdir())
    assert designs == ["d1"]  # the scratch design is gone


# ---- J: jobs written by another process are visible ----------------------------------------


async def test_job_manager_sees_other_process_jobs(tmp_path: Path) -> None:
    server = JobManager(tmp_path)
    cli = JobManager(tmp_path)  # another process on the same project

    async def ok(jc: Any) -> dict[str, Any]:
        return {"ok": True}

    job = cli.submit("verify.drc", "fake", {}, ok)
    await cli.wait(job.id)
    assert server.get(job.id).state == JobState.SUCCEEDED
    assert job.id in [j.id for j in server.list()]
    job2 = cli.submit("verify.drc", "fake", {}, ok)
    await cli.wait(job2.id)
    assert [j.id for j in server.list()][-1] == job2.id
    mine = server.submit("verify.drc", "fake", {}, ok)
    await server.wait(mine.id)
    assert int(mine.id.split("-")[0]) > int(job2.id.split("-")[0])  # no seq reuse
    cli.close()
    server.close()


# ---- I: MAGICAL router worker stays in the run dir -----------------------------------------


def test_plugin_host_work_dir_changes_and_restores_cwd(tmp_path: Path) -> None:
    import importlib.util
    import os

    spec = importlib.util.spec_from_file_location(
        "ph_under_test", "src/aicdo/backends/magical/plugin_host.py"
    )
    assert spec and spec.loader
    host: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)
    seen: list[str] = []

    def inner(ctx: dict[str, Any]) -> None:
        host._work_dir(ctx)
        seen.append(os.getcwd())

    work = host._restore_cwd(inner)
    start = os.getcwd()
    work({"run_dir": str(tmp_path / "run")})
    assert seen == [str((tmp_path / "run").resolve())] and os.getcwd() == start


def test_pdk_resolve_expands_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from aicdo.pdks import load_pdk

    monkeypatch.setenv("HOME", str(tmp_path))
    desc = load_pdk("ihp-sg13g2", "~/pdk")
    got = desc.resolve(desc.layer_properties)
    assert got is not None and str(got).startswith(str(tmp_path / "pdk"))


# ---- stage views: the layout ref after create / place / route ------------------------------


@pytest.mark.parametrize(
    ("op", "layout", "gds_name"),
    [
        (
            "layout.create_from_netlist",
            {
                "kind": "native",
                "run_dir": "RUN",
                "cell": "ota",
                "preview_path": "RUN/p.gds",
                "preview_cell": "ota_devices",
            },
            "p.gds",
        ),
        (
            "layout.place",
            {"kind": "magical_run", "run_dir": "RUN", "cell": "ota", "preview_path": "RUN/pl.gds"},
            "pl.gds",
        ),
        ("layout.route", {"kind": "gds", "path": "RUN/r.gds", "cell": "ota"}, "r.gds"),
    ],
)
async def test_apply_result_keeps_the_viewable_gds(
    tmp_path: Path, op: str, layout: dict[str, Any], gds_name: str
) -> None:
    from aicdo.core.design import DesignStore
    from aicdo.core.stages import StageAction, apply_result

    run = tmp_path / "run"
    run.mkdir()
    (run / gds_name).write_bytes(b"x")
    layout = {
        k: (v.replace("RUN", str(run)) if isinstance(v, str) else v) for k, v in layout.items()
    }
    store = DesignStore(tmp_path / "designs")
    design = store.create("d")
    apply_result(
        store, design, "cell", StageAction(id="a", label="a", op=op), "j1", "native", {}, {},
        {"ok": True, "layout": layout, "artifacts": []}, None,
    )  # fmt: skip
    assert design.layout is not None
    gds, cell = await resolve_gds(None, design)  # type: ignore[arg-type]
    assert Path(gds).name == gds_name
    assert cell == (layout.get("preview_cell") or "ota")


def test_layout_cell_of_follows_the_path_used() -> None:
    from aicdo.core.stages import layout_cell_of

    run = {"kind": "native", "cell": "ota_5t", "backend": "magical", "run_dir": "/r",
           "preview_path": "/r/devices_preview.gds"}  # fmt: skip
    assert layout_cell_of(LayoutRef(**run, preview_cell="ota_5t_devices")) == "ota_5t_devices"
    assert layout_cell_of(LayoutRef(**run)) == "ota_5t"
    gds = LayoutRef(kind="gds", path="/x.gds", cell="TOP", preview_cell="OTHER")
    assert layout_cell_of(gds) == "TOP"
