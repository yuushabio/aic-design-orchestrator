"""Real KLayout runs. Skipped when klayout or the IHP PDK is missing."""

from __future__ import annotations

import dataclasses
import shutil
import time
from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.klayout import KLayoutBackend
from aicdo.ir.geometry import Box, Instance, Label, Layer, Transform
from aicdo.ops.catalogue import (
    AddShapesRequest,
    CreateCellRequest,
    DrcRequest,
    ExportLayoutRequest,
    ImportGdsRequest,
    ImportGdsResult,
    LvsRequest,
    PlaceInstanceRequest,
    ScreenshotRequest,
)

PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"
STD_GDS = PDK_ROOT / "libs.ref/sg13g2_stdcell/gds/sg13g2_stdcell.gds"
STD_CDL = PDK_ROOT / "libs.ref/sg13g2_stdcell/cdl/sg13g2_stdcell.cdl"

pytestmark = [
    pytest.mark.requires_klayout,
    pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed"),
]
needs_pdk = pytest.mark.skipif(not STD_GDS.is_file(), reason="IHP PDK not available")


@pytest.fixture
def ctx(tmp_path: Path) -> BackendContext:
    return BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        pdk="ihp-sg13g2",
        pdk_root=str(PDK_ROOT),
    )


async def _timed(label: str, coro):  # type: ignore[no-untyped-def]
    t = time.monotonic()
    res = await coro
    print(f"[timing] {label}: {time.monotonic() - t:.1f}s")  # noqa: T201
    return res


async def test_probe(ctx: BackendContext) -> None:
    r = await KLayoutBackend().probe(ctx)
    assert r.available and r.version


async def test_build_export_screenshot(ctx: BackendContext, tmp_path: Path) -> None:
    be = KLayoutBackend()
    gds = str(tmp_path / "t.gds")
    for req in (
        CreateCellRequest(layout_path=gds, cell="LEAF"),
        CreateCellRequest(layout_path=gds, cell="TOP"),
    ):
        assert (await be.handle("layout.create_cell", req, ctx)).ok
    layer = Layer(layer=8, datatype=0)
    res = await be.handle(
        "layout.add_shapes",
        AddShapesRequest(
            layout_path=gds,
            cell="LEAF",
            shapes=[
                Box(layer=layer, x1=0, y1=0, x2=1000, y2=500),
                Label(layer=layer, text="pin", x=10, y=10),
            ],
        ),
        ctx,
    )
    assert res.ok and res.model_dump()["added"] == 2
    res = await be.handle(
        "layout.place_instance",
        PlaceInstanceRequest(
            layout_path=gds,
            cell="TOP",
            instance=Instance(cell="LEAF", transform=Transform(dx=2000, rotation=90)),
        ),
        ctx,
    )
    assert res.ok, res.messages

    oas = str(tmp_path / "t.oas")
    res = await be.handle(
        "layout.export_oasis", ExportLayoutRequest(layout_path=gds, out_path=oas), ctx
    )
    assert res.ok and Path(oas).stat().st_size > 0

    res = await be.handle("layout.import_gds", ImportGdsRequest(gds_path=oas), ctx)
    assert isinstance(res, ImportGdsResult)
    assert res.ok and res.top_cell == "TOP" and set(res.cells) == {"TOP", "LEAF"}

    png = str(tmp_path / "t.png")
    res = await _timed(
        "screenshot",
        be.handle("layout.screenshot", ScreenshotRequest(layout_path=oas, out_path=png), ctx),
    )
    assert res.ok, res.messages
    assert Path(png).read_bytes()[:4] == b"\x89PNG"

    res = await be.handle(
        "layout.place_instance",
        PlaceInstanceRequest(layout_path=gds, cell="TOP", instance=Instance(cell="MISSING")),
        ctx,
    )
    assert not res.ok


@needs_pdk
async def test_drc_stdcell(ctx: BackendContext) -> None:
    res = await _timed(
        "drc inv_1",
        KLayoutBackend().handle(
            "verify.drc", DrcRequest(layout_path=str(STD_GDS), cell="sg13g2_inv_1"), ctx
        ),
    )
    assert res.artifacts[0].kind == "drc_report" and Path(res.artifacts[0].path).is_file()
    assert res.violations is not None, res.messages
    assert res.ok and res.violations == 0  # stdcells are DRC-clean


@needs_pdk
@pytest.mark.slow
async def test_lvs_stdcell(ctx: BackendContext) -> None:
    res = await _timed(
        "lvs inv_1",
        KLayoutBackend().handle(
            "verify.lvs",
            LvsRequest(layout_path=str(STD_GDS), netlist_path=str(STD_CDL), cell="sg13g2_inv_1"),
            ctx,
        ),
    )
    assert res.ok and res.match is True, res.messages


