"""MAGICAL on IHP SG13G2: LEF/techfile writer, Anaroute -> Routing mapping, stage dispatch."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends import magical as mg
from aicdo.backends.base import BackendContext
from aicdo.backends.magical import ihp, ihp_flow, plugins
from aicdo.backends.native import geometry as geo
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.physical import (
    IHP_SG13G2_EXTRA_LAYERS,
    LayerRect,
    Pin,
    PinRef,
    PlacedBlock,
    Rect,
    Routing,
    RoutingNet,
    RoutingProblem,
    Tech,
    parse_tech_lef,
    tech_from_lef,
)
from aicdo.ops.base import OpResult
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    LayoutCheckRequest,
    LayoutRefResult,
    PlaceRequest,
    RouteRequest,
)

SRC = Path(mg.__file__).parent

#: The parts of IHP's sg13g2_tech.lef the Tech is built from (Via1 has no WIDTH, as in the PDK).
LEF = """
UNITS
  DATABASE MICRONS 1000 ;
END UNITS
MANUFACTURINGGRID 0.005 ;
LAYER Cont
  TYPE CUT ;
  SPACING 0.18 ;
  WIDTH 0.16 ;
END Cont
LAYER Metal1
  TYPE ROUTING ;
  DIRECTION HORIZONTAL ;
  PITCH 0.48 0.42 ;
  WIDTH 0.16 ;
  SPACINGTABLE
  PARALLELRUNLENGTH 0.00 1.00
  WIDTH 0.00 0.18 0.18 ;
END Metal1
LAYER Via1
  TYPE CUT ;
  SPACING 0.22 ;
  ENCLOSURE BELOW 0.010 0.05 ;
  ENCLOSURE ABOVE 0.005 0.05 ;
END Via1
LAYER Metal2
  TYPE ROUTING ;
  DIRECTION VERTICAL ;
  PITCH 0.48 0.42 ;
  WIDTH 0.20 ;
  SPACINGTABLE
  PARALLELRUNLENGTH 0.00 1.00
  WIDTH 0.00 0.21 0.21 ;
END Metal2
LAYER Via2
  TYPE CUT ;
  SPACING 0.22 ;
  WIDTH 0.19 ;
  ENCLOSURE 0.005 0.05 ;
END Via2
LAYER Metal3
  TYPE ROUTING ;
  DIRECTION HORIZONTAL ;
  PITCH 0.48 0.42 ;
  WIDTH 0.20 ;
  SPACING 0.21 ;
END Metal3
LAYER TopVia1
  TYPE CUT ;
  SPACING 0.42 ;
  WIDTH 0.42 ;
END TopVia1
LAYER TopMetal1
  TYPE ROUTING ;
  DIRECTION VERTICAL ;
  PITCH 3.28 3.28 ;
  WIDTH 1.64 ;
  SPACING 1.64 ;
