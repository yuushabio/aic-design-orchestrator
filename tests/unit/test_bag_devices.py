"""BAG "devices" mode: one BAG cell per distinct device, written as a device library.

The plan (grouping, unit conversion, refusals), the BAG specs, the geometry read back from a real
BAG GDS (fixtures in `tests/fixtures/bag/devices`, output of the single-transistor generator), the
library written through `DeviceLibraryBuilder` and the whole op with the BAG run replaced by those
fixtures.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends import bag as bagmod
from aicdo.backends.bag import DEVICES_ALGORITHM, DEVICES_MODE, BagBackend, devices
from aicdo.backends.base import BackendContext
from aicdo.ir import gdsbbox, gdsread
from aicdo.ir.devicelib import DeviceLibrary
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import parse_spice
from aicdo.ir.physical import LayerRef, RoutingLayer, Tech
from aicdo.ops.catalogue import CreateFromNetlistRequest, LayoutRefResult
from aicdo.pdks.model import load_pdk
from tests.unit.test_bag import make_home

FIX = Path(__file__).parent.parent / "fixtures" / "bag" / "devices"
PDK = "ihp-sg13g2"
#: the fixtures are BAG's cells of the untied device (D, G, S, B pins); the cell of a device whose
#: source is on its bulk net has the same name plus `devices.TIED_SUFFIX` and no `B` pin
NMOS, PMOS = "bag_nmos_w800_l130_ng2", "bag_pmos_w1200_l130_ng2"
NMOS_T, PMOS_T = NMOS + devices.TIED_SUFFIX, PMOS + devices.TIED_SUFFIX
RunResult = tuple[int, str, Path]  # what BagBackend._gen_cell returns

INV = """\
.subckt inv in out VDD VSS
XN out in VSS VSS sg13_lv_nmos w=0.8u l=0.13u ng=2 m=1
XP out in VDD VDD sg13_lv_pmos w=1.2u l=0.13u ng=2 m=1
.ends
"""

#: two identical NMOS, a differently sized one, one PMOS
OTA = """\
.subckt ota inp inn out VDD VSS
XT tail vb VSS VSS sg13_lv_nmos w=1.6u l=0.13u ng=4 m=1
XA d1 inp tail VSS sg13_lv_nmos w=1.6u l=0.13u ng=4 m=1
XB out inn tail VSS sg13_lv_nmos w=1.6u l=0.13u ng=4 m=1
XC d1 d1 VDD VDD sg13_lv_pmos w=2.4u l=0.13u ng=4 m=1
XD out d1 VDD VDD sg13_lv_nmos w=0.6u l=0.13u ng=1 m=1
.ends
"""


def fixture_cell(cell: str, out_dir: Path) -> tuple[Path, Path]:
    """The fixture GDS and box of `cell` (BAG's cell of the untied device) copied to `out_dir`
    under `cell`'s name: a tied cell is the fixture of the same name without `TIED_SUFFIX`."""
    from aicdo.ir import gdslib

    base = cell.removesuffix(devices.TIED_SUFFIX)
    out_dir.mkdir(parents=True, exist_ok=True)
    gds, box = out_dir / f"{cell}.gds", out_dir / f"{cell}.box.json"
    recs = gdslib._records((FIX / f"{base}.gds").read_bytes())
    top = base.encode()
    name = cell.encode() + (b"\0" if len(cell) % 2 else b"")
    renamed = [
        (rt, dt, name if (rt, body.rstrip(b"\0")) == (gdslib._STRNAME, top) else body)
        for rt, dt, body in recs
    ]
    gds.write_bytes(b"".join(gdslib._rec(*r) for r in renamed))
    shutil.copy(FIX / f"{base}.box.json", box)
    return gds, box


def tech() -> Tech:
    def layer(name: str, gds: int, direction: str) -> RoutingLayer:
        return RoutingLayer(
            name=name, gds_layer=gds, direction=direction, pitch=480, track_pitch=480,
            width=200, spacing=210,
        )  # fmt: skip

    return Tech(
        name=PDK, dbu_per_um=1000,
        layers=[layer("Metal1", 8, "horizontal"), layer("Metal2", 10, "vertical"),
                layer("Metal3", 30, "horizontal")],
        boundary_layer=LayerRef(name="prBoundary", gds_layer=189, gds_datatype=0),
    )  # fmt: skip


# ---------------------------------------------------------------------- the plan


def test_identical_devices_share_one_cell() -> None:
    plan = devices.plan_devices(OTA, PDK)
    assert set(plan.groups) == {
        "bag_nmos_w1600_l130_ng4_sb",  # XT: S = B = VSS
        "bag_nmos_w1600_l130_ng4",  # XA, XB: S = tail, B = VSS (two pins)
        "bag_pmos_w2400_l130_ng4_sb", "bag_nmos_w600_l130_ng1_sb",
    }  # fmt: skip
    g = plan.groups["bag_nmos_w1600_l130_ng4"]
    assert [i.name for i in g.instances] == ["XA", "XB"] and not g.tied
    assert g.pins == ["D", "G", "S", "B"]
    assert g.instances[0].nets == {"D": "d1", "G": "inp", "S": "tail", "B": "VSS"}
    t = plan.groups["bag_nmos_w1600_l130_ng4_sb"]
    assert [i.name for i in t.instances] == ["XT"] and t.tied and t.pins == ["D", "G", "S"]
    assert t.instances[0].nets == {"D": "tail", "G": "vb", "S": "VSS"}  # no B: S is the bulk
    assert plan.ports == ["inp", "inn", "out", "VDD", "VSS"] and plan.cell == "ota"
    assert plan.warnings == []


def test_source_on_the_bulk_net_is_tied_only_with_a_tap() -> None:
    """S = B (XT, the loads, the inverter) is one pin S; S != B keeps S and B; no taps, no tie."""
    plan = devices.plan_devices(OTA, PDK)
    assert {g.block: (g.tied, g.pins) for g in plan.groups.values()} == {
        "bag_nmos_w1600_l130_ng4_sb": (True, ["D", "G", "S"]),
        "bag_nmos_w1600_l130_ng4": (False, ["D", "G", "S", "B"]),
        "bag_pmos_w2400_l130_ng4_sb": (True, ["D", "G", "S"]),
        "bag_nmos_w600_l130_ng1_sb": (True, ["D", "G", "S"]),
    }
    none = devices.plan_devices(OTA, PDK, taps="none")
    assert not any(g.tied for g in none.groups.values())
    assert all(g.pins == ["D", "G", "S"] for g in none.groups.values())  # B is unlaid
    assert set(none.groups) == {
        "bag_nmos_w1600_l130_ng4", "bag_pmos_w2400_l130_ng4", "bag_nmos_w600_l130_ng1"
    }


def test_units_total_w_to_finger_width_and_seg() -> None:
    g = devices.plan_devices(INV, PDK).groups[NMOS_T]
    # w is the total: 0.8 um over 2 fingers is 400 nm per finger = 80 units of 5 nm
    assert (g.ng, g.w_units, g.l_units) == (2, 80, 26)
    assert (g.w_total_nm, g.l_nm, g.polarity, g.model) == (800, 130, "nmos", "sg13_lv_nmos")
    p = devices.plan_devices(INV, PDK).groups[PMOS_T]
    assert (p.ng, p.w_units, p.polarity) == (2, 120, "pmos")


def test_bag_cdl_is_converted_first() -> None:
    """A BAG netlist (primitive wrapper subckts, `w = nf * w`) gives the same cells."""
    cdl = (FIX / "inv_analog.cdl").read_text()
    plan = devices.plan_devices(cdl, PDK)
    assert set(plan.groups) == {NMOS_T, PMOS_T}
    assert plan.cell == "inv_analog"
    sp = devices.plan_devices((FIX / "inv_analog.sp").read_text(), PDK)
    assert {k: [i.nets for i in g.instances] for k, g in plan.groups.items()} == {
        k: [i.nets for i in g.instances] for k, g in sp.groups.items()
    }


def test_other_gate_length_is_an_error_naming_the_device() -> None:
    text = INV.replace(
        "XP out in VDD VDD sg13_lv_pmos w=1.2u l=0.13u",
        "XP out in VDD VDD sg13_lv_pmos w=1.2u l=0.2u",
    )
    with pytest.raises(devices.DevicesError) as exc:
        devices.plan_devices(text, PDK)
    msg = str(exc.value)
    assert "XP" in msg and "0.2u" in msg and "lch 26" in msg and "snap_l" in msg


def test_snap_l_warns_per_device_and_draws_the_drawn_length() -> None:
    text = INV.replace(
        "XN out in VSS VSS sg13_lv_nmos w=0.8u l=0.13u",
        "XN out in VSS VSS sg13_lv_nmos w=0.8u l=0.15u",
    ).replace(
        "XP out in VDD VDD sg13_lv_pmos w=1.2u l=0.13u",
        "XP out in VDD VDD sg13_lv_pmos w=1.2u l=0.5u",
    )
    plan = devices.plan_devices(text, PDK, snap_l=True)
    warns = [w for w in plan.warnings if "snapped to the drawn" in w]
    assert len(warns) == 2 and all(w.startswith("warning: ") for w in warns)
    assert "XN" in warns[0] and "XP" in warns[1]
    assert {g.l_nm for g in plan.groups.values()} == {130}
    lvs = parse_spice(plan.lvs_text(load_pdk(PDK).device_cards))
    assert all(abs(float(d.params["l"]) - 0.13e-6) < 1e-12 for d in lvs.subckts[0].devices)


def test_width_quantisation_warns_per_device_and_lvs_uses_the_drawn_width() -> None:
    # 0.83 um over 2 fingers = 415 nm per finger: on the 5 nm grid; 0.81 um = 405 nm: on it too;
    # 0.82 um over 3 fingers = 273.3 nm per finger -> 275 nm (total 0.825 um)
    text = """\
.subckt q a b c VSS
X1 a b VSS VSS sg13_lv_nmos w=0.83u l=0.13u ng=2 m=1
X2 a b VSS VSS sg13_lv_nmos w=0.82u l=0.13u ng=3 m=1
X3 c b VSS VSS sg13_lv_nmos w=0.4u l=0.13u ng=1 m=1
.ends
"""
    plan = devices.plan_devices(text, PDK)
    warns = [w for w in plan.warnings if "snapped" in w]
    assert len(warns) == 1 and warns[0].startswith("warning: X2") and "0.825u" in warns[0]
    assert "bag_nmos_w825_l130_ng3_sb" in plan.groups
    lvs = parse_spice(plan.lvs_text(load_pdk(PDK).device_cards)).subckts[0]
    assert {d.name: round(float(d.params["w"]) * 1e9) for d in lvs.devices} == {
        "M1": 830, "M2": 825, "M3": 400
    }  # fmt: skip


@pytest.mark.parametrize(
    ("card", "name"),
    [
        ("XR1 a b VSS rsil w=0.5u l=2u m=1", "XR1 (rsil)"),
        ("R2 a b 1k", "R2"),
        ("C1 a b 1p", "C1"),
        ("XH a b VSS VSS sg13_hv_nmos w=1u l=0.45u ng=1 m=1", "XH (sg13_hv_nmos)"),
    ],
)
def test_resistors_capacitors_and_hv_devices_are_refused(card: str, name: str) -> None:
    text = f".subckt r a b VSS\nXM a b VSS VSS sg13_lv_nmos w=1u l=0.13u ng=1 m=1\n{card}\n.ends\n"
    with pytest.raises(devices.DevicesError) as exc:
        devices.plan_devices(text, PDK)
    msg = str(exc.value)
    assert name in msg and "Use a backend that draws them" in msg and "native" in msg
    assert "XM" not in msg  # the drawable transistor is not blamed


def test_refusal_names_every_undrawable_device() -> None:
    text = (
        ".subckt r a b\nXR1 a b VSS rsil w=0.5u l=2u m=1\nC1 a b 1p\n"
        "XM a b VSS VSS sg13_lv_nmos w=1u l=0.13u ng=1 m=1\n.ends\n"
    )
    with pytest.raises(devices.DevicesError) as exc:
        devices.plan_devices(text, PDK)
    assert "XR1 (rsil)" in str(exc.value) and "C1" in str(exc.value)


def test_multiplier_is_refused_and_sky130_is_not_ihp() -> None:
    with pytest.raises(devices.DevicesError, match="multiplier m=2"):
        devices.plan_devices(INV.replace("ng=2 m=1", "ng=2 m=2", 1), PDK)
    with pytest.raises(devices.DevicesError, match="IHP SG13G2"):
        devices.plan_devices(INV, "sky130A")


# ---------------------------------------------------------------------- BAG specs


def test_cell_specs_of_an_nmos_and_a_pmos(tmp_path: Path) -> None:
    plan = devices.plan_devices(INV, PDK)
    n = devices.cell_specs(plan.groups[NMOS_T], tmp_path, "AICDO_X")
    assert n["impl_cell"] == NMOS_T and n["lay_class"].endswith("MOSDeviceWrapper")
    assert n["params"]["cls_name"].endswith("NMOSDeviceCore") and n["params"]["draw_taps"] is True
    assert n["params"]["taps"] == "one"  # the default
    # source = bulk (XN): the source is the rail the taps join, one pin S
    assert (n["params"]["bulk"], n["params"]["rail_in_core"]) == ("S", True)
    assert n["params"]["box_file"] == str(tmp_path / f"{NMOS_T}.box.json")
    inner = n["params"]["params"]
    assert inner["tie_source"] is True and inner["seg"] == 2 and inner["pinfo"]["lch"] == 26
    row = inner["pinfo"]["row_specs"][0]
    assert (row["mos_type"], row["width"]) == ("nch", 80)
    assert row["bot_wires"] == ["sup", "sig"] and row["top_wires"] == ["sig"]  # one ds wire
    p = devices.cell_specs(plan.groups[PMOS_T], tmp_path, "AICDO_X")
    prow = p["params"]["params"]["pinfo"]["row_specs"][0]
    assert (prow["mos_type"], prow["width"], prow["top_wires"]) == ("pch", 120, ["sig", "sup"])
    assert "lay_class" in bagmod.dump_specs(n)  # the specs dump as YAML for BAG


def rows_of(plan: devices.DevicePlan, block: str, tmp_path: Path) -> dict[str, Any]:
    spec = devices.cell_specs(plan.groups[block], tmp_path, "AICDO_X")
    row: dict[str, Any] = spec["params"]["params"]["pinfo"]["row_specs"][0]
    return row


def test_row_width_is_the_devices_own_finger_width(tmp_path: Path) -> None:
    plan = devices.plan_devices(INV, PDK)
    assert rows_of(plan, NMOS_T, tmp_path)["width"] == 80  # 0.4 um per finger, 5 nm units
    assert rows_of(plan, PMOS_T, tmp_path)["width"] == 120
    ota = devices.plan_devices(OTA, PDK)
    widths = {g.block: rows_of(ota, g.block, tmp_path)["width"] for g in ota.groups.values()}
    # per finger: 1.6/4 um (tied XT, untied XA / XB), 2.4/4 and 0.6/1 um
    assert sorted(widths.values()) == [80, 80, 120, 120]


def test_taps_modes_set_the_row_tracks(tmp_path: Path) -> None:
    for taps, rail in (("both", True), ("one", True), ("none", False)):
        plan = devices.plan_devices(INV, PDK, taps=taps)
        # with taps=none nothing is tied: the cell keeps S and B as they are (B unlaid)
        nm, pm = (NMOS_T, PMOS_T) if taps != "none" else (NMOS, PMOS)
        n, p = rows_of(plan, nm, tmp_path), rows_of(plan, pm, tmp_path)
        assert ("sup" in n["bot_wires"]) is rail and ("sup" in p["top_wires"]) is rail
        spec = devices.cell_specs(plan.groups[nm], tmp_path, "AICDO_X")
        assert spec["params"]["taps"] == taps
        assert spec["params"]["params"]["tie_source"] is (taps != "none")
    assert devices.DEFAULT_TAPS == "one"
    assert devices.plan_devices(INV, PDK).groups[NMOS_T].taps == "one"


def test_unknown_taps_mode_is_an_error() -> None:
    with pytest.raises(devices.DevicesError, match="taps='both,'"):
        devices.plan_devices(INV, PDK, taps="both,")


def test_one_tap_becomes_both_for_a_wide_device_with_a_note() -> None:
    wide = INV.replace("ng=2", "ng=8").replace("w=0.8u", "w=3.2u").replace("w=1.2u", "w=4.8u")
    plan = devices.plan_devices(wide, PDK, taps="one")
    assert {g.taps for g in plan.groups.values()} == {"both"}
    assert any("taps on both sides" in w and "note:" in w for w in plan.warnings)
    narrow = devices.plan_devices(INV, PDK, taps="one")
    assert {g.taps for g in narrow.groups.values()} == {"one"}
    assert not [w for w in narrow.warnings if "both sides" in w]
    assert devices.cell_taps("both", 1) == "both" and devices.cell_taps("none", 20) == "none"


def test_tap_side_reaches_the_cell_specs(tmp_path: Path) -> None:
    assert devices.resolve_taps(None, None) == ("one", "right", True)
    assert devices.resolve_taps(None, "left") == ("one", "left", False)
    assert devices.resolve_taps(None, "both") == ("both", "right", True)
    assert devices.resolve_taps("one", "both")[0] == "both"
    with pytest.raises(devices.DevicesError, match="tap_side"):
        devices.resolve_taps(None, "up")
    for side in ("left", "right"):
        plan = devices.plan_devices(INV, PDK, tap_side=side)
        for g in plan.groups.values():
            spec = devices.cell_specs(g, tmp_path, "AICDO_X")
            assert spec["params"]["tap_side"] == side
    # a side that was asked for is kept for a wide device, no widening to both columns
    wide = INV.replace("ng=2", "ng=8").replace("w=0.8u", "w=3.2u").replace("w=1.2u", "w=4.8u")
    plan = devices.plan_devices(wide, PDK, tap_side="left", widen_taps=False)
    assert {g.taps for g in plan.groups.values()} == {"one"}


def test_taps_none_warns_that_the_bulk_comes_from_the_neighbours() -> None:
    plan = devices.plan_devices(INV, PDK, taps="none")
    text = "\n".join(plan.warnings)
    assert "warning: taps=none" in text and "neighbouring cells" in text
    assert not [w for w in devices.plan_devices(INV, PDK).warnings if "taps=none" in w]


# ---------------------------------------------------------------------- geometry of a BAG cell


def read(
    name: str, tmp_path: Path, margin: int = 310, pins: list[str] | None = None
) -> devices.CellGeometry:
    gds, box = fixture_cell(name, tmp_path / "src")
    return devices.read_cell(
        gds, name, tech(), tmp_path / f"{name}.flat.gds", box, margin,
        pin_names=pins or devices.PIN_ORDER,
    )  # fmt: skip


def test_read_cell_pins_box_and_flat_cell(tmp_path: Path) -> None:
    g = read(NMOS, tmp_path)
    # BAG's box 6120 x 2940 plus the margin on every side
    assert (g.width, g.height) == (6120 + 620, 2940 + 620)
    assert [p.name for p in g.pins] == ["D", "G", "S", "B"]
    for p in g.pins:
        assert len(p.shapes) == 1
        r = p.shapes[0].rect
        assert r.x1 >= 310 and r.y1 >= 310 and r.x2 <= g.width and r.y2 <= g.height
        if p.name == "B":  # the bulk rail: a thin Metal2 wire across the cell
            assert p.shapes[0].layer == "Metal2" and r.width > 4000 and r.height == 200
        else:  # one Metal3 strap per terminal, longer than a router's pad plus its track pitch
            assert p.shapes[0].layer == "Metal3" and (r.width, r.height) == (200, 1200)
    assert g.obstructions and all(o.layer in {"Metal1", "Metal2", "Metal3"} for o in g.obstructions)
    # no obstruction sits inside a pin (a via pad of the strap is the pin)
    for o in g.obstructions:
        for p in g.pins:
            for s in p.shapes:
                inside = (
                    s.layer == o.layer and s.rect.x1 <= o.rect.x1 and o.rect.x2 <= s.rect.x2
                    and s.rect.y1 <= o.rect.y1 and o.rect.y2 <= s.rect.y2
                )  # fmt: skip
                assert not inside
    # one flat cell (no references), no text, no pin-purpose polygons
    flat = gdsread.read_gds(g.gds)
    assert list(flat.cells) == [NMOS]
    assert all(e.kind not in ("sref", "aref", "text") for e in flat.cells[NMOS])
    assert (10, 25) not in {(e.layer, e.datatype) for e in flat.cells[NMOS]}
    assert gdsbbox.cell_bboxes(g.gds)[NMOS][0] >= 310  # moved in by the margin


def test_pmos_bulk_pin_is_on_the_top_and_nmos_on_the_bottom(tmp_path: Path) -> None:
    n, p = read(NMOS, tmp_path), read(PMOS, tmp_path)
    nb = next(x for x in n.pins if x.name == "B").shapes[0].rect
    pb = next(x for x in p.pins if x.name == "B").shapes[0].rect
    assert nb.cy2 < n.height  # the NMOS substrate rail is in the lower half
    assert pb.y1 > p.height // 2  # the N-well rail in the upper half


def test_read_cell_errors(tmp_path: Path) -> None:
    from aicdo.ir.devicelib_builder import LibraryBuildError

    with pytest.raises(LibraryBuildError, match="no box file"):
        devices.read_cell(FIX / f"{NMOS}.gds", NMOS, tech(), tmp_path / "x.gds")
    with pytest.raises(LibraryBuildError, match="no cell nope"):
        devices.read_cell(
            FIX / f"{NMOS}.gds", "nope", tech(), tmp_path / "x.gds", FIX / f"{NMOS}.box.json"
        )
    small = tmp_path / "small.json"
    small.write_text(json.dumps({"xl": 0, "yl": 0, "xh": 100, "yh": 100}))
    with pytest.raises(LibraryBuildError, match="outside the cell box"):
        devices.read_cell(FIX / f"{NMOS}.gds", NMOS, tech(), tmp_path / "x.gds", small)
    off = tmp_path / "off.json"
    off.write_text(json.dumps({"xl": 5, "yl": 0, "xh": 9000, "yh": 9000}))
    with pytest.raises(LibraryBuildError, match="not the origin"):
        devices.read_cell(FIX / f"{NMOS}.gds", NMOS, tech(), tmp_path / "x.gds", off)


# ---------------------------------------------------------------------- margins


def extents() -> dict[str, devices.CellExtent]:
    return {
        k: devices.cell_extent(FIX / f"{k}.gds", k, FIX / f"{k}.box.json", tech())
        for k in (NMOS, PMOS)
    }


def test_cell_extent_is_the_distance_of_each_layer_to_bags_box() -> None:
    n, p = extents()[NMOS], extents()[PMOS]
    assert (n.width, n.height) == (6120, 2940) and (p.width, p.height) == (6120, 2520)
    assert p.reach[31] == (0, 0)  # the N-well runs to the box edge
    assert 31 not in n.reach  # an NMOS cell has no well
    assert n.reach[14][0] == 510 and n.reach[1][0] == 870  # pSD / Activ stay inside


def test_margins_are_half_the_well_space_for_pmos_and_trimmed_for_nmos() -> None:
    m = devices.derive_margins(extents(), PDK)
    assert m[PMOS] == (310, 310)  # half of the 0.62 um N-well space on every side
    assert m[NMOS][0] < 0 and m[NMOS][1] <= 0  # nothing near its box edge: trimmed, not padded


def test_margins_keep_every_spacing_for_every_pair_of_cells() -> None:
    ex = extents()
    m = devices.derive_margins(ex, PDK)
    rules = devices.ABUT_RULES[PDK]
    for a, ca in ex.items():
        for b, cb in ex.items():
            for (l1, l2), spacing in rules.items():
                for la, lb in ((l1, l2), (l2, l1)):
                    if la in ca.reach and lb in cb.reach:
                        for ax in (0, 1):
                            gap = ca.reach[la][ax] + cb.reach[lb][ax] + m[a][ax] + m[b][ax]
                            assert gap >= spacing, (a, b, la, lb, ax)
    for name, c in ex.items():
        for ax in (0, 1):  # no shape pokes out of the box
            assert m[name][ax] >= -min(r[ax] for r in c.reach.values())
            assert m[name][ax] % devices.MARGIN_GRID_NM == 0


def test_margin_of_a_synthetic_pair_is_the_rule_split_between_the_cells() -> None:
    rules = devices.ABUT_RULES[PDK]
    assert rules[(31, 31)] == 620 and rules[(14, 14)] == 310
    # two well cells at the box edge need 0.62 um between them: 0.31 um each
    well = devices.CellExtent(2000, 2000, {31: (0, 0), 8: (400, 400)})
    assert devices.derive_margins({"a": well, "b": well}, PDK) == {"a": (310, 310), "b": (310, 310)}
    # shapes 0.5 um inside of the box on a layer with a 0.18 um space: the box may shrink until
    # the shapes of two cells are 0.18 um apart (-0.41 um each: (0.18 - 0.5 - 0.5) / 2)
    far = devices.CellExtent(2000, 2000, {8: (500, 500)})
    assert devices.derive_margins({"a": far}, PDK) == {"a": (-410, -410)}
    # a cell whose shapes touch its box needs the rule's half on that layer
    near = devices.CellExtent(2000, 2000, {10: (0, 100)})
    assert devices.derive_margins({"a": near}, PDK) == {"a": (110, 10)}


def test_read_cell_takes_a_margin_per_axis_and_a_negative_one(tmp_path: Path) -> None:
    g = devices.read_cell(
        FIX / f"{NMOS}.gds", NMOS, tech(), tmp_path / "a.gds", FIX / f"{NMOS}.box.json",
        (-280, -30),
    )  # fmt: skip
    assert (g.width, g.height) == (6120 - 560, 2940 - 60)
    for p in g.pins:
        r = p.shapes[0].rect
        assert r.x1 >= 0 and r.y1 >= 0 and r.x2 <= g.width and r.y2 <= g.height


# ---------------------------------------------------------------------- the library


def build(
    tmp_path: Path, netlist: str = INV
) -> tuple[DeviceLibrary, list[str], devices.DevicePlan, Path]:
    plan = devices.plan_devices(netlist, PDK)
    (tmp_path / "cells").mkdir()
    cells = {
        k: read(k, tmp_path / "cells", pins=plan.groups[k].pins) for k in plan.groups
    }
    run = tmp_path / "lib"
    lvs = plan.lvs_text(load_pdk(PDK).device_cards)
    lib, msgs = devices.write_library(plan, cells, run, pdk=PDK, tech=tech(), lvs_text=lvs)
    return lib, msgs, plan, run


def test_preview_shows_all_five_instances_of_two_masters(tmp_path: Path) -> None:
    card = next(line for line in INV.splitlines() if line.startswith("XN "))
    extra = "\n".join(card.replace("XN ", f"XN{i} ", 1) for i in range(3))
    lib, _, plan, run = build(tmp_path, INV.replace(".ends", extra + "\n.ends", 1))
    preview = gdsread.read_gds(run / "devices_preview.gds")
    refs = [e for e in preview.cells[f"{plan.cell}_devices"] if e.kind == "sref"]
    assert len(refs) == lib.instance_count == 5
    assert len(lib.devices) == 2
    assert len({e.xy[0] for e in refs}) == 5


def test_library_contents_through_the_builder(tmp_path: Path) -> None:
    lib, msgs, plan, run = build(tmp_path)
    assert msgs == []
    assert lib.producer == "bag" and lib.pdk == PDK and lib.cell == "inv"
    assert {d.cell for d in lib.devices} == {NMOS_T, PMOS_T} and lib.instance_count == 2
    n = next(d for d in lib.devices if d.cell == NMOS_T)
    # S = B = VSS in the netlist: the cell has one pin S, the library has no B
    assert n.pins == ["D", "G", "S"] and n.model == "sg13_lv_nmos"
    assert n.instances == {"XN": {"D": "out", "G": "in", "S": "VSS"}}
    assert n.params["ng"] == 2 and abs(n.params["w"] - 0.8e-6) < 1e-12
    for name in ("devices.gds", "devices_pins.gds", "problem.json", "netlist_lvs.sp",
                 "netlist.sp", "device_lib.json", "devices_preview.gds"):  # fmt: skip
        assert (run / name).is_file(), name
    assert lib.pin_gds == "devices_pins.gds" and lib.preview == "devices_preview.gds"
    # abstracts with pins and box
    prob = DeviceLibrary.load(run / "device_lib.json").load_problem()
    blk = prob.blocks[NMOS_T]
    assert (blk.width, blk.height) == (6740, 3560) and blk.cell == NMOS_T
    assert [p.name for p in blk.pins] == ["D", "G", "S"] and blk.obstructions
    assert {n.name: sorted(f"{r.instance}.{r.pin}" for r in n.pins) for n in prob.nets} == {
        "out": ["XN.D", "XP.D"], "in": ["XN.G", "XP.G"],
        "VSS": ["XN.S"], "VDD": ["XP.S"],
    }  # fmt: skip
    # the LVS netlist: standard IHP form, M cards, total w, drawn l
    nl = parse_spice((run / "netlist_lvs.sp").read_text()).subckts[0]
    assert [d.name for d in nl.devices] == ["MN", "MP"]
    assert all(d.model in ("sg13_lv_nmos", "sg13_lv_pmos") for d in nl.devices)
    # devices.gds: flat device cells with the boundary; pin labels only in devices_pins.gds
    boxes = gdsbbox.cell_bboxes(run / "devices.gds")
    assert set(boxes) >= {NMOS_T, PMOS_T}
    plain = gdsread.read_gds(run / "devices.gds")
    labelled = gdsread.read_gds(run / "devices_pins.gds")
    assert not [e for e in plain.cells[NMOS_T] if e.kind == "text"]
    assert sorted(e.text for e in labelled.cells[NMOS_T] if e.kind == "text") == ["D", "G", "S"]
    # the preview shows the distinct cells side by side
    prev = gdsread.read_gds(run / "devices_preview.gds")
    top = prev.cells["inv_devices"]
    assert sorted(e.sname for e in top if e.kind == "sref") == sorted([NMOS_T, PMOS_T])
    xs = sorted(e.xy[0][0] for e in top if e.kind == "sref")
    assert xs[0] == 0 and xs[1] >= 6740  # side by side, not stacked
    # the consumer's view: one-device subcircuits with the ports D G S, the bulk of the card on S
    subs = lib.device_subckts()
    assert [s.ports for s in subs.subckts] == [["D", "G", "S"]] * 2
    assert all(s.devices[0].terminals == ["D", "G", "S", "S"] for s in subs.subckts)


# ---------------------------------------------------------------------- the op


class FakeBag:
    """Stands in for gen_cell.py: puts the fixture GDS and box of the cell where BAG writes."""

    def __init__(self) -> None:
        self.cells: list[str] = []

    async def __call__(self, self_: Any, *args: Any) -> RunResult:
        _home, specs_path, flags, work, _ctx, log_name, tech = args
        specs = bagmod.load_specs(specs_path)
        cell = specs["impl_cell"]
        self.cells.append(cell)
        assert flags == ("-raw",) and tech == "ihp"
        assert specs["lay_class"].endswith("MOSDeviceWrapper")
        out = Path(specs["root_dir"])
        fixture_cell(cell, out)
        log = work / log_name
        log.write_text("ok")
        return 0, "ok", log


@pytest.fixture
def fake_bag(monkeypatch: pytest.MonkeyPatch) -> FakeBag:
    fb = FakeBag()

    async def run(self: BagBackend, *a: Any) -> RunResult:
        return await fb(self, *a)

    monkeypatch.setattr(BagBackend, "_gen_cell", run)
    monkeypatch.setattr(BagBackend, "_tech_model", lambda self, ctx, pdk: tech())
    return fb


def ihp_ctx(tmp_path: Path) -> BackendContext:
    home = make_home(tmp_path)
    (home / "ws_ihp").mkdir()
    (tmp_path / "run").mkdir(exist_ok=True)
    return BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run", pdk=PDK,
        settings={"bag_home": str(home)},
    )  # fmt: skip


