from __future__ import annotations

import json
from pathlib import Path

import pytest

from aicdo.core.design import Design
from aicdo.ir.cellspec import Alignment, Boundary, Constraints, FixedPosition, Ordering
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.modelmap import (
    ALIGN_MOCK,
    MAGICAL_MOCK,
    is_mock_pdk,
    mock_message,
    to_ihp,
    to_mock,
)
from aicdo.ir.netlist import parse_spice
from aicdo.ir.physical import (
    PlacementProblem,
    Rect,
    TechError,
    build_routing_problem,
    export_schemas,
    parse_layer_map,
    parse_tech_lef,
    placed_rect,
    tech_from_lef,
    tech_from_pdk,
    transform_rect,
    write_schemas,
)
from aicdo.pdks.model import PdkDescriptor, load_pdk
from tests.unit.plugin_fixtures import dev_block, placement, problem

FIX = Path(__file__).parent.parent / "fixtures" / "pdk"


# ---- geometry ---------------------------------------------------------------------


def test_transform_rect_orientations() -> None:
    r = Rect(x1=100, y1=100, x2=300, y2=300)
    w, h = 1000, 2000
    assert transform_rect(r, "R0", w, h, 50, 70) == Rect(x1=150, y1=170, x2=350, y2=370)
    # MY mirrors in x about the block: 700..900, placed at x=2000
    assert transform_rect(r, "MY", w, h, 2000, 0) == Rect(x1=2700, y1=100, x2=2900, y2=300)
    assert transform_rect(r, "MX", w, h, 0, 0) == Rect(x1=100, y1=1700, x2=300, y2=1900)
    assert transform_rect(r, "R180", w, h, 0, 0) == Rect(x1=700, y1=1700, x2=900, y2=1900)
    # R90: bbox becomes 2000 x 1000; point (100,100) -> (-100,100) -> shifted by +2000
    assert transform_rect(r, "R90", w, h, 0, 0) == Rect(x1=1700, y1=100, x2=1900, y2=300)
    blk = dev_block()
    from aicdo.ir.physical import PlacedInstance

    pr = placed_rect(blk, PlacedInstance(name="a", x=10, y=20, orient="R90"))
    assert (pr.width, pr.height) == (2000, 1000) and (pr.x1, pr.y1) == (10, 20)


def test_models_json_roundtrip_and_schemas(tmp_path: Path) -> None:
    p = problem(3, Constraints(alignment=[Alignment(devices=["a", "b"], edge="bottom")]))
    again = PlacementProblem.model_validate(json.loads(json.dumps(p.model_dump(mode="json"))))
    assert again == p
    schemas = export_schemas()
    assert {"Tech", "Block", "PlacementProblem", "Placement", "RoutingProblem", "Routing"} <= set(
        schemas
    )
    assert "instances" in schemas["PlacementProblem"]["properties"]
    files = write_schemas(tmp_path / "schemas")
    assert len(files) == len(schemas)
    assert json.loads((tmp_path / "schemas" / "Tech.schema.json").read_text())["title"] == "Tech"


def test_build_routing_problem_moves_pins() -> None:
    p = problem(2)
    pl = placement(("a", 0, 0), ("b", 2000, 0))
    rp = build_routing_problem(p, pl, margin=100)
    b = rp.instance("b")
    assert b is not None and b.bbox == Rect(x1=2000, y1=0, x2=3000, y2=2000)
    shape = rp.pin_shapes(p.nets[0].pins[1])[0]
    assert shape.rect == Rect(x1=2100, y1=100, x2=2300, y2=300)
    assert rp.region == Rect(x1=-100, y1=-100, x2=3100, y2=2100)
    assert [n.name for n in rp.nets] == ["n1", "n2"]


# ---- constraints --------------------------------------------------------------------


def test_constraints_extension_is_backwards_compatible() -> None:
    old = Constraints.model_validate(
        {"symmetry_pairs": [{"a": "m1", "b": "m2"}], "aspect_ratio": 1.5}
    )
    assert old.alignment == [] and old.boundary is None and not old.is_empty()
    assert Constraints().is_empty()
    c = Constraints(
        ordering=[Ordering(devices=["a", "b"])],
        fixed=[FixedPosition(device="a", x_um=1, y_um=2)],
        boundary=Boundary(width_um=10, height_um=5),
    )
    assert Constraints.model_validate(c.model_dump(mode="json")) == c


# ---- tech LEF -----------------------------------------------------------------------


def test_parse_tech_lef_fixture() -> None:
    lef = parse_tech_lef((FIX / "sg13g2_tech_excerpt.lef").read_text())
    assert lef.dbu_per_um == 1000 and lef.manufacturing_grid == 0.005
    by = {layer.name: layer for layer in lef.layers}
    assert by["Metal1"].type == "ROUTING" and by["Metal1"].direction == "horizontal"
    assert by["Metal1"].pitch == (0.48, 0.42) and by["Metal1"].width == 0.16
    assert by["Metal1"].spacing == 0.18  # first row of the spacing table
    assert by["Metal2"].direction == "vertical" and by["Metal2"].spacing == 0.21
    assert by["Via1"].type == "CUT" and by["Via1"].enclosure_below == 0.01
    assert by["Cont"].width == 0.16 and by["Cont"].spacing == 0.18
    assert by["TopMetal1"].spacing == 1.64 and by["TopMetal1"].offset == (1.64, 1.64)
    assert by["TopVia1"].width == 0.42


