"""Tool-free GDSII helpers for building a device library: merge cell files, add pin labels.

A device library needs one GDS with a cell per distinct device (``devices.gds``) and the same
cells with a text label on every pin shape (``devices_pins.gds``). Both are plain stream edits, so
any backend that has its cells as GDS files can build them without KLayout.
"""

from __future__ import annotations

import struct
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

_BGNSTR, _ENDSTR, _STRNAME, _ENDLIB = 0x05, 0x07, 0x06, 0x04


class GdsLibError(ValueError):
    pass


@dataclass(frozen=True)
class Label:
    """A text label: layer / datatype (texttype), position in the cell's dbu, string."""

    text: str
    layer: int
    datatype: int
    x: int
    y: int


def _records(data: bytes) -> list[tuple[int, int, bytes]]:
    out: list[tuple[int, int, bytes]] = []
    i = 0
    while i + 4 <= len(data):
        n, rt, dt = struct.unpack_from(">HBB", data, i)
        if n < 4:
            if not any(data[i:]):  # zero padding after ENDLIB (tape blocks, e.g. the IHP cells)
                break
            raise GdsLibError("corrupt GDS record")
        out.append((rt, dt, data[i + 4 : i + n]))
        i += n
    return out


def _rec(rt: int, dt: int, body: bytes = b"") -> bytes:
    return struct.pack(">HBB", len(body) + 4, rt, dt) + body


def _structures(
    path: Path,
) -> tuple[list[tuple[int, int, bytes]], dict[str, list[tuple[int, int, bytes]]]]:
    """(header records before the first structure, {cell name: its records BGNSTR..ENDSTR})."""
    head: list[tuple[int, int, bytes]] = []
    cells: dict[str, list[tuple[int, int, bytes]]] = {}
    cur: list[tuple[int, int, bytes]] | None = None
    name = ""
    for rec in _records(Path(path).read_bytes()):
        rt = rec[0]
        if rt == _BGNSTR:
            cur, name = [rec], ""
        elif cur is not None:
            cur.append(rec)
            if rt == _STRNAME:
                name = rec[2].rstrip(b"\0").decode("ascii", "replace")
            elif rt == _ENDSTR:
                cells.setdefault(name, cur)
                cur = None
        elif rt != _ENDLIB:
            head.append(rec)
    return head, cells


def _write(
    head: list[tuple[int, int, bytes]],
    cells: Mapping[str, list[tuple[int, int, bytes]]],
    out: Path,
) -> None:
    chunks = [_rec(rt, dt, b) for rt, dt, b in head]
    for recs in cells.values():
        chunks += [_rec(rt, dt, b) for rt, dt, b in recs]
    chunks.append(_rec(_ENDLIB, 0))
    Path(out).write_bytes(b"".join(chunks))


def _real8(v: float) -> bytes:
    """A GDSII 8-byte real."""
    if v == 0:
        return bytes(8)
    exp = 0
    while v >= 1:
        v /= 16
        exp += 1
    while v < 1 / 16:
        v *= 16
        exp -= 1
    return bytes([exp + 64]) + int(v * (1 << 56)).to_bytes(7, "big")


def merge_gds(sources: Iterable[Path], out: Path, dbu_per_um: int | None = None) -> list[str]:
    """One GDS with every cell of ``sources`` (the first of a name wins; the library header is
    the first file's). With ``dbu_per_um`` the UNITS record is rewritten to the usual
    (1/dbu_per_um user units = micrometres, dbu in metres): some writers (ALIGN) declare the user
    unit as one metre, which readers that scale by the first value take literally. Returns the
    cell names."""
    head: list[tuple[int, int, bytes]] | None = None
    cells: dict[str, list[tuple[int, int, bytes]]] = {}
    for src in sources:
        h, c = _structures(Path(src))
        head = head if head is not None else h
        for n, recs in c.items():
            cells.setdefault(n, recs)
    if head is None or not cells:
        raise GdsLibError("no GDS cells to merge")
    if dbu_per_um:
        units = _real8(1 / dbu_per_um) + _real8(1e-6 / dbu_per_um)
        head = [(rt, dt, units if rt == 0x03 else b) for rt, dt, b in head]
    _write(head, cells, Path(out))
    return list(cells)


def cell_names(path: Path) -> list[str]:
    """The names of the cells a GDS file holds."""
    return list(_structures(Path(path))[1])


