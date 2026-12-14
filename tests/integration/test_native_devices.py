"""Native engine device coverage on IHP SG13G2 (and sky130A multipliers): HV transistors,
multipliers, MIM capacitors and resistors, each as a single-device cell and in a small circuit,
through create, place (rows / anneal), route (maze), KLayout DRC (default and maximal decks), LVS.

Measured with KLayout 0.30.12 and the IHP deck, density off (see docs/backends/native.md).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.klayout import KLayoutBackend
from aicdo.backends.native import NativeBackend
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    LvsRequest,
    PlaceRequest,
    RouteRequest,
)

PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"
PDKS = Path.home() / "Workspace/tools/PDKs"

pytestmark = [
    pytest.mark.requires_klayout,
    pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed"),
    pytest.mark.skipif(
        not (PDK_ROOT / "libs.tech/klayout/python/sg13g2_pycell_lib").is_dir(),
        reason="IHP PDK (with the KLayout PCells) not available",
    ),
]

HV_NMOS = ".subckt hv_n d g s b\nXM1 d g s b sg13_hv_nmos w=4u l=0.45u ng=2 m=1\n.ends hv_n\n"
HV_PMOS = ".subckt hv_p d g s b\nXM1 d g s b sg13_hv_pmos w=6u l=0.45u ng=2 m=1\n.ends hv_p\n"
OTA_HV = """.subckt ota_hv inp inn out vb vdd vss
XM1 n1 inp tail vss sg13_hv_nmos w=4u l=0.5u ng=2 m=1
XM2 out inn tail vss sg13_hv_nmos w=4u l=0.5u ng=2 m=1
XM3 n1 n1 vdd vdd sg13_hv_pmos w=6u l=0.5u ng=2 m=1
XM4 out n1 vdd vdd sg13_hv_pmos w=6u l=0.5u ng=2 m=1
XM5 tail vb vss vss sg13_hv_nmos w=8u l=1u ng=4 m=1
.ends ota_hv
"""
MOS_M3 = ".subckt mos_m3 d g s b\nXM1 d g s b sg13_lv_nmos w=2u l=0.5u ng=2 m=3\n.ends mos_m3\n"
OTA_M = """.subckt ota_m inp inn out vb vdd vss
XM1 n1 inp tail vss sg13_lv_nmos w=2u l=0.5u ng=1 m=2
XM2 out inn tail vss sg13_lv_nmos w=2u l=0.5u ng=1 m=2
XM3 n1 n1 vdd vdd sg13_lv_pmos w=3u l=0.5u ng=1 m=2
XM4 out n1 vdd vdd sg13_lv_pmos w=3u l=0.5u ng=1 m=2
XM5 tail vb vss vss sg13_lv_nmos w=2u l=1u ng=2 m=4
.ends ota_m
"""
CAP1 = ".subckt cap1 a b\nXC1 a b cap_cmim w=10u l=10u m=1\n.ends cap1\n"
CAP_M2 = ".subckt cap_m2 a b\nXC1 a b cap_cmim w=8u l=8u m=2\n.ends cap_m2\n"
RES1 = ".subckt res1 a b vss\nXR1 a b vss rppd w=1u l=5u m=1\n.ends res1\n"
RES_M3 = ".subckt res_m3 a b vss\nXR1 a b vss rsil w=1u l=6u m=3\n.ends res_m3\n"
RC = """.subckt rc in out vss
XR1 in out vss rppd w=1u l=5u
XR2 out vss vss rsil w=1u l=3u
.ends rc
"""
RC_MIM = """.subckt rcm in out vss
XR1 in n1 vss rppd w=1u l=10u m=1
XR2 n1 out vss rsil w=1u l=6u m=3
XC1 n1 vss cap_cmim w=10u l=10u m=1
XC2 out vss cap_cmim w=8u l=8u m=2
.ends rcm
"""

CASES = {
    "hv_n": HV_NMOS,
    "hv_p": HV_PMOS,
    "ota_hv": OTA_HV,
    "mos_m3": MOS_M3,
    "ota_m": OTA_M,
    "cap1": CAP1,
    "cap_m2": CAP_M2,
    "res1": RES1,
    "res_m3": RES_M3,
    "rc": RC,
    "rcm": RC_MIM,
}

def ctx(root: Path, name: str) -> BackendContext:
    return BackendContext(
        project_root=root, run_dir=root / "runs" / name, pdk="ihp-sg13g2", pdk_root=str(PDK_ROOT)
    )


async def build(tmp: Path, text: str, top: str, placer: str) -> tuple[Path, Path, dict[str, Any]]:
    """create -> place -> route; returns the routed GDS, the run dir and the metrics."""
    nb = NativeBackend()
    made = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=text, name=top, top=top),
        ctx(tmp, "create"),
    )
    assert made.ok, made.messages
    ref = LayoutRef.model_validate(made.model_dump()["layout"])
    placed = await nb.handle(
        "layout.place", PlaceRequest(layout=ref, placer=placer), ctx(tmp, "place")
    )
    assert placed.ok, placed.messages
    routed = await nb.handle(
        "layout.route",
        RouteRequest(layout=LayoutRef.model_validate(placed.model_dump()["layout"]), router="maze"),
        ctx(tmp, "route"),
    )
    assert routed.ok, routed.messages
    out = routed.model_dump()
    return Path(out["layout"]["path"]), Path(str(ref.run_dir)), out["metrics"]


async def drc_counts(gds: Path, top: str, tmp: Path, variant: str) -> dict[str, int]:
    res = await KLayoutBackend().handle(
        "verify.drc",
        DrcRequest(
            layout_path=str(gds), cell=top, pdk="ihp-sg13g2", out_dir=str(tmp / f"drc_{variant}"),
            options={"deck_variant": variant},
        ),
        ctx(tmp, f"drc_{variant}"),
    )  # fmt: skip
    assert res.ok, res.messages
    return dict(res.categories)  # type: ignore[attr-defined]


async def lvs_match(gds: Path, lvs_sp: Path, top: str, tmp: Path) -> bool | None:
    res = await KLayoutBackend().handle(
        "verify.lvs",
        LvsRequest(
            layout_path=str(gds), cell=top, pdk="ihp-sg13g2", netlist_path=str(lvs_sp),
            out_dir=str(tmp / "lvs"),
        ),
        ctx(tmp, "lvs"),
    )  # fmt: skip
    return res.match  # type: ignore[attr-defined, no-any-return]


@pytest.mark.parametrize("placer", ["rows", "anneal"])
@pytest.mark.parametrize("case", list(CASES))
async def test_device_case_place_route_drc_lvs(tmp_path: Path, case: str, placer: str) -> None:
    text = CASES[case]
    gds, run, m = await build(tmp_path, text, case, placer)
    assert m["unrouted"] == 0 and m["shorts"] == 0
    default = await drc_counts(gds, case, tmp_path, "default")
    maximal = await drc_counts(gds, case, tmp_path, "maximal")
    match = await lvs_match(gds, run / "netlist_lvs.sp", case, tmp_path)
    print(f"[{case} {placer}] DRC default {default or 0} maximal {maximal or 0} LVS {match}")  # noqa: T201
    assert match is True
    assert default == {}
    assert maximal == {}


async def test_multiplier_is_checked_by_lvs(tmp_path: Path) -> None:
    """LVS compares the multiplier: a netlist with another m does not match the layout."""
    gds, run, _ = await build(tmp_path, OTA_M, "ota_m", "rows")
    good = (run / "netlist_lvs.sp").read_text()
    assert "m=4" in good
    bad = run / "wrong_m.sp"
    bad.write_text(good.replace("m=4", "m=3"))
    assert await lvs_match(gds, run / "netlist_lvs.sp", "ota_m", tmp_path) is True
    assert await lvs_match(gds, bad, "ota_m", tmp_path) is False
    gds, run, _ = await build(tmp_path / "r", RC_MIM, "rcm", "rows")
    bad = run / "wrong_r.sp"
    bad.write_text((run / "netlist_lvs.sp").read_text().replace("l=6u", "l=7u"))
    assert await lvs_match(gds, bad, "rcm", tmp_path / "r") is False


async def test_resistor_length_is_the_netlists(tmp_path: Path) -> None:
    """rppd drew 1.33 um for l=5 um with the PCell's default `Calculate=l`: the cell is checked."""
    _, run, _ = await build(tmp_path, RES1, "res1", "rows")
    assert (run / "devices.gds").stat().st_size > 0
    prob = json.loads((run / "problem.json").read_text())["problem"]
    blk = prob["blocks"]["rppd_w1000_l5000"]
    assert {p["name"] for p in blk["pins"]} == {"1", "2", "B"}
    assert blk["height"] > 5000  # 5 um body plus contacts and halos


