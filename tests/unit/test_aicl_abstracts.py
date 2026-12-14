"""AICL abstract cells: GDS cells made elsewhere, placed and routed as fixed blocks."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from aicdo.api import create_app
from aicdo.backends.aicl import AiclBackend, commands, parsers
from aicdo.backends.aicl.client import AbstractError, CommandReply
from aicdo.backends.base import BackendContext
from aicdo.cli import runtime
from aicdo.cli.main import app as cli_app
from aicdo.core.design import DesignError, DesignStore
from aicdo.core.engine import Engine
from aicdo.core.project import Project
from aicdo.core.stages import MissingInputs, get_stage, resolve_abstracts
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.cellspec import CellSpec
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    GenerateRequest,
    ImportGdsRequest,
    ImportGdsResult,
)
from tests.conftest import make_engine
from tests.unit.test_design_api import reg

URL = "http://aicl.test"
GDS = b"\x00\x06\x00\x02\x02\x58" + b"g" * 300
CDL = """* lib
.SUBCKT inv_a Y A VDD VSS
MN0 Y A VSS VSS nm w=1u l=1u
.ENDS
.SUBCKT nand_a Y A B VDD VSS
MN0 Y A VSS VSS nm w=1u l=1u
.ENDS
"""
TOP = ".subckt top a b y vdd vss\nX1 n a vdd vss inv_a\nX2 y n b vdd vss nand_a\n.ends\n"
SCAN = [
    "cell      subckt  design exists",
    "inv_a     yes",
    "nand_a    yes",
    "other",
]
DESIGNS_HEAD = "design          kind      terminals          cells"


def reply(lines: list[tuple[str, str]], ok: bool = True, files: Any = None) -> dict[str, Any]:
    return {
        "ok": ok,
        "lines": [{"kind": k, "text": t} for k, t in lines],
        "files": files or [],
        "session": "a" * 32,
        "output": "",
    }


class FakeEditor:
    """Answers the abstract commands; keeps the account's designs between statements."""

    def __init__(self, pins: dict[str, list[str]] | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.designs: dict[str, tuple[str, list[str]]] = {}
        self.pins = pins or {
            "inv_a": ["Y", "A", "VSS", "VDD"],
            "nand_a": ["Y", "VDD", "A", "VSS", "B"],
            "other": ["Q"],
        }
        self.fail_build = False
        self.suffix = ""
        self.build_error = ""

    @property
    def commands(self) -> list[str]:
        return [b["command"] for b in self.sent]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.sent.append(body)
        cmd: str = body["command"]
        words = cmd.split()
        if cmd.startswith("abstract scan"):
            rows = [
                (
                    "plain",
                    t
                    if t.startswith("cell")
                    else t.replace(t.split()[0], t.split()[0] + self.suffix, 1),
                )
                for t in SCAN
            ]
            return httpx.Response(200, json=reply(rows))
        if cmd == "ls designs":
            table = [DESIGNS_HEAD] + [
                f"{n:<16}{k:<10}{', '.join(t):<19}3" for n, (k, t) in self.designs.items()
            ]
            return httpx.Response(200, json=reply([("plain", r) for r in table]))
        if cmd.startswith("abstract import"):
            cells = [w.split("=")[0] for w in words[2:] if not w.startswith("--")]
            cells = cells[: next(i for i, w in enumerate(words[2:]) if w.startswith("--"))]
            for c in cells:
                self.designs[c] = ("abstract", self.pins[c.removesuffix(self.suffix)])
            return httpx.Response(200, json=reply([("ok", f"imported {', '.join(cells)}")]))
        if cmd.startswith("design delete"):
            self.designs.pop(words[2].strip("'"), None)
            return httpx.Response(200, json=reply([("ok", "deleted")]))
        if cmd.startswith("build") and self.build_error:
            return httpx.Response(200, json=reply([("error", self.build_error)], ok=False))
        if cmd.startswith("build") and self.fail_build:
            text = "TerminalError: nets name terminals their cells do not have: y: X1.IN"
            return httpx.Response(200, json=reply([("error", text)], ok=False))
        if cmd.startswith("export gds"):
            f = [{"name": "top.gds", "data": base64.b64encode(GDS).decode()}]
            return httpx.Response(200, json=reply([("ok", "top.gds")], files=f))
        if cmd == "drc" or cmd.startswith("drc "):
            return httpx.Response(200, json=reply([("ok", "DRC clean (klayout, 1 s)")]))
        if cmd.startswith("verify lvs"):
            return httpx.Response(200, json=reply([("ok", "LVS match (klayout, 1 s)")]))
        if cmd == "lvs" or cmd.startswith("lvs "):
            return httpx.Response(200, json=reply([("ok", "LVS match (klayout, 1 s)")]))
        return httpx.Response(200, json=reply([("ok", "ok")]))


@pytest.fixture
def ctx(tmp_path: Path) -> BackendContext:
    return BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        pdk="ihp-sg13g2",
        settings={"url": URL, "token": "aicl_abc_secret", "abstract_name": "{cell}"},
    )


