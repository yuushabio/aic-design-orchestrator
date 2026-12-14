"""AICL routing of a foreign placement: on the producer's device cells when the layout carries a
device library (abstracts, one cell per device, exact positions), else on AICL's own devices."""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from aicdo.backends.aicl import AiclBackend
from aicdo.backends.base import BackendContext, CapabilityInfo
from aicdo.backends.fake import FakeBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.core.stages import compatible
from aicdo.ir import gdsbbox
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.devicelib import DeviceLibrary, LibraryDevice
from aicdo.ir.handoff import (
    GroupPosition,
    apply_to_problem,
    library_fits,
    shape_box_to_origin_box,
)
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.physical import (
    Block,
    InstanceDef,
    PlacedInstance,
    Placement,
    PlacementProblem,
    PlacementSource,
    Rect,
    Tech,
)
from aicdo.ops.catalogue import CreateFromNetlistRequest, LayoutRefResult, RouteRequest
from tests.conftest import make_engine

URL = "http://aicl.test"
NETLIST = (
    "* ota\n.subckt ota a b c\nXM1 a b c c sg13_lv_nmos w=4u l=0.5u\n"
    "XM2 a a b b sg13_lv_pmos w=6u l=0.5u\n.ends\n"
)
#: shape boxes (x1, y1, x2, y2) of the two device cells in the library GDS
NMOS = (150, 150, 3110, 3230)
PMOS = (310, 310, 3820, 4520)
SIZES = {"XM1": (3260, 3380), "XM2": (4130, 4830)}  # box from the cell origin, with margin


# ---------------------------------------------------------------- tiny GDS writer


def _rec(rt: int, dt: int, payload: bytes = b"") -> bytes:
    return struct.pack(">HBB", 4 + len(payload), rt, dt) + payload


def write_gds(path: Path, cells: dict[str, tuple[int, int, int, int]]) -> None:
    out = _rec(0x00, 0x02, struct.pack(">h", 600)) + _rec(0x01, 0x02, b"\0" * 24)
    out += _rec(0x02, 0x06, b"LIB") + _rec(0x03, 0x05, struct.pack(">2d", 1e-3, 1e-9))
    for name, (x1, y1, x2, y2) in cells.items():
        n = name.encode() + (b"\0" if len(name) % 2 else b"")
        out += _rec(0x05, 0x02, b"\0" * 24) + _rec(0x06, 0x06, n)
        pts = [x1, y1, x2, y1, x2, y2, x1, y2, x1, y1]
        out += _rec(0x08, 0x00) + _rec(0x0D, 0x02, struct.pack(">h", 1))
        out += _rec(0x0E, 0x02, struct.pack(">h", 0)) + _rec(0x10, 0x03, struct.pack(">10i", *pts))
        out += _rec(0x11, 0x00) + _rec(0x07, 0x00)
    path.write_bytes(out + _rec(0x04, 0x00))


def make_lib(d: Path) -> str:
    d.mkdir(parents=True, exist_ok=True)
    write_gds(d / "devices.gds", {"nmos_c": NMOS, "pmos_c": PMOS})
    tech = Tech(name="t", dbu_per_um=1000, manufacturing_grid=5, layers=[], vias=[])
    blocks = {
        "nmos_c": Block(name="nmos_c", width=3260, height=3380),
        "pmos_c": Block(name="pmos_c", width=4130, height=4830),
    }
    prob = PlacementProblem(
        name="ota", tech=tech, blocks=blocks,
        instances=[
            InstanceDef(name="XM1", block="nmos_c"),
            InstanceDef(name="XM2", block="pmos_c"),
        ],
    )  # fmt: skip
    (d / "problem.json").write_text(prob.model_dump_json())
    lib = DeviceLibrary(
        producer="native", pdk="ihp-sg13g2", cell="ota", ports=["a", "b", "c"],
        devices=[
            LibraryDevice(
                block="nmos_c", cell="nmos_c", model="sg13_lv_nmos", pins=["D", "G", "S", "B"],
                instances={"XM1": {"D": "a", "G": "b", "S": "c", "B": "c"}},
            ),
            LibraryDevice(
                block="pmos_c", cell="pmos_c", model="sg13_lv_pmos", pins=["D", "G", "S", "B"],
                instances={"XM2": {"D": "a", "G": "a", "S": "b", "B": "b"}},
            ),
        ],
    )  # fmt: skip
    return str(lib.save(d))


