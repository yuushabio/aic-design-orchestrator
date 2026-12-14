"""gLayout devices on SKY130A with real gLayout (`scripts/glayout/install.sh`) and KLayout.

The 5T OTA (`ota_5t` rendered for sky130A): gLayout draws one cell per distinct transistor, each
cell alone is DRC clean with the SKY130 KLayout deck, then the native engine places and routes the
library with its default reference algorithms (`rows` + `maze`), and the routed layout is DRC clean
and passes strict LVS. A second netlist covers small, wide, long and many-finger devices of both
polarities. The gLayout cells drawn whole (`generator.generate`) are checked for DRC too.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.glayout import DEFAULT_GLAYOUT_HOME, GLayoutBackend
from aicdo.backends.klayout.backend import KLayoutBackend
from aicdo.backends.native import NativeBackend
from aicdo.ir.cellspec import CellSpec
from aicdo.ir.devicelib import DeviceLibrary
from aicdo.ir.gdslib import add_placed_top
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    GenerateRequest,
    LayoutRefResult,
    LvsRequest,
    PlaceRequest,
    RouteRequest,
)
from aicdo.pdks import load_pdk, pdk_roots_of
from aicdo.templates.catalogue import render_template

PDKS = Path.home() / "Workspace/tools/PDKs"
ROOT = PDKS / "sky130A"
PY = Path(DEFAULT_GLAYOUT_HOME) / "venv" / "bin" / "python"
FIX = Path(__file__).parent.parent / "fixtures" / "glayout"
VARIED = FIX / "devices_varied.sp"

pytestmark = [
    pytest.mark.requires_glayout,
    pytest.mark.skipif(not PY.is_file(), reason="gLayout not installed (install.sh)"),
    pytest.mark.skipif(not (ROOT / "libs.tech/klayout/drc").is_dir(), reason="sky130A missing"),
]
needs_klayout = [
    pytest.mark.requires_klayout,
    pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout missing"),
]

#: the OTA's distinct cells and their instances
OTA_CELLS = {
    "glayout_nmos_w2500_l500_nf2": ["XM1", "XM2"],
    "glayout_pmos_w5000_l500_nf2": ["XM3", "XM4"],
    "glayout_nmos_w2500_l1000_nf2": ["XM5"],
}


def ctx(tmp: Path, name: str) -> BackendContext:
    """A context the way the engine builds it for a sky130A design."""
    return BackendContext(
        project_root=tmp, run_dir=tmp / "runs" / name, pdk="sky130A",
        pdk_root=load_pdk("sky130A", PDKS).pdk_root, pdk_roots=pdk_roots_of(PDKS),
    )  # fmt: skip


def ota_text() -> str:
    return render_template("ota_5t", "sky130A").text


async def make_library(
    text: str, top: str, tmp: Path, **options: object
) -> tuple[LayoutRefResult, DeviceLibrary, Path]:
    out = tmp / "lib"
    res = await GLayoutBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=text, name=top, top=top, out_dir=str(out),
            options={"mode": "devices", **options},
        ),
        ctx(tmp, "create"),
    )  # fmt: skip
    assert isinstance(res, LayoutRefResult) and res.ok and res.layout is not None, res.messages
    assert res.layout.device_lib == str(out / "device_lib.json")
    return res, DeviceLibrary.load(res.layout.device_lib), out


async def test_probe(tmp_path: Path) -> None:
    probe = await GLayoutBackend().probe(ctx(tmp_path, "probe"))
    assert probe.available, probe.reason
    assert probe.version and "sky130" in probe.details["pdks"] and "gf180" in probe.details["pdks"]
    assert probe.details["aicdo_pdks"] == ["sky130A"]
    assert probe.details["pdk_installed"] == {"sky130A": True}


async def test_library_of_the_ota(tmp_path: Path) -> None:
    _, lib, out = await make_library(ota_text(), "ota_5t", tmp_path)
    assert lib.producer == "glayout" and lib.pdk == "sky130A"
    assert {d.cell: sorted(d.instances) for d in lib.devices} == OTA_CELLS
    for d in lib.devices:
        assert d.pins == ["D", "G", "S", "B"]
    prob = lib.load_problem()
    for d in lib.devices:
        blk = prob.blocks[d.cell]
        assert blk.width > 0 and blk.height > 0 and {p.name for p in blk.pins} == set(d.pins)
        # source / drain on metal 2 (gLayout met3), gate and tie bars on metal 1
        layers = {p.name: {s.layer for s in p.shapes} for p in blk.pins}
        assert layers["D"] == layers["S"] == {"met2"} and layers["G"] == {"met1"}
    for f in ("devices.gds", "devices_pins.gds", "netlist_lvs.sp", "devices_preview.gds"):
        assert (out / f).is_file(), f


async def kdrc(tmp: Path, gds: Path, cell: str) -> object:
    return await KLayoutBackend().handle(
        "verify.drc", DrcRequest(layout_path=str(gds), cell=cell), ctx(tmp, "chk")
    )


@pytest.mark.slow
@pytest.mark.parametrize(
    ("netlist", "top"), [("ota", "ota_5t"), ("varied", "vari")], ids=["ota", "varied"]
)
@pytest.mark.parametrize("options", [{}, {"guard_ring": True}], ids=["default", "guard_ring"])
async def test_every_device_cell_alone_is_drc_clean(
    tmp_path: Path, netlist: str, top: str, options: dict[str, object]
) -> None:
    if shutil.which("klayout") is None:
        pytest.skip("klayout missing")
    text = ota_text() if netlist == "ota" else VARIED.read_text()
    _, lib, out = await make_library(text, top, tmp_path, **options)
    assert len(lib.devices) >= 3
    targets = [(out / "cells" / f"{d.cell}.gds", d.cell) for d in lib.devices]
    targets.append((out / "devices_preview.gds", f"{top}_devices"))  # the cells side by side
    for gds, cell in targets:
        drc = await kdrc(tmp_path, gds, cell)
        assert getattr(drc, "violations", None) == 0, (cell, getattr(drc, "messages", None))


@pytest.mark.slow
async def test_abutting_cells_are_drc_clean(tmp_path: Path) -> None:
    """Every pair of the library's cells abutting at their boxes, side by side and one above the
    other: the margins from gLayout's spacing rules keep the well, implant and metal spacings."""
    if shutil.which("klayout") is None:
        pytest.skip("klayout missing")
    _, lib, out = await make_library(VARIED.read_text(), "vari", tmp_path)
    prob = lib.load_problem()
    size = {d.cell: (prob.blocks[d.cell].width, prob.blocks[d.cell].height) for d in lib.devices}
    placements: list[tuple[str, int, int]] = []
    y, pitch = 0, 40_000  # pairs 40 um apart do not interact
    for a in size:
        for b in size:
            placements += [(a, 0, y), (b, size[a][0], y)]  # side by side
            placements += [(a, pitch, y), (b, pitch, y + size[a][1])]  # one above the other
            y += 2 * pitch
    n = add_placed_top(out / "devices.gds", out / "abut.gds", "abut_pairs", placements)
    assert n == len(placements)
    drc = await kdrc(tmp_path, out / "abut.gds", "abut_pairs")
    assert getattr(drc, "violations", None) == 0, getattr(drc, "messages", None)


