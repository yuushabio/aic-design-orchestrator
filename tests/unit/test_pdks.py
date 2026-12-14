"""PDK descriptors (sky130A and IHP side by side), per-PDK roots, Tech from the sky130 tech LEF."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aicdo.api import create_app
from aicdo.backends.registry import BackendRegistry
from aicdo.core.engine import Engine
from aicdo.ir.physical import Tech, parse_layer_map, parse_tech_lef, tech_from_pdk
from aicdo.pdks import available_pdks, load_pdk, pdk_roots_of, resolve_pdk_root
from tests.conftest import make_engine

REAL_HOME = Path.home()  # captured before any test fakes $HOME

FIX = Path(__file__).parent.parent / "fixtures" / "pdk"


def _fake_root(base: Path, rel_files: list[str]) -> Path:
    for rel in rel_files:
        f = base / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x")
    return base


def test_both_pdks_are_shipped_and_have_what_a_design_needs() -> None:
    assert {"ihp-sg13g2", "sky130A"} <= set(available_pdks())
    sky = load_pdk("sky130A")
    assert sky.name == "sky130A" and sky.tech_lef and sky.layer_map and sky.layer_properties
    assert sky.drc["klayout"].endswith("sky130A_mr.drc") and sky.lvs["klayout"].endswith(".lvs")
    assert sky.lvs["netgen"].endswith("sky130A_setup.tcl") and sky.magic_rc and sky.xschem_rc
    assert sky.pin_datatype == 16 and sky.label_datatype == 5 and sky.lef_pads
    assert sky.drc_vars["feol"] == "true" and sky.lvs_vars["convert_subckts"] == "true"
    assert sky.tool_env() == {}  # no root yet
    assert (
        "unverified"
        not in (Path(__file__).parents[2] / "src/aicdo/pdks/data/sky130A.yaml").read_text()
    )


def test_pdk_devices_for_the_schematic_editor() -> None:
    """Every shipped PDK lists the primitives the schematic palette adds, with pins and defaults."""
    for name in ("ihp-sg13g2", "sky130A"):
        devs = load_pdk(name).devices
        kinds = {d.kind for d in devs}
        assert {"nmos", "pmos", "res", "cap"} <= kinds
        for d in devs:
            assert d.model and d.letter in {"X", "M", "R", "C", "Q", "D"}
            assert len(d.pins) == (4 if d.kind in ("nmos", "pmos") else len(d.pins))
            assert d.pins, d.model
    ihp = {d.model: d for d in load_pdk("ihp-sg13g2").devices}
    assert ihp["sg13_lv_nmos"].pins == ["D", "G", "S", "B"] and ihp["sg13_lv_nmos"].params["ng"]
    assert ihp["rppd"].pins == ["1", "2", "B"] and ihp["cap_cmim"].pins == ["1", "2"]


def test_pdk_devices_endpoint(tmp_path: Path) -> None:
    eng = make_engine(tmp_path / "p", BackendRegistry(discover=False))
    with TestClient(create_app(eng)) as c:
        r = c.get("/api/v1/pdks/ihp-sg13g2/devices")
        assert r.status_code == 200
        models = [d["model"] for d in r.json()]
        assert "sg13_lv_nmos" in models and "rppd" in models
        assert c.get("/api/v1/pdks/ihp/devices").status_code == 200  # alias
        assert c.get("/api/v1/pdks/nope/devices").status_code == 404


def test_sky130_simulation_setup_has_every_corner_for_both_simulators() -> None:
    sky = load_pdk("sky130A", "/pdk/sky130A")
    for sim in ("ngspice", "xyce"):
        assert sky.sim_setup(sim) is not None
        assert set(sky.sim_setup(sim).corners()) == {"tt", "ss", "ff", "sf", "fs"}  # type: ignore[union-attr]
        [(lib, section)] = sky.sim_libs(sim, "ss")
        assert lib == Path("/pdk/sky130A/libs.tech/ngspice/sky130.lib.spice") and section == "ss"


def test_deck_variants() -> None:
    ihp, sky = load_pdk("ihp-sg13g2"), load_pdk("sky130A")
    assert ihp.drc_deck_variants() == ["default", "maximal"]
    assert ihp.klayout_drc_deck("maximal").endswith("sg13g2_maximal.drc")  # type: ignore[union-attr]
    assert ihp.klayout_drc_deck(None) == ihp.drc["klayout"] == ihp.klayout_drc_deck("default")
    assert sky.drc_deck_variants() == ["default"] and sky.klayout_drc_deck("maximal") is None


def test_root_resolution_global_container_and_per_pdk(tmp_path: Path) -> None:
    sky_root = _fake_root(tmp_path / "PDKs" / "sky130A", ["libs.tech/klayout/tech/sky130A.map"])
    ihp_root = _fake_root(
        tmp_path / "PDKs" / "IHP-Open-PDK" / "ihp-sg13g2", ["libs.tech/klayout/tech/sg13g2.map"]
    )
    container = tmp_path / "PDKs"
    # a directory that holds both PDKs serves both
    assert load_pdk("sky130A", container).pdk_root == str(sky_root)
    assert load_pdk("ihp-sg13g2", container).pdk_root == str(ihp_root)
    # the PDK's own root stays as it is
    assert load_pdk("sky130A", sky_root).pdk_root == str(sky_root)
    # per-PDK roots win over the global one
    roots = {"sky130A": str(sky_root)}
    assert load_pdk("sky130A", ihp_root, roots).pdk_root == str(sky_root)
    assert load_pdk("ihp-sg13g2", ihp_root, roots).pdk_root == str(ihp_root)
    # unknown layout: the global root is used unchanged
    other = tmp_path / "elsewhere"
    other.mkdir()
    assert resolve_pdk_root(load_pdk("sky130A"), other) == str(other)
    assert resolve_pdk_root(load_pdk("sky130A"), None) is None
    assert pdk_roots_of(container) == {"sky130A": str(sky_root), "ihp-sg13g2": str(ihp_root)}


def test_engine_hands_each_design_its_own_pdk_root(
    tmp_path: Path, registry: BackendRegistry
) -> None:
    sky_root = _fake_root(tmp_path / "PDKs" / "sky130A", ["libs.tech/klayout/tech/sky130A.map"])
    ihp_root = _fake_root(
        tmp_path / "PDKs" / "IHP-Open-PDK" / "ihp-sg13g2", ["libs.tech/klayout/tech/sg13g2.map"]
    )
    eng: Engine = make_engine(
        tmp_path / "proj", registry, f'pdk = "ihp-sg13g2"\npdk_root = "{tmp_path / "PDKs"}"\n'
    )
    ctx_ihp = eng._ctx("fake", tmp_path / "r1")
    ctx_sky = eng._ctx("fake", tmp_path / "r2", pdk="sky130A")
    assert ctx_ihp.pdk == "ihp-sg13g2" and ctx_ihp.pdk_root == str(ihp_root)
    assert ctx_sky.pdk == "sky130A" and ctx_sky.pdk_root == str(sky_root)
    assert ctx_sky.pdk_roots["ihp-sg13g2"] == str(ihp_root)
    wire = type(ctx_sky).from_wire(ctx_sky.to_wire())  # worker round trip keeps the table
    assert wire.pdk_roots == ctx_sky.pdk_roots


def test_explicit_pdk_roots_table(tmp_path: Path, registry: BackendRegistry) -> None:
    eng = make_engine(
        tmp_path / "p",
        registry,
        'pdk = "sky130A"\n[pdk_roots]\nsky130A = "/opt/sky"\nihp-sg13g2 = "/opt/ihp"\n',
    )
    assert eng._ctx("fake", tmp_path / "r").pdk_root == "/opt/sky"
    assert eng._ctx("fake", tmp_path / "r", pdk="ihp-sg13g2").pdk_root == "/opt/ihp"


def test_api_lists_both_pdks(tmp_path: Path, registry: BackendRegistry) -> None:
    _fake_root(tmp_path / "PDKs" / "sky130A", ["libs.tech/klayout/tech/sky130A.map"])
    eng = make_engine(
        tmp_path / "p", registry, f'pdk = "sky130A"\npdk_root = "{tmp_path / "PDKs"}"\n'
    )
    with TestClient(create_app(eng)) as client:
        rows = {r["name"]: r for r in client.get("/api/v1/pdks").json()}
    assert set(rows) >= {"ihp-sg13g2", "sky130A"}
    assert rows["sky130A"]["installed"] is True and rows["sky130A"]["default"] is True
    assert rows["ihp-sg13g2"]["installed"] is False and rows["ihp-sg13g2"]["default"] is False
    assert rows["ihp-sg13g2"]["drc_variants"] == ["default", "maximal"]


def _sky_tech() -> Tech:
    desc = load_pdk("sky130A")
    lef = parse_tech_lef((FIX / "sky130_tech_excerpt.lef").read_text())
    gmap = parse_layer_map((FIX / "sky130A_excerpt.map").read_text())
    from aicdo.ir.physical import tech_from_lef

    return tech_from_lef(
        "sky130A",
        lef,
        gmap,
        fallback_layers={k: (v[0], v[1]) for k, v in desc.extra_layers.items()},
        pin_datatype=desc.pin_datatype,
        label_datatype=desc.label_datatype,
        lef_pads=desc.lef_pads,
        label_ports_only=desc.label_ports_only,
    )


def test_sky130_tech_from_the_tech_lef() -> None:
    tech = _sky_tech()
    assert [la.name for la in tech.layers] == ["li1", "met1", "met2", "met3"]  # li1 first
    assert [v.name for v in tech.vias] == ["mcon", "via", "via2"]  # licon has no layer below
    li1, met1, met2 = tech.layers[0], tech.layers[1], tech.layers[2]
    assert (li1.gds_layer, li1.gds_datatype, li1.direction) == (67, 20, "vertical")
    assert (met1.gds_layer, met1.direction, met1.width, met1.spacing) == (
        68,
        "horizontal",
        140,
        140,
    )
    assert met2.direction == "vertical" and li1.pin_datatype == 16
    assert (li1.min_area, met1.min_area) == (56100, 83000)
    mcon = tech.vias[0]
    assert (mcon.lower, mcon.upper, mcon.cut_width, mcon.cut_spacing) == ("li1", "met1", 170, 190)
    assert (mcon.endcap_lower, mcon.endcap_upper, mcon.enclosure_upper) == (0, 60, 30)
    assert tech.dbu_per_um == 1000 and tech.manufacturing_grid == 5
    assert tech.label_datatype == 5 and tech.label_ports_only


def test_the_shipped_descriptor_builds_the_tech_from_a_real_install() -> None:
    root = REAL_HOME / "Workspace/tools/PDKs/sky130A"
    if not root.is_dir():
        pytest.skip("sky130A not installed")
    tech = tech_from_pdk(load_pdk("sky130A", root), root)
    assert [la.name for la in tech.layers] == ["li1", "met1", "met2", "met3", "met4", "met5"]
    assert [v.name for v in tech.vias] == ["mcon", "via", "via2", "via3", "via4"]
    assert tech.boundary_layer is not None and tech.boundary_layer.gds_layer == 235
