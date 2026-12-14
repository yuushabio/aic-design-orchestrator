"""BAG "devices" mode with real BAG on IHP SG13G2: one cell per distinct device, DRC-clean alone.

The netlists are BAG's own (`netlist.from_template` of `inv_analog` and `ota_5t`, converted to
standard SPICE). Each device cell is checked alone (the flat cell file of the library, KLayout IHP
deck, default and maximal), then the library's preview with the cells side by side and the library
files. Placing and routing the library with other backends is in `test_aicl.py` / the docs.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.bag import DEFAULT_BAG_HOME, DEVICES_MODE, BagBackend
from aicdo.backends.base import BackendContext
from aicdo.ir import gdsread
from aicdo.ir.devicelib import DeviceLibrary
from aicdo.ir.gdslib import add_placed_top
from aicdo.ir.netlist import parse_spice
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    LayoutRefResult,
    LvsRequest,
    NetlistFromTemplateRequest,
)

HOME = Path(DEFAULT_BAG_HOME)
PDK = "ihp-sg13g2"
PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"

pytestmark = [
    pytest.mark.requires_bag,
    pytest.mark.skipif(not (HOME / "ws_ihp").is_dir(), reason="BAG IHP plugin not installed"),
    pytest.mark.skipif(
        not PDK_ROOT.is_dir(), reason="the IHP PDK is missing (tech for the library)"
    ),
]

#: template -> {distinct cell: instances}
#: (`_sb`: the source is on the bulk net, tied inside the cell: pins D, G, S, no B)
CELLS = {
    "inv_analog": {
        "bag_nmos_w800_l130_ng2_sb": ["XN"],
        "bag_pmos_w1200_l130_ng2_sb": ["XP"],
    },
    "ota_5t": {
        "bag_nmos_w1600_l130_ng4": ["XINN", "XINP"],  # S = tail, B = VSS: both pins
        "bag_nmos_w1600_l130_ng4_sb": ["XT"],
        "bag_pmos_w2400_l130_ng4_sb": ["XLD", "XLO"],
    },
}


@pytest.fixture
def ctx(tmp_path: Path) -> BackendContext:
    (tmp_path / "run").mkdir()
    return BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run", pdk=PDK, pdk_root=str(PDK_ROOT),
        pdk_roots={PDK: str(PDK_ROOT)},
    )  # fmt: skip


async def make_library(
    name: str,
    ctx: BackendContext,
    tmp_path: Path,
    taps: str | None = None,
    options: dict[str, str] | None = None,
) -> tuple[DeviceLibrary, Path]:
    be = BagBackend()
    nl = await be.handle(
        "netlist.from_template", NetlistFromTemplateRequest(template=name, name=name, pdk=PDK), ctx
    )
    assert nl.ok, nl.messages
    sp = Path(next(a.path for a in nl.artifacts if a.path.endswith(".sp")))
    out = tmp_path / "lib"
    res = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(sp), name=name, out_dir=str(out),
            options={"mode": DEVICES_MODE, "pdk": PDK, **({"taps": taps} if taps else {}),
                     **(options or {})},
        ),
        ctx,
    )  # fmt: skip
    assert isinstance(res, LayoutRefResult) and res.ok and res.layout is not None, res.messages
    assert res.layout.device_lib == str(out / "device_lib.json")
    return DeviceLibrary.load(res.layout.device_lib), out


def categories(drc: object) -> set[str]:
    """The violated rule names of a DRC result (its messages after the summary line)."""
    msgs = getattr(drc, "messages", [])
    return {m.split(":")[0] for m in msgs[1:] if re.fullmatch(r"[\w.]+: \d+", m)}


needs_klayout = pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout missing")


@pytest.mark.parametrize("name", sorted(CELLS))
async def test_library_of_the_netlist(ctx: BackendContext, tmp_path: Path, name: str) -> None:
    lib, out = await make_library(name, ctx, tmp_path)
    assert lib.producer == "bag" and lib.pdk == PDK
    assert {d.cell: sorted(d.instances) for d in lib.devices} == CELLS[name]
    for d in lib.devices:
        tied = d.cell.endswith("_sb")
        assert d.pins == (["D", "G", "S"] if tied else ["D", "G", "S", "B"])
        assert d.model in ("sg13_lv_nmos", "sg13_lv_pmos")
    for f in ("devices.gds", "devices_pins.gds", "problem.json", "netlist_lvs.sp",
              "devices_preview.gds"):  # fmt: skip
        assert (out / f).is_file(), f
    preview = gdsread.read_gds(out / "devices_preview.gds")
    refs = [e for e in preview.cells[f"{name}_devices"] if e.kind == "sref"]
    assert sorted(e.sname for e in refs) == sorted(
        cell for cell, instances in CELLS[name].items() for _ in instances
    )
    # every device cell of the library is one flat cell with a pin label per terminal
    labelled = gdsread.read_gds(out / "devices_pins.gds")
    for d in lib.devices:
        els = labelled.cells[d.cell]
        assert not [e for e in els if e.kind in ("sref", "aref")]
        assert sorted(e.text for e in els if e.kind == "text") == sorted(d.pins)
        # the per-cell file and the preview carry the same labels
        alone = gdsread.read_gds(out / "cells" / f"{d.cell}.gds")
        assert sorted(e.text for e in alone.cells[d.cell] if e.kind == "text") == sorted(d.pins)
    texts = [e.text for els in preview.cells.values() for e in els if e.kind == "text"]
    assert len(texts) == sum(len(d.pins) for d in lib.devices)  # one per pin and cell
    prob = lib.load_problem()
    for d in lib.devices:
        blk = prob.blocks[d.cell]
        assert blk.width > 0 and blk.height > 0 and {p.name for p in blk.pins} == set(d.pins)


@needs_klayout
@pytest.mark.requires_klayout
@pytest.mark.slow
@pytest.mark.parametrize("taps", ["one", "both", "none"])
@pytest.mark.parametrize("name", sorted(CELLS))
async def test_every_device_cell_alone_is_drc_clean(
    ctx: BackendContext, tmp_path: Path, name: str, taps: str
) -> None:
    from aicdo.backends.klayout.backend import KLayoutBackend

    lib, out = await make_library(name, ctx, tmp_path, taps)
    for device in lib.devices:
        assert device.unlaid == (["B"] if taps == "none" else [])
    for block in lib.load_problem().blocks.values():
        assert {shape.layer for pin in block.pins for shape in pin.shapes} == {"Metal2"}
    kl = KLayoutBackend()
    kctx = BackendContext(
        project_root=tmp_path / "chk", run_dir=tmp_path / "chk", pdk=PDK, pdk_root=str(PDK_ROOT)
    )
    targets = [(out / "cells" / f"{d.cell}.gds", d.cell) for d in lib.devices]
    targets.append((out / "devices_preview.gds", f"{name}_devices"))  # the cells side by side
    for gds, cell in targets:
        assert gds.is_file(), gds
        for variant in ("default", "maximal"):
            drc = await kl.handle(
                "verify.drc",
                DrcRequest(layout_path=str(gds), cell=cell, options={"deck_variant": variant}),
                kctx,
            )
            if taps == "none":
                # no tap: only the latch-up rules (LU.a, LU.b: a tap within reach) may fire
                assert categories(drc) <= {"LU.a", "LU.b"}, (cell, variant, drc.messages)
            else:
                assert getattr(drc, "violations", None) == 0, (cell, variant, drc.messages)


@needs_klayout
@pytest.mark.requires_klayout
@pytest.mark.slow
@pytest.mark.parametrize("taps", ["one", "both"])
async def test_abutting_cells_are_drc_clean(
    ctx: BackendContext, tmp_path: Path, taps: str
) -> None:
    """Every pair of the library's cells (a cell with itself too, NMOS next to PMOS and the
    reverse) abutting at their boxes, side by side and one above the other: the margins derived
    from the geometry keep the well, implant and metal spacings with no gap between the boxes."""
    from aicdo.backends.klayout.backend import KLayoutBackend

    # an inverter's NMOS / PMOS and the OTA's: four distinct cells in one library
    lib, out = await make_library("ota_5t", ctx, tmp_path, taps)
    prob = lib.load_problem()
    size = {d.cell: (prob.blocks[d.cell].width, prob.blocks[d.cell].height) for d in lib.devices}
    placements: list[tuple[str, int, int]] = []
    y = 0
    pitch = 20_000  # dbu: pairs far apart (20 um) so they do not interact
    for a in size:
        for b in size:
            placements += [(a, 0, y), (b, size[a][0], y)]  # side by side
            placements += [(a, pitch, y), (b, pitch, y + size[a][1])]  # one above the other
            y += pitch
    top = "abut_pairs"
    n = add_placed_top(out / "devices.gds", out / "abut.gds", top, placements)
    assert n == len(placements)
    kl = KLayoutBackend()
    kctx = BackendContext(
        project_root=tmp_path / "chk", run_dir=tmp_path / "chk", pdk=PDK, pdk_root=str(PDK_ROOT)
    )
    for variant in ("default", "maximal"):
        drc = await kl.handle(
            "verify.drc",
            DrcRequest(
                layout_path=str(out / "abut.gds"), cell=top, options={"deck_variant": variant}
            ),
            kctx,
        )
        assert getattr(drc, "violations", None) == 0, (taps, variant, drc.messages)


def tap_sides(gds: Path, cell: str) -> dict[str, object]:
    """Where the bulk taps of a cell are relative to its gates (`klayout_tap_side.py`)."""
    proc = subprocess.run(
        ["klayout", "-b", "-r", str(Path(__file__).with_name("klayout_tap_side.py")),
         "-rd", f"gds={gds}", "-rd", f"cell={cell}"],
        capture_output=True, text=True, timeout=300,
    )  # fmt: skip
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")), "")
    assert line, proc.stdout + proc.stderr
    return dict(json.loads(line[len("RESULT ") :]))


@needs_klayout
@pytest.mark.requires_klayout
@pytest.mark.slow
@pytest.mark.parametrize(
    ("options", "left", "right"),
    [
        ({"tap_side": "left"}, 1, 0),
        ({"tap_side": "right"}, 0, 1),
        ({"tap_side": "both"}, 1, 1),
        ({}, 0, 1),  # the default: one column on the right
        ({"params": json.dumps({"tap_side": "left"})}, 1, 0),  # the template's own parameter
    ],
)
async def test_tap_side_and_bulk_connection(
    ctx: BackendContext, tmp_path: Path, options: dict[str, str], left: int, right: int
) -> None:
    """The tap is on the side asked for, and the bulk is connected: the taps are joined to the
    cell's `B` pin (strict LVS, no implicit nets, against the cell's subcircuit)."""
    from aicdo.backends.klayout.backend import KLayoutBackend

    lib, out = await make_library("inv_analog", ctx, tmp_path, options=options)
    kl = KLayoutBackend()
    kctx = BackendContext(
        project_root=tmp_path / "chk", run_dir=tmp_path / "chk", pdk=PDK, pdk_root=str(PDK_ROOT)
    )
    sub = tmp_path / "cells.sp"
    sub.write_text(lib.device_subckts_spice())
    for d in lib.devices:
        sides = tap_sides(out / "cells" / f"{d.cell}.gds", d.cell)
        assert (sides["left"], sides["right"], sides["inside"]) == (left, right, 0), (d.cell, sides)
        lvs = await kl.handle(
            "verify.lvs",
            LvsRequest(
                layout_path=str(out / "devices_pins.gds"), cell=d.cell, netlist_path=str(sub),
                top=d.cell, pdk=PDK,
            ),
            kctx,
        )  # fmt: skip
        assert getattr(lvs, "match", None) is True, (d.cell, getattr(lvs, "mismatches", lvs))


def tie_nets(gds: Path, cell: str) -> list[dict[str, Any]]:
    """The nets of a cell that hold diffusion, taps or gates, with their pin labels
    (`klayout_tie_check.py`)."""
    proc = subprocess.run(
        ["klayout", "-b", "-r", str(Path(__file__).with_name("klayout_tie_check.py")),
         "-rd", f"gds={gds}", "-rd", f"cell={cell}"],
        capture_output=True, text=True, timeout=300,
    )  # fmt: skip
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")), "")
    assert line, proc.stdout + proc.stderr
    return list(json.loads(line[len("RESULT ") :]))


def net_of(nets: list[dict[str, Any]], label: str) -> dict[str, Any]:
    found = [n for n in nets if label in n["labels"]]
    assert len(found) == 1, (label, nets)
    return found[0]


@needs_klayout
@pytest.mark.requires_klayout
@pytest.mark.slow
@pytest.mark.parametrize("name", ["inv_analog", "cs_amp", "ota_5t", "diff_pair"])
async def test_source_on_the_bulk_net_is_tied_inside_the_cell(
    ctx: BackendContext, tmp_path: Path, name: str
) -> None:
    """A device whose source is on its bulk net is one cell with the pins D, G and S: the source
    is joined to the taps with metal in the cell (a connectivity check of the layout), the library
    maps S and B of the netlist onto the one pin, and the cell matches its subcircuit (strict LVS)
    and is DRC-clean (default deck). A device with S != B keeps S and B apart: the source net has
    no tap and the `B` pin is the taps' only (diff_pair's input pair, S = tail)."""
    from aicdo.backends.klayout.backend import KLayoutBackend

    lib, out = await make_library(name, ctx, tmp_path)
    cards = {
        d.name.lower(): d
        for d in parse_spice((out / "netlist_lvs.sp").read_text()).subckts[0].devices
    }
    kl = KLayoutBackend()
    kctx = BackendContext(
        project_root=tmp_path / "chk", run_dir=tmp_path / "chk", pdk=PDK, pdk_root=str(PDK_ROOT)
    )
    sub = tmp_path / "cells.sp"
    sub.write_text(lib.device_subckts_spice())
    seen = set()
    for d in lib.devices:
        tied = "B" not in d.pins
        assert tied == d.cell.endswith("_sb")
        # the library: the cell of S = B devices has no B pin, its instances map S to the net
        for inst, inst_nets in d.instances.items():
            t = cards["m" + inst[1:].lower()].terminals
            assert (t[2] == t[3]) == tied, (inst, t)
            want = dict(zip("DGS" if tied else "DGSB", t, strict=False))
            assert inst_nets == want, (inst, inst_nets)
            seen.add(inst)
        # strict LVS against the cell's subcircuit (taps tied to S, or to B)
        lvs = await kl.handle(
            "verify.lvs",
            LvsRequest(
                layout_path=str(out / "devices_pins.gds"), cell=d.cell, netlist_path=str(sub),
                top=d.cell, pdk=PDK,
            ),
            kctx,
        )  # fmt: skip
        assert getattr(lvs, "match", None) is True, (d.cell, getattr(lvs, "mismatches", lvs))
        drc = await kl.handle(
            "verify.drc",
            DrcRequest(
                layout_path=str(out / "cells" / f"{d.cell}.gds"), cell=d.cell,
                options={"deck_variant": "default"},
            ),
            kctx,
        )
        assert getattr(drc, "violations", None) == 0, (d.cell, drc.messages)
        # the layout: where the source (and drain) diffusion is joined by metal
        nets = tie_nets(out / "devices_pins.gds", d.cell)
        s_net, d_net = net_of(nets, "S"), net_of(nets, "D")
        assert d_net["sd"] >= 1 and d_net["tap_p"] + d_net["tap_n"] == 0, d_net
        if tied:
            assert not [n for n in nets if "B" in n["labels"]]
            assert s_net["sd"] >= 1 and s_net["tap_p"] + s_net["tap_n"] >= 1, s_net
        else:
            b_net = net_of(nets, "B")
            assert s_net["sd"] >= 1 and s_net["tap_p"] + s_net["tap_n"] == 0, s_net
            assert b_net["tap_p"] + b_net["tap_n"] >= 1 and b_net["sd"] == 0, b_net
    assert len(seen) == len(cards)  # every device of the netlist is an instance of a cell