@pytest.fixture
def files(tmp_path: Path) -> dict[str, Path]:
    gds = tmp_path / "cells.gds"
    gds.write_bytes(GDS)
    cdl = tmp_path / "cells.cdl"
    cdl.write_text(CDL)
    top = tmp_path / "top.spice"
    top.write_text(TOP)
    return {"gds": gds, "cdl": cdl, "top": top}


def blocks(files: dict[str, Path], **kw: Any) -> list[AbstractBlock]:
    return [
        AbstractBlock(cell=c, gds_path=str(files["gds"]), netlist_path=str(files["cdl"]), **kw)
        for c in ("inv_a", "nand_a")
    ]


def gen_req(files: dict[str, Path], abstracts: list[AbstractBlock], **opts: Any) -> GenerateRequest:
    return GenerateRequest(
        spec=CellSpec(name="top", pdk="ihp-sg13g2", netlist_path=str(files["top"])),
        abstracts=abstracts,
        options={"on": "runner", "drc": True, "lvs": True, **opts},
    )


# ------------------------------------------------------------------ parsers and commands


def _rep(*rows: str) -> CommandReply:
    return CommandReply.from_json("x", reply([("plain", r) for r in rows]))


def test_parse_abstract_scan_columns() -> None:
    rows = parsers.parse_abstract_scan(
        _rep(
            "cell                  subckt  design exists",
            "sg13g2_inv_1          yes     yes",
            "sg13g2_inv_16         yes",
            "sg13g2_a21o_1",
        )
    )
    assert [(r.cell, r.has_subckt, r.design_exists) for r in rows] == [
        ("sg13g2_inv_1", True, True),
        ("sg13g2_inv_16", True, False),
        ("sg13g2_a21o_1", False, False),
    ]
    assert parsers.parse_abstract_scan(_rep("nothing here")) == []


def test_parse_designs() -> None:
    d = parsers.parse_designs(
        _rep(
            DESIGNS_HEAD,
            "orch_inv        abstract  Y, A, VSS, VDD",
            "ota5            circuit   A, B               4",
        )
    )
    assert d["orch_inv"].kind == "abstract" and d["orch_inv"].terminals == ["Y", "A", "VSS", "VDD"]
    assert d["ota5"].kind == "circuit"


def test_command_text(files: dict[str, Path]) -> None:
    (g,) = commands.group_abstracts(
        [
            AbstractBlock(cell="a", gds_path=str(files["gds"]), netlist_path=str(files["cdl"])),
            AbstractBlock(
                cell="b",
                subckt="bsub",
                gds_path=str(files["gds"]),
                netlist_path=str(files["cdl"]),
                ports={"IN": "A"},
            ),
        ]
    )
    assert g.scan("ihpSG13G2") == (
        "abstract scan --gds cells.gds --netlist cells.cdl --process ihpSG13G2"
    )
    assert g.import_(g.blocks, "ihpSG13G2") == (
        "abstract import a=a b=bsub --gds cells.gds --netlist cells.cdl --process ihpSG13G2"
    )
    assert commands.bind_command(g.blocks[1]) == "abstract bind b bsub IN=A"
    assert g.files["cells.gds"] == {
        "encoding": "base64",
        "data": base64.b64encode(GDS).decode(),
    }
    assert g.files["cells.cdl"] == CDL  # a netlist goes as text
    assert commands.abstract_flag(["a", "b"]) == " --abstract a,b"
    assert commands.abstract_flag([]) == ""


def test_group_abstracts_errors(files: dict[str, Path], tmp_path: Path) -> None:
    with pytest.raises(AbstractError, match="not found"):
        commands.group_abstracts([AbstractBlock(cell="a", gds_path=str(tmp_path / "no.gds"))])
    with pytest.raises(AbstractError, match="declared twice"):
        commands.group_abstracts(
            [
                AbstractBlock(cell="a", gds_path=str(files["gds"])),
                AbstractBlock(cell="a", gds_path=str(files["gds"]), subckt="x"),
            ]
        )
    with pytest.raises(AbstractError, match="not resolved"):
        commands.group_abstracts([AbstractBlock(cell="a", from_design="other")])
    with pytest.raises(ValueError, match="exactly one"):
        AbstractBlock(cell="a")


def test_on_option_reaches_drc_and_generate() -> None:
    assert commands.drc_steps(DrcRequest(layout_path="current", options={"on": "server"})) == [
        "drc --on server"
    ]


# ------------------------------------------------------------------ generate


