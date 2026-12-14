"""BAG "rows" mode with real BAG on IHP SG13G2: one cell per device row, correct alone.

The netlists are BAG's own (`netlist.from_template` of the bundled templates, converted to
standard SPICE). Each row cell is checked alone: KLayout IHP DRC (default and maximal deck) and
LVS (strict, no implicit nets) against its row subcircuit (its devices with the in-row nets
inside). Placing and routing the rows with other backends, and the LVS of the result against the
template's netlist, is in the docs (docs/backends/bag.md, "One cell per row").
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.bag import DEFAULT_BAG_HOME, ROWS_MODE, BagBackend, load_specs, rows, runenv
from aicdo.backends.base import BackendContext
from aicdo.ir import gdsread
from aicdo.ir.devicelib import DeviceLibrary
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

#: template -> {row cell: (pins, nets wired inside the cell)}
ROWS = {
    "ota_5t": {
        "t_ota_5t_nrow": (["inn", "inp", "vb", "out", "d1", "VSS"], {"tail"}),
        "t_ota_5t_prow": (["out", "d1", "VDD"], set()),
    },
    "diff_pair": {
        "t_diff_pair_nrow": (["inn", "inp", "vb", "outn", "outp", "VSS"], {"tail"}),
    },
    "comp_strongarm": {
        "t_comp_strongarm_nrow": (
            ["clk", "inn", "inp", "outn", "outp", "dip", "din", "VSS"],
            {"tail"},
        ),
        "t_comp_strongarm_prow": (["clk", "outn", "outp", "dip", "din", "VDD"], set()),
    },
}

needs_klayout = pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout missing")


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
    cell = f"t_{name}"
    nl = await be.handle(
        "netlist.from_template", NetlistFromTemplateRequest(template=name, name=cell, pdk=PDK), ctx
    )
    assert nl.ok, nl.messages
    sp = Path(next(a.path for a in nl.artifacts if a.path.endswith(".sp")))
    out = tmp_path / "lib"
    res = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_path=str(sp), name=cell, out_dir=str(out),
            options={
                "mode": ROWS_MODE, "pdk": PDK, "specs_file": name,
                **({"taps": taps} if taps else {}),
                **(options or {}),
            },
        ),
        ctx,
    )  # fmt: skip
    assert isinstance(res, LayoutRefResult) and res.ok and res.layout is not None, res.messages
    assert res.layout.device_lib == str(out / "device_lib.json")
    return DeviceLibrary.load(res.layout.device_lib), out


@pytest.mark.parametrize("name", sorted(ROWS))
async def test_library_of_the_rows(ctx: BackendContext, tmp_path: Path, name: str) -> None:
    lib, out = await make_library(name, ctx, tmp_path)
    assert lib.producer == "bag" and lib.pdk == PDK
    assert {d.cell: d.pins for d in lib.devices} == {k: v[0] for k, v in ROWS[name].items()}
    # one instance per row; the devices of every row cell are the template's partition
    assert [len(d.instances) for d in lib.devices] == [1] * len(ROWS[name])
    parts = rows.load_partition(load_specs(runenv.BUNDLED_SPECS / name / "gen.yaml"))
    assert [[m.name for m in d.members] for d in lib.devices] == [
        ["M" + x[1:] for x in r.devices] for r in parts
    ]
    labelled = gdsread.read_gds(out / "devices_pins.gds")
    preview = gdsread.read_gds(out / "devices_preview.gds")
    prob = lib.load_problem()
    for d in lib.devices:
        els = labelled.cells[d.cell]
        assert not [e for e in els if e.kind in ("sref", "aref")]  # flat
        assert sorted({e.text for e in els if e.kind == "text"}) == sorted(d.pins)
        alone = gdsread.read_gds(out / "cells" / f"{d.cell}.gds")
        assert {e.text for e in alone.cells[d.cell] if e.kind == "text"} == set(d.pins)
        assert {e.text for e in preview.cells[d.cell] if e.kind == "text"} == set(d.pins)
        assert {p.name for p in prob.blocks[d.cell].pins} == set(d.pins)
        # the nets of the members that are not pins are wired inside the cell
        inside = {n for m in d.members for n in m.nodes} - set(d.pins)
        assert inside == ROWS[name][d.cell][1]


@needs_klayout
@pytest.mark.requires_klayout
@pytest.mark.slow
@pytest.mark.parametrize("name", sorted(ROWS))
async def test_every_row_cell_alone_is_drc_clean_and_matches_its_subcircuit(
    ctx: BackendContext, tmp_path: Path, name: str
) -> None:
    from aicdo.backends.klayout.backend import KLayoutBackend

    lib, out = await make_library(name, ctx, tmp_path)
    kl = KLayoutBackend()
    kctx = BackendContext(
        project_root=tmp_path / "chk", run_dir=tmp_path / "chk", pdk=PDK, pdk_root=str(PDK_ROOT)
    )
    for d in lib.devices:
        for variant in ("default", "maximal"):
            drc = await kl.handle(
                "verify.drc",
                DrcRequest(
                    layout_path=str(out / "cells" / f"{d.cell}.gds"), cell=d.cell,
                    options={"deck_variant": variant},
                ),
                kctx,
            )  # fmt: skip
            assert getattr(drc, "violations", None) == 0, (d.cell, variant, drc.messages)
        # the cell alone against its row subcircuit: the devices with the in-row nets inside, the
        # taps joined to the rail (strict: no implicit nets)
        sub = tmp_path / f"{d.cell}.sp"
        sub.write_text(rows.row_lvs_text(lib, d.cell))
        lvs = await kl.handle(
            "verify.lvs",
            LvsRequest(
                layout_path=str(out / "devices_pins.gds"), cell=d.cell, netlist_path=str(sub),
                top=d.cell, pdk=PDK,
            ),
            kctx,
        )  # fmt: skip
        assert getattr(lvs, "match", None) is True, (d.cell, getattr(lvs, "mismatches", lvs))


@needs_klayout
@pytest.mark.requires_klayout
@pytest.mark.slow
@pytest.mark.parametrize(
    ("options", "left", "right"),
    [
        ({"tap_side": "left"}, 1, 0),
        ({"tap_side": "right"}, 0, 1),
        ({"tap_side": "both"}, 1, 1),
        ({"params": json.dumps({"tap_side": "left"})}, 1, 0),  # the template's own parameter
    ],
)
async def test_tap_side_and_bulk_connection(
    ctx: BackendContext, tmp_path: Path, options: dict[str, str], left: int, right: int
) -> None:
    """The row cells' taps are on the side asked for and joined to the rail pin (strict LVS)."""
    from aicdo.backends.klayout.backend import KLayoutBackend

    lib, out = await make_library("ota_5t", ctx, tmp_path, options=options)
    kl = KLayoutBackend()
    kctx = BackendContext(
        project_root=tmp_path / "chk", run_dir=tmp_path / "chk", pdk=PDK, pdk_root=str(PDK_ROOT)
    )
    for d in lib.devices:
        proc = subprocess.run(
            ["klayout", "-b", "-r", str(Path(__file__).with_name("klayout_tap_side.py")),
             "-rd", f"gds={out / 'cells' / f'{d.cell}.gds'}", "-rd", f"cell={d.cell}"],
            capture_output=True, text=True, timeout=300,
        )  # fmt: skip
        line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")), "")
        assert line, proc.stdout + proc.stderr
        sides = json.loads(line[len("RESULT ") :])
        assert (sides["left"], sides["right"], sides["inside"]) == (left, right, 0), (d.cell, sides)
        sub = tmp_path / f"{d.cell}.sp"
        sub.write_text(rows.row_lvs_text(lib, d.cell))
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


