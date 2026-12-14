"""`analace-kernel` against a fake `analace-kernel-headless`
(tests/fixtures/analace_kernel/fake_headless.py):
the request/reply plumbing, op mapping, orientations, placement JSON, library import planning,
the probe and the worker restart recovery."""

from __future__ import annotations

import json
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.aicl import placement as editor_placement
from aicdo.backends.analace_kernel import AnalaceKernelBackend, imports
from aicdo.backends.analace_kernel import algorithms as algos
from aicdo.backends.analace_kernel import placement as lplacement
from aicdo.backends.analace_kernel import worker as wmod
from aicdo.backends.analace_kernel.worker import (
    Worker,
    WorkerDied,
    WorkerError,
    WorkerTimeout,
    WorkerUnavailable,
)
from aicdo.backends.base import BackendContext, UnsupportedOperation
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.artifact import ArtifactKind
from aicdo.ir.cellspec import Constraints, MatchingGroup, PlacementStyle
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.physical import ORIENTS, PlacedInstance, Placement, PlacementSource
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    ExportLayoutRequest,
    LvsRequest,
    PlaceRequest,
    ReleaseRequest,
    RouteRequest,
)

FAKE = Path(__file__).parent.parent / "fixtures" / "analace_kernel" / "fake_headless.py"
NETLIST = (
    "* ota\n.subckt ota a b c\nXM1 a b c c sg13_lv_nmos w=4u l=0.5u\n"
    "XM2 a a b b sg13_lv_pmos w=6u l=0.5u\n.ends ota\n"
)


def fake_argv() -> list[str]:
    return [sys.executable, str(FAKE), "serve"]


class Fx:
    """A backend, its context factory and the fake worker's request log."""

    def __init__(self, tmp: Path, be: AnalaceKernelBackend, env: dict[str, str]) -> None:
        self.tmp, self.be = tmp, be
        self.log = tmp / "fake.log"
        self.env = {"FAKE_LOG": str(self.log), **env}
        self.netlist = tmp / "ota.spice"
        self.netlist.write_text(NETLIST)

    def ctx(self, name: str = "job", **settings: Any) -> BackendContext:
        return BackendContext(
            project_root=self.tmp,
            run_dir=self.tmp / "runs" / name,
            pdk="ihp-sg13g2",
            settings={"command": fake_argv(), "env": self.env, **settings},
        )

    def calls(self, op: str | None = None) -> list[dict[str, Any]]:
        if not self.log.is_file():
            return []
        rows = [json.loads(ln) for ln in self.log.read_text().splitlines() if ln.strip()]
        return [r["args"] | {"_op": r["op"]} for r in rows if op is None or r["op"] == op]

    async def create(self, name: str = "ota", **kw: Any) -> LayoutRef:
        res = await self.be.handle(
            "layout.create_from_netlist",
            CreateFromNetlistRequest(netlist_path=str(self.netlist), name=name, top="ota", **kw),
            self.ctx("create"),
        )
        assert res.ok, res.messages
        return LayoutRef.model_validate(res.model_dump()["layout"])


@pytest.fixture
async def fx(tmp_path: Path) -> AsyncIterator[Fx]:
    be = AnalaceKernelBackend()
    yield Fx(tmp_path, be, {})
    await be.aclose()


# ---------------------------------------------------------------- worker plumbing


def make_worker(tmp: Path, **env: str) -> Worker:
    return Worker(
        fake_argv(), env={"FAKE_LOG": str(tmp / "w.log"), **env}, cwd=tmp, log_path=tmp / "w.err",
        timeout=30,
    )  # fmt: skip


async def test_request_reply_and_error(tmp_path: Path) -> None:
    w = make_worker(tmp_path)
    try:
        assert (await w.call("version"))["protocol"] == "aicl.headless/1"
        assert w.generation == 1 and w.running
        with pytest.raises(WorkerError) as ei:
            await w.call("design.cells", {"name": "nope"})
        assert ei.value.code == "not_found" and "nope" in ei.value.message
        assert ei.value.op == "design.cells"
        # the worker is still usable after an error reply
        assert (await w.call("processes"))["processes"][0] == "ihpSG13G2"
        # every request carries timeout_s
        rows = [json.loads(ln) for ln in (tmp_path / "w.log").read_text().splitlines()]
        assert all(r["args"]["timeout_s"] == 30.0 for r in rows)
    finally:
        await w.aclose()


async def test_stderr_is_drained_to_the_log(tmp_path: Path) -> None:
    w = make_worker(tmp_path)
    try:
        # more than a pipe buffer of stderr: an undrained pipe would stall the worker
        assert (await w.call("noise", {"kb": 512}))["noise"] is True
    finally:
        await w.aclose()
    text = (tmp_path / "w.err").read_text()
    assert "fake worker started" in text and text.count("xxxx") >= 512


async def test_crash_restarts_on_the_next_call(tmp_path: Path) -> None:
    w = make_worker(tmp_path)
    try:
        await w.call("open", {"process": "ihpSG13G2"})
        w.process = "ihpSG13G2"
        with pytest.raises(WorkerDied) as ei:
            await w.call("crash")
        assert "exit" in str(ei.value) and not w.running
        assert (await w.call("version"))["analace-kernel"] == "0.1.0+fake"
        assert w.generation == 2 and w.restarts == 1
        assert w.process is None and w.abstracts == {}  # a new session
    finally:
        await w.aclose()


async def test_timeout_kills_the_worker_and_it_restarts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wmod, "_GRACE", 0.3)
    w = make_worker(tmp_path)
    try:
        with pytest.raises(WorkerTimeout) as ei:
            await w.call("sleep", {"seconds": 30}, timeout_s=0.2)
        assert "killed" in str(ei.value) and not w.running
        assert (await w.call("version"))["protocol"]
        assert w.restarts == 1
    finally:
        await w.aclose()


async def test_a_line_that_is_not_json_breaks_the_protocol(tmp_path: Path) -> None:
    w = make_worker(tmp_path)
    try:
        with pytest.raises(WorkerDied, match="broke the protocol"):
            await w.call("junk")
        assert (await w.call("version"))["protocol"]
    finally:
        await w.aclose()


async def test_aclose_stops_the_process(tmp_path: Path) -> None:
    w = make_worker(tmp_path)
    await w.call("version")
    proc = w._proc
    assert proc is not None and proc.returncode is None
    await w.aclose()
    assert proc.returncode is not None and not w.running
    await w.aclose()  # idempotent


async def test_missing_command_is_unavailable(tmp_path: Path) -> None:
    w = Worker(["/no/such/worker", "serve"], cwd=tmp_path)
    with pytest.raises(WorkerUnavailable, match="cannot start"):
        await w.call("version")


def test_default_command_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("aicdo.backends.analace_kernel.worker.shutil.which", lambda _n: None)
    assert wmod.default_command(None) is None
    assert wmod.default_command(str(tmp_path)) is None
    venv = tmp_path / ".venv" / "bin"
    venv.mkdir(parents=True)
    (tmp_path / "analace_kernel").mkdir()
    (venv / "python").write_text("")
    argv = wmod.default_command(str(tmp_path))
    assert argv is not None and argv[0] == str(venv / "python") and argv[1] == "-c"
    assert "analace_kernel.bin.headless.cli" in argv[2] and argv[-1] == "serve"
    (venv / "analace-kernel-headless").write_text("")  # a later install provides the console script
    assert wmod.default_command(str(tmp_path)) == [str(venv / "analace-kernel-headless"), "serve"]
    monkeypatch.setattr(
        "aicdo.backends.analace_kernel.worker.shutil.which", lambda n: f"/usr/bin/{n}"
    )
    assert wmod.default_command(None) == ["/usr/bin/analace-kernel-headless", "serve"]


def test_default_command_needs_the_analace_kernel_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("aicdo.backends.analace_kernel.worker.shutil.which", lambda _n: None)
    venv = tmp_path / ".venv" / "bin"
    venv.mkdir(parents=True)
    (venv / "python").write_text("")
    assert wmod.default_command(str(tmp_path)) is None  # python alone, no analace_kernel package

    assert wmod.split_command("a b 'c d'") == ["a", "b", "c d"]
    assert wmod.split_command(["a", 1]) == ["a", "1"]


# ---------------------------------------------------------------- probe