def placement(
    backend: str = "native", sizes: dict[str, tuple[int, int]] | None = None
) -> Placement:
    return Placement(
        placements=[
            PlacedInstance(name="XM1", x=1000, y=2000, orient="R0"),
            PlacedInstance(name="XM2", x=6000, y=2000, orient="MX"),
        ],
        source=PlacementSource(
            backend=backend, dbu_per_um=1000, devices={"XM1": "XM1", "XM2": "XM2"},
            sizes=sizes or SIZES,
        ),
    )  # fmt: skip


# ---------------------------------------------------------------- mocked editor


class Editor:
    """Records the commands (and uploaded files) the backend sends; answers ``ls cells``."""

    def __init__(self, rows: str) -> None:
        self.rows = rows
        self.cmds: list[str] = []
        self.files: dict[str, str] = {}
        respx.post(f"{URL}/api/cmd").mock(side_effect=self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        cmd = body["command"]
        self.cmds.append(cmd)
        self.files.update(body.get("files") or {})
        lines = [{"kind": "plain", "text": ln} for ln in self.rows.splitlines()]
        reply = {"ok": True, "lines": lines if cmd == "ls cells" else []}
        return httpx.Response(200, json={"session": "a" * 32, "files": [], **reply})


def ctx(tmp_path: Path) -> BackendContext:
    return BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run", pdk="ihp-sg13g2",
        settings={"url": URL, "token": "aicl_abc_secret"},
    )  # fmt: skip


def fake_create(seen: dict[str, Any]) -> Any:
    async def create(self: Any, c: Any, req: Any, ctx: Any, run_dir: Any) -> LayoutRefResult:
        seen["create"] = req
        Path(req.out_dir).mkdir(parents=True, exist_ok=True)
        canvas = str(req.options["canvas"])
        return LayoutRefResult(
            messages=["built"], layout=LayoutRef(kind="session", backend="aicl-copilot-studio", canvas=canvas)  # noqa: E501
        )

    return create


def route_request(tmp_path: Path, device_lib: str | None, plc: Placement) -> RouteRequest:
    net = tmp_path / "ota.sp"
    net.write_text(NETLIST)
    pl = tmp_path / "placement.json"
    pl.write_text(plc.model_dump_json())
    layout = LayoutRef(
        kind="native", backend="native", run_dir=str(tmp_path), device_lib=device_lib
    )
    return RouteRequest(
        layout=layout, netlist_path=str(net), name="ota", top="ota", placement_path=str(pl),
        out_dir=str(tmp_path / "run"),
    )  # fmt: skip


# ---------------------------------------------------------------- helpers


def test_gds_bbox_reads_flat_cells(tmp_path: Path) -> None:
    write_gds(tmp_path / "d.gds", {"a": NMOS, "b": PMOS})
    assert gdsbbox.cell_bboxes(tmp_path / "d.gds") == {"a": NMOS, "b": PMOS}


def test_library_fits_checks_entries_and_sizes(tmp_path: Path) -> None:
    lib = DeviceLibrary.load(make_lib(tmp_path / "lib"))
    prob = lib.load_problem()
    assert library_fits(prob, placement()) is None
    assert "XM2" in str(library_fits(prob, placement(sizes={**SIZES, "XM2": (5000, 5000)})))
    assert library_fits(prob, Placement()) == "the placement has no source block"


# ---------------------------------------------------------------- the route handoff