MOS_NG104 = (
    ".subckt mos_ng104 d g s b\n"
    "XM1 d g s b sg13_lv_nmos w=303.68u l=0.39u ng=104 m=1\n.ends mos_ng104\n"
)


async def test_finger_count_beyond_the_pcell_maximum(tmp_path: Path) -> None:
    """The nmos PCell caps ng at 100: the cell is drawn as parallel PCell instances with all 104
    fingers (exact W, see test_native_exact_w), so there is no finger-count warning."""
    made = await NativeBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=MOS_NG104, name="mos_ng104", top="mos_ng104"),
        ctx(tmp_path, "create"),
    )
    assert made.ok, made.messages
    assert not any("asks for 104 fingers" in m for m in made.messages), made.messages


XM0B = "XM0B d g s b sg13_lv_nmos w={w} l=0.48u ng={ng} m=1"


async def create_cell_drc(tmp: Path, w: str, ng: int, pol: str = "n") -> tuple[Any, dict[str, int]]:
    """Create a one-device netlist (real PCell) and run the KLayout default DRC deck on the
    device cell of devices.gds, before any placement or routing."""
    model = "sg13_lv_nmos" if pol == "n" else "sg13_lv_pmos"
    text = f".subckt one d g s b\nXM0B d g s b {model} w={w} l=0.48u ng={ng} m=1\n.ends one\n"
    made = await NativeBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=text, name="one", top="one"),
        ctx(tmp, "create"),
    )
    if not made.ok:
        return made, {}
    run = Path(str(LayoutRef.model_validate(made.model_dump()["layout"]).run_dir))
    prob = json.loads((run / "problem.json").read_text())["problem"]
    (block,) = prob["blocks"]
    assert not [m for m in made.messages if "spacing violation" in m], made.messages
    return made, await drc_counts(run / "devices.gds", block, tmp, "default")