async def test_probe(fx: Fx) -> None:
    res = await fx.be.probe(fx.ctx())
    assert res.available and res.version == "aicl.headless/1 (analace-kernel 0.1.0+fake)"
    d = res.details
    assert d["protocol"] == "aicl.headless/1" and d["processes"] == ["ihpSG13G2", "sky130A"]
    assert d["invalid_processes"] == {"asap7": "no PDK"}
    assert d["placers"] == ["RCA_PLACER"] and "ATLAS_ROUTER" in d["routers"]  # headless only
    assert d["command"] == fake_argv() and d["log"].endswith("worker.log")
    assert d["analace_kernel"] == "0.1.0+fake" and d["warnings"] == []
    assert d["features"] == {
        "abstract.import substrate_nodes": True, "abstract.import subckt": True,
        "abstract.release": True, "design.unroute": True,
    }  # fmt: skip


async def test_probe_of_an_older_worker_lists_what_is_missing(fx: Fx) -> None:
    fx.env["FAKE_LEGACY"] = "1"
    res = await fx.be.probe(fx.ctx())
    assert res.available and not any(res.details["features"].values())


async def test_probe_unavailable_without_a_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("aicdo.backends.analace_kernel.worker.shutil.which", lambda _n: None)
    monkeypatch.delenv("AICL_COP_WORK_DIR", raising=False)
    be = AnalaceKernelBackend()
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path, settings={})
    res = await be.probe(ctx)
    assert not res.available and "no worker command" in res.details["error"]
    res = await be.probe(
        BackendContext(
            project_root=tmp_path, run_dir=tmp_path, settings={"command": ["/no/such", "serve"]}
        )
    )
    assert not res.available and "not found" in res.details["error"]
    done = await be.handle(
        "layout.release",
        ReleaseRequest(layout=LayoutRef(kind="session", backend="analace-kernel", canvas="x")),
        ctx,
    )
    assert not done.ok and "no worker command" in done.messages[0]
    await be.aclose()


async def test_probe_rejects_another_protocol(fx: Fx) -> None:
    fx.env["FAKE_PROTOCOL"] = "aicl.headless/2"
    res = await fx.be.probe(fx.ctx())
    assert not res.available and "expected" in res.details["error"]


# ---------------------------------------------------------------- op mapping


async def test_create_maps_to_from_netlist_and_arranges_side_by_side(fx: Fx) -> None:
    ref = await fx.create(
        options={"split_structures": True},
        constraints=Constraints(
            matching_groups=[
                MatchingGroup(
                    devices=["XM1", "XM2"], style=PlacementStyle.INTERDIGITATED, name="dp"
                )
            ]
        ),
    )
    assert ref.kind == "session" and ref.backend == "analace-kernel" and ref.canvas == "aicdo_ota"
    assert ref.preview_path and Path(ref.preview_path).is_file()
    (opn,) = fx.calls("open")
    assert opn["process"] == "ihpSG13G2" and opn["library"].endswith("analace-kernel/library")
    (build,) = fx.calls("design.from_netlist")
    assert build["name"] == "aicdo_ota" and build["top"] == "ota"
    assert build["path"] == str(fx.netlist.resolve())
    assert build["options"] == {"split_structures": True}
    assert build["groups"] == [{"devices": ["XM1", "XM2"], "style": "interdigitated", "name": "dp"}]
    (apply,) = fx.calls("placement.apply")  # arrange: side by side (the default)
    assert apply["placement"]["schema"] == "aicl.placement/1" and apply["strict"] is True
    assert [i["name"] for i in apply["placement"]["instances"]] == ["dp"]
    (exp,) = fx.calls("export.gds")  # the preview GDS, with outline and port labels
    assert exp["boundary"] is True and exp["labels"] == "ports"


async def test_create_as_built_and_replaces_a_design_of_that_name(fx: Fx) -> None:
    await fx.create(options={"arrange": "as built"})
    assert not fx.calls("placement.apply")
    res = await fx.be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(fx.netlist), name="ota", top="ota"),
        fx.ctx("again"),
    )
    assert res.ok and any("released the existing design aicdo_ota" in m for m in res.messages)
    assert len(fx.calls("design.release")) == 1


async def test_create_with_a_missing_netlist_fails_clearly(fx: Fx) -> None:
    res = await fx.be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(fx.tmp / "none.sp"), name="x"),
        fx.ctx(),
    )
    assert not res.ok and "not found" in res.messages[0]


async def test_place_maps_placer_options_and_exports_the_placement(fx: Fx) -> None:
    ref = await fx.create()
    res = await fx.be.handle(
        "layout.place",
        PlaceRequest(
            layout=ref, netlist_path=str(fx.netlist),
            options={"placer.quick": "true", "placer.steps": "5", "placer.constraints.aspect": 2,
                     "legalize": True},
        ),
        fx.ctx("place"),
    )  # fmt: skip
    assert res.ok, res.messages
    (place,) = fx.calls("place")
    assert place["placer"] == "RCA_PLACER"  # the default engine
    assert place["options"] == {"quick": True, "steps": 5}
    assert place["constraints"] == {"aspect": 2.0}
    assert len(fx.calls("legalize")) == 1  # only when asked
    assert any("legalized" in m for m in res.messages)
    plc = next(a for a in res.artifacts if a.kind == ArtifactKind.PLACEMENT)
    placement = Placement.model_validate_json(Path(plc.path).read_text())
    assert placement.source is not None and placement.source.backend == "analace-kernel"
    assert [p.name for p in placement.placements] == ["XM1", "XM2"]


async def test_place_without_legalize_option_does_not_legalize(fx: Fx) -> None:
    ref = await fx.create()
    res = await fx.be.handle(
        "layout.place", PlaceRequest(layout=ref, placer="RCA", netlist_path=str(fx.netlist)),
        fx.ctx("place"),
    )  # fmt: skip
    assert res.ok and not fx.calls("legalize")


async def test_bad_placer_options_are_refused_before_the_worker(fx: Fx) -> None:
    ref = await fx.create()
    for opts, what in (
        ({"placer.nope": 1}, "has no option 'nope'"),
        ({"placer.engine": "z"}, "is not one of a, b"),
        ({"placer.steps": "many"}, "is not a integer"),
        ({"placer.constraints.nope": 1}, "no constraint 'nope'"),
    ):
        res = await fx.be.handle(
            "layout.place", PlaceRequest(layout=ref, options=opts), fx.ctx("place")
        )
        assert not res.ok and what in res.messages[0], (opts, res.messages)
    assert not fx.calls("place")
    res = await fx.be.handle(
        "layout.place", PlaceRequest(layout=ref, placer="ARC_PLACER"), fx.ctx("place")
    )
    assert not res.ok and "not offered by the headless worker" in res.messages[0]


async def test_route_maps_router_and_reports_failed_nets(fx: Fx) -> None:
    fx.env["FAKE_FAIL_NETS"] = "n2"
    ref = await fx.create()
    placed = await fx.be.handle(
        "layout.place", PlaceRequest(layout=ref, netlist_path=str(fx.netlist)), fx.ctx("p")
    )
    res = await fx.be.handle(
        "layout.route",
        RouteRequest(
            layout=ref, router="ATLAS", options={"router.power_mode": "mesh", "hierarchy": False}
        ),
        fx.ctx("r"),
    )
    assert placed.ok and not res.ok  # a failed net fails the job
    (route,) = fx.calls("route")
    assert route["router"] == "ATLAS_ROUTER" and route["options"] == {"power_mode": "mesh"}
    assert route["hierarchy"] is False and route["name"] == "aicdo_ota"
    assert "warning: net n2 failed to route" in res.messages
    assert any("1 net(s) not routed" in m for m in res.messages)
    m = res.model_dump()["metrics"]
    assert (m["routed_nets"], m["failed_nets"], m["route_stat_nets"]) == (2, 1, 3)
    # the partial layout is exported so it can be looked at
    assert any(a.kind == ArtifactKind.GDS for a in res.artifacts)


async def test_route_ok_with_nets_and_export(fx: Fx) -> None:
    ref = await fx.create()
    res = await fx.be.handle(
        "layout.route",
        RouteRequest(layout=ref, nets=["n1"], options={"export_gds": True}),
        fx.ctx("r"),
    )
    assert res.ok, res.messages
    (route,) = fx.calls("route")
    assert route["nets"] == ["n1"] and route["router"] == "ATLAS_ROUTER"
    gds = [a for a in res.artifacts if a.kind == ArtifactKind.GDS]
    assert gds and Path(gds[0].path).is_file()
    assert res.model_dump()["layout"]["preview_path"] == gds[0].path


