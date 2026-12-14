"""Native `sizing` option on IHP SG13G2: circuits with re-fingered NMOS / PMOS, segmented resistors
and MIM capacitor matrices through create, place (rows), route (maze), KLayout DRC (default and
maximal decks) and LVS against the untouched input netlist and netlist_lvs.sp.

Result (KLayout 0.30.12, IHP deck): DRC 0 / 0 on both decks; LVS against netlist_lvs.sp matches;
against the input netlist it matches except for a capacitor matrix, which the deck extracts as
`m` parallel units (w / l of the unit), not as one capacitor of w x l.
"""

from __future__ import annotations

import copy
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

pytestmark = [
    pytest.mark.requires_klayout,
    pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed"),
    pytest.mark.skipif(
        not (PDK_ROOT / "libs.tech/klayout/python/sg13g2_pycell_lib").is_dir(),
        reason="IHP PDK (with the KLayout PCells) not available",
    ),
]

TOP = "sized_mix"
NETLIST = f""".subckt {TOP} vdd vss in1 in2 out1 out2 ra rb c1
XM1 out1 in1 vss vss sg13_lv_nmos w=8u l=0.5u ng=1 m=1
XM2 out2 in2 vdd vdd sg13_lv_pmos w=10u l=0.5u ng=1 m=1
XR1 ra rb vss rppd w=0.5u l=40u m=1
XC1 out1 vss cap_cmim w=10u l=8u m=1
XC2 out2 c1 cap_cmim w=6u l=6u m=1
.ends {TOP}
"""
SIZING: dict[str, Any] = {
    "schema": "aicdo.sizing/1",
    "devices": {
        "XM1": {"kind": "mos", "fingers": 4, "finger_width_um": 2},
        "xm2": {"kind": "mos", "fingers": 3, "finger_width_um": 3.333},  # off-grid W / ng
        "XR1": {"kind": "res", "segments": 3},  # 13.34 + 13.33 + 13.33 um
        "XC1": {"kind": "cap", "matrix": [2, 2]},
        "XC2": {"kind": "cap", "matrix": [1, 1]},
    },
    "source": {"tool": "test", "note": TOP},
}

STRESS_TOP = "sized_stress"
STRESS = f""".subckt {STRESS_TOP} vdd vss a b c d e f g h
XM1 a b vss vss sg13_lv_nmos w=40u l=0.5u ng=2 m=1
XM2 c d vdd vdd sg13_lv_pmos w=240u l=0.5u ng=4 m=1
XM3 e f vss vss sg13_hv_nmos w=187u l=0.45u ng=2 m=1
XR1 a c vss rppd w=1u l=950u m=1
XR2 b d vss rppd w=1u l=250u m=1
XR3 e g vss rsil w=1u l=30u m=1
XR4 f h vss rppd w=1u l=10u m=1
XR5 g h vss rppd w=1u l=60u m=1
XC1 a vss cap_cmim w=12u l=9u m=1
XC2 b vss cap_cmim w=20u l=5u m=1
XC3 c vss cap_cmim w=4u l=12u m=1
XC4 d vss cap_cmim w=30u l=30u m=1
.ends {STRESS_TOP}
"""
STRESS_SIZING: dict[str, Any] = {
    "schema": "aicdo.sizing/1",
    "devices": {
        "XM1": {"kind": "mos", "fingers": 8, "finger_width_um": 5},
        "XM2": {"kind": "mos", "fingers": 120, "finger_width_um": 2},  # above the PCell's 100
        "XM3": {"kind": "mos", "fingers": 38, "finger_width_um": 4.921},
        "XR1": {"kind": "res", "segments": 5},  # 5 x 190 um (whole um, at or above 90 um)
        "XR2": {"kind": "res", "segments": 2},
        "XR3": {"kind": "res", "segments": 4},
        "XR4": {"kind": "res", "segments": 1},
        "XR5": {"kind": "res", "segments": 7},
        "XC1": {"kind": "cap", "matrix": [3, 2]},
        "XC2": {"kind": "cap", "matrix": [1, 3]},
        "XC3": {"kind": "cap", "matrix": [2, 1]},
        "XC4": {"kind": "cap", "matrix": [4, 4]},
    },
}


def ctx(root: Path, name: str) -> BackendContext:
    return BackendContext(
        project_root=root, run_dir=root / "runs" / name, pdk="ihp-sg13g2", pdk_root=str(PDK_ROOT)
    )


