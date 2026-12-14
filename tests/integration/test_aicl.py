"""Real AICL editor: needs AICDO_AICL_URL, AICDO_AICL_TOKEN and a healthy /api/health."""

from __future__ import annotations

import asyncio
import os
import shutil
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from aicdo.backends.aicl import AiclBackend, parsers
from aicdo.backends.aicl.client import AiclError
from aicdo.backends.base import BackendContext
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.artifact import ArtifactKind
from aicdo.ir.cellspec import CellSpec
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    GenerateRequest,
    ImportGdsRequest,
    ImportGdsResult,
    LayoutRefResult,
    ListTemplatesRequest,
    LvsRequest,
    PlaceRequest,
    ReleaseRequest,
    RouteRequest,
    SimRequest,
)

URL = os.environ.get("AICDO_AICL_URL", "")
TOKEN = os.environ.get("AICDO_AICL_TOKEN", "")


def _healthy() -> bool:
    if not (URL and TOKEN):
        return False
    try:
        return httpx.get(f"{URL.rstrip('/')}/api/health", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


pytestmark = [
    pytest.mark.requires_aicl_copilot_studio,
    pytest.mark.skipif(not _healthy(), reason="AICL editor not configured or not reachable"),
]


@pytest.fixture
def ctx(tmp_path: Path) -> BackendContext:
    roots: dict[str, str] = {}
    root = None
    if PDKS.is_dir():  # the PDK roots let the backend check abstract pins (pin_join)
        from aicdo.pdks import load_pdk, pdk_roots_of

        roots = pdk_roots_of(PDKS)
        root = load_pdk("ihp-sg13g2", PDKS).pdk_root
    return BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        pdk="ihp-sg13g2",
        pdk_root=root,
        pdk_roots=roots,
        settings={"url": URL, "token": TOKEN},
    )


@pytest.fixture(autouse=True)
async def _free_canvases(ctx: BackendContext) -> None:
    """An account opens at most a few canvases and a generate leaves its own open: close them."""
    import re

    async with AiclBackend.client(ctx) as c:
        listing = (await c.run("ls canvases"))[0]
        for line in listing.text.splitlines()[1:]:
            if name := re.split(r"\s{2,}", line.strip())[0]:
                await c.run(f"close '{name}'")


async def test_probe(ctx: BackendContext) -> None:
    res = await AiclBackend().probe(ctx)
    assert res.available and res.details["token_ok"] is True


async def test_list_templates(ctx: BackendContext) -> None:
    res = await AiclBackend().handle("generator.list_templates", ListTemplatesRequest(), ctx)
    assert "ota5" in [t.name for t in res.templates]  # type: ignore[attr-defined]


async def test_ota5_end_to_end(ctx: BackendContext) -> None:
    req = GenerateRequest(
        spec=CellSpec(name="ota5", pdk="ihp-sg13g2"),
        template="ota5",
        options={"drc": True, "lvs": True},
    )
    res = await AiclBackend().handle("generator.generate", req, ctx)
    assert res.ok, res.messages
    gds = next(a for a in res.artifacts if a.kind == ArtifactKind.GDS)
    assert Path(gds.path).stat().st_size > 1000
    assert gds.metadata["lvs_match"] is True


_NETLIST = """**.subckt ota-5t iref vdd vss vinp vinn vout
XM5 tail iref vss vss sg13_lv_nmos w=0.5u l=5u ng=1 m=1 mm_ok=1
XM4 vout gate_p vdd vdd sg13_lv_pmos w=1.5u l=5u ng=1 m=1 mm_ok=1
XM1 gate_p vinp tail vss sg13_lv_nmos w=2u l=5u ng=1 m=1 mm_ok=1
XM2 vout vinn tail vss sg13_lv_nmos w=2u l=5u ng=1 m=1 mm_ok=1
XM3 gate_p gate_p vdd vdd sg13_lv_pmos w=1.5u l=5u ng=1 m=1 mm_ok=1
XM6 iref iref vss vss sg13_lv_nmos w=1u l=5u ng=2 m=1 mm_ok=1
**.ends
.end
"""


async def test_custom_netlist_end_to_end(ctx: BackendContext, tmp_path: Path) -> None:
    """A local netlist travels in the request's ``files``; the library is not involved."""
    nl = tmp_path / "aicdo_custom.spice"
    nl.write_text(_NETLIST)
    req = GenerateRequest(
        spec=CellSpec(name="aicdo_custom", pdk="ihp-sg13g2", netlist_path=str(nl)),
        options={"lvs": True},
    )
    res = await AiclBackend().handle("generator.generate", req, ctx)
    assert res.ok, res.messages
    gds = next(a for a in res.artifacts if a.kind == ArtifactKind.GDS)
    assert gds.metadata["lvs_match"] is True


