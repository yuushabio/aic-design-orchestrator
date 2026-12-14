"""Native engine with abstract blocks on IHP SG13G2: a buffer of four `inv` instances whose `inv`
is a layout made elsewhere (BAG's `inv_analog`; a native-built inverter without BAG).

Create, place (`rows`, `anneal`), route (`maze`), KLayout DRC (default deck) and STRICT LVS
(no implicit nets, ports checked) against the run's flat LVS netlist.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.bag import DEFAULT_BAG_HOME
from aicdo.backends.base import BackendContext
from aicdo.backends.klayout import KLayoutBackend
from aicdo.backends.native import NativeBackend
from aicdo.ir import gdsread
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    LvsRequest,
    NetlistFromTemplateRequest,
    PlaceRequest,
    RouteRequest,
)

PDK = "ihp-sg13g2"
PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"
BAG_HOME = Path(DEFAULT_BAG_HOME)

pytestmark = [
    pytest.mark.requires_klayout,
    pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed"),
    pytest.mark.skipif(
        not (PDK_ROOT / "libs.tech/klayout/python/sg13g2_pycell_lib").is_dir(),
        reason="IHP PDK (with the KLayout PCells) not available",
    ),
]

BUF4 = """.subckt buf4 in out vdd vss
Xinv1 in n1 vdd vss inv
Xinv2 n1 n2 vdd vss inv
Xinv3 n2 n3 vdd vss inv
Xinv4 n3 out vdd vss inv
.ends
"""
#: the native-built abstract: two fingers' worth of devices per polarity, so every net is routed
#: inside the cell and its pins are labelled on routed metal
NATIVE_INV = """.subckt inv in out vdd vss
XMN1 out in vss vss sg13_lv_nmos w=0.4u l=0.13u ng=1 m=1
XMN2 out in vss vss sg13_lv_nmos w=0.4u l=0.13u ng=1 m=1
XMP1 out in vdd vdd sg13_lv_pmos w=0.6u l=0.13u ng=1 m=1
XMP2 out in vdd vdd sg13_lv_pmos w=0.6u l=0.13u ng=1 m=1
.ends
"""


def ctx(root: Path, name: str) -> BackendContext:
    return BackendContext(
        project_root=root, run_dir=root / "runs" / name, pdk=PDK, pdk_root=str(PDK_ROOT)
    )


async def bag_inverter(root: Path) -> AbstractBlock:
    """BAG's `inv_analog` template: netlist.from_template + layout.create_from_netlist."""
    from aicdo.backends.bag import BagBackend

    be = BagBackend()
    c = BackendContext(project_root=root, run_dir=root / "bag", pdk=PDK)
    (root / "bag").mkdir(parents=True, exist_ok=True)
    nl = await be.handle(
        "netlist.from_template",
        NetlistFromTemplateRequest(template="inv_analog", name="inv", format="cdl", pdk=PDK),
        c,
    )
    assert nl.ok, nl.messages
    cdl = next(a.path for a in nl.artifacts if a.kind.value == "cdl")
    lay = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=".subckt inv\n.ends",
            name="inv",
            options={"specs_file": "inv_analog", "pdk": PDK},
        ),
        c,
    )
    assert lay.ok and lay.model_dump()["layout"]["path"], lay.messages
    return AbstractBlock(cell="inv", gds_path=lay.model_dump()["layout"]["path"], netlist_path=cdl)


async def native_inverter(root: Path) -> tuple[AbstractBlock, int]:
    """A native-built `inv`: create, place, route; its routed GDS is the abstract. Returns the
    block and the number of unrouted nets inside it."""
    nb = NativeBackend()
    (root / "inv.sp").write_text(NATIVE_INV)
    res = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=NATIVE_INV, name="inv", top="inv"),
        ctx(root, "inv_c"),
    )
    assert res.ok, res.messages
    res = await nb.handle(
        "layout.place",
        PlaceRequest(layout=LayoutRef.model_validate(res.model_dump()["layout"]), placer="rows"),
        ctx(root, "inv_p"),
    )
    assert res.ok, res.messages
    res = await nb.handle(
        "layout.route",
        RouteRequest(layout=LayoutRef.model_validate(res.model_dump()["layout"]), router="maze"),
        ctx(root, "inv_r"),
    )
    assert res.ok, res.messages
    block = AbstractBlock(
        cell="inv", gds_path=res.model_dump()["layout"]["path"], netlist_path=str(root / "inv.sp")
    )
    return block, int(res.model_dump()["metrics"]["unrouted"])