async def test_create_in_devices_mode_writes_the_library(tmp_path: Path, fake_bag: FakeBag) -> None:
    req = CreateFromNetlistRequest(
        netlist_text=INV, name="inv", options={"mode": DEVICES_MODE, "pdk": PDK}
    )
    res = await BagBackend().handle("layout.create_from_netlist", req, ihp_ctx(tmp_path))
    assert isinstance(res, LayoutRefResult) and res.ok, res.messages
    assert sorted(fake_bag.cells) == sorted([NMOS_T, PMOS_T])
    ref = res.layout
    assert isinstance(ref, LayoutRef) and ref.backend == "bag" and ref.kind == "gds"
    assert ref.device_lib and Path(ref.device_lib).is_file()
    assert ref.cell == "inv_devices" and Path(str(ref.path)).name == "devices_preview.gds"
    lib = DeviceLibrary.load(ref.device_lib)
    lib.check()
    assert lib.producer == "bag" and lib.instance_count == 2
    text = "\n".join(res.messages)
    assert "2 separate instances using 2 BAG cell masters" in text
    assert "place and route them with another backend" in text
    kinds = {a.path.rsplit("/", 1)[-1] for a in res.artifacts}
    assert {"device_lib.json", "problem.json", "netlist_lvs.sp", "devices.gds"} <= kinds