async def test_stage_flow_create_place_route_export_release(ctx: BackendContext) -> None:
    """create_from_netlist -> place -> route (+ GDS export) -> release on a live editor."""
    b = AiclBackend()
    req = CreateFromNetlistRequest(netlist_text=_NETLIST, name="stagetest")
    created = await b.handle("layout.create_from_netlist", req, ctx)
    assert isinstance(created, LayoutRefResult) and created.ok, created.messages
    ref = created.layout
    assert ref == LayoutRef(kind="session", backend="aicl-copilot-studio", canvas="aicdo_stagetest")  # noqa: E501
    assert ref is not None
    try:
        # Creating again replaces the canvas of that name instead of adding a second one.
        again = await b.handle("layout.create_from_netlist", req, ctx)
        assert again.ok, again.messages
        async with AiclBackend.client(ctx) as c:
            listing = (await c.run("ls canvases"))[0].text
        assert listing.count("aicdo_stagetest") == 1

        placed = await b.handle("layout.place", PlaceRequest(layout=ref), ctx)
        assert isinstance(placed, LayoutRefResult) and placed.ok, placed.messages
        assert placed.layout == ref

        route = RouteRequest(layout=ref, options={"export_gds": True})
        routed = await b.handle("layout.route", route, ctx)
        assert isinstance(routed, LayoutRefResult) and routed.ok, routed.messages
        gds = next(a for a in routed.artifacts if a.kind == ArtifactKind.GDS)
        assert Path(gds.path).stat().st_size > 1000
    finally:
        released = await b.handle("layout.release", ReleaseRequest(layout=ref), ctx)
        assert released.ok, released.messages
    async with AiclBackend.client(ctx) as c:
        assert "aicdo_stagetest" not in (await c.run("ls canvases"))[0].text


# ---- structured results, sim, algorithms


@pytest.fixture
async def ota5_canvas(ctx: BackendContext) -> str:
    """A routed ota5 sample on its own canvas (closed again by the autouse fixture)."""
    b = AiclBackend()
    created = await b.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text="", name="ota5", options={"template": "ota5"}),
        ctx,
    )
    assert created.ok, created.messages
    routed = await b.handle(
        "layout.route",
        RouteRequest(layout=LayoutRef(kind="session", backend="aicl-copilot-studio", canvas="aicdo_ota5")),  # noqa: E501
        ctx,
    )
    assert routed.ok, routed.messages
    return "aicdo_ota5"


async def test_structured_drc_lvs_and_markers(
    ctx: BackendContext, ota5_canvas: str, tmp_path: Path
) -> None:
    from aicdo.backends.aicl import markers
    from aicdo.core.layoutview import load_markers
    from aicdo.ops.catalogue import DrcRequest, LvsRequest

    out = tmp_path / "drc"
    drc = await AiclBackend().handle(
        "verify.drc", DrcRequest(layout_path=ota5_canvas, out_dir=str(out)), ctx
    )
    assert drc.ok, drc.messages
    # The sample is routed without placing: a genuinely dirty layout with markers.
    n = drc.violations  # type: ignore[attr-defined]
    assert n > 0 and "klayout" in drc.messages[0]
    rpt = next(a for a in drc.artifacts if a.kind == ArtifactKind.DRC_REPORT)
    assert rpt.metadata["on"] in ("server", "runner") and rpt.metadata["runtime_s"] > 0
    assert sum(rpt.metadata["categories"].values()) == n
    assert (out / markers.MARKERS_FILE).is_file()
    ms = load_markers("j", out)
    print(f"\nmarkers: {n} violations, {len(ms.categories)} rules, truncated={ms.truncated}")
    assert sum(c.count for c in ms.categories) == n and ms.categories[0].items
    assert all(len(it.bbox) == 4 for c in ms.categories for it in c.items)
    lvs = await AiclBackend().handle(
        "verify.lvs", LvsRequest(layout_path=ota5_canvas, netlist_path="-"), ctx
    )
    # unplaced + routed: LVS reports a mismatch with a readable summary
    assert lvs.ok and not lvs.match, lvs.messages  # type: ignore[attr-defined]
    assert len(lvs.messages) > 1 and "{" not in lvs.messages[1]
    lrpt = next(a for a in lvs.artifacts if a.kind == ArtifactKind.LVS_REPORT)
    assert lrpt.metadata["on"] in ("server", "runner") and lrpt.metadata["verdict"]


async def test_sim_pre_layout_ota5(ctx: BackendContext, tmp_path: Path) -> None:
    req = SimRequest(
        netlist_path="-", out_dir=str(tmp_path / "sim"), options={"sample": "ota5", "on": "server"}
    )
    res = await AiclBackend().handle("sim.run", req, ctx)
    assert res.ok, res.messages
    m = res.measures  # type: ignore[attr-defined]
    print(f"\nsim ota5 pre: gain_db={m['gain_db']} ugb_hz={m['ugb_hz']} pm_deg={m['pm_deg']}")
    assert 20 < m["gain_db"] < 60 and m["ugb_hz"] > 1e5 and 0 < m["pm_deg"] < 180
    assert any(a.kind == ArtifactKind.WAVEFORM for a in res.artifacts)
    assert res.vectors  # type: ignore[attr-defined]