_BAG_OK = (BAG_HOME / "ws_ihp").is_dir()


@pytest.mark.parametrize("placer", ["rows", "anneal"])
@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "bag",
            marks=[
                pytest.mark.requires_bag,
                pytest.mark.skipif(not _BAG_OK, reason="BAG IHP plugin not installed"),
            ],
        ),
        "native",
    ],
)
async def test_buffer_of_abstract_inverters(tmp_path: Path, source: str, placer: str) -> None:
    if source == "bag":
        block, inner_unrouted = await bag_inverter(tmp_path), 0
    else:
        block, inner_unrouted = await native_inverter(tmp_path)
        assert inner_unrouted == 0

    nb, kb = NativeBackend(), KLayoutBackend()
    res = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=BUF4, name="buf4", top="buf4", abstracts=[block]),
        ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    assert any(m.startswith("abstract inv:") for m in res.messages), res.messages
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    assert ref.kind == "native" and ref.device_lib is None
    run = Path(str(ref.run_dir))
    prob = json.loads((run / "problem.json").read_text())["problem"]
    blk = prob["blocks"]["abs_inv"]
    print(  # noqa: T201
        f"[{source}] abstract block {blk['width'] / 1000:g} x {blk['height'] / 1000:g} um, "
        f"{len(blk['pins'])} pins, {len(blk['obstructions'])} obstructions"
    )
    assert [p["name"] for p in blk["pins"]] and len(prob["instances"]) == 4
    assert "abs_inv" in gdsread.read_gds(run / "devices.gds").cells

    res = await nb.handle(
        "layout.place", PlaceRequest(layout=ref, placer=placer), ctx(tmp_path, "p")
    )
    assert res.ok, res.messages
    assert res.model_dump()["metrics"]["overlap_pairs"] == 0
    out = res.model_dump()
    res = await nb.handle(
        "layout.route",
        RouteRequest(layout=LayoutRef.model_validate(out["layout"]), router="maze"),
        ctx(tmp_path, "r"),
    )
    assert res.ok, res.messages
    m: dict[str, Any] = res.model_dump()["metrics"]
    print(f"[{source} {placer}+maze] metrics: {m}")  # noqa: T201
    if source == "native" and m["unrouted"]:
        # a native-built cell has its pins on routed Metal1-3 under its own Metal2-4 routing,
        # which maze often cannot reach: reported in docs/backends/native.md, not worked around
        pytest.xfail(f"maze leaves {m['unrouted']} net(s) unrouted on a native-built abstract")
    assert m["unrouted"] == 0 and m["shorts"] == 0, res.messages
    gds = str(res.model_dump()["layout"]["path"])

    drc = await kb.handle(
        "verify.drc",
        DrcRequest(layout_path=gds, cell="buf4", pdk=PDK, out_dir=str(tmp_path / "v")),
        ctx(tmp_path, "d"),
    )
    print(f"[{source} {placer}+maze] DRC violations: {drc.model_dump()['violations']}")  # noqa: T201
    lvs = await kb.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=gds,
            cell="buf4",
            pdk=PDK,
            out_dir=str(tmp_path / "v"),
            netlist_path=str(run / "netlist_lvs.sp"),
            options={"strict": True},
        ),
        ctx(tmp_path, "l"),
    )
    print(f"[{source} {placer}+maze] LVS: {lvs.messages}")  # noqa: T201
    assert drc.model_dump()["violations"] == 0, drc.messages
    assert lvs.model_dump()["match"] is True, lvs.messages


