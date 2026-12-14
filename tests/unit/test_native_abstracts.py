"""Native engine: abstract blocks (a GDS cell + pin labels + subcircuit) without KLayout."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.aicl.shared import library_blocks
from aicdo.backends.native import NativeBackend
from aicdo.backends.native import abstracts as ab
from aicdo.core.stages import _run_lvs_netlist
from aicdo.ir import gdsread
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.devicelib import DeviceLibrary
from aicdo.ir.gdslib import _real8, _structures
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import parse_spice
from aicdo.ops.catalogue import CreateFromNetlistRequest
from tests.unit.test_reference_plugins import ihp_like_tech

#: (layer, datatype) of the synthetic cell: Metal1 / Metal2 drawing and pin purpose (dt 25)
M1, M2 = 8, 10
INV_SP = """.subckt inv in out vdd vss
XMN out in vss vss sg13_lv_nmos w=0.8u l=0.13u ng=2 m=1
XMP out in vdd vdd sg13_lv_pmos w=1.2u l=0.13u ng=2 m=1
.ends
"""
TOP = """.subckt buf in out vdd vss
Xa in mid vdd vss inv
Xb mid out vdd vss inv
.ends
"""


def rect(layer: int, dt: int, x1: int, y1: int, x2: int, y2: int) -> gdsread.Element:
    return gdsread.Element(
        "boundary", layer, dt, [(x1, y1), (x2, y1), (x2, y2), (x1, y2), (x1, y1)]
    )


def text(layer: int, name: str, x: int, y: int, dt: int = 25) -> gdsread.Element:
    return gdsread.Element("text", layer, dt, [(x, y)], text=name)


def write_gds(
    path: Path,
    cell: str = "inv",
    dbu: int = 1000,
    labels: tuple[str, ...] = ("in", "out", "VDD", "VSS"),
) -> Path:
    """A flat cell whose shapes start at (500, 200): a Metal1 body, Metal2 pins with a pin-purpose
    shape and a label each, and one Metal2 obstruction."""
    els = [rect(M1, 0, 500, 200, 4500, 3200), rect(M2, 0, 1500, 1000, 1700, 2000)]
    for name, x, y in zip(labels, (700, 900, 1100, 1300), (400, 400, 2800, 2800), strict=True):
        els += [rect(M2, 25, x - 100, y - 100, x + 100, y + 100), text(M2, name, x, y)]
    units = _real8(1 / dbu) + _real8(1e-6 / dbu)
    gdsread.write_cell(units, els, path, cell)
    return path


@pytest.fixture
def inv(tmp_path: Path) -> AbstractBlock:
    (tmp_path / "inv.sp").write_text(INV_SP)
    return AbstractBlock(
        cell="inv",
        gds_path=str(write_gds(tmp_path / "inv.gds")),
        netlist_path=str(tmp_path / "inv.sp"),
    )


def load(block: AbstractBlock, tmp_path: Path, halo: float = 0.31) -> ab.LoadedAbstract:
    return ab.load_abstract(block, ihp_like_tech(), TOP, tmp_path / "abs", round(halo * 1000))


def test_geometry_is_shifted_to_the_origin_with_a_halo(inv: AbstractBlock, tmp_path: Path) -> None:
    a = load(inv, tmp_path)
    g = a.geometry
    # shapes: x 500..4500, y 200..3200 (the pin shapes are inside); halo 310 on every side
    assert (g["width"], g["height"]) == (4000 + 620, 3000 + 620)
    assert a.key == "abs_inv" and g["cell"] == "abs_inv"
    pins = {p["name"]: p["shapes"] for p in g["pins"]}
    assert set(pins) == {"in", "out", "VDD", "VSS"}
    # `in` at (700, 400) +- 100 -> shifted by (310 - 500, 310 - 200) = (-190, +110)
    assert pins["in"] == [{"layer": "Metal2", "x1": 410, "y1": 410, "x2": 610, "y2": 610}]
    obst = {(o["layer"], o["x1"], o["y1"]) for o in g["obstructions"]}
    assert ("Metal1", 310, 310) in obst and ("Metal2", 1310, 1110) in obst
    # pin shapes are not obstructions, the label purpose is not drawn
    assert ("Metal2", 410, 510) not in obst
    flat = gdsread.read_gds(a.gds_file)
    assert list(flat.cells) == ["abs_inv"]
    assert not any(e.kind == "text" or e.datatype == 25 for e in flat.cells["abs_inv"])
    xs = [p[0] for e in flat.cells["abs_inv"] for p in e.xy]
    assert min(xs) == 310 and max(xs) == 4310


def test_ports_map_a_differently_spelled_label(tmp_path: Path) -> None:
    (tmp_path / "inv.sp").write_text(INV_SP)
    gds = write_gds(tmp_path / "inv.gds", labels=("I", "out", "VDD", "VSS"))
    block = AbstractBlock(
        cell="inv", gds_path=str(gds), netlist_path=str(tmp_path / "inv.sp"), ports={"in": "I"}
    )
    a = load(block, tmp_path)
    assert a.pin_of_port == {"in": "I", "out": "out", "vdd": "VDD", "vss": "VSS"}
    inst = parse_spice(TOP).subckts[0].devices[0]
    pins = ab.abstract_instance_pins(inst, a)
    assert pins == {"I": "in", "out": "mid", "VDD": "vdd", "VSS": "vss"}


def test_label_case_is_folded_when_unambiguous(inv: AbstractBlock, tmp_path: Path) -> None:
    a = load(inv, tmp_path)  # ports vdd / vss, labels VDD / VSS
    assert a.pin_of_port["vdd"] == "VDD" and a.pin_of_port["vss"] == "VSS"


def test_missing_pin_is_an_error_naming_the_port(tmp_path: Path) -> None:
    (tmp_path / "inv.sp").write_text(INV_SP)
    gds = write_gds(tmp_path / "inv.gds", labels=("in", "out", "VDD", "GND"))
    block = AbstractBlock(cell="inv", gds_path=str(gds), netlist_path=str(tmp_path / "inv.sp"))
    with pytest.raises(ab.AbstractError, match=r"no pin label.*vss"):
        load(block, tmp_path)


def test_ports_map_must_name_real_ports(inv: AbstractBlock, tmp_path: Path) -> None:
    bad = inv.model_copy(update={"ports": {"nope": "I"}})
    with pytest.raises(ab.AbstractError, match="nope"):
        load(bad, tmp_path)


def test_other_database_unit_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "inv.sp").write_text(INV_SP)
    gds = write_gds(tmp_path / "inv.gds", dbu=2000)
    block = AbstractBlock(cell="inv", gds_path=str(gds), netlist_path=str(tmp_path / "inv.sp"))
    with pytest.raises(ab.AbstractError, match=r"2000 dbu/um.*another PDK"):
        load(block, tmp_path)


def test_missing_cell_and_files(inv: AbstractBlock, tmp_path: Path) -> None:
    with pytest.raises(ab.AbstractError, match="no cell 'other'"):
        load(inv.model_copy(update={"cell": "other", "subckt": "inv"}), tmp_path)
    with pytest.raises(ab.AbstractError, match="GDS file .* not found"):
        load(inv.model_copy(update={"gds_path": str(tmp_path / "nope.gds")}), tmp_path)
    with pytest.raises(ab.AbstractError, match="netlist file .* not found"):
        load(inv.model_copy(update={"netlist_path": str(tmp_path / "nope.sp")}), tmp_path)
    unresolved = AbstractBlock(cell="inv", from_design="other")
    with pytest.raises(ab.AbstractError, match="not resolved"):
        load(unresolved, tmp_path)


def test_subckt_must_be_defined(inv: AbstractBlock, tmp_path: Path) -> None:
    renamed = inv.model_copy(update={"subckt": "inverter"})
    with pytest.raises(ab.AbstractError, match="subcircuit 'inverter' is not defined"):
        load(renamed, tmp_path)
    # without a file, the top netlist may define it
    no_file = inv.model_copy(update={"netlist_path": None})
    with pytest.raises(ab.AbstractError, match="no netlist file"):
        load(no_file, tmp_path)
    got = ab.load_abstract(no_file, ihp_like_tech(), INV_SP + TOP, tmp_path / "abs", 310)
    assert got.subckt.ports == ["in", "out", "vdd", "vss"]


def test_port_count_mismatch_names_the_instance(inv: AbstractBlock, tmp_path: Path) -> None:
    a = load(inv, tmp_path)
    bad = parse_spice(".subckt t a b c\nXa a b c inv\n.ends\n").subckts[0].devices[0]
    with pytest.raises(ab.AbstractError, match=r"Xa: 3 node\(s\) .* 4 port"):
        ab.abstract_instance_pins(bad, a)


def test_lvs_netlist_is_the_flat_expansion(inv: AbstractBlock, tmp_path: Path) -> None:
    a = load(inv, tmp_path)
    top = parse_spice(TOP).subckts[0]
    flat = ab.flat_lvs_netlist(top, TOP, {"inv": a})
    assert {d.model for d in flat.devices} == {"sg13_lv_nmos", "sg13_lv_pmos"}
    assert len(flat.devices) == 4
    nets = {t for d in flat.devices for t in d.terminals}
    assert {"in", "mid", "out", "vdd", "vss"} <= nets


@pytest.mark.parametrize(("pdk", "halo_um"), [("ihp-sg13g2", 0.31), ("sky130A", 0.635)])
def test_halo_comes_from_the_pdk(pdk: str, halo_um: float) -> None:
    from aicdo.ir.physical import Tech
    from aicdo.pdks.model import load_pdk

    spacing = load_pdk(pdk).well_spacing_um
    assert spacing is not None
    tech = ihp_like_tech().model_copy(update={"well_spacing": round(spacing * 1000)})
    assert isinstance(tech, Tech)
    assert ab.halo_for(tech) == (round(halo_um * 1000), None)
    assert ab.halo_for(tech, 0.5) == (500, None)  # the option overrides


def test_halo_without_a_well_spacing_warns() -> None:
    tech = ihp_like_tech()  # largest layer spacing 210 dbu
    halo, warn = ab.halo_for(tech)
    assert halo == 105 and warn is not None and "no well spacing" in warn
    with pytest.raises(ab.AbstractError, match="abstract_halo"):
        ab.halo_for(tech.model_copy(update={"layers": []}))


def test_capability_declares_abstracts() -> None:
    caps = NativeBackend().capabilities()
    assert caps["layout.create_from_netlist"].features["abstracts"] is True


# ---------------------------------------------------------------- create, without KLayout


def _patch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, calls: list[str]) -> None:
    async def fake(self: Any, name: str, params: dict[str, Any], ctx: Any, work: Path, pdk: Any = None):  # type: ignore[no-untyped-def]  # noqa: E501
        calls.append(name)
        if name == "devices":
            Path(params["out_gds"]).write_bytes(
                _gds_bytes(params["out_gds"], tmp_path / "dev_src.gds")
            )
            blocks = {
                d["block"]: {
                    "name": d["block"],
                    "width": 3000,
                    "height": 2000,
                    "pins": [],
                    "cell": d["block"],
                }
                for d in params["devices"]
            }
            return {"ok": True, "blocks": blocks, "w_eff": {}}
        Path(params["out_gds"]).write_bytes(b"gds")
        return {"ok": True}

    monkeypatch.setattr(NativeBackend, "_run_script", fake)
    tech = ihp_like_tech().model_copy(update={"well_spacing": 620})
    monkeypatch.setattr(NativeBackend, "_tech", lambda self, ctx, pdk: tech)
    monkeypatch.setattr(NativeBackend, "_pdk_root", staticmethod(lambda ctx, pdk=None: tmp_path))


def _gds_bytes(_out: str, src: Path) -> bytes:
    """A one-cell GDS for the fake device script (a flat cell named like a device block)."""
    els = [rect(M1, 0, 0, 0, 3000, 2000)]
    gdsread.write_cell(_real8(1e-3) + _real8(1e-9), els, src, "nmos_w1000_l130_ng1_t")
    return src.read_bytes()


async def _create(
    tmp_path: Path, netlist: str, blocks: list[AbstractBlock], top: str = "buf"
) -> Any:
    ctx = _ctx(tmp_path)
    return await NativeBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            name="d", netlist_text=netlist, top=top, abstracts=blocks, out_dir=str(tmp_path / "r")
        ),
        ctx,
    )


def _ctx(tmp_path: Path) -> Any:
    from aicdo.backends.base import BackendContext

    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "job")


async def test_create_with_abstract_blocks(
    inv: AbstractBlock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    _patch(monkeypatch, tmp_path, calls)
    res = await _create(tmp_path, TOP, [inv])
    assert res.ok, res.messages
    assert calls == ["assemble"]  # no own devices: only the preview
    assert any("abstract inv: 4.62 x 3.62 um, 4 pin(s)" in m for m in res.messages)
    assert res.layout.device_lib == str(tmp_path / "r" / "device_lib.json")
    run = tmp_path / "r"
    lib = DeviceLibrary.load(run / "device_lib.json")
    (ent,) = lib.devices
    assert ent.kind == "abstract" and ent.cell == "abs_inv" and ent.model is None and not ent.params
    assert set(ent.instances) == {"Xa", "Xb"} and ent.instances["Xa"]["out"] == "mid"
    assert "abs_inv" in gdsread.read_gds(run / "devices.gds").cells
    sub = lib.device_subckts().subckts[0]  # no card: nothing to size or match
    assert sub.name == "abs_inv" and not sub.devices and len(sub.ports) == 4
    assert "Xa" in lib.top_spice()
    blocks, _s, _t = library_blocks(lib, tmp_path / "ab")
    assert blocks[0].cell == "abs_inv" and blocks[0].taps is None
    data = json.loads((run / "problem.json").read_text())
    prob = data["problem"]
    assert data["cell"] == "buf" and data["ports"] == ["in", "out", "vdd", "vss"]
    assert [i["block"] for i in prob["instances"]] == ["abs_inv", "abs_inv"]
    nets = {n["name"]: {(p["instance"], p["pin"]) for p in n["pins"]} for n in prob["nets"]}
    assert nets["mid"] == {("Xa", "out"), ("Xb", "in")}
    assert nets["vdd"] == {("Xa", "VDD"), ("Xb", "VDD")}
    assert prob["blocks"]["abs_inv"]["obstructions"]
    assert "abs_inv" in gdsread.read_gds(run / "devices.gds").cells
    flat = parse_spice((run / "netlist_lvs.sp").read_text()).subckts[0]
    assert len(flat.devices) == 4 and all(d.name.startswith("M") for d in flat.devices)
    # the problem loads like any other run (place and route read it)
    problem, _ = NativeBackend._load_problem(run)
    assert {b.name for b in problem.blocks.values()} == {"abs_inv"}


async def test_create_mixes_own_devices_and_abstracts(
    inv: AbstractBlock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    _patch(monkeypatch, tmp_path, calls)
    top = TOP.replace(".ends", "XMX out vss vss vss sg13_lv_nmos w=1u l=0.13u ng=1 m=1\n.ends")
    res = await _create(tmp_path, top, [inv])
    assert res.ok, res.messages
    assert calls == ["devices", "assemble"]
    prob = json.loads((tmp_path / "r" / "problem.json").read_text())["problem"]
    assert [i["name"] for i in prob["instances"]] == ["Xa", "Xb", "XMX"]  # netlist order
    assert {"abs_inv", "nmos_w1000_l130_ng1_t"} == set(prob["blocks"])
    cells = gdsread.read_gds(tmp_path / "r" / "devices.gds").cells
    assert {"abs_inv", "nmos_w1000_l130_ng1_t"} <= set(cells)
    lib = DeviceLibrary.load(tmp_path / "r" / "device_lib.json")
    kinds = {d.cell: d.kind for d in lib.devices}
    assert kinds == {"abs_inv": "abstract", "nmos_w1000_l130_ng1_t": "device"}
    dv = next(d for d in lib.devices if d.kind == "device")
    assert dv.model and dv.params and list(dv.instances) == ["XMX"]
    raw = json.loads((tmp_path / "r" / "device_lib.json").read_text())
    assert [d.get("kind") for d in raw["devices"] if d["cell"] != "abs_inv"] == [None]


async def test_create_errors_are_results_not_crashes(
    inv: AbstractBlock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch(monkeypatch, tmp_path, [])
    # a subcircuit the netlist defines is expanded; one defined nowhere is not a device
    res = await _create(tmp_path, INV_SP + TOP, [])
    assert res.ok and "4 device(s)" in res.messages[0]
    res = await _create(tmp_path, TOP, [])
    assert not res.ok and "'inv' is not supported" in res.messages[0]
    # a port count mismatch
    res = await _create(tmp_path, ".subckt buf a b c\nXa a b c inv\n.ends\n", [inv])
    assert not res.ok and "3 node(s)" in res.messages[0]
    # the same subcircuit declared twice
    res = await _create(tmp_path, TOP, [inv, inv])
    assert not res.ok and "declared twice" in res.messages[0]


async def test_unused_abstract_warns(
    inv: AbstractBlock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch(monkeypatch, tmp_path, [])
    extra = inv.model_copy(update={"cell": "inv2", "subckt": "inv2"})
    res = await _create(
        tmp_path,
        ".subckt buf in out vdd vss\nXa in out vdd vss inv2\n.ends\n"
        + INV_SP.replace("inv", "inv2"),
        [inv, extra],
    )
    assert not res.ok  # inv2's GDS cell does not exist: the error names it
    assert "inv2" in res.messages[0]


def test_stage_finds_the_flat_lvs_netlist_of_a_run(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir()
    (run / "problem.json").write_text(json.dumps({"cell": "buf"}))
    (run / "netlist_lvs.sp").write_text(".subckt buf a\n.ends\n")
    gds = LayoutRef(kind="gds", path=str(run / "routed.gds"), cell="buf")
    assert _run_lvs_netlist(gds) == (run / "netlist_lvs.sp", "buf")
    native = LayoutRef(kind="native", run_dir=str(run), cell="buf")
    assert _run_lvs_netlist(native) == (run / "netlist_lvs.sp", "buf")
    assert _run_lvs_netlist(LayoutRef(kind="gds", path=str(tmp_path / "x.gds"))) is None
    assert _run_lvs_netlist(None) is None


def test_structures_sanity(inv: AbstractBlock) -> None:
    _head, cells = _structures(Path(str(inv.gds_path)))
    assert list(cells) == ["inv"]


NAND_SP = """.subckt nand2 a b y vdd vss
XM1 y a vdd vdd sg13_lv_pmos w=1u l=0.13u ng=1 m=1
XM2 y b vdd vdd sg13_lv_pmos w=1u l=0.13u ng=1 m=1
XM3 y a x vss sg13_lv_nmos w=1u l=0.13u ng=1 m=1
XM4 x b vss vss sg13_lv_nmos w=1u l=0.13u ng=1 m=1
.ends
"""
RING = (
    NAND_SP
    + """.subckt ring en out vdd vss