@pytest.mark.skipif(not os.environ.get("AICDO_AICL_POST"), reason="set AICDO_AICL_POST=1")
async def test_sim_post_layout_ota5(ctx: BackendContext, tmp_path: Path) -> None:
    req = SimRequest(
        netlist_path="-",
        out_dir=str(tmp_path / "simpost"),
        options={"sample": "ota5", "post": True, "on": "runner"},
    )
    res = await AiclBackend().handle("sim.run", req, ctx)
    assert res.ok, res.messages
    m = res.measures  # type: ignore[attr-defined]
    print(
        f"\nsim ota5 post: gain={m.get('post_gain_db')} ugb={m.get('post_ugb_hz')} "
        f"pm={m.get('post_pm_deg')} d_pm={m.get('delta_pm_deg')}"
    )
    assert "post_gain_db" in m and "delta_gain_db" in m


async def test_probe_runner_status(ctx: BackendContext) -> None:
    res = await AiclBackend().probe(ctx)
    rn = res.details["runners"]
    assert "available" in rn
    if rn["available"]:
        assert "paired" in rn and "checks" in rn and isinstance(rn["runners"], list)


async def test_list_placers_and_routers(ctx: BackendContext) -> None:
    b = AiclBackend()
    placers = await b.algorithms("placer", ctx)
    routers = await b.algorithms("router", ctx)
    print("\nplacers:", {a.name: len(a.options_schema["properties"]) for a in placers})
    print("routers:", {a.name: len(a.options_schema["properties"]) for a in routers})
    assert "RCA_PLACER" in [a.name for a in placers]
    assert "ATLAS_ROUTER" in [a.name for a in routers]
    assert next(a for a in placers if a.default).name == "RCA_PLACER"
    rca = next(a for a in placers if a.name == "RCA_PLACER")
    assert rca.options_schema["properties"]["steps"]["type"] == "integer"


async def test_place_route_with_algorithm_options(ctx: BackendContext, ota5_canvas: str) -> None:
    ref = LayoutRef(kind="session", backend="aicl-copilot-studio", canvas=ota5_canvas)
    b = AiclBackend()
    placed = await b.handle(
        "layout.place",
        PlaceRequest(layout=ref, placer="RCA_PLACER", options={"placer.steps": 300}),
        ctx,
    )
    assert placed.ok, placed.messages
    routed = await b.handle(
        "layout.route",
        RouteRequest(
            layout=ref, router="ATLAS_ROUTER", options={"router.route_search": "first_valid"}
        ),
        ctx,
    )
    assert routed.ok, routed.messages


# ------------------------------------------------------------------ abstract cells (GDS)

PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"
STD_GDS = PDK_ROOT / "libs.ref/sg13g2_stdcell/gds/sg13g2_stdcell.gds"
STD_CDL = PDK_ROOT / "libs.ref/sg13g2_stdcell/cdl/sg13g2_stdcell.cdl"
needs_std = pytest.mark.skipif(not STD_GDS.is_file(), reason="IHP PDK not available")

_TOP3 = """.subckt abs_top a b c y1 y2 y3 vdd vss
X1 y1 a vdd vss sg13g2_inv_1
X2 y2 y1 b vdd vss sg13g2_nand2_1
X3 y3 y2 vdd vss sg13g2_inv_1
.ends
.end
"""


def _subckt_text(cdl: Path, name: str) -> str:
    """The ``.SUBCKT name`` ... ``.ENDS`` block of a CDL file."""
    import re

    text = cdl.read_text()
    m = re.search(rf"^\.SUBCKT\s+{re.escape(name)}\s.*?^\.ENDS", text, re.S | re.M | re.I)
    assert m, name
    return m.group(0) + "\n"


PDKS = Path.home() / "Workspace/tools/PDKs"
FIXTURES = Path(__file__).parent.parent / "fixtures"
NO_KLAYOUT = shutil.which("klayout") is None


def _pdk_ctx(run_dir: Path, pdk: str = "ihp-sg13g2") -> BackendContext:
    """A context the way the engine builds it for a PDK of ``~/Workspace/tools/PDKs``."""
    from aicdo.pdks import load_pdk, pdk_roots_of

    return BackendContext(
        project_root=run_dir,
        run_dir=run_dir,
        pdk=pdk,
        pdk_root=load_pdk(pdk, PDKS).pdk_root,
        pdk_roots=pdk_roots_of(PDKS),
    )