END TopMetal1
"""
GMAP = {
    "Metal1": (8, 0),
    "Via1": (19, 0),
    "Metal2": (10, 0),
    "Via2": (29, 0),
    "Metal3": (30, 0),
    "TopVia1": (125, 0),
    "TopMetal1": (126, 0),
}


def ihp_tech() -> Tech:
    return tech_from_lef(
        "ihp-sg13g2", parse_tech_lef(LEF), GMAP, fallback_layers=IHP_SG13G2_EXTRA_LAYERS
    )


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def host() -> Any:
    return _load("magical_plugin_host_ihp_test", SRC / "plugin_host.py")


# ---------------------------------------------------------------- tech completion


def test_anaroute_tech_completes_the_via_rules_from_the_deck() -> None:
    tech = ihp.anaroute_tech(ihp_tech())
    assert [la.name for la in tech.layers] == ["Metal1", "Metal2", "Metal3"]  # no TopMetal
    assert [v.name for v in tech.vias] == ["Via1", "Via2"]  # no TopVia
    via1 = tech.vias[0]
    assert via1.cut_width == 190  # the LEF has no WIDTH for Via1
    assert (via1.enclosure_lower, via1.enclosure_upper) == (10, 5)  # V1.c on Metal1
    assert tech.vias[1].cut_width == 190 and tech.vias[1].enclosure_lower == 5
    assert ihp.is_ihp(tech) and not ihp.is_ihp(plugins.mock_tech())


def test_router_options_and_simple_tech_file() -> None:
    tech = ihp.anaroute_tech(ihp_tech())
    opts = ihp.router_options(tech)
    assert opts["od_layer"] == 1 and opts["via_endcap"] == 50
    assert [(b["name"], b["gds_layer"]) for b in opts["base_layers"]] == [
        ("GatPoly", 5),
        ("Cont", 6),
    ]
    assert opts["min_area"]["Metal1"] == 90_000  # 0.09 um2 in dbu^2
    text = ihp.simple_tech_text(tech)
    assert "Metal1          8\n" in text and "Via2            29\n" in text


# ---------------------------------------------------------------- LEF / techfile golden snippets


def test_techfile_golden(host: Any, tmp_path: Path) -> None:
    tech = ihp.anaroute_tech(ihp_tech())
    host.write_techfile(tech.model_dump(mode="json"), str(tmp_path / "t"), ihp.router_options(tech))
    lines = (tmp_path / "t").read_text().splitlines()
    assert lines[0] == "techLayers("
    body = {ln.split()[1]: int(ln.split()[2]) for ln in lines if ln.startswith(" ( ")}
    # OD is the IHP active-area layer; Anaroute's GDS lands on the real layer numbers
    assert body == {
        "OD": 1,
        "GatPoly": 5,
        "Cont": 6,
        "Metal1": 8,
        "Metal2": 10,
        "Metal3": 30,
        "Via1": 19,
        "Via2": 29,
    }


def test_lef_golden_snippets(host: Any, tmp_path: Path) -> None:
    tech = ihp.anaroute_tech(ihp_tech())
    host.write_lef(tech.model_dump(mode="json"), str(tmp_path / "t.lef"), ihp.router_options(tech))
    lef = (tmp_path / "t.lef").read_text()
    # IHP base layers instead of the mock PO/CO; Anaroute needs them first
    assert lef.index("LAYER GatPoly") < lef.index("LAYER Cont") < lef.index("LAYER Metal1")
    assert "LAYER PO" not in lef and "LAYER CO\n" not in lef
    assert "MANUFACTURINGGRID 0.005000 ;" in lef
    assert (
        "LAYER Metal1\n  TYPE ROUTING ;\n  DIRECTION HORIZONTAL ;\n"
        "  PITCH 0.420000 0.420000 ;\n  WIDTH 0.160000 ;\n  AREA 0.090000 ;\n"
    ) in lef
    assert (
        "LAYER Metal2\n  TYPE ROUTING ;\n  DIRECTION VERTICAL ;\n  PITCH 0.480000 0.480000 ;" in lef
    )
    assert "LAYER Via1\n  TYPE CUT ;\n  SPACING 0.220000 ;\n  WIDTH 0.190000 ;\nEND Via1" in lef
    # default via Metal1 (horizontal) - Via1 - Metal2 (vertical): 0.19 um cut, pads long along
    # their own direction: endcap 0.05 along, 0.01 (Metal1) / 0.005 (Metal2) across the cut
    via = lef[lef.index("VIA VIA12_1C DEFAULT") : lef.index("END VIA12_1C\n")]
    assert "LAYER Metal1 ;\n        RECT -0.145000 -0.105000 0.145000 0.105000 ;" in via
    assert "LAYER Via1 ;\n        RECT -0.095000 -0.095000 0.095000 0.095000 ;" in via
    assert "LAYER Metal2 ;\n        RECT -0.100000 -0.145000 0.100000 0.145000 ;" in via
    assert "VIA VIA23_1C_H DEFAULT" in lef and "VIA VIA23_1C_V DEFAULT" in lef
    assert "VIARULE VIAG12 GENERATE" in lef  # Anaroute builds its multi-cut vias from these
    assert "    SPACING 0.410000 BY 0.410000 ;" in lef  # cut 0.19 + spacing 0.22


def test_mock_lef_and_techfile_are_unchanged_by_the_ihp_options(host: Any, tmp_path: Path) -> None:
    tech = plugins.mock_tech().model_dump(mode="json")
    host.write_lef(tech, str(tmp_path / "m.lef"))
    host.write_techfile(tech, str(tmp_path / "m.tf"))
    lef = (tmp_path / "m.lef").read_text()
    assert lef.index("LAYER PO") < lef.index("LAYER CO") < lef.index("LAYER M1")
    assert "  AREA 0.020000 ;" in lef
    assert "( OD" in (tmp_path / "m.tf").read_text() and "GatPoly" not in lef


# ---------------------------------------------------------------- Anaroute GDS -> Routing


class _Cell:
    def __init__(self, polys: dict[tuple[int, int], list[list[tuple[float, float]]]]) -> None:
        self.polys = polys

    def get_polygons(self, by_spec: bool = False) -> dict[tuple[int, int], Any]:
        return self.polys


class _Lib:
    """gdspy stand-in: `read_gds(path)` serves the polygons registered for the path."""

    files: dict[str, _Cell] = {}

    def __init__(self) -> None:
        self.cell: _Cell | None = None

    def read_gds(self, path: str) -> None:
        self.cell = self.files[path]

    def top_level(self) -> list[_Cell]:
        assert self.cell is not None
        return [self.cell]


class _Gdspy:
    GdsLibrary = _Lib


def rect(x1: float, y1: float, x2: float, y2: float) -> list[tuple[float, float]]:
    return [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]


def _routed_gds() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Pin A on Metal1; Anaroute adds a 2-cut Via1 on it, a Metal2 wire north to a second via
    and Metal1 pad/patch/wire rectangles (um)."""
    pin_a = rect(1.0, 1.0, 1.7, 1.2)  # Metal1 pin (horizontal strip)
    pin_b = rect(1.0, 6.0, 1.7, 6.2)
    _Lib.files = {
        "place.gds": _Cell({(8, 0): [pin_a, pin_b]}),
        "route.gds": _Cell(
            {
                (8, 0): [
                    pin_a,
                    pin_b,
                    rect(1.05, 0.955, 1.75, 1.245),  # pad of the lower via (2 cuts wide)
                    rect(1.05, 5.955, 1.75, 6.245),  # pad of the upper via
                    rect(1.0, 1.245, 1.01, 1.25),  # a patch: thinner than the metal
                ],
                (19, 0): [
                    rect(1.1, 1.005, 1.29, 1.195),
                    rect(1.51, 1.005, 1.7, 1.195),
                    rect(1.1, 6.005, 1.29, 6.195),
                    rect(1.51, 6.005, 1.7, 6.195),
                ],
                (10, 0): [
                    rect(1.05, 0.955, 1.75, 1.245),  # Metal2 pad of the lower via
                    rect(1.3, 1.245, 1.5, 5.955),  # the wire between the pads
                    rect(1.05, 5.955, 1.75, 6.245),
                ],
            }
        ),
    }
    tech = ihp.anaroute_tech(ihp_tech()).model_dump(mode="json")
    return tech, []


