"""The `analace-kernel` backend against the real ANALACE Kernel worker (IHP SG13G2).

Needs the worker command: `analace-kernel-headless` on PATH, or a checkout with a venv at
`$AICL_COP_WORK_DIR` and the PDK / KLayout set up there
(`setup/config.env`). The worker is started and stopped by the tests; nothing else is touched.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.analace_kernel import AnalaceKernelBackend
from aicdo.backends.analace_kernel import placement as lplacement
from aicdo.backends.analace_kernel.worker import default_command
from aicdo.backends.bag import DEFAULT_BAG_HOME, ROWS_MODE, BagBackend
from aicdo.backends.base import BackendContext
from aicdo.ir import gdsread
from aicdo.ir.artifact import ArtifactKind
from aicdo.ir.devicelib import DeviceLibrary
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.physical import ORIENTS, Placement, Rect, transform_rect
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    ExportLayoutRequest,
    LvsRequest,
    NetlistFromTemplateRequest,
    PlaceRequest,
    ReleaseRequest,
    RouteRequest,
)

WORK_DIR = os.environ.get("AICL_COP_WORK_DIR", "")
BAG_HOME = Path(DEFAULT_BAG_HOME)  # computed at import: the unit-test HOME is faked per test
PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"
NETLIST = Path(__file__).parent.parent / "fixtures" / "xschem" / "ota5t.spice"

pytestmark = [
    pytest.mark.requires_analace_kernel,
    pytest.mark.skipif(
        default_command(WORK_DIR) is None, reason="ANALACE Kernel worker command not available"
    ),
]


def make_ctx(root: Path, name: str) -> BackendContext:
    return BackendContext(
        project_root=root,
        run_dir=root / "runs" / name,
        pdk="ihp-sg13g2",
        pdk_root=str(PDK_ROOT),
        pdk_roots={"ihp-sg13g2": str(PDK_ROOT)},
        settings={"work_dir": WORK_DIR},
    )


@pytest.fixture
async def be() -> AsyncIterator[AnalaceKernelBackend]:
    b = AnalaceKernelBackend()
    yield b
    await b.aclose()


def ref_of(res: object) -> LayoutRef:
    return LayoutRef.model_validate(res.model_dump()["layout"])  # type: ignore[attr-defined]


async def ota5t(be: AnalaceKernelBackend, tmp: Path, **opts: object) -> LayoutRef:
    res = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(NETLIST), name="ota5t", top="ota5t", options=dict(opts)
        ),
        make_ctx(tmp, "create"),
    )
    assert res.ok, res.messages
    return ref_of(res)


async def test_probe(be: AnalaceKernelBackend, tmp_path: Path) -> None:
    probe = await be.probe(make_ctx(tmp_path, "probe"))
    assert probe.available, probe.details
    assert probe.details["protocol"] == "aicl.headless/1"
    assert "ihpSG13G2" in probe.details["processes"]
    assert "RCA_PLACER" in probe.details["placers"] and "ATLAS_ROUTER" in probe.details["routers"]
    placers = await be.algorithms("placer", make_ctx(tmp_path, "probe"))
    assert any(a.default and a.name == "RCA_PLACER" for a in placers)
    assert any(not a.available for a in placers)  # ARC_PLACER is interactive


async def test_ota5t_create_place_route_drc_lvs(be: AnalaceKernelBackend, tmp_path: Path) -> None:
    ref = await ota5t(be, tmp_path)
    assert ref.backend == "analace-kernel" and ref.preview_path
    placed = await be.handle(
        "layout.place",
        PlaceRequest(layout=ref, netlist_path=str(NETLIST), options={"placer.quick": True}),
        make_ctx(tmp_path, "place"),
    )
    assert placed.ok, placed.messages
    plc = next(a for a in placed.artifacts if a.kind == ArtifactKind.PLACEMENT)
    placement = Placement.model_validate_json(Path(plc.path).read_text())
    assert placement.source is not None and placement.source.backend == "analace-kernel"
    area = placement.metrics["bbox_w_um"] * placement.metrics["bbox_h_um"]  # type: ignore[operator]
    routed = await be.handle(
        "layout.route",
        RouteRequest(layout=ref_of(placed), options={"export_gds": True}),
        make_ctx(tmp_path, "route"),
    )
    assert routed.ok, routed.messages
    assert routed.model_dump()["metrics"]["failed_nets"] == 0
    rref = ref_of(routed)
    drc = await be.handle(
        "verify.drc",
        DrcRequest(layout_path=str(rref.canvas), pdk="ihp-sg13g2"),
        make_ctx(tmp_path, "drc"),
    )
    lvs = await be.handle(
        "verify.lvs",
        LvsRequest(layout_path=str(rref.canvas), netlist_path=str(NETLIST), top="ota5t"),
        make_ctx(tmp_path, "lvs"),
    )
    d, v = drc.model_dump(), lvs.model_dump()
    print(  # noqa: T201
        f"[analace-kernel ota5t] area {area:.1f} um2, routed {routed.model_dump()['metrics']}, "
        f"DRC {d['violations']}, LVS match {v['match']}"
    )
    assert drc.ok and d["violations"] == 0, drc.messages
    assert lvs.ok and v["match"] is True, lvs.messages
    assert any("request netlist" in m for m in lvs.messages)


async def test_failed_route_is_not_ok_and_names_the_nets(
    be: AnalaceKernelBackend, tmp_path: Path
) -> None:
    ref = await ota5t(be, tmp_path)
    # a net that the netlist does not have: the worker refuses it (an error, not a silent skip)
    res = await be.handle(
        "layout.route",
        RouteRequest(layout=ref, nets=["no_such_net"]),
        make_ctx(tmp_path, "route"),
    )
    assert not res.ok and res.messages


async def test_orientation_mapping(be: AnalaceKernelBackend, tmp_path: Path) -> None:
    """Every worker orientation of an asymmetric abstract cell, against `transform_rect`."""
    ctx = make_ctx(tmp_path, "orient")
    units = _real8(1e-3) + _real8(1e-9)
    gds = tmp_path / "asym.gds"
    box1 = [(0, 0), (1000, 0), (1000, 300), (0, 300), (0, 0)]
    box2 = [(0, 2000), (300, 2000), (300, 2300), (0, 2300), (0, 2000)]
    shapes = [
        gdsread.Element("boundary", 8, 0, box1),
        gdsread.Element("boundary", 8, 0, box2),
        gdsread.Element("text", 8, 0, [(150, 150)], text="A"),
        gdsread.Element("text", 8, 0, [(150, 2150)], text="B"),
    ]
    gdsread.write_cell(units, shapes, gds, "ASYM")
    (tmp_path / "asym.sp").write_text(".subckt ASYM A B\n.ends ASYM\n")
    (tmp_path / "top.sp").write_text(".subckt top a b\nXA1 a b ASYM\n.ends top\n")
    w = await be._session(ctx)
    await w.call(
        "abstract.import",
        {"gds": str(gds), "cells": ["ASYM"], "netlist": str(tmp_path / "asym.sp")},
    )
    await w.call(
        "design.from_netlist", {"name": "t", "path": str(tmp_path / "top.sp"), "top": "top"}
    )
    base: list[Rect] = []
    size = (0, 0)
    for worker_orient in lplacement.TO_AICDO:
        payload = {
            "schema": "aicl.placement/1", "dbu_um": 0.001,
            "instances": [{"name": "XA1", "x": 40000, "y": 40000, "orient": worker_orient}],
        }  # fmt: skip
        await w.call("placement.apply", {"name": "t", "placement": payload, "strict": True})
        cell = (await w.call("design.cells", {"name": "t"}))["cells"][0]
        out = tmp_path / "t.gds"
        await w.call("export.gds", {"name": "t", "out": str(out), "labels": "all"})
        g = gdsread.read_gds(out)
        got = sorted(
            e.bbox()
            for e in gdsread.flatten(g, g.roots()[-1])
            if e.kind == "boundary" and (e.layer, e.datatype) == (8, 0)
        )
        x, y = round(cell["x"] * 1000), round(cell["y"] * 1000)
        if worker_orient == "R0":
            base = [Rect(x1=b[0] - x, y1=b[1] - y, x2=b[2] - x, y2=b[3] - y) for b in got]
            size = (round(cell["w"] * 1000), round(cell["h"] * 1000))
        aicdo = lplacement.TO_AICDO[worker_orient]
        want = sorted(
            (r.x1, r.y1, r.x2, r.y2)
            for r in (transform_rect(b, aicdo, size[0], size[1], x, y) for b in base)
        )
        assert got == want, (worker_orient, aicdo)
        # and no other aicdo orientation gives the same shapes (the cell is asymmetric)
        same = [
            o
            for o in ORIENTS
            if sorted(
                (r.x1, r.y1, r.x2, r.y2)
                for r in (transform_rect(b, o, size[0], size[1], x, y) for b in base)
            )
            == got
        ]
        assert same == [aicdo], (worker_orient, same)


def _real8(v: float) -> bytes:
    sign, e, m = 0, 0, v
    while m >= 1:
        m, e = m / 16, e + 1
    while m < 1 / 16:
        m, e = m * 16, e - 1
    return bytes([sign | (e + 64)]) + int(m * (1 << 56)).to_bytes(7, "big")


async def test_crash_and_restart_recovery(be: AnalaceKernelBackend, tmp_path: Path) -> None:
    """Kill the worker after placing: routing rebuilds the design from the saved placement,
    and DRC / export of a lost design use the saved GDS, each with a warning."""
    ref = await ota5t(be, tmp_path)
    placed = await be.handle(
        "layout.place",
        PlaceRequest(layout=ref, netlist_path=str(NETLIST)),
        make_ctx(tmp_path, "place"),
    )
    assert placed.ok, placed.messages
    plc = next(a for a in placed.artifacts if a.kind == ArtifactKind.PLACEMENT)
    pref = ref_of(placed)
    w = await be._session(make_ctx(tmp_path, "x"))
    assert w.restarts == 0
    assert w._proc is not None
    w._proc.kill()  # the worker dies; its designs are gone
    await w._proc.wait()
    routed = await be.handle(
        "layout.route",
        RouteRequest(
            layout=pref, netlist_path=str(NETLIST), name="ota5t", top="ota5t",
            fallback_placement=plc.path,
        ),
        make_ctx(tmp_path, "route"),
    )  # fmt: skip
    assert routed.ok, routed.messages
    assert any("was gone; rebuilt it from the placement" in m for m in routed.messages)
    assert w.restarts == 1 and w.generation == 2
    rref = ref_of(routed)
    assert rref.preview_path and Path(rref.preview_path).is_file()
    # lose the worker again: the checks and the export fall back to the GDS saved after routing
    assert w._proc is not None
    w._proc.kill()
    await w._proc.wait()
    drc = await be.handle(
        "verify.drc",
        DrcRequest(layout_path=str(rref.canvas), fallback_gds=rref.preview_path),
        make_ctx(tmp_path, "drc"),
    )
    assert drc.ok and drc.model_dump()["violations"] == 0, drc.messages
    assert any("is not in the AICL worker" in m for m in drc.messages)
    exp = await be.handle(
        "layout.export_gds",
        ExportLayoutRequest(layout_path=str(rref.canvas), fallback_gds=rref.preview_path),
        make_ctx(tmp_path, "export"),
    )
    assert exp.ok and exp.artifacts
    rel = await be.handle(
        "layout.release", ReleaseRequest(layout=rref), make_ctx(tmp_path, "release")
    )
    assert rel.ok


async def test_native_place_then_analace_kernel_route_with_the_library(
    be: AnalaceKernelBackend, tmp_path: Path
) -> None:
    """Handoff with the library: native's cells (abstracts) placed by native, routed here."""
    pytest.importorskip("aicdo.backends.native")
    from aicdo.backends.klayout import KLayoutBackend
    from aicdo.backends.native import NativeBackend

    if (
        shutil.which("klayout") is None
        or not (PDK_ROOT / "libs.tech/klayout/python/sg13g2_pycell_lib").is_dir()
    ):
        pytest.skip("KLayout or the IHP PCells are missing (native cells)")
    nb = NativeBackend()
    res = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(NETLIST), name="ota5t", top="ota5t"),
        make_ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    nref = ref_of(res)
    assert nref.device_lib
    placed = await nb.handle(
        "layout.place", PlaceRequest(layout=nref, placer="anneal"), make_ctx(tmp_path, "p")
    )
    assert placed.ok, placed.messages
    plc = next(a for a in placed.artifacts if a.kind == ArtifactKind.PLACEMENT)
    routed = await be.handle(
        "layout.route",
        RouteRequest(
            layout=ref_of(placed), netlist_path=str(NETLIST), placement_path=plc.path,
            name="ota5t", options={"export_gds": True},
        ),
        make_ctx(tmp_path, "r"),
    )  # fmt: skip
    assert routed.ok, routed.messages
    text = "\n".join(routed.messages)
    assert "device cells (abstracts from the device library)" in text
    gds = next(a for a in routed.artifacts if a.kind == ArtifactKind.GDS)
    lib = DeviceLibrary.load(str(nref.device_lib))
    kb = KLayoutBackend()
    out = str(tmp_path / "v")
    drc = await kb.handle(
        "verify.drc",
        DrcRequest(layout_path=gds.path, cell=ref_of(routed).canvas, pdk="ihp-sg13g2", out_dir=out),
        make_ctx(tmp_path, "d"),
    )
    lvs = await kb.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=gds.path, cell=ref_of(routed).canvas, pdk="ihp-sg13g2",
            netlist_path=str(lib.path(lib.netlist_lvs)), top=lib.cell, out_dir=out,
        ),
        make_ctx(tmp_path, "l"),
    )  # fmt: skip
    mx = routed.model_dump()["metrics"]
    print(  # noqa: T201
        f"[native place -> analace-kernel route] metrics {mx}, KLayout DRC "
        f"{drc.model_dump()['violations']}, LVS match {lvs.model_dump()['match']}"
    )
    assert mx["failed_nets"] == 0