async def _klayout_drc(gds: str, tmp_path: Path, top: str, pdk: str = "ihp-sg13g2") -> int:
    from aicdo.backends.klayout import KLayoutBackend

    req = DrcRequest(layout_path=gds, cell=f"aicdo_{top}", pdk=pdk)
    res = await KLayoutBackend().handle("verify.drc", req, _pdk_ctx(tmp_path / "kdrc", pdk))
    assert res.ok, res.messages
    return int(res.violations)  # type: ignore[attr-defined]


async def _klayout_lvs(
    gds: str, tmp_path: Path, top: str, netlist: str, pdk: str = "ihp-sg13g2"
) -> bool | None:
    """KLayout LVS of the export against ``netlist`` (its top subcircuit is ``aicdo_<top>``)."""
    from aicdo.backends.klayout import KLayoutBackend

    nl = tmp_path / f"{top}_lvs.sp"
    nl.write_text(netlist)
    req = LvsRequest(layout_path=gds, cell=f"aicdo_{top}", netlist_path=str(nl), pdk=pdk)
    res = await KLayoutBackend().handle("verify.lvs", req, _pdk_ctx(tmp_path / "klvs", pdk))
    return res.match  # type: ignore[attr-defined,no-any-return]


async def _abstract_top(
    ctx: BackendContext,
    tmp_path: Path,
    blocks: list[AbstractBlock],
    netlist: str,
    name: str,
    pdk: str = "ihp-sg13g2",
    clean: bool = True,
    options: dict[str, str | bool] | None = None,
) -> tuple[Path, list[str]]:
    """Build, place, route, DRC/LVS on the runner and export a top of abstract cells.

    With ``clean`` the AICL runner must report "DRC clean" and "LVS match"; otherwise only that
    the run worked (the messages are returned for the caller).
    """
    nl = tmp_path / f"{name}.spice"
    nl.write_text(netlist)
    req = GenerateRequest(
        spec=CellSpec(name=name, pdk=pdk, netlist_path=str(nl)),
        abstracts=blocks,
        options={"drc": True, "lvs": True, "on": "runner", **(options or {})},
    )
    res = await AiclBackend().handle("generator.generate", req, ctx)
    print(f"[abstract {name}]", *res.messages, sep="\n  ")  # noqa: T201
    assert res.ok, res.messages
    if clean:
        assert "DRC clean" in res.messages and "LVS match" in res.messages
    gds = next(a for a in res.artifacts if a.kind == ArtifactKind.GDS)
    assert Path(gds.path).stat().st_size > 1000
    return Path(gds.path), res.messages


async def _editor_designs(ctx: BackendContext) -> set[str] | None:
    """Design names in the editor account (retries connection errors; None if unreachable)."""
    for attempt in range(4):
        try:
            async with AiclBackend.client(ctx) as c:
                return set(parsers.parse_designs((await c.run("ls designs"))[0]))
        except AiclError:
            await asyncio.sleep(1 + attempt)
    return None


@pytest.fixture(autouse=True)
async def _drop_abstract_designs(ctx: BackendContext) -> AsyncIterator[None]:
    """Delete every design a test created (whatever its name), also after a failed test.

    Retries on connection errors, and keeps going when one delete fails.
    """
    before = await _editor_designs(ctx)
    yield
    after = await _editor_designs(ctx)
    if before is None or after is None:
        return
    for name in sorted(after - before):
        for attempt in range(4):
            try:
                async with AiclBackend.client(ctx) as c:
                    await c.run(f"design delete {name}")
                break
            except AiclError:
                await asyncio.sleep(1 + attempt)


@needs_std
@pytest.mark.requires_klayout
@pytest.mark.skipif(NO_KLAYOUT, reason="klayout not installed")
async def test_std_cells_as_abstracts_placed_and_routed(
    ctx: BackendContext, tmp_path: Path
) -> None:
    """Two IHP std cells (3 instances) from the PDK GDS/CDL: AICL places and routes the top."""
    blocks = [
        AbstractBlock(cell=c, gds_path=str(STD_GDS), netlist_path=str(STD_CDL), replace=True)
        for c in ("sg13g2_inv_1", "sg13g2_nand2_1")
    ]
    gds, _ = await _abstract_top(ctx, tmp_path, blocks, _TOP3, "abs_top")
    n = await _klayout_drc(str(gds), tmp_path, "abs_top")
    print(f"[abstract abs_top] KLayout DRC on the export: {n} violation(s)")  # noqa: T201
    assert n == 0


