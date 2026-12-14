"""AICL abstracts: pin labels on disconnected metal are split into NAME, NAME__1, ..."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from aicdo.backends.aicl import splitpins
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.flatten import eval_param, flatten, library
from aicdo.ir.netlist import parse_spice
from aicdo.ir.physical import RoutingLayer, Tech, ViaDef

KLAYOUT = shutil.which("klayout")
needs_klayout = pytest.mark.skipif(KLAYOUT is None, reason="klayout not installed")

_CELLS = """
import pya
ly = pya.Layout()
ly.dbu = 0.001
m1, v1, m2 = ly.layer(8, 0), ly.layer(19, 0), ly.layer(10, 0)
t1 = ly.layer(8, 25)
t2 = ly.layer(10, 25)


def box(c, li, x1, y1, x2, y2):
    c.shapes(li).insert(pya.Box(x1, y1, x2, y2))


# joined: two VDD labels on metal1 strips tied through a via and a metal2 bar
ok = ly.create_cell("joined")
box(ok, m1, 0, 0, 1000, 200)
box(ok, m1, 0, 1000, 1000, 1200)
box(ok, v1, 400, 50, 500, 150)
box(ok, v1, 400, 1050, 500, 1150)
box(ok, m2, 300, 0, 600, 1200)
ok.shapes(t1).insert(pya.Text("VDD", 100, 100))
ok.shapes(t1).insert(pya.Text("VDD", 100, 1100))
# split: the rail and two tap strips share a name, no metal joins them; a sub-cell holds a tap
sp = ly.create_cell("split")
box(sp, m1, 0, 0, 1000, 200)
box(sp, m1, 0, 1000, 1000, 1200)
sp.shapes(t1).insert(pya.Text("VDD", 100, 100))
sp.shapes(t1).insert(pya.Text("VDD", 100, 1100))
sp.shapes(t1).insert(pya.Text("A", 500, 100))
sub = ly.create_cell("tap")
box(sub, m1, 0, 0, 300, 300)
sub.shapes(t1).insert(pya.Text("VDD", 50, 50))
sp.insert(pya.CellInstArray(sub.cell_index(), pya.Trans(2000, 0)))
ly.write(OUT)
"""


def _tech() -> Tech:
    def lay(name: str, num: int) -> RoutingLayer:
        return RoutingLayer(
            name=name, gds_layer=num, direction="horizontal", pitch=1, track_pitch=1, width=1,
            spacing=1,
        )  # fmt: skip

    return Tech(
        name="t",
        layers=[lay("Metal1", 8), lay("Metal2", 10)],
        vias=[ViaDef(name="Via1", lower="Metal1", upper="Metal2", gds_layer=19)],
    )


@pytest.fixture
def gds(tmp_path: Path) -> Path:
    out = tmp_path / "cells.gds"
    script = tmp_path / "make.py"
    script.write_text(f"OUT = {str(out)!r}\n" + _CELLS)
    subprocess.run([str(KLAYOUT), "-b", "-nc", "-zz", "-r", str(script)], check=True)
    return out


@needs_klayout
async def test_split_detection_finds_only_disconnected_pieces(gds: Path, tmp_path: Path) -> None:
    got = await splitpins.find_pieces(
        gds, ["joined", "split", "nope"], _tech(), tmp_path / "w", str(KLAYOUT)
    )
    assert got["joined"] == [] and got["nope"] is None
    (pin,) = got["split"] or []
    assert pin.name == "VDD" and pin.labels == ["VDD", "VDD__1", "VDD__2"]
    assert pin.message == "split VDD into 3 pins (VDD, VDD__1, VDD__2)"


@needs_klayout
async def test_rename_writes_a_copy_and_never_touches_the_source(gds: Path, tmp_path: Path) -> None:
    before = gds.read_bytes()
    out = tmp_path / "split.gds"
    work = tmp_path / "w"
    await splitpins.find_pieces(
        gds, ["split"], _tech(), work, str(KLAYOUT), rename={"split": ["VDD"]}, out_gds=out
    )
    assert gds.read_bytes() == before and out.is_file()
    again = await splitpins.find_pieces(out, ["split"], _tech(), work, str(KLAYOUT))
    assert again["split"] == []  # every label name now sits on one piece
    text = out.read_bytes()
    assert b"VDD__1" in text and b"VDD__2" in text


_CDL = """.SUBCKT nm b d g s PARAMS: l=130n w=400n nf=1
MM0 d g s b sg13_lv_nmos l=l w='w*nf' ng=nf m=1
.ENDS
.SUBCKT pm b d g s PARAMS: l=130n w=600n nf=1
MM0 d g s b sg13_lv_pmos l=l w='w*nf' ng=nf m=1
.ENDS
.SUBCKT inv in out VDD VSS
XN VSS out in VSS / nm nf=2 w=400n
XP VDD out in VDD / pm nf=2
.ENDS
"""


def test_eval_param_expressions() -> None:
    assert eval_param("'w*nf'", {"w": 4e-7, "nf": 2.0}) == pytest.approx(8e-7)
    assert eval_param("{2*l+1u}", {"l": 1e-6}) == pytest.approx(3e-6)
    assert eval_param("unknown*2", {}) == "unknown*2"
    assert eval_param(3.0, {}) == 3.0


def test_flatten_evaluates_parameters() -> None:
    flat = flatten(library(_CDL), "inv")
    assert [d.params["w"] for d in flat.devices] == [pytest.approx(8e-7), pytest.approx(1.2e-6)]
    assert [d.params["ng"] for d in flat.devices] == [2.0, 2.0]


def test_rewrite_subckt_flattens_adds_ports_and_moves_bulks() -> None:
    new = splitpins.rewrite_subckt(_CDL, "inv", {"VDD": ["VDD__1"], "VSS": ["VSS__1", "VSS__2"]})
    assert new is not None
    sub = library(new)["inv"]
    assert sub.ports == ["in", "out", "VDD", "VSS", "VDD__1", "VSS__1", "VSS__2"]
    assert all(d.kind == "M" for d in sub.devices)  # no nested subcircuits left
    nmos, pmos = sub.devices
    assert nmos.terminals == ["out", "in", "VSS", "VSS__1"]  # bulk on the tap pin, source on VSS
    assert pmos.terminals == ["out", "in", "VDD", "VDD__1"]
    assert "nm" in library(new)  # the other subcircuits stay
    # the names are never touched when nothing is split
    assert splitpins.rewrite_subckt(_CDL, "missing", {}) is None


def test_rewrite_subckt_leaf_cell_keeps_devices() -> None:
    text = ".subckt leaf a VDD\nM1 a a VDD VDD pm w=1u l=1u\n.ends\n"
    new = splitpins.rewrite_subckt(text, "leaf", {"VDD": ["VDD__1"]})
    assert new is not None
    (d,) = library(new)["leaf"].devices
    assert d.terminals == ["a", "a", "VDD", "VDD__1"]


def test_rewrite_instances_connects_added_ports_to_the_base_net() -> None:
    top = (
        ".subckt top a b VDD VSS\n"
        "X1 a b VDD VSS inv\n"
        "X2 b a vddx\n"
        "+ vssx / inv\n"
        "X3 a b VDD VSS other\n"
        ".ends\n"
    )
    ports = ["in", "out", "VDD", "VSS"]
    extra = {"VDD": ["VDD__1"], "VSS": ["VSS__1"]}
    new, n = splitpins.rewrite_instances(top, "inv", ports, extra)
    assert n == 2
    lines = new.split("\n")
    assert lines[1] == "X1 a b VDD VSS VDD VSS inv"
    assert lines[2] == "X2 b a vddx vssx vddx vssx / inv"  # continuation merged, '/' kept last
    assert lines[3] == "X3 a b VDD VSS other"
    inst = {d.name: d for d in parse_spice(new).subckts[0].devices}
    assert inst["X1"].terminals[-2:] == ["VDD", "VSS"]


@needs_klayout
async def test_split_blocks_end_to_end_and_all_connected_cells_untouched(
    gds: Path, tmp_path: Path
) -> None:
    nl = tmp_path / "cells.cdl"
    nl.write_text(
        ".subckt split A VDD\nM1 A A VDD VDD pm w=1u l=1u\n.ends\n"
        ".subckt joined A VDD\nM1 A A VDD VDD pm w=1u l=1u\n.ends\n"
    )
    blocks = [
        AbstractBlock(cell=c, gds_path=str(gds), netlist_path=str(nl)) for c in ("split", "joined")
    ]
    out = await splitpins.split_blocks(blocks, _tech(), tmp_path / "w", str(KLAYOUT))
    assert list(out.splits) == ["split"]
    assert "abstract split: split VDD into 3 pins (VDD, VDD__1, VDD__2)" in out.messages
    new_nl = Path(out.blocks[0].netlist_path or "")
    assert new_nl != nl and nl.read_text().count("VDD__1") == 0
    assert library(new_nl.read_text())["split"].ports == ["A", "VDD", "VDD__1", "VDD__2"]
    assert "joined" in library(new_nl.read_text())
    assert library(new_nl.read_text())["joined"].ports == ["A", "VDD"]  # unchanged
    top, n = splitpins.rewrite_top("X1 a vdd split\nX2 a vdd joined\n", out)
    assert n == 1 and top.startswith("X1 a vdd vdd vdd split")


@needs_klayout
async def test_nothing_changes_when_no_label_is_split(gds: Path, tmp_path: Path) -> None:
    nl = tmp_path / "j.cdl"
    nl.write_text(".subckt joined A VDD\nM1 A A VDD VDD pm w=1u l=1u\n.ends\n")
    block = AbstractBlock(cell="joined", gds_path=str(gds), netlist_path=str(nl))
    out = await splitpins.split_blocks([block], _tech(), tmp_path / "w", str(KLAYOUT))
    assert out.blocks == [block] and not out.active and out.messages == []