XN1 en out n1 vdd vss nand2
XI1 n1 out vdd vss inv
.ends
"""
)
KEEP = frozenset({"inv", "sg13_lv_nmos", "sg13_lv_pmos"})


def test_expand_subckts_path_names_and_nets() -> None:
    top = parse_spice(RING).find_subckt("ring")
    assert top is not None
    flat, expanded = ab.expand_subckts(top, RING, KEEP)
    assert expanded
    assert [d.name for d in flat.devices] == [
        "XN1.XM1", "XN1.XM2", "XN1.XM3", "XN1.XM4", "XI1",
    ]  # fmt: skip
    by = {d.name: d for d in flat.devices}
    assert by["XN1.XM1"].terminals == ["n1", "en", "vdd", "vdd"]  # y a vdd vdd through the ports
    assert by["XN1.XM3"].terminals == ["n1", "en", "XN1.x", "vss"]  # internal net
    assert by["XI1"].model == "inv" and by["XI1"].terminals == ["n1", "out", "vdd", "vss"]


def test_expand_subckts_nothing_to_do() -> None:
    top = parse_spice(TOP).find_subckt("buf")
    assert top is not None
    same, expanded = ab.expand_subckts(top, INV_SP + TOP, frozenset({"inv"}))
    assert not expanded and same is top


def test_stage_finds_the_lvs_netlist_of_a_run_without_problem(tmp_path: Path) -> None:
    """ALIGN's hierarchical runs write netlist_lvs.sp but no problem.json: the ref names the top."""
    run = tmp_path / "run"
    run.mkdir()
    (run / "netlist_lvs.sp").write_text(".subckt top a\n.ends\n")
    ref = LayoutRef(kind="align_run", backend="align", run_dir=str(run), cell="top")
    assert _run_lvs_netlist(ref) == (run / "netlist_lvs.sp", "top")
    assert _run_lvs_netlist(LayoutRef(kind="gds", path=str(run / "r.gds"), cell="top")) is None