@needs_std
async def test_unbound_abstracts_fail_with_a_clear_error(
    ctx: BackendContext, tmp_path: Path
) -> None:
    """A subcircuit whose ports differ from the GDS pins is refused before the build."""
    nl = tmp_path / "myinv.cdl"
    nl.write_text(".subckt myinv IN OUT VDD VSS\nMN0 OUT IN VSS VSS nm w=1u l=1u\n.ends\n")
    block = AbstractBlock(
        cell="sg13g2_inv_2",
        subckt="myinv",
        gds_path=str(STD_GDS),
        netlist_path=str(nl),
        replace=True,
    )
    res = await AiclBackend().handle(
        "layout.import_gds", ImportGdsRequest(gds_path=str(STD_GDS), abstracts=[block]), ctx
    )
    assert not res.ok and "ports" in res.messages[0], res.messages
    mapped = block.model_copy(update={"ports": {"IN": "A", "OUT": "Y"}})
    res = await AiclBackend().handle(
        "layout.import_gds", ImportGdsRequest(gds_path=str(STD_GDS), abstracts=[mapped]), ctx
    )
    assert res.ok, res.messages
    async with AiclBackend.client(ctx) as c:
        await c.run("design delete sg13g2_inv_2")


@needs_std
async def test_scan_lists_cells_and_missing_subckts(ctx: BackendContext, tmp_path: Path) -> None:
    nl = tmp_path / "one.cdl"
    nl.write_text(_subckt_text(STD_CDL, "sg13g2_inv_1"))
    res = await AiclBackend().handle(
        "layout.import_gds", ImportGdsRequest(gds_path=str(STD_GDS), netlist_path=str(nl)), ctx
    )
    assert isinstance(res, ImportGdsResult) and res.ok, res.messages
    assert "sg13g2_inv_1" in res.cells and len(res.cells) > 50
    assert any(m.startswith("warning: no matching .subckt") for m in res.messages)


@needs_std
async def test_renamed_abstract_bound_to_a_subckt_matches_lvs(
    ctx: BackendContext, tmp_path: Path
) -> None:
    """A cell used under another subcircuit name and port names (`abstract bind`) keeps LVS."""
    cdl = tmp_path / "myinv.cdl"
    cdl.write_text(
        ".subckt myinv IN OUT VDD VSS\n"
        "MN0 OUT IN VSS VSS sg13_lv_nmos m=1 w=740.00n l=130.00n ng=1\n"
        "MP0 OUT IN VDD VDD sg13_lv_pmos m=1 w=1.12u l=130.00n ng=1\n.ends\n"
    )
    block = AbstractBlock(
        cell="sg13g2_inv_1",
        subckt="myinv",
        gds_path=str(STD_GDS),
        netlist_path=str(cdl),
        ports={"IN": "A", "OUT": "Y"},
        replace=True,
    )
    top = ".subckt rtop a b y vdd vss\nX1 a b vdd vss myinv\nX2 b y vdd vss myinv\n.ends\n.end\n"
    await _abstract_top(ctx, tmp_path, [block], top, "rtop")


# ------------------------------------------------- cells generated by native / BAG as abstracts

OTA_TOP = (
    ".subckt ota_pair inp inn mid out vb vdd vss\n"
    "X1 inp inn mid vb vdd vss ota5t\nX2 mid inn out vb vdd vss ota5t\n.ends\n.end\n"
)


async def _native_ota5(tmp_path: Path, pdk: str) -> tuple[Path, Path]:
    """The native engine's routed ota5 layout (GDS) and its LVS netlist, on ``pdk``."""
    from aicdo.backends.native import NativeBackend

    src = FIXTURES / ("sky130" if pdk == "sky130A" else "xschem") / "ota5t.spice"
    nb = NativeBackend()

    def nctx(name: str) -> BackendContext:
        c = _pdk_ctx(tmp_path / "native" / name, pdk)
        return replace(c, project_root=tmp_path / "native")

    made = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(src), name="ota5t", top="ota5t"),
        nctx("create"),
    )
    assert made.ok, made.messages
    ref = LayoutRef.model_validate(made.model_dump()["layout"])
    placed = await nb.handle("layout.place", PlaceRequest(layout=ref, placer="rows"), nctx("p"))
    routed = await nb.handle(
        "layout.route",
        RouteRequest(layout=LayoutRef.model_validate(placed.model_dump()["layout"]), router="maze"),
        nctx("r"),
    )
    assert routed.ok and routed.model_dump()["metrics"]["unrouted"] == 0, routed.messages
    return Path(routed.model_dump()["layout"]["path"]), Path(str(ref.run_dir)) / "netlist_lvs.sp"