async def test_finger_wider_than_the_pcell_maximum_fails_loudly(tmp_path: Path) -> None:
    """xm0b of the pilot: 43.2u over ng=4 is 10.8u per finger, above the PCell's 10u maximum
    (it falls back to 0.15u per finger and the extractor reads 0.6u): an error naming the device,
    the netlist W and what the PCell draws, not a drawn-W warning."""
    made, _ = await create_cell_drc(tmp_path, "43.2u", 4)
    assert not made.ok
    msg = made.messages[0]
    assert "XM0B" in msg and "43.2u" in msg and "maximum finger width is 10u" in msg
    assert "raise ng to at least 5" in msg


@pytest.mark.parametrize("pol", ["n", "p"])
@pytest.mark.parametrize(("w", "ng"), [("43.2u", 5), ("43.2u", 6), ("0.6u", 4)])
async def test_cell_draws_the_finger_width_and_is_drc_clean(
    tmp_path: Path, pol: str, w: str, ng: int
) -> None:
    """The cell draws the netlist's finger width (channel width: what the extractor reads) and
    has no DRC violation inside (the 0.15u finger had an M1 spacing violation, M1.b)."""
    made, drc = await create_cell_drc(tmp_path, w, ng, pol)
    assert made.ok, made.messages
    assert not [m for m in made.messages if "PCell draws" in m]
    run = Path(str(LayoutRef.model_validate(made.model_dump()["layout"]).run_dir))
    # the engine measures the channel width of every finger and fails on a material difference:
    # no drawn-W warning means the cell draws the netlist's finger width
    assert (run / "devices.gds").stat().st_size > 0
    assert drc == {}, drc


# ---- resistors longer than the PCell maximum: series segments joined in Metal1 ---------------
# The IHP PCells draw at most `<pcell>_maxL` = 1000 um per body (rppd, rhigh restore their last
# length above it). A longer resistor is n = ceil(l / 1000 um) equal segments, side by side.

LONG_RES = {
    # name: (model, w, l in um, segments)
    "rppd_9038": ("rppd", "0.5u", 9038, 10),
    "rsil_2500": ("rsil", "1u", 2500, 3),
    "rppd_1500": ("rppd", "2u", 1500, 2),
}