async def create(tmp: Path, text: str, top: str, sizing: dict[str, Any] | None) -> Any:
    opts: dict[str, Any] = {}
    if sizing is not None:
        side = tmp / "sizing.json"
        side.write_text(json.dumps(sizing))
        opts["sizing"] = str(side)
    return await NativeBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=text, name=top, top=top, options=opts),
        ctx(tmp, "create"),
    )


async def route(tmp: Path, made: Any) -> Path:
    nb = NativeBackend()
    ref = LayoutRef.model_validate(made.model_dump()["layout"])
    placed = await nb.handle(
        "layout.place", PlaceRequest(layout=ref, placer="rows"), ctx(tmp, "place")
    )
    assert placed.ok, placed.messages
    routed = await nb.handle(
        "layout.route",
        RouteRequest(layout=LayoutRef.model_validate(placed.model_dump()["layout"]), router="maze"),
        ctx(tmp, "route"),
    )
    assert routed.ok, routed.messages
    out = routed.model_dump()
    assert out["metrics"]["unrouted"] == 0 and out["metrics"]["shorts"] == 0
    return Path(out["layout"]["path"])


async def drc(gds: Path, top: str, tmp: Path, variant: str) -> dict[str, int]:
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


async def lvs(gds: Path, netlist: Path, top: str, tmp: Path, tag: str) -> bool | None:
    res = await KLayoutBackend().handle(
        "verify.lvs",
        LvsRequest(
            layout_path=str(gds), cell=top, pdk="ihp-sg13g2", netlist_path=str(netlist),
            out_dir=str(tmp / f"lvs_{tag}"),
        ),
        ctx(tmp, f"lvs_{tag}"),
    )  # fmt: skip
    return res.match  # type: ignore[attr-defined, no-any-return]


def run_dir(made: Any) -> Path:
    return Path(str(LayoutRef.model_validate(made.model_dump()["layout"]).run_dir))


async def test_sized_circuit_pins_record_drc_lvs(tmp_path: Path) -> None:
    made = await create(tmp_path, NETLIST, TOP, SIZING)
    assert made.ok, made.messages
    run = run_dir(made)
    assert any(m.startswith("sizing: 5 device(s) sized from ") and "(sha256 " in m
               for m in made.messages), made.messages  # fmt: skip
    art = [
        a for a in made.model_dump()["artifacts"] if a["metadata"].get("what") == "sizing_applied"
    ]
    assert len(art) == 1 and Path(art[0]["path"]) == run / "sizing_applied.json"
    rec = json.loads((run / "sizing_applied.json").read_text())
    assert rec["sizing"]["source"] == SIZING["source"] and len(rec["sizing"]["sha256"]) == 64
    d = rec["devices"]
    assert (d["XM1"]["requested_fingers"], d["XM1"]["drawn_fingers"]) == (4, 4)
    assert d["XM2"]["drawn_fingers"] == 3 and d["XM2"]["drawn_w_um"] == 10.0
    assert d["XM2"]["pcell_instances"] == [
        {"fingers": 2, "finger_width_um": 3.335}, {"fingers": 1, "finger_width_um": 3.33}
    ]  # fmt: skip
    assert d["XR1"]["segments_nm"] == [13340, 13330, 13330] and d["XR1"]["sum_nm"] == 40000
    assert d["XC1"]["matrix"] == [2, 2] and d["XC1"]["area_rel_diff"] == 0.0
    assert (d["XC1"]["unit_w_um"], d["XC1"]["unit_l_um"]) == (5.0, 4.0)
    # pin / geometry sanity of the cells
    prob = json.loads((run / "problem.json").read_text())["problem"]
    blocks = prob["blocks"]
    cap = blocks["cmim_w10000_l8000_a2x2"]
    assert {p["name"] for p in cap["pins"]} == {"PLUS", "MINUS"}
    assert {s["layer"] for p in cap["pins"] for s in p["shapes"]} == {"Metal5"}
    assert cap["width"] > 10000 and cap["height"] > 8000  # 2 x 2 units of 5 x 4 um plus gaps
    assert {p["name"] for p in blocks["cmim_w6000_l6000"]["pins"]} == {"PLUS", "MINUS"}  # [1, 1]
    assert {p["name"] for p in blocks["rppd_w500_l40000_s3"]["pins"]} == {"1", "2", "B"}
    assert {p["name"] for p in blocks["nmos_w8000_l500_ng4_t"]["pins"]} >= {"D", "G", "S"}
    assert "pmos_w10000_l500_ng3_t" in blocks
    # the netlist is not rewritten; netlist_lvs.sp carries the drawn structure
    assert (run / "netlist.sp").read_text() == NETLIST
    lvs_sp = (run / "netlist_lvs.sp").read_text()
    assert "ng=4" in lvs_sp and "ng=3" in lvs_sp and "w=5u l=4u m=4" in lvs_sp
    assert "w=10u l=8u" not in lvs_sp

    gds = await route(tmp_path, made)
    assert await drc(gds, TOP, tmp_path, "default") == {}
    assert await drc(gds, TOP, tmp_path, "maximal") == {}
    assert await lvs(gds, run / "netlist_lvs.sp", TOP, tmp_path, "lvs_sp") is True
    inp = tmp_path / "input.sp"
    inp.write_text(NETLIST)
    # fingers and series segments are merged by the deck; the 2 x 2 matrix is not
    assert await lvs(gds, inp, TOP, tmp_path, "input") is False


