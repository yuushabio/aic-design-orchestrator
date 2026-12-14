"""gLayout backend with a fake worker: the plan, the worker requests, the geometry read back into a
device library, the probe, the template list and `generator.generate`. No gLayout needed."""

from __future__ import annotations

import json
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.glayout import GLayoutBackend, devices, runner
from aicdo.backends.glayout import templates as tpl
from aicdo.backends.glayout.runner import GLayoutError
from aicdo.ir import gdsread
from aicdo.ir.cellspec import CellSpec
from aicdo.ir.devicelib import DeviceLibrary
from aicdo.ir.netlist import parse_spice
from aicdo.ir.physical import LayerRef, RoutingLayer, Tech
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    GenerateRequest,
    LayoutRefResult,
    ListTemplatesRequest,
)

PDK = "sky130A"
UNITS = gdsread.read_gds(
    Path(__file__).parent.parent / "fixtures" / "bag" / "devices" / "bag_nmos_w800_l130_ng2.gds"
).units
NMOS_MODEL, PMOS_MODEL = "sky130_fd_pr__nfet_01v8", "sky130_fd_pr__pfet_01v8"

OTA = f"""\
.subckt ota inp inn out vb VDD VSS
XM1 n1 inp tail VSS {NMOS_MODEL} w=2.5 l=0.5 nf=2 mult=1
XM2 out inn tail VSS {NMOS_MODEL} w=2.5 l=0.5 nf=2 mult=1
XM3 n1 n1 VDD VDD {PMOS_MODEL} w=5 l=0.5 nf=2 mult=1
XM4 out n1 VDD VDD {PMOS_MODEL} w=5 l=0.5 nf=2 mult=1
XM5 tail vb VSS VSS {NMOS_MODEL} w=2.5 l=1 nf=2 mult=1
.ends ota
"""
NMOS, PMOS = "glayout_nmos_w2500_l500_nf2", "glayout_pmos_w5000_l500_nf2"


def tech() -> Tech:
    """The routing layers of sky130A the library needs (GDS numbers of the real tech)."""

    def layer(name: str, gds: int, direction: str) -> RoutingLayer:
        return RoutingLayer(
            name=name, gds_layer=gds, gds_datatype=20, direction=direction, pitch=340,
            track_pitch=340, width=140, spacing=140, pin_datatype=16,
        )  # fmt: skip

    return Tech(
        name=PDK, dbu_per_um=1000, label_datatype=5,
        layers=[layer("li1", 67, "vertical"), layer("met1", 68, "horizontal"),
                layer("met2", 69, "vertical")],
        boundary_layer=LayerRef(name="prBoundary", gds_layer=235, gds_datatype=4),
    )  # fmt: skip


def rect(layer: int, dt: int, x1: int, y1: int, x2: int, y2: int) -> gdsread.Element:
    return gdsread.Element(
        kind="boundary", layer=layer, datatype=dt,
        xy=[(x1, y1), (x2, y1), (x2, y2), (x1, y2), (x1, y1)],
    )  # fmt: skip


#: cell box (um) of the fake devices: nmos / pmos
BOX = {"nmos": (4.8, 5.8), "pmos": (4.7, 6.8)}
#: pin rectangles (nm) of a fake cell, on met1 (the gate) and met2 (source, drain, tie bars)
PINS = {
    "D": [(69, 20, 1.5, 4.3, 3.4, 4.7)],
    "G": [(68, 20, 1.8, 1.3, 3.1, 1.6)],
    "S": [(69, 20, 1.5, 3.6, 3.4, 4.0)],
    "B": [(68, 20, 0.3, 0.3, 4.5, 0.7), (68, 20, 0.3, 5.1, 4.5, 5.5)],
}