async def test_devices_mode_carries_snap_warnings_into_the_result(
    tmp_path: Path, fake_bag: FakeBag
) -> None:
    text = INV.replace(
        "XN out in VSS VSS sg13_lv_nmos w=0.8u l=0.13u",
        "XN out in VSS VSS sg13_lv_nmos w=0.8u l=0.15u",
    )
    ctx = ihp_ctx(tmp_path)
    bad = await BagBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=text, name="inv", options={"mode": "devices"}),
        ctx,
    )
    assert not bad.ok and "XN" in bad.messages[0] and "snap_l" in bad.messages[0]
    assert fake_bag.cells == []  # refused before BAG ran
    ok = await BagBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=text, name="inv", options={"mode": "devices", "snap_l": True}
        ),
        ctx,
    )
    assert ok.ok and any(m.startswith("warning: XN") for m in ok.messages)


async def test_devices_mode_refuses_resistors_with_a_pointer(
    tmp_path: Path, fake_bag: FakeBag
) -> None:
    text = INV.replace(".ends", "XR1 in out VSS rsil w=0.5u l=2u m=1\n.ends")
    res = await BagBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=text, name="inv", options={"mode": "devices"}),
        ihp_ctx(tmp_path),
    )
    assert not res.ok and "XR1 (rsil)" in res.messages[0]
    assert "Use a backend that draws them" in res.messages[0] and fake_bag.cells == []


