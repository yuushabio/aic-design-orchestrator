"""Real ALIGN runs on the FinFET14nm mock PDK (slow)."""

from __future__ import annotations

import struct
import time
from pathlib import Path

import pytest

from aicdo.backends.align import AlignBackend
from aicdo.backends.base import BackendContext
from aicdo.ir.artifact import ArtifactKind
from aicdo.ir.cellspec import CellSpec, Constraints, SymmetryPair
from aicdo.ir.netlist import Netlist
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    GenerateRequest,
    ImportGdsRequest,
    LayoutCheckRequest,
    ListTemplatesRequest,
    NetlistAnalyzeRequest,
    PlaceRequest,
    RouteRequest,
)

_ctx0 = BackendContext(project_root=Path("."), run_dir=Path("."))
HAVE_ALIGN = AlignBackend.binary(
    _ctx0
) is not None and "FinFET14nm_Mock_PDK" in AlignBackend.available_pdks(_ctx0)
FIX = Path(__file__).parent.parent / "fixtures" / "align"

pytestmark = [
    pytest.mark.requires_align,
    pytest.mark.slow,
    pytest.mark.skipif(not HAVE_ALIGN, reason="ALIGN not installed"),
]


@pytest.fixture
def ctx(tmp_path: Path) -> BackendContext:
    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", pdk="FinFET14nm")


def gds_cells(path: Path) -> list[str]:
    """Return STRNAME records of a GDSII stream (and check the HEADER record)."""
    data = path.read_bytes()
    assert data[2:4] == b"\x00\x02", "not a GDSII stream (no HEADER record)"
    names, pos = [], 0
    while pos + 4 <= len(data):
        size, rtype = struct.unpack(">HH", data[pos : pos + 4])
        if size < 4:
            break
        if rtype == 0x0606:
            names.append(data[pos + 4 : pos + size].rstrip(b"\x00").decode())
        pos += size
    return names


async def test_probe(ctx: BackendContext) -> None:
    res = await AlignBackend().probe(ctx)
    assert res.available and res.version


async def test_list_templates(ctx: BackendContext) -> None:
    res = await AlignBackend().handle("generator.list_templates", ListTemplatesRequest(), ctx)
    by = {t.name: t for t in res.templates}  # type: ignore[attr-defined]
    assert "five_transistor_ota" in by and "FinFET14nm_Mock_PDK" in by["five_transistor_ota"].pdks


async def test_generate_from_spec(ctx: BackendContext, tmp_path: Path) -> None:
    nl = Netlist.from_spice((FIX / "ota.sp").read_text())
    spec = CellSpec(
        name="five_transistor_ota",
        pdk="FinFET14nm_Mock_PDK",
        netlist=nl,
        constraints=Constraints(symmetry_pairs=[SymmetryPair(a="mp4", b="mp5")]),
    )
    t = time.monotonic()
    res = await AlignBackend().handle(
        "generator.generate", GenerateRequest(spec=spec, outputs=["gds", "lef"]), ctx
    )
    print(f"align five_transistor_ota: {time.monotonic() - t:.0f}s")
    assert res.ok, res.messages
    gds = next(Path(a.path) for a in res.artifacts if a.kind == ArtifactKind.GDS)
    assert gds.name == "FIVE_TRANSISTOR_OTA_0.gds"
    assert "FIVE_TRANSISTOR_OTA_0" in gds_cells(gds)
    assert any(a.kind == ArtifactKind.LEF for a in res.artifacts)


async def test_generate_template_telescopic(ctx: BackendContext) -> None:
    spec = CellSpec(
        name="telescopic_ota", pdk="FinFET14nm_Mock_PDK", netlist=Netlist(), top="telescopic_ota"
    )
    t = time.monotonic()
    res = await AlignBackend().handle(
        "generator.generate", GenerateRequest(spec=spec, template="telescopic_ota"), ctx
    )
    print(f"align telescopic_ota: {time.monotonic() - t:.0f}s")
    assert res.ok, res.messages
    gds = next(Path(a.path) for a in res.artifacts if a.kind == ArtifactKind.GDS)
    assert "TELESCOPIC_OTA_0" in gds_cells(gds)


async def test_staged_create_place_route(ctx: BackendContext) -> None:
    be = AlignBackend()
    text = (FIX / "ota.sp").read_text()
    t0 = time.monotonic()
    created = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=text, name="five_transistor_ota"),
        ctx,
    )
    t1 = time.monotonic()
    assert created.ok, created.messages
    ref = created.layout  # type: ignore[attr-defined]
    assert ref.kind == "align_run" and Path(ref.run_dir, "work").is_dir()

    placed = await be.handle("layout.place", PlaceRequest(layout=ref), ctx)
    t2 = time.monotonic()
    assert placed.ok, placed.messages
    assert placed.layout.run_dir == ref.run_dir  # type: ignore[attr-defined]
    assert placed.layout.preview_path and Path(placed.layout.preview_path).is_file()  # type: ignore[attr-defined]
    assert any("placement(s)" in m for m in placed.messages)
    assert Path(ref.run_dir, "work/3_pnr/__placer_dump__.json").is_file()

    routed = await be.handle("layout.route", RouteRequest(layout=ref), ctx)
    t3 = time.monotonic()
    assert routed.ok, routed.messages
    out = routed.layout  # type: ignore[attr-defined]
    assert out.kind == "gds" and Path(out.path).is_file()
    assert out.cell in gds_cells(Path(out.path))
    assert any(a.kind == ArtifactKind.LEF for a in routed.artifacts)
    print(
        f"align staged: create {t1 - t0:.0f}s, place {t2 - t1:.0f}s, route {t3 - t2:.0f}s, "
        f"total {t3 - t0:.0f}s"
    )