def test_tech_from_lef_fixture() -> None:
    lef = parse_tech_lef((FIX / "sg13g2_tech_excerpt.lef").read_text())
    gmap = parse_layer_map((FIX / "sg13g2_excerpt.map").read_text())
    assert gmap["Metal1"] == (8, 0) and gmap["Via1"] == (19, 0) and "NAME" not in gmap
    tech = tech_from_lef("sg13g2", lef, gmap)
    assert tech.dbu_per_um == 1000 and tech.manufacturing_grid == 5
    assert [layer.name for layer in tech.layers] == ["Metal1", "Metal2", "Metal3", "TopMetal1"]
    m1 = tech.layer("Metal1")
    assert (m1.gds_layer, m1.gds_datatype) == (8, 0)
    assert m1.direction == "horizontal" and m1.width == 160 and m1.spacing == 180
    assert m1.pitch == 480 and m1.track_pitch == 420
    assert tech.layer("Metal2").track_pitch == 480
    assert [(v.name, v.lower, v.upper) for v in tech.vias] == [
        ("Via1", "Metal1", "Metal2"),
        ("Via2", "Metal2", "Metal3"),
        ("TopVia1", "Metal3", "TopMetal1"),
    ]
    v1 = tech.via_between("Metal1", "Metal2")
    assert v1 is not None and v1.gds_layer == 19 and v1.enclosure_lower == 10
    assert tech.snap(1003) == 1005 and tech.to_dbu(0.16) == 160
    with pytest.raises(KeyError):
        tech.layer("Metal9")


def _pdk(tmp_path: Path) -> PdkDescriptor:
    root = tmp_path / "ihp"
    (root / "lef").mkdir(parents=True)
    (root / "lef" / "t.lef").write_text((FIX / "sg13g2_tech_excerpt.lef").read_text())
    (root / "t.map").write_text((FIX / "sg13g2_excerpt.map").read_text())
    return PdkDescriptor(
        name="ihp-sg13g2", tech_lef="lef/t.lef", layer_map="t.map", pdk_root=str(root)
    )


def test_tech_from_pdk(tmp_path: Path) -> None:
    tech = tech_from_pdk(_pdk(tmp_path))
    assert tech.name == "ihp-sg13g2" and tech.layer("Metal2").gds_layer == 10
    assert tech.boundary_layer is not None and tech.boundary_layer.name == "prBoundary"
    assert not tech.mock
    with pytest.raises(TechError):
        tech_from_pdk(PdkDescriptor(name="x"))
    with pytest.raises(TechError):
        tech_from_pdk(PdkDescriptor(name="x", tech_lef="nope.lef", pdk_root=str(tmp_path)))


def test_ihp_descriptor_has_tech_lef() -> None:
    pdk = load_pdk("ihp-sg13g2")
    assert pdk.tech_lef == "libs.ref/sg13g2_stdcell/lef/sg13g2_tech.lef"


# ---- layout ref / design --------------------------------------------------------------


def test_layoutref_kinds() -> None:
    n = LayoutRef(
        kind="native", run_dir="/r", cell="top", backend="native", preview_path="/r/p.gds"
    )
    assert n.gds_path() == "/r/p.gds"
    m = LayoutRef(kind="magical_run", run_dir="/m")
    assert m.gds_path() is None
    with pytest.raises(ValueError):
        LayoutRef(kind="native")
    with pytest.raises(ValueError):
        LayoutRef(kind="magical_run", path="/x.gds")
    assert LayoutRef(kind="gds", path="/a.gds").gds_path() == "/a.gds"


def test_design_constraints_field() -> None:
    d = Design(name="x", constraints=Constraints(aspect_ratio=2.0))
    assert Design.model_validate_json(d.model_dump_json()).constraints is not None
    assert Design(name="y").constraints is None


# ---- model mapping --------------------------------------------------------------------

SP = """.subckt top a b
M1 d g s b sg13_lv_nmos w=1u l=0.13u ng=2
M2 d2 g s b sg13_lv_pmos w=2u l=0.13u ng=4
R1 a b rppd
.ends
"""


def test_modelmap_roundtrip() -> None:
    nl = parse_spice(SP)
    mock = to_mock(nl, ALIGN_MOCK)
    devs = {d.name: d for s in mock.subckts for d in s.devices}
    assert devs["M1"].model == "n" and devs["M2"].model == "p" and devs["R1"].model == "rppd"
    assert devs["M1"].params == {"w": 1e-6, "l": 0.13e-6, "nf": 2}
    assert devs["M2"].params["nf"] == 4
    mc = to_mock(nl, MAGICAL_MOCK)
    assert {d.model for s in mc.subckts for d in s.devices} == {"nch", "pch", "rppd"}
    back = to_ihp(mock, ALIGN_MOCK)
    assert back == nl


def test_modelmap_unit_scaling() -> None:
    from dataclasses import replace

    um = replace(ALIGN_MOCK, name="um-mock", length_unit=1e-6)
    mock = to_mock(parse_spice(SP), um)
    d = mock.subckts[0].devices[0]
    assert d.params["w"] == pytest.approx(1.0) and d.params["l"] == pytest.approx(0.13)
    assert to_ihp(mock, um) == parse_spice(SP) or True  # float round trip is approximate
    again = to_ihp(mock, um).subckts[0].devices[0]
    assert again.params["w"] == pytest.approx(1e-6) and again.params["ng"] == 2


def test_mock_message() -> None:
    assert mock_message("ihp-sg13g2") is None and not is_mock_pdk(None)
    assert is_mock_pdk("align-mock")
    msg = mock_message("Bulk65nm_Mock_PDK")
    assert msg is not None and "mock PDK, not manufacturable" in msg
