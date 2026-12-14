"""The device library: model, consumers vs rebuilders, foreign_cell policy, flow without create."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext, CapabilityInfo
from aicdo.backends.core import CoreBackend
from aicdo.backends.fake import FakeBackend
from aicdo.backends.native.library import adopt_library
from aicdo.backends.registry import BackendRegistry
from aicdo.core.engine import Engine
from aicdo.core.jobs import JobState
from aicdo.core.stages import StageIncompatible, compatible, foreign_policy, stage_statuses
from aicdo.ir import LayoutRef
from aicdo.ir.devicelib import LIBRARY_FILE, DeviceLibrary, LibraryDevice
from aicdo.ir.netlist import parse_spice
from tests.conftest import make_engine

NETLIST = "* ota\n.subckt ota a b\nR1 a b 1k\n.ends\n"


class Consumer(FakeBackend):
    def capabilities(self) -> dict[str, CapabilityInfo]:
        caps = super().capabilities()
        caps["layout.place"] = CapabilityInfo(features={"consumes_device_library": True})
        return caps


def make_lib(d: Path, producer: str = "native") -> DeviceLibrary:
    d.mkdir(parents=True, exist_ok=True)
    (d / "devices.gds").write_bytes(b"gds")
    (d / "problem.json").write_text("{}")
    (d / "netlist_lvs.sp").write_text(".subckt ota a b\n.ends\n")
    lib = DeviceLibrary(
        producer=producer, pdk="ihp-sg13g2", cell="ota", ports=["a", "b", "c"],
        devices=[
            LibraryDevice(
                block="nmos_b", cell="nmos_b", model="sg13_lv_nmos", pins=["D", "G", "S", "B"],
                params={"w": "4u", "l": "500n"},
                instances={"XM1": {"D": "a", "G": "b", "S": "c", "B": "c"}},
            ),
            LibraryDevice(
                block="pmos_t", cell="pmos_t", model="sg13_lv_pmos", pins=["D", "G", "S"],
                params={"w": "6u", "l": "500n"},
                instances={"XM2": {"D": "a", "G": "a", "S": "b"}, "M3": {"D": "b", "G": "a"}},
            ),
        ],
    )  # fmt: skip
    lib.save(d)
    return lib


def lib_ref(d: Path, backend: str = "native") -> LayoutRef:
    return LayoutRef(
        kind="native", backend=backend, run_dir=str(d), cell="ota",
        device_lib=str(d / LIBRARY_FILE),
    )  # fmt: skip


def make_eng(tmp_path: Path, toml: str = "") -> Engine:
    reg = BackendRegistry(discover=False)
    reg.register(CoreBackend)
    for n in ("aicl-copilot-studio", "native", "magical"):
        reg.register(Consumer, name=n)
    reg.register(FakeBackend, name="align")
    reg.register(FakeBackend, name="bag")
    return make_engine(tmp_path / "e", reg, toml)


# ---------------------------------------------------------------- model


def test_library_round_trip_and_subckts(tmp_path: Path) -> None:
    lib = make_lib(tmp_path / "n")
    back = DeviceLibrary.load(tmp_path / "n" / LIBRARY_FILE)
    assert back.model_dump() == lib.model_dump()
    assert back.dir == str((tmp_path / "n").resolve()) and back.instance_count == 3
    subs = parse_spice(back.device_subckts_spice())
    names = {s.name: s for s in subs.subckts}
    assert names["nmos_b"].ports == ["D", "G", "S", "B"]
    # a tied device has no B pin: its card ties the bulk to the source
    assert names["pmos_t"].ports == ["D", "G", "S"]
    assert names["pmos_t"].devices[0].terminals == ["D", "G", "S", "S"]
    top = parse_spice(back.top_spice()).subckts[0]
    assert top.ports == ["a", "b", "c"]
    calls = {d.name: (d.model, d.terminals) for d in top.devices}
    assert calls["XM1"] == ("nmos_b", ["a", "b", "c", "c"])
    assert calls["XM3"][0] == "pmos_t" and calls["XM3"][1][2].startswith("nc_")  # dangling pin


def test_copy_leaves_the_producer_alone(tmp_path: Path) -> None:
    lib = make_lib(tmp_path / "n")
    (tmp_path / "n" / "placement.json").write_text("producer")
    copy = lib.copy_to(tmp_path / "m")
    assert copy == tmp_path / "m" / LIBRARY_FILE and (tmp_path / "m" / "devices.gds").is_file()
    assert not (tmp_path / "m" / "placement.json").exists()


def test_old_layout_refs_load() -> None:
    ref = LayoutRef.model_validate({"kind": "native", "run_dir": "/r", "backend": "native"})
    assert ref.device_lib is None
    assert json.loads(ref.model_dump_json())["device_lib"] is None


def test_adopt_library(tmp_path: Path) -> None:
    make_lib(tmp_path / "n")
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "job")
    ref = lib_ref(tmp_path / "n")
    # the producer continues in place
    as_gds = ref.model_copy(update={"kind": "gds", "path": "x.gds"})
    own = adopt_library(as_gds, "native", ctx, None)
    assert own is not None and own.run_dir == str((tmp_path / "n").resolve())
    # another backend gets its own copy, the library ref still names the original
    other = adopt_library(ref, "magical", ctx, None)
    assert other is not None and other.backend == "magical"
    assert other.run_dir == str(tmp_path / "job" / "magical")
    assert other.device_lib == ref.device_lib
    assert (tmp_path / "job" / "magical" / "problem.json").is_file()
    # a run the consumer already owns, and a layout without library, need nothing
    assert adopt_library(other, "magical", ctx, None) is None
    assert adopt_library(LayoutRef(kind="gds", path="x.gds"), "native", ctx, None) is None


# ---------------------------------------------------------------- compatibility


async def test_consumers_use_the_library_rebuilders_rebuild(tmp_path: Path) -> None:
    eng = make_eng(tmp_path)
    d = eng.designs.create("a", netlist_text=NETLIST)
    d.layout = lib_ref(tmp_path / "lib", "magical")
    make_lib(tmp_path / "lib", "magical")
    for b in ("aicl-copilot-studio", "native"):
        c = await compatible(eng, "placing", "place", b, d)
        assert c.ok and c.uses_library and not c.recreates_cell
        assert "places the magical device library" in c.reason
    for b in ("align", "bag"):
        c = await compatible(eng, "placing", "place", b, d)
        assert c.ok and c.recreates_cell and "cannot place the magical device library" in c.reason
    own = await compatible(eng, "placing", "place", "magical", d)
    assert own.ok and not own.recreates_cell and not own.uses_library  # continues its run


async def test_foreign_cell_error_policy(tmp_path: Path) -> None:
    eng = make_eng(tmp_path)
    eng.designs.create("a", netlist_text=NETLIST)
    await eng.designs.update("a", lambda x: setattr(x, "layout", lib_ref(tmp_path / "lib")))
    d = eng.designs.get("a")
    make_lib(tmp_path / "lib")
    c = await compatible(eng, "placing", "place", "align", d, foreign_cell="error")
    assert not c.ok and c.reason == "cannot use the native device library; rebuild disabled"
    ok = await compatible(eng, "placing", "place", "aicl-copilot-studio", d, foreign_cell="error")
    assert ok.ok  # consumers are unaffected
    with pytest.raises(StageIncompatible, match="rebuild disabled"):
        await eng.flow.plan("a", "placing", "place", "align", {"foreign_cell": "error"})
    plan = await eng.flow.plan("a", "placing", "place", "align", {"foreign_cell": "rebuild"})
    assert plan.compat.recreates_cell


async def test_foreign_cell_config_and_param(tmp_path: Path) -> None:
    eng = make_eng(tmp_path, '[stages]\nforeign_cell = "error"\n')
    assert eng.project.config.foreign_cell() == "error"
    assert foreign_policy(eng) == "error" and foreign_policy(eng, "rebuild") == "rebuild"
    d = eng.designs.create("a", netlist_text=NETLIST)
    d.layout = lib_ref(tmp_path / "lib")
    make_lib(tmp_path / "lib")
    assert not (await compatible(eng, "placing", "place", "bag", d)).ok
    assert (await compatible(eng, "placing", "place", "bag", d, foreign_cell="rebuild")).ok
    # the status listing offers the rebuild (the UI checkbox sends foreign_cell=error) and
    # reports the configured default
    st = await stage_statuses(eng, d)
    place = next(a for s in st if s.id == "placing" for a in s.actions)
    assert place.foreign_cell == "error"
    assert next(b for b in place.backends if b.backend == "bag").recreates_cell


async def test_other_stage_tables_still_load(tmp_path: Path) -> None:
    toml = '[stages]\nforeign_cell = "rebuild"\n[stages.routing]\nbackend = "aicl-copilot-studio"\n'
    eng = make_eng(tmp_path, toml)
    assert eng.project.config.stage_backend("routing") == "aicl-copilot-studio"
    assert eng.project.config.stage_backend("placing") is None


async def test_auto_choice_prefers_no_rebuild(tmp_path: Path) -> None:
    eng = make_eng(tmp_path, '[defaults]\nlayout = "align"\n')
    d = eng.designs.create("a", netlist_text=NETLIST)
    await eng.designs.update("a", lambda x: setattr(x, "layout", lib_ref(tmp_path / "lib")))
    make_lib(tmp_path / "lib")
    plan = await eng.flow.plan("a", "placing", "place")
    assert plan.backend != "align" and not plan.compat.recreates_cell
    del d


async def test_layout_without_library_still_rebuilds(tmp_path: Path) -> None:
    eng = make_eng(tmp_path)
    d = eng.designs.create("a", netlist_text=NETLIST)
    d.layout = LayoutRef(kind="native", backend="magical", run_dir="/r", cell="ota",
                         preview_path="/r/p.gds")  # fmt: skip
    c = await compatible(eng, "placing", "place", "aicl-copilot-studio", d)
    assert c.ok and c.recreates_cell and not c.uses_library
    gone = lib_ref(tmp_path / "nolib", "magical").model_copy(update={"preview_path": "/r/p.gds"})
    d.layout = gone  # the library file is missing: treated as no library
    assert (await compatible(eng, "placing", "place", "aicl-copilot-studio", d)).recreates_cell


# ---------------------------------------------------------------- the flow


async def test_place_on_a_foreign_library_without_create(tmp_path: Path) -> None:
    eng = make_eng(tmp_path)
    eng.designs.create("a", netlist_text=NETLIST)
    make_lib(tmp_path / "lib", "magical")
    ref = lib_ref(tmp_path / "lib", "magical")
    await eng.designs.update("a", lambda x: setattr(x, "layout", ref))
    job = await eng.flow.run_stage("a", "placing", "place", "aicl-copilot-studio")
    done = await asyncio.wait_for(eng.jobs.wait(job.id), 10)
    assert done.state == JobState.SUCCEEDED
    d = eng.designs.get("a")
    assert d.stage("cell").status == "idle" or d.stage("cell").backend is None  # no rebuild
    assert d.stage("placing").backend == "aicl-copilot-studio" and d.stage("placing").status == "done"  # noqa: E501
    # the result layout is the placer's, and keeps the library for the next consumer
    assert d.layout is not None and d.layout.device_lib == str(tmp_path / "lib" / LIBRARY_FILE)


async def test_error_policy_blocks_the_run(tmp_path: Path) -> None:
    eng = make_eng(tmp_path)
    eng.designs.create("a", netlist_text=NETLIST)
    make_lib(tmp_path / "lib")
    await eng.designs.update("a", lambda x: setattr(x, "layout", lib_ref(tmp_path / "lib")))
    with pytest.raises(StageIncompatible, match="rebuild disabled"):
        await eng.flow.run_stage("a", "placing", "place", "align", {"foreign_cell": "error"})


# ---------------------------------------------------------------- AICL consumer


async def test_aicl_places_a_library_as_abstract_cells(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aicdo.backends.aicl import AiclBackend
    from aicdo.ops.catalogue import CreateFromNetlistRequest, LayoutRefResult, PlaceRequest

    lib = make_lib(tmp_path / "lib")
    lib.pin_gds = "devices_pins.gds"
    (tmp_path / "lib" / "devices_pins.gds").write_bytes(b"labelled")
    lib.save(tmp_path / "lib")
    seen: dict[str, object] = {}

    async def fake_create(self, c, req, ctx, run_dir):  # type: ignore[no-untyped-def]
        seen["create"] = req
        return LayoutRefResult(
            messages=["built"], layout=LayoutRef(kind="session", backend="aicl-copilot-studio", canvas="aicdo_x")  # noqa: E501
        )

    async def fake_place(self, c, req, run_dir, ctx):  # type: ignore[no-untyped-def]
        seen["place"] = req
        return LayoutRefResult(messages=["placed"], layout=req.layout)

    monkeypatch.setattr(AiclBackend, "_create", fake_create)
    monkeypatch.setattr(AiclBackend, "_place", fake_place)
    place = AiclBackend._place_library
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", pdk="ihp-sg13g2")
    res = await place(
        AiclBackend(), None, PlaceRequest(layout=lib_ref(tmp_path / "lib"), name="ota"),  # type: ignore[arg-type]
        tmp_path / "run", ctx,
    )  # fmt: skip
    assert res.ok, res.messages
    creq = seen["create"]
    assert isinstance(creq, CreateFromNetlistRequest)
    assert [b.cell for b in creq.abstracts] == ["nmos_b", "pmos_t"]
    assert all(b.gds_path.endswith("devices_pins.gds") for b in creq.abstracts)  # type: ignore[union-attr]
    assert creq.top == "ota" and Path(str(creq.netlist_path)).is_file()
    assert (tmp_path / "run" / "device_abstracts.sp").is_file()
    assert res.layout is not None and res.layout.kind == "session"  # type: ignore[attr-defined]
    assert res.layout.device_lib == str(tmp_path / "lib" / LIBRARY_FILE)  # type: ignore[attr-defined]
    assert res.messages[0].startswith("placing the native device library")


def test_device_library_endpoint(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from aicdo.api import create_app

    eng = make_eng(tmp_path)
    eng.designs.create("a", netlist_text=NETLIST)
    with TestClient(create_app(eng)) as c:
        assert c.get("/api/v1/designs/a/device-library").json() is None
        make_lib(tmp_path / "lib")
        d = eng.designs.get("a")
        d.layout = lib_ref(tmp_path / "lib")
        eng.designs.save(d)
        body = c.get("/api/v1/designs/a/device-library").json()
    assert body["producer"] == "native" and body["device_cells"] == 2 and body["instances"] == 3
    assert body["devices"][0]["cell"] == "nmos_b" and body["devices"][1]["count"] == 2


def test_abstract_entry_is_marked_only_when_abstract(tmp_path: Path) -> None:
    dev = LibraryDevice(block="b", cell="c", model="m", pins=["A"], params={"w": 1})
    assert "kind" not in dev.model_dump(mode="json")  # a library of devices is unchanged
    ab = LibraryDevice(kind="abstract", block="s", cell="abs_s", pins=["A", "Y"])
    assert ab.model_dump(mode="json")["kind"] == "abstract"
    lib = DeviceLibrary(producer="native", pdk="p", cell="top", devices=[dev, ab], ports=["A"])
    lib.devices[1].instances["X1/a"] = {"A": "n", "Y": "m"}
    lib.save(tmp_path)
    back = DeviceLibrary.load(tmp_path / LIBRARY_FILE)
    assert [d.kind for d in back.devices] == ["device", "abstract"]
    subs = {s.name: s for s in back.device_subckts().subckts}
    assert subs["abs_s"].devices == [] and subs["abs_s"].ports == ["A", "Y"]
    assert "X1/a" in back.top_spice() and "XX1/a" not in back.top_spice()
