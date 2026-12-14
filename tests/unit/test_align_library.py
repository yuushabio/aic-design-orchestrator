# ruff: noqa: E501
"""ALIGN's device library: the generic builder, the ALIGN adapter, multi-device subcircuits,
`library_fits` with an ALIGN-style placement, and the GDS helpers it relies on."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from aicdo.backends.align import ihp
from aicdo.backends.align.library import build_library, lvs_netlist
from aicdo.ir import gdsbbox
from aicdo.ir.devicelib import DeviceLibrary, LibraryDevice, LibraryError, LibraryMember
from aicdo.ir.devicelib_builder import CellEntry, DeviceLibraryBuilder, InstanceEntry
from aicdo.ir.gdslib import Label, add_boundaries, add_labels, merge_gds
from aicdo.ir.handoff import library_fits
from aicdo.ir.physical import (
    LayerRect,
    Pin,
    PlacedInstance,
    Placement,
    PlacementSource,
    Rect,
)
from tests.unit.test_reference_plugins import ihp_like_tech


def _rec(rt: int, dt: int, body: bytes = b"") -> bytes:
    return struct.pack(">HBB", len(body) + 4, rt, dt) + body


def write_gds(
    path: Path, cells: dict[str, tuple[int, int]], unit: tuple[float, float] = (1e-9, 1e-9)
) -> None:
    """A flat GDS: one rectangle per cell on layer 8, lower-left at the origin."""
    from aicdo.ir.gdslib import _real8

    out = [_rec(0, 2, struct.pack(">h", 600)), _rec(1, 2, bytes(24)), _rec(2, 6, b"lib\0")]
    out.append(_rec(3, 5, _real8(unit[0]) + _real8(unit[1])))
    for name, (w, h) in cells.items():
        nm = name.encode() + b"\0" * (len(name) % 2)
        out += [
            _rec(5, 2, bytes(24)),
            _rec(6, 6, nm),
            _rec(8, 0),
            _rec(0x0D, 2, struct.pack(">h", 8)),
        ]
        out += [_rec(0x0E, 2, struct.pack(">h", 0))]
        out += [_rec(0x10, 3, struct.pack(">10i", 0, 0, w, 0, w, h, 0, h, 0, 0)), _rec(0x11, 0)]
        out.append(_rec(7, 0))
    out.append(_rec(4, 0))
    path.write_bytes(b"".join(out))


def texts(path: Path) -> list[tuple[str, str, int, int]]:
    data, i, name, out = path.read_bytes(), 0, "", []
    cur: dict[str, object] = {}
    while i + 4 <= len(data):
        n, rt, _dt = struct.unpack_from(">HBB", data, i)
        body = data[i + 4 : i + n]
        if rt == 6 and not cur:
            name = body.rstrip(b"\0").decode()
        elif rt == 0x0C:
            cur = {"l": 0}
        elif rt == 0x0D and cur:
            cur["l"] = struct.unpack(">h", body)[0]
        elif rt == 0x10 and cur:
            cur["xy"] = struct.unpack(">ii", body)
        elif rt == 0x19:
            xy = cur["xy"]
            out.append((name, body.rstrip(b"\0").decode(), xy[0], xy[1]))  # type: ignore[index]
            cur = {}
        i += n
    return out


# ---------------------------------------------------------------- GDS helpers


def test_merge_labels_and_boundaries(tmp_path: Path) -> None:
    write_gds(tmp_path / "a.gds", {"A_X1_Y1": (4000, 9000)})
    write_gds(tmp_path / "b.gds", {"B_X1_Y1": (2000, 3000)})
    names = merge_gds([tmp_path / "a.gds", tmp_path / "b.gds"], tmp_path / "m.gds", 1000)
    assert names == ["A_X1_Y1", "B_X1_Y1"]
    assert gdsbbox.cell_bboxes(tmp_path / "m.gds")["B_X1_Y1"] == (0, 0, 2000, 3000)
    # the UNITS record is the usual 1 dbu = 1e-3 um = 1e-9 m
    data = (tmp_path / "m.gds").read_bytes()
    assert struct.pack(">HBB", 20, 3, 5) in data
    n = add_labels(tmp_path / "m.gds", tmp_path / "p.gds", {"A_X1_Y1": [Label("DA", 10, 25, 5, 6)]})
    assert n == 1 and texts(tmp_path / "p.gds") == [("A_X1_Y1", "DA", 5, 6)]
    assert (
        add_boundaries(
            tmp_path / "m.gds", tmp_path / "q.gds", {"A_X1_Y1": (189, 0, 0, 0, 4000, 9000)}
        )
        == 1
    )
    assert gdsbbox.cell_bboxes(tmp_path / "q.gds")["A_X1_Y1"] == (0, 0, 4000, 9000)


# ---------------------------------------------------------------- multi-device cells


def test_multi_device_subckt_and_top_netlist() -> None:
    lib = DeviceLibrary(
        producer="align", pdk="ihp-sg13g2", cell="t", ports=["vin", "vip", "vss"],
        devices=[
            LibraryDevice(
                block="DP", cell="DP", pins=["DA", "DB", "GA", "GB", "S", "B"],
                members=[
                    LibraryMember(name="M1", model="sg13_lv_nmos", nodes=["DA", "GA", "S", "B"], params={"w": 1.56e-06, "ng": 2}),
                    LibraryMember(name="M2", model="sg13_lv_nmos", nodes=["DB", "GB", "S", "B"], params={"w": 1.56e-06, "ng": 2}),
                ],
                instances={"X_XMN2_XMN3": {"DA": "von", "DB": "vop", "GA": "vin", "GB": "vip", "S": "tail", "B": "vss"}},
            ),
            LibraryDevice(
                block="N1", cell="N1", model="sg13_lv_nmos", pins=["D", "G", "S"],
                params={"w": 2e-06},
                instances={"X_XMN1": {"D": "tail", "G": "vin", "S": "vss"}},
            ),
        ],
    )  # fmt: skip
    sub = lib.device_subckts_spice()
    assert ".subckt DP DA DB GA GB S B" in sub
    assert sub.count("sg13_lv_nmos") == 3  # two members + the one-device cell
    assert "M1 DA GA S B sg13_lv_nmos" in sub and "M2 DB GB S B sg13_lv_nmos" in sub
    assert ".subckt N1 D G S" in sub and "M1 D G S S sg13_lv_nmos" in sub  # tied bulk: source
    top = lib.top_spice()
    assert "X_XMN2_XMN3 von vop vin vip tail vss DP" in top
    # a library without members is unchanged on disk (the field defaults to empty)
    assert LibraryDevice(block="a", cell="a", pins=["D"]).members == []


# ---------------------------------------------------------------- the generic builder


def test_builder_writes_the_library_files(tmp_path: Path) -> None:
    tech = ihp_like_tech()
    write_gds(tmp_path / "c.gds", {"C": (2000, 3000)})
    lb = DeviceLibraryBuilder(
        producer="plug", pdk="ihp-sg13g2", cell="top", tech=tech, ports=["a", "vdd"]
    )
    lb.add_cell(
        CellEntry(
            block="C", cell="C", width=2000, height=3000, model="sg13_lv_nmos",
            pins=[Pin(name="D", shapes=[LayerRect(layer="Metal2", rect=Rect(x1=100, y1=100, x2=300, y2=900))])],
        )
    )  # fmt: skip
    lb.add_instance(InstanceEntry(name="X1", block="C", nets={"D": "a"}))
    lib, msgs = lb.write(
        tmp_path / "run", netlist="n", netlist_lvs="l", gds_files=[tmp_path / "c.gds"]
    )
    assert not msgs and lib.pin_gds == "devices_pins.gds" and lib.producer == "plug"
    assert texts(tmp_path / "run" / "devices_pins.gds") == [("C", "D", 200, 500)]
    back = DeviceLibrary.load(tmp_path / "run" / "device_lib.json")
    prob = back.load_problem()
    assert prob.blocks["C"].width == 2000 and [n.name for n in prob.nets] == ["a"]


# ---------------------------------------------------------------- the ALIGN adapter


def _align_run(base: Path) -> tuple[Path, Path]:
    """A tiny ALIGN run: one differential pair primitive and one single transistor."""
    work, pdk = base / "work", base / "pdk"
    (work / "1_topology").mkdir(parents=True)
    (work / "2_primitives").mkdir()
    (base / "primitives_gds").mkdir()
    pdk.mkdir()
    (pdk / "layers.json").write_text(
        json.dumps(
            {
                "ScaleFactor": 1,
                "Abstraction": [
                    {"Layer": "M1", "GdsLayerNo": 8},
                    {"Layer": "M2", "GdsLayerNo": 10},
                ],
            }
        )
    )
    (work / "1_topology" / "T.verilog.json").write_text(
        json.dumps({"modules": [{"name": "T", "instances": [
            {"abstract_template_name": "DP", "instance_name": "X_XMN2_XMN3", "fa_map": [
                {"formal": "DA", "actual": "VON"}, {"formal": "DB", "actual": "VOP"},
                {"formal": "GA", "actual": "VIN"}, {"formal": "GB", "actual": "VIP"},
                {"formal": "S", "actual": "TAIL"}, {"formal": "B", "actual": "VSS"}]},
            {"abstract_template_name": "NM", "instance_name": "X_XMN1", "fa_map": [
                {"formal": "D", "actual": "TAIL"}, {"formal": "G", "actual": "VB"},
                {"formal": "S", "actual": "VSS"}]},
        ]}]})
    )  # fmt: skip

    def el(name: str, pins: dict[str, str], w: str) -> dict[str, object]:
        return {"model": "SG13_LV_NMOS", "name": name, "pins": pins,
                "parameters": {"W": w, "L": "5.2E-07", "NFIN": "1", "NF": "2", "M": "1"}}  # fmt: skip

    (work / "1_topology" / "__primitives_library__.json").write_text(
        json.dumps([
            {"name": "DP", "pins": ["DA", "DB", "GA", "GB", "S", "B"], "elements": [
                el("M1", {"D": "DA", "G": "GA", "S": "S", "B": "B"}, "1.5599999999999999E-06"),
                el("M2", {"D": "DB", "G": "GB", "S": "S", "B": "B"}, "1.5599999999999999E-06")]},
            {"name": "NM", "pins": ["D", "G", "S"], "elements": [
                el("M1", {"D": "D", "G": "G", "S": "S", "B": "S"}, "1.82E-06")]},
        ])
    )  # fmt: skip
    (work / "2_primitives" / "__primitives__.json").write_text(
        json.dumps({
            "DP_X1_Y1": {"abstract_template_name": "DP", "concrete_template_name": "DP_X1_Y1"},
            "NM_X1_Y1": {"abstract_template_name": "NM", "concrete_template_name": "NM_X1_Y1"},
        })
    )  # fmt: skip
    sizes = {"DP_X1_Y1": (4160, 9360), "NM_X1_Y1": (2080, 4680)}
    write_gds(base / "primitives_gds" / "DP_X1_Y1.gds", {"DP_X1_Y1": sizes["DP_X1_Y1"]})
    write_gds(base / "primitives_gds" / "NM_X1_Y1.gds", {"NM_X1_Y1": sizes["NM_X1_Y1"]})
    pins = {"DP_X1_Y1": ["DA", "DB", "GA", "GB", "S", "B"], "NM_X1_Y1": ["D", "G", "S"]}
    for cell, (w, h) in sizes.items():
        terms = [{"layer": "M2", "netName": p, "rect": [100 * (i + 1), 100, 100 * (i + 1) + 80, 400], "netType": "pin"}
                 for i, p in enumerate(pins[cell])]  # fmt: skip
        terms.append(
            {"layer": "M1", "netName": pins[cell][0], "rect": [0, 0, 50, 50], "netType": "drawing"}
        )
        (work / "2_primitives" / f"{cell}.json").write_text(
            json.dumps({"bbox": [0, 0, w, h], "terminals": terms})
        )
    return work, pdk


BUILT = (
    ".subckt t vb vss vdd von vin vip\n"
    "Xmn1 tail vb vss vss sg13_lv_nmos w=1.82u l=1.04u nf=2 m=1\n"
    "Xmn2 von vin tail vss sg13_lv_nmos w=1.56u l=0.52u nf=2 m=1\n"
    "Xmn3 vop vip tail vss sg13_lv_nmos w=1.56u l=0.52u nf=2 m=1\n"
    ".ends t\n"
)


def test_align_library_from_topology_and_primitive_files(tmp_path: Path) -> None:
    work, pdk = _align_run(tmp_path)
    lib, msgs = build_library(
        base=tmp_path, workdir=work, top="t", source_text="src", built_text=BUILT,
        rules=ihp.IHP_RULES, pdk="ihp-sg13g2", pdk_dir=pdk, tech=ihp_like_tech(), scale=1,
    )  # fmt: skip
    assert lib is not None, msgs
    assert lib.producer == "align" and lib.dbu_per_um == 1000 and lib.pin_gds
    by = {d.cell: d for d in lib.devices}
    dp = by["DP_X1_Y1"]
    assert dp.pins == ["DA", "DB", "GA", "GB", "S", "B"] and [m.name for m in dp.members] == [
        "M1",
        "M2",
    ]
    assert dp.members[0].params == {"w": 1.56e-06, "l": 5.2e-07, "ng": 2, "m": 1}  # IHP spells ng
    # instance nets use the netlist's own net spelling (ALIGN upper-cases them)
    assert dp.instances["X_XMN2_XMN3"] == {
        "DA": "von", "DB": "vop", "GA": "vin", "GB": "vip", "S": "tail", "B": "vss",
    }  # fmt: skip
    assert by["NM_X1_Y1"].members[0].nodes == ["D", "G", "S", "S"]  # tied bulk
    assert lib.ports == ["vb", "vss", "vdd", "von", "vin", "vip"]
    prob = lib.load_problem()
    assert (prob.blocks["DP_X1_Y1"].width, prob.blocks["DP_X1_Y1"].height) == (4160, 9360)
    ga = prob.blocks["DP_X1_Y1"].pin("GA")
    assert ga is not None and ga.shapes[0].layer == "Metal2"  # ALIGN M2 -> tech Metal2
    assert {i.name for i in prob.instances} == {"X_XMN2_XMN3", "X_XMN1"}
    assert len(texts(tmp_path / "devices_pins.gds")) == 9
    # the netlist ALIGN built, spelled for LVS
    lvs = (tmp_path / "netlist_lvs.sp").read_text()
    assert "mn1 tail vb vss vss sg13_lv_nmos" in lvs and "ng=2" in lvs and "nf=" not in lvs
    assert "w=3.64u" in lvs and "w=1.82u" not in lvs  # IHP's LVS reads w as the total
    assert "l=1.04u" in lvs and not [m for m in msgs if m.startswith("warning:")]
    assert (tmp_path / "netlist.sp").read_text() == "src"
    # a GDS with the standard units: 1 dbu = 1e-9 m
    assert gdsbbox.cell_bboxes(tmp_path / "devices.gds")["NM_X1_Y1"] == (0, 0, 2080, 4680)


def test_align_library_refuses_what_it_cannot_describe(tmp_path: Path) -> None:
    work, pdk = _align_run(tmp_path)
    (work / "1_topology" / "__primitives_library__.json").write_text("[]")
    lib, msgs = build_library(
        base=tmp_path, workdir=work, top="t", source_text="", built_text=BUILT,
        rules=ihp.IHP_RULES, pdk="ihp-sg13g2", pdk_dir=pdk, tech=ihp_like_tech(), scale=1,
    )  # fmt: skip
    assert lib is None and msgs[0].startswith("no device library:")


def test_lvs_netlist_is_unchanged_for_other_models() -> None:
    assert lvs_netlist("Xm1 a b c d m nf=2 w=1u\n", ihp.SKY130_RULES) == (
        "Xm1 a b c d m nf=2 w=1u\n",
        [],
    )


def test_lvs_netlist_writes_w_total_and_ng_for_ihp() -> None:
    text, warns = lvs_netlist(BUILT, ihp.IHP_RULES)
    assert "mn2 von vin tail vss sg13_lv_nmos w=3.12u l=0.52u ng=2 m=1" in text and not warns
    assert ihp.IHP_RULES.lvs_w_total and ihp.SKY130_RULES.lvs_w_total
    sky, _ = lvs_netlist("Xm1 a b c d sky130_fd_pr__nfet_01v8 w=4.2e-07 l=1.5e-07 nf=2\n",
                         ihp.SKY130_RULES)
    assert "w=0.84u" in sky and "nf=2" in sky  # sky130: total w, nf stays


def test_lvs_netlist_total_w_is_a_declared_rule() -> None:
    import dataclasses

    per_finger = dataclasses.replace(ihp.IHP_RULES, lvs_w_total=False)
    text, _ = lvs_netlist(BUILT, per_finger)
    assert "w=1.56u" in text


def test_lvs_drawn_l_option_rewrites_l_and_warns_per_device() -> None:
    text, warns = lvs_netlist(BUILT, ihp.IHP_RULES, drawn_l=True)
    assert text.count("l=0.13u") == 3 and "l=0.52u" not in text
    assert len(warns) == 3 and all(w.startswith("warning:") for w in warns)
    assert (
        "LVS compares against the drawn L=0.13u, not the netlist's l=1.04u: the layout does "
        "not implement the requested gate length"
    ) in warns[0]
    same, none = lvs_netlist(BUILT.replace("1.04u", "0.13u").replace("0.52u", "0.13u"),
                             ihp.IHP_RULES, drawn_l=True)
    assert not none and "l=0.13u" in same


# ---------------------------------------------------------------- the placement fits the library


def _align_placement(sizes: dict[str, tuple[int, int]]) -> Placement:
    return Placement(
        placements=[
            PlacedInstance(name="X_XMN2_XMN3", x=3120, y=9360, orient="MY"),
            PlacedInstance(name="X_XMN1", x=0, y=2080, orient="R180"),
        ],
        source=PlacementSource(
            backend="align", dbu_per_um=1000,
            devices={"Xmn2": "X_XMN2_XMN3", "Xmn3": "X_XMN2_XMN3", "Xmn1": "X_XMN1"},
            sizes=sizes,
        ),
    )  # fmt: skip


def test_library_fits_an_align_style_placement(tmp_path: Path) -> None:
    work, pdk = _align_run(tmp_path)
    lib, _ = build_library(
        base=tmp_path, workdir=work, top="t", source_text="", built_text=BUILT,
        rules=ihp.IHP_RULES, pdk="ihp-sg13g2", pdk_dir=pdk, tech=ihp_like_tech(), scale=1,
    )  # fmt: skip
    assert lib is not None
    prob = lib.load_problem()
    ok = _align_placement({"X_XMN2_XMN3": (4160, 9360), "X_XMN1": (2080, 4680)})
    assert library_fits(prob, ok) is None
    bad = _align_placement({"X_XMN2_XMN3": (4160, 9360), "X_XMN1": (999, 999)})
    assert "X_XMN1" in (library_fits(prob, bad) or "")


def test_library_keeps_every_variant_and_follows_the_placements_choice(tmp_path: Path) -> None:
    """ALIGN draws several concrete cells per primitive (NM_X1_Y1, NM_X2_Y1) and the placer picks
    one; the library lists the others as alternatives, and `for_placement` follows the placer."""
    work, pdk = _align_run(tmp_path)
    prims = work / "2_primitives"
    pj = json.loads((prims / "__primitives__.json").read_text())
    pj["NM_X2_Y1"] = {"abstract_template_name": "NM", "concrete_template_name": "NM_X2_Y1"}
    (prims / "__primitives__.json").write_text(json.dumps(pj))
    meta = json.loads((prims / "NM_X1_Y1.json").read_text())
    meta["bbox"] = [0, 0, 4160, 2340]
    (prims / "NM_X2_Y1.json").write_text(json.dumps(meta))
    write_gds(tmp_path / "primitives_gds" / "NM_X2_Y1.gds", {"NM_X2_Y1": (4160, 2340)})
    lib, msgs = build_library(
        base=tmp_path, workdir=work, top="t", source_text="", built_text=BUILT,
        rules=ihp.IHP_RULES, pdk="ihp-sg13g2", pdk_dir=pdk, tech=ihp_like_tech(), scale=1,
    )  # fmt: skip
    assert lib is not None, msgs
    assert [d.cell for d in lib.alternatives] == ["NM_X2_Y1"] and lib.instance_count == 2
    assert {d.cell for d in lib.devices} == {"DP_X1_Y1", "NM_X1_Y1"}
    assert gdsbbox.cell_bboxes(tmp_path / "devices.gds")["NM_X2_Y1"] == (0, 0, 4160, 2340)
    back = DeviceLibrary.load(tmp_path / "device_lib.json")
    assert [d.cell for d in back.alternatives] == ["NM_X2_Y1"]

    pl = _align_placement({"X_XMN2_XMN3": (4160, 9360), "X_XMN1": (4160, 2340)})
    assert "X_XMN1" in (library_fits(back.load_problem(), pl) or "")  # the first variant: no fit
    assert pl.source is not None
    pl.source.cells = {"X_XMN2_XMN3": "DP_X1_Y1", "X_XMN1": "NM_X2_Y1"}
    moved = back.for_placement(pl)
    assert {d.cell for d in moved.devices} == {"DP_X1_Y1", "NM_X2_Y1"}
    assert [d.cell for d in moved.alternatives] == ["NM_X1_Y1"]
    assert moved.devices[0].instances or moved.devices[1].instances
    assert moved.load_problem().block_of("X_XMN1").width == 4160
    assert library_fits(moved.load_problem(), pl) is None
    assert back.for_placement(_align_placement({})) is back  # no cells named: unchanged
    pl.source.cells["X_XMN1"] = "NOPE"
    with pytest.raises(LibraryError, match="not in the library"):
        back.for_placement(pl)


def test_align_export_records_the_drawn_cell_of_every_entry() -> None:
    from aicdo.backends.align import placement as alp

    fix = Path(__file__).parent.parent / "fixtures"
    dump = json.loads((fix / "align" / "placer_dump_ota5t.json").read_text())
    devices = ["XM1", "XM2", "XM3", "XM4", "XM5"]
    pl, _variant = alp.from_dump(dump, devices, 1, "ihp-sg13g2")
    assert pl.source is not None
    assert pl.source.cells == {
        "X_XM3_XM4": "SCM_PMOS_8458195_X2_Y1",
        "X_XM1_XM2": "DP_NMOS_B_83637742_X2_Y1",
        "X_XM5": "NMOS_S_7209655_X4_Y1",
    }


HIER = (
    ".subckt top a b vss\n"
    "X1 a b vss sub\n"
    "XR0 a b rppd w=0.5u l=2u m=1\n"
    ".ends top\n"
    ".subckt sub a b vss\n"
    "Xm1 a b vss vss sg13_lv_nmos w=1.04u l=0.13u nf=2 m=1\n"
    ".ends sub\n"
)


def test_hierarchical_run_still_gets_an_lvs_netlist(tmp_path: Path) -> None:
    work, pdk = _align_run(tmp_path)
    vfile = work / "1_topology" / "T.verilog.json"
    mods = json.loads(vfile.read_text())["modules"]
    vfile.write_text(json.dumps({"modules": [*mods, {"name": "SUB", "instances": []}]}))
    (tmp_path / "netlist_lvs.sp").write_text("stale")
    lib, msgs = build_library(
        base=tmp_path, workdir=work, top="T", source_text="", built_text=HIER.replace("top", "T"),
        rules=ihp.IHP_RULES, pdk="ihp-sg13g2", pdk_dir=pdk, tech=ihp_like_tech(), scale=1,
        drawn_l=True, bodies={("t", "xr0"): "vss"},
    )  # fmt: skip
    assert lib is None and "hierarchical" in msgs[0] and "netlist_lvs.sp" in msgs[-1]
    lvs = (tmp_path / "netlist_lvs.sp").read_text()
    assert ".subckt sub a b vss" in lvs and "X1 a b vss sub" in lvs  # hierarchy kept
    assert "m1 a b vss vss sg13_lv_nmos w=2.08u l=0.13u ng=2 m=1" in lvs  # total W, ng
    assert "XR0 a b vss rppd w=0.5u" in lvs  # the real three-terminal resistor
