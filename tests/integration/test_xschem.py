"""Real-xschem tests; skipped when the binary or the IHP PDK is missing."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.xschem import XschemBackend, compare
from aicdo.ir.netlist import Netlist
from aicdo.ops.catalogue import (
    NetlistExportRequest,
    SchematicCreateRequest,
    SchematicExportRequest,
)

BINARY = (
    os.environ.get("AICDO_XSCHEM_BIN")
    or shutil.which("xschem")
    or str(Path.home() / "Workspace/tools/xschem/env/bin/xschem")
)
PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"
SAMPLE = Path.home() / "Workspace/tools/IHP_designs/analog-circuit-design/xschem/dc_lv_pmos.sch"
FIX = Path(__file__).parent.parent / "fixtures" / "xschem"

pytestmark = [
    pytest.mark.requires_xschem,
    pytest.mark.skipif(not Path(BINARY).is_file(), reason="xschem binary not found"),
    pytest.mark.skipif(
        not (PDK_ROOT / "libs.tech/xschem/xschemrc").is_file(), reason="IHP PDK not found"
    ),
]


def _ctx(tmp_path: Path) -> BackendContext:
    return BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        pdk="ihp-sg13g2",
        pdk_root=str(PDK_ROOT),
        settings={"binary": BINARY},
    )


async def test_probe(tmp_path: Path) -> None:
    res = await XschemBackend().probe(_ctx(tmp_path))
    assert res.available and res.version and res.version.startswith("3.")


async def test_netlist_sample(tmp_path: Path) -> None:
    if not SAMPLE.is_file():
        pytest.skip("sample schematic missing")
    t0 = time.monotonic()
    res = await XschemBackend().handle(
        "netlist.export", NetlistExportRequest(source_path=str(SAMPLE)), _ctx(tmp_path)
    )
    print(f"netlist sample: {time.monotonic() - t0:.2f}s")
    assert res.ok, res.messages
    assert Path(res.artifacts[0].path).stat().st_size > 0
    assert res.artifacts[0].metadata["device_count"] >= 1


async def test_create_roundtrip(tmp_path: Path) -> None:
    be = XschemBackend()
    ctx = _ctx(tmp_path)
    nl = Netlist.from_spice((FIX / "ota5t.spice").read_text())
    t0 = time.monotonic()
    created = await be.handle(
        "schematic.create", SchematicCreateRequest(name="ota5t", netlist=nl), ctx
    )
    assert created.ok, created.messages
    sch = created.artifacts[0].path
    res = await be.handle(
        "netlist.export", NetlistExportRequest(source_path=sch, lvs_mode=True), ctx
    )
    print(f"create+netlist roundtrip: {time.monotonic() - t0:.2f}s")
    assert res.ok, res.messages
    back = Netlist.from_spice(Path(res.artifacts[0].path).read_text())
    assert compare(nl, back, "ota5t") == []


async def test_export_svg(tmp_path: Path) -> None:
    be = XschemBackend()
    ctx = _ctx(tmp_path)
    nl = Netlist.from_spice((FIX / "ota5t.spice").read_text())
    created = await be.handle(
        "schematic.create", SchematicCreateRequest(name="ota5t", netlist=nl), ctx
    )
    t0 = time.monotonic()
    res = await be.handle(
        "schematic.export",
        SchematicExportRequest(schematic_path=created.artifacts[0].path, format="svg"),
        ctx,
    )
    print(f"svg export: {time.monotonic() - t0:.2f}s")
    assert res.ok, res.messages
    text = Path(res.artifacts[0].path).read_text()
    assert "<svg" in text[:2000] and text.count("<line") + text.count("<path") > 5


@pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="png export needs an X display")
async def test_export_png(tmp_path: Path) -> None:
    be = XschemBackend()
    ctx = _ctx(tmp_path)
    nl = Netlist.from_spice((FIX / "ota5t.spice").read_text())
    created = await be.handle(
        "schematic.create", SchematicCreateRequest(name="ota5t", netlist=nl), ctx
    )
    res = await be.handle(
        "schematic.export",
        SchematicExportRequest(schematic_path=created.artifacts[0].path, format="png"),
        ctx,
    )
    assert res.ok, res.messages
    assert Path(res.artifacts[0].path).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
