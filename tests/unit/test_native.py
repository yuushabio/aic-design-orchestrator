"""Native engine pieces without KLayout: devices, legalisation, shapes, plugin I/O."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.native import NativeBackend, NativeError
from aicdo.backends.native import devices as dev
from aicdo.backends.native import geometry as geo
from aicdo.backends.native import grid_instances as geo_grid
from aicdo.backends.native.scripts import build_script
from aicdo.ir.geometry import Point
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import parse_spice
from aicdo.ir.physical import (
    PlacedInstance,
    Placement,
    Routing,
    ViaInst,
    Wire,
    build_routing_problem,
)
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    NetlistAnalyzeRequest,
    PlaceRequest,
    RouteRequest,
)
from tests.unit.test_reference_plugins import OTA, diffpair_problem, ihp_like_tech

FIXTURE = Path(__file__).parent.parent / "fixtures" / "xschem" / "ota5t.spice"


def test_specs_from_ota5t() -> None:
    nl = parse_spice(FIXTURE.read_text())
    specs = dev.specs_from_netlist(dev.pick_circuit(nl, "ota5t"))
    assert [s.name for s in specs] == ["XM1", "XM2", "XM3", "XM4", "XM5"]
    m1 = specs[0]
    assert m1.params["polarity"] == "n" and m1.params["ng"] == 2 and m1.params["tied"] is False
    assert m1.nets == {"D": "n1", "G": "inp", "S": "tail", "B": "vss"}
    m3 = specs[2]  # bulk == source: tied to the source strap, no B pin
    assert m3.params["tied"] is True and "B" not in m3.nets
    assert specs[0].block == specs[1].block  # identical devices share one cell


def test_unsupported_device_is_an_error() -> None:
    nl = parse_spice(".subckt a x y\nXQ1 x y sg13_hv_nmos_bogus w=1u l=1u\n.ends a\n")
    with pytest.raises(dev.DeviceError, match="not supported"):
        dev.specs_from_netlist(nl.subckts[0])


def test_lvs_spice_turns_x_transistors_into_m_cards() -> None:
    text = dev.lvs_spice(dev.pick_circuit(parse_spice(FIXTURE.read_text()), None))
    assert "\nM1 n1 inp tail vss sg13_lv_nmos" in text and "XM1" not in text


def test_legalize_snaps_and_removes_overlap() -> None:
    prob = diffpair_problem()
    names = [i.name for i in prob.instances]
    pl = Placement(
        placements=[PlacedInstance(name=n, x=3 + k * 100, y=2) for k, n in enumerate(names)]
    )
    out, msgs = geo.legalize(prob, pl)
    assert msgs  # overlapping blocks were pushed apart
    from aicdo.plugins.metrics import placement_metrics

    assert placement_metrics(prob, out).overlap_pairs == 0
    assert all(p.x % 5 == 0 and p.y % 5 == 0 for p in out.placements)


def test_legalize_rejects_bad_placements() -> None:
    prob = diffpair_problem()
    with pytest.raises(geo.PlacementError, match="not placed"):
        geo.legalize(prob, Placement(placements=[PlacedInstance(name="M1", x=0, y=0)]))
    with pytest.raises(geo.PlacementError, match="unknown"):
        geo.legalize(prob, Placement(placements=[PlacedInstance(name="ZZ", x=0, y=0)]))


def test_routing_shapes_via_stack_and_labels() -> None:
    prob = diffpair_problem()
    pl = Placement(
        placements=[
            PlacedInstance(name=i.name, x=k * 5000, y=0) for k, i in enumerate(prob.instances)
        ]
    )
    rp = build_routing_problem(prob, pl, margin=1000)
    r = Routing(
        wires=[
            Wire(
                net="out",
                layer="Metal2",
                points=[Point(x=2000, y=100), Point(x=2000, y=900)],
                width=200,
            )
        ],
        vias=[ViaInst(net="out", via="Via1", x=2000, y=100)],
    )
    boxes, texts = geo.routing_shapes(rp, r)
    layers = {(b["l"], b["d"]) for b in boxes}
    assert (19, 0) in layers and (10, 0) in layers and (8, 0) in layers  # cut, M2, M1 pad
    cut = next(b for b in boxes if b["l"] == 19)
    assert cut["x2"] - cut["x1"] == 190
    wire = next(b for b in boxes if b["l"] == 10 and b["y2"] - b["y1"] > 500)
    assert (wire["x1"], wire["x2"]) == (1900, 2100)
    assert {t["text"] for t in texts} >= {"inp", "tail", "n1", "out"}
    assert all(t["d"] == 25 for t in texts)
    assert geo.validate_routing(rp, r) == []
    bad = Routing(vias=[ViaInst(net="out", via="ViaX", x=0, y=0)])
    assert "unknown via" in geo.validate_routing(rp, bad)[0]


def test_port_labels_go_on_the_topmost_routed_metal() -> None:
    prob = diffpair_problem()
    pl = Placement(
        placements=[
            PlacedInstance(name=i.name, x=k * 5000, y=0) for k, i in enumerate(prob.instances)
        ]
    )
    rp = build_routing_problem(prob, pl, margin=1000)
    rp.tech.label_ports_only = True
    r = Routing(
        wires=[
            Wire(
                net="out",
                layer="Metal2",
                points=[Point(x=2000, y=100), Point(x=2000, y=900)],
                width=200,
            )
        ],
        vias=[ViaInst(net="out", via="Via1", x=2000, y=100)],
    )
    _, texts = geo.routing_shapes(rp, r, ["out", "inp"])
    out = [t for t in texts if t["text"] == "out"]
    assert len(out) == 1 and out[0]["l"] == 10  # Metal2, not the Metal1 pin strip
    assert {t["text"] for t in texts} == {"out", "inp"}  # ports only; 'inp' has no routing


def test_scripts_are_valid_python() -> None:
    for name in ("devices", "assemble"):
        compile(build_script(name), name, "exec")


def _native_run(tmp_path: Path) -> Path:
    prob = diffpair_problem()
    prob.tech = ihp_like_tech()
    run = tmp_path / "native"
    run.mkdir()
    (run / "problem.json").write_text(
        json.dumps({"problem": prob.model_dump(mode="json"), "library": {"gds": "devices.gds"},
                    "cell": "dp"})
    )  # fmt: skip
    return run


async def test_place_dump_problem_stops_before_the_plugin(tmp_path: Path) -> None:
    run = _native_run(tmp_path)
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "job")
    ref = LayoutRef(kind="native", run_dir=str(run), cell="dp")
    res = await NativeBackend().handle(
        "layout.place", PlaceRequest(layout=ref, placer="rows", dump_problem=True), ctx
    )
    assert res.ok and "dump_problem" in res.messages[0]
    data = json.loads((run / "placement_problem.json").read_text())
    assert len(data["instances"]) == 5 and "tech" in data
    assert not (run / "placement.json").exists()


async def test_route_needs_a_placement_and_a_native_layout(tmp_path: Path) -> None:
    run = _native_run(tmp_path)
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "job")
    be = NativeBackend()
    res = await be.handle(
        "layout.route", RouteRequest(layout=LayoutRef(kind="native", run_dir=str(run))), ctx
    )
    assert not res.ok and "run layout.place first" in res.messages[0]
    res = await be.handle(
        "layout.route",
        RouteRequest(layout=LayoutRef(kind="gds", path=str(tmp_path / "x.gds"))),
        ctx,
    )
    assert not res.ok and "native layout" in res.messages[0]


async def test_route_dump_problem_and_bad_solution(tmp_path: Path) -> None:
    run = _native_run(tmp_path)
    prob = diffpair_problem()
    pl = Placement(
        placements=[
            PlacedInstance(name=i.name, x=k * 6000, y=0) for k, i in enumerate(prob.instances)
        ]
    )
    (run / "placement.json").write_text(pl.model_dump_json())
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "job")
    ref = LayoutRef(kind="native", run_dir=str(run), cell="dp")
    be = NativeBackend()
    res = await be.handle("layout.route", RouteRequest(layout=ref, dump_problem=True), ctx)
    assert res.ok and (run / "routing_problem.json").is_file()
    sol = tmp_path / "sol.json"
    sol.write_text(Routing(vias=[ViaInst(net="out", via="Nope", x=0, y=0)]).model_dump_json())
    res = await be.handle("layout.route", RouteRequest(layout=ref, load_solution=str(sol)), ctx)
    assert not res.ok and "invalid routing" in res.messages[0]


async def test_analyze_runs_the_pairs_finder(tmp_path: Path) -> None:
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "job")
    res = await NativeBackend().handle(
        "netlist.analyze", NetlistAnalyzeRequest(netlist_text=OTA, top="ota"), ctx
    )
    assert res.ok
    cons = res.model_dump()["constraints"]
    assert [(p["a"], p["b"]) for p in cons["symmetry_pairs"]] == [("XM1", "XM2"), ("XM3", "XM4")]


def test_capabilities() -> None:
    caps = NativeBackend().capabilities()
    assert set(caps) == {
        "layout.create_from_netlist",
        "layout.place",
        "layout.route",
        "netlist.analyze",
    }


# ---- clearer errors, submodule probe ---------------------------------------------------------


def test_run_script_error_carries_the_klayout_log_errors(tmp_path: Path) -> None:
    from aicdo.backends.native import log_error_lines, with_log_errors

    log = tmp_path / "devices.log"
    log.write_text(
        'fine\nERROR: TclError: wrong # args: should be "NLCB_mos_w" in '
        "PCellDeclaration.coerce_parameters\nERROR: TclError: wrong # args: should be "
        '"NLCB_mos_w" in PCellDeclaration.coerce_parameters\n'
    )
    assert len(log_error_lines(log)) == 1
    msg = with_log_errors("KeyError: (8, 0)", log)
    assert "KeyError: (8, 0)" in msg and "TclError" in msg and str(log) in msg
    assert with_log_errors("x", tmp_path / "none.log").endswith("none.log")


def test_empty_pcell_geometry_error_names_the_cause() -> None:
    text = build_script("devices", "ihp-sg13g2")
    assert "produced no geometry" in text
    assert "git submodule update --init --recursive" in text


def _git(cwd: Path, *args: str) -> None:
    import subprocess

    subprocess.run(
        ["git", "-c", "protocol.file.allow=always", "-c", "user.email=a@b", "-c", "user.name=n",
         *args], cwd=cwd, check=True, capture_output=True,
    )  # fmt: skip


def test_probe_warns_when_the_pycell_submodule_is_out_of_sync(tmp_path: Path) -> None:
    from aicdo.backends.native import pycell_submodule_warning

    sub = tmp_path / "sub"
    sub.mkdir()
    _git(sub, "init", "-q")
    (sub / "f").write_text("1")
    _git(sub, "add", "f")
    _git(sub, "commit", "-qm", "one")
    root = tmp_path / "pdk"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "submodule", "add", str(sub), "libs.tech/klayout/python/pycell4klayout-api")
    _git(root, "commit", "-qm", "sm")
    assert pycell_submodule_warning(root) is None  # in sync
    inner = root / "libs.tech/klayout/python/pycell4klayout-api"
    (inner / "f").write_text("2")
    _git(inner, "commit", "-qam", "two")  # checked-out commit differs from the recorded one
    warn = pycell_submodule_warning(root)
    assert warn and "git submodule update --init --recursive" in warn
    _git(root, "submodule", "deinit", "-f", "--all")  # uninitialised: '-'
    assert pycell_submodule_warning(root)
    assert pycell_submodule_warning(tmp_path / "no-such-dir") is None


def test_grid_instances_wrap_without_overlap() -> None:
    prob = diffpair_problem()
    prob.tech = ihp_like_tech()
    rows = geo_grid(prob)
    assert [r["name"] for r in rows] == [i.name for i in prob.instances]
    for i, a in enumerate(rows):
        for b in rows[i + 1 :]:
            assert (
                a["x"] + a["w"] <= b["x"] or b["x"] + b["w"] <= a["x"]
                or a["y"] + a["h"] <= b["y"] or b["y"] + b["h"] <= a["y"]
            )  # fmt: skip


def _fake_blocks(params: dict[str, Any]) -> dict[str, Any]:
    return {
        d["block"]: {"name": d["block"], "width": 3000, "height": 2000, "pins": []}
        for d in params["devices"]
    }


async def test_create_sets_a_device_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    tech = ihp_like_tech()

    async def fake(self, name, params, ctx, work, pdk=None):  # type: ignore[no-untyped-def]
        calls.append((name, params))
        Path(params["out_gds"]).write_bytes(b"gds")
        return {"ok": True, "blocks": _fake_blocks(params) if name == "devices" else {}}

    monkeypatch.setattr(NativeBackend, "_run_script", fake)
    monkeypatch.setattr(NativeBackend, "_tech", lambda self, ctx, pdk: tech)
    monkeypatch.setattr(NativeBackend, "_pdk_root", staticmethod(lambda ctx, pdk=None: tmp_path))
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "job")
    res: Any = await NativeBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(name="d", netlist_path=str(FIXTURE), out_dir=str(tmp_path / "r")),
        ctx,
    )
    assert res.ok, res.messages
    assert [c[0] for c in calls] == ["devices", "assemble"]
    lay = res.layout
    assert lay is not None and lay.preview_path == str(tmp_path / "r" / "devices_preview.gds")
    assert lay.preview_cell == f"{calls[1][1]['top']}"
    assert lay.preview_cell.endswith("_devices") and lay.gds_path() == lay.preview_path


async def test_create_survives_a_failed_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    async def fake(self, name, params, ctx, work, pdk=None):  # type: ignore[no-untyped-def]
        if name == "assemble":
            raise NativeError("boom")
        return {"ok": True, "blocks": _fake_blocks(params) if name == "devices" else {}}

    monkeypatch.setattr(NativeBackend, "_run_script", fake)
    monkeypatch.setattr(NativeBackend, "_tech", lambda self, ctx, pdk: ihp_like_tech())
    monkeypatch.setattr(NativeBackend, "_pdk_root", staticmethod(lambda ctx, pdk=None: tmp_path))
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "job")
    res: Any = await NativeBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(name="d", netlist_path=str(FIXTURE), out_dir=str(tmp_path / "r")),
        ctx,
    )
    assert res.ok and res.layout is not None and res.layout.preview_path is None
    assert any("no device preview" in m for m in res.messages)


# ---------------------------------------------------------------- top-level devices (no .subckt)

XSCHEM_TOP = """** sch_path: /x/amp.sch
**.subckt amp VDD IN+ OUT VSS
*.iopin VDD
*.ipin IN+
*.opin OUT
*.iopin VSS
M1 OUT IN+ VSS VSS sg13_lv_nmos w=1u l=0.13u ng=1 m=1
M2 OUT IN+ VDD VDD sg13_lv_pmos w=2u l=0.13u ng=1 m=1
**.ends
.end
"""


def test_header_ports_commented_subckt_wins() -> None:
    from aicdo.ir.netlist import header_ports

    assert header_ports(XSCHEM_TOP) == ("amp", ["VDD", "IN+", "OUT", "VSS"])


def test_header_ports_from_pin_comments_then_nothing() -> None:
    from aicdo.ir.netlist import header_ports

    text = "*.iopin VDD\n*.ipin A\n*.ipin A\n*.opin Z\nM1 Z A VDD VDD pm\n"
    assert header_ports(text) == (None, ["VDD", "A", "Z"])
    assert header_ports("M1 Z A VDD VDD pm\n") == (None, [])
    assert header_ports(".subckt real a b\n.ends\n") == (None, [])  # real subckts are not comments


def test_wrap_toplevel_uses_header_ports_and_cell_name() -> None:
    nl = parse_spice(XSCHEM_TOP)
    assert nl.name == "" and not nl.subckts
    circuit = dev.pick_circuit(nl, None, XSCHEM_TOP)
    wrapped = dev.wrap_toplevel(circuit, XSCHEM_TOP, "amp")
    assert wrapped.name == "amp" and wrapped.ports == ["VDD", "IN+", "OUT", "VSS"]
    out = dev.lvs_spice(wrapped, "ihp-sg13g2")
    lines = out.splitlines()
    assert lines[0] == ".subckt amp VDD IN+ OUT VSS" and lines[-1] == ".ends amp"
    reparsed = parse_spice(out)
    assert reparsed.subckts[0].name == "amp" and len(reparsed.subckts[0].devices) == 2


def test_wrap_toplevel_pin_comments_and_label_fallback() -> None:
    body = "M1 Z A VSS VSS sg13_lv_nmos w=1u l=0.13u\n"
    pins = "*.ipin A\n*.opin Z\n*.iopin VSS\n" + body
    w = dev.wrap_toplevel(parse_spice(pins), pins, "top")
    assert w.name == "top" and w.ports == ["A", "Z", "VSS"]
    w = dev.wrap_toplevel(parse_spice(body), body, "top")  # nothing declared: every net is a pin
    assert w.ports == ["Z", "A", "VSS"]


def test_wrap_toplevel_keeps_real_subckts() -> None:
    nl = parse_spice(".subckt inv a z\nM1 z a 0 0 sg13_lv_nmos w=1u l=0.13u\n.ends\n")
    sub = dev.pick_circuit(nl, None, "")
    assert dev.wrap_toplevel(sub, "", "other") is sub


def test_pick_circuit_accepts_the_commented_top_name() -> None:
    nl = parse_spice(XSCHEM_TOP)
    assert dev.pick_circuit(nl, "AMP", XSCHEM_TOP) is nl
    with pytest.raises(dev.DeviceError, match="not found"):
        dev.pick_circuit(nl, "nope", XSCHEM_TOP)


def test_design_top_from_commented_subckt(tmp_path: Path) -> None:
    from aicdo.core.design import DesignStore

    s = DesignStore(tmp_path / "d")
    d = s.create("amp_design", netlist_text=XSCHEM_TOP)
    s.set_netlist(d, XSCHEM_TOP)
    assert d.top == "amp"


def test_drawn_widths_and_lvs_netlist_use_them() -> None:
    text = (
        ".subckt t a z\n"
        "M1 z a 0 0 sg13_lv_nmos w=8.6u l=0.13u ng=18\n"
        "M2 z a 0 0 sg13_lv_nmos w=0.96u l=0.13u ng=2\n"
        ".ends\n"
    )
    circuit = parse_spice(text).subckts[0]
    specs = dev.specs_from_netlist(circuit, "ihp-sg13g2")
    w_eff = {specs[0].block: 18 * 475, specs[1].block: 960}
    widths = dev.drawn_widths(specs, w_eff)
    assert list(widths) == ["M1"] and abs(widths["M1"] - 8.55e-6) < 1e-12
    out = dev.lvs_spice(circuit, "ihp-sg13g2", widths)
    assert "M1 z a 0 0 sg13_lv_nmos w=8.55u" in out and "w=960n" in out


def test_drawn_lengths_and_lvs_netlist_use_them() -> None:
    text = (
        ".subckt t a z\n"
        "M1 z a 0 0 sg13_lv_nmos w=9.6u l=0.04u ng=10\n"
        "M2 z a 0 0 sg13_lv_nmos w=0.96u l=0.13u ng=2\n"
        ".ends\n"
    )
    circuit = parse_spice(text).subckts[0]
    specs = dev.specs_from_netlist(circuit, "ihp-sg13g2")
    lengths = dev.drawn_lengths(specs, {specs[0].block: 130, specs[1].block: 130})
    assert list(lengths) == ["M1"] and abs(lengths["M1"] - 130e-9) < 1e-15
    out = dev.lvs_spice(circuit, "ihp-sg13g2", None, lengths)
    assert "M1 z a 0 0 sg13_lv_nmos" in out and "l=130n" in out and "l=40n" not in out


def test_overlapping_same_net_vias_are_drawn_once() -> None:
    prob = diffpair_problem()
    pl = Placement(
        placements=[
            PlacedInstance(name=i.name, x=k * 5000, y=0) for k, i in enumerate(prob.instances)
        ]
    )
    rp = build_routing_problem(prob, pl, margin=1000)
    r = Routing(
        vias=[
            ViaInst(net="out", via="Via1", x=2000, y=100),
            ViaInst(net="out", via="Via1", x=2065, y=100),
            ViaInst(net="out", via="Via1", x=3000, y=100),
        ]
    )
    boxes, _ = geo.routing_shapes(rp, r)
    assert len([b for b in boxes if b["l"] == 19]) == 2


def test_native_via_pad_meets_lef_minimum_area() -> None:
    prob = diffpair_problem()
    placement = Placement(placements=[])
    rp = build_routing_problem(prob, placement, margin=1000)
    layer = rp.tech.layer("Metal3")
    layer.min_area = 144_000
    routing = Routing(vias=[ViaInst(net="out", via="Via2", x=0, y=0)])
    boxes, _ = geo.routing_shapes(rp, routing)
    pad = next(b for b in boxes if b["l"] == layer.gds_layer)
    assert (pad["x2"] - pad["x1"]) * (pad["y2"] - pad["y1"]) >= layer.min_area


def _lef_pad_problem() -> Any:
    """Routing problem on a tech with LEF enclosures (sky130-like Metal3 pads, minimum area)."""
    rp = build_routing_problem(diffpair_problem(), Placement(placements=[]), margin=1000)
    via = next(v for v in rp.tech.vias if v.name == "Via2")
    via.cut_width, via.enclosure_lower, via.enclosure_upper = 190, 55, 55
    via.endcap_lower = via.endcap_upper = 60
    layer = rp.tech.layer("Metal3")
    layer.spacing, layer.min_area = 300, 240_000
    return rp, layer


def _gap(a: dict[str, Any], b: dict[str, Any]) -> int:
    dx = max(a["x1"] - b["x2"], b["x1"] - a["x2"], 0)
    dy = max(a["y1"] - b["y2"], b["y1"] - a["y2"], 0)
    return int((dx * dx + dy * dy) ** 0.5)


def test_native_lef_via_pads_keep_spacing_and_isolated_pad_meets_area() -> None:
    rp, layer = _lef_pad_problem()
    routing = Routing(
        vias=[
            ViaInst(net="a", via="Via2", x=0, y=0),
            ViaInst(net="b", via="Via2", x=700, y=0),  # short pads end 390 apart
            ViaInst(net="c", via="Via2", x=0, y=5000),  # alone
        ]
    )
    warnings: list[str] = []
    boxes, _ = geo.routing_shapes(rp, routing, warnings=warnings)
    pads = {b["net"]: b for b in boxes if b["l"] == layer.gds_layer}
    grid = rp.tech.manufacturing_grid
    for pad in pads.values():
        assert (pad["x2"] - pad["x1"]) * (pad["y2"] - pad["y1"]) >= layer.min_area
        assert all(pad[k] % grid == 0 for k in ("x1", "y1", "x2", "y2"))
    assert _gap(pads["a"], pads["b"]) >= layer.spacing
    assert not warnings


def test_native_lef_via_pad_warns_when_no_extension_is_clear() -> None:
    rp, layer = _lef_pad_problem()
    routing = Routing(
        vias=[ViaInst(net="a", via="Via2", x=0, y=0)],
        wires=[
            Wire(net="w", layer="Metal3", width=300, points=[Point(x=a, y=0), Point(x=b, y=0)])
            for a, b in ((-2000, -755), (755, 2000))
        ],
    )
    warnings: list[str] = []
    boxes, _ = geo.routing_shapes(rp, routing, warnings=warnings)
    pad = next(b for b in boxes if b["l"] == layer.gds_layer and b["net"] == "a")
    assert pad["x2"] - pad["x1"] == 310  # left as it was
    assert len(warnings) == 1
    assert "net a" in warnings[0] and "Metal3" in warnings[0] and "(0, 0)" in warnings[0]


def test_width_mismatch_is_an_error_beyond_grid_snap() -> None:
    text = (
        ".subckt t a z\n"
        "M1 z a 0 0 sg13_lv_nmos w=43.2u l=0.48u ng=4\n"  # 10.8u per finger: above the PCell max
        "M2 z a 0 0 sg13_lv_nmos w=4u l=0.5u ng=2\n"
        ".ends\n"
    )
    specs = dev.specs_from_netlist(parse_spice(text).subckts[0], "ihp-sg13g2")
    w_eff = {specs[0].block: 600, specs[1].block: 3990}  # M1: the PCell fell back to 0.15u/finger
    errs = dev.width_mismatches(specs, w_eff, {specs[0].block: 10000})
    assert len(errs) == 1  # M2 is a 10 nm grid snap
    assert "M1" in errs[0] and "43.2u" in errs[0] and "10u" in errs[0]
    assert "ng to at least 5" in errs[0]


@pytest.mark.parametrize("accept", [False, True])
async def test_create_fails_on_a_material_width_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, accept: bool
) -> None:
    async def fake(self, name, params, ctx, work, pdk=None):  # type: ignore[no-untyped-def]
        Path(params["out_gds"]).write_bytes(b"gds")
        if name != "devices":
            return {"ok": True, "blocks": {}}
        first = params["devices"][0]["block"]
        return {"ok": True, "blocks": _fake_blocks(params), "w_eff": {first: 1200},
                "w_max": {first: 10000}}  # fmt: skip

    monkeypatch.setattr(NativeBackend, "_run_script", fake)
    monkeypatch.setattr(NativeBackend, "_tech", lambda self, ctx, pdk: ihp_like_tech())
    monkeypatch.setattr(NativeBackend, "_pdk_root", staticmethod(lambda ctx, pdk=None: tmp_path))
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "job")
    res: Any = await NativeBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            name="d", netlist_path=str(FIXTURE), out_dir=str(tmp_path / "r"),
            options={"accept_w_mismatch": True} if accept else {},
        ),
        ctx,
    )  # fmt: skip
    assert res.ok is accept, res.messages
    if accept:
        assert any(m.startswith("warning:") and "accept_w_mismatch" in m for m in res.messages)
    else:
        assert "XM1" in res.messages[0] and "netlist W=4u" in res.messages[0]


@pytest.mark.parametrize("use_drawn", [False, True])
async def test_create_lvs_drawn_w_is_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_drawn: bool
) -> None:
    async def fake(self, name, params, ctx, work, pdk=None):  # type: ignore[no-untyped-def]
        Path(params["out_gds"]).write_bytes(b"gds")
        if name != "devices":
            return {"ok": True, "blocks": {}}
        first = params["devices"][0]["block"]
        return {"ok": True, "blocks": _fake_blocks(params), "w_eff": {first: 3990}}

    monkeypatch.setattr(NativeBackend, "_run_script", fake)
    monkeypatch.setattr(NativeBackend, "_tech", lambda self, ctx, pdk: ihp_like_tech())
    monkeypatch.setattr(NativeBackend, "_pdk_root", staticmethod(lambda ctx, pdk=None: tmp_path))
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "job")
    opts = {"lvs_drawn_w": True} if use_drawn else {}
    res: Any = await NativeBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            name="d", netlist_path=str(FIXTURE), out_dir=str(tmp_path / "r"), options=opts
        ),
        ctx,
    )
    assert res.ok, res.messages
    lvs = (tmp_path / "r" / "netlist_lvs.sp").read_text()
    assert ("w=3.99u" in lvs) is use_drawn
    warn = [m for m in res.messages if m.startswith("warning:") and "PCell draws W" in m]
    assert warn
    assert all(("uses the drawn W" in m) is use_drawn for m in warn)
    assert all(("LVS will report" in m) is not use_drawn for m in warn)


@pytest.mark.parametrize("use_drawn", [False, True])
async def test_create_lvs_drawn_l_is_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_drawn: bool
) -> None:
    async def fake(self, name, params, ctx, work, pdk=None):  # type: ignore[no-untyped-def]
        Path(params["out_gds"]).write_bytes(b"gds")
        if name != "devices":
            return {"ok": True, "blocks": {}}
        first = params["devices"][0]["block"]
        return {"ok": True, "blocks": _fake_blocks(params), "l_eff": {first: 170}}

    monkeypatch.setattr(NativeBackend, "_run_script", fake)
    monkeypatch.setattr(NativeBackend, "_tech", lambda self, ctx, pdk: ihp_like_tech())
    monkeypatch.setattr(NativeBackend, "_pdk_root", staticmethod(lambda ctx, pdk=None: tmp_path))
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "job")
    opts = {"lvs_drawn_l": True} if use_drawn else {}
    res: Any = await NativeBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            name="d", netlist_path=str(FIXTURE), out_dir=str(tmp_path / "r"), options=opts
        ),
        ctx,
    )
    assert res.ok, res.messages
    lvs = (tmp_path / "r" / "netlist_lvs.sp").read_text()
    assert ("l=170n" in lvs) is use_drawn
    warn = [m for m in res.messages if m.startswith("warning:") and "the PCell draws L" in m]
    assert len(warn) >= 1  # one per device sharing the drawn block
    assert all("netlist L=" in m and "L=170 nm" in m for m in warn)
    assert all(("uses the drawn L" in m) is use_drawn for m in warn)
    unset = "LVS will report the L mismatch unless lvs_drawn_l is set"
    assert all((unset in m) is not use_drawn for m in warn)


async def test_cell_algorithm_offers_lvs_drawn_l(tmp_path: Path) -> None:
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "job")
    (algo,) = await NativeBackend().algorithms("cell", ctx)
    prop = algo.options_schema["properties"]["lvs_drawn_l"]
    assert prop["type"] == "boolean" and prop["default"] is False
    assert prop["title"] == "LVS uses the drawn L"


async def test_cell_algorithm_offers_lvs_drawn_w(tmp_path: Path) -> None:
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "job")
    (algo,) = await NativeBackend().algorithms("cell", ctx)
    prop = algo.options_schema["properties"]["lvs_drawn_w"]
    assert prop["type"] == "boolean" and prop["default"] is False


CAP_NL = """.subckt capt a b
XC1 a b cap_cmim w=15u l=15u m=1
.ends
"""


def test_mim_capacitor_spec_maps_plates_to_pins() -> None:
    nl = parse_spice(CAP_NL).subckts[0]
    (spec,) = dev.specs_from_netlist(nl, "ihp-sg13g2")
    assert spec.kind == "cap" and spec.block == "cmim_w15000_l15000"
    assert spec.nets == {"PLUS": "a", "MINUS": "b"}  # card order p n: top plate, bottom plate
    assert spec.script_spec()["pcell"] == "cmim"
    assert "cap_cmim" in dev.device_lib("ihp-sg13g2").models()


def test_mim_capacitor_errors_are_clear() -> None:
    multi = parse_spice(CAP_NL.replace("m=1", "m=2")).subckts[0]
    with pytest.raises(dev.DeviceError, match="expand_multipliers"):
        dev.specs_from_netlist(multi, "ihp-sg13g2")  # the engine expands m first
    metres = parse_spice(CAP_NL.replace("15u", "15")).subckts[0]
    with pytest.raises(dev.DeviceError, match="metres"):
        dev.specs_from_netlist(metres, "ihp-sg13g2")
    # sky130 has no capacitor generator: the error names the supported devices
    with pytest.raises(dev.DeviceError, match="not supported by the native engine on sky130A"):
        dev.specs_from_netlist(parse_spice(CAP_NL).subckts[0], "sky130A")


def test_device_script_draws_the_capacitor() -> None:
    script = build_script("devices", "ihp-sg13g2")
    assert "def build_cap" in script and '"cap": build_cap' in script


# ------------------------------------------------- HV devices, multipliers, resistor taps


def _specs(text: str, pdk: str = "ihp-sg13g2") -> list[dev.DeviceSpec]:
    nl = parse_spice(text)
    circuit, _ = dev.expand_multipliers(nl.subckts[0], pdk)
    return dev.specs_from_netlist(circuit, pdk)


def test_hv_transistors_use_the_hv_pcells() -> None:
    text = (
        ".subckt a d g s b\n"
        "XM1 d g s b sg13_hv_nmos w=4u l=0.45u ng=2 m=1\n"
        "XM2 d g s b sg13_hv_pmos w=4u l=0.45u ng=2 m=1\n"
        "XM3 d g s b sg13_lv_nmos w=4u l=0.45u ng=2 m=1\n.ends a\n"
    )
    hv_n, hv_p, lv_n = _specs(text)
    assert hv_n.params["hv"] is True and hv_p.params["hv"] is True and lv_n.params["hv"] is False
    assert hv_n.block.startswith("nmoshv_") and hv_p.block.startswith("pmoshv_")
    assert hv_n.block != lv_n.block  # same geometry numbers, another PCell
    assert "sg13_hv_nmos" in dev.device_lib("ihp-sg13g2").models()
    script = build_script("devices", "ihp-sg13g2")
    assert '"HV"' in script and "TGO" in script
    compile(script, "devices.py", "exec")


def test_transistor_multiplier_is_drawn_as_extra_fingers() -> None:
    text = ".subckt a d g s b\nXM1 d g s b sg13_lv_nmos w=2u l=0.5u ng=2 m=3\n.ends a\n"
    (spec,) = _specs(text)
    assert spec.params["ng"] == 6 and spec.params["m"] == 3
    assert spec.params["w"] == pytest.approx(6e-6)  # total drawn width: w * m
    assert spec.block == "nmos_w6000_l500_ng6_b"
    # m == 1 leaves the name and the params as before
    (one,) = _specs(text.replace("m=3", "m=1"))
    assert one.block == "nmos_w2000_l500_ng2_b" and "m" not in one.params


def test_multiplier_must_be_a_positive_integer() -> None:
    text = ".subckt a d g s b\nXM1 d g s b sg13_lv_nmos w=2u l=0.5u ng=2 m=1.5\n.ends a\n"
    with pytest.raises(dev.DeviceError, match="not a positive integer"):
        _specs(text)


def test_resistor_and_capacitor_multipliers_become_parallel_devices() -> None:
    text = (
        ".subckt a x y vss\n"
        "XR1 x y vss rppd w=1u l=5u m=3\n"
        "XC1 x y cap_cmim w=8u l=8u m=2\n"
        "XR2 x y vss rsil w=1u l=5u m=1\n.ends a\n"
    )
    circuit = parse_spice(text).subckts[0]
    out, expanded = dev.expand_multipliers(circuit, "ihp-sg13g2")
    assert expanded == ["XR1", "XC1"]
    assert [d.name for d in out.devices] == [
        "XR1_m0", "XR1_m1", "XR1_m2", "XC1_m0", "XC1_m1", "XR2",
    ]  # fmt: skip
    assert all("m" not in d.params for d in out.devices[:5])
    specs = dev.specs_from_netlist(out, "ihp-sg13g2")
    assert len({s.block for s in specs if s.kind == "res"}) == 2
    assert specs[0].nets == {"1": "x", "2": "y", "B": "vss"} and specs[0].params["tap"] is True
    same, none = dev.expand_multipliers(out, "ihp-sg13g2")
    assert none == [] and same is out


def test_drawn_width_is_per_transistor_of_the_multiplier() -> None:
    text = ".subckt a d g s b\nXM1 d g s b sg13_lv_nmos w=2u l=0.5u ng=2 m=3\n.ends a\n"
    specs = _specs(text)
    drawn = dev.drawn_widths(specs, {specs[0].block: 5970})  # nm, the PCell snapped W
    assert drawn == {"XM1": pytest.approx(5.97e-6 / 3)}


def test_lvs_spice_keeps_m_for_ihp_and_folds_it_into_w_for_sky130() -> None:
    ihp = dev.lvs_spice(
        dev.pick_circuit(
            parse_spice(".subckt a d g s\nXM1 d g s s sg13_lv_nmos w=2u l=1u ng=2 m=3\n.ends a\n"),
            "a",
        )
    )
    assert "M1 d g s s sg13_lv_nmos" in ihp and "m=3" in ihp  # the reader multiplies W by M
    sky = dev.lvs_spice(
        dev.pick_circuit(
            parse_spice(
                ".subckt a d g s\n"
                "XM1 d g s s sky130_fd_pr__nfet_01v8 w=2 l=1 nf=2 mult=3\n.ends a\n"
            ),
            "a",
        ),
        "sky130A",
    )
    assert "w=6u" in sky and "mult" not in sky  # the sky130 reader ignores the multiplier


def test_drawn_fingers_reports_a_capped_finger_count() -> None:
    text = (
        ".subckt t a z\n"
        "M1 z a 0 0 sg13_lv_nmos w=303.68u l=0.39u ng=104\n"
        "M2 z a 0 0 sg13_lv_nmos w=0.96u l=0.13u ng=2\n"
        ".ends\n"
    )
    specs = dev.specs_from_netlist(parse_spice(text).subckts[0], "ihp-sg13g2")
    got = dev.drawn_fingers(specs, {specs[0].block: 100, specs[1].block: 2})
    assert got == {"M1": (104, 100)}
    assert dev.drawn_fingers(specs, {}) == {}


def test_script_reads_the_finger_count_from_the_geometry() -> None:
    from aicdo.backends.native import scripts

    src = scripts._DEVICES
    assert "ng = len(polys)" in src and "d.ng_eff = ng" in src
    assert 'RESULT["ng_eff"] = ng_eff' in src


async def test_create_warns_for_a_capped_finger_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake(self, name, params, ctx, work, pdk=None):  # type: ignore[no-untyped-def]
        Path(params["out_gds"]).write_bytes(b"gds")
        if name != "devices":
            return {"ok": True, "blocks": {}}
        first = params["devices"][0]["block"]
        return {"ok": True, "blocks": _fake_blocks(params), "ng_eff": {first: 1}}

    monkeypatch.setattr(NativeBackend, "_run_script", fake)
    monkeypatch.setattr(NativeBackend, "_tech", lambda self, ctx, pdk: ihp_like_tech())
    monkeypatch.setattr(NativeBackend, "_pdk_root", staticmethod(lambda ctx, pdk=None: tmp_path))
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "job")
    res: Any = await NativeBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(name="d", netlist_path=str(FIXTURE), out_dir=str(tmp_path / "r")),
        ctx,
    )
    assert res.ok, res.messages
    warn = [m for m in res.messages if m.startswith("warning:") and "fingers" in m]
    assert warn and all("the PCell draws 1" in m for m in warn)


# --- raise_ng_to_fit -------------------------------------------------------------------------

WIDE = (
    ".subckt t a z\n"
    "XM1 z a 0 0 sg13_lv_nmos w=43.2u l=0.48u ng=4 m=1\n"
    "XM2 z a 0 0 sg13_lv_nmos w=4u l=0.13u ng=2 m=1\n"
    ".ends\n"
)


def _limits(pc: str) -> tuple[int | None, int | None]:
    return 10000, 100


def test_fit_finger_count_is_the_smallest_larger_ng() -> None:
    assert dev.fit_finger_count(43200, 4, 1, 10000, 100) == 5
    assert dev.fit_finger_count(100000, 4, 1, 10000, 100) == 10
    assert dev.fit_finger_count(1010000, 4, 1, 10000, 100) is None  # 101 fingers
    assert dev.fit_finger_count(500000, 4, 2, 10000, 100) == 50
    assert dev.fit_finger_count(500000, 4, 3, 10000, 100) is None  # 150 fingers over m=3


def test_raise_fingers_to_fit_changes_only_the_wide_device() -> None:
    circuit = parse_spice(WIDE).subckts[0]
    new, changes = dev.raise_fingers_to_fit(circuit, "ihp-sg13g2", _limits)
    assert [c["device"] for c in changes] == ["XM1"]
    c = changes[0]
    assert (c["netlist_ng"], c["drawn_ng"]) == (4, 5)
    assert c["w_total_um"] == pytest.approx(43.2)
    assert c["w_finger_netlist_um"] == pytest.approx(10.8)
    assert c["w_finger_drawn_um"] == pytest.approx(8.64)
    assert [d.params["ng"] for d in new.devices] == [5, 2]
    assert new.devices[0].params["w"] == circuit.devices[0].params["w"]
    msg = dev.finger_change_message(c)
    assert msg.startswith("warning: XM1") and "ng=4" in msg and "ng=5" in msg
    lvs = dev.lvs_spice(new, "ihp-sg13g2")
    assert "ng=5" in lvs and "ng=4" not in lvs


def test_raise_fingers_to_fit_fails_when_nothing_fits() -> None:
    circuit = parse_spice(WIDE.replace("43.2u", "1100u")).subckts[0]
    with pytest.raises(dev.DeviceError, match="raise_ng_to_fit cannot fit"):
        dev.raise_fingers_to_fit(circuit, "ihp-sg13g2", _limits)


def test_pcell_limits_read_the_tech_json(tmp_path: Path) -> None:
    lib = tmp_path / "sg13g2_pycell_lib"
    lib.mkdir()
    (lib / "sg13g2_tech.json").write_text(
        '{"techParams": {"nmos_maxW": "10u", "nmos_maxNG": "100"}}'
    )
    assert dev.pcell_limits(tmp_path, "nmos") == (10000, 100)
    assert dev.pcell_limits(tmp_path, "pmos") == (None, None)
    assert dev.pcell_limits(tmp_path / "none", "nmos") == (None, None)


@pytest.mark.parametrize("on", [False, True])
async def test_create_raise_ng_to_fit_is_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    lib = tmp_path / "libs.tech/klayout/python/sg13g2_pycell_lib"
    lib.mkdir(parents=True)
    (lib / "sg13g2_tech.json").write_text(
        '{"techParams": {"nmos_maxW": "10u", "nmos_maxNG": "100"}}'
    )
    seen: list[dict[str, Any]] = []

    async def fake(self, name, params, ctx, work, pdk=None):  # type: ignore[no-untyped-def]
        Path(params["out_gds"]).write_bytes(b"gds")
        if name != "devices":
            return {"ok": True, "blocks": {}}
        seen.extend(params["devices"])
        w_eff, w_max = {}, {}
        for d in params["devices"]:
            w_max[d["block"]] = 10000
            # the PCell falls back to 0.15u fingers above its maximum
            w_eff[d["block"]] = round(d["w"] * 1e9) if d["w"] / d["ng"] <= 10e-6 else 600
        return {"ok": True, "blocks": _fake_blocks(params), "w_eff": w_eff, "w_max": w_max}

    monkeypatch.setattr(NativeBackend, "_run_script", fake)
    monkeypatch.setattr(NativeBackend, "_tech", lambda self, ctx, pdk: ihp_like_tech())
    monkeypatch.setattr(NativeBackend, "_pdk_root", staticmethod(lambda ctx, pdk=None: tmp_path))
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "job")
    res: Any = await NativeBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=WIDE, name="t", top="t", out_dir=str(tmp_path / "r"),
            options={"raise_ng_to_fit": True} if on else {},
        ),
        ctx,
    )  # fmt: skip
    if not on:  # default: the wide finger fails loudly, naming the option as a way out
        assert not res.ok
        assert "XM1" in res.messages[0] and "raise_ng_to_fit" in res.messages[0]
        return
    assert res.ok, res.messages
    warn = [m for m in res.messages if m.startswith("warning:") and "raise_ng_to_fit" in m]
    assert len(warn) == 1 and "XM1" in warn[0] and "ng=4" in warn[0] and "ng=5" in warn[0]
    assert "10.8u" in warn[0] and "8.64u" in warn[0]
    assert sorted(d["ng"] for d in seen) == [2, 5]
    lvs = (tmp_path / "r" / "netlist_lvs.sp").read_text()
    assert "ng=5" in lvs and "ng=4" not in lvs
    art = next(a for a in res.artifacts if a.metadata.get("what") == "finger_changes")
    (c,) = art.metadata["finger_changes"]
    assert c["device"] == "XM1" and c["drawn_ng"] == 5
    assert json.loads((tmp_path / "r" / "finger_changes.json").read_text()) == [c]
