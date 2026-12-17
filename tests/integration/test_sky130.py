"""SkyWater sky130A on the open backends, against the real open_pdks install and real tools.

Measured on the 5T OTA (`tests/fixtures/sky130/ota5t.spice`): native rows / anneal + maze give
0 DRC violations with KLayout and Magic and an LVS match with KLayout and Magic/Netgen; ngspice
and Xyce agree on the DC gain and gain-bandwidth; AICL (live editor) and ALIGN give 0 violations.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import httpx
import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.klayout import KLayoutBackend
from aicdo.backends.magic import MagicBackend
from aicdo.backends.magical import MagicalBackend
from aicdo.backends.native import NativeBackend
from aicdo.backends.ngspice import NgspiceBackend
from aicdo.backends.xyce import XyceBackend  # imported here: it reads $HOME at import time
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.physical import Placement
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    LvsRequest,
    PlaceRequest,
    RouteRequest,
    SimRequest,
)

PDKS = Path.home() / "Workspace/tools/PDKs"
ROOT = PDKS / "sky130A"
FIX = Path(__file__).parent.parent / "fixtures" / "sky130"
OTA = FIX / "ota5t.spice"
_CTX0 = BackendContext(project_root=Path("."), run_dir=Path("."))
HAVE_MAGICAL = (
    MagicalBackend.wrapper(_CTX0).is_file() and MagicalBackend.venv_python(_CTX0).is_file()
)
MAGICAL_HOME = MagicalBackend.home(_CTX0)
NGSPICE = Path.home() / "Workspace" / "tools" / "ngspice" / "bin" / "ngspice"

needs_pdk = pytest.mark.skipif(
    not (ROOT / "libs.tech/klayout/drc").is_dir(), reason="sky130A missing"
)
needs_klayout = [
    pytest.mark.requires_klayout,
    pytest.mark.skipif(shutil.which("klayout") is None, reason="no klayout"),
]


def ctx(tmp: Path, name: str, settings: dict[str, object] | None = None) -> BackendContext:
    """A context the way the engine builds it for a sky130A design: one container `pdk_root`."""
    from aicdo.pdks import load_pdk, pdk_roots_of

    return BackendContext(
        project_root=tmp,
        run_dir=tmp / "runs" / name,
        pdk="sky130A",
        pdk_root=load_pdk("sky130A", PDKS).pdk_root,
        pdk_roots=pdk_roots_of(PDKS),
        settings=settings or {},
    )


# ---------------------------------------------------------------- native + KLayout / Magic


async def _native(
    tmp: Path, placer: str, netlist: Path = OTA, top: str = "ota5t"
) -> tuple[Path, Path, dict[str, object]]:
    nb = NativeBackend()
    made = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(netlist), name=top, top=top),
        ctx(tmp, "create"),
    )
    assert made.ok, made.messages
    ref = LayoutRef.model_validate(made.model_dump()["layout"])
    placed = await nb.handle("layout.place", PlaceRequest(layout=ref, placer=placer), ctx(tmp, "p"))
    assert placed.ok, placed.messages
    pd = placed.model_dump()
    routed = await nb.handle(
        "layout.route",
        RouteRequest(layout=LayoutRef.model_validate(pd["layout"]), router="maze"),
        ctx(tmp, "r"),
    )
    assert routed.ok, routed.messages
    rd = routed.model_dump()
    assert rd["metrics"]["unrouted"] == 0
    run = Path(str(ref.run_dir))
    return Path(rd["layout"]["path"]), run / "netlist_lvs.sp", rd["metrics"]


@needs_pdk
@pytest.mark.requires_klayout
@pytest.mark.slow
@pytest.mark.skipif(shutil.which("klayout") is None, reason="no klayout")
@pytest.mark.parametrize("placer", ["rows", "anneal"])
async def test_native_ota5_klayout_drc_and_lvs(tmp_path: Path, placer: str) -> None:
    gds, lvs_net, metrics = await _native(tmp_path, placer)
    kb = KLayoutBackend()
    drc = await kb.handle(
        "verify.drc",
        DrcRequest(layout_path=str(gds), cell="ota5t", out_dir=str(tmp_path / "drc")),
        ctx(tmp_path, "drc"),
    )
    assert drc.ok and drc.violations == 0, drc.messages  # type: ignore[attr-defined]
    assert drc.deck_variant == "default"  # type: ignore[attr-defined]
    lvs = await kb.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=str(gds),
            cell="ota5t",
            netlist_path=str(lvs_net),
            out_dir=str(tmp_path / "lvs"),
        ),
        ctx(tmp_path, "lvs"),
    )
    assert lvs.ok and lvs.match is True, lvs.messages  # type: ignore[attr-defined]
    print(
        f"native {placer}: wire {metrics['wirelength_um']} um, {metrics['vias']} vias, "
        "DRC 0, LVS match"
    )


OTA_TEMPLATE = """* ota_5t template as `design new -t ota_5t --pdk sky130A` writes it
.subckt ota_5t inp inn out vb VDD VSS
XM1 n1 inp tail VSS sky130_fd_pr__nfet_01v8 w=2.5 l=0.5 nf=2 mult=1
XM2 out inn tail VSS sky130_fd_pr__nfet_01v8 w=2.5 l=0.5 nf=2 mult=1
XM3 n1 n1 VDD VDD sky130_fd_pr__pfet_01v8 w=5 l=0.5 nf=2 mult=1
XM4 out n1 VDD VDD sky130_fd_pr__pfet_01v8 w=5 l=0.5 nf=2 mult=1
XM5 tail vb VSS VSS sky130_fd_pr__nfet_01v8 w=2.5 l=1 nf=2 mult=1
.ends ota_5t
"""


@needs_pdk
@pytest.mark.requires_klayout
@pytest.mark.slow
@pytest.mark.skipif(shutil.which("klayout") is None, reason="no klayout")
async def test_native_ota_template_rows_klayout_drc_and_lvs(tmp_path: Path) -> None:
    """Via pads on met3 were lengthened to the minimum area without a clearance check, which put
    the pads of two nets 110 nm apart (m3.2, 300 nm) on this sizing with the rows placer."""
    net = tmp_path / "ota_5t.sp"
    net.write_text(OTA_TEMPLATE)
    gds, lvs_net, _ = await _native(tmp_path, "rows", net, "ota_5t")
    kb = KLayoutBackend()
    drc = await kb.handle(
        "verify.drc",
        DrcRequest(layout_path=str(gds), cell="ota_5t", out_dir=str(tmp_path / "drc")),
        ctx(tmp_path, "drc"),
    )
    assert drc.ok and drc.violations == 0, (drc.categories, drc.messages)  # type: ignore[attr-defined]
    lvs = await kb.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=str(gds),
            cell="ota_5t",
            netlist_path=str(lvs_net),
            out_dir=str(tmp_path / "lvs"),
        ),
        ctx(tmp_path, "lvs"),
    )
    assert lvs.ok and lvs.match is True, lvs.messages  # type: ignore[attr-defined]


@needs_pdk
@pytest.mark.requires_magic
@pytest.mark.requires_netgen
@pytest.mark.requires_klayout
@pytest.mark.slow
async def test_native_ota5_magic_drc_and_netgen_lvs(tmp_path: Path) -> None:
    c0 = BackendContext(project_root=tmp_path, run_dir=tmp_path)
    if MagicBackend.magic_binary(c0) is None or MagicBackend.netgen_binary(c0) is None:
        pytest.skip("magic or netgen missing")
    gds, lvs_net, _ = await _native(tmp_path, "anneal")
    mb = MagicBackend()
    drc = await mb.handle(
        "verify.drc",
        DrcRequest(layout_path=str(gds), cell="ota5t", out_dir=str(tmp_path / "m")),
        ctx(tmp_path, "md"),
    )
    assert drc.ok and drc.violations == 0, drc.messages  # type: ignore[attr-defined]
    lvs = await mb.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=str(gds),
            cell="ota5t",
            netlist_path=str(lvs_net),
            out_dir=str(tmp_path / "m"),
        ),
        ctx(tmp_path, "ml"),
    )
    assert lvs.ok and lvs.match is True, lvs.messages  # type: ignore[attr-defined]


@needs_pdk
@pytest.mark.requires_klayout
@pytest.mark.skipif(shutil.which("klayout") is None, reason="no klayout")
async def test_klayout_drc_catches_a_sky130_violation(tmp_path: Path) -> None:
    """The sky130 deck skips every rule group unless the descriptor switches them on."""
    gds, _, _ = await _native(tmp_path, "rows")
    bad = tmp_path / "bad.py"
    bad.write_text(
        f"import pya\nly = pya.Layout()\nly.read({str(gds)!r})\ntop = ly.top_cell()\n"
        "top.shapes(ly.layer(68, 20)).insert(pya.Box(-5000, -5000, -4900, -4900))\n"
        f"ly.write({str(tmp_path / 'bad.gds')!r})\n"
    )
    import subprocess

    subprocess.run(["klayout", "-b", "-nc", "-zz", "-r", str(bad)], check=True, capture_output=True)
    drc = await KLayoutBackend().handle(
        "verify.drc",
        DrcRequest(
            layout_path=str(tmp_path / "bad.gds"), cell="ota5t", out_dir=str(tmp_path / "d")
        ),
        ctx(tmp_path, "d"),
    )
    assert drc.ok and drc.violations and "m1.1" in drc.categories, drc.messages  # type: ignore[attr-defined]


# ---------------------------------------------------------------- simulation


def _bench(tmp: Path) -> Path:
    bench = tmp / "bench.sp"
    bench.write_text(
        f"""* sky130 OTA bench: 20 uA through a diode-connected mirror, 1 pF load