async def test_route_twice_unroutes_first(fx: Fx) -> None:
    ref = await fx.create()
    first = await fx.be.handle("layout.route", RouteRequest(layout=ref), fx.ctx("r1"))
    again = await fx.be.handle("layout.route", RouteRequest(layout=ref), fx.ctx("r2"))
    assert first.ok and again.ok, again.messages
    assert any("dropped its routes (design.unroute, placement kept)" in m for m in again.messages)
    assert [c["_op"] for c in fx.calls() if c["_op"] in ("route", "design.unroute")] == [
        "route",
        "design.unroute",
        "route",
    ]
    # a design that is not routed yet is not unrouted
    ref2 = await fx.create("other")
    await fx.be.handle("layout.route", RouteRequest(layout=ref2), fx.ctx("r3"))
    assert len(fx.calls("design.unroute")) == 1


async def test_route_twice_explains_the_worker_state_error(fx: Fx) -> None:
    fx.env["FAKE_LEGACY"] = "1"  # a worker without design.unroute
    ref = await fx.create()
    first = await fx.be.handle("layout.route", RouteRequest(layout=ref), fx.ctx("r1"))
    again = await fx.be.handle("layout.route", RouteRequest(layout=ref), fx.ctx("r2"))
    assert first.ok and not again.ok
    assert "cannot re-route a routed design" in again.messages[0] and "[state]" in again.messages[0]


async def test_layout_of_another_backend_is_refused(fx: Fx) -> None:
    for layout in (
        LayoutRef(kind="session", backend="aicl-copilot-studio", canvas="c"),
        LayoutRef(kind="gds", path=str(fx.netlist)),
    ):
        with pytest.raises(
            UnsupportedOperation, match="needs a session layout from analace-kernel"
        ):
            await fx.be.handle("layout.route", RouteRequest(layout=layout), fx.ctx())


async def test_export_gds_and_release(fx: Fx) -> None:
    ref = await fx.create()
    out = fx.tmp / "out" / "x.gds"
    res = await fx.be.handle(
        "layout.export_gds",
        ExportLayoutRequest(layout_path=str(ref.canvas), out_path=str(out)),
        fx.ctx("x"),
    )
    assert res.ok and out.is_file() and res.artifacts[0].kind == ArtifactKind.GDS
    rel = await fx.be.handle("layout.release", ReleaseRequest(layout=ref), fx.ctx("rel"))
    assert rel.ok and "released design aicdo_ota" in rel.messages[0]
    again = await fx.be.handle("layout.release", ReleaseRequest(layout=ref), fx.ctx("rel"))
    assert again.ok and "not in the worker" in again.messages[0]  # idempotent


async def test_drc_and_lvs_on_a_design(fx: Fx) -> None:
    fx.env["FAKE_DRC"] = "3"
    ref = await fx.create()
    drc = await fx.be.handle("verify.drc", DrcRequest(layout_path=str(ref.canvas)), fx.ctx("d"))
    d = drc.model_dump()
    assert drc.ok and d["violations"] == 3 and d["categories"] == {"M1.a": 3}
    assert d["engine"] == "klayout" and d["deck"] == "/fake/deck.drc" and d["runtime_s"] == 0.5
    assert drc.messages[0].startswith("DRC: 3 violation(s)") and "3 x M1.a" in drc.messages
    assert any(a.kind == ArtifactKind.DRC_REPORT for a in drc.artifacts)
    assert fx.calls("drc")[0]["name"] == "aicdo_ota"
    lvs = await fx.be.handle(
        "verify.lvs",
        LvsRequest(layout_path=str(ref.canvas), netlist_path=str(fx.netlist), top="ota"),
        fx.ctx("l"),
    )
    v = lvs.model_dump()
    assert lvs.ok and v["match"] is True and v["engine"] == "klayout"
    call = fx.calls("lvs")[0]
    # the request netlist is the schematic: flattened, with the design's name as its top
    sch = Path(call["schematic"])
    assert sch.is_file() and ".subckt aicdo_ota" in sch.read_text()
    assert any("request netlist" in m for m in lvs.messages)


async def test_lvs_schematic_option_design_uses_the_workers_own_netlist(fx: Fx) -> None:
    ref = await fx.create()
    res = await fx.be.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=str(ref.canvas), netlist_path=str(fx.netlist),
            options={"schematic": "design"},
        ),
        fx.ctx("l"),
    )  # fmt: skip
    assert res.ok and "schematic" not in fx.calls("lvs")[0]
    bad = await fx.be.handle(
        "verify.lvs",
        LvsRequest(layout_path=str(ref.canvas), netlist_path=str(fx.netlist),
                   options={"schematic": "x"}),
        fx.ctx("l"),
    )  # fmt: skip
    assert not bad.ok


async def test_lvs_mismatch_is_reported(fx: Fx) -> None:
    fx.env["FAKE_LVS"] = "0"
    ref = await fx.create()
    res = await fx.be.handle(
        "verify.lvs", LvsRequest(layout_path=str(ref.canvas), netlist_path=str(fx.netlist)),
        fx.ctx("l"),
    )  # fmt: skip
    assert res.ok and res.model_dump()["match"] is False
    assert res.model_dump()["mismatches"] == ["net n1 differs"]


async def test_lvs_without_a_verdict_is_not_a_mismatch(fx: Fx) -> None:
    fx.env["FAKE_LVS"] = "none"
    ref = await fx.create()
    res = await fx.be.handle(
        "verify.lvs", LvsRequest(layout_path=str(ref.canvas), netlist_path=str(fx.netlist)),
        fx.ctx("l"),
    )  # fmt: skip
    assert res.ok and res.model_dump()["match"] is None
    assert any(m.startswith("LVS: no verdict") for m in res.messages)


async def test_checks_of_a_gds_file(fx: Fx) -> None:
    gds = fx.tmp / "x.gds"
    gds.write_bytes(b"GDS")
    drc = await fx.be.handle(
        "verify.drc", DrcRequest(layout_path=str(gds), cell="top"), fx.ctx("d")
    )
    assert drc.ok
    assert fx.calls("drc")[-1] == {"gds": str(gds.resolve()), "top": "top", "_op": "drc",
                                   "timeout_s": 1800.0}  # fmt: skip
    lvs = await fx.be.handle(
        "verify.lvs", LvsRequest(layout_path=str(gds), cell="top", netlist_path=str(fx.netlist),
                                 top="ota"), fx.ctx("l"),
    )  # fmt: skip
    assert lvs.ok
    call = fx.calls("lvs")[-1]
    assert call["gds"] == str(gds.resolve()) and call["top"] == "top" and "schematic" in call


# ---------------------------------------------------------------- lost session


async def test_checks_of_a_lost_design_use_the_saved_gds(fx: Fx) -> None:
    ref = await fx.create()
    assert ref.preview_path
    await fx.be.aclose()  # the worker (and its designs) is gone
    fx.be = AnalaceKernelBackend()
    drc = await fx.be.handle(
        "verify.drc",
        DrcRequest(layout_path=str(ref.canvas), fallback_gds=ref.preview_path),
        fx.ctx("d"),
    )
    assert drc.ok and any(
        "is not in the AICL worker" in m and "GDS saved after job" in m for m in drc.messages
    )
    assert fx.calls("drc")[-1]["top"] == "aicdo_ota"
    exp = await fx.be.handle(
        "layout.export_gds",
        ExportLayoutRequest(layout_path=str(ref.canvas), fallback_gds=ref.preview_path,
                            out_path=str(fx.tmp / "o.gds")),
        fx.ctx("e"),
    )  # fmt: skip
    assert exp.ok and any("is not in the AICL worker" in m for m in exp.messages)
    none = await fx.be.handle("verify.drc", DrcRequest(layout_path=str(ref.canvas)), fx.ctx("d2"))
    assert not none.ok and "no GDS was saved" in none.messages[0]


async def test_place_after_a_worker_crash_rebuilds_the_design(fx: Fx) -> None:
    ref = await fx.create()
    w = await fx.be._session(fx.ctx())
    assert w._proc is not None
    w._proc.kill()
    await w._proc.wait()
    res = await fx.be.handle(
        "layout.place", PlaceRequest(layout=ref, netlist_path=str(fx.netlist)), fx.ctx("p")
    )
    assert res.ok, res.messages
    assert any("is not in the AICL worker" in m and "recreated it from the netlist" in m
               for m in res.messages)  # fmt: skip
    assert w.restarts == 1
    nolist = await fx.be.handle("layout.place", PlaceRequest(layout=ref), fx.ctx("p2"))
    assert nolist.ok  # the design is back now: no rebuild needed


async def test_place_of_a_lost_design_without_a_netlist_fails(fx: Fx) -> None:
    ref = await fx.create()
    w = await fx.be._session(fx.ctx())
    assert w._proc is not None
    w._proc.kill()
    await w._proc.wait()
    res = await fx.be.handle("layout.place", PlaceRequest(layout=ref), fx.ctx("p"))
    assert not res.ok and "run Cell creation again" in res.messages[0]


