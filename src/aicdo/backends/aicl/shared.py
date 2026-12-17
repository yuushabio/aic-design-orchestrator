"""Transport-independent helpers of the AICL backends (editor `aicl`, headless `analace-kernel`).

Placement and library logic that does not depend on how AICL is reached: the pin-join analysis,
the LVS schematic for a saved GDS, the device-library import plan, and the conversion of a
library placement between the producer's box convention and AICL's shape boxes.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from aicdo.backends.aicl import placement as aicl_placement
from aicdo.backends.aicl import splitpins
from aicdo.backends.base import BackendContext
from aicdo.ir import gdsbbox
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.artifact import ArtifactKind
from aicdo.ir.devicelib import DeviceLibrary
from aicdo.ir.flatten import FlattenError, flatten, library, top_subckt
from aicdo.ir.handoff import HandoffError, entry_of, shape_box_to_origin_box
from aicdo.ir.netlist import write_spice
from aicdo.ir.netlist_convert import to_lvs_cards
from aicdo.ir.physical import Placement, Rect, TechError, tech_from_pdk, transform_rect
from aicdo.ops.base import OpResult
from aicdo.ops.catalogue import LvsRequest
from aicdo.pdks import load_pdk
from aicdo.pdks.model import DeviceCardSpec, PdkDescriptor
from aicdo.pdks.names import detect_pdk
from aicdo.plugins.metrics import library_placement_metrics

__all__ = [
    "join_candidates",
    "library_blocks",
    "library_origin_export",
    "library_rows",
    "netlist_for_canvas",
    "netlist_for_canvas_why",
    "substrate_nodes_of",
    "tech_for",
]


def substrate_nodes_of(lib: DeviceLibrary, pdk: PdkDescriptor | None) -> dict[str, list[str]]:
    """Per device subcircuit (``LibraryDevice.cell``), its nodes that are the substrate.

    - a body the cell draws no pin for (``LibraryDevice.unlaid``, a resistor's `B`);
    - a laid pin that is the bulk of a device whose PDK card marks it as the substrate
      (`PdkDescriptor.substrate_role`: an NMOS in a p-substrate process; an N-well PMOS bulk is
      not). A one-device cell is read through its model, a multi-device cell through each member.

    Cells with none are left out. Nothing is inferred from names."""
    out: dict[str, list[str]] = {}
    for d in lib.devices:
        if d.is_abstract:  # a fixed block has no device card to read a substrate from
            continue
        nodes: list[str] = list(d.unlaid)
        laid = set(d.laid_pins)
        if pdk is not None:
            cards = (
                [(m.model, m.nodes) for m in d.members] if d.members else [(d.model, d.card_nodes)]
            )
            for model, terminals in cards:
                role = pdk.substrate_role(model)
                spec = pdk.device_card(model)
                if role is None or spec is None or role not in spec.terminals:
                    continue
                i = spec.terminals.index(role)
                if i < len(terminals) and terminals[i] in laid:
                    nodes.append(terminals[i])
        nodes = list(dict.fromkeys(nodes))
        if nodes:
            out[d.cell] = nodes
    return out


def library_blocks(lib: DeviceLibrary, out_dir: Path) -> tuple[list[AbstractBlock], Path, Path]:
    """Abstract blocks for a device library, and the two files that go with them.

    Each distinct device (a GDS cell of ``devices_pins.gds``) is an abstract with a one-device
    subcircuit (terminals = the cell's pin labels), written to ``device_abstracts.sp``; the top
    netlist (``device_library_top.spice``) calls those subcircuits with the library's instance
    names and nets. Returns ``(blocks, subcircuits file, top netlist file)``.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    sub = out_dir / "device_abstracts.sp"
    top = out_dir / "device_library_top.spice"
    sub.write_text(lib.device_subckts_spice())
    top.write_text(lib.top_spice())
    try:
        pdk: PdkDescriptor | None = load_pdk(lib.pdk)
    except FileNotFoundError:
        pdk = None  # a PDK without a descriptor has no device cards: only the unlaid bodies
    substrate = substrate_nodes_of(lib, pdk)
    blocks = [
        AbstractBlock(
            cell=d.cell, gds_path=str(lib.labelled_gds_path), netlist_path=str(sub),
            taps=None
            if d.is_abstract or d.members or "B" in d.pins or "G" not in d.pins
            else True,
            replace=True, substrate_nodes=substrate.get(d.cell, []),
        )
        for d in lib.devices
    ]  # fmt: skip
    return blocks, sub, top


def library_instances(lib: DeviceLibrary) -> dict[str, str]:
    """Library instance name (lower case, with and without a leading ``x``) -> instance name."""
    return {
        key: i
        for d in lib.devices
        for i in d.instances
        for key in (i.lower(), i.lower().removeprefix("x"))
    }


def tech_for(ctx: BackendContext, pdk: str | None) -> tuple[str, Any] | str:
    """``(klayout binary, tech)`` for the pin analysis, or why it cannot run."""
    binary = splitpins.klayout_binary(ctx.settings)
    pdk = pdk or ctx.pdk
    root = ctx.pdk_roots.get(pdk or "") or ctx.pdk_root
    if binary is None or not pdk or not root:
        return "pin labels not checked for separate metal pieces (needs KLayout and the PDK root)"
    try:
        return binary, tech_from_pdk(load_pdk(pdk, Path(root), ctx.pdk_roots), Path(root))
    except (TechError, FileNotFoundError, ValueError, OSError) as exc:
        return f"pin labels not checked: {exc}"


async def join_candidates(
    blocks: list[AbstractBlock], ctx: BackendContext, pdk: str | None, work: Path
) -> tuple[dict[str, list[str]], list[str]]:
    """Per design, the pins for ``--must-join`` (KLayout analysis), and notes; never raises."""
    tech = tech_for(ctx, pdk)
    if isinstance(tech, str):
        return {}, [f"note: {tech}"]
    try:
        found = await splitpins.join_candidates(blocks, tech[1], work / "split_pins", tech[0])
    except (splitpins.SplitError, FileNotFoundError, ValueError, OSError) as exc:
        return {}, [f"warning: pin labels not checked: {exc}"]
    return found, []


def netlist_for_canvas_why(
    req: LvsRequest, canvas: str, run_dir: Path, pdk: str | None = None
) -> tuple[str | None, str | None]:
    """`netlist_for_canvas` and, when it returns None, why (for a warning)."""
    try:
        text = Path(req.netlist_path).expanduser().read_text(errors="replace")
        top = req.top or top_subckt(text)
        if not top:
            return None, "the netlist has no top subcircuit"
        flat = flatten(library(text), top)
    except OSError as exc:
        return None, f"the netlist cannot be read ({exc})"
    except FlattenError as exc:
        return None, f"flattening failed ({exc})"
    flat.name = canvas
    body = write_spice(flat)
    name = req.pdk or pdk or detect_pdk(body)
    cards: list[DeviceCardSpec] = []
    if name:
        try:
            cards = load_pdk(name).device_cards
        except (FileNotFoundError, ValueError):
            cards = []
    body = to_lvs_cards(body, cards)[0]
    out = run_dir / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', canvas)}_lvs.spice"
    run_dir.mkdir(parents=True, exist_ok=True)
    out.write_text(body + ".end\n")
    return str(out), None


def netlist_for_canvas(
    req: LvsRequest, canvas: str, run_dir: Path, pdk: str | None = None
) -> str | None:
    """The schematic for LVS of a canvas's saved GDS: flat, the PDK's primitives as the cards
    its LVS reader takes (`DeviceCardSpec.lvs_card`: M transistors, R resistors, C capacitors).

    The GDS top cell is the canvas, so the top subcircuit is named like it; ``verify lvs
    --gds`` extracts the devices from the layout, so their X calls become plain cards. The PDK is
    `req.pdk`, else `pdk`, else the one the device models of the netlist belong to.
    None when the netlist cannot be flattened (it is then used as it is); callers warn, see
    `netlist_for_canvas_why`.
    """
    return netlist_for_canvas_why(req, canvas, run_dir, pdk)[0]


def library_origin_export(lib: DeviceLibrary, placed: OpResult) -> list[str]:
    """Rewrite the exported ``placement.json`` of a library canvas in the producer's convention.

    AICL reports the lower-left of each abstract's *shapes*; a device library's convention
    (native, MAGICAL) is the lower-left of the oriented box ``[0,w]x[0,h]`` from the device
    cell origin, margin included. Converting here lets every consumer (native routing, AICL
    ``place --from`` through `library_rows`) read the file the same way for any producer.
    """
    art = next((a for a in placed.artifacts if a.kind == ArtifactKind.PLACEMENT), None)
    if art is None:
        return []
    try:
        pl = Placement.model_validate_json(Path(art.path).read_text())
        boxes = gdsbbox.cell_bboxes(lib.labelled_gds_path)
        cell_of: dict[str, str] = {}
        for d in lib.devices:
            for inst in d.instances:
                cell_of[inst.lower()] = d.cell
                cell_of[inst.lower().removeprefix("x")] = d.cell
        conv = shape_box_to_origin_box(lib.load_problem(), pl, cell_of, boxes, lib.dbu_per_um)
        Path(art.path).write_text(json.dumps(conv.model_dump(mode="json"), indent=1))
    except (OSError, ValueError, gdsbbox.GdsError) as exc:
        return [f"warning: placement not converted to the device cell origin: {exc}"]
    return ["placement.json positions: lower-left of the oriented box from the device cell origin"]


def library_metrics(lib: DeviceLibrary, placed: OpResult) -> list[str]:
    """Put the placement metrics (`hpwl_um`, `bbox_area_um2`, ...: the same as a native-hosted
    placer reports) of a library canvas's exported ``placement.json`` into ``placed.metrics``.

    Call after `library_origin_export` (the positions must be in the producer's convention).
    Computed from the library's problem (pin shapes, nets) by `plugins.metrics`; any backend that
    exports a placement of a device library can use it. Returns warnings, never raises.
    """
    art = next((a for a in placed.artifacts if a.kind == ArtifactKind.PLACEMENT), None)
    metrics = getattr(placed, "metrics", None)
    if art is None or metrics is None:
        return []
    try:
        pl = Placement.model_validate_json(Path(art.path).read_text())
        found = library_placement_metrics(lib.load_problem(), pl)
    except (OSError, ValueError, KeyError) as exc:
        return [f"warning: placement metrics not computed: {exc}"]
    metrics.update(found)
    pl.metrics = {**pl.metrics, **found}
    Path(art.path).write_text(json.dumps(pl.model_dump(mode="json"), indent=1))
    return []


def library_rows(
    lib: DeviceLibrary,
    foreign: Placement,
    pos: list[Any],
    cells: Mapping[str, aicl_placement.CellRow],
    msgs: list[str],
) -> list[tuple[str, int, int, str]]:
    """``place --from`` rows that put each device cell exactly where the producer has it.

    A placement entry's position is the lower-left of its oriented box ``[0, w] x [0, h]``
    taken from the device cell's origin (the box includes the margin the producer keeps
    around the shapes), while AICL positions an abstract by the lower-left of its *shapes*.
    So the row is the lower-left of the cell's shape box, placed as the producer places it.
    """
    src = foreign.source
    dbu = src.dbu_per_um if src else 1000
    try:
        boxes = gdsbbox.cell_bboxes(lib.labelled_gds_path)
    except (OSError, gdsbbox.GdsError) as exc:
        raise HandoffError(
            f"cannot read the device cells of {lib.labelled_gds_path}: {exc}"
        ) from exc
    cell_of: dict[str, str] = {}
    for d in lib.devices:
        for inst in d.instances:
            cell_of[inst.lower()] = d.cell
            cell_of[inst.lower().removeprefix("x")] = d.cell
    problem = lib.load_problem()
    out: list[tuple[str, int, int, str]] = []
    for p in pos:
        dev = p.devices[0]
        entry = entry_of(foreign, dev)
        cell = cell_of.get(dev.lower()) or cell_of.get(dev.lower().removeprefix("x"))
        sz = src.sizes.get(entry[0]) if src and entry else None
        if entry is None or cell is None or cell not in boxes or sz is None:
            raise HandoffError(
                f"{p.cell}: no device cell, box size or shape box to place it from the library"
            )
        k = dbu / lib.dbu_per_um
        b = boxes[cell]
        shape = Rect(x1=round(b[0] * k), y1=round(b[1] * k), x2=round(b[2] * k), y2=round(b[3] * k))
        pinst = next((i for i in problem.instances if i.name.lower() == dev.lower()), None)
        blk = problem.blocks[pinst.block] if pinst else None
        bw, bh = (round(blk.width * k), round(blk.height * k)) if blk else sz
        r = transform_rect(shape, p.orient, bw, bh, p.x, p.y)
        row = cells.get(p.cell)
        if row is not None and (
            abs(row.w * dbu - r.width) > 0.01 * dbu or abs(row.h * dbu - r.height) > 0.01 * dbu
        ):
            msgs.append(
                f"warning: AICL cell {p.cell} is {row.w} x {row.h} um but the device shapes "
                f"are {r.width / dbu} x {r.height / dbu} um (orientation {p.orient})"
            )
        out.append((p.cell, r.x1, r.y1, p.orient))
    return out