async def test_view_dump_real_gds(tmp_path: Path) -> None:
    """The viewer dump of a small hierarchical GDS: flattened shapes, labels, decimation."""
    import json
    import subprocess

    from aicdo.backends.registry import BackendRegistry
    from aicdo.core.layoutview import dump_view
    from tests.conftest import make_engine

    mk = tmp_path / "mk.py"
    gds = tmp_path / "t.gds"
    mk.write_text(
        "import pya\n"
        "ly = pya.Layout(); ly.dbu = 0.001\n"
        "top = ly.create_cell('TOP'); sub = ly.create_cell('SUB')\n"
        "m1 = ly.layer(8, 0)\n"
        "sub.shapes(m1).insert(pya.Box(0, 0, 1000, 200))\n"
        "sub.shapes(m1).insert(pya.Polygon([pya.Point(0, 0), pya.Point(0, 900),"
        " pya.Point(500, 900), pya.Point(500, 300), pya.Point(900, 300), pya.Point(900, 0)]))\n"
        "sub.shapes(m1).insert(pya.Text('VDD', 10, 20))\n"
        "for i in range(3):\n"
        "    top.insert(pya.CellInstArray(sub.cell_index(), pya.Trans(i * 2000, 0)))\n"
        f"ly.write({str(gds)!r})\n"
    )
    subprocess.run(["klayout", "-b", "-nc", "-zz", "-r", str(mk)], check=True)
    eng = make_engine(tmp_path / "p", BackendRegistry(discover=False))
    view = json.loads(await dump_view(eng, str(gds)))
    assert view["cell"] == "TOP" and view["dbu"] == 0.001
    assert view["bbox"] == [0, 0, 5000, 900]
    (layer,) = view["layers"]
    assert layer["key"] == "8/0" and layer["count"] == 6 and not view["truncated"]
    assert layer["boxes"][:4] == [0, 0, 1000, 200] and len(layer["polys"]) == 3
    assert [lb["x"] for lb in view["labels"]] == [10, 2010, 4010]
    assert {c["name"]: c["children"] for c in view["cells"]} == {"SUB": [], "TOP": ["SUB"]}
    small = json.loads(await dump_view(eng, str(gds), max_shapes=2))
    assert small["truncated"] and small["shown_shapes"] == 2 and small["total_shapes"] == 6
    assert small["layers"][0]["polys"]  # the larger polygons survive decimation


@needs_pdk
@pytest.mark.slow
async def test_lvs_renamed_top(ctx: BackendContext, tmp_path: Path) -> None:
    """A layout whose top cell is not the netlist subcircuit is compared against that subcircuit."""
    import subprocess

    gds, cdl = tmp_path / "ren.gds", tmp_path / "inv.cdl"
    mk = tmp_path / "mk.py"
    mk.write_text(
        "import pya\n"
        f"ly = pya.Layout(); ly.read({str(STD_GDS)!r})\n"
        "ly.cell('sg13g2_inv_1').name = 'canvas_inv'\n"
        f"ly.write({str(gds)!r})\n"
    )
    subprocess.run(["klayout", "-b", "-nc", "-zz", "-r", str(mk)], check=True)
    cdl.write_text(STD_CDL.read_text())
    res = await KLayoutBackend().handle(
        "verify.lvs",
        LvsRequest(
            layout_path=str(gds),
            netlist_path=str(cdl),
            cell="canvas_inv",
            top="sg13g2_inv_1",
        ),
        ctx,
    )
    assert res.ok and getattr(res, "match", None) is True, res.messages
    assert "LVS: layout top canvas_inv compared as schematic top sg13g2_inv_1" in res.messages


CAP_TESTCASE = Path(f"{PDK_ROOT}/libs.tech/klayout/tech/lvs/testing/testcases/unit/cap_devices")


@pytest.mark.skipif(not CAP_TESTCASE.is_dir(), reason="IHP LVS testcases not available")
async def test_lvs_mim_cap_x_call_is_written_as_c_card(ctx: BackendContext, tmp_path: Path) -> None:
    """A MIM capacitor in the standard xschem form (`XC1 a b cap_cmim ...`) is an unknown
    subcircuit to KLayout's reader; the PDK's `lvs_card` writes it as the `C` card it extracts."""
    import re

    # the PDK's testcase has no top-level ports (its regression runs with the same switch)
    ctx = dataclasses.replace(ctx, settings={"lvs_vars": {"ignore_top_ports_mismatch": "true"}})
    cdl = (CAP_TESTCASE / "netlist/cap_cmim.cdl").read_text()
    lines: list[str] = []
    for ln in cdl.splitlines():
        ln = re.sub(r"\S+\s+\$\[(\w+)\]", r"\1", ln)  # `74.620f $[cap_cmim]` -> `cap_cmim`
        lines.append("X" + ln if ln[:1] in ("C", "c") else ln)  # the standard form: an X call
    net = tmp_path / "cap_cmim.sp"
    net.write_text("\n".join(lines) + "\n")
    res = await KLayoutBackend().handle(
        "verify.lvs",
        LvsRequest(
            layout_path=str(CAP_TESTCASE / "layout/cap_cmim.gds"),
            netlist_path=str(net),
            cell="cap_cmim",
        ),
        ctx,
    )
    assert res.ok and getattr(res, "match", None) is True, res.messages
    assert any("written as" in m and "C" in m for m in res.messages), res.messages