async def test_route_of_a_lost_design_rebuilds_from_the_fallback_placement(fx: Fx) -> None:
    ref = await fx.create()
    placed = await fx.be.handle(
        "layout.place", PlaceRequest(layout=ref, netlist_path=str(fx.netlist)), fx.ctx("place")
    )
    plc = next(a for a in placed.artifacts if a.kind == ArtifactKind.PLACEMENT)
    saved = Placement.model_validate_json(Path(plc.path).read_text())
    w = await fx.be._session(fx.ctx())
    assert w._proc is not None
    w._proc.kill()
    await w._proc.wait()
    res = await fx.be.handle(
        "layout.route",
        RouteRequest(layout=ref, netlist_path=str(fx.netlist), name="ota", top="ota",
                     fallback_placement=plc.path),
        fx.ctx("route"),
    )  # fmt: skip
    assert res.ok, res.messages
    assert any("was gone; rebuilt it from the placement of job" in m for m in res.messages)
    assert w.restarts == 1
    apply = fx.calls("placement.apply")[-1]["placement"]["instances"]
    # the saved positions are applied (shifted to the origin, as the handoff does for own devices)
    mine = {i["name"]: (i["x"], i["y"]) for i in apply}
    ox, oy = min(p.x for p in saved.placements), min(p.y for p in saved.placements)
    assert mine == {p.name: (p.x - ox, p.y - oy) for p in saved.placements}
    res2 = await fx.be.handle("layout.route", RouteRequest(layout=ref), fx.ctx("route2"))
    assert res2.ok  # the rebuilt design is routed already: unrouted, then routed again
    assert fx.calls("design.unroute")
    no = await fx.be.handle("layout.release", ReleaseRequest(layout=ref), fx.ctx("rel"))
    assert no.ok


async def test_route_of_a_lost_design_without_a_placement_fails(fx: Fx) -> None:
    ref = await fx.create()
    w = await fx.be._session(fx.ctx())
    assert w._proc is not None
    w._proc.kill()
    await w._proc.wait()
    res = await fx.be.handle("layout.route", RouteRequest(layout=ref), fx.ctx("route"))
    assert not res.ok and "run Placing again" in res.messages[0]


async def test_a_job_that_loses_the_worker_names_the_restart(fx: Fx) -> None:
    ref = await fx.create()
    w = await fx.be._session(fx.ctx())
    await w.call("version")

    async def die(*_a: Any, **_k: Any) -> Any:
        raise WorkerDied("route: the worker exited (code -9) before it answered")

    w.call = die  # type: ignore[method-assign]
    res = await fx.be.handle("layout.route", RouteRequest(layout=ref), fx.ctx("r"))
    assert not res.ok and "restarts on the next call with an empty session" in res.messages[0]


# ---------------------------------------------------------------- handoff


def foreign_placement(backend: str = "native") -> Placement:
    return Placement(
        placements=[
            PlacedInstance(name="XM1", x=0, y=0, orient="MX"),
            PlacedInstance(name="XM2", x=3000, y=0, orient="R270"),
        ],
        source=PlacementSource(
            backend=backend, pdk="ihp-sg13g2", cell="ota", dbu_per_um=1000,
            devices={"XM1": "XM1", "XM2": "XM2"}, sizes={"XM1": (2000, 3000), "XM2": (2000, 3000)},
        ),
    )  # fmt: skip


async def test_handoff_applies_a_foreign_placement_with_worker_orientations(fx: Fx) -> None:
    plc = fx.tmp / "foreign.json"
    plc.write_text(json.dumps(foreign_placement().model_dump(mode="json")))
    res = await fx.be.handle(
        "layout.route",
        RouteRequest(
            layout=LayoutRef(kind="native", run_dir=str(fx.tmp)), netlist_path=str(fx.netlist),
            placement_path=str(plc), name="ota", top="ota",
        ),
        fx.ctx("r"),
    )  # fmt: skip
    assert res.ok, res.messages
    text = "\n".join(res.messages)
    assert "native left no device library" in text and "fresh AICL design aicdo_ota_ho" in text
    (apply,) = fx.calls("placement.apply")
    got = {i["name"]: i["orient"] for i in apply["placement"]["instances"]}
    assert got == {"XM1": "R0_MX", "XM2": "R90"}  # aicdo MX / R270 in the worker's names
    assert res.model_dump()["layout"]["canvas"] == "aicdo_ota_ho"
    assert res.model_dump()["metrics"]["handoff_overlaps"] == 0
    assert len(fx.calls("route")) == 1


async def test_handoff_without_the_netlist_or_file_fails_clearly(fx: Fx) -> None:
    ref = LayoutRef(kind="native", run_dir=str(fx.tmp))
    res = await fx.be.handle(
        "layout.route",
        RouteRequest(
            layout=ref, placement_path=str(fx.tmp / "no.json"), netlist_path=str(fx.netlist)
        ),
        fx.ctx(),
    )
    assert not res.ok and "placement_path not found" in res.messages[0]
    plc = fx.tmp / "p.json"
    plc.write_text(json.dumps(foreign_placement().model_dump(mode="json")))
    res = await fx.be.handle(
        "layout.route", RouteRequest(layout=ref, placement_path=str(plc)), fx.ctx()
    )
    assert not res.ok and "needs the design's netlist" in res.messages[0]


# ---------------------------------------------------------------- orientations and placement


def test_orientation_tables_are_a_bijection_over_all_orientations() -> None:
    assert set(lplacement.TO_AICDO.values()) == set(ORIENTS)
    assert len(lplacement.TO_AICDO) == 8
    for w, i in lplacement.TO_AICDO.items():
        assert lplacement.to_aicdo(w) == i and lplacement.to_worker(i) == w
    # the measured facts: a clockwise quarter turn, mirrors about the axes
    assert lplacement.TO_AICDO["R90"] == "R270"
    assert lplacement.TO_AICDO["R0_MX_MY"] == "R180"
    assert lplacement.TO_AICDO["R90_MX"] == "MXR90"
    with pytest.raises(editor_placement.AiclPlacementError):
        lplacement.to_aicdo("R45")
    with pytest.raises(editor_placement.AiclPlacementError):
        lplacement.to_worker("R0_MX")


def test_placement_export_to_neutral_json_and_back() -> None:
    data = {
        "schema": "aicl.placement/1", "design": "ota", "dbu_um": 0.001,
        "instances": [
            {"name": "XM5", "x": 0, "y": 0, "w": 6680, "h": 3530, "orient": "R0"},
            {"name": "XM3", "x": 880, "y": 7690, "w": 2800, "h": 4710, "orient": "R90_MX"},
            {"name": "XM1_XM2", "x": 1000, "y": 3845, "w": 4680, "h": 3530, "orient": "R0_MY"},
        ],
    }  # fmt: skip
    devs = ["XM1", "XM2", "XM3", "XM5"]
    p = lplacement.from_export(data, devs, "ihp-sg13g2")
    assert p.source is not None and p.source.backend == "analace-kernel"
    assert {e.name: e.orient for e in p.placements} == {
        "XM5": "R0",
        "XM3": "MXR90",
        "XM1_XM2": "MY",
    }
    assert p.source.sizes["XM3"] == (2800, 4710) and p.source.dbu_per_um == 1000
    assert [g.name for g in p.source.groups] == ["XM1_XM2"] and not p.source.groups[0].resolved
    assert p.metrics["bbox_w_um"] == 6.68 and p.metrics["bbox_h_um"] == 12.4
    rows = [(e.name, e.x, e.y, e.orient) for e in p.placements]
    back = lplacement.apply_payload(rows, 1000)
    assert back["schema"] == "aicl.placement/1" and back["dbu_um"] == 0.001
    assert {i["name"]: i["orient"] for i in back["instances"]} == {
        "XM5": "R0",
        "XM3": "R90_MX",
        "XM1_XM2": "R0_MY",
    }
    assert {i["name"]: (i["x"], i["y"]) for i in back["instances"]}["XM3"] == (880, 7690)


def test_cell_rows_use_aicdo_orientations() -> None:
    rows = lplacement.rows_from_cells(
        [{"name": "A", "kind": "TSCell", "x": 1.0, "y": 2.0, "w": 3.0, "h": 4.0, "orient": "R90"}]
    )
    assert rows[0].orient == "R270" and (rows[0].x, rows[0].w) == (1.0, 3.0)