def test_anaroute_gds_becomes_wires_and_vias(host: Any) -> None:
    tech, _ = _routed_gds()
    wires, vias = host.extract_routing(_Gdspy, tech, "place.gds", "route.gds", {"via_endcap": 50})
    # one via per cut cluster (2 cuts each), at the middle of the cuts
    assert sorted((v["via"], v["x"], v["y"]) for v in vias) == [
        ("Via1", 1400, 1100),
        ("Via1", 1400, 6100),
    ]
    # the pads and the patch are not wires; the Metal2 wire is snapped onto the via centres
    assert len(wires) == 1
    w = wires[0]
    assert w["layer"] == "Metal2" and w["width"] == 200
    assert w["points"] == [{"x": 1400, "y": 1100}, {"x": 1400, "y": 6100}]


def test_nets_come_from_the_geometry_and_open_nets_are_reported(host: Any) -> None:
    tech, _ = _routed_gds()
    wires, vias = host.extract_routing(_Gdspy, tech, "place.gds", "route.gds", {"via_endcap": 50})
    shapes = host.routed_shapes(_Gdspy, tech, "place.gds", "route.gds")
    assert {s["layer"] for s in shapes} == {"Metal1", "Metal2", "Via1"}
    pins = [
        ("a", "Metal1", {"x1": 1000, "y1": 1000, "x2": 1700, "y2": 1200}),
        ("a", "Metal1", {"x1": 1000, "y1": 6000, "x2": 1700, "y2": 6200}),
        ("b", "Metal1", {"x1": 9000, "y1": 0, "x2": 9100, "y2": 100}),
        ("b", "Metal1", {"x1": 9000, "y1": 500, "x2": 9100, "y2": 600}),
    ]
    open_nets = host.attribute_nets(tech, wires, vias, pins, shapes)
    assert [w["net"] for w in wires] == ["a"] and {v["net"] for v in vias} == {"a"}
    assert open_nets == ["b"]  # a is joined through the vias and the wire; b is not routed


def test_shapes_are_written_as_is_with_pin_labels() -> None:
    tech = ihp.anaroute_tech(ihp_tech())
    pin = Pin(name="D", shapes=[LayerRect(layer="Metal1", rect=Rect(x1=0, y1=0, x2=700, y2=200))])
    problem = RoutingProblem(
        tech=tech,
        instances=[
            PlacedBlock(
                name="M1", block="b", x=0, y=0, bbox=Rect(x1=0, y1=0, x2=800, y2=300), pins=[pin]
            )
        ],
        nets=[RoutingNet(name="n1", pins=[PinRef(instance="M1", pin="D")])],
        region=Rect(x1=0, y1=0, x2=1000, y2=1000),
    )
    routing = Routing(
        shapes=[
            LayerRect(layer="Metal2", rect=Rect(x1=100, y1=0, x2=300, y2=900)),
            LayerRect(layer="Via1", rect=Rect(x1=105, y1=5, x2=295, y2=195)),
        ]
    )
    assert geo.validate_routing(problem, routing) == []
    boxes, texts = geo.routing_shapes(problem, routing)
    assert boxes == [
        {"l": 10, "d": 0, "x1": 100, "y1": 0, "x2": 300, "y2": 900},
        {"l": 19, "d": 0, "x1": 105, "y1": 5, "x2": 295, "y2": 195},
    ]
    assert [(t["text"], t["l"], t["d"]) for t in texts] == [("n1", 8, 25)]
    bad = Routing(shapes=[LayerRect(layer="Metal9", rect=Rect(x1=0, y1=0, x2=1, y2=1))])
    assert "unknown layer" in geo.validate_routing(problem, bad)[0]


def test_ihp_problem_keeps_metal1_to_metal_n(host: Any) -> None:
    tech = ihp_tech()
    pin = Pin(
        name="D",
        shapes=[
            LayerRect(layer="Metal1", rect=Rect(x1=0, y1=0, x2=700, y2=200)),
            LayerRect(layer="TopMetal1", rect=Rect(x1=0, y1=0, x2=700, y2=200)),
        ],
    )
    problem = RoutingProblem(
        tech=tech,
        instances=[
            PlacedBlock(
                name="M1", block="b", x=0, y=0, bbox=Rect(x1=0, y1=0, x2=800, y2=300), pins=[pin]
            )
        ],
        nets=[],
        region=Rect(x1=0, y1=0, x2=1000, y2=1000),
    )
    sent = plugins._ihp_problem(problem, 3)
    assert [la.name for la in sent.tech.layers] == ["Metal1", "Metal2", "Metal3"]
    assert [s.layer for s in sent.instances[0].pins[0].shapes] == ["Metal1"]
    assert len(problem.tech.layers) == 4  # the original is untouched
    msgs: list[str] = []
    plugins._note(msgs, tech)
    assert msgs == ["MAGICAL on IHP SG13G2 (real PDK geometry)"]
    mock_msgs: list[str] = []
    plugins._note(mock_msgs, plugins.mock_tech())
    assert "mock PDK" in mock_msgs[0]