@respx.mock
async def test_generate_with_abstracts_scans_imports_builds_and_checks(
    ctx: BackendContext, files: dict[str, Path]
) -> None:
    ed = FakeEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", gen_req(files, blocks(files)), ctx)
    assert res.ok, res.messages
    assert ed.commands == [
        "abstract scan --gds cells.gds --netlist cells.cdl --process ihpSG13G2",
        "ls designs",
        "abstract import inv_a=inv_a nand_a=nand_a --gds cells.gds --netlist cells.cdl"
        " --process ihpSG13G2",
        "ls designs",
        "build aicdo_top.spice --process ihpSG13G2 --into new --name aicdo_top"
        " --abstract inv_a,nand_a",
        "legalize",
        "route",
        "drc --on runner",
        "lvs --on runner",
        "export gds",
        "close aicdo_top",
    ]
    scan = ed.sent[0]["files"]
    assert scan["cells.gds"]["encoding"] == "base64" and scan["cells.cdl"] == CDL
    assert "files" not in ed.sent[1]  # ls designs carries nothing
    assert "aicdo_top.spice" in ed.sent[4]["files"]
    assert "DRC clean" in res.messages and "LVS match" in res.messages
    assert any("imported abstract cell(s) inv_a, nand_a" in m for m in res.messages)


@respx.mock
async def test_generate_reuses_existing_and_replaces_on_request(
    ctx: BackendContext, files: dict[str, Path]
) -> None:
    ed = FakeEditor()
    ed.designs = {
        "inv_a": ("abstract", ed.pins["inv_a"]),
        "nand_a": ("abstract", ed.pins["nand_a"]),
    }
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", gen_req(files, blocks(files)), ctx)
    assert res.ok and not any(c.startswith("abstract import") for c in ed.commands)
    assert any("reusing the existing abstract design" in m for m in res.messages)

    ed.sent.clear()
    res = await AiclBackend().handle(
        "generator.generate", gen_req(files, blocks(files, replace=True)), ctx
    )
    assert res.ok, res.messages
    assert ed.commands[2:5] == [
        "design delete inv_a",
        "design delete nand_a",
        "abstract import inv_a=inv_a nand_a=nand_a --gds cells.gds --netlist cells.cdl"
        " --process ihpSG13G2",
    ]


@respx.mock
async def test_generate_refuses_a_design_that_is_not_an_abstract(
    ctx: BackendContext, files: dict[str, Path]
) -> None:
    ed = FakeEditor()
    ed.designs = {"inv_a": ("circuit", ["A"])}
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", gen_req(files, blocks(files)), ctx)
    assert not res.ok and "a circuit design named 'inv_a' exists" in res.messages[0]
    assert not any(c.startswith("build") for c in ed.commands)


@respx.mock
async def test_unknown_cell_and_missing_subckt_are_errors(
    ctx: BackendContext, files: dict[str, Path]
) -> None:
    respx.post(f"{URL}/api/cmd").mock(side_effect=FakeEditor())
    bad = [AbstractBlock(cell="nope", gds_path=str(files["gds"]), netlist_path=str(files["cdl"]))]
    res = await AiclBackend().handle("generator.generate", gen_req(files, bad), ctx)
    assert not res.ok and "'nope': not a top cell of cells.gds" in res.messages[0]
    assert "inv_a" in res.messages[0]  # the cells that are there

    sub = [
        AbstractBlock(
            cell="inv_a", subckt="zzz", gds_path=str(files["gds"]), netlist_path=str(files["cdl"])
        )
    ]
    res = await AiclBackend().handle("generator.generate", gen_req(files, sub), ctx)
    assert not res.ok and "no .subckt 'zzz'" in res.messages[0] and "inv_a" in res.messages[0]


@respx.mock
async def test_pin_mismatch_is_reported_and_fixed_by_ports(
    ctx: BackendContext, files: dict[str, Path], tmp_path: Path
) -> None:
    cdl = tmp_path / "my.cdl"
    cdl.write_text(".SUBCKT myinv IN OUT VDD VSS\nMN0 OUT IN VSS VSS nm\n.ENDS\n")
    ed = FakeEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    block = AbstractBlock(
        cell="inv_a", subckt="myinv", gds_path=str(files["gds"]), netlist_path=str(cdl)
    )
    res = await AiclBackend().handle("generator.generate", gen_req(files, [block]), ctx)
    assert not res.ok
    msg = res.messages[0]
    assert "IN -> IN, OUT -> OUT" in msg and "GDS pins are Y, A, VSS, VDD" in msg
    assert "Map them with `ports`" in msg
    assert "abstract import inv_a=myinv" in " ".join(ed.commands)
    assert not any(c.startswith("build") for c in ed.commands)

    ed.sent.clear()
    ed.designs.clear()
    mapped = block.model_copy(update={"ports": {"IN": "A", "OUT": "Y"}})
    res = await AiclBackend().handle("generator.generate", gen_req(files, [mapped]), ctx)
    assert res.ok, res.messages
    assert "abstract bind inv_a myinv IN=A OUT=Y" in ed.commands
    assert ed.commands.index("abstract bind inv_a myinv IN=A OUT=Y") < next(
        i for i, c in enumerate(ed.commands) if c.startswith("build")
    )


@respx.mock
async def test_extra_gds_pins_warn(ctx: BackendContext, files: dict[str, Path]) -> None:
    ed = FakeEditor(
        pins={"inv_a": ["Y", "A", "VSS", "VDD", "TIE"], "nand_a": ["Y", "A", "B", "VDD", "VSS"]}
    )
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", gen_req(files, blocks(files)), ctx)
    assert res.ok
    assert "warning: abstract inv_a: GDS pin(s) TIE have no subcircuit port" in res.messages