HIER_LVS = (
    ".subckt leaf a b\nR1 a b 1k\n.ends leaf\n"
    ".subckt comp a b\nX1 a b leaf\n.ends comp\n"
)


def test_stage_lvs_uses_the_netlist_of_an_align_route_ref(tmp_path: Path) -> None:
    """The ALIGN route result (a gds ref with the run dir and a placement-variant cell) makes the
    Verification LVS request compare against the run's netlist_lvs.sp, top = the netlist's top."""
    from aicdo.core.design import DesignStore
    from aicdo.core.stages import build_request, get_stage

    run = tmp_path / "align"
    (run / "work").mkdir(parents=True)
    (run / "netlist_lvs.sp").write_text(HIER_LVS)
    routed = LayoutRef(
        kind="gds", path=str(run / "work" / "COMP_0.gds"), cell="COMP_0", backend="align",
        run_dir=str(run),
    )
    assert _run_lvs_netlist(routed) == (run / "netlist_lvs.sp", "comp")
    store = DesignStore(tmp_path / "d")
    design = store.create("comp", pdk="ihp-sg13g2", netlist_text=HIER_LVS)
    req = build_request(
        store, design, get_stage("verification").action("lvs"), {}, None, export=routed
    )
    assert req["netlist_path"] == str(run / "netlist_lvs.sp") and req["top"] == "comp"
    # without the run dir (the old ref) the original netlist is compared
    old = routed.model_copy(update={"run_dir": None})
    assert _run_lvs_netlist(old) is None
    req = build_request(
        store, design, get_stage("verification").action("lvs"), {}, None, export=old
    )
    assert req["netlist_path"] != str(run / "netlist_lvs.sp")