# lengths the rppd PCell would round (a fraction of a um from 90 um on): one fractional segment
# of 50 um + the fraction, then whole-um segments. name: (model, w, l in um, segment lengths in um)
FRAC_RES = {
    "rppd_121_9": ("rppd", "0.5u", "121.9", [50.9, 71]),
    "rppd_351_9": ("rppd", "0.5u", "351.9", [50.9, 301]),
    "rppd_1500_5": ("rppd", "0.5u", "1500.5", [50.5, 725, 725]),
}


def long_res_netlist(model: str, w: str, length: int) -> str:
    return f".subckt rlong a b vss\nXR1 a b vss {model} w={w} l={length}u m=1\n.ends rlong\n"


def block_of(run: Path) -> dict[str, Any]:
    prob = json.loads((run / "problem.json").read_text())["problem"]
    (blk,) = prob["blocks"].values()
    return blk  # type: ignore[no-any-return]


@pytest.mark.parametrize("case", list(LONG_RES))
async def test_long_resistor_is_series_segments_drc_clean_and_lvs_matches(
    tmp_path: Path, case: str
) -> None:
    """A resistor above the PCell maximum builds (no body-size error), is DRC clean in the
    default and maximal decks and matches the ORIGINAL one-resistor netlist in LVS."""
    model, w, length, n = LONG_RES[case]
    text = long_res_netlist(model, w, length)
    gds, run, m = await build(tmp_path, text, "rlong", "rows")
    assert m["unrouted"] == 0 and m["shorts"] == 0
    assert (run / "netlist_lvs.sp").read_text().count(f" {model} ") == 1  # one resistor
    blk = block_of(run)
    assert {p["name"] for p in blk["pins"]} == {"1", "2", "B"}
    # n bodies side by side (body width + 1 um gap each), as tall as one segment
    w_nm = round(float(w[:-1]) * 1000)
    assert blk["width"] > n * (w_nm + 1000) - 1000
    assert length * 1000 / n - 10 <= blk["height"] <= length * 1000 / n + 2000
    default = await drc_counts(gds, "rlong", tmp_path, "default")
    maximal = await drc_counts(gds, "rlong", tmp_path, "maximal")
    assert default == {} and maximal == {}
    assert await lvs_match(gds, run / "netlist_lvs.sp", "rlong", tmp_path) is True
    assert abs(extracted_l_um(tmp_path) - length) < 1e-6  # the segments sum to l


async def test_resistor_at_the_pcell_maximum_is_one_body(tmp_path: Path) -> None:
    """l = 1000 um is the PCell's own maximum: one body, the unsegmented geometry."""
    gds, run, _ = await build(tmp_path, long_res_netlist("rppd", "0.5u", 1000), "rlong", "rows")
    blk = block_of(run)
    assert 1000000 < blk["height"] < 1003000 and blk["width"] < 3000
    assert await lvs_match(gds, run / "netlist_lvs.sp", "rlong", tmp_path) is True


def sky_ctx(tmp: Path, name: str) -> BackendContext:
    from aicdo.pdks import load_pdk, pdk_roots_of

    return BackendContext(
        project_root=tmp,
        run_dir=tmp / "runs" / name,
        pdk="sky130A",
        pdk_root=load_pdk("sky130A", PDKS).pdk_root,
        pdk_roots=pdk_roots_of(PDKS),
    )


SKY_M = """.subckt sky_m inp inn out vb vdd vss
XM1 n1 inp tail vss sky130_fd_pr__nfet_01v8 w=2 l=0.5 nf=1 mult=2
XM2 out inn tail vss sky130_fd_pr__nfet_01v8 w=2 l=0.5 nf=1 mult=2
XM3 n1 n1 vdd vdd sky130_fd_pr__pfet_01v8 w=4 l=0.5 nf=1 mult=2
XM4 out n1 vdd vdd sky130_fd_pr__pfet_01v8 w=4 l=0.5 nf=1 mult=2
XM5 tail vb vss vss sky130_fd_pr__nfet_01v8 w=2 l=1 nf=2 mult=4
.ends sky_m
"""