@respx.mock
async def test_unbound_build_error_gets_a_hint(ctx: BackendContext, files: dict[str, Path]) -> None:
    ed = FakeEditor()
    ed.fail_build = True
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", gen_req(files, blocks(files)), ctx)
    assert not res.ok and "abstract cells did not bind" in res.messages[-1]


@respx.mock
async def test_no_netlist_warns(ctx: BackendContext, files: dict[str, Path]) -> None:
    respx.post(f"{URL}/api/cmd").mock(side_effect=FakeEditor())
    b = [AbstractBlock(cell="inv_a", gds_path=str(files["gds"]))]
    res = await AiclBackend().handle("generator.generate", gen_req(files, b), ctx)
    assert res.ok
    assert any("no netlist given" in m for m in res.messages)


# ------------------------------------------------------------------ create and import


@respx.mock
async def test_create_from_netlist_with_abstracts(
    ctx: BackendContext, files: dict[str, Path]
) -> None:
    ed = FakeEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    req = CreateFromNetlistRequest(
        netlist_path=str(files["top"]), name="top", abstracts=blocks(files)
    )
    res = await AiclBackend().handle("layout.create_from_netlist", req, ctx)
    assert res.ok, res.messages
    assert [c for c in ed.commands if c.startswith("build ")][-1] == (
        "build aicdo_top.spice --process ihpSG13G2 --no-place --into new --name aicdo_top"
        " --abstract inv_a,nand_a"
    )
    assert any("imported abstract cell(s)" in m for m in res.messages)


@respx.mock
async def test_import_gds_scans_when_no_cells_named(
    ctx: BackendContext, files: dict[str, Path]
) -> None:
    ed = FakeEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    req = ImportGdsRequest(gds_path=str(files["gds"]), netlist_path=str(files["cdl"]))
    res = await AiclBackend().handle("layout.import_gds", req, ctx)
    assert isinstance(res, ImportGdsResult) and res.ok, res.messages
    assert res.cells == ["inv_a", "nand_a", "other"]
    assert res.messages[0] == "3 top cell(s) in cells.gds"
    assert "warning: no matching .subckt for 1 cell(s): other" in res.messages
    assert ed.commands == ["abstract scan --gds cells.gds --netlist cells.cdl --process ihpSG13G2"]


@respx.mock
async def test_import_gds_with_top_cell_and_abstracts(
    ctx: BackendContext, files: dict[str, Path]
) -> None:
    ed = FakeEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    one = ImportGdsRequest(
        gds_path=str(files["gds"]), netlist_path=str(files["cdl"]), top_cell="inv_a"
    )
    res = await AiclBackend().handle("layout.import_gds", one, ctx)
    assert isinstance(res, ImportGdsResult) and res.ok, res.messages
    assert res.cells == ["inv_a"] and res.top_cell == "inv_a"
    assert "abstract import inv_a=inv_a --gds cells.gds" in " ".join(ed.commands)

    # a block without its own netlist takes the request's
    ed.sent.clear()
    ed.designs.clear()
    many = ImportGdsRequest(
        gds_path=str(files["gds"]),
        netlist_path=str(files["cdl"]),
        abstracts=[AbstractBlock(cell=c, gds_path=str(files["gds"])) for c in ("inv_a", "nand_a")],
    )
    res = await AiclBackend().handle("layout.import_gds", many, ctx)
    assert isinstance(res, ImportGdsResult) and res.ok, res.messages
    assert res.cells == ["inv_a", "nand_a"]
    assert (
        "abstract import inv_a=inv_a nand_a=nand_a --gds cells.gds --netlist cells.cdl"
        in " ".join(ed.commands)
    )


@respx.mock
async def test_import_gds_json_record_still_works(ctx: BackendContext) -> None:
    ed = FakeEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle(
        "layout.import_gds", ImportGdsRequest(gds_path="exports/x.cell.json"), ctx
    )
    assert res.ok and ed.commands == ["import exports/x.cell.json"]


# ------------------------------------------------------------------ designs, stages, API, CLI


def test_resolve_abstracts_from_design(tmp_path: Path) -> None:
    store = DesignStore(tmp_path / "d")
    blk = store.create("blk", top="blk_sub", netlist_text=".subckt blk_sub a b\nR1 a b 1\n.ends\n")
    gds = tmp_path / "blk.gds"
    gds.write_bytes(GDS)
    blk.layout = LayoutRef(kind="gds", path=str(gds), cell="blk")
    store.save(blk)
    top = store.create("top", top="top", netlist_text=".subckt top a b\nXB a b blk_sub\n.ends\n")
    store.set_abstracts(top, [AbstractBlock(cell="blk", from_design="blk")])
    (r,) = resolve_abstracts(store, top)
    assert r.from_design is None and r.gds_path == str(gds) and r.replace is True
    assert r.subckt == "blk_sub" and r.netlist_path == str(store.netlist_path(blk))

    # a session canvas has no GDS yet
    blk.layout = LayoutRef(kind="session", backend="aicl-copilot-studio", canvas="c")
    store.save(blk)
    with pytest.raises(MissingInputs, match="no GDS layout"):
        resolve_abstracts(store, top)
    store.delete("blk")
    with pytest.raises(MissingInputs, match="unknown design"):
        resolve_abstracts(store, top)


