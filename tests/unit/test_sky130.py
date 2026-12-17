"""SKY130A across the backends, without any tool: devices, pads, decks, MAGICAL, ALIGN, AICL."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from aicdo.backends.aicl.commands import map_process
from aicdo.backends.align import ihp as align_ihp
from aicdo.backends.base import BackendContext
from aicdo.backends.klayout.backend import KLayoutBackend, drc_variables, ground_net, lvs_variables
from aicdo.backends.magic import scripts as magic_scripts
from aicdo.backends.magical import ihp_flow, profiles
from aicdo.backends.magical.placement import (
    PLACER_NOTE,
    placement_from_nodes,
    relabel_native,
    write_placement,
)
from aicdo.backends.native import devices as dev
from aicdo.backends.native import geometry as geo
from aicdo.backends.native.scripts import build_script
from aicdo.ir.artifact import ArtifactKind
from aicdo.ir.geometry import Point
from aicdo.ir.netlist import parse_spice
from aicdo.ir.physical import (
    LayerRect,
    Pin,
    PinRef,
    PlacedBlock,
    Placement,
    PlacementSource,
    Rect,
    Routing,
    RoutingNet,
    RoutingProblem,
    ViaInst,
    Wire,
)
from aicdo.ops.catalogue import DrcRequest
from aicdo.pdks import load_pdk
from tests.unit.test_pdks import _sky_tech

OTA = Path(__file__).parent.parent / "fixtures" / "sky130" / "ota5t.spice"
FIX = Path(__file__).parent.parent / "fixtures" / "sky130"


# ---------------------------------------------------------------- native devices


def test_specs_from_the_sky130_ota() -> None:
    nl = parse_spice(OTA.read_text())
    specs = dev.specs_from_netlist(dev.pick_circuit(nl, "ota5t"), "sky130A")
    assert [s.name for s in specs] == ["XM1", "XM2", "XM3", "XM4", "XM5"]
    m1, m3, m5 = specs[0], specs[2], specs[4]
    assert (m1.params["w_nm"], m1.params["l_nm"], m1.params["ng"]) == (4000, 500, 2)
    assert m1.params["polarity"] == "n" and m1.nets == {
        "D": "n1",
        "G": "inp",
        "S": "tail",
        "B": "vss",
    }
    assert m3.params["polarity"] == "p" and m3.params["tied"] is True and "B" not in m3.nets
    assert m5.params["ng"] == 1 and specs[0].block == specs[1].block
    assert m1.block == "nmos_w4000_l500_ng2_b"


def test_sky130_numbers_are_micrometres_but_si_values_are_accepted() -> None:
    text = ".subckt a d g s\nXM1 d g s s sky130_fd_pr__nfet_01v8 w=4u l=500n nf=1\n.ends a\n"
    [spec] = dev.specs_from_netlist(parse_spice(text).subckts[0], "sky130A")
    assert (spec.params["w_nm"], spec.params["l_nm"]) == (4000, 500)


def test_sky130_rejects_ihp_models_and_multipliers() -> None:
    with pytest.raises(dev.DeviceError, match="sky130_fd_pr__nfet_01v8"):
        dev.specs_from_netlist(
            parse_spice(".subckt a x y\nXQ x y x y sg13_lv_nmos w=1u l=1u\n.ends a\n").subckts[0],
            "sky130A",
        )
    text = ".subckt a d g s\nXM1 d g s s sky130_fd_pr__nfet_01v8 w=1 l=0.15 mult=1.5\n.ends a\n"
    with pytest.raises(dev.DeviceError, match="not a positive integer"):
        dev.specs_from_netlist(parse_spice(text).subckts[0], "sky130A")
    # sky130 HV, resistors and capacitors have no generator: rejected naming the device
    for model in (
        "sky130_fd_pr__nfet_g5v0d10v5",
        "sky130_fd_pr__res_xhigh_po",
        "sky130_fd_pr__cap_mim_m3_1",
    ):
        text = f".subckt a d g s\nXM1 d g s s {model} w=1 l=1\n.ends a\n"
        with pytest.raises(dev.DeviceError, match="XM1.*not supported by the native engine"):
            dev.specs_from_netlist(parse_spice(text).subckts[0], "sky130A")


def test_lvs_spice_keeps_x_calls_and_writes_metres() -> None:
    circuit = dev.pick_circuit(parse_spice(OTA.read_text()), "ota5t")
    out = dev.lvs_spice(circuit, "sky130A")
    assert "XM1 n1 inp tail vss sky130_fd_pr__nfet_01v8 w=4u l=500n nf=2" in out
    assert "\nM1 " not in out  # the IHP flavour would rename XM1 to M1
    ihp = dev.lvs_spice(
        dev.pick_circuit(
            parse_spice(".subckt a d g s\nXM1 d g s s sg13_lv_nmos w=1u l=1u\n.ends a\n"), "a"
        )
    )
    assert "\nM1 d g s s sg13_lv_nmos" in ihp


def test_device_script_choice_depends_on_the_pdk() -> None:
    sky = build_script("devices", "sky130A")
    assert "licon" in sky.lower() and "sg13g2_pycell_lib" not in sky
    assert "sg13g2_pycell_lib" in build_script("devices", "ihp-sg13g2")
    assert "sg13g2_pycell_lib" in build_script("devices")  # default stays IHP
    compile(sky, "sky130_devices.py", "exec")  # the generated pya script parses


# ------------------------------------------------------- routing shapes on the sky130 stack


def _problem() -> RoutingProblem:
    tech = _sky_tech()
    pin = Pin(name="D", shapes=[LayerRect(layer="li1", rect=Rect(x1=0, y1=0, x2=170, y2=900))])
    return RoutingProblem(
        tech=tech,
        instances=[
            PlacedBlock(
                name="M1", block="b", x=0, y=0, bbox=Rect(x1=0, y1=0, x2=800, y2=900), pins=[pin]
            )
        ],
        nets=[
            RoutingNet(name="out", pins=[PinRef(instance="M1", pin="D")]),
            RoutingNet(name="n1", pins=[]),
        ],
        region=Rect(x1=0, y1=0, x2=2000, y2=2000),
    )


def test_via_pads_follow_the_lef_enclosures_and_minimum_area() -> None:
    p = _problem()
    routing = Routing(
        wires=[
            Wire(
                net="out", layer="met1", width=140, points=[Point(x=85, y=300), Point(x=800, y=300)]
            )
        ],
        vias=[ViaInst(net="out", via="mcon", x=85, y=300)],
    )
    boxes, texts = geo.routing_shapes(p, routing)
    by = {(b["l"], b["d"]): b for b in boxes}
    cut = by[(67, 44)]
    assert (cut["x2"] - cut["x1"], cut["y2"] - cut["y1"]) == (170, 170)
    pads = [
        b
        for b in boxes
        if (b["l"], b["d"]) == (68, 20) and b["y2"] - b["y1"] == 230  # wires are 140 high
    ]
    assert len(pads) == 1
    w, h = pads[0]["x2"] - pads[0]["x1"], pads[0]["y2"] - pads[0]["y1"]
    assert w * h >= 83000  # met1 area rule; 0.03 side enclosure around the 0.17 cut
    assert all(pads[0][k] % 5 == 0 for k in ("x1", "y1", "x2", "y2"))  # edges on the 5 nm grid
    assert all(b.get("net") == "out" for b in boxes)
    assert geo.close_spacing(p.tech)["68:20"] == 140 and "67:20" not in geo.close_spacing(p.tech)
    # labels: datatype 5 (li1 label) and only port nets with label_ports_only
    assert [(t["l"], t["d"], t["text"]) for t in texts] == [(67, 5, "out")]
    assert geo.pin_labels(p, ["n1"]) == []
    assert len(geo.pin_labels(p, ["OUT"])) == 1


# ---------------------------------------------------------------- KLayout deck variables


def test_deck_variables_carry_the_sky130_names(tmp_path: Path) -> None:
    deck = tmp_path / "sky130A_mr.drc"
    v = drc_variables(
        deck, "x.gds", "top", tmp_path / "r.lyrdb", tmp_path / "l.log", 4, {"feol": "true"}
    )
    assert v["top_cell"] == v["topcell"] == "top" and v["thr"] == v["threads"] == "4"
    assert v["feol"] == "true" and v["input"] == "x.gds"
    lv = lvs_variables(
        "x.gds", "top", "n.sp", tmp_path / "r", tmp_path / "l", tmp_path / "e", {"lvs_sub": "vss"}
    )
    assert lv["top_cell"] == "top" and lv["lvs_sub"] == "vss"


def test_ground_net_comes_from_the_netlist_ports() -> None:
    assert ground_net(OTA.read_text(), "ota5t") == "vss"
    assert ground_net(".subckt a x gnd\n.ends a\n", None) == "gnd"
    assert ground_net(".subckt a x y\n.ends a\n", "a") is None


async def test_drc_deck_variant_selection(tmp_path: Path) -> None:
    be = KLayoutBackend()
    ctx = BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run", pdk="ihp-sg13g2", pdk_root=str(tmp_path)
    )
    deck, err = be._deck(
        "drc", DrcRequest(layout_path="a.gds", options={"deck_variant": "maximal"}), ctx
    )
    assert err == "" and deck is not None and deck.name == "sg13g2_maximal.drc"
    deck, _ = be._deck("drc", DrcRequest(layout_path="a.gds"), ctx)
    assert deck is not None and deck.name == "ihp-sg13g2.drc"
    deck, err = be._deck(
        "drc", DrcRequest(layout_path="a.gds", options={"deck_variant": "nope"}), ctx
    )
    assert deck is None and "default, maximal" in err
    ctx.settings["deck_variant"] = "maximal"  # the backend setting is the default
    deck, _ = be._deck("drc", DrcRequest(layout_path="a.gds"), ctx)
    assert deck is not None and deck.name == "sg13g2_maximal.drc"
    sky = BackendContext(
        project_root=tmp_path, run_dir=tmp_path, pdk="sky130A", pdk_root=str(tmp_path)
    )
    deck, err = be._deck(
        "drc", DrcRequest(layout_path="a.gds", options={"deck_variant": "maximal"}), sky
    )
    assert deck is None and "sky130A has no DRC deck variant 'maximal'" in err


# ---------------------------------------------------------------- Magic


def test_magic_ports_and_environment() -> None:
    plain = magic_scripts.extract_script("a.gds", "top", "o.spice", True)
    ported = magic_scripts.extract_script("a.gds", "top", "o.spice", True, make_ports=True)
    assert "port makeall" not in plain and ported.index("port makeall") < ported.index(
        "extract all"
    )
    sky = load_pdk("sky130A", "/pdks/sky130A")
    assert sky.magic_ports and sky.tool_env() == {"PDK_ROOT": "/pdks", "PDK": "sky130A"}
    assert load_pdk("ihp-sg13g2", "/x").magic_ports


# ---------------------------------------------------------------- MAGICAL


def test_magical_profiles_are_per_pdk() -> None:
    assert profiles.profile_for("sky130A") is profiles.SKY130A is profiles.profile_for("sky130")
    assert (
        profiles.profile_for("ihp-sg13g2") is profiles.IHP
        and profiles.profile_for("mock65") is None
    )
    tech = _sky_tech()
    at = profiles.anaroute_tech(tech, profiles.SKY130A)
    assert [la.name for la in at.layers] == ["li1", "met1", "met2", "met3"]
    for v in at.vias:  # symmetric, lower >= upper: what Anaroute's via rule parser asserts
        assert v.enclosure_lower == v.enclosure_upper
        assert (v.enclosure_lower or 0) >= 65 and v.cut_width
    opts = profiles.router_options(tech, profiles.SKY130A)
    assert opts["od_layer"] == 65 and opts["via_endcap"] == 65
    assert [b["name"] for b in opts["base_layers"]] == ["poly", "licon1"]
    assert opts["min_area"]["met1"] == 83000 and opts["min_area"]["li1"] == 56100
    text = profiles.simple_tech_text(tech, profiles.SKY130A)
    assert "diff" in text and "li1" in text and "mcon" in text


def test_ihp_wrappers_still_give_the_ihp_numbers() -> None:
    from aicdo.backends.magical import ihp

    assert ihp.OD_LAYER == 1 and ihp.GRID_STEP_NM == 100 and ihp.MASTERSLICE == "GatPoly"
    assert ihp_flow.wants_ihp(
        BackendContext(project_root=Path("."), run_dir=Path("."), pdk="sky130A"), {}
    )


def test_magical_placement_export(tmp_path: Path) -> None:
    nodes = [
        {"name": "XM1", "block": "n", "x": 100, "y": 200, "w": 800, "h": 600, "flip": False},
        {"name": "XM2", "block": "n", "x": 1100, "y": 200, "w": 800, "h": 600, "flip": True},
    ]
    pl = placement_from_nodes(nodes, "sky130A", "ota", {"hpwl_um": 3.5})
    assert [(p.name, p.x, p.y, p.orient) for p in pl.placements] == [
        ("XM1", 100, 200, "R0"),
        ("XM2", 1100, 200, "MX"),
    ]
    src = pl.source
    assert (
        src is not None
        and src.backend == "magical"
        and src.pdk == "sky130A"
        and src.dbu_per_um == 1000
    )
    assert src.devices == {"XM1": "XM1", "XM2": "XM2"} and src.sizes["XM2"] == (800, 600)
    art = write_placement(tmp_path, pl)
    assert art.kind == ArtifactKind.PLACEMENT and Path(art.path).name == "placement.json"
    back = Placement.model_validate_json(Path(art.path).read_text())
    assert back == pl and back.metrics["hpwl_um"] == 3.5


def test_relabel_native_marks_the_placement_as_magicals(tmp_path: Path) -> None:
    assert relabel_native(tmp_path) is None  # no placement.json yet
    native = Placement(
        placements=[],
        source=PlacementSource(backend="native", pdk="ihp-sg13g2", cell="ota", notes=["x"]),
    )
    (tmp_path / "placement.json").write_text(json.dumps(native.model_dump(mode="json")))
    art = relabel_native(tmp_path)
    assert art is not None and art.kind == ArtifactKind.PLACEMENT
    src = Placement.model_validate_json((tmp_path / "placement.json").read_text()).source
    assert src is not None and src.backend == "magical" and src.notes == ["x", PLACER_NOTE]
    relabel_native(tmp_path)  # idempotent
    again = Placement.model_validate_json((tmp_path / "placement.json").read_text()).source
    assert again is not None and again.notes.count(PLACER_NOTE) == 1


# ---------------------------------------------------------------- ALIGN


def test_align_rules_by_name_and_dir() -> None:
    assert align_ihp.rules_for_name("sky130A") is align_ihp.SKY130_RULES
    assert align_ihp.rules_for_name("SKY130_PDK") is align_ihp.SKY130_RULES
    assert align_ihp.rules_for_name("ihp-sg13g2") is align_ihp.IHP_RULES
    assert align_ihp.rules_for_name("Bulk65nm_Mock_PDK") is None
    assert align_ihp.rules_for_dir(align_ihp.BUNDLED_SKY130) is align_ihp.SKY130_RULES
    assert align_ihp.rules_for_dir(align_ihp.BUNDLED_PDK) is align_ihp.IHP_RULES
    assert align_ihp.resolve_pdk_dir({}, align_ihp.SKY130_RULES) == align_ihp.BUNDLED_SKY130
    assert (align_ihp.BUNDLED_SKY130 / "NOTICE").is_file() and (
        align_ihp.BUNDLED_SKY130 / "LICENSE"
    ).is_file()


def test_align_sky130_netlist_goes_to_metres_and_is_checked() -> None:
    text, warns = align_ihp.prepare_netlist(
        (FIX / "align_ota5t.sp").read_text(), rules=align_ihp.SKY130_RULES
    )
    assert "w=2.1e-06" in text and "l=1.5e-07" in text and warns == []
    # what write_spice makes of 0.15 (`150m`) is read as micrometres, too
    assert "l=1.5e-07" in align_ihp.to_si(
        ".subckt a\nXM1 d g s b sky130_fd_pr__nfet_01v8 w=1 l=150m nf=2\n.ends\n"
    )


def test_align_sky130_width_rules_and_quantizer() -> None:
    bad = (FIX / "ota5t.spice").read_text()  # 4 um is not a multiple of 210 nm
    with pytest.raises(align_ihp.IhpPdkError, match=r"not a multiple of 210 nm .*3990 or 4200"):
        align_ihp.prepare_netlist(bad, rules=align_ihp.SKY130_RULES)
    fixed, warns = align_ihp.prepare_netlist(bad, quantize=True, rules=align_ihp.SKY130_RULES)
    assert warns and all(w.startswith(align_ihp.ADJUSTED) for w in warns if "adjusted" in w)
    errors, _ = align_ihp.check_text(fixed, align_ihp.SKY130_RULES)
    assert errors == []
    new_w, nf, m = align_ihp.quantize_widths(4000, 2, 1, align_ihp.SKY130_RULES)
    assert new_w % 210 == 0 and new_w <= 12 * 210 and nf % 2 == 0
    assert abs(new_w * nf * m - 8000) <= 0.05 * 8000


def test_align_ihp_rules_are_unchanged() -> None:
    errors, _ = align_ihp.check_text(
        ".subckt a d g s\nXM1 d g s s sg13_lv_nmos w=1.3u l=0.13u nf=2\n.ends a\n"
    )
    assert errors == []  # 1.3 um = 5 x 260 nm


# ---------------------------------------------------------------- AICL


def test_aicl_process_names() -> None:
    assert map_process("sky130A") == map_process("sky130") == "sky130A"
    assert map_process("ihp-sg13g2") == "ihpSG13G2"
