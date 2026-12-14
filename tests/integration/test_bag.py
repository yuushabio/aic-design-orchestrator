"""Real BAG3 generation (sky130 inverter, installed by scripts/bag/install.sh)."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest

from aicdo.backends.bag import DEFAULT_BAG_HOME, BagBackend
from aicdo.backends.base import BackendContext
from aicdo.ir.cellspec import CellSpec
from aicdo.ir.netlist import parse_spice
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    GenerateRequest,
    LayoutRefResult,
    ListTemplatesRequest,
    ListTemplatesResult,
    NetlistFromTemplateRequest,
)

HOME = Path(DEFAULT_BAG_HOME)
SPEC = "data/bag3_digital/specs_gen/inv/gen.yaml"
SCH_SPEC = "data/bag3_digital/specs_gen/inv_sch/gen.yaml"

pytestmark = [
    pytest.mark.requires_bag,
    pytest.mark.skipif(not (HOME / "run_bag.sh").is_file(), reason="BAG not installed"),
]


@pytest.fixture
def ctx(tmp_path: Path) -> BackendContext:
    (tmp_path / "run").mkdir()
    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "run")


async def test_probe(ctx: BackendContext) -> None:
    assert (await BagBackend().probe(ctx)).available


async def test_list(ctx: BackendContext) -> None:
    res = await BagBackend().handle("generator.list_templates", ListTemplatesRequest(), ctx)
    assert isinstance(res, ListTemplatesResult)
    by = {t.name: t for t in res.templates}
    assert SPEC in by and not by[SPEC].schematic_only
    assert SCH_SPEC in by and by[SCH_SPEC].schematic_only


@pytest.mark.slow
async def test_generate_inv(ctx: BackendContext) -> None:
    t = time.monotonic()
    req = GenerateRequest(
        spec=CellSpec(name="aicdo_inv", pdk="sky130A"),
        outputs=["gds", "spice"], options={"specs_file": SPEC},
    )  # fmt: skip
    res = await BagBackend().handle("generator.generate", req, ctx)
    print(f"bag inverter generation: {time.monotonic() - t:.1f}s")
    assert res.ok, res.messages
    by = {a.kind.value: Path(a.path) for a in res.artifacts}
    assert by["gds"].stat().st_size > 0 and by["cdl"].stat().st_size > 0
    nl = parse_spice(by["cdl"].read_text())  # IR SPICE reader handles BAG CDL
    names = [n.name for n in nl.subckts]
    assert names[-1] == "aicdo_inv" and "nmos4_standard_w84_l30_seg2" in names, names


async def test_netlist_from_template(ctx: BackendContext) -> None:
    req = NetlistFromTemplateRequest(template=SPEC, name="aicdo_inv_net", format="cdl")
    res = await BagBackend().handle("netlist.from_template", req, ctx)
    assert res.ok, res.messages
    cdl = next(a for a in res.artifacts if a.kind.value == "cdl")
    nl = parse_spice(Path(cdl.path).read_text())
    assert any(n.name == "aicdo_inv_net" for n in nl.subckts)


async def test_netlist_from_schematic_only_template(ctx: BackendContext) -> None:
    req = NetlistFromTemplateRequest(template=SCH_SPEC, name="aicdo_inv_s", format="spice")
    res = await BagBackend().handle("netlist.from_template", req, ctx)
    assert res.ok, res.messages
    sp = next(a for a in res.artifacts if a.kind.value == "spice")
    assert any(n.name == "aicdo_inv_s" for n in parse_spice(Path(sp.path).read_text()).subckts)


@pytest.mark.slow
async def test_cell_from_template(ctx: BackendContext) -> None:
    req = CreateFromNetlistRequest(
        netlist_text=".subckt aicdo_inv_lay\n.ends", name="aicdo_inv_lay",
        options={"specs_file": SPEC},
    )  # fmt: skip
    res = await BagBackend().handle("layout.create_from_netlist", req, ctx)
    assert isinstance(res, LayoutRefResult) and res.ok, res.messages
    assert res.layout is not None and res.layout.kind == "gds"
    assert Path(str(res.layout.path)).stat().st_size > 0


# ------------------------------------------------------------ IHP SG13G2 (install_ihp.sh)

IHP_PDK = "ihp-sg13g2"
IHP_PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"
IHP_INV = "data/bag3_digital/specs_gen/inv/gen.yaml"
IHP_INV_TAP = "data/bag3_digital/specs_gen/inv_tap/gen.yaml"
IHP_INV_SCH = "data/bag3_digital/specs_gen/inv_sch/gen.yaml"
#: KLayout IHP DRC violations achieved (default `ihp-sg13g2.drc`, density off). The inverter
#: without taps only fails the latch-up rule LU.b (no substrate/well tap).
IHP_DRC_ACHIEVED = {"inv_tap": 0, "inv": 1}

needs_ihp = pytest.mark.skipif(
    not (HOME / "ws_ihp").is_dir(), reason="BAG IHP plugin not installed"
)
needs_klayout_ihp = pytest.mark.skipif(
    shutil.which("klayout") is None or not IHP_PDK_ROOT.is_dir(),
    reason="klayout or the IHP PDK is missing",
)


@needs_ihp
async def test_ihp_list(ctx: BackendContext) -> None:
    res = await BagBackend().handle(
        "generator.list_templates", ListTemplatesRequest(pdk=IHP_PDK), ctx
    )
    assert isinstance(res, ListTemplatesResult)
    by = {t.name: t for t in res.templates}
    assert IHP_INV in by and IHP_INV_TAP in by and by[IHP_INV_SCH].schematic_only
    assert all(t.pdks == [IHP_PDK] for t in res.templates)


@needs_ihp
async def test_ihp_netlist_from_template(ctx: BackendContext) -> None:
    req = NetlistFromTemplateRequest(
        template=IHP_INV, name="aicdo_inv_ihp", format="cdl", pdk=IHP_PDK
    )
    res = await BagBackend().handle("netlist.from_template", req, ctx)
    assert res.ok, res.messages
    cdl = next(a for a in res.artifacts if a.kind.value == "cdl")
    text = Path(cdl.path).read_text()
    assert "sg13_lv_nmos" in text and "sg13_lv_pmos" in text  # IHP device names, not s8 ones
    names = [n.name for n in parse_spice(text).subckts]
    assert names[-1] == "aicdo_inv_ihp" and "nmos4_standard_w80_l26_seg2" in names, names


@needs_ihp
async def test_ihp_netlist_from_schematic_only_template(ctx: BackendContext) -> None:
    req = NetlistFromTemplateRequest(template=IHP_INV_SCH, name="aicdo_inv_sch_ihp", pdk=IHP_PDK)
    res = await BagBackend().handle("netlist.from_template", req, ctx)
    assert res.ok, res.messages
    sp = next(a for a in res.artifacts if a.kind.value == "spice")
    text = Path(sp.path).read_text()
    assert "sg13_lv_pmos" in text and "pmos4_standard_w120_l26_seg2" in text


@needs_ihp
async def test_ihp_cell_from_template(ctx: BackendContext) -> None:
    req = CreateFromNetlistRequest(
        netlist_text=".subckt aicdo_inv_lay_ihp\n.ends", name="aicdo_inv_lay_ihp",
        options={"specs_file": IHP_INV, "pdk": IHP_PDK},
    )  # fmt: skip
    res = await BagBackend().handle("layout.create_from_netlist", req, ctx)
    assert isinstance(res, LayoutRefResult) and res.ok, res.messages
    assert res.layout is not None and Path(str(res.layout.path)).stat().st_size > 0


async def _generate_ihp(ctx: BackendContext, spec: str, cell: str) -> tuple[Path, Path]:
    req = GenerateRequest(
        spec=CellSpec(name=cell, pdk=IHP_PDK), outputs=["gds", "spice"],
        options={"specs_file": spec},
    )  # fmt: skip
    res = await BagBackend().handle("generator.generate", req, ctx)
    assert res.ok, res.messages
    by = {a.kind.value: Path(a.path) for a in res.artifacts}
    assert by["gds"].stat().st_size > 0
    return by["gds"], by["cdl"]


async def _klayout_checks(gds: Path, cdl: Path, cell: str, out: Path) -> tuple[int, bool | None]:
    from aicdo.backends.klayout.backend import KLayoutBackend
    from aicdo.ops.catalogue import DrcRequest, DrcResult, LvsRequest, LvsResult

    kctx = BackendContext(
        project_root=out, run_dir=out, pdk=IHP_PDK, pdk_root=str(IHP_PDK_ROOT),
        # BAG ties same-named supply labels by name (Virtuoso "VDD:"); the IHP LVS needs the
        # equivalent connect_implicit
        settings={"lvs_vars": {"implicit_nets": "VDD,VSS"}},
    )  # fmt: skip
    be = KLayoutBackend()
    drc = await be.handle("verify.drc", DrcRequest(layout_path=str(gds), cell=cell), kctx)
    assert isinstance(drc, DrcResult) and drc.violations is not None, drc.messages
    lvs = await be.handle(
        "verify.lvs", LvsRequest(layout_path=str(gds), netlist_path=str(cdl), cell=cell), kctx
    )
    assert isinstance(lvs, LvsResult)
    return drc.violations, lvs.match


@needs_ihp
@needs_klayout_ihp
@pytest.mark.requires_klayout
@pytest.mark.slow
async def test_ihp_inverter_with_taps_drc_lvs(ctx: BackendContext, tmp_path: Path) -> None:
    gds, cdl = await _generate_ihp(ctx, IHP_INV_TAP, "aicdo_inv_tap_ihp")
    drc, lvs = await _klayout_checks(gds, cdl, "aicdo_inv_tap_ihp", tmp_path / "chk")
    print(f"IHP inverter with taps: DRC {drc}, LVS match {lvs}")
    assert drc <= IHP_DRC_ACHIEVED["inv_tap"], f"{drc} DRC violations"
    assert lvs is True


@needs_ihp
@needs_klayout_ihp
@pytest.mark.requires_klayout
@pytest.mark.slow
async def test_ihp_inverter_drc(ctx: BackendContext, tmp_path: Path) -> None:
    gds, cdl = await _generate_ihp(ctx, IHP_INV, "aicdo_inv_ihp")
    drc, lvs = await _klayout_checks(gds, cdl, "aicdo_inv_ihp", tmp_path / "chk")
    print(f"IHP inverter without taps: DRC {drc}, LVS match {lvs}")
    assert drc <= IHP_DRC_ACHIEVED["inv"], f"{drc} DRC violations"
    # without taps the bulk terminals are floating in the layout, so no LVS verdict is asserted


# ------------------------------------------------------------ sky130A inverter, KLayout DRC

SKY130_PDK_ROOT = Path.home() / "Workspace/tools/PDKs/sky130A"
#: KLayout sky130 DRC violations of the BAG inverter (`sky130A_mr.drc`; BAG runs without MIM and
#: `guard_ring_col`, with an approximate layer map, see docs/pdks.md). Measured: clean.
SKY130_DRC_ACHIEVED = 0


@pytest.mark.requires_klayout
@pytest.mark.slow
@pytest.mark.skipif(
    shutil.which("klayout") is None or not SKY130_PDK_ROOT.is_dir(),
    reason="klayout or the sky130A PDK is missing",
)
async def test_sky130_inverter_klayout_drc(ctx: BackendContext, tmp_path: Path) -> None:
    from aicdo.backends.klayout import KLayoutBackend
    from aicdo.ops.catalogue import DrcRequest

    req = GenerateRequest(
        spec=CellSpec(name="aicdo_inv_drc", pdk="sky130A"),
        outputs=["gds", "spice"], options={"specs_file": SPEC},
    )  # fmt: skip
    res = await BagBackend().handle("generator.generate", req, ctx)
    assert res.ok, res.messages
    gds = Path(next(a.path for a in res.artifacts if a.kind.value == "gds"))
    kctx = BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "k", pdk="sky130A", pdk_root=str(SKY130_PDK_ROOT)
    )
    drc = await KLayoutBackend().handle(
        "verify.drc",
        DrcRequest(layout_path=str(gds), cell="aicdo_inv_drc", out_dir=str(tmp_path / "chk")),
        kctx,
    )
    n = drc.violations  # type: ignore[attr-defined]
    print(f"sky130 BAG inverter: DRC {n}: {drc.messages[:6]}")
    assert n is not None and n <= SKY130_DRC_ACHIEVED