async def test_mock_flow_analyze_cell_place_route_check(tmp_path: Path) -> None:
    """IHP-named netlist through every ALIGN stage on the Bulk65nm mock PDK."""
    be = AlignBackend()
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", pdk="Bulk65nm")
    text = (FIX / "ota_ihp.sp").read_text()
    name = "five_transistor_ota_ihp"
    mock = "Bulk65nm_Mock_PDK: mock PDK, not manufacturable"

    found = await be.handle("netlist.analyze", NetlistAnalyzeRequest(netlist_text=text), ctx)
    assert found.ok, found.messages
    cons = found.constraints  # type: ignore[attr-defined]
    assert {(p.a, p.b) for p in cons.symmetry_pairs} == {("mn2", "mn3"), ("mp4", "mp5")}
    assert [(n.net_a, n.net_b) for n in cons.symmetric_nets] == [("VIN", "VIP")]
    assert mock in found.messages

    created = await be.handle(
        "layout.create_from_netlist", CreateFromNetlistRequest(netlist_text=text, name=name), ctx
    )
    assert created.ok, created.messages
    ref = created.layout  # type: ignore[attr-defined]
    prims = [a for a in created.artifacts if a.kind == ArtifactKind.GDS]
    assert prims and all(gds_cells(Path(a.path)) for a in prims)
    assert mock in created.messages

    placed = await be.handle("layout.place", PlaceRequest(layout=ref), ctx)
    assert placed.ok, placed.messages
    pref = placed.layout  # type: ignore[attr-defined]
    assert pref.run_dir == ref.run_dir and pref.preview_path
    assert f"{name.upper()}_0" in gds_cells(Path(pref.preview_path))
    assert placed.metrics["hpwl"] > 0  # type: ignore[attr-defined]

    routed = await be.handle("layout.route", RouteRequest(layout=pref), ctx)
    assert routed.ok, routed.messages
    out = routed.layout  # type: ignore[attr-defined]
    assert out.kind == "gds" and Path(out.path).is_file()
    rc = next(a for a in routed.artifacts if a.kind == ArtifactKind.SPICE)
    assert Path(rc.path).read_text().startswith("r0 ")  # RC netlist from -x
    assert {"errors", "shorts", "opens", "drc_errors"} <= set(routed.metrics)  # type: ignore[attr-defined]
    assert mock in routed.messages

    for layout in (pref, out):
        checked = await be.handle("layout.check", LayoutCheckRequest(layout=layout), ctx)
        assert checked.violations == routed.metrics["errors"]  # type: ignore[attr-defined]
        assert mock in checked.messages or layout is out


async def test_black_box_import(ctx: BackendContext) -> None:
    """ALIGN's fixed_height example: three imported GDS leaves via --blackbox_dir."""
    be = AlignBackend()
    ex = AlignBackend.align_home(ctx) / "examples" / "fixed_height"
    if not (ex / "gdsfiles" / "INV.gds").is_file():
        pytest.skip("ALIGN fixed_height example not found")
    for leaf in ("BUF", "INV", "NAND"):
        res = await be.handle(
            "layout.import_gds",
            ImportGdsRequest(gds_path=str(ex / "gdsfiles" / f"{leaf}.gds")),
            ctx,
        )
        assert res.ok, res.messages
    created = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=(ex / "fixed_height.sp").read_text(),
            name="fixed_height",
            options={"scale": 1e9},
        ),
        ctx,
    )
    assert created.ok, created.messages
    assert any("black boxes" in m for m in created.messages)
    ref = created.layout  # type: ignore[attr-defined]
    for leaf in ("BUF", "INV", "NAND"):
        assert Path(ref.run_dir, "work/2_primitives", f"{leaf}.lef").is_file()


async def test_ihp_quantize_requantizes_a_mirror_group(tmp_path: Path) -> None:
    """XM21 (7 fins) and XM9 (9 fins) form one SCM primitive; upstream ALIGN needs equal W."""
    text = (
        ".subckt mirror vss vin vout\n"
        "XM21 vin vin vss vss sg13_hv_nmos w=22.05u l=1.8u ng=5\n"
        "XM9 vout vin vss vss sg13_hv_nmos w=66.22u l=1.8u ng=14\n"
        ".ends\n"
    )
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", pdk="ihp-sg13g2")
    res = await AlignBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=text, name="mirror", options={"quantize": True}),
        ctx,
    )
    assert res.ok, res.messages
    expected = (
        "widths adjusted: SCM group re-quantised: XM9 w=2.34u nf=14 m=2 -> "
        "w=1.82u nf=12 m=3 (total 65.52u unchanged)"
    )
    assert expected in res.messages, res.messages
    sp = next(tmp_path.rglob("mirror.sp")).read_text()
    assert "XM9 vout vin vss vss sg13_hv_nmos w=1.82u l=1.8u nf=12 m=3" in sp, sp
