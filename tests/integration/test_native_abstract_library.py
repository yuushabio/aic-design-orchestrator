"""Native cell step with standard-cell abstracts mixed with analog devices (IHP SG13G2): the run
has a device library whose entries for the abstracts are `kind: abstract` (the abstract's own GDS
cell, pins, box, no parameters); path-style instance names with '/' survive library, GDS cells
and placement.json; ports match the standard cells' GDS pin labels. KLayout only."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from aicdo.backends.aicl.shared import library_blocks
from aicdo.backends.base import BackendContext
from aicdo.backends.native import NativeBackend
from aicdo.ir import gdsread
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.devicelib import DeviceLibrary
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import CreateFromNetlistRequest, PlaceRequest

PDK = "ihp-sg13g2"
PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"
STD_GDS = PDK_ROOT / "libs.ref/sg13g2_stdcell/gds/sg13g2_stdcell.gds"

pytestmark = [
    pytest.mark.requires_klayout,
    pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed"),
    pytest.mark.skipif(
        not (PDK_ROOT / "libs.tech/klayout/python/sg13g2_pycell_lib").is_dir()
        or not STD_GDS.is_file(),
        reason="IHP PDK (PCells, standard cells) not available",
    ),
]

NETLIST = """.subckt mix a vdd gnd clk clkb
Rxr47/xr47 a n1 gnd rppd w=0.5u l=3u
Mxi19/xm7/xm7 n1 clk gnd gnd sg13_lv_nmos w=1u l=0.13u ng=1 m=1
Xxrrr1/xi4/xi4 clkb n1 vdd gnd sg13g2_inv_4
.ends mix
.SUBCKT sg13g2_inv_4 Y A VDD VSS
MP0 Y A VDD VDD sg13_lv_pmos m=1 w=4.48u l=130.00n ng=4
MN0 Y A VSS VSS sg13_lv_nmos m=1 w=2.96u l=130.00n ng=4
.ENDS
"""


def ctx(root: Path, name: str) -> BackendContext:
    return BackendContext(
        project_root=root, run_dir=root / "runs" / name, pdk=PDK, pdk_root=str(PDK_ROOT)
    )


async def test_library_with_standard_cell_abstract(tmp_path: Path) -> None:
    nb = NativeBackend()
    block = AbstractBlock(cell="sg13g2_inv_4", gds_path=str(STD_GDS))
    res = await nb.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            name="mix", netlist_text=NETLIST, top="mix", abstracts=[block],
            out_dir=str(tmp_path / "run"),
        ),
        ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    run = tmp_path / "run"
    lib = DeviceLibrary.load(run / "device_lib.json")
    ab = next(d for d in lib.devices if d.kind == "abstract")
    assert ab.cell == "abs_sg13g2_inv_4" and ab.model is None and not ab.params
    assert list(ab.instances) == ["Xxrrr1/xi4/xi4"]
    # the port / pin-label check: the subcircuit ports are the GDS pin labels of the cell
    assert sorted(ab.pins) == ["A", "VDD", "VSS", "Y"]
    assert ab.instances["Xxrrr1/xi4/xi4"] == {"A": "n1", "Y": "clkb", "VDD": "vdd", "VSS": "gnd"}
    devs = [d for d in lib.devices if d.kind == "device"]
    assert {i for d in devs for i in d.instances} == {"Rxr47/xr47", "Mxi19/xm7/xm7"}
    assert all(d.model and d.params for d in devs)
    # '/' survives the problem; GDS cell names are the blocks', never an instance name
    assert not any("/" in c for c in gdsread.read_gds(run / "devices.gds").cells)
    prob = json.loads((run / "problem.json").read_text())["problem"]
    assert {i["name"] for i in prob["instances"]} == {
        "Rxr47/xr47", "Mxi19/xm7/xm7", "Xxrrr1/xi4/xi4",
    }
    blocks, _sub, top = library_blocks(lib, tmp_path / "k")
    assert {b.cell for b in blocks} == {d.cell for d in lib.devices}
    assert "Xxrrr1/xi4/xi4" in top.read_text()
    # LVS stays flat: the standard cell's transistors are in netlist_lvs.sp
    lvs = (run / "netlist_lvs.sp").read_text()
    assert "sg13_lv_pmos" in lvs and "sg13g2_inv_4" not in lvs.split(".ends")[0]
    ref = LayoutRef.model_validate(res.model_dump()["layout"])
    assert ref.device_lib == str(run / "device_lib.json")
    pl = await nb.handle(
        "layout.place", PlaceRequest(layout=ref, placer="rows"), ctx(tmp_path, "p")
    )
    assert pl.ok, pl.messages
    names = {p["name"] for p in json.loads((run / "placement.json").read_text())["placements"]}
    assert "Xxrrr1/xi4/xi4" in names and "Mxi19/xm7/xm7" in names