async def test_input_netlist_matches_without_a_capacitor_matrix(tmp_path: Path) -> None:
    sizing = copy.deepcopy(SIZING)
    sizing["devices"]["XC1"] = {"kind": "cap", "matrix": [1, 1]}
    made = await create(tmp_path, NETLIST, TOP, sizing)
    assert made.ok, made.messages
    gds = await route(tmp_path, made)
    inp = tmp_path / "input.sp"
    inp.write_text(NETLIST)
    assert await lvs(gds, inp, TOP, tmp_path, "input") is True
    assert await lvs(gds, run_dir(made) / "netlist_lvs.sp", TOP, tmp_path, "lvs_sp") is True
    assert await drc(gds, TOP, tmp_path, "default") == {}
    assert await drc(gds, TOP, tmp_path, "maximal") == {}


async def test_stress_fingers_segments_matrices(tmp_path: Path) -> None:
    made = await create(tmp_path, STRESS, STRESS_TOP, STRESS_SIZING)
    assert made.ok, made.messages
    run = run_dir(made)
    d = json.loads((run / "sizing_applied.json").read_text())["devices"]
    assert d["XM2"]["drawn_fingers"] == 120 and len(d["XM2"]["pcell_instances"]) == 2
    assert d["XR1"]["segments_nm"] == [190000] * 5
    assert d["XR5"]["sum_nm"] == 60000 and len(d["XR5"]["segments_nm"]) == 7
    assert d["XC4"]["area_drawn_um2"] == 900.0
    gds = await route(tmp_path, made)
    assert await drc(gds, STRESS_TOP, tmp_path, "default") == {}
    assert await drc(gds, STRESS_TOP, tmp_path, "maximal") == {}
    assert await lvs(gds, run / "netlist_lvs.sp", STRESS_TOP, tmp_path, "lvs_sp") is True


async def test_rppd_1925nm_in_2_segments_draws_on_the_5nm_grid(tmp_path: Path) -> None:
    top = "sized_5nm"
    net = f""".subckt {top} ra rb vss
XR1 ra rb vss rppd w=0.5u l=1.925u m=1
.ends {top}
"""
    sizing = {"schema": "aicdo.sizing/1", "devices": {"XR1": {"kind": "res", "segments": 2}}}
    made = await create(tmp_path, net, top, sizing)
    assert made.ok, made.messages
    d = json.loads((run_dir(made) / "sizing_applied.json").read_text())["devices"]
    assert d["XR1"]["segments_nm"] == [965, 960] and d["XR1"]["sum_nm"] == 1925


async def test_errors_name_the_devices_and_no_option_writes_no_record(tmp_path: Path) -> None:
    bad = copy.deepcopy(SIZING)
    bad["devices"]["XQ9"] = {"kind": "res", "segments": 2}
    del bad["devices"]["XC2"]
    res = await create(tmp_path, NETLIST, TOP, bad)
    assert not res.ok
    assert "XQ9" in res.messages[0] and "XC2" in res.messages[0], res.messages
    plain = await create(tmp_path / "p", NETLIST, TOP, None)
    assert plain.ok, plain.messages
    assert not (run_dir(plain) / "sizing_applied.json").exists()