# ---------------------------------------------------------------- algorithms


async def test_algorithms_from_engines(fx: Fx) -> None:
    placers = await fx.be.algorithms("placer", fx.ctx())
    assert [a.name for a in placers] == ["RCA_PLACER", "ARC_PLACER"]
    rca, arc = placers
    assert rca.default and rca.available and not arc.available and "interactive" in arc.reason
    props = rca.options_schema["properties"]
    assert props["quick"]["type"] == "boolean" and props["steps"]["type"] == "integer"
    assert props["engine"]["enum"] == ["a", "b"]
    assert "constraints.aspect" in props and rca.options_schema["x-prefixed"] is True
    # the web form keeps the constraint fields apart from the options (own collapsed section)
    assert props["constraints.aspect"]["x-kind"] == "constraint"
    assert "x-kind" not in props["steps"]
    assert "minimum" not in props["steps"]  # the engines' generic bounds are not limits
    routers = await fx.be.algorithms("router", fx.ctx())
    assert {a.name for a in routers} == {"ATLAS_ROUTER", "RMST_ROUTER"}
    assert next(a for a in routers if a.default).name == "ATLAS_ROUTER"
    cell = await fx.be.algorithms("cell", fx.ctx())
    assert cell[0].name == "build" and "split_structures" in cell[0].options_schema["properties"]
    assert await fx.be.algorithms("other", fx.ctx()) == []


def _opt(key: str, kind: str = "float", default: Any = 0.0, section: str = "") -> dict[str, Any]:
    return {"key": key, "label": key, "kind": kind, "default": default, "help": "", "choices": [],
            "minimum": 0.0, "maximum": 1e6, "section": section}  # fmt: skip


def test_constraint_fields_are_marked_grouped_and_per_name() -> None:
    cons = [
        _opt("width"),
        _opt("floorplan.halo"),
        _opt("nets.*.top_wire.width"),
        _opt("blocks.*.flatten", "bool", False),
        _opt("sub_modules.*", "dict", None),
        _opt("nets.*.components.*.relays[].layer", "str", None),  # two stars and a list entry
        _opt("defaults.relays.via_number", "any", [1, 1]),
        _opt("clearance.default", "float", 0.0, section="Spacing"),
    ]
    eng = [{"name": "X_ROUTER", "kind": "router", "description": "x", "headless": True,
            "options": [_opt("flatten", "bool", False)], "constraints": cons}]  # fmt: skip
    (info,) = algos.algorithms_from_engines(eng, "router")
    props = info.options_schema["properties"]
    p = "constraints."
    assert all(props[k]["x-kind"] == "constraint" for k in props if k.startswith(p))
    assert "x-kind" not in props["flatten"]
    assert props[p + "width"]["x-group"] == "General"
    assert props[p + "floorplan.halo"]["x-group"] == "Floorplan"
    assert props[p + "defaults.relays.via_number"]["x-group"] == "Defaults"
    assert props[p + "clearance.default"]["x-group"] == "Spacing"  # the worker's own section wins
    per = props[p + "nets.*.top_wire.width"]
    assert (per["x-per"], per["x-field"], per["x-group"]) == ("nets", "top_wire.width", "Per nets")
    assert props[p + "blocks.*.flatten"]["x-per"] == "blocks"
    assert props[p + "sub_modules.*"]["x-field"] == "value"
    # a field a flat form cannot express is not offered, and the engine says so
    assert not any("relays[]" in k for k in props)
    assert "1 list-entry" in info.description


def test_main_options_only_for_a_long_list() -> None:
    long = [_opt(f"o{i}", "int", 1) for i in range(15)] + [_opt("route_search", "str", "x")]
    eng = {"name": "A_ROUTER", "kind": "router", "description": "", "headless": True,
           "options": long, "constraints": []}  # fmt: skip
    short = {**eng, "name": "B_ROUTER", "options": [_opt("route_search", "str", "x")]}
    a, b = algos.algorithms_from_engines([eng, short], "router")
    assert [k for k, p in a.options_schema["properties"].items() if p.get("x-main")] == [
        "route_search"
    ]
    assert not any(p.get("x-main") for p in b.options_schema["properties"].values())


def test_per_name_constraints_resolve_and_nest() -> None:
    eng = [{"name": "ATLAS_ROUTER", "kind": "router", "description": "", "headless": True,
            "options": [], "constraints": [_opt("nets.*.top_wire.width"),
            _opt("defaults.top_wire.min_width")]}]  # fmt: skip
    cat = algos.algorithms_from_engines(eng, "router")
    _, _, cons = algos.resolve(
        cat, "router", None,
        {"router.constraints.nets.vout.top_wire.width": 0.5,
         "router.constraints.nets.vin.top_wire.width": "0.7",
         "router.constraints.defaults.top_wire.min_width": 0.2},
    )  # fmt: skip
    assert cons["nets.vin.top_wire.width"] == 0.7
    # the engine's own dict form (the real worker refuses `defaults` / `nets` as ATLAS fields)
    assert algos.nest_constraints(cons, "router") == {
        "terminal_constraints": {
            "vout": {"top_wire": {"width": 0.5}},
            "vin": {"top_wire": {"width": 0.7}},
        },
        "default_constraints": {"top_wire": {"min_width": 0.2}},
    }
    # a placer's paths are its dict's keys
    assert algos.nest_constraints({"floorplan.width": 30.0, "halo": 1}, "placer") == {
        "floorplan": {"width": 30.0},
        "halo": 1,
    }
    with pytest.raises(algos.AlgorithmOptionError, match="no constraint"):
        algos.resolve(cat, "router", None, {"router.constraints.nets.vout.top_wire.nope": 1})
    with pytest.raises(algos.AlgorithmOptionError, match="clashes"):
        algos.nest_constraints({"a": 1, "a.b": 2}, "placer")


def test_free_form_constraint_values_are_json() -> None:
    eng = [{"name": "ATLAS_ROUTER", "kind": "router", "description": "", "headless": True,
            "options": [], "constraints": [_opt("defaults.top_wire.via_number", "any", [1, 1])]}]  # noqa: E501  # fmt: skip
    cat = algos.algorithms_from_engines(eng, "router")
    _, _, cons = algos.resolve(
        cat, "router", None, {"router.constraints.defaults.top_wire.via_number": "[2, 1]"}
    )
    assert cons["defaults.top_wire.via_number"] == [2, 1]
    with pytest.raises(algos.AlgorithmOptionError, match="not valid JSON"):
        algos.resolve(
            cat, "router", None, {"router.constraints.defaults.top_wire.via_number": "[2,"}
        )


def test_resolve_options() -> None:
    engines = [
        {"name": "P_PLACER", "kind": "placer", "headless": True,
         "options": [{"key": "on", "kind": "bool"}, {"key": "n", "kind": "int"},
                     {"key": "m", "kind": "choice", "choices": ["x", "y"]},
                     {"key": "l", "kind": "list"}], "constraints": []},
    ]  # fmt: skip
    cat = algos.algorithms_from_engines(engines, "placer")
    name, opts, cons = algos.resolve(
        cat, "placer", "P", {"placer.on": "yes", "placer.n": 3, "placer.m": "X", "placer.l": "a,b"}
    )
    assert name == "P_PLACER" and cons == {}
    assert opts == {"on": True, "n": 3, "m": "x", "l": ["a", "b"]}
    with pytest.raises(algos.AlgorithmOptionError, match="unknown placer"):
        algos.resolve(cat, "placer", "Q", {"placer.on": 1})
    assert algos.resolve(None, "router", None, {"router.x": 1}) == ("ATLAS_ROUTER", {"x": 1}, {})


# ---------------------------------------------------------------- library import planning


def _gds(tmp: Path, name: str = "lib.gds", cells: tuple[str, ...] = ("nmos_c", "pmos_c")) -> Path:
    from aicdo.ir import gdsread

    units = b"\x3e\x41\x89\x37\x4b\xc6\xa7\xf0" + b"\x39\x44\xb8\x2f\xa0\x9b\x5a\x54"
    path = tmp / name
    els = [gdsread.Element("boundary", 8, 0, [(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)])]
    # one cell per name in one file: write them one after the other and join the streams
    streams: list[bytes] = []
    for i, c in enumerate(cells):
        part = tmp / f"_{i}.gds"
        gdsread.write_cell(units, els, part, c)
        streams.append(part.read_bytes())
    path.write_bytes(streams[0] if len(streams) == 1 else _join(streams))
    return path