@pytest.mark.requires_klayout
@pytest.mark.skipif(NO_KLAYOUT, reason="klayout not installed")
@pytest.mark.skipif(not (PDKS / "sky130A/libs.tech").is_dir(), reason="sky130A missing")
async def test_native_sky130_ota5_as_abstract_in_an_aicl_top(
    ctx: BackendContext, tmp_path: Path
) -> None:
    """The native engine's sky130A ota5 layout: two instances in an AICL top.

    Imported as the design ``ota5t__sky130A`` (designs are shared across processes in an account),
    placed and routed by AICL: DRC clean and hierarchical LVS match on the runner, and KLayout
    (aicdo's deck) finds DRC 0 and an LVS match on the export.
    """
    gds, lvs_nl = await _native_ota5(tmp_path, "sky130A")
    block = AbstractBlock(cell="ota5t", gds_path=str(gds), netlist_path=str(lvs_nl), replace=True)
    actx = replace(ctx, pdk="sky130A")
    out, msgs = await _abstract_top(actx, tmp_path, [block], OTA_TOP, "ota_pair", pdk="sky130A")
    assert any("as ota5t__sky130A" in m for m in msgs)
    assert not any(m.startswith("not routed") for m in msgs)
    n = await _klayout_drc(str(out), tmp_path, "ota_pair", "sky130A")
    schematic = lvs_nl.read_text() + OTA_TOP.replace(".subckt ota_pair", ".subckt aicdo_ota_pair")
    lvs = await _klayout_lvs(str(out), tmp_path, "ota_pair", schematic, "sky130A")
    print(f"[native sky130A ota_pair] KLayout DRC {n}, LVS match {lvs}")  # noqa: T201
    assert n == 0 and lvs is True


@pytest.mark.requires_klayout
@pytest.mark.skipif(NO_KLAYOUT, reason="klayout not installed")
@pytest.mark.skipif(not PDK_ROOT.is_dir(), reason="IHP PDK not available")
@pytest.mark.parametrize("mode", ["auto", "flat"])
async def test_native_ihp_ota5_as_abstract_in_an_aicl_top(
    ctx: BackendContext, tmp_path: Path, mode: str
) -> None:
    """The native engine's IHP ota5 layout (KLayout DRC 0, LVS match alone) as two abstracts.

    Only the subcircuit ports are labelled, each on its topmost routed metal, so ATLAS reaches
    every port (`vss` used to stay unrouted) and the hierarchical LVS matches; `lvs_mode=flat`
    matches as well. The AICL runner's own IHP deck reports density violations (M2.d, M3.d) on
    these small cells, also for the cell alone, so the AICL DRC count is not asserted.
    """
    gds, lvs_nl = await _native_ota5(tmp_path, "ihp-sg13g2")
    block = AbstractBlock(cell="ota5t", gds_path=str(gds), netlist_path=str(lvs_nl), replace=True)
    out, msgs = await _abstract_top(
        ctx, tmp_path, [block], OTA_TOP, "ota_pair", clean=False, options={"lvs_mode": mode}
    )
    assert any("as ota5t__ihpSG13G2" in m for m in msgs)
    assert not any("have no subcircuit port" in m for m in msgs)
    assert not any(m.startswith("not routed") for m in msgs)
    assert "LVS match" in msgs
    assert f"LVS mode: {'flat' if mode == 'flat' else 'hier'}" in msgs
    n = await _klayout_drc(str(out), tmp_path, "ota_pair")
    schematic = lvs_nl.read_text() + OTA_TOP.replace(".subckt ota_pair", ".subckt aicdo_ota_pair")
    lvs = await _klayout_lvs(str(out), tmp_path, "ota_pair", schematic)
    print(f"[native ihp ota_pair {mode}] KLayout DRC {n}, LVS match {lvs}")  # noqa: T201
    assert n == 0 and lvs is True


_BAG_TOP = (
    ".subckt bag_top a mid y VDD VSS\nX1 a mid VDD VSS aicdo_inv_tap_ihp\n"
    "X2 mid y VDD VSS aicdo_inv_tap_ihp\n.ends\n.end\n"
)


async def _bag_inverter(tmp_path: Path) -> AbstractBlock:
    from aicdo.backends.bag import DEFAULT_BAG_HOME, BagBackend

    if not (Path(DEFAULT_BAG_HOME) / "ws_ihp").is_dir():
        pytest.skip("BAG IHP plugin not installed")
    gen = await BagBackend().handle(
        "generator.generate",
        GenerateRequest(
            spec=CellSpec(name="aicdo_inv_tap_ihp", pdk="ihp-sg13g2"),
            outputs=["gds", "spice"],
            options={"specs_file": "data/bag3_digital/specs_gen/inv_tap/gen.yaml"},
        ),
        BackendContext(project_root=tmp_path, run_dir=tmp_path / "bag"),
    )
    assert gen.ok, gen.messages
    by = {a.kind.value: a.path for a in gen.artifacts}
    return AbstractBlock(
        cell="aicdo_inv_tap_ihp", gds_path=by["gds"], netlist_path=by["cdl"], replace=True
    )