def test_abstract_bound_to_a_subckt_the_netlist_lacks_is_an_error(tmp_path: Path) -> None:
    """The block's cell and the source's top are not `inv`, the subcircuit the ring instances:
    without `subckt` the abstract would silently be built from devices; it is an error that lists
    the netlist's subcircuits, and naming `inv` fixes it."""
    store = DesignStore(tmp_path / "d")
    src = store.create(
        "inverter", top="aicdo_inv", netlist_text=".subckt aicdo_inv in out VDD VSS\n.ends\n"
    )
    gds = tmp_path / "inv.gds"
    gds.write_bytes(GDS)
    src.layout = LayoutRef(kind="gds", path=str(gds), cell="aicdo_inv")
    store.save(src)
    ring = store.create(
        "ring",
        top="ring",
        netlist_text=".subckt inv in out VDD VSS\n.ends\n.subckt ring a b VDD VSS\n"
        "XI1 a b VDD VSS inv\n.ends\n",
    )
    store.set_abstracts(ring, [AbstractBlock(cell="inverter", from_design="inverter")])
    with pytest.raises(MissingInputs, match=r"bound to subcircuit 'inverter'.*Subcircuits.*inv"):
        resolve_abstracts(store, ring)
    store.set_abstracts(
        ring, [AbstractBlock(cell="inverter", from_design="inverter", subckt="inv")]
    )
    (r,) = resolve_abstracts(store, ring)
    assert r.subckt_name == "inv" and r.gds_path == str(gds)
    store.set_abstracts(ring, [AbstractBlock(cell="x", gds_path=str(gds), subckt="nope")])
    with pytest.raises(MissingInputs, match="does not instantiate"):
        resolve_abstracts(store, ring)


def test_resolve_abstracts_names_from_design(tmp_path: Path) -> None:
    """A source design (a BAG cell, say) whose GDS cell and top subcircuit carry the design's own
    name, used for a subcircuit `inv` of the top: the abstract binds to `inv`, the GDS cell is the
    source's, and the netlist handed on defines `inv`."""
    store = DesignStore(tmp_path / "d")
    src = store.create(
        "invb", top="invb", netlist_text=".subckt invb in out VDD VSS\nR1 in out 1\n.ends invb\n"
    )
    gds = tmp_path / "invb.gds"
    gds.write_bytes(GDS)
    src.layout = LayoutRef(kind="gds", path=str(gds), cell="invb")
    store.save(src)
    top = store.create(
        "ring",
        top="ring",
        netlist_text=".subckt inv in out VDD VSS\n.ends\n.subckt ring a b VDD VSS\n"
        "XI1 a b VDD VSS inv\n.ends\n",
    )
    store.set_abstracts(top, [AbstractBlock(cell="inv", from_design="invb")])
    (r,) = resolve_abstracts(store, top)
    assert r.cell == "invb" and r.subckt == "inv" and r.subckt_name == "inv"
    assert r.netlist_path is not None and r.netlist_path != str(store.netlist_path(src))
    text = Path(r.netlist_path).read_text()
    assert ".subckt inv in out VDD VSS" in text and ".ends inv" in text and "invb" not in text
    assert "invb" in (store.netlist_path(src) or Path()).read_text()  # the source is untouched

    # the top instances the source's own subcircuit name: bind to that, the netlist is as it is
    top2 = store.create("top2", netlist_text=".subckt t a b VDD VSS\nXI1 a b VDD VSS invb\n.ends\n")
    store.set_abstracts(top2, [AbstractBlock(cell="inv", from_design="invb")])
    (r2,) = resolve_abstracts(store, top2)
    assert r2.cell == "invb" and r2.subckt is None and r2.subckt_name == "invb"
    assert r2.netlist_path == str(store.netlist_path(src))


def test_set_abstracts_validates(tmp_path: Path) -> None:
    store = DesignStore(tmp_path / "d")
    d = store.create("top")
    with pytest.raises(DesignError, match="contain itself"):
        store.set_abstracts(d, [AbstractBlock(cell="a", from_design="top")])
    with pytest.raises(KeyError, match="unknown design"):
        store.set_abstracts(d, [AbstractBlock(cell="a", from_design="ghost")])
    with pytest.raises(DesignError, match="twice"):
        store.set_abstracts(
            d, [AbstractBlock(cell="a", gds_path="x"), AbstractBlock(cell="a", gds_path="y")]
        )