async def test_bag_rows_ota_5t_place_and_route(be: AnalaceKernelBackend, tmp_path: Path) -> None:
    """BAG rows mode (one cell per device row) placed and routed as library abstracts."""
    if not (BAG_HOME / "ws_ihp").is_dir():
        pytest.skip("BAG IHP plugin not installed")
    ctx = make_ctx(tmp_path, "bag")
    bag = BagBackend()
    nl = await bag.handle(
        "netlist.from_template",
        NetlistFromTemplateRequest(template="ota_5t", name="t_ota_5t", pdk="ihp-sg13g2"),
        ctx,
    )
    assert nl.ok, nl.messages
    sp = Path(next(a.path for a in nl.artifacts if a.path.endswith(".sp")))
    lib_dir = tmp_path / "lib"
    made = await bag.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(sp), name="t_ota_5t", out_dir=str(lib_dir),
            options={"mode": ROWS_MODE, "pdk": "ihp-sg13g2", "specs_file": "ota_5t"},
        ),
        ctx,
    )  # fmt: skip
    assert made.ok and made.model_dump()["layout"]["device_lib"], made.messages
    bref = ref_of(made)
    placed = await be.handle(
        "layout.place",
        PlaceRequest(layout=bref, name="t_ota_5t", netlist_path=str(sp)),
        make_ctx(tmp_path, "place"),
    )
    assert placed.ok, placed.messages
    assert any("imported as abstract cells" in m for m in placed.messages)
    routed = await be.handle(
        "layout.route",
        RouteRequest(layout=ref_of(placed), options={"export_gds": True}),
        make_ctx(tmp_path, "route"),
    )
    print(f"[bag rows ota_5t -> analace-kernel] ok {routed.ok}: {routed.messages}")  # noqa: T201
    assert routed.ok, routed.messages
    assert json.loads(json.dumps(routed.model_dump()["metrics"]))["failed_nets"] == 0
    # the checks as the flow sends them for a library layout: the library's LVS netlist
    lib = DeviceLibrary.load(str(bref.device_lib))
    rref = ref_of(routed)
    drc = await be.handle(
        "verify.drc", DrcRequest(layout_path=str(rref.canvas)), make_ctx(tmp_path, "drc")
    )
    lvs = await be.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=str(rref.canvas), netlist_path=str(lib.path(lib.netlist_lvs)), top=lib.cell
        ),
        make_ctx(tmp_path, "lvs"),
    )
    print(  # noqa: T201
        f"[bag rows ota_5t -> analace-kernel] DRC {drc.model_dump()['violations']} "
        f"{drc.messages[:3]}; LVS {lvs.model_dump()['match']} {lvs.messages[:4]}"
    )
    assert drc.ok and lvs.ok