# ---------------------------------------------------------------- stage dispatch


def _ctx(tmp_path: Path, pdk: str | None) -> BackendContext:
    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", pdk=pdk)


def test_the_ihp_path_is_chosen_by_option_or_design_pdk(tmp_path: Path) -> None:
    assert ihp_flow.wants_ihp(_ctx(tmp_path, "ihp-sg13g2"), {})
    assert ihp_flow.wants_ihp(_ctx(tmp_path, None), {"pdk": "ihp-sg13g2"})
    assert not ihp_flow.wants_ihp(_ctx(tmp_path, "ihp-sg13g2"), {"pdk": "mock"})
    assert not ihp_flow.wants_ihp(_ctx(tmp_path, None), {})
    assert ihp_flow.wants_ihp(_ctx(tmp_path, "sky130A"), {})  # sky130A has a profile too
    assert not ihp_flow.wants_ihp(_ctx(tmp_path, "mock65"), {})
    run = tmp_path / "routed"
    run.mkdir()
    (run / "problem.json").write_text("{}")
    assert ihp_flow.is_ihp_ref(LayoutRef(kind="native", run_dir=str(run)))
    assert ihp_flow.is_ihp_ref(LayoutRef(kind="gds", path=str(run / "routed.gds")))
    assert not ihp_flow.is_ihp_ref(LayoutRef(kind="gds", path=str(tmp_path / "x.gds")))
    assert not ihp_flow.is_ihp_ref(LayoutRef(kind="magical_run", run_dir=str(run)))
    assert not ihp_flow.is_ihp_ref(None)


class _FakeNative:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    async def handle(self, op: str, req: Any, ctx: BackendContext) -> OpResult:
        self.calls.append((op, req))
        kind = "gds" if op == "layout.route" else "native"
        ref = LayoutRef(kind=kind, backend="native", run_dir="/r", path="/r/routed.gds")
        return LayoutRefResult(ok=True, messages=[f"native {op}"], layout=ref)


async def test_the_ihp_path_runs_native_devices_ideaplace_and_anaroute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _FakeNative()
    monkeypatch.setattr(ihp_flow, "_native", lambda: fake)
    backend = mg.MagicalBackend()
    ctx = _ctx(tmp_path, "ihp-sg13g2")
    create = await backend.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=".subckt t a\n.ends t\n", name="t"),
        ctx,
    )
    assert create.ok and create.messages[0] == ihp_flow.PATH_NOTE
    assert "mock-PDK flow was not used" in create.messages[0]
    op, req = fake.calls[0]
    assert op == "layout.create_from_netlist" and req.options["pdk"] == "ihp-sg13g2"
    assert req.out_dir.endswith("/magical")  # inside the design/job magical run directory
    assert isinstance(create, LayoutRefResult) and create.layout is not None
    assert create.layout.backend == "magical"

    ref = LayoutRef(kind="native", backend="magical", run_dir="/r")
    placed = await backend.handle("layout.place", PlaceRequest(layout=ref, placer="rows"), ctx)
    assert placed.ok and "placer 'rows' ignored" in " ".join(placed.messages)
    assert fake.calls[1][1].placer == "magical.ideaplace"

    routed = await backend.handle("layout.route", RouteRequest(layout=ref), ctx)
    assert routed.ok and fake.calls[2][1].router == "magical.anaroute"
    assert isinstance(routed, LayoutRefResult) and routed.layout is not None
    assert routed.layout.kind == "gds" and routed.layout.backend == "magical"

    (tmp_path / "r").mkdir()
    checked = await backend.handle(
        "layout.check",
        LayoutCheckRequest(layout=LayoutRef(kind="native", run_dir=str(tmp_path / "r"))),
        ctx,
    )
    assert checked.ok and "verify.drc" in " ".join(checked.messages)


# ---- PDK-aware cell algorithms -------------------------------------------------------------


@pytest.mark.parametrize(
    ("pdk", "labels"),
    [
        (
            "ihp-sg13g2",
            [
                "Native PCell devices (IHP SG13G2)",
                "MAGICAL devices (IHP SG13G2 port)",
                "Device_generator (mock PDK)",
            ],
        ),
        ("sky130A", ["Native PCell devices (SKY130A)", "Device_generator (mock PDK)"]),
    ],
)
async def test_cell_algorithms_offer_native_pcells_when_the_pdk_has_a_profile(
    tmp_path: Path, pdk: str, labels: list[str]
) -> None:
    algs = await mg.MagicalBackend().algorithms("cell", _ctx(tmp_path, pdk))
    assert [a.label for a in algs] == labels
    assert [a.default for a in algs] == [True] + [False] * (len(labels) - 1)
    assert "x-request" not in algs[0].options_schema
    assert algs[-1].options_schema["x-request"] == {"pdk": "mock"}
    if pdk == "ihp-sg13g2":
        # the device source option is shown on both IHP algorithms; the port's one selects it
        native, own = algs[0], algs[1]
        prop = native.options_schema["properties"]["devices"]
        assert prop["enum"] == ["native", "magical"] and prop["default"] == "native"
        assert own.options_schema["x-request"] == {"devices": "magical"}
    else:
        assert "devices" not in algs[0].options_schema["properties"]