def test_build_request_adds_abstracts_for_the_cell_and_generation_stages(tmp_path: Path) -> None:
    from aicdo.core.stages import build_request

    store = DesignStore(tmp_path / "d")
    d = store.create("top", pdk="ihp-sg13g2", netlist_text=TOP)
    store.set_abstracts(d, [AbstractBlock(cell="inv_a", gds_path="/x/c.gds", subckt=None)])
    for stage, action in (("cell", "from_netlist"), ("generation", "generate")):
        req = build_request(store, d, get_stage(stage).action(action), {}, None)
        assert (
            req["abstracts"][0]["cell"] == "inv_a" and req["abstracts"][0]["gds_path"] == "/x/c.gds"
        )
    req = build_request(store, d, get_stage("placing").action("place"), {}, None)
    assert "abstracts" not in req  # ops without the field are left alone


def test_api_put_abstracts_and_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    eng = make_engine(tmp_path / "p", reg())
    gds = tmp_path / "c.gds"
    gds.write_bytes(GDS)
    with TestClient(create_app(eng)) as c:
        c.post("/api/v1/designs", json={"name": "top", "netlist": TOP})
        body = [{"cell": "inv_a", "gds_path": str(gds), "ports": {"IN": "A"}}]
        r = c.put("/api/v1/designs/top/abstracts", json=body)
        assert r.status_code == 200 and r.json()["abstracts"][0]["ports"] == {"IN": "A"}
        assert c.get("/api/v1/designs/top").json()["abstracts"][0]["cell"] == "inv_a"
        r = c.put("/api/v1/designs/top/abstracts", json=[{"cell": "x", "from_design": "ghost"}])
        assert r.status_code == 404
        r = c.put("/api/v1/designs/top/abstracts", json=[{"cell": "x", "from_design": "top"}])
        assert r.status_code == 422
        assert c.put("/api/v1/designs/top/abstracts", json=[{"cell": "x"}]).status_code == 422
        assert c.put("/api/v1/designs/nope/abstracts", json=[]).status_code == 404

    root = tmp_path / "proj"
    root.mkdir()
    (root / "aicdo.toml").write_text('pdk = "ihp-sg13g2"\n')
    monkeypatch.setattr(runtime, "make_engine", lambda r: Engine(Project.load(r), reg()))
    monkeypatch.delenv("AICDO_SERVER", raising=False)
    runner = CliRunner()
    base = ["--project", str(root)]
    assert runner.invoke(cli_app, [*base, "design", "new", "top"]).exit_code == 0
    r = runner.invoke(
        cli_app,
        [*base, "design", "abstract", "top", "-c", "inv_a", "--gds", str(gds), "-p", "IN=A"],
    )
    assert r.exit_code == 0, r.output
    assert "inv_a" in r.output
    r = runner.invoke(cli_app, [*base, "design", "abstract", "top", "--from-design", "top"])
    assert r.exit_code == 1, r.output
    r = runner.invoke(cli_app, [*base, "design", "abstract", "top", "--json"])
    assert json.loads(r.output)[0]["ports"] == {"IN": "A"}
    r = runner.invoke(
        cli_app, [*base, "design", "abstract", "top", "-c", "x", "--gds", str(gds), "-p", "bad"]
    )
    assert r.exit_code != 0
    r = runner.invoke(cli_app, [*base, "design", "abstract", "top", "--clear"])
    assert r.exit_code == 0 and "no abstracts" in r.output


# ------------------------------------------------------------------ per-process names, flat LVS


def _gds_records(*recs: tuple[int, bytes]) -> bytes:
    import struct

    return b"".join(struct.pack(">HH", 4 + len(body), t) + body for t, body in recs)


def test_rename_cells_in_a_gds_stream() -> None:
    from aicdo.backends.aicl.gdsrename import rename_cells

    src = _gds_records((0x0606, b"ota\x00"), (0x1206, b"ota\x00"), (0x0606, b"top\x00"))
    out = rename_cells(src, {"ota": "ota__sky130A"})
    assert out == _gds_records(
        (0x0606, b"ota__sky130A"), (0x1206, b"ota__sky130A"), (0x0606, b"top\x00")
    )
    assert rename_cells(src, {}) == src


def test_flatten_expands_subckts_and_keeps_device_letters() -> None:
    from aicdo.ir.flatten import flatten, library, top_subckt
    from aicdo.ir.netlist import write_spice

    text = (
        ".subckt leaf a b vss\nM1 a b vss vss nm w=1u l=1u\n.ends\n"
        ".subckt top x y vss\nX1 x n vss leaf\nX2 n y vss leaf\n.ends\n"
    )
    assert top_subckt(text) == "top"
    out = write_spice(flatten(library(text), "top"))
    assert "MX1.1 x X1.b" not in out
    assert "MX1.1 x n vss vss nm" in out and "MX2.1 n y vss vss nm" in out


def test_flatten_reads_cdl_calls() -> None:
    from aicdo.ir.flatten import flatten, library

    text = (
        ".SUBCKT prim B D G S PARAMS: w=1u\nMM0 D G S B nm w=w\n.ENDS\n"
        ".SUBCKT top d g s b\nXN b d g s / prim w=2u\n.ENDS\n"
    )
    (dev,) = flatten(library(text), "top").devices
    assert dev.terminals == ["d", "g", "s", "b"]


