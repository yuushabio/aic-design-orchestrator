"""Real MAGICAL runs (mock 40nm PDK only)."""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.magical import MagicalBackend, staged
from aicdo.ir.artifact import ArtifactKind
from aicdo.ir.cellspec import CellSpec, Constraints, SymmetryPair
from aicdo.ir.netlist import Netlist
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    GenerateRequest,
    LayoutCheckRequest,
    LayoutRefResult,
    ListTemplatesRequest,
    ListTemplatesResult,
    NetlistAnalyzeRequest,
    NetlistAnalyzeResult,
    PlaceRequest,
    RouteRequest,
)

_ctx0 = BackendContext(project_root=Path("."), run_dir=Path("."))
_HOME = MagicalBackend.home(_ctx0)
HAVE = MagicalBackend.wrapper(_ctx0).is_file() and MagicalBackend.venv_python(_ctx0).is_file()

pytestmark = [
    pytest.mark.requires_magical,
    pytest.mark.slow,
    pytest.mark.skipif(not HAVE, reason="MAGICAL not installed"),
]

OTA5 = """.subckt ota5 inp inn out vbn vdd vss
M1 d1 inp tail vss nmos w=4u l=180n nf=4
M2 out inn tail vss nmos w=4u l=180n nf=4
M3 d1 d1 vdd vdd pmos w=8u l=180n nf=8
M4 out d1 vdd vdd pmos w=8u l=180n nf=8
M5 tail vbn vss vss nmos w=8u l=360n nf=8
.ends ota5
"""


@pytest.fixture
def ctx(tmp_path: Path) -> BackendContext:
    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "run")


async def test_probe(ctx: BackendContext) -> None:
    res = await MagicalBackend().probe(ctx)
    assert res.available and res.version


async def test_list_templates(ctx: BackendContext) -> None:
    res = await MagicalBackend().handle("generator.list_templates", ListTemplatesRequest(), ctx)
    assert isinstance(res, ListTemplatesResult)
    assert {"ota1", "comp", "adc1"} <= {t.name for t in res.templates}


async def test_template_ota1(ctx: BackendContext) -> None:
    t0 = time.monotonic()
    req = GenerateRequest(spec=CellSpec(name="ota1", pdk="mock"), template="ota1")
    res = await MagicalBackend().handle("generator.generate", req, ctx)
    print(f"ota1 template: {time.monotonic() - t0:.1f}s")
    assert res.ok, res.messages
    gds = [a for a in res.artifacts if a.kind == ArtifactKind.GDS]
    assert Path(gds[0].path).name == "Core_test_flow.route.gds"
    assert Path(gds[0].path).stat().st_size > 0
    assert Path(ctx.run_dir, "Core_test_flow.place.gds").is_file()
    assert not list((_HOME / "src/examples/ota1").glob("*.gds"))


async def test_custom_five_transistor_ota(ctx: BackendContext) -> None:
    spec = CellSpec(
        name="ota5",
        pdk="mock",
        netlist=Netlist.from_spice(OTA5),
        constraints=Constraints(
            symmetry_pairs=[SymmetryPair(a="M1", b="M2"), SymmetryPair(a="M3", b="M4")]
        ),
    )
    t0 = time.monotonic()
    res = await MagicalBackend().handle("generator.generate", GenerateRequest(spec=spec), ctx)
    print(f"custom ota5: {time.monotonic() - t0:.1f}s")
    assert res.ok, res.messages
    assert (Path(ctx.run_dir) / "ota5.route.gds").stat().st_size > 0


# ---------------------------------------------------------------- staged flow (driver.py)

PAIRS = [SymmetryPair(a="M1", b="M2"), SymmetryPair(a="M3", b="M4")]


def _gds_records(path: Path) -> list[bytes]:
    """GDS records without the library/structure time stamps (BGNLIB, BGNSTR)."""
    data = path.read_bytes()
    out: list[bytes] = []
    i = 0
    while i + 4 <= len(data):
        n = int.from_bytes(data[i : i + 2], "big")
        if n < 4:
            break
        if data[i + 2] not in (0x01, 0x05):  # BGNLIB / BGNSTR
            out.append(data[i : i + n])
        i += n
    return out


async def test_staged_flow_matches_oneshot(ctx: BackendContext, tmp_path: Path) -> None:
    """devices -> place -> replayed route on ota5 gives the one-shot flow's routing."""
    be = MagicalBackend()
    run = tmp_path / "staged"
    t0 = time.monotonic()
    res = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=OTA5,
            name="ota5",
            out_dir=str(run),
            constraints=Constraints(symmetry_pairs=PAIRS),
        ),
        ctx,
    )
    assert isinstance(res, LayoutRefResult) and res.ok, res.messages
    ref = res.layout
    assert ref is not None and ref.kind == "magical_run"
    assert len(list((run / "gds").glob("*.gds"))) >= 5
    t1 = time.monotonic()

    res = await be.handle("layout.place", PlaceRequest(layout=ref), ctx)
    assert isinstance(res, LayoutRefResult) and res.ok, res.messages
    placed = res.layout
    assert placed is not None and placed.preview_path
    assert Path(placed.preview_path).stat().st_size > 0
    assert placed.preview_path.endswith("ota5.place.gds")
    assert float(res.metrics["hpwl_um"]) > 0 and float(res.metrics["area_um2"]) > 0
    state = json.loads((run / "route_state.json").read_text())
    assert state["circuits"][0]["calls"][0][0] == "setCircuitName"
    t2 = time.monotonic()

    res = await be.handle("layout.route", RouteRequest(layout=placed), ctx)
    assert isinstance(res, LayoutRefResult) and res.ok, res.messages
    routed = res.layout
    assert routed is not None and routed.kind == "gds" and routed.path
    assert Path(routed.path).stat().st_size > 0
    staged_metrics = dict(res.metrics)
    t3 = time.monotonic()

    chk = await be.handle("layout.check", LayoutCheckRequest(layout=routed), ctx)
    assert chk.ok, chk.messages

    # the one-shot flow on the same inputs
    one = tmp_path / "oneshot"
    shutil.copytree(
        run, one, ignore=shutil.ignore_patterns("*.gds", "route_*", "driver_*", "*.log", "gds")
    )
    data, _ = await staged.run_driver(be, ctx, "oneshot", one)
    om = data["metrics"]
    print(
        f"ota5 staged: devices {t1 - t0:.1f}s place {t2 - t1:.1f}s route {t3 - t2:.1f}s; "
        f"wirelength staged {staged_metrics['wire_length_um']:.3f} um vs one-shot "
        f"{om['wire_length_um']:.3f} um; vias {staged_metrics['via_count']} vs {om['via_count']}"
    )
    assert staged_metrics["via_count"] == om["via_count"]
    assert float(staged_metrics["wire_length_um"]) == pytest.approx(om["wire_length_um"], rel=1e-9)
    assert _gds_records(Path(routed.path)) == _gds_records(Path(data["route_gds"]))


async def test_analyze_ota5(ctx: BackendContext) -> None:
    res = await MagicalBackend().handle(
        "netlist.analyze", NetlistAnalyzeRequest(netlist_text=OTA5, top="ota5", name="ota5"), ctx
    )
    assert isinstance(res, NetlistAnalyzeResult) and res.ok, res.messages
    assert res.constraints is not None
    pairs = {frozenset((p.a, p.b)) for p in res.constraints.symmetry_pairs}
    assert frozenset({"M1", "M2"}) in pairs