RING = """\
.subckt inv in out VDD VSS
XN out in VSS VSS sg13_lv_nmos w=0.8u l=0.13u ng=2 m=1
XP out in VDD VDD sg13_lv_pmos w=1.2u l=0.13u ng=2 m=1
.ends inv
.subckt ring_oscillator en out VDD VSS
XI1 en n2 VDD VSS inv
XI2 n2 n3 VDD VSS inv
XI3 n3 out VDD VSS inv
.ends ring_oscillator
"""


async def test_bag_inverter_abstract_in_ring(be: AnalaceKernelBackend, tmp_path: Path) -> None:
    """A BAG cell of another name (`invb`, GDS cell and subcircuit `invb`) is the abstract of the
    top's subcircuit `inv`: the GDS of the created design instances the BAG cell, not devices."""
    if not (BAG_HOME / "ws_ihp").is_dir():
        pytest.skip("BAG IHP plugin not installed")
    from aicdo.core.design import DesignStore
    from aicdo.core.stages import resolve_abstracts
    from aicdo.ir.abstract import AbstractBlock

    ctx = make_ctx(tmp_path, "bag")
    bag = BagBackend()
    nl = await bag.handle(
        "netlist.from_template",
        NetlistFromTemplateRequest(template="inv_analog", name="invb", pdk="ihp-sg13g2"),
        ctx,
    )
    assert nl.ok, nl.messages
    sp = tmp_path / "invb.sp"
    shutil.copy(next(a.path for a in nl.artifacts if a.path.endswith(".sp")), sp)
    made = await bag.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(sp), name="invb", out_dir=str(tmp_path / "bag"),
            options={"pdk": "ihp-sg13g2", "specs_file": "inv_analog"},
        ),
        ctx,
    )  # fmt: skip
    assert made.ok, made.messages
    store = DesignStore(tmp_path / "designs")
    src = store.create("invb", pdk="ihp-sg13g2", top="invb", netlist_text=sp.read_text())
    src.layout = ref_of(made)
    store.save(src)
    top = store.create("ring", pdk="ihp-sg13g2", top="ring_oscillator", netlist_text=RING)
    store.set_abstracts(top, [AbstractBlock(cell="inv", from_design="invb")])
    blocks = resolve_abstracts(store, top)
    assert [(b.cell, b.subckt_name) for b in blocks] == [("invb", "inv")]
    res = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(store.netlist_path(top)), name="ring", top="ring_oscillator",
            abstracts=blocks, options={"export_gds": True},
        ),
        make_ctx(tmp_path, "ring"),
    )  # fmt: skip
    assert res.ok, res.messages
    assert not any("no instance bound" in m for m in res.messages), res.messages
    gds = Path(next(a.path for a in res.artifacts if a.path.endswith(".gds")))
    assert b"InvCore" in gds.read_bytes()  # the BAG cell hierarchy is in the exported file


