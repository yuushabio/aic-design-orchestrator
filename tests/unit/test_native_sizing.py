"""Option `sizing` of the native cell step, without KLayout: sidecar parsing and matching, the
errors, segment lengths, capacitor unit dimensions, block names, the sizing record."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.native import devices as dev
from aicdo.ir.netlist import parse_spice
from tests.unit.test_native_res_segments import helpers

NETLIST = """.subckt top a b c d vss
XM1 a b vss vss sg13_lv_nmos w=8u l=0.5u ng=1 m=1
XI22.XM5 c d vss vss sg13_lv_pmos w=10u l=0.5u ng=1 m=1
XR47 a c vss rppd w=0.5u l=40u m=1
XC4 b d cap_cmim w=10u l=8u m=1
.ends top
"""
GOOD = {
    "XM1": {"kind": "mos", "fingers": 4, "finger_width_um": 2},
    "xi22.xm5": {"kind": "mos", "fingers": 3, "finger_width_um": 3.333},
    "XR47": {"kind": "res", "segments": 3},
    "XC4": {"kind": "cap", "matrix": [2, 2]},
}
LMAX = {"rppd_maxL": 1_000_000, "cmim_minLW": 1140}


def tech(key: str) -> int | None:
    return LMAX.get(key)


def specs(text: str = NETLIST) -> list[dev.DeviceSpec]:
    return dev.specs_from_netlist(parse_spice(text).subckts[0])


def sidecar(tmp: Path, devices: dict[str, Any], **extra: Any) -> dev.Sizing:
    p = tmp / "s.json"
    p.write_text(json.dumps({"schema": dev.SIZING_SCHEMA, "devices": devices, **extra}))
    return dev.load_sizing(p)


# ---------------------------------------------------------------------------------- sidecar


def test_sidecar_parsing_sha_and_source(tmp_path: Path) -> None:
    sz = sidecar(tmp_path, GOOD, source={"tool": "x", "run": 7})
    raw = (tmp_path / "s.json").read_bytes()
    assert sz.sha256 == hashlib.sha256(raw).hexdigest()
    assert sz.source == {"tool": "x", "run": 7}
    assert sz.entry("XI22.XM5") is not None  # case-insensitive
    assert sz.entry("xr47") is not None and sz.entry("nope") is None


@pytest.mark.parametrize(
    ("bad", "text"),
    [
        ({"kind": "bjt"}, "kind must be one of"),
        ({"kind": "mos", "fingers": 0, "finger_width_um": 1}, "fingers"),
        ({"kind": "mos", "fingers": 2.5, "finger_width_um": 1}, "fingers"),
        ({"kind": "mos", "fingers": 2, "finger_width_um": -1}, "finger_width_um"),
        ({"kind": "res", "segments": 0}, "segments"),
        ({"kind": "cap", "matrix": [2]}, "matrix"),
        ({"kind": "cap", "matrix": [2, 0]}, "matrix"),
    ],
)
def test_sidecar_entry_errors(tmp_path: Path, bad: dict[str, Any], text: str) -> None:
    with pytest.raises(dev.DeviceError, match=text):
        sidecar(tmp_path, {"XA": bad})


def test_sidecar_file_errors(tmp_path: Path) -> None:
    with pytest.raises(dev.DeviceError, match="cannot read"):
        dev.load_sizing(tmp_path / "missing.json")
    (tmp_path / "x.json").write_text("{not json")
    with pytest.raises(dev.DeviceError, match="not valid JSON"):
        dev.load_sizing(tmp_path / "x.json")
    (tmp_path / "y.json").write_text(json.dumps({"schema": "other/1", "devices": {}}))
    with pytest.raises(dev.DeviceError, match="aicdo.sizing/1"):
        dev.load_sizing(tmp_path / "y.json")
    with pytest.raises(dev.DeviceError, match="listed twice"):
        sidecar(
            tmp_path,
            {"XA": {"kind": "res", "segments": 1}, "xa": {"kind": "res", "segments": 2}},
        )


# --------------------------------------------------------------------------------- matching


def test_apply_matches_case_insensitively_and_names_blocks(tmp_path: Path) -> None:
    sp = specs()
    out = dev.apply_sizing(sp, sidecar(tmp_path, GOOD), [], tech)
    by = {s.name: s for s in out}
    assert by["XM1"].params["ng"] == 4 and by["XM1"].block == "nmos_w8000_l500_ng4_t"
    assert by["XI22.XM5"].params["ng"] == 3 and by["XI22.XM5"].block.endswith("_ng3_t")
    assert by["XR47"].block == "rppd_w500_l40000_s3"
    assert by["XR47"].params["segments_nm"] == [13340, 13330, 13330]
    assert by["XC4"].block == "cmim_w10000_l8000_a2x2"
    assert (by["XC4"].params["w_u_nm"], by["XC4"].params["l_u_nm"]) == (5000, 4000)
    assert [s.name for s in out] == [s.name for s in sp]  # order kept
    assert all(s.params["w"] == o.params["w"] for s, o in zip(out, sp, strict=True))


def test_one_by_one_matrix_keeps_the_block_and_the_dimensions(tmp_path: Path) -> None:
    sz = sidecar(tmp_path, {**GOOD, "XC4": {"kind": "cap", "matrix": [1, 1]}})
    cap = next(s for s in dev.apply_sizing(specs(), sz, [], tech) if s.name == "XC4")
    assert cap.block == "cmim_w10000_l8000"
    assert (cap.params["w_u_nm"], cap.params["l_u_nm"]) == (10000, 8000)


def test_without_sizing_the_specs_are_unchanged() -> None:
    """No option, no change: the specs carry none of the sizing keys, and a partial sizing leaves
    the devices it does not name exactly as `specs_from_netlist` made them."""
    sp = specs()
    keys = {"sized", "segments", "segments_nm", "matrix", "w_u_nm", "l_u_nm"}
    assert all(not keys & set(s.params) for s in sp)
    assert [s.block for s in sp] == [
        "nmos_w8000_l500_ng1_t", "pmos_w10000_l500_ng1_t", "rppd_w500_l40000", "cmim_w10000_l8000"
    ]  # fmt: skip
    assert specs() == sp


def test_partial_sizing_leaves_the_others(tmp_path: Path) -> None:
    sz = sidecar(tmp_path, {"XR47": {"kind": "res", "segments": 2}})
    out = dev.apply_sizing(specs(), sz, [], tech, partial=True)
    base = specs()
    assert [s for s in out if s.name != "XR47"] == [s for s in base if s.name != "XR47"]
    assert next(s for s in out if s.name == "XR47").block.endswith("_s2")


def test_missing_device_needs_partial(tmp_path: Path) -> None:
    sz = sidecar(tmp_path, {"XR47": {"kind": "res", "segments": 2}})
    with pytest.raises(dev.DeviceError, match=r"XM1, XI22\.XM5, XC4.*without a sizing entry"):
        dev.apply_sizing(specs(), sz, [], tech)


def test_unknown_device_and_kind_mismatch(tmp_path: Path) -> None:
    sz = sidecar(tmp_path, {**GOOD, "XQ9": {"kind": "res", "segments": 2}})
    with pytest.raises(dev.DeviceError, match="XQ9: not a device of the circuit"):
        dev.apply_sizing(specs(), sz, [], tech)
    sz = sidecar(tmp_path, {**GOOD, "XR47": {"kind": "cap", "matrix": [1, 2]}})
    with pytest.raises(dev.DeviceError, match="XR47: the sizing says kind 'cap'.*'res'"):
        dev.apply_sizing(specs(), sz, [], tech)


def test_m_above_one_cannot_be_sized(tmp_path: Path) -> None:
    text = NETLIST.replace(
        "XM1 a b vss vss sg13_lv_nmos w=8u l=0.5u ng=1 m=1",
        "XM1 a b vss vss sg13_lv_nmos w=8u l=0.5u ng=1 m=2",
    )
    with pytest.raises(dev.DeviceError, match="XM1: the sizing cannot apply to m > 1"):
        dev.apply_sizing(specs(text), sidecar(tmp_path, GOOD), [], tech)
    # a resistor with m > 1 is `<name>_m<k>` copies after expand_multipliers
    text = NETLIST.replace(
        "XR47 a c vss rppd w=0.5u l=40u m=1", "XR47 a c vss rppd w=0.5u l=40u m=2"
    )
    circuit, expanded = dev.expand_multipliers(parse_spice(text).subckts[0])
    assert expanded == ["XR47"]
    sp = dev.specs_from_netlist(circuit)
    with pytest.raises(dev.DeviceError, match="XR47: the sizing cannot apply to m > 1"):
        dev.apply_sizing(sp, sidecar(tmp_path, GOOD), expanded, tech)
    sz = sidecar(tmp_path, {**GOOD, "XR47_m0": {"kind": "res", "segments": 2}})
    with pytest.raises(dev.DeviceError, match="XR47_m0: the sizing cannot apply to m > 1"):
        dev.apply_sizing(sp, sz, expanded, tech)


def test_mos_finger_width_must_add_up_to_w(tmp_path: Path) -> None:
    sz = sidecar(tmp_path, {**GOOD, "XM1": {"kind": "mos", "fingers": 4, "finger_width_um": 2.1}})
    with pytest.raises(dev.DeviceError, match="XM1: fingers 4 x finger_width 2.1u"):
        dev.apply_sizing(specs(), sz, [], tech)
    # 10 nm per finger is allowed: 3 x 3.333u = 9.999u for 10u
    dev.apply_sizing(specs(), sidecar(tmp_path, GOOD), [], tech)


def test_every_error_is_reported_together(tmp_path: Path) -> None:
    sz = sidecar(
        tmp_path,
        {
            "XQ1": {"kind": "res", "segments": 1},
            "XQ2": {"kind": "res", "segments": 1},
        },
    )
    with pytest.raises(dev.DeviceError) as ei:
        dev.apply_sizing(specs(), sz, [], tech)
    assert "XQ1" in str(ei.value) and "XQ2" in str(ei.value) and "XM1" in str(ei.value)


# ------------------------------------------------------------------------ segment lengths


def segs(
    l_um: float, n: int, lmax: int | None = 1_000_000, exact: int | None = 90_000
) -> list[int]:
    return dev.res_sized_segments(round(l_um * 1000), n, lmax, exact)


def test_40u_in_3_segments_are_q_and_q_plus_10nm_longer_first() -> None:
    assert segs(40, 3) == [13340, 13330, 13330]
    assert segs(40, 1) == [40000]


def test_segments_are_near_equal_on_the_5nm_grid() -> None:
    assert segs(1.925, 2) == [965, 960]
    assert segs(3.845, 2) == [1925, 1920]
    assert segs(3.845, 3) == [1285, 1280, 1280]
    assert segs(40.005, 3) == [13335] * 3
    # a length on the 10 nm grid keeps the 10 nm split of the campaign
    assert segs(40, 3) == [13340, 13330, 13330]
    assert segs(32.5, 8) == [4070, 4070, 4060, 4060, 4060, 4060, 4060, 4060]
    with pytest.raises(dev.DeviceError, match="1922 nm is not on the 5 nm grid"):
        dev.res_sized_segments(1922, 2, None, None, "XR1")


def test_long_segments_off_the_whole_um_are_an_error() -> None:
    # rule D (near-equal within 10 nm): rppd draws 90 um or more only in whole um
    for l_um, n in ((950.5, 5), (950, 3), (115_500, 116), (100_000.5, 116)):
        with pytest.raises(dev.DeviceError, match="no drawing of near-equal segments"):
            segs(l_um, n)


def test_long_segments_on_the_whole_um_are_drawn() -> None:
    assert segs(250, 2) == [125000, 125000]
    assert segs(60, 1) == [60000]
    assert segs(100.0, 1) == [100000]
    s = segs(116_000, 116)
    assert s == [1_000_000] * 116


def test_segment_errors() -> None:
    with pytest.raises(dev.DeviceError, match="no drawing of near-equal"):
        segs(950.5, 1)
    with pytest.raises(dev.DeviceError, match="above the PCell maximum"):
        segs(5000, 2)
    with pytest.raises(dev.DeviceError, match="not on the 5 nm"):
        dev.res_sized_segments(40002, 3, None, None)
    with pytest.raises(dev.DeviceError, match="above the PCell maximum"):
        segs(116_116, 116)  # 116 x 1001 um


def test_rsil_draws_every_length_exactly() -> None:
    assert dev.res_sized_segments(950_500, 5, 1_000_000, None) == [190_100] * 5


def test_script_and_python_agree_on_the_resistor_constants() -> None:
    ns = helpers()
    assert ns["RES_GRID_NM"] == dev.RES_GRID_NM
    assert ns["RES_EXACT_L_NM"] == dev.RES_EXACT_L_NM


# ---------------------------------------------------------------------------- capacitors


def test_cap_unit_dims_and_area() -> None:
    assert dev.cap_unit_dims(10000, 8000, 2, 2, 1140) == (5000, 4000, 80.0, 0.0)
    wu, lu, area, rel = dev.cap_unit_dims(20000, 5000, 1, 3, 1140)
    assert (wu, lu) == (6670, 5000) and rel == pytest.approx(5e-4)
    assert area == pytest.approx(100.05)
    # 1 x 1: exactly the netlist's dimensions, no snapping
    assert dev.cap_unit_dims(10005, 8003, 1, 1, 1140)[:2] == (10005, 8003)


def test_cap_unit_errors() -> None:
    with pytest.raises(dev.DeviceError, match="below the PCell minimum"):
        dev.cap_unit_dims(2000, 8000, 1, 3, 1140, "XC1")
    with pytest.raises(dev.DeviceError, match=r"XC1: matrix 1x3: the plate area.*0\.6"):
        dev.cap_unit_dims(1660, 1660, 1, 3, None, "XC1")


def test_cap_pitch_keeps_the_top_plates_a_tm1_space_apart() -> None:
    src = __import__("aicdo.backends.native.scripts", fromlist=["_DEVICES"])._DEVICES
    a = src.index("CAP_MIM = (36, 0)")
    b = src.index("def build_cap_array")
    ns: dict[str, Any] = {}
    exec(src[a:b], ns)  # noqa: S102
    pitch, gap = ns["cap_pitch"](5000, 300, 1640)
    assert (pitch, gap) == (6040, 1040)  # top plates 300 nm inside: 1040 + 2 x 300 = 1640
    assert ns["cap_pitch"](5000, 1000, 1640) == (5600, 600)  # MIM.b (0.6 um) wins


# ------------------------------------------------------------------------------- the record


def sized_specs(tmp: Path) -> list[dev.DeviceSpec]:
    return dev.apply_sizing(specs(), sidecar(tmp, GOOD, source={"k": 1}), [], tech)


def drawn_info() -> dict[str, Any]:
    return {
        "nmos_w8000_l500_ng4_t": {"kind": "mos", "drawn_fingers": 4, "drawn_w_nm": 8000,
                                  "pcell_instances": [{"fingers": 4, "finger_width_nm": 2000}]},
        "pmos_w10000_l500_ng3_t": {"kind": "mos", "drawn_fingers": 3, "drawn_w_nm": 10000,
                                   "pcell_instances": [{"fingers": 2, "finger_width_nm": 3335},
                                                       {"fingers": 1, "finger_width_nm": 3330}]},
        "rppd_w500_l40000_s3": {"kind": "res", "segments_nm": [13340, 13330, 13330],
                                "sum_nm": 40000, "l_nm": 40000},
        "cmim_w10000_l8000_a2x2": {"kind": "cap", "matrix": [2, 2], "unit_w_nm": 5000,
                                   "unit_l_nm": 4000, "area_drawn_nm2": 80_000_000},
    }  # fmt: skip


def test_sizing_record(tmp_path: Path) -> None:
    sz = sidecar(tmp_path, GOOD, source={"k": 1})
    rec = dev.sizing_record(dev.apply_sizing(specs(), sz, [], tech), sz, drawn_info())
    assert rec["sizing"] == {"path": sz.path, "sha256": sz.sha256, "source": {"k": 1}}
    d = rec["devices"]
    assert d["XM1"]["requested_fingers"] == d["XM1"]["drawn_fingers"] == 4
    assert d["XM1"]["finger_width_um"] == 2.0 and d["XM1"]["w_um"] == 8.0
    assert d["XI22.XM5"]["pcell_instances"][0] == {"fingers": 2, "finger_width_um": 3.335}
    assert d["XR47"]["segments_nm"] == [13340, 13330, 13330]
    assert (d["XR47"]["sum_nm"], d["XR47"]["l_nm"]) == (40000, 40000)
    assert d["XC4"]["matrix"] == [2, 2] and d["XC4"]["unit_w_um"] == 5.0
    assert d["XC4"]["area_requested_um2"] == 80.0 and d["XC4"]["area_rel_diff"] == 0.0
    json.dumps(rec)


def test_sizing_record_fails_on_a_drawing_that_differs(tmp_path: Path) -> None:
    sz = sidecar(tmp_path, GOOD)
    sp = dev.apply_sizing(specs(), sz, [], tech)
    info = drawn_info()
    info["nmos_w8000_l500_ng4_t"]["drawn_fingers"] = 5
    info["cmim_w10000_l8000_a2x2"]["area_drawn_nm2"] = 79_000_000
    info["rppd_w500_l40000_s3"]["segments_nm"] = [13340, 13330, 13000]
    with pytest.raises(dev.DeviceError) as ei:
        dev.sizing_record(sp, sz, info)
    msg = str(ei.value)
    assert "XM1: sized to 4 fingers, 5 drawn" in msg and "XC4" in msg and "XR47" in msg


def test_lvs_circuit_carries_the_drawn_structure(tmp_path: Path) -> None:
    sz = sidecar(tmp_path, GOOD)
    circuit = parse_spice(NETLIST).subckts[0]
    out = dev.sizing_lvs_circuit(circuit, dev.apply_sizing(specs(), sz, [], tech))
    by = {d.name: d for d in out.devices}
    assert by["XM1"].params["ng"] == 4 and by["XI22.XM5"].params["ng"] == 3
    assert by["XC4"].params["w"] == pytest.approx(5e-6)
    assert by["XC4"].params["l"] == pytest.approx(4e-6) and by["XC4"].params["m"] == 4
    assert by["XR47"].params == {d.name: d for d in circuit.devices}["XR47"].params
    assert circuit.devices[0].params["ng"] == 1  # the input circuit is not touched
    assert dev.sizing_lvs_circuit(circuit, specs()) is circuit


def test_pdk_tech_nm(tmp_path: Path) -> None:
    lib = tmp_path / "sg13g2_pycell_lib"
    lib.mkdir()
    (lib / "sg13g2_tech.json").write_text(
        json.dumps({"techParams": {"rppd_maxL": "1m", "cmim_minLW": "1.14u"}})
    )
    assert dev.pdk_tech_nm(tmp_path, "rppd_maxL") == 1_000_000
    assert dev.pdk_tech_nm(tmp_path, "cmim_minLW") == 1140
    assert dev.pdk_tech_nm(tmp_path, "nope") is None


def test_cap_explicit_units_as_the_kernel_knob_gives_them() -> None:
    # magical_ota xc0: 3.64 x 1.9 um as [2, 1] -> units 1.86 x 1.86 um (cap_units.json)
    wu, lu, drawn, rel = dev.cap_unit_dims(3640, 1900, 2, 1, 1140, "C1", (1860, 1860))
    assert (wu, lu) == (1860, 1860) and abs(drawn - 6.9192) < 1e-9 and rel < 0.001
    # a 1 x 1 matrix with an explicit unit reshapes the plate: 2.52 x 1.91 -> 2.195 x 2.195
    assert dev.cap_unit_dims(2520, 1910, 1, 1, 1140, "C2", (2195, 2195))[:2] == (2195, 2195)
    with pytest.raises(dev.DeviceError, match="off the 5 nm grid"):
        dev.cap_unit_dims(3640, 1900, 2, 1, 1140, "C1", (1862, 1860))
    with pytest.raises(dev.DeviceError, match="plate area"):
        dev.cap_unit_dims(3640, 1900, 2, 1, 1140, "C1", (2000, 2000))
