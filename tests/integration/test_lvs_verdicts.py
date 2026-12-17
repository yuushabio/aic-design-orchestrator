"""LVS verdicts on native layouts of the 5T OTA, both PDKs, KLayout and Magic/Netgen.

Measured: the layout the native engine draws matches its own netlist_lvs.sp and the fixture
reference (the PDK's own form: IHP `w=4u`, sky130 plain micrometres `w=4`) in both tools. A
wrong transistor width and a sky130 `mult` that the layout does not have are mismatches in both:
Netgen reports them as "Circuits match uniquely" plus property errors, which the verdict counts,
and ignores `mult` unless it is written as `m`. A layout drawn for `mult=2` matches a `mult=2`
reference and not a `mult=1` one.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.klayout import KLayoutBackend
from aicdo.backends.magic import MagicBackend
from aicdo.backends.native import NativeBackend
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    LvsRequest,
    LvsResult,
    PlaceRequest,
    RouteRequest,
)
from aicdo.pdks import load_pdk, pdk_roots_of

PDKS = Path.home() / "Workspace/tools/PDKs"
FIX = Path(__file__).parent.parent / "fixtures"
NET = {"ihp-sg13g2": FIX / "xschem/ota5t.spice", "sky130A": FIX / "sky130/ota5t.spice"}
HAVE = {
    "ihp-sg13g2": PDKS / "IHP-Open-PDK/ihp-sg13g2/libs.tech/magic/ihp-sg13g2.magicrc",
    "sky130A": PDKS / "sky130A/libs.tech/klayout/drc",
}
WIDE = {  # a 9 um width on XM1 and XM2 (4 um in the fixtures)
    "ihp-sg13g2": (r"(XM[12] .*) w=4u", r"\1 w=9u"),
    "sky130A": (r"(XM[12] .*) w=4 ", r"\1 w=9 "),
}

_C0 = BackendContext(project_root=Path("."), run_dir=Path("."))
HAVE_MAGIC = MagicBackend.magic_binary(_C0) is not None and MagicBackend.netgen_binary(_C0)
HAVE_KLAYOUT = shutil.which("klayout") is not None

pytestmark = [
    pytest.mark.slow,
    pytest.mark.requires_klayout,
    pytest.mark.requires_magic,
    pytest.mark.requires_netgen,
    pytest.mark.skipif(
        not (HAVE_MAGIC and HAVE_KLAYOUT), reason="klayout, magic or netgen missing"
    ),
]
both = pytest.mark.parametrize("pdk", list(NET))


def ctx(tmp: Path, pdk: str, name: str) -> BackendContext:
    if not HAVE[pdk].exists():
        pytest.skip(f"{pdk} missing")
    return BackendContext(
        project_root=tmp,
        run_dir=tmp / "runs" / name,
        pdk=pdk,
        pdk_root=load_pdk(pdk, PDKS).pdk_root,
        pdk_roots=pdk_roots_of(PDKS),
    )


async def native(tmp: Path, pdk: str, net: Path, placer: str = "rows") -> tuple[Path, Path]:
    """The routed GDS and netlist_lvs.sp the native engine writes for `net`."""
    nb = NativeBackend()
    made = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_path=str(net), name="ota5t", top="ota5t"),
        ctx(tmp, pdk, "create"),
    )
    assert made.ok, made.messages
    ref = LayoutRef.model_validate(made.model_dump()["layout"])
    placed = await nb.handle(
        "layout.place", PlaceRequest(layout=ref, placer=placer), ctx(tmp, pdk, "p")
    )
    assert placed.ok, placed.messages
    routed = await nb.handle(
        "layout.route",
        RouteRequest(layout=LayoutRef.model_validate(placed.model_dump()["layout"]), router="maze"),
        ctx(tmp, pdk, "r"),
    )
    assert routed.ok and routed.model_dump()["metrics"]["unrouted"] == 0, routed.messages
    return Path(routed.model_dump()["layout"]["path"]), Path(str(ref.run_dir)) / "netlist_lvs.sp"


async def lvs(tmp: Path, pdk: str, tool: str, gds: Path, net: Path, tag: str) -> LvsResult:
    be = KLayoutBackend() if tool == "klayout" else MagicBackend()
    res = await be.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=str(gds),
            cell="ota5t",
            netlist_path=str(net),
            pdk=pdk,
            out_dir=str(tmp / f"{tool}_{tag}"),
        ),  # fmt: skip
        ctx(tmp, pdk, f"{tool}_{tag}"),
    )
    assert isinstance(res, LvsResult) and res.ok, res.messages
    return res


@both
@pytest.mark.parametrize("placer", ["rows", "anneal"])
async def test_native_ota_matches_in_both_tools(tmp_path: Path, pdk: str, placer: str) -> None:
    gds, own = await native(tmp_path, pdk, NET[pdk], placer)
    drc = await KLayoutBackend().handle(
        "verify.drc", DrcRequest(layout_path=str(gds), cell="ota5t", out_dir=str(tmp_path / "d")),
        ctx(tmp_path, pdk, "drc"),
    )  # fmt: skip
    assert getattr(drc, "violations", None) == 0, drc.messages
    for tool in ("klayout", "magic"):
        for tag, net in (("own", own), ("fixture", NET[pdk])):
            res = await lvs(tmp_path, pdk, tool, gds, net, tag)
            assert res.match is True, (pdk, tool, tag, res.messages)


@both
async def test_a_wrong_width_is_a_mismatch_in_both_tools(tmp_path: Path, pdk: str) -> None:
    gds, _ = await native(tmp_path, pdk, NET[pdk])
    pat, rep = WIDE[pdk]
    wrong = tmp_path / "wrong_w.sp"
    wrong.write_text(re.sub(pat, rep, NET[pdk].read_text()))
    assert wrong.read_text() != NET[pdk].read_text()
    for tool in ("klayout", "magic"):
        res = await lvs(tmp_path, pdk, tool, gds, wrong, "wrong")
        assert res.match is False, (pdk, tool, res.messages)
    magic = await lvs(tmp_path, pdk, "magic", gds, wrong, "wrong2")
    text = " ".join(magic.messages)
    assert "property errors" in text and "w layout" in text and "reference" in text
    meta = next(a.metadata for a in magic.artifacts if a.kind.value == "lvs_report")
    assert meta["property_errors"] is True and meta["property_differences"]


async def test_sky130_mult_is_a_device_multiple_in_both_tools(tmp_path: Path) -> None:
    one = NET["sky130A"]
    text = one.read_text()
    two = tmp_path / "mult2.sp"
    two.write_text(re.sub(r"(XM1 .*) mult=1", r"\1 mult=2", text))
    gds1, _ = await native(tmp_path / "m1", "sky130A", one)
    gds2, _ = await native(tmp_path / "m2", "sky130A", two)
    for tool in ("klayout", "magic"):
        # mult=2 against the mult=1 layout (and the reverse): a mismatch
        assert (await lvs(tmp_path, "sky130A", tool, gds1, two, "a")).match is False, tool
        assert (await lvs(tmp_path, "sky130A", tool, gds2, one, "b")).match is False, tool
        # mult=2 against the mult=2 layout, and mult=1 against its own: a match
        assert (await lvs(tmp_path, "sky130A", tool, gds2, two, "c")).match is True, tool
        assert (await lvs(tmp_path, "sky130A", tool, gds1, one, "d")).match is True, tool