@pytest.mark.slow
@pytest.mark.parametrize("options", [{}, {"guard_ring": True}], ids=["default", "guard_ring"])
async def test_native_places_and_routes_the_ota_drc_clean_and_lvs_matches(
    tmp_path: Path, options: dict[str, object]
) -> None:
    if shutil.which("klayout") is None:
        pytest.skip("klayout missing")
    res, lib, out = await make_library(ota_text(), "ota_5t", tmp_path, **options)
    nb = NativeBackend()
    assert res.layout is not None
    placed = await nb.handle("layout.place", PlaceRequest(layout=res.layout), ctx(tmp_path, "p"))
    assert isinstance(placed, LayoutRefResult) and placed.ok, placed.messages
    assert placed.layout is not None and placed.layout.run_dir
    copied = DeviceLibrary.load(Path(placed.layout.run_dir) / "device_lib.json")
    assert copied.producer == "glayout" and {d.cell for d in copied.devices} == set(OTA_CELLS)
    routed = await nb.handle(
        "layout.route",
        RouteRequest(layout=placed.layout, router="maze"),
        ctx(tmp_path, "r"),
    )
    assert isinstance(routed, LayoutRefResult) and routed.ok, routed.messages
    assert routed.metrics["unrouted"] == 0 and routed.metrics["shorts"] == 0
    assert routed.layout is not None and routed.layout.path and routed.layout.cell
    gds, cell = routed.layout.path, routed.layout.cell
    drc = await kdrc(tmp_path, Path(gds), cell)
    assert getattr(drc, "violations", None) == 0, getattr(drc, "messages", None)
    lvs = await KLayoutBackend().handle(
        "verify.lvs",
        LvsRequest(
            layout_path=gds, cell=cell, netlist_path=str(out / "netlist_lvs.sp"),
            out_dir=str(tmp_path / "lvs"),
        ),
        ctx(tmp_path, "lvs"),
    )  # fmt: skip
    assert lvs.ok and lvs.match is True, lvs.messages  # type: ignore[attr-defined]