@respx.mock
async def test_default_design_names_carry_the_process(
    ctx: BackendContext, files: dict[str, Path]
) -> None:
    ctx.settings.pop("abstract_name")
    ed = FakeEditor()
    ed.suffix = "__ihpSG13G2"
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", gen_req(files, blocks(files)), ctx)
    assert res.ok, res.messages
    assert any("inv_a__ihpSG13G2=inv_a nand_a__ihpSG13G2=nand_a" in c for c in ed.commands)
    assert any("--abstract inv_a__ihpSG13G2,nand_a__ihpSG13G2" in c for c in ed.commands)


@respx.mock
async def test_other_process_refusal_is_explained(
    ctx: BackendContext, files: dict[str, Path]
) -> None:
    ed = FakeEditor()
    ed.build_error = "ota5t is an abstract cell of ihpSG13G2, not sky130A"
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", gen_req(files, blocks(files)), ctx)
    assert not res.ok and "abstract_name" in res.messages[-1]
    assert "is an abstract cell of ihpSG13G2" in res.messages[-1]


@respx.mock
async def test_flat_lvs_mode_runs_verify_on_the_export(
    ctx: BackendContext, files: dict[str, Path]
) -> None:
    ed = FakeEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle(
        "generator.generate", gen_req(files, blocks(files), lvs_mode="flat"), ctx
    )
    assert res.ok, res.messages
    assert "lvs --on runner" not in ed.commands
    assert any(c.startswith("verify lvs --gds aicdo_top.gds") for c in ed.commands)
    assert "LVS match" in res.messages and "LVS mode: flat" in res.messages
    assert "MX1.N0" in (ctx.run_dir / "flat_lvs.spice").read_text()


@respx.mock
async def test_auto_lvs_mode_falls_back_to_flat_on_a_hier_mismatch(
    ctx: BackendContext, files: dict[str, Path]
) -> None:
    ed = FakeEditor()
    inner = ed.__call__

    def hier_fails(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content)["command"].startswith("lvs "):
            return httpx.Response(200, json=reply([("ok", "LVS mismatch")]))
        return inner(request)

    respx.post(f"{URL}/api/cmd").mock(side_effect=hier_fails)
    res = await AiclBackend().handle("generator.generate", gen_req(files, blocks(files)), ctx)
    assert res.ok, res.messages
    assert "LVS match" in res.messages and "LVS mode: flat" in res.messages
    assert any("hierarchical LVS" in m for m in res.messages)


@respx.mock
async def test_abstract_without_taps_goes_flat_in_auto_mode(
    ctx: BackendContext, files: dict[str, Path]
) -> None:
    ed = FakeEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle(
        "generator.generate", gen_req(files, blocks(files, taps=False)), ctx
    )
    assert "lvs --on runner" not in ed.commands
    assert "LVS mode: flat" in res.messages


async def test_bad_lvs_mode_is_refused(ctx: BackendContext, files: dict[str, Path]) -> None:
    with pytest.raises(Exception, match="lvs_mode"):
        await AiclBackend().handle(
            "generator.generate", gen_req(files, blocks(files), lvs_mode="x"), ctx
        )


# ------------------------------------------------------------------ web UI support


@respx.mock
def test_api_scan_abstracts(tmp_path: Path, files: dict[str, Path]) -> None:
    from aicdo.backends.registry import BackendRegistry

    ed = FakeEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    respx.get(f"{URL}/api/health").mock(return_value=httpx.Response(200, json={"ok": True}))
    respx.get(f"{URL}/api/runners/status").mock(return_value=httpx.Response(404))
    r = BackendRegistry(discover=False)
    r.register(AiclBackend)
    toml = f'pdk = "ihp-sg13g2"\n[backends.aicl-copilot-studio]\nurl = "{URL}"\ntoken = "aicl_abc_secret"\n'  # noqa: E501
    eng = make_engine(tmp_path / "p", r, toml)
    with TestClient(create_app(eng)) as c:
        c.post("/api/v1/designs", json={"name": "top", "netlist": TOP})
        url = "/api/v1/designs/top/abstracts/scan"
        res = c.post(url, json={"gds_path": str(files["gds"]), "netlist_path": str(files["cdl"])})
        assert res.status_code == 200, res.text
        body = res.json()
        by = {x["cell"]: x for x in body["cells"]}
        assert set(by) == {"inv_a", "nand_a", "other"}
        assert by["inv_a"]["has_subckt"] is True
        assert by["inv_a"]["ports"] == ["Y", "A", "VDD", "VSS"]
        assert by["other"]["has_subckt"] is False and by["other"]["ports"] == []
        assert body["subckts"] == ["inv_a", "nand_a"]
        assert any(cmd.startswith("abstract scan") for cmd in ed.commands)
        assert not any(cmd.startswith("abstract import") for cmd in ed.commands)
        # without a netlist the match is unknown
        res = c.post(url, json={"gds_path": str(files["gds"])})
        assert res.json()["cells"][0]["has_subckt"] is None
        # errors are 422/404
        bad = c.post(url, json={"gds_path": str(files["gds"]), "netlist_path": "/no/such.cdl"})
        assert bad.status_code == 422
        assert c.post(url, json={"gds_path": "/no/such.gds"}).status_code == 422
        missing = c.post("/api/v1/designs/zzz/abstracts/scan", json={"gds_path": "x"})
        assert missing.status_code == 404