@pytest.mark.requires_klayout
@pytest.mark.requires_bag
@pytest.mark.skipif(NO_KLAYOUT, reason="klayout not installed")
@pytest.mark.parametrize("mode", ["must_join", "relabel"])
async def test_bag_ihp_inverter_as_abstract_in_an_aicl_top(
    ctx: BackendContext, tmp_path: Path, mode: str
) -> None:
    """BAG's IHP tapped inverter, two instances: AICL DRC clean and LVS match, KLayout 0 / match.

    BAG ties the supplies by label name only (the VDD rail and the VDD tap wires have no metal
    between them). `pin_join = must_join` (the default) has the editor join the pieces inside
    the cell (`abstract import --must-join`); a pin it cannot join falls back to relabelling
    that pin. `relabel` splits both supplies into `NAME`, `NAME__1`, ... and ties them in the
    top. No `implicit_nets` is needed for the top either way.
    """
    block = await _bag_inverter(tmp_path)
    opts: dict[str, str | bool] = {} if mode == "must_join" else {"pin_join": mode}
    out, msgs = await _abstract_top(ctx, tmp_path, [block], _BAG_TOP, "bag_top", options=opts)
    if mode == "relabel":
        assert any("split VDD into" in m and "VDD__1" in m for m in msgs)
        assert any("split VSS into" in m for m in msgs)
    else:
        # aicl 7e7287fe / editor 08.11.26.49+ join both supplies (a contact on a tap's
        # diffusion joins the tap's strips), so nothing falls back to relabelling
        joined = [m for m in msgs if "joined inside the cell" in m]
        assert any("VDD" in m for m in joined) and any("VSS" in m for m in joined), msgs
        assert not any("split VDD into" in m or "split VSS into" in m for m in msgs), msgs
        assert not any("falling back" in m for m in msgs), msgs
    assert "LVS mode: hier" in msgs
    assert "implicit_nets" not in (tmp_path / "run" / "aicl.log").read_text()
    n = await _klayout_drc(str(out), tmp_path, "bag_top")
    schematic = Path(str(block.netlist_path)).read_text() + _BAG_TOP.replace(
        ".subckt bag_top", ".subckt aicdo_bag_top"
    )
    lvs = await _klayout_lvs(str(out), tmp_path, "bag_top", schematic)
    print(f"[bag inverter pair {mode}] AICL DRC clean, hier LVS match; KLayout DRC {n}, LVS {lvs}")  # noqa: T201
    assert n == 0 and lvs is True


@pytest.mark.requires_klayout
@pytest.mark.requires_bag
@pytest.mark.skipif(NO_KLAYOUT, reason="klayout not installed")
@pytest.mark.parametrize("opts", [{"pin_join": "off"}, {"split_label_pins": False}])
async def test_bag_ihp_inverter_without_pin_join_does_not_match(
    ctx: BackendContext, tmp_path: Path, opts: dict[str, str | bool]
) -> None:
    """With `pin_join = off` (or the old `split_label_pins = false`) the tap pieces stay apart."""
    block = await _bag_inverter(tmp_path)
    _, msgs = await _abstract_top(
        ctx, tmp_path, [block], _BAG_TOP, "bag_top", clean=False, options=opts
    )
    assert not any("split " in m or "joined inside" in m for m in msgs)
    assert "LVS match" not in msgs
    print(f"[bag inverter pair {opts}] AICL LVS mismatch")  # noqa: T201


@pytest.mark.requires_klayout
@pytest.mark.requires_bag
@pytest.mark.skipif(NO_KLAYOUT, reason="klayout not installed")
async def test_bag_ihp_inverter_reused_abstract_is_rebound_for_join_pins(
    ctx: BackendContext, tmp_path: Path
) -> None:
    """A reused design imported with `off` is given its joined pins by `abstract bind`."""
    block = await _bag_inverter(tmp_path)
    _, first = await _abstract_top(
        ctx, tmp_path, [block], _BAG_TOP, "bag_top", clean=False, options={"pin_join": "off"}
    )
    reuse = block.model_copy(update={"replace": False})
    _, msgs = await _abstract_top(ctx, tmp_path, [reuse], _BAG_TOP, "bag_top")
    assert any("reusing the existing abstract design" in m for m in msgs)
    assert any("joined inside the cell" in m for m in msgs)
    assert "LVS match" not in first and "LVS match" in msgs


def _nested_inv_cdl(tmp_path: Path) -> Path:
    """sg13g2_inv_1 wrapped one level deep: the abstract's subcircuit instances another one."""
    import re

    body = _subckt_text(STD_CDL, "sg13g2_inv_1")
    core = re.sub(r"(?i)^\.SUBCKT\s+sg13g2_inv_1\b", ".SUBCKT inv_core", body, count=1, flags=re.M)
    head = re.match(r"(?i)\.SUBCKT\s+sg13g2_inv_1\s+([^\n]*)", body)
    assert head
    ports = head.group(1).split()
    wrap = f".SUBCKT sg13g2_inv_1 {' '.join(ports)}\nXc {' '.join(ports)} / inv_core\n.ENDS\n"
    path = tmp_path / "nested_inv.cdl"
    path.write_text(core + wrap)
    return path