@pytest.mark.parametrize("pdk", [None, "mockPDK", "unknown"])
async def test_cell_algorithms_are_mock_only_without_a_profile(
    tmp_path: Path, pdk: str | None
) -> None:
    algs = await mg.MagicalBackend().algorithms("cell", _ctx(tmp_path, pdk))
    assert [a.name for a in algs] == ["device_generator"]
    assert algs[0].default


async def test_the_selected_cell_algorithm_drives_the_path(tmp_path: Path) -> None:
    algs = await mg.MagicalBackend().algorithms("cell", _ctx(tmp_path, "ihp-sg13g2"))
    ctx = _ctx(tmp_path, "ihp-sg13g2")
    native_opts: dict[str, Any] = dict(algs[0].options_schema.get("x-request") or {})
    mock_opts: dict[str, Any] = dict(algs[-1].options_schema["x-request"])
    own_opts: dict[str, Any] = dict(algs[1].options_schema["x-request"])
    assert ihp_flow.wants_ihp(ctx, native_opts) and ihp_flow.wants_ihp(ctx, own_opts)
    assert ihp_flow.devices_option(own_opts) == "magical"
    assert ihp_flow.devices_option(native_opts) == "native"
    assert not ihp_flow.wants_ihp(ctx, mock_opts)


# ---------------------------------------------------------------- pin access pre-check


def _access_problem(gate_x2: int = 2000) -> dict[str, Any]:
    """A 0.3 um gate pad `G` between two strips of other nets: `D` 200 nm left, `S` at `gate_x2`."""
    tech = ihp.anaroute_tech(ihp_tech()).model_dump(mode="json")

    def pin(name: str, x1: int, y1: int, x2: int, y2: int) -> dict[str, Any]:
        return {
            "name": name,
            "shapes": [{"layer": "Metal1", "rect": dict(x1=x1, y1=y1, x2=x2, y2=y2)}],
        }

    inst = {
        "name": "M1",
        "pins": [
            pin("G", 1400, 1000, 1700, 1300),
            pin("S", gate_x2, 0, gate_x2 + 160, 2000),
            pin("D", 1040, 0, 1200, 2000),
        ],
    }
    far = {"name": "M2", "pins": [pin("G", 9000, 1000, 9300, 1300)]}
    nets = [
        {"name": "n1", "pins": [{"instance": "M1", "pin": "G"}, {"instance": "M2", "pin": "G"}]},
        {"name": "vss", "pins": [{"instance": "M1", "pin": "S"}]},
        {"name": "vdd", "pins": [{"instance": "M1", "pin": "D"}]},
    ]
    return {"tech": tech, "instances": [inst, far], "nets": nets, "obstructions": []}


def test_pin_with_no_clean_via_landing_site_is_reported(host: Any) -> None:
    # strips 25 nm and 200 nm from the pad: no 290 nm via pad on it keeps 180 nm to both
    blocked = host.pin_access_blockers(_access_problem(1725), 100, 1400, 1000, 50)
    assert list(blocked) == [("M1", "G")]
    assert "M1.S" in blocked[("M1", "G")] and "180 nm" in blocked[("M1", "G")]


def test_pin_with_room_for_the_via_pad_is_reachable(host: Any) -> None:
    assert host.pin_access_blockers(_access_problem(2300), 100, 1400, 1000, 50) == {}


def test_pad_clearance_is_the_larger_axis_gap(host: Any) -> None:
    pad = (0, 0, 100, 100)
    assert host._pad_clearance(pad, [("a", (150, 0, 200, 100)), ("b", (130, 140, 200, 200))]) == (
        40,
        "b",
    )


def test_path_note_names_the_pdk_of_the_run(tmp_path: Path) -> None:
    note = ihp_flow.path_note(None, "ihp-sg13g2")
    assert "MAGICAL on IHP SG13G2: native devices" in note
    note = ihp_flow.path_note(None, "sky130A")
    assert "MAGICAL on SKY130A" in note and "IHP" not in note
    lib = tmp_path / "device_lib.json"
    lib.write_text('{"producer": "magical", "pdk": "sky130A", "cell": "c", "generator": "magical"}')
    note = ihp_flow.path_note(str(lib), "ihp-sg13g2")  # the library's PDK wins
    assert "MAGICAL on SKY130A: MAGICAL's own devices" in note


# ---------------------------------------------------------------- grid origin choice

_GATE_KEYS = {("M1", "G"), ("M2", "G")}  # the pins of the one net with more than one pin


def test_origin_shifts_cover_one_grid_period_nearest_first(host: Any) -> None:
    shifts = host.origin_shifts(100, 10)
    assert shifts[0] == 0 and sorted(shifts) == list(range(-50, 50, 10))
    assert all(s % 2 == 0 for s in shifts)  # router units are half nm: shifts stay even
    assert host.origin_shifts(100, 100) == [0]


def test_default_origin_is_kept_when_no_pin_is_blocked(host: Any) -> None:
    problem = _access_problem(2300)
    origin, cuts, blocked, moved = host.choose_grid_origin(
        problem, 100, (1400, 1000), 50, (1, 2), _GATE_KEYS
    )
    assert (origin, blocked, moved) == ((1400, 1000), {}, None)
    assert cuts == (1, 2) or cuts == (1, 1)  # the same plan the default origin gives
    assert cuts == host.plan_grid_access(problem, 100, (1400, 1000), 50, (1, 2), _GATE_KEYS)[0]