NAND2 = """\
.subckt nand2 a b y vdd vss
XM1 y a vdd vdd sg13_lv_pmos w=1u l=0.13u ng=1 m=1
XM2 y b vdd vdd sg13_lv_pmos w=1u l=0.13u ng=1 m=1
XM3 y a x vss sg13_lv_nmos w=1u l=0.13u ng=1 m=1
XM4 x b vss vss sg13_lv_nmos w=1u l=0.13u ng=1 m=1
.ends nand2
"""


async def test_ring_oscillator_aicl_place_then_native_route(
    be: AnalaceKernelBackend, tmp_path: Path
) -> None:
    """The ring oscillator (a `nand2` subcircuit and four BAG `inv` abstracts): placed by AICL,
    routed by native `maze` through `placement_from`: native expands the `nand2`, the BAG cells
    stay blocks, and every AICL placement entry lands on a native instance."""
    if not (BAG_HOME / "ws_ihp").is_dir():
        pytest.skip("BAG IHP plugin not installed")
    from aicdo.backends.klayout import KLayoutBackend
    from aicdo.backends.native import NativeBackend
    from aicdo.core.design import DesignStore
    from aicdo.core.stages import resolve_abstracts
    from aicdo.ir.abstract import AbstractBlock

    ctx = make_ctx(tmp_path, "bag")
    bag = BagBackend()
    nl = await bag.handle(
        "netlist.from_template",
        NetlistFromTemplateRequest(template="inv_analog", name="inv", pdk="ihp-sg13g2"),
        ctx,
    )
    assert nl.ok, nl.messages
    sp = tmp_path / "inv.sp"
    shutil.copy(next(a.path for a in nl.artifacts if a.path.endswith(".sp")), sp)
    made = await bag.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(sp), name="inv", out_dir=str(tmp_path / "bag"),
            options={"pdk": "ihp-sg13g2", "specs_file": "inv_analog"},
        ),
        ctx,
    )  # fmt: skip
    assert made.ok, made.messages
    store = DesignStore(tmp_path / "designs")
    src = store.create("inv", pdk="ihp-sg13g2", top="inv", netlist_text=sp.read_text())
    src.layout = ref_of(made)
    store.save(src)
    ring_sp = (
        Path(__file__).parents[2] / "src/aicdo/templates/netlists/ring_oscillator.sp"
    ).read_text()
    top = store.create(
        "ring", pdk="ihp-sg13g2", top="ring_oscillator", netlist_text=NAND2 + ring_sp
    )
    store.set_abstracts(top, [AbstractBlock(cell="inv", from_design="inv")])
    blocks = resolve_abstracts(store, top)
    npath = str(store.netlist_path(top))
    made = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=npath, name="ring", top="ring_oscillator", abstracts=blocks
        ),
        make_ctx(tmp_path, "ring"),
    )
    assert made.ok, made.messages
    placed = await be.handle(
        "layout.place",
        PlaceRequest(layout=ref_of(made), netlist_path=npath),
        make_ctx(tmp_path, "place"),
    )
    assert placed.ok, placed.messages
    plc = next(a for a in placed.artifacts if a.kind == ArtifactKind.PLACEMENT)
    foreign = Placement.model_validate_json(Path(plc.path).read_text())
    assert [p.name for p in foreign.placements] == ["XN1", "XI1", "XI2", "XI3", "XI4"]
    nb, kb = NativeBackend(), KLayoutBackend()
    routed = await nb.handle(
        "layout.route",
        RouteRequest(
            layout=ref_of(placed), netlist_path=npath, placement_path=plc.path,
            name="ring", top="ring_oscillator", abstracts=blocks, router="maze",
            options={"group_policy": "estimate"},
        ),
        make_ctx(tmp_path, "route"),
    )  # fmt: skip
    assert routed.ok, routed.messages
    assert any("XN1.XM1: position estimated inside group XN1" in m for m in routed.messages)
    rref = ref_of(routed)
    m = routed.model_dump()["metrics"]
    assert m["unrouted"] == 0 and m["shorts"] == 0, routed.messages
    gds = str(rref.path)
    run = Path(gds).parent
    drc = await kb.handle(
        "verify.drc",
        DrcRequest(
            layout_path=gds, cell="ring_oscillator", pdk="ihp-sg13g2", out_dir=str(tmp_path / "v")
        ),
        make_ctx(tmp_path, "d"),
    )
    lvs = await kb.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=gds, cell="ring_oscillator", pdk="ihp-sg13g2",
            netlist_path=str(run / "netlist_lvs.sp"), out_dir=str(tmp_path / "v"),
            options={"strict": True},
        ),
        make_ctx(tmp_path, "l"),
    )  # fmt: skip
    print(  # noqa: T201
        f"[ring aicl place -> native maze] DRC {drc.model_dump()['violations']}; "
        f"LVS {lvs.model_dump()['match']} {lvs.messages[:4]}; unrouted {m.get('unrouted')}"
    )
    assert drc.model_dump()["violations"] == 0, drc.messages
    assert lvs.model_dump()["match"] is True, lvs.messages