def _join(streams: list[bytes]) -> bytes:
    """Concatenate single-cell GDS streams into one library (drop the later headers/ENDLIBs)."""
    import struct

    def records(b: bytes) -> list[tuple[int, bytes]]:
        out, i = [], 0
        while i < len(b):
            n, rt, _dt = struct.unpack(">HBB", b[i : i + 4])
            out.append((rt, b[i : i + n]))
            i += n
        return out

    body = []
    for s in streams:
        recs = records(s)
        start = next(k for k, (rt, _) in enumerate(recs) if rt == 0x05)  # BGNSTR
        body += [r for rt, r in recs[start:] if rt != 0x04]
    head = [r for rt, r in records(streams[0]) if rt in (0x00, 0x01, 0x02, 0x03)]
    return b"".join(head + body) + struct.pack(">HBB", 4, 0x04, 0)


def test_plan_imports_groups_renames_and_dedupes(tmp_path: Path) -> None:
    gds = _gds(tmp_path)
    nl = tmp_path / "sub.sp"
    nl.write_text(
        ".subckt nmos_c D G S\n.ends\n.subckt pmos_c D G S\n.ends\n.subckt tgt A\n.ends\n"
    )
    blocks = [
        AbstractBlock(cell="nmos_c", gds_path=str(gds), netlist_path=str(nl)),
        AbstractBlock(cell="pmos_c", gds_path=str(gds), netlist_path=str(nl), ports={"D": "DRAIN"}),
        AbstractBlock(cell="nmos_c", gds_path=str(gds), netlist_path=str(nl)),  # a repeat
    ]
    plan = imports.plan_imports(blocks, {"nmos_c": ["S"]}, tmp_path / "w")
    assert len(plan.calls) == 1 and not plan.reused and not plan.conflicts
    args = plan.calls[0].args
    assert args["gds"] == str(gds.resolve()) and args["cells"] == ["nmos_c", "pmos_c"]
    assert args["netlist"] == str(nl.resolve())
    assert args["pin_map"] == {"pmos_c": {"D": "DRAIN"}}
    assert args["join_pins"] == {"nmos_c": ["S"]}
    assert plan.names == ["nmos_c", "pmos_c"]
    # a GDS cell with another name than the subcircuit: the worker binds by name, so rename
    ren = imports.plan_imports(
        [AbstractBlock(cell="nmos_c", subckt="tgt", gds_path=str(gds), netlist_path=str(nl))],
        {}, tmp_path / "w",
    )  # fmt: skip
    used = Path(ren.calls[0].args["gds"])
    assert used != gds and used.is_file() and ren.calls[0].args["cells"] == ["tgt"]
    from aicdo.ir import gdsread

    assert "tgt" in gdsread.read_gds(used).cells and "nmos_c" not in gdsread.read_gds(used).cells


def test_plan_imports_reuses_same_content_and_flags_changed_content(tmp_path: Path) -> None:
    gds = _gds(tmp_path)
    nl = tmp_path / "sub.sp"
    nl.write_text(".subckt nmos_c D G S\n.ends\n")
    blk = AbstractBlock(cell="nmos_c", gds_path=str(gds), netlist_path=str(nl))
    first = imports.plan_imports([blk], {}, tmp_path / "w")
    held = dict(first.calls[0].fingerprints)
    again = imports.plan_imports([blk], {}, tmp_path / "w", held)
    assert not again.calls and again.reused == ["nmos_c"]
    nl.write_text(".subckt nmos_c D G S\nR1 D S 1\n.ends\n")  # regenerated cell
    changed = imports.plan_imports([blk], {}, tmp_path / "w", held)
    assert not changed.calls and "nmos_c" in changed.conflicts
    joined = imports.plan_imports([blk], {"nmos_c": ["S"]}, tmp_path / "w", held)
    assert "nmos_c" in joined.conflicts or joined.reused == []


def test_plan_imports_refuses_unusable_blocks(tmp_path: Path) -> None:
    from aicdo.backends.aicl.client import AbstractError

    gds = _gds(tmp_path)
    nl = tmp_path / "sub.sp"
    nl.write_text(".subckt nmos_c D G S\n.ends\n")
    with pytest.raises(AbstractError, match="needs its netlist"):
        imports.plan_imports([AbstractBlock(cell="nmos_c", gds_path=str(gds))], {}, tmp_path)
    with pytest.raises(AbstractError, match="not found"):
        imports.plan_imports(
            [AbstractBlock(cell="nmos_c", gds_path=str(tmp_path / "no.gds"), netlist_path=str(nl))],
            {}, tmp_path,
        )  # fmt: skip
    with pytest.raises(AbstractError, match="declared twice differently"):
        imports.plan_imports(
            [
                AbstractBlock(cell="nmos_c", gds_path=str(gds), netlist_path=str(nl)),
                AbstractBlock(cell="nmos_c", gds_path=str(gds), netlist_path=str(nl),
                              ports={"D": "X"}),
            ],
            {}, tmp_path,
        )  # fmt: skip
    with pytest.raises(AbstractError, match="was not resolved"):
        imports.plan_imports(
            [AbstractBlock(cell="x", from_design="other", netlist_path=str(nl))], {}, tmp_path
        )


async def test_create_with_abstracts_imports_then_builds(fx: Fx) -> None:
    gds = _gds(fx.tmp)
    sub = fx.tmp / "sub.sp"
    sub.write_text(".subckt blk A B\n.ends blk\n")
    gds2 = _gds(fx.tmp, "blk.gds", ("blk",))
    top = fx.tmp / "top.sp"
    top.write_text(".subckt top a b\nXB1 a b blk\nXM9 a b b b sg13_lv_nmos\n.ends top\n")
    res = await fx.be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(top), name="t", top="top", options={"arrange": "as built"},
            abstracts=[AbstractBlock(cell="blk", gds_path=str(gds2), netlist_path=str(sub))],
        ),
        fx.ctx(),
    )  # fmt: skip
    assert res.ok, res.messages
    (imp,) = fx.calls("abstract.import")
    assert imp["cells"] == ["blk"] and imp["gds"] == str(gds2.resolve())
    assert fx.calls("design.from_netlist")[0]["abstracts"] == ["blk"]
    assert any("abstract blk: 3.0 x 4.0 um" in m for m in res.messages)
    _ = gds
    # the same abstract again (a second design): reused, not imported twice
    res2 = await fx.be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(top), name="t2", top="top", options={"arrange": "as built"},
            abstracts=[AbstractBlock(cell="blk", gds_path=str(gds2), netlist_path=str(sub))],
        ),
        fx.ctx("again"),
    )  # fmt: skip
    assert res2.ok and len(fx.calls("abstract.import")) == 1
    assert any("already in the worker, reused: blk" in m for m in res2.messages)
    # regenerated content: released and imported again, no restart
    sub.write_text(".subckt blk A B\nR1 A B 1\n.ends blk\n")
    res3 = await fx.be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(top), name="t3", top="top", options={"arrange": "as built"},
            abstracts=[AbstractBlock(cell="blk", gds_path=str(gds2), netlist_path=str(sub))],
        ),
        fx.ctx("third"),
    )  # fmt: skip
    assert res3.ok, res3.messages
    assert any("released the changed abstract cell(s) and imported them again: blk" in m
               for m in res3.messages)  # fmt: skip
    assert not any("restarted" in m for m in res3.messages)
    assert [c["name"] for c in fx.calls("abstract.release")] == ["blk"]
    assert len(fx.calls("abstract.import")) == 2
    assert (await fx.be._session(fx.ctx())).restarts == 0


async def test_changed_abstract_restarts_an_older_worker(fx: Fx) -> None:
    fx.env["FAKE_LEGACY"] = "1"
    sub = fx.tmp / "sub.sp"
    sub.write_text(".subckt blk A B\n.ends blk\n")
    gds2 = _gds(fx.tmp, "blk.gds", ("blk",))
    top = fx.tmp / "top.sp"
    top.write_text(".subckt top a b\nXB1 a b blk\n.ends top\n")

    async def run(name: str) -> Any:
        return await fx.be.handle(
            "layout.create_from_netlist",
            CreateFromNetlistRequest(
                netlist_path=str(top), name=name, top="top", options={"arrange": "as built"},
                abstracts=[AbstractBlock(cell="blk", gds_path=str(gds2), netlist_path=str(sub))],
            ),
            fx.ctx(name),
        )  # fmt: skip

    assert (await run("t")).ok
    sub.write_text(".subckt blk A B\nR1 A B 1\n.ends blk\n")
    res = await run("t2")
    assert res.ok, res.messages
    assert any("restarted the AICL worker to re-import blk" in m for m in res.messages)
    assert any("has no abstract.release" in m for m in res.messages)
    assert not fx.calls("abstract.release") and len(fx.calls("abstract.import")) == 2