def test_blocked_pin_gets_the_nearest_origin_that_frees_it(host: Any) -> None:
    # Strips 140 nm left of the pad and 1900 right: a 290 nm via pad on it keeps 180 nm to both
    # only with its centre in x = 1525..1575, which the grid points 1500 and 1600 miss by 25.
    problem = _access_problem(1900)
    plan = host.plan_grid_access(problem, 100, (1400, 1000), 50, (1, 1), _GATE_KEYS)
    assert list(plan[1]) == [("M1", "G")]
    origin, _cuts, blocked, moved = host.choose_grid_origin(
        problem, 100, (1400, 1000), 50, (1, 1), _GATE_KEYS
    )
    assert blocked == {} and moved["before"] == [("M1", "G")] and moved["after"] == []
    dx, dy = moved["shift"]
    assert origin == (1400 + dx, 1000 + dy)
    assert dy == 0 and abs(dx) == 30  # the nearest shift in 10 nm steps; the lower one on a tie
    assert dx == -30
    assert origin[0] % 10 == 0 and origin[1] == 1000


def test_pin_no_origin_can_free_stays_blocked_with_the_default_origin(host: Any) -> None:
    problem = _access_problem(1725)  # strips 25 nm and 200 nm from the pad: no site at any origin
    origin, _cuts, blocked, moved = host.choose_grid_origin(
        problem, 100, (1400, 1000), 50, (1, 1), _GATE_KEYS
    )
    assert (origin, moved) == ((1400, 1000), None)
    assert list(blocked) == [("M1", "G")] and "180 nm" in blocked[("M1", "G")]


def test_origin_search_ignores_pins_of_single_pin_nets(host: Any) -> None:
    # the blocked pin is on a net of its own: nothing to route, so no reason to move the grid
    problem = _access_problem(1900)
    origin, _c, _b, moved = host.choose_grid_origin(problem, 100, (1400, 1000), 50, (1, 1), set())
    assert (origin, moved) == ((1400, 1000), None)


def test_origin_search_needs_strictly_fewer_blocked_pins(host: Any) -> None:
    problem = _access_problem(1725)
    # both gates are unreachable whatever the grid: equal counts never move the origin
    problem["instances"][1]["pins"][0]["shapes"][0]["rect"] = dict(
        x1=1400, y1=3000, x2=1700, y2=3300
    )
    problem["instances"][1]["pins"] += [
        {
            "name": "S",
            "shapes": [{"layer": "Metal1", "rect": dict(x1=1725, y1=2500, x2=1885, y2=3500)}],
        },
        {
            "name": "D",
            "shapes": [{"layer": "Metal1", "rect": dict(x1=1040, y1=2500, x2=1200, y2=3500)}],
        },
    ]
    problem["nets"][1]["pins"].append({"instance": "M2", "pin": "S"})
    problem["nets"][2]["pins"].append({"instance": "M2", "pin": "D"})
    keys = {("M1", "G"), ("M2", "G"), ("M1", "S"), ("M2", "S"), ("M1", "D"), ("M2", "D")}
    _o, _c, blocked, moved = host.choose_grid_origin(problem, 100, (1400, 1000), 50, (1, 1), keys)
    assert moved is None and {("M1", "G"), ("M2", "G")} <= set(blocked)


# ---------------------------------------------------------------- redundant via arrays


def _tech_dict() -> dict[str, Any]:
    return ihp.anaroute_tech(ihp_tech()).model_dump(mode="json")


def _mirrored_pair() -> tuple[dict[Any, list[Any]], list[Any]]:
    """Net n1 as Anaroute drew it for a self-symmetric net off the grid: two 1x2 Via1 arrays 40 nm
    apart at each end of a Metal2 run, all pads and wires drawn twice."""
    new: dict[Any, list[Any]] = {
        (19, 0): [],
        (8, 0): [(1530, 4810, 1730, 6210), (1570, 4810, 1770, 6210)],
        (10, 0): [(1530, 3910, 1730, 5010), (1570, 3910, 1770, 5010)],
    }
    for y in (3915, 4815):
        for x in (1370, 1780, 1330, 1740):  # arrays at 1370/1780 and 1330/1740
            new[(19, 0)].append((x, y, x + 190, y + 190))
        new[(8, 0)] += [(1280, y - 50, 1980, y + 240), (1320, y - 50, 2020, y + 240)]
        new[(10, 0)] += [(1280, y - 50, 1980, y + 240), (1320, y - 50, 2020, y + 240)]
    pins = [
        ("n1", "Metal1", {"x1": 1500, "y1": 3860, "x2": 1800, "y2": 4160}),
        ("n1", "Metal1", {"x1": 1500, "y1": 6000, "x2": 1800, "y2": 6300}),
    ]
    return new, pins