async def test_constraints_reach_the_engines_in_their_own_form(
    be: AnalaceKernelBackend, tmp_path: Path
) -> None:
    """The web form's constraint keys (`router.constraints.defaults.top_wire.min_width`,
    `...nets.out.top_wire.layer`, `placer.constraints.floorplan.width`) are accepted by the real
    worker and applied: ATLAS reports the net `out` as programmed (arm `manual`)."""
    ref = await ota5t(be, tmp_path)
    ctx = make_ctx(tmp_path, "cons")
    seen: dict[str, Any] = {}
    w = be._worker(ctx)
    real = w.call

    async def spy(op: str, args: dict[str, Any] | None = None, *rest: Any) -> Any:
        got = await real(op, args or {}, *rest)
        seen[op] = (args, got)
        return got

    w.call = spy  # type: ignore[method-assign,assignment]
    placed = await be.handle(
        "layout.place",
        PlaceRequest(
            layout=ref, netlist_path=str(NETLIST),
            options={"placer.quick": True, "placer.constraints.floorplan.width": 30.0},
        ),
        ctx,
    )  # fmt: skip
    assert placed.ok, placed.messages
    assert seen["place"][0]["constraints"] == {"floorplan": {"width": 30.0}}
    routed = await be.handle(
        "layout.route",
        RouteRequest(
            layout=ref_of(placed), netlist_path=str(NETLIST),
            options={
                "router.constraints.defaults.top_wire.min_width": 0.3,
                "router.constraints.nets.out.top_wire.layer": "metal2",
            },
        ),
        ctx,
    )  # fmt: skip
    assert routed.ok, routed.messages
    args, got = seen["route"]
    assert args["constraints"] == {
        "default_constraints": {"top_wire": {"min_width": 0.3}},
        "terminal_constraints": {"out": {"top_wire": {"layer": "metal2"}}},
    }
    assert got["stats"]["constraints"]["out"]["arm"] == "manual", got["stats"]["constraints"]