async def test_pin_join_relabel_is_refused(fx: Fx) -> None:
    sub = fx.tmp / "sub.sp"
    sub.write_text(".subckt blk A B\n.ends blk\n")
    gds2 = _gds(fx.tmp, "blk.gds", ("blk",))
    res = await fx.be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(fx.netlist), name="t", options={"pin_join": "relabel"},
            abstracts=[AbstractBlock(cell="blk", gds_path=str(gds2), netlist_path=str(sub))],
        ),
        fx.ctx(),
    )  # fmt: skip
    assert not res.ok and "pin_join=relabel is not supported" in res.messages[0]


def test_library_blocks_write_the_files_the_import_needs(tmp_path: Path) -> None:
    from aicdo.backends.aicl import shared
    from tests.unit.test_aicl_route_library import make_lib

    lib_file = make_lib(tmp_path / "lib")
    from aicdo.ir.devicelib import DeviceLibrary

    lib = DeviceLibrary.load(lib_file)
    blocks, sub, top = shared.library_blocks(lib, tmp_path / "out")
    assert [b.cell for b in blocks] == [d.cell for d in lib.devices]
    assert all(b.replace and b.gds_path == str(lib.labelled_gds_path) for b in blocks)
    assert sub.read_text().count(".subckt") == len(lib.devices)
    assert f".subckt {lib.cell}" in top.read_text()


# ---------------------------------------------------------------- features and registry


def test_capability_features_mirror_the_editor_backend() -> None:
    from aicdo.backends.aicl import AiclBackend

    mine, theirs = AnalaceKernelBackend().capabilities(), AiclBackend().capabilities()
    assert set(mine) <= set(theirs)
    place, route = mine["layout.place"].features, mine["layout.route"].features
    assert place["consumes_device_library"] and place["exports_placement"] and place["abstracts"]
    assert route["placement_from"] is True and "{producer}" in route["handoff_library"]
    assert route["handoff_fallback"] and route["export_gds"]
    assert AnalaceKernelBackend().consumes_device_library("layout.place")
    assert mine["layout.create_from_netlist"].features["gallery"] == {"devices_hint": True}


def test_registered_under_the_entry_point() -> None:
    from importlib.metadata import entry_points

    eps = {e.name: e.value for e in entry_points(group="aicdo.backends")}
    assert eps["analace-kernel"] == "aicdo.backends.analace_kernel:AnalaceKernelBackend"


async def test_a_changed_command_replaces_the_worker(fx: Fx) -> None:
    await fx.create()
    first = fx.be._worker(fx.ctx())
    assert fx.be._worker(fx.ctx()) is first
    other = fx.be._worker(fx.ctx(timeout_s=99))
    assert other is not first
    await fx.be.aclose()
    assert not first.running and not other.running


# ---------------------------------------------------------------- library handoff (parity)


def _variant_lib(tmp: Path) -> str:
    """The route-library fixture plus a second drawn cell ``nmos_v`` of XM1's device."""
    from aicdo.ir.devicelib import DeviceLibrary, LibraryDevice
    from aicdo.ir.physical import Block
    from tests.unit.test_aicl_route_library import NMOS, PMOS, make_lib, write_gds

    path = make_lib(tmp / "lib")
    lib = DeviceLibrary.load(path)
    write_gds(lib.path(lib.gds), {"nmos_c": NMOS, "pmos_c": PMOS, "nmos_v": NMOS})
    prob = json.loads(lib.path(lib.problem).read_text())
    prob["blocks"]["nmos_v"] = Block(name="nmos_v", width=3260, height=3380).model_dump()
    lib.path(lib.problem).write_text(json.dumps(prob))
    lib.alternatives = [
        LibraryDevice(block="nmos_v", cell="nmos_v", model="sg13_lv_nmos",
                      pins=["D", "G", "S", "B"], instances={})
    ]  # fmt: skip
    return str(lib.save(tmp / "lib"))


async def _library_route(fx: Fx, lib: str, plc: Placement) -> Any:
    from tests.unit.test_aicl_route_library import route_request

    req = route_request(fx.tmp, lib, plc)
    return await fx.be.handle("layout.route", req, fx.ctx("r"))


async def test_library_handoff_follows_the_placers_variant(fx: Fx) -> None:
    from tests.unit.test_aicl_route_library import placement

    lib = _variant_lib(fx.tmp)
    plc = placement()
    assert plc.source is not None
    plc.source.cells = {"XM1": "nmos_v"}  # the placer chose the other drawn cell for XM1
    res = await _library_route(fx, lib, plc)
    assert res.ok, res.messages
    assert "routes the native placement on the native device cells" in res.messages[0]
    (imp,) = fx.calls("abstract.import")
    assert sorted(imp["cells"]) == ["nmos_v", "pmos_c"]  # the variant, not the original cell
    assert len(fx.calls("route")) == 1


async def test_library_handoff_matches_entries_without_the_x_prefix(fx: Fx) -> None:
    from tests.unit.test_aicl_route_library import SIZES, make_lib

    plc = Placement(
        placements=[
            PlacedInstance(name="M1", x=1000, y=2000, orient="R0"),
            PlacedInstance(name="M2", x=6000, y=2000, orient="MX"),
        ],
        source=PlacementSource(
            backend="native", dbu_per_um=1000, devices={},
            sizes={"M1": SIZES["XM1"], "M2": SIZES["XM2"]},
        ),
    )  # fmt: skip
    res = await _library_route(fx, make_lib(fx.tmp / "lib"), plc)
    assert res.ok, res.messages
    got = {i["name"] for i in fx.calls("placement.apply")[0]["placement"]["instances"]}
    assert got == {"XM1", "XM2"}


async def test_library_handoff_with_a_failed_net_is_not_ok(fx: Fx) -> None:
    from tests.unit.test_aicl_route_library import make_lib, placement

    fx.env["FAKE_FAIL_NETS"] = "n2"
    res = await _library_route(fx, make_lib(fx.tmp / "lib"), placement())
    assert not res.ok
    assert any("not routed" in m for m in res.messages)
    assert "warning: net n2 failed to route" in res.messages


# ---------------------------------------------------------------- substrate nodes


def _substrate_lib(tmp: Path) -> Any:
    """The route-library fixture (an NMOS and a PMOS, bulk pins laid) plus a resistor whose body
    `B` has no GDS shape, and a two-device cell (an NMOS and a PMOS member)."""
    from aicdo.ir.devicelib import DeviceLibrary, LibraryDevice, LibraryMember
    from tests.unit.test_aicl_route_library import make_lib

    lib = DeviceLibrary.load(make_lib(tmp / "lib"))
    lib.devices += [
        LibraryDevice(block="r_c", cell="r_c", model="rppd", pins=["1", "2", "B"],
                      unlaid=["B"], instances={"XR1": {"1": "a", "2": "b", "B": "vss"}}),
        LibraryDevice(
            block="pair", cell="pair", pins=["D1", "D2", "G", "S", "B", "NB"],
            members=[
                LibraryMember(name="M1", model="sg13_lv_nmos", nodes=["D1", "G", "S", "B"]),
                LibraryMember(name="M2", model="sg13_lv_pmos", nodes=["D2", "G", "S", "NB"]),
            ],
            instances={},
        ),
    ]  # fmt: skip
    return lib


def test_substrate_nodes_come_from_unlaid_bodies_and_the_pdk_cards(tmp_path: Path) -> None:
    from aicdo.backends.aicl import shared
    from aicdo.pdks import load_pdk

    lib = _substrate_lib(tmp_path)
    got = shared.substrate_nodes_of(lib, load_pdk("ihp-sg13g2"))
    # NMOS bulk (a p-substrate process) and the resistor body; the N-well PMOS bulk is not
    assert got == {"nmos_c": ["B"], "r_c": ["B"], "pair": ["B"]}
    # without a PDK only the bodies with no GDS pin are known: nothing is inferred
    assert shared.substrate_nodes_of(lib, None) == {"r_c": ["B"]}
    assert shared.substrate_nodes_of(lib, load_pdk("sky130A")) == {"r_c": ["B"]}