def test_non_aicl_backend_warns_about_abstracts(tmp_path: Path) -> None:
    import time

    from aicdo.backends.base import CapabilityInfo
    from aicdo.backends.fake import FakeBackend

    class UsesAbstracts(FakeBackend):  # declares the `abstracts` feature: no warning
        def capabilities(self) -> dict[str, CapabilityInfo]:
            return {
                op: CapabilityInfo(features={"abstracts": True}) for op in super().capabilities()
            }

    r = reg()
    r.register(UsesAbstracts, name="absfake")
    eng = make_engine(tmp_path / "p", r)
    gds = tmp_path / "c.gds"
    gds.write_bytes(GDS)
    with TestClient(create_app(eng)) as c:
        c.post("/api/v1/designs", json={"name": "top", "netlist": TOP})
        c.put("/api/v1/designs/top/abstracts", json=[{"cell": "inv_a", "gds_path": str(gds)}])
        for backend, warned in (("fake", True), ("absfake", False)):
            job = c.post("/api/v1/designs/top/stages/cell/run", json={"backend": backend}).json()
            for _ in range(200):
                j = c.get(f"/api/v1/jobs/{job['id']}").json()
                if j["state"] in ("succeeded", "failed"):
                    break
                time.sleep(0.02)
            msgs = (j["result"] or {}).get("messages", [])
            assert any("does not use" in m for m in msgs) is warned, (backend, msgs)


# ------------------------------------------------------------------ nested abstract netlists

NESTED_CDL = """* lib
.SUBCKT nmcell D G S B PARAMS: w=1u
MN0 D G S B nm w='w*2' l=1u
.ENDS
.SUBCKT inv_a Y A VDD VSS
XN Y A VSS VSS / nmcell w=4u
.ENDS
.SUBCKT nand_a Y A B VDD VSS
MN0 Y A VSS VSS nm w=1u l=1u
.ENDS
"""


def _sent_netlist(ed: FakeEditor) -> str:
    for body in ed.sent:
        for name, data in (body.get("files") or {}).items():
            if name.endswith(".cdl") and isinstance(data, str):
                return data
    raise AssertionError(
        f"no netlist was sent {[(b['command'], list(b.get('files') or {})) for b in ed.sent]}"
    )


@respx.mock
async def test_nested_unsplit_abstract_netlist_is_sent_flattened(
    ctx: BackendContext, files: dict[str, Path]
) -> None:
    """With the fallback option on (editors older than aicl 7acff64b)."""
    ctx.settings["flatten_abstract_netlists"] = True
    files["cdl"].write_text(NESTED_CDL)
    ed = FakeEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", gen_req(files, blocks(files)), ctx)
    assert res.ok, res.messages
    sent = _sent_netlist(ed)
    from aicdo.ir.flatten import library

    (dev,) = library(sent)["inv_a"].devices
    assert dev.kind == "M" and dev.params["w"] == pytest.approx(8e-6)  # 'w*2' with w=4u
    assert any(
        "abstract inv_a: flattened nested subckts (aicl workaround)" in m for m in res.messages
    )
    assert not any("nand_a: flattened" in m for m in res.messages)
    assert files["cdl"].read_text() == NESTED_CDL  # the source is never touched


@respx.mock
async def test_flat_abstract_netlist_is_sent_unchanged(
    ctx: BackendContext, files: dict[str, Path]
) -> None:
    ctx.settings["flatten_abstract_netlists"] = True
    ed = FakeEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", gen_req(files, blocks(files)), ctx)
    assert res.ok, res.messages
    assert _sent_netlist(ed) == CDL
    assert not any("flattened" in m for m in res.messages)


@respx.mock
async def test_nested_abstract_netlist_is_sent_as_is_by_default(
    ctx: BackendContext, files: dict[str, Path]
) -> None:
    """aicl 7acff64b+ copies child subckts itself: no flattening unless asked."""
    files["cdl"].write_text(NESTED_CDL)
    ed = FakeEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", gen_req(files, blocks(files)), ctx)
    assert res.ok, res.messages
    assert _sent_netlist(ed) == NESTED_CDL
    assert not any("flattened" in m for m in res.messages)


@respx.mock
async def test_import_flattens_nested_abstract_too(
    ctx: BackendContext, files: dict[str, Path]
) -> None:
    ctx.settings["flatten_abstract_netlists"] = True
    files["cdl"].write_text(NESTED_CDL)
    ed = FakeEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    req = ImportGdsRequest(gds_path=str(files["gds"]), netlist_path=str(files["cdl"]),
                           abstracts=blocks(files))  # fmt: skip
    res = await AiclBackend().handle("layout.import_gds", req, ctx)
    assert res.ok, res.messages
    assert "/ nmcell" not in _sent_netlist(ed)
    assert any("flattened nested subckts" in m for m in res.messages)