async def test_dummy_gate_cells_are_drc_clean(tmp_path: Path) -> None:
    """With `dummy` gLayout adds tied-off dummy transistors: DRC stays clean, strict LVS sees
    them as extra devices (documented limit)."""
    if shutil.which("klayout") is None:
        pytest.skip("klayout missing")
    res, _, out = await make_library(ota_text(), "ota_5t", tmp_path, dummy=True)
    drc = await kdrc(tmp_path, out / "devices_preview.gds", "ota_5t_devices")
    assert getattr(drc, "violations", None) == 0
    assert any("note: active_tap mapped" in m for m in res.messages)


@pytest.mark.slow
@pytest.mark.parametrize(
    ("template", "params"),
    [
        ("nmos", {"width": 1.0, "length": 0.15, "fingers": 2}),
        ("pmos", {"width": 2.0, "length": 0.15, "fingers": 2}),
        ("current_mirror", {}),
        ("diff_pair", {"width": 2.0, "fingers": 2}),
    ],
)
async def test_gLayout_cells_drawn_whole_are_drc_clean(
    tmp_path: Path, template: str, params: dict[str, object]
) -> None:
    if shutil.which("klayout") is None:
        pytest.skip("klayout missing")
    res = await GLayoutBackend().handle(
        "generator.generate",
        GenerateRequest(
            spec=CellSpec(name=template, pdk="sky130A"), template=template, params=params,
            out_dir=str(tmp_path / "gen"),
        ),
        ctx(tmp_path, "gen"),
    )
    assert res.ok, res.messages
    drc = await kdrc(tmp_path, Path(res.artifacts[0].path), template)
    assert getattr(drc, "violations", None) == 0, getattr(drc, "messages", None)


async def test_a_pmos_in_a_deep_nwell_is_a_named_gLayout_error(tmp_path: Path) -> None:
    """gLayout 0.2.0's `pmos(dnwell=True)` raises KeyError('min_enclosure') on sky130: reported,
    naming the cell and its instances, not swallowed."""
    res = await GLayoutBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=ota_text(), name="ota_5t", top="ota_5t", out_dir=str(tmp_path / "lib"),
            options={"mode": "devices", "dnwell": True},
        ),
        ctx(tmp_path, "create"),
    )  # fmt: skip
    assert not res.ok
    msg = " ".join(res.messages)
    assert "glayout_pmos_w5000_l500_nf2" in msg and "XM3" in msg and "min_enclosure" in msg