class FakeWorker:
    """Stands in for gLayout: writes real cell GDS files and answers like worker.py."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.drawn: dict[str, dict[str, float]] = {}  # block -> drawn sizes (w per finger, l)
        self.fail: dict[str, str] = {}  # block -> error
        self.pdks = {"sky130": {"models": {"nfet": NMOS_MODEL, "pfet": PMOS_MODEL}}}
        self.info_error: str | None = None

    async def __call__(
        self, python: str, command: str, request: dict[str, Any], work: Path, **kw: Any
    ) -> dict[str, Any]:
        self.calls.append((command, request))
        if command == "info":
            if self.info_error:
                raise GLayoutError(self.info_error)
            return {"ok": True, "glayout": "0.2.0", "gdsfactory": "7.7.0", "python": "3.11.18",
                    "pdks": self.pdks}  # fmt: skip
        if command == "devices":
            return self.devices(request)
        if command == "generate":
            out = Path(request["out_gds"])
            out.parent.mkdir(parents=True, exist_ok=True)
            gdsread.write_cell(UNITS, [rect(68, 20, 0, 0, 1000, 1000)], out, request["cell"])
            return {"ok": True, "gds": str(out), "box": [1.0, 1.0], "ports": [{"name": "a"}],
                    "notes": []}  # fmt: skip
        raise AssertionError(command)

    def devices(self, request: dict[str, Any]) -> dict[str, Any]:
        out = Path(request["out_dir"])
        out.mkdir(parents=True, exist_ok=True)
        cells: dict[str, Any] = {}
        for d in request["devices"]:
            block = d["block"]
            if block in self.fail:
                cells[block] = {"ok": False, "error": self.fail[block]}
                continue
            w, h = BOX[d["kind"]]
            els = [rect(64, 20, 0, 0, round(w * 1000), round(h * 1000))]  # n-well to the box
            els.append(rect(67, 20, 1000, 1000, 1200, 3000))  # li1 strip
            pins: dict[str, Any] = {}
            for term, rows in PINS.items():
                if term == "B" and not d["tie"]:
                    continue
                pins[term] = [[lay, dt, x1, y1, x2, y2] for lay, dt, x1, y1, x2, y2 in rows]
                els += [
                    rect(lay, dt, round(x1 * 1000), round(y1 * 1000), round(x2 * 1000),
                         round(y2 * 1000))
                    for lay, dt, x1, y1, x2, y2 in rows
                ]  # fmt: skip
            gds = out / f"{block}.gds"
            gdsread.write_cell(UNITS, els, gds, block)
            dr = self.drawn.get(block, {"w": d["width"], "l": d["length"]})
            cells[block] = {"ok": True, "gds": str(gds), "box": [w, h], "pins": pins,
                            "drawn": dr}  # fmt: skip
        # n-well to n-well 1.27 um, met1 to met1 0.14 um
        rules = [[[64, 20], [64, 20], 1.27], [[68, 20], [68, 20], 0.14]]
        return {"ok": True, "cells": cells, "rules": rules, "models": {},
                "notes": ["active_tap mapped to the tap layer (65, 44)"]}  # fmt: skip


@pytest.fixture
def fake() -> FakeWorker:
    return FakeWorker()


@pytest.fixture
def backend(fake: FakeWorker, monkeypatch: pytest.MonkeyPatch) -> GLayoutBackend:
    be = GLayoutBackend(runner=fake)
    monkeypatch.setattr(GLayoutBackend, "_tech", lambda self, ctx, pdk: tech())
    return be


@pytest.fixture
def ctx(tmp_path: Path) -> BackendContext:
    (tmp_path / "run").mkdir()
    return BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run", pdk=PDK, pdk_root="/pdks/sky130A",
        settings={"python": sys.executable},
    )  # fmt: skip


def create(
    be: GLayoutBackend, ctx: BackendContext, tmp_path: Path, text: str = OTA, **opts: Any
) -> Awaitable[Any]:
    return be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=text, name="ota", out_dir=str(tmp_path / "lib"),
            options={"mode": "devices", **opts},
        ),
        ctx,
    )  # fmt: skip


# ---------------------------------------------------------------------- the plan


def test_identical_devices_share_one_cell() -> None:
    plan = devices.plan_devices(OTA, PDK)
    assert set(plan.groups) == {NMOS, PMOS, "glayout_nmos_w2500_l1000_nf2"}
    g = plan.groups[NMOS]
    assert [i.name for i in g.instances] == ["XM1", "XM2"]
    assert g.instances[0].nets == {"D": "n1", "G": "inp", "S": "tail", "B": "VSS"}
    assert plan.ports == ["inp", "inn", "out", "vb", "VDD", "VSS"] and plan.cell == "ota"
    assert plan.warnings == []


def test_w_is_total_and_cells_get_the_width_per_finger() -> None:
    plan = devices.plan_devices(OTA, PDK)
    g = plan.groups[NMOS]
    assert (g.kind, g.model, g.nf, g.w_um, g.l_um) == ("nmos", NMOS_MODEL, 2, 2.5, 0.5)
    assert g.width_per_finger == 1.25
    req = g.request(devices.DrawOptions())
    assert req["width"] == 1.25 and req["length"] == 0.5 and req["fingers"] == 2
    assert req["tie"] is True and req["dummy"] is False and req["dnwell"] is False
    assert req["sd_top"] == "met3" and req["gate_top"] == "met2"
    assert plan.groups[PMOS].kind == "pmos"


def test_si_numbers_are_micrometres_too() -> None:
    text = OTA.replace("w=2.5 l=0.5", "w=2.5u l=500n")
    assert set(devices.plan_devices(text, PDK).groups) == set(devices.plan_devices(OTA, PDK).groups)


def test_a_multiplier_is_refused_naming_the_device() -> None:
    pm = f"{PMOS_MODEL} w=5 l=0.5 nf=2"
    text = OTA.replace(f"{pm} mult=1", f"{pm} mult=2", 1)
    with pytest.raises(devices.DevicesError) as exc:
        devices.plan_devices(text, PDK)
    assert "XM3" in str(exc.value) and "mult=2" in str(exc.value) and "nf" in str(exc.value)


def test_non_transistors_are_refused_with_the_names() -> None:
    res = "XR1 a b VSS sky130_fd_pr__res_high_po_0p35 w=0.35 l=2"
    text = OTA.replace(".ends ota", f"{res}\n.ends ota")
    with pytest.raises(devices.DevicesError) as exc:
        devices.plan_devices(text, PDK)
    assert "XR1" in str(exc.value) and "transistors" in str(exc.value)


def test_only_sky130_is_wired() -> None:
    with pytest.raises(devices.DevicesError) as exc:
        devices.plan_devices(OTA, "ihp-sg13g2")
    assert "sky130A" in str(exc.value) and "ihp-sg13g2" in str(exc.value)


def test_options() -> None:
    o = devices.draw_options(
        {"taps": "none", "dummy": "true", "guard_ring": True, "sd_layer": "met2"}
    )
    got = (o.taps, o.dummy, o.guard_ring, o.dnwell, o.sd_layer)
    assert got == ("none", True, True, False, "met2")
    with pytest.raises(devices.DevicesError, match="taps"):
        devices.draw_options({"taps": "ring"})
    with pytest.raises(devices.DevicesError, match="sd_layer"):
        devices.draw_options({"sd_layer": "met9"})


def test_taps_none_and_dnwell_warn() -> None:
    plan = devices.plan_devices(OTA, PDK, opts=devices.DrawOptions(taps="none", dnwell=True))
    assert any("taps=none" in w for w in plan.warnings)
    assert any("dnwell" in w for w in plan.warnings)


# ---------------------------------------------------------------------- drawn sizes, LVS


def test_the_lvs_netlist_keeps_x_calls_with_metres() -> None:
    plan = devices.plan_devices(OTA, PDK)
    nl = parse_spice(devices.lvs_spice(plan.circuit, PDK))
    sub = nl.subckts[0] if nl.subckts else nl
    m1 = next(d for d in sub.devices if d.name == "XM1")
    assert m1.params["w"] == pytest.approx(2.5e-6) and m1.params["l"] == pytest.approx(5e-7)
    assert m1.params["nf"] == 2


def test_snapped_sizes_go_to_the_lvs_netlist_with_a_warning() -> None:
    plan = devices.plan_devices(OTA, PDK)
    msgs = devices.apply_drawn(
        plan, {NMOS: {"w": 1.26, "l": 0.5}, PMOS: {"w": 2.5, "l": 0.5}}, PDK
    )
    assert len(msgs) == 1 and "XM1" in msgs[0] and "2.52" in msgs[0] and "warning:" in msgs[0]
    assert plan.groups[NMOS].drawn_w_um == pytest.approx(2.52)
    assert plan.groups[PMOS].drawn_w_um is None
    nl = parse_spice(devices.lvs_spice(plan.circuit, PDK))
    sub = nl.subckts[0] if nl.subckts else nl
    by = {d.name: d for d in sub.devices}
    assert by["XM1"].params["w"] == pytest.approx(2.52e-6)
    assert by["XM2"].params["w"] == pytest.approx(2.52e-6)
    assert by["XM3"].params["w"] == pytest.approx(5e-6)


def test_sizes_within_the_tolerance_are_not_changed() -> None:
    plan = devices.plan_devices(OTA, PDK)
    assert devices.apply_drawn(plan, {NMOS: {"w": 1.25001, "l": 0.50001}}, PDK) == []


# ---------------------------------------------------------------------- the library


async def test_create_writes_a_device_library(
    backend: GLayoutBackend, fake: FakeWorker, ctx: BackendContext, tmp_path: Path
) -> None:
    res = await create(backend, ctx, tmp_path)
    assert isinstance(res, LayoutRefResult) and res.ok and res.layout is not None, res.messages
    out = tmp_path / "lib"
    assert res.layout.device_lib == str(out / "device_lib.json")
    assert res.layout.backend == "glayout" and res.layout.cell == "ota_devices"
    lib = DeviceLibrary.load(res.layout.device_lib)
    assert lib.producer == "glayout" and lib.pdk == PDK
    assert {d.cell: sorted(d.instances) for d in lib.devices} == {
        NMOS: ["XM1", "XM2"], PMOS: ["XM3", "XM4"], "glayout_nmos_w2500_l1000_nf2": ["XM5"],
    }  # fmt: skip
    for d in lib.devices:
        assert d.pins == ["D", "G", "S", "B"] and d.model in (NMOS_MODEL, PMOS_MODEL)
    for f in ("devices.gds", "devices_pins.gds", "problem.json", "netlist_lvs.sp",
              "devices_preview.gds", f"cells/{NMOS}.gds"):  # fmt: skip
        assert (out / f).is_file(), f
    # one worker call for the three cells
    assert [c for c, _ in fake.calls] == ["devices"]
    req = fake.calls[0][1]
    assert req["pdk"] == "sky130" and [d["block"] for d in req["devices"]][0] == NMOS
    assert any("active_tap mapped" in m for m in res.messages)
    assert any("3 gLayout cell masters" in m for m in res.messages)


async def test_pins_obstructions_and_box_of_a_cell(
    backend: GLayoutBackend, ctx: BackendContext, tmp_path: Path
) -> None:
    res = await create(backend, ctx, tmp_path)
    assert res.ok, res.messages
    lib = DeviceLibrary.load(res.layout.device_lib)
    prob = lib.load_problem()
    blk = prob.blocks[NMOS]
    pins = {p.name: p for p in blk.pins}
    assert set(pins) == {"D", "G", "S", "B"}
    assert {s.layer for s in pins["D"].shapes} == {"met2"}
    assert {s.layer for s in pins["G"].shapes} == {"met1"}
    assert len(pins["B"].shapes) == 2
    # the n-well of the fake NMOS runs to the box: half the n-well space (0.635 um) on each side
    # of the pmos; the nmos' well has the same reach, so its margin is the same
    px, py = tech().to_dbu(0.64), tech().to_dbu(0.64)
    pm = prob.blocks[PMOS]
    assert (pm.width, pm.height) == (4700 + 2 * px, 6800 + 2 * py)
    # the pin shapes moved in by the margin
    d = {s.layer: s.rect for s in pins["D"].shapes}["met2"]
    assert (d.x1, d.y1) == (1500 + px, 4300 + py)
    assert any(o.layer == "li1" for o in blk.obstructions)
    assert any(m.startswith("cell " + PMOS + ": box") and "640 / 640" in m for m in res.messages)
    flat = gdsread.read_gds(tmp_path / "lib" / "cells" / f"{NMOS}.gds")
    assert not [e for e in flat.cells[NMOS] if e.kind in ("sref", "aref")]


async def test_drawn_sizes_reach_the_lvs_netlist(
    backend: GLayoutBackend, fake: FakeWorker, ctx: BackendContext, tmp_path: Path
) -> None:
    fake.drawn[NMOS] = {"w": 1.26, "l": 0.5}
    res = await create(backend, ctx, tmp_path)
    assert res.ok and any("warning:" in m and "snaps" in m for m in res.messages)
    text = (tmp_path / "lib" / "netlist_lvs.sp").read_text()
    assert "2.52e-06" in text or "2.52u" in text or "2.52e-6" in text


async def test_taps_none_has_no_pin_b_and_leaves_the_terminal_unlaid(
    backend: GLayoutBackend, ctx: BackendContext, tmp_path: Path
) -> None:
    res = await create(backend, ctx, tmp_path, taps="none")
    assert res.ok, res.messages
    assert any("taps=none" in m for m in res.messages)
    lib = DeviceLibrary.load(res.layout.device_lib)
    for d in lib.devices:
        assert d.unlaid == ["B"]
    assert {p.name for p in lib.load_problem().blocks[NMOS].pins} == {"D", "G", "S"}


async def test_a_cell_gLayout_cannot_draw_is_an_error_naming_it(
    backend: GLayoutBackend, fake: FakeWorker, ctx: BackendContext, tmp_path: Path
) -> None:
    fake.fail[PMOS] = "RuntimeError: gLayout draws sky130_fd_pr__pfet_01v8 for a pmos, not x"
    res = await create(backend, ctx, tmp_path)
    assert not res.ok
    msg = " ".join(res.messages)
    assert PMOS in msg and "XM3" in msg and "XM4" in msg and "gLayout draws" in msg


async def test_unknown_mode_and_other_pdk_are_errors(
    backend: GLayoutBackend, ctx: BackendContext, tmp_path: Path
) -> None:
    res = await backend.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=OTA, name="ota", options={"mode": "rows"}),
        ctx,
    )
    assert not res.ok and "mode" in res.messages[0]
    res = await create(backend, ctx, tmp_path, pdk="ihp-sg13g2")
    assert not res.ok and "sky130A" in res.messages[0]


async def test_a_netlist_without_the_python_is_an_install_hint(
    fake: FakeWorker, tmp_path: Path
) -> None:
    be = GLayoutBackend(runner=fake)
    c = BackendContext(
        project_root=tmp_path, run_dir=tmp_path, pdk=PDK, pdk_root="/x",
        settings={"glayout_home": str(tmp_path / "nope")},
    )  # fmt: skip
    res = await create(be, c, tmp_path)
    assert not res.ok and "install.sh" in res.messages[0]
    assert fake.calls == []


# ---------------------------------------------------------------------- probe, catalogue


async def test_probe_reports_version_python_and_pdks(
    backend: GLayoutBackend, ctx: BackendContext
) -> None:
    p = await backend.probe(ctx)
    assert p.available and p.version == "0.2.0" and p.reason == ""
    assert p.details["gdsfactory"] == "7.7.0" and p.details["pdks"] == ["sky130"]
    assert p.details["aicdo_pdks"] == [PDK] and p.details["python"] == sys.executable


async def test_probe_unavailable_reasons(
    fake: FakeWorker, ctx: BackendContext, tmp_path: Path
) -> None:
    missing = BackendContext(
        project_root=tmp_path, run_dir=tmp_path, settings={"glayout_home": str(tmp_path / "x")}
    )
    p = await GLayoutBackend(runner=fake).probe(missing)
    assert not p.available and "install.sh" in p.reason and p.details["error"] == p.reason
    wrong = BackendContext(
        project_root=tmp_path, run_dir=tmp_path, settings={"python": str(tmp_path / "no-python")}
    )
    p = await GLayoutBackend(runner=fake).probe(wrong)
    assert not p.available and "[backends.glayout] python" in p.reason
    fake.info_error = "ImportError: no module glayout"
    p = await GLayoutBackend(runner=fake).probe(ctx)
    assert not p.available and "does not run" in p.reason and "ImportError" in p.reason
    fake.info_error = None
    fake.pdks = {"gf180": {"models": {}}}
    p = await GLayoutBackend(runner=fake).probe(ctx)
    assert not p.available and "sky130" in p.reason and p.version == "0.2.0"


async def test_the_cell_generator_is_listed(backend: GLayoutBackend, ctx: BackendContext) -> None:
    algs = await backend.algorithms("cell", ctx)
    assert [a.name for a in algs] == ["devices"] and algs[0].available and algs[0].default
    props = algs[0].options_schema["properties"]
    assert set(props) == {
        "taps", "dummy", "guard_ring", "sd_layer", "gate_layer", "tap_layer", "dnwell"
    }
    assert algs[0].options_schema["x-request"] == {"mode": "devices"}
    assert await backend.algorithms("placer", ctx) == []
    other = BackendContext(project_root=ctx.project_root, run_dir=ctx.run_dir, pdk="ihp-sg13g2",
                           settings=ctx.settings)  # fmt: skip
    assert not (await backend.algorithms("cell", other))[0].available


def test_capabilities_declare_the_device_library() -> None:
    caps = GLayoutBackend().capabilities()
    feats = caps["layout.create_from_netlist"].features
    assert feats["produces_device_library"] == {"option": "mode", "value": "devices"}
    assert feats["produces_device_library_pdks"] == [PDK]
    assert not GLayoutBackend().consumes_device_library("layout.place")
    assert GLayoutBackend().pdk_support("layout.create_from_netlist", PDK) is None
    assert GLayoutBackend().pdk_support("layout.create_from_netlist", "ihp-sg13g2")


async def test_templates_are_listed(backend: GLayoutBackend) -> None:
    res = await backend.handle("generator.list_templates", ListTemplatesRequest(pdk=PDK), None)  # type: ignore[arg-type]
    assert res.ok
    names = [t.name for t in res.templates]  # type: ignore[attr-defined]
    assert names == [
        "nmos", "pmos", "current_mirror", "diff_pair", "flipped_voltage_follower", "opamp"
    ]  # fmt: skip
    cm = next(t for t in res.templates if t.name == "current_mirror")  # type: ignore[attr-defined]
    assert cm.params["numcols"] == 3 and cm.param_docs["numcols"].default == 3 and cm.default
    bad = await backend.handle("generator.list_templates", ListTemplatesRequest(pdk="ihp"), None)  # type: ignore[arg-type]
    assert not bad.ok


async def test_generate_calls_the_worker_with_the_template_defaults(
    backend: GLayoutBackend, fake: FakeWorker, ctx: BackendContext, tmp_path: Path
) -> None:
    res = await backend.handle(
        "generator.generate",
        GenerateRequest(
            spec=CellSpec(name="cm", pdk=PDK), template="current_mirror", params={"numcols": 4},
            out_dir=str(tmp_path / "g"),
        ),
        ctx,
    )
    assert res.ok, res.messages
    cmd, req = fake.calls[-1]
    assert cmd == "generate" and req["func"] == "current_mirror"
    assert req["params"]["numcols"] == 4 and req["params"]["device"] == "nfet"
    assert "length" not in req["params"] or req["params"]["length"] is not None
    assert Path(res.artifacts[0].path).is_file() and res.artifacts[0].path.endswith("cm.gds")
    bad = await backend.handle(
        "generator.generate",
        GenerateRequest(spec=CellSpec(name="x", pdk=PDK), template="nope"),
        ctx,
    )
    assert not bad.ok and "nope" in bad.messages[0]


def test_every_template_param_has_a_doc() -> None:
    for t in tpl.TEMPLATES.values():
        info = t.info([PDK])
        assert set(info.param_docs) == set(t.params)
        assert all(d.description for d in info.param_docs.values()), t.name


# ---------------------------------------------------------------------- the runner


def stub_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> Path:
    script = tmp_path / "stub_worker.py"
    script.write_text(body)
    monkeypatch.setattr(runner, "WORKER", script)
    return script


RUN: Callable[..., Awaitable[dict[str, Any]]] = runner.run_worker


async def test_run_worker_round_trips_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stub_worker(
        tmp_path, monkeypatch,
        "import json, sys\nreq = json.load(open(sys.argv[2]))\n"
        "json.dump({'ok': True, 'echo': req, 'cmd': sys.argv[1]}, open(sys.argv[3], 'w'))\n",
    )  # fmt: skip
    res = await RUN(sys.executable, "devices", {"a": 1}, tmp_path / "w")
    assert res["echo"] == {"a": 1} and res["cmd"] == "devices"
    assert json.loads((tmp_path / "w" / "glayout_devices.request.json").read_text()) == {"a": 1}


async def test_run_worker_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stub_worker(
        tmp_path, monkeypatch,
        "import json, sys\nprint('some log line')\n"
        "json.dump({'ok': False, 'error': 'boom'}, open(sys.argv[3], 'w'))\n",
    )  # fmt: skip
    with pytest.raises(GLayoutError, match="failed: boom"):
        await RUN(sys.executable, "devices", {}, tmp_path / "w")
    stub_worker(tmp_path, monkeypatch, "import sys\nprint('crashing')\nsys.exit(3)\n")
    with pytest.raises(GLayoutError, match="exited with 3 and wrote no result: crashing"):
        await RUN(sys.executable, "devices", {}, tmp_path / "w")
    stub_worker(tmp_path, monkeypatch, "import sys\nopen(sys.argv[3], 'w').write('{no')\n")
    with pytest.raises(GLayoutError, match="unreadable"):
        await RUN(sys.executable, "devices", {}, tmp_path / "w")
    with pytest.raises(GLayoutError, match="cannot start"):
        await RUN(str(tmp_path / "nonexistent-python"), "info", {}, tmp_path / "w")