_NESTED_TOP = ".subckt nest_top a y2 vdd vss\nX1 y1 a vdd vss sg13g2_inv_1\n"
_NESTED_TOP += "X2 y2 y1 vdd vss sg13g2_inv_1\n.ends\n.end\n"


@needs_std
@pytest.mark.requires_klayout
@pytest.mark.skipif(NO_KLAYOUT, reason="klayout not installed")
@pytest.mark.parametrize("flatten", [False, True])
async def test_nested_unsplit_abstract_lvs_matches_hierarchically(
    ctx: BackendContext, tmp_path: Path, flatten: bool
) -> None:
    """A std cell whose subcircuit instances another one matches the hierarchical LVS.

    aicl 7acff64b+ and editor 08.11.26.40+ (for `CELL=SUBCKT` imports) copy the child
    subcircuits into the reference, so the default (`flatten_abstract_netlists` off) matches;
    the fallback option (on) matches too.
    """
    block = AbstractBlock(
        cell="sg13g2_inv_1",
        gds_path=str(STD_GDS),
        netlist_path=str(_nested_inv_cdl(tmp_path)),
        replace=True,
    )
    out, msgs = await _abstract_top(
        ctx, tmp_path, [block], _NESTED_TOP, "nest_top", clean=True,
        options={"flatten_abstract_netlists": flatten, "lvs_mode": "hier"},
    )  # fmt: skip
    assert any("flattened nested subckts" in m for m in msgs) is flatten
    assert "LVS match" in msgs and "LVS mode: hier" in msgs


async def test_place_and_route_a_native_device_library(ctx: BackendContext, tmp_path: Path) -> None:
    """Native IHP devices (device library) placed and routed by AICL as abstract cells, then
    KLayout DRC/LVS on the exported GDS and AICL's own LVS."""
    import shutil as _sh

    from aicdo.backends.klayout import KLayoutBackend
    from aicdo.backends.native import NativeBackend
    from aicdo.ops.catalogue import DrcRequest as Drc

    if _sh.which("klayout") is None or not PDKS.is_dir():
        pytest.skip("klayout or the PDKs are not available")
    netlist = Path(__file__).parent.parent / "fixtures" / "xschem" / "ota5t.spice"
    nctx = replace(ctx, run_dir=tmp_path / "n")
    made = await NativeBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(netlist), name="ota5t", top="ota5t"),
        nctx,
    )
    assert made.ok, made.messages
    ref = LayoutRef.model_validate(made.model_dump()["layout"])
    assert ref.device_lib

    ab = AiclBackend()
    placed = await ab.handle(
        "layout.place", PlaceRequest(layout=ref, name="ota5t"), replace(ctx, run_dir=tmp_path / "p")
    )
    assert placed.ok, placed.messages
    sess = LayoutRef.model_validate(placed.model_dump()["layout"])
    assert sess.kind == "session" and sess.device_lib == ref.device_lib
    routed = await ab.handle(
        "layout.route",
        RouteRequest(layout=sess, options={"export_gds": True}),
        replace(ctx, run_dir=tmp_path / "r"),
    )
    assert routed.ok, routed.messages
    gds = next(a.path for a in routed.artifacts if a.kind == ArtifactKind.GDS)
    canvas = str(sess.canvas)
    # the top cell of the export is the canvas: name the LVS netlist's subcircuit alike
    lvs_nl = tmp_path / "lvs.sp"
    lvs_nl.write_text(
        (Path(str(ref.run_dir)) / "netlist_lvs.sp").read_text().replace("ota5t", canvas)
    )
    kl = KLayoutBackend()
    drc = await kl.handle(
        "verify.drc",
        Drc(layout_path=gds, cell=canvas, pdk="ihp-sg13g2", out_dir=str(tmp_path / "v")),
        replace(ctx, run_dir=tmp_path / "d"),
    )
    lvs = await kl.handle(
        "verify.lvs",
        LvsRequest(layout_path=gds, cell=canvas, pdk="ihp-sg13g2", netlist_path=str(lvs_nl),
                   out_dir=str(tmp_path / "v")),
        replace(ctx, run_dir=tmp_path / "l"),
    )  # fmt: skip
    alvs = await ab.handle(
        "verify.lvs",
        LvsRequest(layout_path=canvas, cell=canvas, pdk="ihp-sg13g2", netlist_path=str(lvs_nl)),
        replace(ctx, run_dir=tmp_path / "al"),
    )
    nums = (drc.model_dump()["violations"], lvs.model_dump()["match"], alvs.model_dump()["match"])
    print(f"[aicl on native library] DRC {nums[0]}; KLayout LVS {nums[1]}; AICL LVS {nums[2]}")  # noqa: T201
    await ab.handle("layout.release", ReleaseRequest(layout=sess), ctx)
    assert drc.model_dump()["violations"] == 0
    assert lvs.model_dump()["match"] is True
    assert alvs.model_dump()["match"] is True
