"""BAG "rows" mode: one BAG cell per device row of a template, written as a device library.

The partition (loading, validation, agreement with the template), the classification of nets
(inside the row or a pin), the plan and the specs of the BAG runs, the library with multi-device
entries (from real BAG GDS fixtures in `tests/fixtures/bag/rows`: the row cells of `ota_5t`) and
the whole op with the BAG run replaced by those fixtures.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends import bag as bagmod
from aicdo.backends.bag import ROWS_ALGORITHM, ROWS_MODE, BagBackend, devices, rows, runenv
from aicdo.backends.bag import rows as rowmode
from aicdo.backends.base import BackendContext
from aicdo.ir import gdsread
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.devicelib import DeviceLibrary
from aicdo.ir.devicelib_builder import LibraryBuildError
from aicdo.ir.netlist import parse_spice
from aicdo.ops.base import OpResult
from aicdo.ops.catalogue import CreateFromNetlistRequest, LayoutRefResult
from aicdo.pdks.model import load_pdk
from tests.unit.test_bag_devices import ihp_ctx, tech

FIX = Path(__file__).parent.parent / "fixtures" / "bag" / "rows"
PDK = "ihp-sg13g2"
OTA = (FIX / "ota_5t.sp").read_text()
OTA_SPECS = runenv.BUNDLED_SPECS / "ota_5t" / "gen.yaml"
NROW, PROW = "bagrow_ota_5t_nrow", "bagrow_ota_5t_prow"
RunResult = tuple[int, str, Path]


def part(text: str) -> list[rows.RowSpec]:
    return rows.load_partition(_yaml(text))


def _yaml(text: str) -> dict[str, Any]:
    import yaml

    return yaml.safe_load(text)  # type: ignore[no-any-return]


OTA_ROWS = [
    rows.RowSpec("nrow", ["XT", "XINP", "XINN"]),
    rows.RowSpec("prow", ["XLD", "XLO"]),
]


def plan(text: str = OTA, partition: list[rows.RowSpec] | None = None, **kw: Any) -> rows.RowPlan:
    return rows.plan_rows(text, PDK, partition or OTA_ROWS, cell=kw.pop("cell", None), **kw)


# ---------------------------------------------------------------------- the partition


def test_partition_loads_rows_in_order() -> None:
    p = part("rows:\n  - {name: nrow, devices: [XT, XA]}\n  - {name: prow, devices: [XB]}\n")
    assert [(r.name, r.devices) for r in p] == [("nrow", ["XT", "XA"]), ("prow", ["XB"])]


def test_template_without_rows_is_refused_with_a_pointer() -> None:
    with pytest.raises(rows.RowsError) as exc:
        rows.load_partition(
            {"lay_class": "bag3_digital.layout.stdcells.gates.InvCore"}, "template inv"
        )
    msg = str(exc.value)
    assert "template inv" in msg and "no `rows` section" in msg and "devices mode" in msg


@pytest.mark.parametrize(
    "text, why",
    [
        ("rows: []", "non-empty list"),
        ("rows: {nrow: [XT]}", "non-empty list"),
        ("rows: [XT]", "must be {name"),
        ("rows:\n  - {name: n, devices: []}", "non-empty list of names"),
        ("rows:\n  - {name: n, devices: [XT], seg: 2}", "must be {name"),
        ("rows:\n  - {name: 'a b', devices: [XT]}", "not a word"),
        ("rows:\n  - {name: n, devices: [XT]}\n  - {name: n, devices: [XA]}", "used twice"),
    ],
)
def test_malformed_partition(text: str, why: str) -> None:
    with pytest.raises(rows.RowsError, match=why):
        part(text)


def test_unknown_device_in_a_row() -> None:
    bad = [rows.RowSpec("nrow", ["XT", "XINP", "XNOPE"]), rows.RowSpec("prow", ["XLD", "XLO"])]
    with pytest.raises(rows.RowsError) as exc:
        plan(partition=bad)
    msg = str(exc.value)
    assert "XNOPE" in msg and "nrow" in msg and "does not have" in msg


def test_device_in_two_rows() -> None:
    bad = [
        rows.RowSpec("nrow", ["XT", "XINP", "XINN"]),
        rows.RowSpec("prow", ["XLD", "XLO", "XT"]),
    ]
    with pytest.raises(rows.RowsError) as exc:
        plan(partition=bad)
    assert "XT" in str(exc.value) and "nrow and row prow" in str(exc.value)
    twice = [
        rows.RowSpec("nrow", ["XT", "XINP", "XINP", "XINN"]),
        rows.RowSpec("prow", ["XLD", "XLO"]),
    ]
    with pytest.raises(rows.RowsError, match="twice in row nrow"):
        plan(partition=twice)


def test_device_in_no_row() -> None:
    bad = [rows.RowSpec("nrow", ["XT", "XINP"]), rows.RowSpec("prow", ["XLD", "XLO"])]
    with pytest.raises(rows.RowsError) as exc:
        plan(partition=bad)
    assert "XINN" in str(exc.value) and "in no row" in str(exc.value)


def test_names_are_compared_case_insensitively() -> None:
    low = [rows.RowSpec("nrow", ["xt", "xinp", "xinn"]), rows.RowSpec("prow", ["xld", "xlo"])]
    assert [r.name for r in plan(partition=low).rows] == ["nrow", "prow"]


def test_partition_must_agree_with_the_layout_rows() -> None:
    nch, pch = {"mos_type": "nch"}, {"mos_type": "pch"}
    assert plan(row_specs=[nch, pch]).rows
    with pytest.raises(rows.RowsError, match="2 rows in `rows` but the layout has 3"):
        plan(row_specs=[nch, nch, pch])
    with pytest.raises(rows.RowsError, match="row nrow holds NMOS devices but .* mos_type pch"):
        plan(row_specs=[pch, nch])


def _bundled() -> list[tuple[str, dict[str, Any]]]:
    return [
        (p.parent.name, bagmod.load_specs(p))
        for p in sorted(runenv.BUNDLED_SPECS.glob("*/gen.yaml"))
    ]


def test_every_bundled_template_has_a_partition_that_matches_its_layout() -> None:
    names = {n for n, _ in _bundled()}
    assert {"ota_5t", "diff_pair", "comp_strongarm", "sa_double_tail", "nmos_mirror",
            "cs_amp", "cs_amp_diode", "inv_analog"} <= names  # fmt: skip
    info = Path(runenv.BUNDLED_SPECS).parent / "schematic" / "netlist_info"
    for name, specs in _bundled():
        parts = rows.load_partition(specs, name)
        layout_rows = rows.template_row_specs(specs)
        assert layout_rows is not None and len(layout_rows) == len(parts), name
        devs = [d for r in parts for d in r.devices]
        assert len(devs) == len(set(devs)), name
        # the devices are the schematic's instances (templates that have one)
        sch = info / f"{name}.yaml"
        if sch.is_file():
            assert sorted(devs) == sorted(bagmod.load_specs(sch)["instances"]), name


def test_bag_never_sees_the_rows_section() -> None:
    specs = bagmod.build_specs(None, {}, "c", "L", Path("/x"), bagmod.load_specs(OTA_SPECS))
    assert "rows" not in specs and specs["lay_class"].endswith("TapWrapper")


# ---------------------------------------------------------------------- nets


def test_net_classification_inside_the_row_or_a_pin() -> None:
    p = plan()
    n, pr = p.rows
    # tail stays inside the NMOS row; d1 / out go to the PMOS row; supplies and ports are pins
    assert n.internal == ["tail"]
    assert n.pins == [
        "inn",
        "inp",
        "vb",
        "out",
        "d1",
        "VSS",
    ]  # port order first, then d1; rail last
    assert pr.internal == []
    assert pr.pins == ["out", "d1", "VDD"]
    assert n.bulk == "VSS" and pr.bulk == "VDD"
    assert set(n.internal).isdisjoint(n.pins)


def test_a_net_of_two_rows_is_a_pin_of_both_and_a_port_is_a_pin() -> None:
    from aicdo.ir.netlist import Device

    def dev(name: str, d: str, g: str, s: str) -> Device:
        return Device(name=name, model="m", terminals=[d, g, s, "VSS"])

    row_a = [dev("A1", "x", "g", "t"), dev("A2", "y", "g2", "t")]
    row_b = [dev("B1", "x", "g3", "VSS")]
    (ins_a, out_a), (ins_b, out_b) = rows.classify_nets([row_a, row_b], ["g2", "VSS"])
    # g, t (two devices of the row) and y are used nowhere else: inside
    assert ins_a == ["g", "t", "y"]
    assert out_a == ["x", "VSS", "g2"]  # x is B1's drain too; g2 is a port
    assert ins_b == ["g3"] and out_b == ["x", "VSS"]


def test_a_gate_or_drain_on_the_bulk_net_is_refused() -> None:
    text = OTA.replace("XT tail vb VSS VSS", "XT tail VSS VSS VSS")
    with pytest.raises(rows.RowsError, match="XT in row nrow has its gate on the bulk net VSS"):
        plan(text)
    text = OTA.replace("XT tail vb VSS VSS", "XT VSS vb tail VSS")
    with pytest.raises(rows.RowsError, match="XT in row nrow has its drain on the bulk net VSS"):
        plan(text)


def test_a_row_mixing_nmos_and_pmos_or_bulk_nets_is_refused() -> None:
    mixed = [rows.RowSpec("r", ["XT", "XINP", "XINN", "XLD", "XLO"])]
    with pytest.raises(rows.RowsError, match="mixes NMOS and PMOS"):
        plan(partition=mixed)
    text = OTA.replace("XINN out inn tail VSS", "XINN out inn tail vbulk")
    with pytest.raises(rows.RowsError, match="different bulk nets"):
        plan(text)


def test_only_transistors_and_the_ihp_plugin() -> None:
    with pytest.raises(devices.DevicesError, match=r"XR1 \(rsil\)"):
        plan(OTA.replace(".ends", "XR1 a b VSS rsil w=0.5u l=2u m=1\n.ends"))
    with pytest.raises(devices.DevicesError, match="IHP"):
        rows.plan_rows(OTA, "sky130A", OTA_ROWS)


# ---------------------------------------------------------------------- the plan and the specs


def test_plan_sizes_come_from_the_netlist() -> None:
    p = plan(cell="bagrow_ota_5t")
    n, pr = p.rows
    assert [r.block for r in p.rows] == [NROW, PROW] and p.cell == "bagrow_ota_5t"
    assert [(d.name, d.ng, d.w_units, d.l_units) for d in n.devices] == [
        ("XT", 4, 80, 26), ("XINP", 4, 80, 26), ("XINN", 4, 80, 26),
    ]  # fmt: skip
    assert [(d.name, d.ng, d.w_units) for d in pr.devices] == [("XLD", 4, 120), ("XLO", 4, 120)]
    assert (n.fingers, n.polarity, pr.polarity) == (12, "nmos", "pmos")
    assert p.ports == ["inn", "inp", "vb", "out", "VDD", "VSS"]
    assert n.gate_nets == ["vb", "inp", "inn"] and n.ds_nets == ["tail", "d1", "out"]
    assert pr.gate_nets == ["d1"] and pr.ds_nets == ["d1", "out"]


def test_a_width_not_on_the_grid_is_snapped_like_devices_mode() -> None:
    text = OTA.replace(
        "XT tail vb VSS VSS sg13_lv_nmos w=1.6u", "XT tail vb VSS VSS sg13_lv_nmos w=1.63u"
    )
    p = plan(text)
    assert any(w.startswith("warning: XT") and "snapped" in w for w in p.warnings)
    with pytest.raises(devices.DevicesError, match="snap_l"):
        plan(OTA.replace("l=0.13u", "l=0.2u", 1))


def test_taps_modes_and_the_one_tap_reach() -> None:
    with pytest.raises(rows.RowsError, match="taps='left'"):
        plan(taps="left")
    # 12 fingers are far from one tap: both, with a note; 2 fingers are not
    assert [r.taps for r in plan(taps="one").rows] == ["both", "both"]
    assert any(m.startswith("note: ") and "taps=one" in m for m in plan(taps="one").warnings)
    assert [r.taps for r in plan(taps="both").rows] == ["both", "both"]
    assert rows.row_cell_taps("one", 4) == "one" and rows.row_cell_taps("one", 7) == "both"
    none = plan(taps="none")
    assert [r.taps for r in none.rows] == ["none", "none"]
    assert any(m.startswith("warning: taps=none") for m in none.warnings)


def test_row_cell_specs_describe_the_row() -> None:
    p = plan(cell="bagrow_ota_5t")
    s = rows.row_cell_specs(p.rows[0], Path("/run/out"), "LIB")
    assert s["lay_class"].endswith("MOSDeviceWrapper") and s["impl_cell"] == NROW
    prm = s["params"]
    assert prm["cls_name"] == rows.ROW_CORE_CLASS and prm["draw_taps"] is True
    assert (prm["taps"], prm["bulk"], prm["rail_in_core"]) == ("both", "VSS", True)
    # NMOS: rail and one gate wire per gate net below, one drain / source wire per net above
    row = prm["params"]["pinfo"]["row_specs"][0]
    assert row == {"mos_type": "nch", "width": 80, "threshold": "standard",
                   "bot_wires": ["sup", "sig<0:2>"], "top_wires": ["sig<0:2>"]}  # fmt: skip
    assert prm["params"]["pinfo"]["lch"] == 26
    assert prm["params"]["devices"][1] == {
        "name": "XINP", "seg": 4, "w": 80, "d": "d1", "g": "inp", "s": "tail"
    }  # fmt: skip
    assert prm["params"]["rail"] == "VSS" and prm["params"]["pins"] == [
        "inn",
        "inp",
        "vb",
        "out",
        "d1",
    ]
    # PMOS: gate wire below, drain wires then the rail above
    prow = rows.row_cell_specs(p.rows[1], Path("/run/out"), "LIB")["params"]["params"]["pinfo"]
    assert prow["row_specs"][0]["bot_wires"] == ["sig"]
    assert prow["row_specs"][0]["top_wires"] == ["sig<0:1>", "sup"]
    # taps=none: the core still draws the rail (sources on it), so the sup track stays
    q = plan(taps="none")
    spec = rows.row_cell_specs(q.rows[0], Path("/o"), "L")["params"]["params"]["pinfo"][
        "row_specs"
    ][0]
    assert spec["bot_wires"] == ["sup", "sig<0:2>"]
    # a row whose sources are not on the bulk net has no rail of its own: none + taps=none = no sup
    text = (
        OTA.replace("XT tail vb VSS VSS", "XT tail vb x VSS")
        .replace("XINP d1 inp tail VSS", "XINP d1 inp x VSS")
        .replace("XINN out inn tail VSS", "XINN out inn x VSS")
    )
    r = plan(text, taps="none").rows[0]
    assert r.rail_in_core is False
    assert rows.row_cell_specs(r, Path("/o"), "L")["params"]["params"]["pinfo"]["row_specs"][0][
        "bot_wires"
    ] == ["sig<0:2>"]


def test_single_wire_rows_use_a_plain_sig_wire() -> None:
    inv = (
        ".subckt inv in out VDD VSS\n"
        "XN out in VSS VSS sg13_lv_nmos w=0.8u l=0.13u ng=2 m=1\n.ends\n"
    )
    p = rows.plan_rows(inv, PDK, [rows.RowSpec("nrow", ["XN"])], taps="one")
    assert p.rows[0].taps == "one" and p.rows[0].pins == ["in", "out", "VSS"]
    spec = rows.row_cell_specs(p.rows[0], Path("/o"), "L")["params"]["params"]["pinfo"][
        "row_specs"
    ][0]
    assert spec["bot_wires"] == ["sup", "sig"] and spec["top_wires"] == ["sig"]


# ---------------------------------------------------------------------- the library


def cells_from_fixtures(p: rows.RowPlan, tmp_path: Path) -> dict[str, devices.CellGeometry]:
    t = tech()
    ext = {
        r.block: devices.cell_extent(
            FIX / f"{r.block}.gds", r.block, FIX / f"{r.block}.box.json", t
        )
        for r in p.rows
    }
    margins = devices.derive_margins(ext, PDK)
    out: dict[str, devices.CellGeometry] = {}
    for r in p.rows:
        mx, my = margins[r.block]
        out[r.block] = devices.read_cell(
            FIX / f"{r.block}.gds", r.block, t, tmp_path / "cells" / f"{r.block}.gds",
            FIX / f"{r.block}.box.json", (t.to_dbu(mx / 1000), t.to_dbu(my / 1000)),
            pin_names=r.pins,
        )  # fmt: skip
    return out


def test_library_has_one_multi_device_entry_per_row(tmp_path: Path) -> None:
    p = plan(cell="bagrow_ota_5t")
    cells = cells_from_fixtures(p, tmp_path)
    cards = load_pdk(PDK).device_cards
    lvs = p.lvs_text(cards)
    run = tmp_path / "lib"
    lib, msgs = rows.write_row_library(p, cells, run, pdk=PDK, tech=tech(), lvs_text=lvs)
    assert msgs == []
    lib.check()
    assert lib.producer == "bag" and lib.instance_count == 2
    by = {d.cell: d for d in lib.devices}
    assert set(by) == {NROW, PROW}
    n = by[NROW]
    assert n.model is None and n.pins == ["inn", "inp", "vb", "out", "d1", "VSS"]
    assert [(m.name, m.model, m.nodes) for m in n.members] == [
        ("MT", "sg13_lv_nmos", ["tail", "vb", "VSS", "VSS"]),
        ("MINP", "sg13_lv_nmos", ["d1", "inp", "tail", "VSS"]),
        ("MINN", "sg13_lv_nmos", ["out", "inn", "tail", "VSS"]),
    ]
    assert n.members[0].params["ng"] == 4 and n.members[0].params["m"] == 1
    assert n.instances == {"nrow": {p_: p_ for p_ in n.pins}}  # pins on the nets of the same name
    assert by[PROW].pins == ["out", "d1", "VDD"]
    assert [m.name for m in by[PROW].members] == ["MLD", "MLO"]
    # the LVS netlist is the template's own, the source netlist is kept
    got = parse_spice((run / "netlist_lvs.sp").read_text())
    assert sorted(d.name for d in got.subckts[0].devices) == ["MINN", "MINP", "MLD", "MLO", "MT"]
    assert (run / "netlist.sp").read_text() == p.source_text
    # the problem: abstracts with the row's pins, nets joining the rows by name
    prob = lib.load_problem()
    assert {pn.name for pn in prob.blocks[NROW].pins} == set(n.pins)
    assert {pn.name for pn in prob.blocks[PROW].pins} == {"out", "d1", "VDD"}
    nets = {net.name: sorted(f"{r.instance}.{r.pin}" for r in net.pins) for net in prob.nets}
    assert nets["out"] == ["nrow.out", "prow.out"] and nets["d1"] == ["nrow.d1", "prow.d1"]
    assert nets["VSS"] == ["nrow.VSS"] and "tail" not in nets  # in-row nets are not routed
    assert [i.name for i in prob.instances] == ["nrow", "prow"]
    # the cells are flat with a label per pin
    lab = gdsread.read_gds(run / "devices_pins.gds")
    texts = sorted(e.text for e in lab.cells[NROW] if e.kind == "text")
    assert sorted(set(texts)) == sorted(n.pins)
    # the consumer's view: one subcircuit per row with its devices and the in-row net inside
    subs = {s.name: s for s in lib.device_subckts().subckts}
    assert subs[NROW].ports == n.pins and len(subs[NROW].devices) == 3
    assert {t for d in subs[NROW].devices for t in d.terminals} - set(n.pins) == {"tail"}
    assert "tail" in rows.row_lvs_text(lib, NROW)
    # the preview puts the row cells side by side
    prev = gdsread.read_gds(run / "devices_preview.gds")
    assert sorted(e.sname for e in prev.cells["bagrow_ota_5t_devices"] if e.kind == "sref") == [
        NROW,
        PROW,
    ]


def test_a_pin_without_a_shape_is_an_error(tmp_path: Path) -> None:
    p = plan(cell="bagrow_ota_5t")
    r = p.rows[1]
    with pytest.raises(LibraryBuildError, match="no shape labelled nope"):
        devices.read_cell(
            FIX / f"{r.block}.gds", r.block, tech(), tmp_path / "c.gds",
            FIX / f"{r.block}.box.json", (0, 300), pin_names=[*r.pins, "nope"],
        )  # fmt: skip


# ---------------------------------------------------------------------- the op


class FakeBag:
    """Stands in for gen_cell.py: puts the fixture GDS and box of the row cell where BAG writes."""

    def __init__(self) -> None:
        self.specs: dict[str, dict[str, Any]] = {}

    async def __call__(self, self_: Any, *args: Any) -> RunResult:
        _home, specs_path, flags, work, _ctx, log_name, tech_key = args
        specs = bagmod.load_specs(specs_path)
        cell = specs["impl_cell"]
        self.specs[cell] = specs
        assert flags == ("-raw",) and tech_key == "ihp"
        out = Path(specs["root_dir"])
        shutil.copy(FIX / f"{cell}.gds", out / f"{cell}.gds")
        shutil.copy(FIX / f"{cell}.box.json", out / f"{cell}.box.json")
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


def ctx_of(tmp_path: Path) -> BackendContext:
    if not (tmp_path / "bag").exists():
        return ihp_ctx(tmp_path)
    return BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run", pdk=PDK,
        settings={"bag_home": str(tmp_path / "bag")},
    )  # fmt: skip


async def create(
    tmp_path: Path, options: dict[str, Any], text: str = OTA, name: str = "bagrow_ota_5t"
) -> Any:
    return await BagBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=text, name=name, options={"pdk": PDK, **options}),
        ctx_of(tmp_path),
    )


async def test_create_in_rows_mode_writes_the_library(tmp_path: Path, fake_bag: FakeBag) -> None:
    res = await create(tmp_path, {"mode": ROWS_MODE, "specs_file": str(OTA_SPECS)})
    assert isinstance(res, LayoutRefResult) and res.ok, res.messages
    assert sorted(fake_bag.specs) == [NROW, PROW]
    assert fake_bag.specs[NROW]["params"]["rail_in_core"] is True
    ref = res.layout
    assert ref is not None and ref.backend == "bag" and ref.device_lib
    assert ref.cell == "bagrow_ota_5t_devices"
    lib = DeviceLibrary.load(ref.device_lib)
    assert lib.instance_count == 2 and [len(d.members) for d in lib.devices] == [3, 2]
    text = "\n".join(res.messages)
    assert "5 device(s) of template ota_5t drawn as 2 row cell(s)" in text
    assert f"row nrow ({NROW}): nmos, 3 device(s) XT, XINP, XINN (12 fingers), taps both" in text
    assert "pins inn, inp, vb, out, d1, VSS; wired inside: tail" in text
    assert "not placed relative to each other or connected" in text


async def test_rows_mode_needs_a_template_with_rows(tmp_path: Path, fake_bag: FakeBag) -> None:
    res = await create(tmp_path, {"mode": ROWS_MODE})
    assert not res.ok and "options.specs_file" in res.messages[0]
    # a template without a partition (bag3_digital style) is refused, BAG never runs
    inv = tmp_path / "inv.yaml"
    inv.write_text("lay_class: bag3_digital.layout.stdcells.gates.InvCore\nparams: {}\n")
    res = await create(tmp_path, {"mode": ROWS_MODE, "specs_file": str(inv)})
    assert not res.ok and "no `rows` section" in res.messages[0]
    assert fake_bag.specs == {}
    res = await create(tmp_path, {"mode": ROWS_MODE, "specs_file": str(tmp_path / "nope.yaml")})
    assert not res.ok and "specs_file not found" in res.messages[0]


async def test_rows_mode_refuses_a_netlist_that_does_not_fit_the_partition(
    tmp_path: Path, fake_bag: FakeBag
) -> None:
    text = OTA.replace(".ends", "XEXTRA a b VSS VSS sg13_lv_nmos w=0.4u l=0.13u ng=1 m=1\n.ends")
    res = await create(tmp_path, {"mode": ROWS_MODE, "specs_file": str(OTA_SPECS)}, text)
    assert not res.ok and "XEXTRA" in res.messages[0] and "in no row" in res.messages[0]
    assert fake_bag.specs == {}


async def test_rows_mode_is_ihp_only_and_rejects_bad_params(
    tmp_path: Path, fake_bag: FakeBag
) -> None:
    ctx = ctx_of(tmp_path)
    sky = await BagBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=OTA, name="x",
            options={"mode": ROWS_MODE, "pdk": "sky130A", "specs_file": str(OTA_SPECS)},
        ),
        BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", settings=ctx.settings),
    )  # fmt: skip
    assert not sky.ok and "IHP" in sky.messages[0]
    bad = await create(tmp_path, {"mode": ROWS_MODE, "specs_file": str(OTA_SPECS), "params": "{}x"})
    assert not bad.ok and "not valid JSON" in bad.messages[0]


def _template_netlist(seg_in: int) -> str:
    """What BAG's netlist generation (standard SPICE) gives for ota_5t with `seg_in` fingers on
    the input pair (W = seg_in * 0.4 um per device, as in the fixture's seg 4 -> 1.6 um)."""
    w = f"{seg_in * 0.4:g}u"
    out = []
    for line in OTA.splitlines():
        if line.startswith(("XINN ", "XINP ")):
            line = line.replace("w=1.6u", f"w={w}").replace("ng=4", f"ng={seg_in}")
        out.append(line)
    return "\n".join(out) + "\n"


@pytest.fixture
def fake_template_netlist(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Stands in for `netlist.from_template`: returns the standard SPICE the params would give."""
    calls: list[dict[str, Any]] = []

    async def run(self: BagBackend, req: Any, ctx: BackendContext) -> OpResult:
        calls.append({"template": req.template, "params": req.params, "name": req.name})
        out = Path(ctx.run_dir) / "bag_out"
        out.mkdir(parents=True, exist_ok=True)
        sp = out / f"{req.name}.sp"
        sp.write_text(_template_netlist(int(req.params.get("params", {}).get("seg_in", 4))))
        return OpResult(
            ok=True, messages=["netlist"],
            artifacts=[
                Artifact(kind=ArtifactKind.SPICE, path=str(sp), metadata={"role": "standard"})
            ],
        )  # fmt: skip

    monkeypatch.setattr(BagBackend, "_netlist_from_template", run)
    return calls


async def test_rows_mode_follows_template_params_and_warns_about_the_design_netlist(
    tmp_path: Path, fake_bag: FakeBag, fake_template_netlist: list[dict[str, Any]]
) -> None:
    res = await create(
        tmp_path,
        {"mode": ROWS_MODE, "specs_file": str(OTA_SPECS), "params": '{"params": {"seg_in": 6}}'},
    )
    assert isinstance(res, LayoutRefResult) and res.ok, res.messages
    assert fake_template_netlist == [
        {"template": str(OTA_SPECS), "params": {"params": {"seg_in": 6}}, "name": "bagrow_ota_5t"}
    ]
    # the NMOS row cell follows the template: the input pair has 6 fingers each now
    devs = {d["name"]: d for d in fake_bag.specs[NROW]["params"]["params"]["devices"]}
    assert devs["XINN"]["seg"] == devs["XINP"]["seg"] == 6 and devs["XT"]["seg"] == 4
    text = "\n".join(res.messages)
    assert "warning: the design netlist has XINN ng=4 w=1.6u, the template with these " in text
    assert "gives ng=6 w=2.4u" in text and "XINP" in text
    assert "2 difference(s) between the design netlist and the template" in text
    assert "the row cells follow the template" in text
    assert "(16 fingers)" in text and "(12 fingers)" not in text
    # the library's LVS netlist is the regenerated one, and the result says so
    assert (
        "the LVS netlist (netlist_lvs.sp) is the template regenerated with options.params" in text
    )
    assert res.layout is not None and res.layout.device_lib
    lib = DeviceLibrary.load(res.layout.device_lib)
    assert "2.4" in lib.path(lib.netlist_lvs).read_text()


async def test_rows_mode_params_that_change_nothing_do_not_warn(
    tmp_path: Path, fake_bag: FakeBag, fake_template_netlist: list[dict[str, Any]]
) -> None:
    res = await create(
        tmp_path,
        {"mode": ROWS_MODE, "specs_file": str(OTA_SPECS), "params": '{"params": {"seg_in": 4}}'},
    )
    assert res.ok, res.messages
    text = "\n".join(res.messages)
    assert "warning: the design" not in text and "difference(s)" not in text
    assert "netlist regenerated from the template" in text


async def test_rows_mode_without_params_uses_the_design_netlist(
    tmp_path: Path, fake_bag: FakeBag, fake_template_netlist: list[dict[str, Any]]
) -> None:
    res = await create(tmp_path, {"mode": ROWS_MODE, "specs_file": str(OTA_SPECS)})
    assert res.ok and fake_template_netlist == []
    assert "the LVS netlist (netlist_lvs.sp) is the design netlist" in "\n".join(res.messages)


async def test_rows_mode_with_the_stage_origin_follows_the_design_netlist(
    tmp_path: Path, fake_bag: FakeBag, fake_template_netlist: list[dict[str, Any]]
) -> None:
    """The stage planner filled the template and its params (the netlist was made with them): the
    design netlist is the source, nothing is regenerated, no difference to warn about."""
    opts = {
        "mode": ROWS_MODE, "specs_file": str(OTA_SPECS), "params": '{"params": {"seg_in": 4}}',
        "netlist_origin": "template",
    }  # fmt: skip
    res = await create(tmp_path, opts)
    assert res.ok and fake_template_netlist == []
    text = "\n".join(res.messages)
    assert "with 1 parameter(s), as the Netlist stage made the design netlist" in text
    assert "warning:" not in text and "is the design netlist" in text


async def test_rows_mode_with_an_edited_netlist_warns_and_names_partition_mismatches(
    tmp_path: Path, fake_bag: FakeBag, fake_template_netlist: list[dict[str, Any]]
) -> None:
    opts = {
        "mode": ROWS_MODE, "specs_file": str(OTA_SPECS), "netlist_origin": "template-edited",
    }  # fmt: skip
    res = await create(tmp_path, opts, OTA.replace("w=1.6u", "w=2.0u"))
    assert res.ok and "was edited after the Netlist stage made it" in "\n".join(res.messages)
    assert fake_template_netlist == []
    gone = "\n".join(line for line in OTA.splitlines() if not line.startswith("XLO "))
    res = await create(tmp_path, opts, gone + "\n")
    assert not res.ok and "XLO" in res.messages[0]
    extra = OTA.replace(".ends", "XNEW a b VSS VSS sg13_lv_nmos w=0.4u l=0.13u ng=1 m=1\n.ends")
    res = await create(tmp_path, opts, extra)
    assert not res.ok and "XNEW" in res.messages[0] and "in no row" in res.messages[0]


async def test_rows_mode_without_any_template_is_refused_clearly(
    tmp_path: Path, fake_bag: FakeBag
) -> None:
    res = await create(tmp_path, {"mode": ROWS_MODE})
    assert not res.ok and "options.specs_file" in res.messages[0]
    assert "Netlist stage" in res.messages[0]


def test_netlist_differences_name_devices_sizes_and_nets_and_count_the_rest() -> None:
    base = parse_spice(OTA).subckts[0]
    other_text = (
        OTA.replace(
            "XT tail vb VSS VSS sg13_lv_nmos w=1.6u", "XT tail vb VSS VSS sg13_lv_nmos w=2.4u"
        )
        .replace("XLD d1 d1 VDD", "XLD d1 vb VDD")
        .replace("XLO out", "XLX out")
    )
    diffs = rowmode.netlist_differences(base, parse_spice(other_text).subckts[0])
    assert (
        "connects XLD to d1 d1 VDD VDD, the template with these parameters to d1 vb VDD VDD"
        in diffs[0]
    )
    assert "has no such device" in diffs[1] and "XLO" in diffs[1]
    assert diffs[2] == (
        "the design netlist has XT w=1.6u, the template with these parameters gives w=2.4u"
    )
    assert "XLX" in diffs[3]
    assert rowmode.netlist_differences(base, base) == []
    warns = rowmode.difference_warnings(diffs, limit=2)
    assert len(warns) == 4 and warns[2] == "warning: and 2 more difference(s) not listed"
    assert "4 difference(s)" in warns[3] and "LVS compares the layout against it" in warns[3]


# ---------------------------------------------------------------------- the option and features


async def test_rows_entry_in_the_cell_catalogue(tmp_path: Path) -> None:
    ctx = ihp_ctx(tmp_path)
    ctx.settings["bag_home"] = str(tmp_path / "bag")
    algs = await BagBackend().algorithms("cell", ctx)
    row = next(a for a in algs if a.name == ROWS_ALGORITHM)
    assert row.available and not row.default
    assert row.label == "Split by Device Rows"
    assert row.options_schema["x-request"] == {"mode": ROWS_MODE}
    assert row.options_schema["x-needs-template"] is True
    assert row.options_schema["properties"]["taps"]["enum"] == ["both", "one", "none"]
    assert row.options_schema["properties"]["taps"]["default"] == "one"
    # the devices mode stays as it was, and neither is the default
    dev = next(a for a in algs if a.name == "devices")
    assert "x-needs-template" not in dev.options_schema
    assert [a.name for a in algs if a.default] not in (["rows"], ["devices"])


async def test_rows_entry_is_unavailable_off_ihp_and_without_bag(tmp_path: Path) -> None:
    from tests.unit.test_bag import make_home

    sky = BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run", pdk="sky130A",
        settings={"bag_home": str(make_home(tmp_path))},
    )  # fmt: skip
    row = next(a for a in await BagBackend().algorithms("cell", sky) if a.name == "rows")
    assert not row.available and "IHP" in row.reason
    none = BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run", pdk=PDK,
        settings={"bag_home": str(tmp_path / "missing")},
    )  # fmt: skip
    row = next(a for a in await BagBackend().algorithms("cell", none) if a.name == "rows")
    assert not row.available and row.reason


def test_capability_features_declare_the_mode() -> None:
    f = BagBackend().capabilities()["layout.create_from_netlist"].features
    assert f["produces_device_library"] == {"option": "mode", "value": "devices"}  # unchanged
    assert f["produces_device_library_modes"] == [
        {"option": "mode", "value": "devices"},
        {"option": "mode", "value": "rows", "needs_template": True},
    ]
    assert f["requires_option"] == "template"
