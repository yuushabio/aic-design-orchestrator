"""`aicl.placement/1` of the headless worker <-> aicdo's neutral `Placement`.

The worker names orientations ``R0 R90 R0_MX R0_MY R0_MX_MY R90_MX R90_MY R90_MX_MY``; aicdo's
IR uses ``R0 R90 R180 R270 MX MY MXR90 MYR90`` (the GDS transforms, see `ir.physical`). The
mapping below was measured, not assumed (tests/integration/test_analace_kernel.py,
``test_orientation_mapping``): an abstract cell with an asymmetric shape was placed in every
orientation, exported to GDS, and compared with `transform_rect` of each aicdo orientation.
The rotation sense differs from GDS: the worker's ``R90`` is a clockwise turn (aicdo ``R270``).
``X_MX`` / ``X_MY`` mirror the turned cell about the x / y axis. Positions are the lower-left of
the cell box (as ``design.cells`` reports it) after the orientation, the same as aicdo's.

Pure functions, no I/O.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from aicdo.backends.aicl import placement as editor_placement
from aicdo.backends.aicl.placement import AiclPlacementError, CellRow
from aicdo.ir.physical import Placement, PlacementSymmetry

BACKEND = "analace-kernel"
SCHEMA = editor_placement.SCHEMA

#: worker orientation -> aicdo orientation (measured)
TO_AICDO: dict[str, str] = {
    "R0": "R0",
    "R90": "R270",
    "R0_MX": "MX",
    "R0_MY": "MY",
    "R0_MX_MY": "R180",
    "R90_MX": "MXR90",
    "R90_MY": "MYR90",
    "R90_MX_MY": "R90",
}
TO_WORKER: dict[str, str] = {v: k for k, v in TO_AICDO.items()}


def to_aicdo(orient: str) -> str:
    try:
        return TO_AICDO[orient]
    except KeyError:
        raise AiclPlacementError(f"unknown worker orientation {orient!r}") from None


def to_worker(orient: str) -> str:
    try:
        return TO_WORKER[orient]
    except KeyError:
        raise AiclPlacementError(f"orientation {orient!r} has no worker equivalent") from None


def rows_from_cells(cells: list[dict[str, Any]]) -> list[CellRow]:
    """`CellRow`s (um, aicdo orientation) of ``design.cells`` / ``place`` replies."""
    return [
        CellRow(
            str(c["name"]), str(c.get("kind", "")), float(c["x"]), float(c["y"]),
            float(c["w"]), float(c["h"]), to_aicdo(str(c.get("orient", "R0"))),
        )
        for c in cells
    ]  # fmt: skip


def from_export(
    data: dict[str, Any], devices: list[str] | None = None, pdk: str | None = None
) -> Placement:
    """`Placement` (source backend ``analace-kernel``) of a ``placement.export`` reply.

    A cell that holds several netlist devices (``XM1_XM2``) stays one entry marked unresolved:
    the worker has no ``split`` after the build, so the per-device positions are not known (build
    with ``split_structures=true`` for one cell per device).
    """
    converted = dict(data)
    converted["instances"] = [
        {**i, "orient": to_aicdo(str(i.get("orient", "R0")))} for i in data.get("instances", [])
    ]
    insts = data.get("instances", [])
    if insts and "bbox" not in converted:  # the worker's export has no bbox: from the boxes
        converted["bbox"] = [
            min(int(i["x"]) for i in insts),
            min(int(i["y"]) for i in insts),
            max(int(i["x"]) + int(i["w"]) for i in insts),
            max(int(i["y"]) + int(i["h"]) for i in insts),
        ]
    return editor_placement.from_export(converted, devices, None, pdk, backend=BACKEND)


_GEOMETRY = {"x", "y", "w", "h"}


def slim_reply(value: Any) -> Any:
    """A worker reply without its bulky per-cell geometry: a list of boxes (dicts with x, y, w, h)
    becomes ``{"count": n}``; everything else stays (units, graphs, symmetry, timings)."""
    if isinstance(value, dict):
        return {k: slim_reply(v) for k, v in value.items()}
    if isinstance(value, list):
        if value and all(isinstance(v, dict) and v.keys() >= _GEOMETRY for v in value):
            return {"count": len(value)}
        return [slim_reply(v) for v in value]
    return value


def _pairs(raw: Any) -> list[tuple[str, str]]:
    """Name pairs as ``[a, b]`` or ``{"left": a, "right": b}`` entries."""
    out: list[tuple[str, str]] = []
    for p in raw or []:
        if isinstance(p, dict):
            out.append((str(p["left"]), str(p["right"])))
        else:
            a, b = p
            out.append((str(a), str(b)))
    return out


def symmetry_from_reply(raw: Any) -> PlacementSymmetry | None:
    """The placer's published symmetry (the ``symmetry`` of a ``place`` reply: a level's axis,
    mirrored/axis cells and nets, as the kernel's `LevelSymmetry` serialises it) as the neutral
    `PlacementSymmetry` a router is given. Only the top level counts (names of the placed cells);
    sub-levels are in their own cell's frame. None when the reply has none or it is unreadable."""
    if not isinstance(raw, dict):
        return None
    try:
        axis = raw.get("axis") or {}
        pos = axis.get("position")
        sym = PlacementSymmetry(
            axis_orientation=axis.get("orientation") or "vertical",
            axis_um=None if pos is None else float(pos),
            device_pairs=_pairs(raw.get("device_pairs")),
            self_devices=[str(d) for d in raw.get("self_devices") or []],
            net_pairs=_pairs(raw.get("net_pairs")),
            self_nets=[str(n) for n in raw.get("self_nets") or []],
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    if raw.get("sub_levels"):
        sym.notes.append(f"{len(raw['sub_levels'])} sub-level symmetry entr(ies) not carried")
    return sym


def apply_payload(rows: Sequence[tuple[str, int, int, str]], dbu_per_um: int) -> dict[str, Any]:
    """The ``placement`` of ``placement.apply`` for ``rows`` (cell, x, y, aicdo orient)."""
    return {
        "schema": SCHEMA,
        "dbu_um": 1.0 / dbu_per_um,
        "instances": [
            {"name": n, "x": int(x), "y": int(y), "orient": to_worker(o)} for n, x, y, o in rows
        ],
    }