@needs_klayout
@pytest.mark.requires_klayout
@pytest.mark.slow
@pytest.mark.parametrize("name", ["ota_5t", "diff_pair"])
async def test_sources_on_the_bulk_net_are_tied_to_the_taps_per_device(
    ctx: BackendContext, tmp_path: Path, name: str
) -> None:
    """In a row the sources on the bulk net (the tail transistor's, the loads') are wired to the
    rail the taps join, so the bulk net is one pin (the net's name, no separate `B`), while the
    sources on other nets (the input pair's, on `tail`) stay on their own wire: a row that mixes
    tied and untied devices has the rail net with taps and diffusion, and the `tail` net, which
    is wired inside the cell, with diffusion and no tap. Strict LVS matches the row subcircuit
    (which has one node per net, S and B of a tied device on the same pin)."""
    lib, out = await make_library(name, ctx, tmp_path)
    for d in lib.devices:
        assert "B" not in d.pins and len(set(d.pins)) == len(d.pins)  # one pin per net
        bulk = d.pins[-1]  # the rail pin: the bulk net, last
        nets = tie_nets(out / "devices_pins.gds", d.cell)
        rail = [n for n in nets if bulk in n["labels"]]
        assert len(rail) == 1, (d.cell, nets)
        assert rail[0]["tap_p"] + rail[0]["tap_n"] >= 1
        tied = {m.name for m in d.members if m.nodes[2] == m.nodes[3] == bulk}
        assert tied  # every row cell of these templates has a source on the bulk net
        assert rail[0]["sd"] >= 1, rail  # a source diffusion is on the tap rail
        for n in nets:
            if bulk not in n["labels"]:  # no other net has a tap: S != B stays apart
                assert n["tap_p"] + n["tap_n"] == 0, (d.cell, n)
        for m in d.members:
            assert m.nodes[3] == bulk  # the bulk node of every member is the rail pin