def test_overlapping_via_arrays_of_one_net_keep_one(host: Any) -> None:
    new, pins = _mirrored_pair()
    out, msgs, dropped = host.drop_redundant_vias(_tech_dict(), new, pins, 50)
    cuts = out[(19, 0)]
    assert len(cuts) == 4 and len(dropped[(19, 0)]) == 4
    # the lower-left array of each end stays whole, the other one goes whole
    assert sorted(c[0] for c in cuts) == [1330, 1330, 1740, 1740]
    assert sorted(c[0] for c in dropped[(19, 0)]) == [1370, 1370, 1780, 1780]
    assert out[(8, 0)] == new[(8, 0)] and out[(10, 0)] == new[(10, 0)]  # metal is never removed
    assert len(msgs) == 2 and all(
        m.startswith("removed a redundant Via1 array of net n1") for m in msgs
    )
    assert "connectivity and enclosure unchanged" in msgs[0]
    for a in cuts:  # what stays is clean: no two cuts closer than the 220 nm cut spacing
        for b in cuts:
            if a is not b and a[1] == b[1]:
                assert max(a[0] - b[2], b[0] - a[2]) >= 220


def test_array_with_more_cuts_stays(host: Any) -> None:
    new, pins = _mirrored_pair()
    new[(19, 0)] = [c for c in new[(19, 0)] if c[1] != 4815 or c[0] != 1780]  # one array has 1 cut
    out, _msgs, dropped = host.drop_redundant_vias(_tech_dict(), new, pins, 50)
    upper = sorted(c[0] for c in out[(19, 0)] if c[1] == 4815)
    assert upper == [1330, 1740]  # the whole 2-cut array stays, the 1-cut one is dropped
    assert sorted(c[0] for c in dropped[(19, 0)] if c[1] == 4815) == [1370]


def test_no_conflict_returns_the_shapes_untouched(host: Any) -> None:
    new, pins = _mirrored_pair()
    new[(19, 0)] = [c for c in new[(19, 0)] if c[0] in (1370, 1780)]  # one array per end
    out, msgs, dropped = host.drop_redundant_vias(_tech_dict(), new, pins, 50)
    assert out is new and msgs == [] and dropped == {}


def _spaced(x2: int) -> tuple[dict[Any, list[Any]], list[Any]]:
    """Two single cuts of two metal islands `x2` apart (the second cut starts at x2)."""
    new: dict[Any, list[Any]] = {
        (19, 0): [(1000, 1000, 1190, 1190), (x2, 1000, x2 + 190, 1190)],
        (8, 0): [(990, 990, 1200, 1200), (x2 - 10, 990, x2 + 200, 1200)],
        (10, 0): [(995, 995, 1195, 1195), (x2 - 5, 995, x2 + 195, 1195)],
    }
    pins = [
        ("a", "Metal1", {"x1": 900, "y1": 1000, "x2": 1100, "y2": 1100}),
        ("b", "Metal1", {"x1": x2 + 90, "y1": 1000, "x2": x2 + 300, "y2": 1100}),
    ]
    return new, pins


def test_arrays_of_different_nets_are_never_touched(host: Any) -> None:
    new, pins = _spaced(1100)  # 90 nm apart: a spacing error, but two nets
    out, msgs, dropped = host.drop_redundant_vias(_tech_dict(), new, pins, 0)
    assert out is new and msgs == [] and dropped == {}


def test_a_group_touching_two_nets_is_left_alone(host: Any) -> None:
    new, pins = _mirrored_pair()
    pins.append(("n2", "Metal1", {"x1": 1500, "y1": 4300, "x2": 1800, "y2": 4600}))
    pins.append(("n2", "Metal1", {"x1": 1500, "y1": 3860, "x2": 1800, "y2": 4160}))  # shorts
    out, msgs, dropped = host.drop_redundant_vias(_tech_dict(), new, pins, 50)
    assert out is new or len(out[(19, 0)]) == len(new[(19, 0)])
    assert msgs == [] and dropped == {}


def test_a_group_touching_no_pin_is_left_alone(host: Any) -> None:
    new, _pins = _mirrored_pair()
    out, msgs, _d = host.drop_redundant_vias(_tech_dict(), new, [], 50)
    assert len(out[(19, 0)]) == 8 and msgs == []


def test_array_that_joins_extra_metal_is_not_dropped(host: Any) -> None:
    # Cuts 40 nm apart (overlapping); the right one, x 1210..1240 of the second cut, is the only
    # connection to the Metal1 island X, so dropping it would split the net: refuse and warn.
    new: dict[Any, list[Any]] = {
        (19, 0): [(1000, 1000, 1190, 1190), (1050, 1000, 1240, 1190)],
        (8, 0): [(990, 990, 1200, 1200), (1210, 1000, 1400, 1190)],
        (10, 0): [(990, 990, 1250, 1200)],
    }
    pins = [
        ("n", "Metal1", {"x1": 900, "y1": 1000, "x2": 1100, "y2": 1100}),
        ("n", "Metal1", {"x1": 1300, "y1": 1000, "x2": 1500, "y2": 1100}),
    ]
    out, msgs, dropped = host.drop_redundant_vias(_tech_dict(), new, pins, 0)
    assert out is new and dropped == {}
    assert len(msgs) == 1 and msgs[0].startswith("warning: Via1 arrays of net n at")
    assert "joins metal that the other array does not" in msgs[0]  # dropping the right array
    assert "is not enclosed by Metal1" in msgs[0]  # dropping the left one leaves a straddling cut