async def test_devices_mode_is_ihp_only_and_unknown_modes_fail(tmp_path: Path) -> None:
    ctx = ihp_ctx(tmp_path)
    sky = await BagBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=INV, name="inv", options={"mode": "devices", "pdk": "sky130A"}
        ),
        BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", settings=ctx.settings),
    )
    assert not sky.ok and "IHP" in sky.messages[0]
    odd = await BagBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=INV, name="inv", options={"mode": "wires"}),
        ctx,
    )
    assert not odd.ok and "unknown options.mode" in odd.messages[0]


async def test_a_failed_bag_run_names_the_cell_and_devices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def failing(self: BagBackend, *args: Any) -> RunResult:
        return 1, "Traceback\nValueError: width below the minimum", args[3] / args[5]

    monkeypatch.setattr(BagBackend, "_gen_cell", failing)
    monkeypatch.setattr(BagBackend, "_tech_model", lambda self, ctx, pdk: tech())
    res = await BagBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=INV, name="inv", options={"mode": "devices"}),
        ihp_ctx(tmp_path),
    )
    assert not res.ok
    msg = res.messages[0]
    assert NMOS in msg and "XN" in msg and "width below the minimum" in msg


# ---------------------------------------------------------------------- the option and features


async def test_devices_entry_in_the_cell_catalogue(tmp_path: Path) -> None:
    ctx = ihp_ctx(tmp_path)
    ctx.settings["bag_home"] = str(tmp_path / "bag")
    algs = await BagBackend().algorithms("cell", ctx)
    dev = next(a for a in algs if a.name == DEVICES_ALGORITHM)
    assert dev.available and not dev.default
    assert dev.options_schema["x-request"] == {"mode": DEVICES_MODE}
    snap = dev.options_schema["properties"]["snap_l"]
    assert snap["type"] == "boolean" and snap["default"] is False
    assert dev.label == "Split by Cells"
    # the template entries stay as they were, the default is still a template
    assert [a.name for a in algs if a.default] != [DEVICES_ALGORITHM]