.include {OTA}
.subckt bench inp inn out vdd vss
Xota inp inn out vb vdd vss ota5t
Ib vdd vb 20u
XMref vb vb vss vss sky130_fd_pr__nfet_01v8 w=4 l=1 nf=1 mult=1
Cl out vss 1p
.ends bench
"""
    )
    return bench


def _sim_request(bench: Path) -> SimRequest:
    return SimRequest.model_validate(
        {
            "netlist_path": str(bench),
            "top": "bench",
            "analyses": [
                {"type": "op"},
                {"type": "ac", "sweep": "dec", "points": 20, "fstart": 1, "fstop": "10g"},
            ],
            "sources": [
                {"name": "vdd", "node": "vdd", "dc": 1.8},
                {"name": "vss", "node": "vss", "dc": 0},
                {"name": "inp", "node": "inp", "dc": 1.0, "ac": 0.5},
                {"name": "inn", "node": "inn", "dc": 1.0, "ac": -0.5},
            ],
            "measures": [
                {"name": "dcgain", "analysis": "ac", "expr": "max vdb(out)"},
                {"name": "gbw", "analysis": "ac", "expr": "when vdb(out)=0 fall=1"},
            ],
            "save": ["out", "inp"],
        }
    )


@needs_pdk
@pytest.mark.requires_ngspice
@pytest.mark.skipif(shutil.which("ngspice") is None and not NGSPICE.is_file(), reason="no ngspice")
async def test_ngspice_ota5_sky130(tmp_path: Path) -> None:
    res = await NgspiceBackend().handle(
        "sim.run", _sim_request(_bench(tmp_path)), ctx(tmp_path, "ng")
    )
    assert res.ok, res.messages
    m = res.measures  # type: ignore[attr-defined]
    print("sky130 ota5 ngspice:", m)
    assert 30 < m["dcgain"] < 45 and 5e6 < m["gbw"] < 1e8
    op = next(t for t in res.vectors if t.analysis == "op" and t.name == "v(out)")  # type: ignore[attr-defined]
    assert 0.2 < op.y[0] < 1.6


@needs_pdk
@pytest.mark.requires_xyce
async def test_xyce_loads_the_sky130_models_and_agrees_with_ngspice(tmp_path: Path) -> None:
    """Xyce 7.10 reads sky130.lib.spice as it is (BSIM4 level 54): same gain and bandwidth."""
    be = XyceBackend()
    c = ctx(tmp_path, "xy")
    if be.binary(c) is None:
        pytest.skip("Xyce not installed")
    res = await be.handle("sim.run", _sim_request(_bench(tmp_path)), c)
    assert res.ok, res.messages
    m = res.measures  # type: ignore[attr-defined]
    print("sky130 ota5 Xyce:", m)
    assert 30 < m["dcgain"] < 45 and 5e6 < m["gbw"] < 1e8
    assert m["dcgain"] == pytest.approx(35.85, abs=0.5) and m["gbw"] == pytest.approx(
        22.8e6, rel=0.05
    )


# ---------------------------------------------------------------- AICL


URL = os.environ.get("AICDO_AICL_URL", "")
TOKEN = os.environ.get("AICDO_AICL_TOKEN", "")


def _aicl_up() -> bool:
    if not (URL and TOKEN):
        return False
    try:
        return httpx.get(f"{URL.rstrip('/')}/api/health", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


@needs_pdk
@pytest.mark.requires_aicl_copilot_studio
@pytest.mark.requires_klayout
@pytest.mark.skipif(not _aicl_up(), reason="AICL editor not configured or not reachable")
async def test_aicl_ota5_on_the_sky130a_process(tmp_path: Path) -> None:
    from aicdo.backends.aicl import AiclBackend
    from aicdo.ir.artifact import ArtifactKind
    from aicdo.ops.catalogue import ReleaseRequest

    c = ctx(tmp_path, "aicl-copilot-studio", {"url": URL, "token": TOKEN})
    b = AiclBackend()
    made = await b.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(OTA), name="s130it", top="ota5t"),
        c,
    )
    assert made.ok, made.messages
    ref = made.layout  # type: ignore[attr-defined]
    try:
        assert (await b.handle("layout.place", PlaceRequest(layout=ref), c)).ok
        routed = await b.handle(
            "layout.route", RouteRequest(layout=ref, options={"export_gds": True}), c
        )
        assert routed.ok, routed.messages
        gds = next(a.path for a in routed.artifacts if a.kind == ArtifactKind.GDS)
        drc = await b.handle(
            "verify.drc", DrcRequest(layout_path=ref.canvas, out_dir=str(tmp_path / "ad")), c
        )
        assert drc.ok and drc.violations in (0, None), drc.messages  # type: ignore[attr-defined]
        lvs = await b.handle("verify.lvs", LvsRequest(layout_path=ref.canvas, netlist_path="-"), c)
        assert lvs.ok and lvs.match is True, lvs.messages  # type: ignore[attr-defined]
        kdrc = await KLayoutBackend().handle(
            "verify.drc",
            DrcRequest(layout_path=gds, out_dir=str(tmp_path / "kd")),
            ctx(tmp_path, "kd"),
        )
        assert kdrc.ok and kdrc.violations == 0, kdrc.messages  # type: ignore[attr-defined]
    finally:
        await b.handle("layout.release", ReleaseRequest(layout=ref), c)


@needs_pdk
@pytest.mark.requires_aicl_copilot_studio
@pytest.mark.skipif(not _aicl_up(), reason="AICL editor not configured or not reachable")
async def test_aicl_sim_on_sky130a(tmp_path: Path) -> None:
    from aicdo.backends.aicl import AiclBackend

    req = SimRequest(
        netlist_path="-", out_dir=str(tmp_path / "sim"), options={"sample": "ota5", "on": "server"}
    )
    res = await AiclBackend().handle(
        "sim.run", req, ctx(tmp_path, "sim", {"url": URL, "token": TOKEN})
    )
    assert res.ok, res.messages
    m = res.measures  # type: ignore[attr-defined]
    assert 20 < m["gain_db"] < 70 and m["ugb_hz"] > 1e5


# ---------------------------------------------------------------- ALIGN


@needs_pdk
@pytest.mark.requires_align
@pytest.mark.requires_klayout
@pytest.mark.slow
@pytest.mark.parametrize(
    ("name", "top"), [("align_nmos", "align_nmos"), ("align_ota5t", "align_ota5t")]
)
async def test_align_sky130_drc_clean(tmp_path: Path, name: str, top: str) -> None:
    from aicdo.backends.align import AlignBackend
    from aicdo.ir.artifact import ArtifactKind
    from aicdo.ir.cellspec import CellSpec
    from aicdo.ir.netlist import Netlist
    from aicdo.ops.catalogue import GenerateRequest

    if AlignBackend.binary(BackendContext(project_root=tmp_path, run_dir=tmp_path)) is None:
        pytest.skip("ALIGN not installed")
    nl = Netlist.from_spice((FIX / f"{name}.sp").read_text())
    spec = CellSpec(name=top, pdk="sky130A", netlist=nl, top=top)
    res = await AlignBackend().handle(
        "generator.generate", GenerateRequest(spec=spec, outputs=["gds"]), ctx(tmp_path, "gen")
    )
    assert res.ok, res.messages
    gds = next(Path(a.path) for a in res.artifacts if a.kind == ArtifactKind.GDS)
    drc = await KLayoutBackend().handle(
        "verify.drc",
        DrcRequest(layout_path=str(gds), cell=gds.stem, out_dir=str(tmp_path / "d")),
        ctx(tmp_path, "d"),
    )
    assert drc.ok and drc.violations == 0, drc.messages  # type: ignore[attr-defined]


# ---------------------------------------------------------------- MAGICAL


@needs_pdk
@pytest.mark.requires_magical
@pytest.mark.slow
async def test_magical_ideaplace_on_sky130_exports_its_placement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Placement works on sky130A and feeds the handoff; Anaroute routes 0 of 5 nets (see docs)."""
    if not HAVE_MAGICAL:
        pytest.skip("MAGICAL not installed")
    monkeypatch.setenv("AICDO_MAGICAL_HOME", str(MAGICAL_HOME))  # the test HOME is a temp dir
    be = MagicalBackend()
    c = ctx(tmp_path, "mg")
    made = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(OTA), name="ota5t", top="ota5t", out_dir=str(tmp_path / "mg")
        ),
        c,
    )
    assert made.ok, made.messages
    placed = await be.handle("layout.place", PlaceRequest(layout=made.layout), c)  # type: ignore[attr-defined]
    assert placed.ok, placed.messages
    art = next(a for a in placed.artifacts if a.kind.value == "placement")
    pl = Placement.model_validate_json(Path(art.path).read_text())
    assert len(pl.placements) == 5 and pl.source is not None
    assert pl.source.backend == "magical" and pl.source.pdk == "sky130A"