def test_array_is_dropped_when_the_other_one_has_the_legal_enclosure(host: Any) -> None:
    # K (left) has its Metal1 flush with the cut: no 10 nm enclosure. D (right) is enclosed, so D
    # stays and K goes, although K comes first in the order.
    new: dict[Any, list[Any]] = {
        (19, 0): [(1000, 1000, 1190, 1190), (1040, 1000, 1230, 1190)],
        (8, 0): [(1000, 1000, 1190, 1190), (1030, 990, 1240, 1200)],
        (10, 0): [(990, 990, 1250, 1200)],
    }
    pins = [("n", "Metal1", {"x1": 1000, "y1": 1000, "x2": 1100, "y2": 1100})]
    out, msgs, dropped = host.drop_redundant_vias(_tech_dict(), new, pins, 0)
    assert out[(19, 0)] == [(1040, 1000, 1230, 1190)] and dropped[(19, 0)] == [
        (1000, 1000, 1190, 1190)
    ]
    assert len(msgs) == 1 and msgs[0].startswith("removed")  # no warning for the refused first try


def test_nothing_is_dropped_when_no_array_is_enclosed(host: Any) -> None:
    new: dict[Any, list[Any]] = {
        (19, 0): [(1000, 1000, 1190, 1190), (1040, 1000, 1230, 1190)],
        (8, 0): [(1000, 1000, 1230, 1190)],  # flush with both cuts
        (10, 0): [(1000, 1000, 1230, 1190)],
    }
    pins = [("n", "Metal1", {"x1": 1000, "y1": 1000, "x2": 1100, "y2": 1100})]
    out, msgs, dropped = host.drop_redundant_vias(_tech_dict(), new, pins, 0)
    assert out is new and dropped == {}
    assert (
        len(msgs) == 1 and "is not enclosed by Metal" in msgs[0] and msgs[0].startswith("warning")
    )


def _strip_case(metal1: list[Any]) -> tuple[dict[Any, list[Any]], list[Any]]:
    """Two Via1 cuts 40 nm apart; the Metal2 encloses both, the Metal1 (given) is what varies."""
    new: dict[Any, list[Any]] = {
        (19, 0): [(1000, 1000, 1190, 1190), (1040, 1000, 1230, 1190)],
        (8, 0): metal1,
        (10, 0): [(900, 900, 1330, 1290)],
    }
    return new, [("n", "Metal1", {"x1": 1000, "y1": 1000, "x2": 1100, "y2": 1100})]


def test_enclosure_is_checked_against_the_union_of_abutting_strips(host: Any) -> None:
    # No single Metal1 rectangle encloses the right cut (1040..1230 x 1000..1190) but three
    # abutting / overlapping strips do; the other cut is enclosed by the whole union too.
    strips = [(900, 900, 1330, 1000), (900, 1000, 1000, 1290), (1000, 1000, 1330, 1100),
              (1020, 1090, 1330, 1290)]  # fmt: skip
    new, pins = _strip_case(strips)
    out, msgs, dropped = host.drop_redundant_vias(_tech_dict(), new, pins, 0)
    assert len(dropped[(19, 0)]) == 1 and len(out[(19, 0)]) == 1
    assert len(msgs) == 1 and msgs[0].startswith("removed")


def test_a_gap_in_the_union_still_refuses_with_the_warning(host: Any) -> None:
    strips = [(900, 900, 1330, 1000), (900, 1000, 1330, 1100),
              (900, 1110, 1330, 1290)]  # fmt: skip  # 10 nm gap between the 2nd and 3rd strip
    new, pins = _strip_case(strips)
    out, msgs, dropped = host.drop_redundant_vias(_tech_dict(), new, pins, 0)
    assert out is new and dropped == {}
    assert len(msgs) == 1 and msgs[0].startswith("warning")
    assert "is not enclosed by Metal1" in msgs[0]


def test_enclosed_union_helper_exact_cases(host: Any) -> None:
    cut = (100, 100, 200, 200)
    one = [(90, 90, 210, 210)]
    assert host._enclosed(cut, one, 10, 10)
    assert not host._enclosed(cut, one, 11, 11)
    assert host._enclosed(cut, one, 10, 5)  # end smaller than side: side rules all round
    assert not host._enclosed(cut, [(90, 90, 210, 209)], 10, 10)
    # end cap on one axis only: x grown by 30, y by 10
    assert host._enclosed(cut, [(70, 90, 230, 210)], 10, 30)
    assert host._enclosed(cut, [(90, 70, 210, 230)], 10, 30)
    assert not host._enclosed(cut, [], 10, 10)
    # union of an L of strips with a one-unit hole is refused; closing the hole accepts it
    ring = [(90, 90, 210, 150), (90, 150, 150, 210), (151, 150, 210, 210)]
    assert not host._enclosed(cut, ring, 10, 10)
    assert host._enclosed(cut, [*ring, (150, 150, 151, 210)], 10, 10)


def test_extraction_keeps_the_pad_of_a_dropped_array_a_pad(host: Any) -> None:
    new, pins = _mirrored_pair()
    tech = _tech_dict()
    out, _msgs, dropped = host.drop_redundant_vias(tech, new, pins, 50)
    wires, vias = host.extract_routing(None, tech, "", "", {"via_endcap": 50}, out, dropped)
    assert [(v["x"], v["y"]) for v in sorted(vias, key=lambda v: v["y"])] == [
        (1630, 4010),
        (1630, 4910),
    ]
    # the 40 nm-wider pads of the dropped arrays are not turned into stub wires (width 290)
    assert wires and all(w["width"] == 200 for w in wires)