@respx.mock
async def test_library_route_places_each_device_at_its_exact_position(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(AiclBackend, "_create", fake_create(seen))
    ed = Editor("cell kind x y w h orient\nXM1 Cell 0 0 2.96 3.08 R0\nXM2 Cell 5 5 3.51 4.21 R0\n")
    lib = make_lib(tmp_path / "lib")
    req = route_request(tmp_path, lib, placement())
    res = await AiclBackend().handle("layout.route", req, ctx(tmp_path))
    assert res.ok, res.messages
    # the library's device cells are the abstracts of the canvas
    creq = seen["create"]
    assert isinstance(creq, CreateFromNetlistRequest)
    assert [b.cell for b in creq.abstracts] == ["nmos_c", "pmos_c"]
    assert res.messages[0] == (
        "routes the native placement on the native device cells (abstracts from the device "
        "library) in AICL canvas aicdo_ota_ho"
    )
    # place --from: one row per device, lower-left of the *shapes*, unshifted
    assert "place --from aicdo_placement.json" in ed.cmds
    rows = {r["name"]: r for r in json.loads(ed.files["aicdo_placement.json"])["instances"]}
    # XM1 R0: origin (1000, 2000), shapes start at (150, 150) from it
    assert (rows["XM1"]["x"], rows["XM1"]["y"], rows["XM1"]["orient"]) == (1150, 2150, "R0")
    # XM2 MX: box (4130 x 4830) mirrored about x keeps x, flips y; shapes y: 4830 - 4520 = 310
    assert (rows["XM2"]["x"], rows["XM2"]["y"], rows["XM2"]["orient"]) == (6310, 2310, "MX")
    assert not any(m.startswith("warning") for m in res.messages)
    assert "route" in ed.cmds


@respx.mock
async def test_library_route_warns_when_aicl_cell_size_differs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(AiclBackend, "_create", fake_create({}))
    Editor("cell kind x y w h orient\nXM1 Cell 0 0 9 9 R0\nXM2 Cell 5 5 3.51 4.21 R0\n")
    req = route_request(tmp_path, make_lib(tmp_path / "lib"), placement())
    res = await AiclBackend().handle("layout.route", req, ctx(tmp_path))
    assert res.ok
    assert any(m.startswith("warning: AICL cell XM1 is 9.0 x 9.0 um") for m in res.messages)


@respx.mock
async def test_no_library_keeps_the_fresh_canvas_behaviour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(AiclBackend, "_create", fake_create(seen))
    ed = Editor("cell kind x y w h orient\nXM1 Cell 0 0 2.96 3.08 R0\nXM2 Cell 5 5 3.51 4.21 R0\n")
    req = route_request(tmp_path, None, placement("align"))
    res = await AiclBackend().handle("layout.route", req, ctx(tmp_path))
    assert res.ok, res.messages
    assert seen["create"].abstracts is None or not seen["create"].abstracts
    assert res.messages[0].startswith("warning: align left no device library: AICL rebuilds")
    assert res.messages[1] == "routes the align placement on a fresh AICL canvas aicdo_ota_ho"
    # positions shifted so the lower-left device is at 0,0 (the old behaviour)
    rows = {r["name"]: r for r in json.loads(ed.files["aicdo_placement.json"])["instances"]}
    assert (rows["XM1"]["x"], rows["XM1"]["y"]) == (0, 0)
    assert (rows["XM2"]["x"], rows["XM2"]["y"]) == (5000, 0)


@respx.mock
async def test_library_not_matching_the_placement_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(AiclBackend, "_create", fake_create(seen))
    Editor("cell kind x y w h orient\nXM1 Cell 0 0 2.96 3.08 R0\nXM2 Cell 5 5 3.51 4.21 R0\n")
    other = placement("align", sizes={"XM1": (1000, 1000), "XM2": (1000, 1000)})
    req = route_request(tmp_path, make_lib(tmp_path / "lib"), other)
    res = await AiclBackend().handle("layout.route", req, ctx(tmp_path))
    assert res.ok, res.messages
    assert not seen["create"].abstracts
    assert res.messages[0].startswith("warning: the align placement does not fit the device")
    assert "the routed cells are not align's" in res.messages[0]
    assert res.messages[1] == "routes the align placement on a fresh AICL canvas aicdo_ota_ho"


# ---------------------------------------------------------------- the Routing backend list


class _Aicl(FakeBackend):
    name = "aicl-copilot-studio"

    def capabilities(self) -> dict[str, CapabilityInfo]:
        caps = super().capabilities()
        caps["layout.route"] = CapabilityInfo(
            features={
                "placement_from": True,
                "handoff_fallback": "on a fresh AICL canvas with its own devices",
                "handoff_library": "on the {producer} device cells (abstracts from the "
                "device library) in AICL",
            }
        )
        return caps


async def _compat(tmp_path: Path, device_lib: str | None, plc: Placement) -> Any:
    reg = BackendRegistry(discover=False)
    reg.register(_Aicl)
    reg.register(FakeBackend, name="native")
    eng = make_engine(tmp_path / "p", reg)
    eng.designs.create("a", pdk="ihp-sg13g2", netlist_text=NETLIST)
    f = tmp_path / "placement.json"
    f.write_text(plc.model_dump_json())

    async def run(_jc: Any) -> dict[str, Any]:
        art = {"kind": "placement", "path": str(f), "metadata": {}}
        return {"ok": True, "messages": [], "artifacts": [art]}

    job = eng.jobs.submit("layout.place", "native", {}, run)
    await eng.jobs.wait(job.id)

    def setup(d: Any) -> None:
        d.layout = LayoutRef(kind="native", backend="native", run_dir="/r", device_lib=device_lib)
        st = d.stage("placing")
        st.last_job, st.status, st.backend = job.id, "done", "native"

    d = await eng.designs.update("a", setup)
    return await compatible(eng, "routing", "route", "aicl-copilot-studio", d)


async def test_routing_reason_names_the_device_cells_when_a_library_fits(tmp_path: Path) -> None:
    c = await _compat(tmp_path, make_lib(tmp_path / "lib"), placement())
    assert c.ok and c.placement_from == "current"
    assert c.reason.startswith(
        "routes the native placement on the native device cells "
        "(abstracts from the device library) in AICL (job "
    )


async def test_routing_reason_without_library_is_unchanged(tmp_path: Path) -> None:
    c = await _compat(tmp_path, None, placement())
    assert c.ok and c.reason.startswith("routes the native placement on a fresh AICL canvas")
    assert "WARNING: native left no device library: aicl-copilot-studio rebuilds the cells" in c.reason  # noqa: E501
    other = placement(sizes={"XM1": (1, 1), "XM2": (1, 1)})
    c = await _compat(tmp_path / "x", make_lib(tmp_path / "lib"), other)
    assert c.ok and "on a fresh AICL canvas" in c.reason
    assert "WARNING: the native placement does not fit the native device library" in c.reason


# ------------------------------------------------- AICL export -> producer convention


def _aicl_export(rows: dict[str, tuple[int, int, str]]) -> Placement:
    """What AICL exports for the library canvas: positions are the lower-left of the *shapes*,
    sizes the shape box."""
    shape = {"XM1": (2960, 3080), "XM2": (3510, 4210)}
    return Placement(
        placements=[PlacedInstance(name=n, x=x, y=y, orient=o) for n, (x, y, o) in rows.items()],
        source=PlacementSource(
            backend="aicl-copilot-studio", dbu_per_um=1000, devices={n: n for n in rows}, sizes=shape  # noqa: E501
        ),
    )


def _lib_args(tmp_path: Path) -> tuple[DeviceLibrary, dict[str, str], dict[str, Any]]:
    lib = DeviceLibrary.load(make_lib(tmp_path / "lib"))
    cell_of = {"xm1": "nmos_c", "xm2": "pmos_c", "m1": "nmos_c", "m2": "pmos_c"}
    return lib, cell_of, gdsbbox.cell_bboxes(lib.gds_path)


def test_shape_box_positions_become_origin_box_positions(tmp_path: Path) -> None:
    lib, cell_of, boxes = _lib_args(tmp_path)
    exp = _aicl_export({"XM1": (1150, 2150, "R0"), "XM2": (6310, 2310, "MX")})
    out = shape_box_to_origin_box(lib.load_problem(), exp, cell_of, boxes, 1000)
    pos = {p.name: (p.x, p.y, p.orient) for p in out.placements}
    # the inverse of test_library_route_places_each_device_at_its_exact_position
    assert pos == {"XM1": (1000, 2000, "R0"), "XM2": (6000, 2000, "MX")}
    assert out.source is not None
    assert out.source.sizes == SIZES and out.source.shapes_checked
    assert library_fits(lib.load_problem(), out) is None
    # the input is untouched
    assert exp.placements[0].x == 1150
    assert exp.source is not None and not exp.source.shapes_checked


def test_unknown_entries_are_kept(tmp_path: Path) -> None:
    lib, cell_of, boxes = _lib_args(tmp_path)
    exp = _aicl_export({"XM1": (1150, 2150, "R0"), "XM2_XM3": (5, 7, "R0")})
    out = shape_box_to_origin_box(lib.load_problem(), exp, cell_of, boxes, 1000)
    assert [(p.name, p.x, p.y) for p in out.placements] == [("XM1", 1000, 2000), ("XM2_XM3", 5, 7)]


@pytest.mark.parametrize("orient", ["R0", "MX", "MY", "R180", "R90", "R270", "MXR90", "MYR90"])
def test_native_to_aicl_to_native_keeps_every_position(tmp_path: Path, orient: str) -> None:
    lib, cell_of, boxes = _lib_args(tmp_path)
    prob = lib.load_problem()
    swap = orient in ("R90", "R270", "MXR90", "MYR90")
    native = Placement(
        placements=[
            PlacedInstance(name="XM1", x=1000, y=2000, orient=orient),
            PlacedInstance(name="XM2", x=9000, y=500, orient=orient),
        ],
        source=PlacementSource(
            backend="native", dbu_per_um=1000, devices={"XM1": "XM1", "XM2": "XM2"},
            sizes={n: ((h, w) if swap else (w, h)) for n, (w, h) in SIZES.items()},
        ),
    )  # fmt: skip
    pos = [GroupPosition(p.name, [p.name], p.x, p.y, p.orient) for p in native.placements]
    rows = AiclBackend._library_rows(lib, native, pos, {}, [])
    # AICL places the abstracts there and exports the same shape-box positions back
    exp = _aicl_export({n: (x, y, o) for n, x, y, o in rows})
    back = shape_box_to_origin_box(prob, exp, cell_of, boxes, 1000)
    assert [(p.name, p.x, p.y, p.orient) for p in back.placements] == [
        (p.name, p.x, p.y, p.orient) for p in native.placements
    ]


def test_library_origin_export_rewrites_the_exported_file(tmp_path: Path) -> None:
    lib, _, _ = _lib_args(tmp_path)
    f = tmp_path / "placement.json"
    exp = _aicl_export({"XM1": (1150, 2150, "R0"), "XM2": (6310, 2310, "MX")})
    f.write_text(exp.model_dump_json())
    art = Artifact(kind=ArtifactKind.PLACEMENT, path=str(f))
    msgs = AiclBackend._library_origin_export(lib, LayoutRefResult(artifacts=[art]))
    assert msgs and "origin" in msgs[0]
    got = Placement.model_validate_json(f.read_text())
    assert [(p.name, p.x, p.y) for p in got.placements] == [
        ("XM1", 1000, 2000),
        ("XM2", 6000, 2000),
    ]


# ------------------------------------------------- native consumption: unchanged paths


def _two_boxes() -> tuple[PlacementProblem, dict[str, Rect]]:
    prob = PlacementProblem(
        name="t", tech=Tech(name="t", dbu_per_um=1000, layers=[], vias=[]),
        blocks={"b": Block(name="b", width=3260, height=3380)},
        instances=[InstanceDef(name="XM1", block="b"), InstanceDef(name="XM2", block="b")],
    )  # fmt: skip
    return prob, {n: Rect(x1=150, y1=150, x2=3110, y2=3230) for n in ("XM1", "XM2")}


def _foreign(shapes_checked: bool) -> Placement:
    # the shapes are 295 apart (disjoint) while the margin boxes overlap by 5
    return Placement(
        placements=[
            PlacedInstance(name="XM1", x=0, y=0, orient="R0"),
            PlacedInstance(name="XM2", x=3255, y=0, orient="R0"),
        ],
        source=PlacementSource(backend="aicl-copilot-studio", dbu_per_um=1000, shapes_checked=shapes_checked),  # noqa: E501
    )


def test_shape_checked_placement_is_judged_on_shapes() -> None:
    prob, shapes = _two_boxes()
    a = apply_to_problem(prob, _foreign(True), shape_boxes=shapes)
    assert a.shape_checked and a.overlaps == []
    assert [(p.x, p.y) for p in a.placement.placements] == [(0, 0), (3255, 0)]


def test_other_producers_keep_the_margin_box_overlap_check() -> None:
    prob, shapes = _two_boxes()
    for foreign, boxes in ((_foreign(False), shapes), (_foreign(True), None)):
        a = apply_to_problem(prob, foreign, shape_boxes=boxes)
        assert not a.shape_checked and a.overlaps == [("XM1", "XM2")]


# ---------------------------------------------------------------- a multi-device library (ALIGN)


def make_multi_lib(d: Path) -> str:
    """One primitive cell holding XM1 and XM2 (an ALIGN-style library: instance X_XM1_XM2)."""
    from aicdo.ir.devicelib import LibraryMember

    d.mkdir(parents=True, exist_ok=True)
    write_gds(d / "devices.gds", {"dp_c": (0, 0, 4160, 9360)})
    tech = Tech(name="t", dbu_per_um=1000, manufacturing_grid=5, layers=[], vias=[])
    prob = PlacementProblem(
        name="ota", tech=tech, blocks={"dp_c": Block(name="dp_c", width=4160, height=9360)},
        instances=[InstanceDef(name="X_XM1_XM2", block="dp_c")],
    )  # fmt: skip
    (d / "problem.json").write_text(prob.model_dump_json())
    lib = DeviceLibrary(
        producer="align", pdk="ihp-sg13g2", cell="ota", ports=["a", "b", "c"],
        devices=[
            LibraryDevice(
                block="dp_c", cell="dp_c", pins=["DA", "DB", "GA", "GB", "S"],
                members=[
                    LibraryMember(name="M1", model="sg13_lv_nmos", nodes=["DA", "GA", "S", "S"]),
                    LibraryMember(name="M2", model="sg13_lv_nmos", nodes=["DB", "GB", "S", "S"]),
                ],
                instances={"X_XM1_XM2": {"DA": "a", "DB": "b", "GA": "a", "GB": "b", "S": "c"}},
            )
        ],
    )  # fmt: skip
    return str(lib.save(d))


@respx.mock
async def test_library_route_of_an_align_style_placement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(AiclBackend, "_create", fake_create(seen))
    ed = Editor("cell kind x y w h orient\nX_XM1_XM2 Cell 0 0 4.16 9.36 R0\n")
    plc = Placement(
        placements=[PlacedInstance(name="X_XM1_XM2", x=3120, y=9360, orient="MY")],
        source=PlacementSource(
            backend="align", dbu_per_um=1000,
            devices={"XM1": "X_XM1_XM2", "XM2": "X_XM1_XM2"}, sizes={"X_XM1_XM2": (4160, 9360)},
        ),
    )  # fmt: skip
    req = route_request(tmp_path, make_multi_lib(tmp_path / "lib"), plc)
    res = await AiclBackend().handle("layout.route", req, ctx(tmp_path))
    assert res.ok, res.messages
    assert res.messages[0] == (
        "routes the align placement on the align device cells (abstracts from the device "
        "library) in AICL canvas aicdo_ota_ho"
    )
    assert not any(m.lower().startswith("warning") for m in res.messages)
    # the primitive is one cell at ALIGN's exact position and orientation
    rows = {r["name"]: r for r in json.loads(ed.files["aicdo_placement.json"])["instances"]}
    row = rows["X_XM1_XM2"]
    assert (row["x"], row["y"], row["orient"]) == (3120, 9360, "MY")
    # the multi-device subcircuit is what the abstract binds to
    sub = (tmp_path / "run" / "device_abstracts.sp").read_text()
    assert ".subckt dp_c DA DB GA GB S" in sub and "M2 DB GB S S sg13_lv_nmos" in sub
    assert [b.taps for b in seen["create"].abstracts] == [None]


def test_origin_box_conversion_matches_x_prefixed_entries_to_m_card_instances(
    tmp_path: Path,
) -> None:
    """A MOS-card netlist (`M1`) gives library instances without the X the worker's cells carry
    (`XM1`). The conversion must still run, or the placement keeps the shape-box sizes and
    `library_fits` refuses it (the route then rebuilds the cells from the netlist)."""
    d = tmp_path / "lib"
    make_lib(d)
    for f in ("problem.json", "device_lib.json"):
        (d / f).write_text((d / f).read_text().replace('"XM1"', '"M1"').replace('"XM2"', '"M2"'))
    lib = DeviceLibrary.load(d / "device_lib.json")
    cell_of = {"m1": "nmos_c", "m2": "pmos_c"}
    boxes = gdsbbox.cell_bboxes(lib.gds_path)
    exp = _aicl_export({"XM1": (1150, 2150, "R0"), "XM2": (6310, 2310, "MX")})
    assert library_fits(lib.load_problem(), exp) is not None  # shape sizes, not the cell's
    out = shape_box_to_origin_box(lib.load_problem(), exp, cell_of, boxes, 1000)
    assert {p.name: (p.x, p.y, p.orient) for p in out.placements} == {
        "XM1": (1000, 2000, "R0"), "XM2": (6000, 2000, "MX"),
    }  # fmt: skip
    assert out.source is not None and out.source.sizes == SIZES
    assert library_fits(lib.load_problem(), out) is None


def test_library_metrics_give_hpwl_and_bbox_of_an_exported_placement(tmp_path: Path) -> None:
    """The placement of a device library made by an abstract-cell placer reports the same
    metrics as a native-hosted plugin (`hpwl_um`, `bbox_area_um2`), whatever the entries' X."""
    from aicdo.backends.aicl import shared
    from aicdo.ir.physical import Net, PinRef

    lib = DeviceLibrary.load(make_lib(tmp_path / "lib"))
    problem = lib.load_problem()
    problem.nets = [
        Net(name="a", pins=[PinRef(instance="XM1", pin="D"), PinRef(instance="XM2", pin="D")])
    ]
    (tmp_path / "lib" / "problem.json").write_text(problem.model_dump_json())
    f = tmp_path / "placement.json"
    plc = Placement(
        placements=[
            PlacedInstance(name="M1", x=1000, y=2000, orient="R0"),
            PlacedInstance(name="M2", x=6000, y=2000, orient="MX"),
        ],
        source=PlacementSource(backend="analace-kernel", dbu_per_um=1000, devices={}, sizes=SIZES),
    )  # fmt: skip
    f.write_text(plc.model_dump_json())
    res = LayoutRefResult(artifacts=[Artifact(kind=ArtifactKind.PLACEMENT, path=str(f))])
    assert shared.library_metrics(lib, res) == []
    # boxes 3260 x 3380 at (1000, 2000) and 4130 x 4830 at (6000, 2000); pins fall back to the
    # box centres (2630, 3690) and (8065, 4415)
    assert res.metrics["hpwl_um"] == 6.16
    assert res.metrics["bbox_area_um2"] == round(9130 * 4830 / 1e6, 4)
    assert res.metrics["unplaced"] == 0 and res.metrics["overlap_pairs"] == 0
    assert Placement.model_validate_json(f.read_text()).metrics["hpwl_um"] == 6.16