def add_labels(src: Path, out: Path, labels: Mapping[str, list[Label]]) -> int:
    """Copy ``src`` to ``out`` with the given text labels added to their cells (cell name ->
    labels). Raises `GdsLibError` for a cell the file lacks. Returns the number of labels."""
    head, cells = _structures(Path(src))
    missing = [c for c in labels if c not in cells]
    if missing:
        raise GdsLibError(f"device cell {missing[0]!r} not in {src}")
    n = 0
    new: dict[str, list[tuple[int, int, bytes]]] = {}
    for name, recs in cells.items():
        extra: list[tuple[int, int, bytes]] = []
        for lb in labels.get(name, []):
            s = lb.text.encode("ascii", "replace")
            s += b"\0" * (len(s) % 2)
            extra += [
                (0x0C, 0, b""),
                (0x0D, 2, struct.pack(">h", lb.layer)),
                (0x16, 2, struct.pack(">h", lb.datatype)),
                (0x10, 3, struct.pack(">ii", lb.x, lb.y)),
                (0x19, 6, s),
                (0x11, 0, b""),
            ]
            n += 1
        new[name] = [*recs[:-1], *extra, recs[-1]]
    _write(head, new, Path(out))
    return n


def add_boundaries(
    src: Path, out: Path, boxes: Mapping[str, tuple[int, int, int, int, int, int]]
) -> int:
    """Copy ``src`` to ``out`` with one rectangle per listed cell: ``cell -> (layer, datatype,
    x1, y1, x2, y2)`` (the placement boundary a consumer reads the cell's outline from). Cells
    that already draw that layer / datatype are left alone. Returns the number added."""
    head, cells = _structures(Path(src))
    missing = [c for c in boxes if c not in cells]
    if missing:
        raise GdsLibError(f"device cell {missing[0]!r} not in {src}")
    n = 0
    new: dict[str, list[tuple[int, int, bytes]]] = {}
    for name, recs in cells.items():
        box = boxes.get(name)
        if box is None:
            new[name] = recs
            continue
        layer, dt, x1, y1, x2, y2 = box
        extra = [
            (0x08, 0, b""),
            (0x0D, 2, struct.pack(">h", layer)),
            (0x0E, 2, struct.pack(">h", dt)),
            (0x10, 3, struct.pack(">10i", x1, y1, x2, y1, x2, y2, x1, y2, x1, y1)),
            (0x11, 0, b""),
        ]
        n += 1
        new[name] = [*recs[:-1], *extra, recs[-1]]
    _write(head, new, Path(out))
    return n


def add_placed_top(
    src: Path, out: Path, top: str, placements: Sequence[tuple[str, int, int]]
) -> int:
    """Copy ``src`` to ``out`` with a new cell ``top`` that places the device cells at the given
    (name, x, y) origins in dbu (no rotation), e.g. cells abutting at their boxes. Returns the
    number placed."""
    head, existing = _structures(Path(src))
    missing = [n for n, _x, _y in placements if n not in existing]
    if missing:
        raise GdsLibError(f"device cell {missing[0]!r} not in {src}")
    name = top.encode("ascii") + b"\0" * (len(top) % 2)
    recs: list[tuple[int, int, bytes]] = [(0x05, 2, b"\0" * 24), (_STRNAME, 6, name)]
    for cname, x, y in placements:
        s = cname.encode("ascii") + b"\0" * (len(cname) % 2)
        recs += [
            (0x0A, 0, b""),
            (0x12, 6, s),
            (0x10, 3, struct.pack(">ii", x, y)),
            (0x11, 0, b""),
        ]
    recs.append((_ENDSTR, 0, b""))
    _write(head, {**existing, top: recs}, Path(out))
    return len(placements)


def add_row_top(
    src: Path, out: Path, top: str, cells: Sequence[tuple[str, int, int]], gap: int
) -> int:
    """Copy ``src`` to ``out`` with a new cell ``top`` that places each of ``cells`` (name, width,
    height in dbu, the cell's box from its origin) once in a row, ``gap`` dbu apart, bottoms
    aligned: the preview of a device library, cells side by side. Returns the number placed."""
    head, existing = _structures(Path(src))
    missing = [n for n, _w, _h in cells if n not in existing]
    if missing:
        raise GdsLibError(f"device cell {missing[0]!r} not in {src}")
    name = top.encode("ascii") + b"\0" * (len(top) % 2)
    recs: list[tuple[int, int, bytes]] = [(0x05, 2, b"\0" * 24), (_STRNAME, 6, name)]
    x = 0
    for cname, width, _h in cells:
        s = cname.encode("ascii") + b"\0" * (len(cname) % 2)
        recs += [
            (0x0A, 0, b""),
            (0x12, 6, s),
            (0x10, 3, struct.pack(">ii", x, 0)),
            (0x11, 0, b""),
        ]
        x += width + gap
    recs.append((_ENDSTR, 0, b""))
    _write(head, {**existing, top: recs}, Path(out))
    return len(cells)