@pytest.mark.skipif(not (PDKS / "sky130A/libs.tech/klayout/drc").is_dir(), reason="sky130A missing")
@pytest.mark.parametrize("placer", ["rows", "anneal"])
async def test_sky130_multiplier_ota_drc_lvs(tmp_path: Path, placer: str) -> None:
    nb, kb = NativeBackend(), KLayoutBackend()
    made = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=SKY_M, name="sky_m", top="sky_m"),
        sky_ctx(tmp_path, "c"),
    )
    assert made.ok, made.messages
    ref = LayoutRef.model_validate(made.model_dump()["layout"])
    placed = await nb.handle(
        "layout.place", PlaceRequest(layout=ref, placer=placer), sky_ctx(tmp_path, "p")
    )
    routed = await nb.handle(
        "layout.route",
        RouteRequest(layout=LayoutRef.model_validate(placed.model_dump()["layout"]), router="maze"),
        sky_ctx(tmp_path, "r"),
    )
    out = routed.model_dump()
    assert out["metrics"]["unrouted"] == 0
    gds = out["layout"]["path"]
    drc = await kb.handle(
        "verify.drc",
        DrcRequest(layout_path=gds, cell="sky_m", out_dir=str(tmp_path / "drc")),
        sky_ctx(tmp_path, "d"),
    )
    lvs = await kb.handle(
        "verify.lvs",
        LvsRequest(
            layout_path=gds,
            cell="sky_m",
            netlist_path=str(Path(str(ref.run_dir)) / "netlist_lvs.sp"),
            out_dir=str(tmp_path / "lvs"),
        ),
        sky_ctx(tmp_path, "l"),
    )  # fmt: skip
    print(f"[sky130 {placer}] DRC {drc.violations} categories {drc.categories} LVS {lvs.match}")  # type: ignore[attr-defined]  # noqa: T201
    assert drc.violations == 0 and lvs.match is True  # type: ignore[attr-defined]


async def test_raise_ng_to_fit_draws_the_wide_finger_with_more_fingers(tmp_path: Path) -> None:
    """xm0b of the pilot with `raise_ng_to_fit`: 43.2u over ng=4 (10.8u per finger) is drawn
    with ng=5 (8.64u per finger), DRC clean, and netlist_lvs.sp carries ng=5 at the same W."""
    import json

    text = (
        ".subckt one d g s b\n"
        "XM0B d g s b sg13_lv_nmos w=43.2u l=0.48u ng=4 m=1\n.ends one\n"
    )
    made = await NativeBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=text, name="one", top="one", options={"raise_ng_to_fit": True}
        ),
        ctx(tmp_path, "create"),
    )
    assert made.ok, made.messages
    assert any(m.startswith("warning:") and "ng=5" in m and "8.64u" in m for m in made.messages)
    assert not [m for m in made.messages if "PCell draws" in m]
    run = Path(str(LayoutRef.model_validate(made.model_dump()["layout"]).run_dir))
    (block,) = json.loads((run / "problem.json").read_text())["problem"]["blocks"]
    assert "_ng5" in block
    assert await drc_counts(run / "devices.gds", block, tmp_path, "default") == {}
    lvs = (run / "netlist_lvs.sp").read_text()
    assert "ng=5" in lvs and "ng=4" not in lvs
    assert "w=43.2u" in lvs or "w=4.32e-05" in lvs
    fc = json.loads((run / "finger_changes.json").read_text())
    assert fc[0]["drawn_ng"] == 5 and fc[0]["netlist_ng"] == 4


def extracted_l_um(tmp: Path) -> float:
    """The resistor length KLayout LVS extracted from the layout (um), read from its netlist."""
    import re

    for f in sorted((tmp / "lvs").rglob("*")):
        if f.is_file() and f.suffix in {".cir", ".spice", ".sp", ".txt"} and "extracted" in f.name:
            m = re.search(r"\bl=([0-9.eE+-]+)", f.read_text())
            if m:
                return float(m.group(1))
    raise AssertionError("no extracted netlist in %s" % (tmp / "lvs"))