# ---------------------------------------------------------------- IHP deck variants


@pytest.mark.requires_klayout
@pytest.mark.skipif(shutil.which("klayout") is None, reason="no klayout")
async def test_ihp_deck_variants_default_and_maximal(tmp_path: Path) -> None:
    ihp = PDKS / "IHP-Open-PDK" / "ihp-sg13g2"
    if not ihp.is_dir():
        pytest.skip("IHP PDK missing")
    from aicdo.pdks import load_pdk, pdk_roots_of

    c = BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        pdk="ihp-sg13g2",
        pdk_root=load_pdk("ihp-sg13g2", PDKS).pdk_root,
        pdk_roots=pdk_roots_of(PDKS),
    )
    assert c.pdk_root == str(ihp)  # one container `pdk_root` serves both PDKs
    kb = KLayoutBackend()
    # one Metal2 shape of 0.2 x 0.5 um = 0.1 um2: legal for the default deck, below the 0.144 um2
    # minimum area (M2.d) that only sg13g2_maximal.drc checks
    script = tmp_path / "mk.py"
    gds = tmp_path / "m2.gds"
    script.write_text(
        "import pya\nly = pya.Layout()\nly.dbu = 0.001\ntop = ly.create_cell('m2')\n"
        "top.shapes(ly.layer(10, 0)).insert(pya.Box(0, 0, 200, 500))\n"
        f"ly.write({str(gds)!r})\n"
    )
    import subprocess

    subprocess.run(
        ["klayout", "-b", "-nc", "-zz", "-r", str(script)], check=True, capture_output=True
    )
    counts = {}
    for variant in ("default", "maximal"):
        res = await kb.handle(
            "verify.drc",
            DrcRequest(
                layout_path=str(gds), cell="m2", out_dir=str(tmp_path / variant),
                options={"deck_variant": variant},
            ),
            c,
        )  # fmt: skip
        assert res.deck_variant == variant  # type: ignore[attr-defined]
        counts[variant] = res.categories  # type: ignore[attr-defined]
    assert "M2.d" not in counts["default"] and counts["maximal"].get("M2.d") == 1, counts