def test_a_tied_bulk_is_the_source_pin_as_substrate_node(tmp_path: Path) -> None:
    """A cell with D, G, S and no B (source tied to the bulk inside, BAG's split cells) has the
    substrate on its S pin (an NMOS in a p-substrate process); a tied PMOS has none."""
    from aicdo.backends.aicl import shared
    from aicdo.ir.devicelib import LibraryDevice
    from aicdo.pdks import load_pdk

    lib = _substrate_lib(tmp_path)
    lib.devices += [
        LibraryDevice(block="nt", cell="nt", model="sg13_lv_nmos", pins=["D", "G", "S"]),
        LibraryDevice(block="pt", cell="pt", model="sg13_lv_pmos", pins=["D", "G", "S"]),
    ]
    got = shared.substrate_nodes_of(lib, load_pdk("ihp-sg13g2"))
    assert got["nt"] == ["S"] and "pt" not in got


def test_a_pdk_card_marks_the_substrate_terminal_by_data() -> None:
    from aicdo.pdks import load_pdk

    ihp = load_pdk("ihp-sg13g2")
    assert ihp.substrate_role("sg13_lv_nmos") == "b" and ihp.substrate_role("sg13_hv_nmos") == "b"
    assert ihp.substrate_role("sg13_lv_pmos") is None and ihp.substrate_role("rppd") is None
    sky = load_pdk("sky130A")
    assert sky.substrate_role("sky130_fd_pr__nfet_01v8") == "b"
    assert (
        sky.substrate_role("sky130_fd_pr__pfet_01v8") is None and sky.substrate_role(None) is None
    )


def test_plan_imports_sends_substrate_nodes_and_they_change_the_fingerprint(tmp_path: Path) -> None:
    gds = _gds(tmp_path)
    nl = tmp_path / "blk.sp"
    nl.write_text(".subckt nmos_c A B\n.ends\n")
    blk = AbstractBlock(cell="nmos_c", gds_path=str(gds), netlist_path=str(nl))
    plain = imports.plan_imports([blk], {}, tmp_path / "w")
    blk_s = blk.model_copy(update={"substrate_nodes": ["B"]})
    sub = imports.plan_imports([blk_s], {}, tmp_path / "w")
    assert "substrate_nodes" not in plain.calls[0].args
    assert sub.calls[0].args["substrate_nodes"] == {"nmos_c": ["B"]}
    held = dict(plain.calls[0].fingerprints)
    assert "nmos_c" in imports.plan_imports([blk_s], {}, tmp_path / "w", held).conflicts


async def test_library_import_sends_substrate_nodes_when_describe_lists_them(fx: Fx) -> None:
    lib = _substrate_lib(fx.tmp)
    w = await fx.be._session(fx.ctx())
    got = await fx.be._build_library(w, lib, "ota", fx.tmp / "o", fx.ctx(), {}, "route")
    assert isinstance(got, tuple)
    (imp,) = fx.calls("abstract.import")
    assert imp["substrate_nodes"] == {"nmos_c": ["B"], "r_c": ["B"], "pair": ["B"]}
    assert "subckt" not in imp
    assert len(fx.calls("describe")) == 1  # asked once per worker start


async def test_library_import_without_support_warns_and_sends_nothing(fx: Fx) -> None:
    fx.env["FAKE_LEGACY"] = "1"
    lib = _substrate_lib(fx.tmp)
    w = await fx.be._session(fx.ctx())
    got = await fx.be._build_library(w, lib, "ota", fx.tmp / "o", fx.ctx(), {}, "route")
    assert isinstance(got, tuple)
    (imp,) = fx.calls("abstract.import")
    assert "substrate_nodes" not in imp
    pre = got[3]
    assert any(
        m.startswith("warning:") and "no `substrate_nodes`" in m and "r_c: B" in m for m in pre
    ), pre


async def test_create_warns_when_no_instance_binds_an_abstract(fx: Fx) -> None:
    """An abstract named after a subcircuit the netlist does not instance is imported and then
    silently unused by the worker: the job says so."""
    sub = fx.tmp / "sub.sp"
    sub.write_text(".subckt other A B\n.ends other\n")
    gds2 = _gds(fx.tmp, "other.gds", ("other",))
    top = fx.tmp / "top.sp"
    top.write_text(".subckt top a b\nXM9 a b b b sg13_lv_nmos\n.ends top\n")
    res = await fx.be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(top), name="t", top="top", options={"arrange": "as built"},
            abstracts=[AbstractBlock(cell="other", gds_path=str(gds2), netlist_path=str(sub))],
        ),
        fx.ctx(),
    )  # fmt: skip
    assert res.ok, res.messages
    assert any(m.startswith("warning: abstract(s) other imported") for m in res.messages)


# ---------------------------------------------------------------- matching groups, build options


def test_groups_map_styles_path_and_warn_for_what_is_not_sent() -> None:
    cons = Constraints(
        matching_groups=[
            MatchingGroup(devices=["M1", "M2"], style=PlacementStyle.LINEAR, name="ln"),
            MatchingGroup(
                devices=["M3", "M4"], style=PlacementStyle.COMMON_CENTROID, path="/a/b/"
            ),
            MatchingGroup(
                devices=["M5", "M6"], style=PlacementStyle.INTERDIGITATED, name="bad name"
            ),
            MatchingGroup(devices=["M7", "M8"]),  # no style
            MatchingGroup(devices=["M9"], style=PlacementStyle.LINEAR),  # one device
            MatchingGroup(devices=["M1", "M10"], style=PlacementStyle.LINEAR, name="dup"),
            MatchingGroup(devices=["M1", "M10"], style=PlacementStyle.LINEAR, path="a/b"),
        ]
    )
    groups, msgs = AnalaceKernelBackend._groups(cons)
    assert groups == [
        {"devices": ["M1", "M2"], "style": "linear", "name": "ln"},
        {"devices": ["M3", "M4"], "style": "common-centroid", "path": "a/b"},
        {"devices": ["M5", "M6"], "style": "interdigitated"},
        {"devices": ["M1", "M10"], "style": "linear", "path": "a/b"},
    ]
    text = "\n".join(msgs)
    assert "'bad name' is not a valid cell name" in text
    assert "#4 (M7, M8)" in text and "no composer style" in text
    assert "#5 (M9)" in text and "at least 2 devices" in text
    assert "dup not sent" in text and "M1 (already in group ln)" in text
    assert len(msgs) == 4
    assert all(m.startswith("warning:") for m in msgs)
    assert AnalaceKernelBackend._groups(None) == ([], [])


def test_build_options_only_when_set() -> None:
    f = AnalaceKernelBackend._build_options
    assert f({}) == ({}, [])
    off = {"size_scale": 1.0, "split_structures": False, "import_digital_cells": False}
    assert f(off) == ({}, [])
    assert f({"size_scale": "2.5", "import_digital_cells": True, "split_structures": "true"}) == (
        {"size_scale": 2.5, "split_structures": True, "import_digital_cells": True},
        [],
    )
    opts, msgs = f({"size_scale": "-1"})
    assert opts == {} and "size_scale" in msgs[0] and msgs[0].startswith("warning:")


async def test_create_passes_groups_path_and_options_and_reports_warnings(fx: Fx) -> None:
    res = await fx.be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(fx.netlist), name="ota", top="ota",
            options={"size_scale": 2, "import_digital_cells": True, "arrange": "as built"},
            constraints=Constraints(
                matching_groups=[
                    MatchingGroup(devices=["XM1", "XM2"], style=PlacementStyle.LINEAR, path="x1"),
                    MatchingGroup(devices=["XM3", "XM4"]),
                ]
            ),
        ),
        fx.ctx(),
    )
    assert res.ok
    (build,) = fx.calls("design.from_netlist")
    assert build["options"] == {"size_scale": 2.0, "import_digital_cells": True}
    assert build["groups"] == [{"devices": ["XM1", "XM2"], "style": "linear", "path": "x1"}]
    assert any("XM3, XM4" in m and "no composer style" in m for m in res.messages)


async def test_cell_schema_has_size_scale_and_digital_cells(fx: Fx) -> None:
    (cell,) = await fx.be.algorithms("cell", fx.ctx())
    props = cell.options_schema["properties"]
    assert props["size_scale"]["type"] == "number" and props["size_scale"]["default"] == 1.0
    assert props["import_digital_cells"]["type"] == "boolean"
    # the device groups are a declared field of the cell options, bound to the design
    groups = props["matching_groups"]
    assert groups["x-bind"] == "constraints.matching_groups"
    item = groups["items"]["properties"]
    assert item["style"]["enum"] == ["linear", "interdigitated", "common_centroid"]
    assert "path" in item
    # nothing the kernel build does not take
    assert set(props) == {
        "canvas", "split_structures", "size_scale", "import_digital_cells", "arrange",
        "matching_groups",
    }  # fmt: skip
    assert "matching_groups" not in fx.be.capabilities()["layout.create_from_netlist"].features
