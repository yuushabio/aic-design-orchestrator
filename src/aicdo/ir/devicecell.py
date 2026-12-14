"""Reading the cells of a device generator back into a device library: the shared part.

A backend that draws one cell per device (BAG's rows, gLayout's transistors, ...) ends with the
same steps: read each cell's GDS and cell box, flatten it into a standalone cell file, collect
its pins and obstructions on the PDK's routing layers, give every cell a margin so that any two
cells abutting at their boxes keep the process's spacings, and write the library through
`DeviceLibraryBuilder`. This module does them for any generator; what differs per generator is
passed in: which GDS (layer, datatype) is which routing layer (`LayerKey`), the spacing rules,
and, when the generator draws no pin labels, the pin rectangles.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aicdo.ir import gdsread
from aicdo.ir.devicelib import DeviceLibrary
from aicdo.ir.devicelib_builder import (
    CellEntry,
    DeviceLibraryBuilder,
    InstanceEntry,
    LibraryBuildError,
)
from aicdo.ir.gdslib import GdsLibError, add_row_top
from aicdo.ir.netlist import Netlist, parse_spice
from aicdo.ir.physical import LayerRect, Pin, Rect, Tech

#: Margins are multiples of this (nm).
MARGIN_GRID_NM = 10

#: Which drawing layer a GDS element is: a hashable key (GDS layer, or (layer, datatype)), or
#: None for what is not a drawing shape of the cell (pins, labels, markers).
LayerKey = Callable[[gdsread.Element], Hashable | None]
#: Spacing rules (nm) by pair of layer keys; every pair is read both ways.
Rules = Mapping[tuple[Any, Any], int | float]


@dataclass
class CellExtent:
    """How far a cell's shapes stay from the cell's box (nm, per layer key and axis, nearest of
    the two sides, because a placer may mirror the cell)."""

    width: int
    height: int
    reach: dict[Any, tuple[int, int]]  # layer key -> (x, y)


@dataclass
class CellGeometry:
    """What the library needs of one drawn cell (tech dbu, origin at the lower left)."""

    width: int
    height: int
    pins: list[Pin]
    obstructions: list[LayerRect]
    gds: Path  # the flat cell file


def read_box(box_file: Path) -> tuple[int, int, int, int]:
    """(xl, yl, xh, yh) of a cell box file (JSON with those keys, in the cell's dbu)."""
    try:
        bb = json.loads(box_file.read_text())
        return int(bb["xl"]), int(bb["yl"]), int(bb["xh"]), int(bb["yh"])
    except (OSError, ValueError, KeyError) as exc:
        raise LibraryBuildError(f"cannot read the cell box {box_file}: {exc}") from exc


def cell_extent(src: Path, top: str, box_file: Path, tech: Tech, layer_key: LayerKey) -> CellExtent:
    """Read a generator's GDS of `top` and its box: the distance of the shapes of every layer
    (`layer_key` names it; None skips the element) to the box."""
    try:
        gds = gdsread.read_gds(src)
        flat = gdsread.flatten(gds, top)
    except (GdsLibError, OSError, ValueError) as exc:
        raise LibraryBuildError(f"cannot read {src}: {exc}") from exc
    xl, yl, xh, yh = read_box(box_file)
    width, height = xh - xl, yh - yl
    reach: dict[Any, tuple[int, int]] = {}
    for e in flat:
        if e.kind not in ("boundary", "path"):
            continue
        key = layer_key(e)
        if key is None:
            continue
        x1, y1, x2, y2 = e.bbox()
        dx = min(x1 - xl, xl + width - x2)
        dy = min(y1 - yl, yl + height - y2)
        px, py = reach.get(key, (dx, dy))
        reach[key] = (min(px, dx), min(py, dy))
    return CellExtent(width, height, reach)


def derive_margins(
    extents: Mapping[str, CellExtent], rules: Rules, grid: int = MARGIN_GRID_NM
) -> dict[str, tuple[int, int]]:
    """The margin (x, y; nm) around the box of every cell so that any two cells of the library
    abut at their boxes (a placer may leave a gap, never an overlap) without breaking a spacing.

    A shape at distance `d` inside its cell's box and a shape of another cell at `d'` are
    `d + d' + m + m'` apart at a zero gap, which must be at least the rule's `S`. Taking
    `m >= (S - d - d') / 2` over the other cells (the cell itself included) and every rule makes
    `m + m' >= S - d - d'` for every pair, because the rule is symmetric. A cell's margin is never
    so negative that a shape would stick out of the box.
    """
    out: dict[str, tuple[int, int]] = {}
    for name, c in extents.items():
        m: list[int] = []
        for axis in (0, 1):
            lo = -min(r[axis] for r in c.reach.values())  # a shape reaches the box edge at most
            need = float(lo)
            for other in extents.values():
                for (a, b), spacing in rules.items():
                    for la, lb in ((a, b), (b, a)):
                        if la in c.reach and lb in other.reach:
                            gap = c.reach[la][axis] + other.reach[lb][axis]
                            need = max(need, (spacing - gap) / 2)
            # towards zero for a negative margin, up for a positive one: never short of the rule
            m.append(math.ceil(need / grid) * grid if need >= 0 else int(need / grid) * grid)
        out[name] = (m[0], m[1])
    return out


def read_cell(
    src: Path,
    top: str,
    tech: Tech,
    out: Path,
    box_file: Path | None = None,
    margin: int | tuple[int, int] = 0,
    pin_names: Sequence[str] = ("D", "G", "S", "B"),
    *,
    layer_name: Callable[[gdsread.Element], str | None] | None = None,
    pin_rects: Mapping[str, Sequence[tuple[str, int, int, int, int]]] | None = None,
) -> CellGeometry:
    """Flatten a generator's GDS of `top` into `out` (one cell) and read its box, pins and
    obstructions.

    The box is the cell's bounding box (`box_file`, JSON `xl yl xh yh`: the GDS carries no
    boundary shape); it must start at the origin and hold every shape. With `margin` (dbu) the box
    grows by it on every side and the shapes move in by it (one value, or x and y; it may be
    negative down to the nearest shape).

    Pins are the labelled shapes on a routing layer's label datatype (the generator drew a
    polygon and a text label there; the polygons are left out of the flat cell, the library
    labels pins itself), or, with `pin_rects` (pin -> [(tech layer, x1, y1, x2, y2)] in the cell's
    dbu, before the margin), the rectangles the caller found. A pin of `pin_names` without a shape
    is an error. Obstructions are the other routing-layer shapes (`layer_name` names the tech
    layer of an element, default: datatype 0 of the layer's GDS number)."""
    try:
        gds = gdsread.read_gds(src)
        if top not in gds.cells:
            raise LibraryBuildError(f"{src.name} has no cell {top} (cells: {', '.join(gds.cells)})")
        if abs(gds.dbu_per_um() - tech.dbu_per_um) > 1e-6:
            raise LibraryBuildError(
                f"{src.name} is in {gds.dbu_per_um():g} dbu/um, the tech has {tech.dbu_per_um}"
            )
        flat = gdsread.flatten(gds, top)
    except (GdsLibError, OSError) as exc:
        raise LibraryBuildError(f"cannot read {src}: {exc}") from exc
    mx, my = (margin, margin) if isinstance(margin, int) else margin
    flat = gdsread.shifted(flat, mx, my) if (mx or my) else flat
    shapes = [e for e in flat if e.kind in ("boundary", "path")]
    if not shapes:
        raise LibraryBuildError(f"{src.name}: cell {top} draws nothing")
    boxes = [e.bbox() for e in shapes]
    x1, y1 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x2, y2 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    if box_file is None:
        raise LibraryBuildError(f"{src.name}: no box file (the GDS has no cell boundary)")
    bx1, by1, bx2, by2 = read_box(box_file)
    width, height = bx2 - bx1 + 2 * mx, by2 - by1 + 2 * my
    if (bx1, by1) != (0, 0):
        raise LibraryBuildError(f"{src.name}: the cell box starts at {(bx1, by1)}, not the origin")
    if x1 < 0 or y1 < 0 or x2 > width or y2 > height:
        raise LibraryBuildError(
            f"{src.name}: shapes ({x1}, {y1}, {x2}, {y2}) outside the cell box {width}x{height}"
        )
    by_gds = {lay.gds_layer: lay.name for lay in tech.layers}
    name_of = layer_name or (lambda e: by_gds.get(e.layer) if e.datatype == 0 else None)
    pins: list[Pin] = []
    if pin_rects is None:
        pin_layers = [(lay.gds_layer, tech.label_datatype) for lay in tech.layers]
        found = gdsread.pin_shapes(flat, pin_layers)
        for name in pin_names:
            rows = found.get(name)
            if not rows:
                raise LibraryBuildError(f"{src.name}: no shape labelled {name} on a pin layer")
            pins.append(
                Pin(
                    name=name,
                    shapes=[
                        LayerRect(layer=by_gds[lay], rect=Rect(x1=a, y1=b, x2=c, y2=d))
                        for lay, _dt, a, b, c, d in rows
                    ],
                )
            )
    else:
        for name in pin_names:
            rows2 = pin_rects.get(name)
            if not rows2:
                raise LibraryBuildError(f"{src.name}: no shape found for the pin {name}")
            pins.append(
                Pin(
                    name=name,
                    shapes=[
                        LayerRect(layer=lay, rect=Rect(x1=a + mx, y1=b + my, x2=c + mx, y2=d + my))
                        for lay, a, b, c, d in rows2
                    ],
                )
            )
    obstructions: list[LayerRect] = []
    pin_boxes = [(lr.layer, lr.rect) for p in pins for lr in p.shapes]
    for e in shapes:
        lname = name_of(e)
        if lname is None:
            continue
        ex1, ey1, ex2, ey2 = e.bbox()
        # a piece inside a pin shape (a via landing pad, a part of the same wire) is the pin
        if any(
            ln == lname and r.x1 <= ex1 and r.y1 <= ey1 and ex2 <= r.x2 and ey2 <= r.y2
            for ln, r in pin_boxes
        ):
            continue
        obstructions.append(LayerRect(layer=lname, rect=Rect(x1=ex1, y1=ey1, x2=ex2, y2=ey2)))
    drop = {(lay.gds_layer, tech.label_datatype) for lay in tech.layers}
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        gdsread.write_cell(gds.units, flat, out, top, keep_texts=False, drop=drop)
    except (GdsLibError, OSError) as exc:
        raise LibraryBuildError(f"cannot write {out}: {exc}") from exc
    return CellGeometry(width, height, pins, obstructions, out)


@dataclass
class LibraryCell:
    """One distinct device cell of a library to write: its geometry and the device it holds."""

    block: str
    geometry: CellGeometry
    model: str
    params: dict[str, Any]
    instances: list[tuple[str, dict[str, str]]]  # (instance name, pin -> net)
    unlaid: Sequence[str] = ()
    #: the cell's pins in subcircuit port order when they differ from the library's `pin_order`
    #: (a cell with the source tied to the bulk has no `B`)
    pin_order: Sequence[str] | None = None


def write_device_library(
    cells: Sequence[LibraryCell],
    run: Path,
    *,
    producer: str,
    pdk: str,
    cell: str,
    ports: Sequence[str],
    tech: Tech,
    source_text: str,
    lvs_text: str,
    pin_order: Sequence[str] = ("D", "G", "S", "B"),
    generator: str | None = None,
) -> tuple[DeviceLibrary, list[str]]:
    """Write the device library (`devices.gds`, `devices_pins.gds`, `problem.json`, netlists,
    `devices_preview.gds`, `device_lib.json`) through `DeviceLibraryBuilder`. The preview puts
    every instance side by side in the cell `<cell>_devices`."""
    lb = DeviceLibraryBuilder(
        producer=producer, pdk=pdk, cell=cell, tech=tech, ports=list(ports),
        dbu_per_um=tech.dbu_per_um, generator=generator,
    )  # fmt: skip
    for c in cells:
        geo = c.geometry
        lb.add_cell(
            CellEntry(
                block=c.block, cell=c.block, width=geo.width, height=geo.height, pins=geo.pins,
                obstructions=geo.obstructions, pin_order=list(c.pin_order or pin_order),
                model=c.model,
                params=dict(c.params), unlaid=list(c.unlaid),
            )
        )  # fmt: skip
    for c in cells:
        for name, nets in c.instances:
            lb.add_instance(InstanceEntry(name=name, block=c.block, nets=dict(nets)))
    lib, msgs = lb.write(
        run, netlist=source_text, netlist_lvs=lvs_text, gds_files=[c.geometry.gds for c in cells]
    )
    try:
        add_row_top(
            run / (lib.pin_gds or "devices.gds"), run / "devices_preview.gds", f"{cell}_devices",
            [(c.block, c.geometry.width, c.geometry.height) for c in cells for _ in c.instances],
            tech.to_dbu(1.0),
        )  # fmt: skip
    except (OSError, GdsLibError) as exc:
        msgs.append(f"no device preview: {exc}")
    else:
        lib.preview = "devices_preview.gds"
        lib.save(run)
    return lib, msgs


def lvs_devices(lvs_text: str) -> dict[str, Any]:
    """The devices of an LVS netlist (its first subcircuit, else the file) by lower-case name."""
    lvs: Netlist = parse_spice(lvs_text)
    return {d.name.lower(): d for d in (lvs.subckts[0] if lvs.subckts else lvs).devices}