@pytest.mark.parametrize("case", list(FRAC_RES))
async def test_rounded_length_is_drawn_exactly_as_series_segments(
    tmp_path: Path, case: str
) -> None:
    """rppd rounds a fractional length of 90 um or more to whole um in the PCell: the resistor is
    a fractional segment plus whole-um segments, each drawn exactly, summing to l exactly; DRC
    clean (default and maximal) and LVS matches the original one-resistor netlist."""
    model, w, length, segs = FRAC_RES[case]
    text = f".subckt rlong a b vss\nXR1 a b vss {model} w={w} l={length}u m=1\n.ends rlong\n"
    gds, run, m = await build(tmp_path, text, "rlong", "rows")
    assert m["unrouted"] == 0 and m["shorts"] == 0
    assert (run / "netlist_lvs.sp").read_text().count(f" {model} ") == 1
    assert abs(sum(segs) - float(length)) < 1e-9
    default = await drc_counts(gds, "rlong", tmp_path, "default")
    maximal = await drc_counts(gds, "rlong", tmp_path, "maximal")
    assert default == {} and maximal == {}
    assert await lvs_match(gds, run / "netlist_lvs.sp", "rlong", tmp_path) is True
    assert abs(extracted_l_um(tmp_path) - float(length)) < 1e-6



# The cells of resistors the PCell draws exactly (whole um, or under 90 um) are the ones of the
# 7f3ed7b code, byte for byte: the digest of every layer's polygons (cells drawn by that code).
HASH_PY = """
import hashlib
import pya
ly = pya.Layout()
ly.read(gds)
for c in ly.each_cell():
    h = hashlib.sha256()
    for li in ly.layer_indexes():
        i = ly.get_info(li)
        polys = sorted(str(p) for p in pya.Region(c.shapes(li)).merged().each())
        h.update(("%d/%d:%s;" % (i.layer, i.datatype, "|".join(polys))).encode())
    print("HASH", c.name, h.hexdigest()[:16])
"""
GOLDEN = {  # (model, w um, l um): digest of the cell drawn by 7f3ed7b
    ("rppd", 0.5, 5.0): "c61d81892bdcfd6d",
    ("rppd", 0.5, 87.975): "08d4b01fb4975761",
    ("rppd", 0.5, 89.99): "dd0d2aa6b4bbd35f",
    ("rppd", 0.5, 90.0): "5d60dd0f28a44a16",
    ("rppd", 0.5, 122.0): "8d99ef9ab6da9457",
    ("rppd", 0.5, 1000.0): "78cf4d7bb9249367",
    ("rppd", 1.0, 9038.0): "a18ec855de71436f",
    ("rppd", 1.0, 2500.0): "88a4f3e6d0dcbe89",
    ("rsil", 0.5, 0.5): "c7c8dcfd7d958b7f",
    ("rsil", 0.5, 999.99): "a11ba8faafddf7e5",
}


def test_exactly_drawn_lengths_are_the_unchanged_cells(tmp_path: Path) -> None:
    import os
    import subprocess

    from aicdo.backends.native.scripts import build_script

    keys = list(GOLDEN)
    devs = [
        {"block": f"c{i}", "kind": "res", "pcell": k[0], "w": k[1] * 1e-6, "l": k[2] * 1e-6,
         "tap": True}
        for i, k in enumerate(keys)
    ]
    params = {"pdk_python": str(PDK_ROOT / "libs.tech/klayout/python"), "tech": "sg13g2",
              "out_gds": str(tmp_path / "d.gds"), "devices": devs, "spacing": {"8:0": 180}}
    (tmp_path / "p.json").write_text(json.dumps(params))
    (tmp_path / "s.py").write_text(build_script("devices"))
    (tmp_path / "h.py").write_text(HASH_PY)
    env = dict(os.environ, KLAYOUT_PATH=str(PDK_ROOT / "libs.tech/klayout"))
    run = ["klayout", "-b", "-r"]
    r = subprocess.run(
        run + [str(tmp_path / "s.py"), "-rd", f"params={tmp_path / 'p.json'}",
               "-rd", f"result={tmp_path / 'r.json'}"],
        env=env, capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr[-800:]
    r = subprocess.run(
        run + [str(tmp_path / "h.py"), "-rd", f"gds={tmp_path / 'd.gds'}"],
        env=env, capture_output=True, text=True,
    )
    got = {ln.split()[1]: ln.split()[2] for ln in r.stdout.splitlines() if ln.startswith("HASH")}
    for i, k in enumerate(keys):
        assert got[f"c{i}"] == GOLDEN[k], k