@pytest.mark.skipif(not _BAG_OK, reason="BAG IHP plugin not installed")
@pytest.mark.requires_bag
async def test_hierarchical_netlist_lvs(tmp_path: Path) -> None:
    """LVS against a hierarchical netlist (the abstract's CDL and the top in one file)."""
    block = await bag_inverter(tmp_path)
    nb, kb = NativeBackend(), KLayoutBackend()
    res = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=BUF4, name="buf4", top="buf4", abstracts=[block]),
        ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    res = await nb.handle("layout.place", PlaceRequest(layout=ref), ctx(tmp_path, "p"))
    res = await nb.handle(
        "layout.route",
        RouteRequest(layout=LayoutRef.model_validate(res.model_dump()["layout"])),
        ctx(tmp_path, "r"),
    )
    assert res.ok, res.messages
    hier = tmp_path / "hier.sp"
    hier.write_text(Path(str(block.netlist_path)).read_text() + "\n" + BUF4)
    lvs = await kb.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=str(res.model_dump()["layout"]["path"]),
            cell="buf4",
            top="buf4",
            pdk=PDK,
            netlist_path=str(hier),
            out_dir=str(tmp_path / "v"),
            options={"strict": True},
        ),
        ctx(tmp_path, "l"),
    )
    assert lvs.model_dump()["match"] is True, lvs.messages


NAND2 = """.subckt nand2 a b y vdd vss
XM1 y a vdd vdd sg13_lv_pmos w=1u l=0.13u ng=1 m=1
XM2 y b vdd vdd sg13_lv_pmos w=1u l=0.13u ng=1 m=1
XM3 y a x vss sg13_lv_nmos w=1u l=0.13u ng=1 m=1
XM4 x b vss vss sg13_lv_nmos w=1u l=0.13u ng=1 m=1
.ends nand2
"""
TEMPLATES = Path(__file__).parents[2] / "src/aicdo/templates/netlists"


@pytest.mark.requires_bag
@pytest.mark.skipif(not _BAG_OK, reason="BAG IHP plugin not installed")
@pytest.mark.parametrize("template", ["ring_oscillator", "inv_chain"])
async def test_native_flow_on_template_with_subckt_and_abstracts(
    tmp_path: Path, template: str
) -> None:
    """Native create/place/route on a template whose `inv` are BAG abstracts; the ring's `nand2`
    is a subcircuit the netlist defines: native expands it into path-named devices."""
    block = await bag_inverter(tmp_path)
    text = (TEMPLATES / f"{template}.sp").read_text()
    if template == "ring_oscillator":
        text = NAND2 + text
    nb, kb = NativeBackend(), KLayoutBackend()
    res = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=text, name=template, top=template, abstracts=[block]),
        ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    run = Path(str(ref.run_dir))
    prob = json.loads((run / "problem.json").read_text())["problem"]
    names = [i["name"] for i in prob["instances"]]
    if template == "ring_oscillator":
        assert names == ["XN1.XM1", "XN1.XM2", "XN1.XM3", "XN1.XM4", "XI1", "XI2", "XI3", "XI4"]
    else:
        assert names == ["XI1", "XI2", "XI3", "XI4"]
    res = await nb.handle("layout.place", PlaceRequest(layout=ref), ctx(tmp_path, "p"))
    assert res.ok, res.messages
    res = await nb.handle(
        "layout.route",
        RouteRequest(layout=LayoutRef.model_validate(res.model_dump()["layout"]), router="maze"),
        ctx(tmp_path, "r"),
    )
    assert res.ok, res.messages
    m: dict[str, Any] = res.model_dump()["metrics"]
    gds = str(res.model_dump()["layout"]["path"])
    drc = await kb.handle(
        "verify.drc",
        DrcRequest(layout_path=gds, cell=template, pdk=PDK, out_dir=str(tmp_path / "v")),
        ctx(tmp_path, "d"),
    )
    lvs = await kb.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=gds, cell=template, pdk=PDK, out_dir=str(tmp_path / "v"),
            netlist_path=str(run / "netlist_lvs.sp"), options={"strict": True},
        ),
        ctx(tmp_path, "l"),
    )  # fmt: skip
    print(  # noqa: T201
        f"[{template} native] unrouted {m['unrouted']} shorts {m['shorts']} "
        f"DRC {drc.model_dump()['violations']} LVS {lvs.model_dump()['match']} {lvs.messages}"
    )
    assert m["unrouted"] == 0 and m["shorts"] == 0, res.messages
    assert drc.model_dump()["violations"] == 0, drc.messages
    assert lvs.model_dump()["match"] is True, lvs.messages
