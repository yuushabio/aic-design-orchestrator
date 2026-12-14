"""Real Magic/Netgen runs against the IHP sg13g2 stdcell library."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.magic import MagicBackend
from aicdo.ir.artifact import ArtifactKind
from aicdo.ops.catalogue import DrcRequest, ExportLayoutRequest, ImportGdsRequest, LvsRequest

PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"
STD = PDK_ROOT / "libs.ref/sg13g2_stdcell"
GDS = STD / "gds/sg13g2_stdcell.gds"
SPICE = STD / "spice/sg13g2_stdcell.spice"
CELL = "sg13g2_inv_1"

_ctx0 = BackendContext(project_root=Path("."), run_dir=Path("."))
HAVE_MAGIC = MagicBackend.magic_binary(_ctx0) is not None
HAVE_NETGEN = MagicBackend.netgen_binary(_ctx0) is not None
HAVE_PDK = GDS.is_file() and (PDK_ROOT / "libs.tech/magic/ihp-sg13g2.magicrc").is_file()

pytestmark = [
    pytest.mark.skipif(not (HAVE_MAGIC and HAVE_PDK), reason="magic or IHP PDK missing"),
]


@pytest.fixture
def ctx(tmp_path: Path) -> BackendContext:
    return BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run", pdk="ihp-sg13g2", pdk_root=str(PDK_ROOT)
    )


@pytest.mark.requires_magic
async def test_probe(ctx: BackendContext) -> None:
    res = await MagicBackend().probe(ctx)
    assert res.available and res.version and res.version.startswith("8.3")


@pytest.mark.requires_magic
async def test_import_export_drc(ctx: BackendContext, tmp_path: Path) -> None:
    be = MagicBackend()
    imp = await be.handle(
        "layout.import_gds", ImportGdsRequest(gds_path=str(GDS), top_cell=CELL), ctx
    )
    assert imp.ok, imp.messages
    assert CELL in imp.cells and imp.top_cell == CELL  # type: ignore[attr-defined]

    out = tmp_path / "inv.gds"
    t = time.monotonic()
    exp = await be.handle(
        "layout.export_gds",
        ExportLayoutRequest(layout_path=str(GDS), cell=CELL, out_path=str(out)),
        ctx,
    )
    assert exp.ok and out.stat().st_size > 0, exp.messages

    drc = await be.handle("verify.drc", DrcRequest(layout_path=str(out)), ctx)
    print(f"export+drc {time.monotonic() - t:.2f}s")
    assert drc.ok, drc.messages
    assert drc.violations == 0  # type: ignore[attr-defined]
    assert any(a.kind is ArtifactKind.DRC_REPORT for a in drc.artifacts)


@pytest.mark.requires_magic
async def test_drc_finds_violations(ctx: BackendContext, tmp_path: Path) -> None:
    """A hand-made .mag with sub-minimum metal1 must be flagged."""
    (tmp_path / "bad.mag").write_text(
        "magic\ntech ihp-sg13g2\ntimestamp 1\n<< metal1 >>\n"
        "rect 0 0 10 10\nrect 20 0 30 10\n<< end >>\n"
    )
    res = await MagicBackend().handle(
        "verify.drc", DrcRequest(layout_path=str(tmp_path / "bad.mag")), ctx
    )
    assert res.ok, res.messages
    assert (res.violations or 0) > 0  # type: ignore[attr-defined]
    rpt = next(a for a in res.artifacts if a.kind is ArtifactKind.DRC_REPORT)
    assert rpt.metadata["categories"]


@pytest.mark.requires_magic
@pytest.mark.requires_netgen
@pytest.mark.skipif(not (HAVE_NETGEN and SPICE.is_file()), reason="netgen or stdcell spice missing")
async def test_lvs_stdcell(ctx: BackendContext) -> None:
    be = MagicBackend()
    t = time.monotonic()
    res = await be.handle(
        "verify.lvs",
        LvsRequest(layout_path=str(GDS), netlist_path=str(SPICE), cell=CELL),
        ctx,
    )
    print(f"lvs {time.monotonic() - t:.2f}s")
    assert res.ok, res.messages
    assert res.match is True, res.messages  # type: ignore[attr-defined]
    assert {ArtifactKind.SPICE, ArtifactKind.LVS_REPORT} <= {a.kind for a in res.artifacts}

    other = await be.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=str(GDS), netlist_path=str(SPICE), cell=CELL, out_dir=str(ctx.run_dir / "x")
        ),
        ctx,
    )
    assert other.ok