async def test_devices_entry_is_unavailable_off_ihp_and_without_bag(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    sky = BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run", pdk="sky130A",
        settings={"bag_home": str(home)},
    )  # fmt: skip
    dev = next(a for a in await BagBackend().algorithms("cell", sky) if a.name == "devices")
    assert not dev.available and "IHP" in dev.reason
    none = BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run", pdk=PDK,
        settings={"bag_home": str(tmp_path / "missing")},
    )  # fmt: skip
    dev = next(a for a in await BagBackend().algorithms("cell", none) if a.name == "devices")
    assert not dev.available and dev.reason


def test_capability_features_declare_the_library() -> None:
    f = BagBackend().capabilities()["layout.create_from_netlist"].features
    assert f["produces_device_library"] == {"option": "mode", "value": "devices"}
    assert f["produces_device_library_pdks"] == [PDK]
    assert f["requires_option"] == "template"  # template mode is unchanged
    assert "layout.place" not in BagBackend().capabilities()  # bag still places nothing itself


async def test_taps_option_is_validated_warned_and_reported(
    tmp_path: Path, fake_bag: FakeBag
) -> None:
    ctx = ihp_ctx(tmp_path)
    bad = await BagBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=INV, name="inv", options={"mode": "devices", "taps": "left"}
        ),
        ctx,
    )
    assert not bad.ok and "taps='left'" in bad.messages[0] and fake_bag.cells == []
    ok = await BagBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=INV, name="inv", options={"mode": "devices", "taps": "none"}
        ),
        ctx,
    )
    assert ok.ok, ok.messages
    text = "\n".join(ok.messages)
    assert "warning: taps=none" in text and "taps none" in text
    assert f"cell {PMOS}: box" in text and "margin of 310 / 310 nm" in text  # derived margin


async def test_devices_entry_has_the_taps_option(tmp_path: Path) -> None:
    algos = await BagBackend().algorithms("cell", ihp_ctx(tmp_path))
    entry = next(a for a in algos if a.name == DEVICES_ALGORITHM)
    taps = entry.options_schema["properties"]["taps"]
    assert taps["enum"] == ["both", "one", "none"] and taps["default"] == "one"
