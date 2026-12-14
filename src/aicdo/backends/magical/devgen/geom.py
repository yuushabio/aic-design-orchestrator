# ruff: noqa: UP031, E501, SIM115
"""Rectilinear layout containers and a minimal GDSII writer for the device generator.

MAGICAL's original generator builds `gdspy` cells (and needs MAGICAL's Python 3.8 venv). This fork
keeps the same construction but works on integer-nm rectangles, so it runs in any interpreter and
needs no GDS library: the writer below emits the rectangles as GDSII boundaries (1 nm database
unit). `Pin` is the port of MAGICAL's `Pin.py` (a named list of layer shapes).
"""

from __future__ import annotations

import math
import struct
from collections.abc import Iterable

from .rules import LAYERS

Box = tuple[int, int, int, int]  # x1, y1, x2, y2 (nm)


class Pin:
    """A pin of the device: a name and its shapes (`(layer name, x1, y1, x2, y2)`), nm."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.shapes: list[tuple[str, int, int, int, int]] = []

    def add_shape(self, layer: str, box: Box) -> None:
        self.shapes.append((layer, box[0], box[1], box[2], box[3]))

    def bbox(self) -> Box:
        return union_box([s[1:] for s in self.shapes])

    def translate(self, dx: int, dy: int) -> None:
        self.shapes = [(ly, a + dx, b + dy, c + dx, d + dy) for ly, a, b, c, d in self.shapes]


def union_box(boxes: Iterable[Box]) -> Box:
    bs = list(boxes)
    if not bs:
        raise ValueError("no shapes")
    return (
        min(b[0] for b in bs),
        min(b[1] for b in bs),
        max(b[2] for b in bs),
        max(b[3] for b in bs),
    )


class Cell:
    """A flat GDS cell of rectangles."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.shapes: list[tuple[str, int, int, int, int]] = []

    def add(self, layer: str, box: Box) -> None:
        if layer not in LAYERS:
            raise KeyError("unknown layer %r" % layer)
        if box[0] >= box[2] or box[1] >= box[3]:
            raise ValueError("empty %s rectangle %r in cell %s" % (layer, box, self.name))
        self.shapes.append((layer, box[0], box[1], box[2], box[3]))

    def boxes(self, layer: str) -> list[Box]:
        return [(a, b, c, d) for ly, a, b, c, d in self.shapes if ly == layer]

    def bbox(self, layers: Iterable[str] | None = None) -> Box:
        want = set(layers) if layers is not None else None
        return union_box(
            (a, b, c, d) for ly, a, b, c, d in self.shapes if want is None or ly in want
        )

    def translate(self, dx: int, dy: int) -> None:
        self.shapes = [(ly, a + dx, b + dy, c + dx, d + dy) for ly, a, b, c, d in self.shapes]


# ---------------------------------------------------------------------------------------------
# GDSII
# ---------------------------------------------------------------------------------------------


def _real8(v: float) -> bytes:
    """GDSII 8-byte real (excess-64, base 16)."""
    if v == 0:
        return b"\x00" * 8
    sign = 0x80 if v < 0 else 0
    v = abs(v)
    exp = 0
    while v >= 1.0:
        v /= 16.0
        exp += 1
    while v < 1.0 / 16.0:
        v *= 16.0
        exp -= 1
    mant = int(v * (1 << 56))
    return bytes([sign | (exp + 64)]) + mant.to_bytes(7, "big")


def _rec(kind: int, dtype: int, payload: bytes = b"") -> bytes:
    if len(payload) % 2:
        payload += b"\x00"
    return struct.pack(">HBB", len(payload) + 4, kind, dtype) + payload


def _str(kind: int, s: str) -> bytes:
    return _rec(kind, 6, s.encode("ascii"))


_DATE = struct.pack(">12h", 2026, 1, 1, 0, 0, 0, 2026, 1, 1, 0, 0, 0)


def write_gds(path: str, cells: list[Cell], libname: str = "aicdo_magical_devgen") -> None:
    """Write the cells (rectangles only, 1 nm dbu) to a GDSII file."""
    out = [_rec(0x00, 2, struct.pack(">h", 600)), _rec(0x01, 2, _DATE), _str(0x02, libname)]
    out.append(_rec(0x03, 5, _real8(1e-3) + _real8(1e-9)))
    for cell in cells:
        out.append(_rec(0x05, 2, _DATE))
        out.append(_str(0x06, cell.name))
        for ly, x1, y1, x2, y2 in cell.shapes:
            layer, datatype = LAYERS[ly]
            out.append(_rec(0x08, 0))
            out.append(_rec(0x0D, 2, struct.pack(">h", layer)))
            out.append(_rec(0x0E, 2, struct.pack(">h", datatype)))
            xy = (x1, y1, x2, y1, x2, y2, x1, y2, x1, y1)
            out.append(_rec(0x10, 3, struct.pack(">10i", *xy)))
            out.append(_rec(0x11, 0))
        out.append(_rec(0x07, 0))
    out.append(_rec(0x04, 0))
    with open(path, "wb") as f:
        f.write(b"".join(out))


def read_gds(path: str) -> dict[str, list[tuple[int, int, int, int, int, int]]]:
    """Read back what `write_gds` wrote: cell -> [(layer, datatype, x1, y1, x2, y2)]."""
    data = open(path, "rb").read()
    cells: dict[str, list[tuple[int, int, int, int, int, int]]] = {}
    name = ""
    layer = dtype = 0
    pos = 0
    while pos < len(data):
        size, kind, _dt = struct.unpack_from(">HBB", data, pos)
        body = data[pos + 4 : pos + size]
        pos += size
        if kind == 0x06:
            name = body.rstrip(b"\x00").decode("ascii")
            cells[name] = []
        elif kind == 0x0D:
            layer = struct.unpack(">h", body)[0]
        elif kind == 0x0E:
            dtype = struct.unpack(">h", body)[0]
        elif kind == 0x10:
            xy = struct.unpack(">%di" % (len(body) // 4), body)
            xs, ys = xy[0::2], xy[1::2]
            cells[name].append((layer, dtype, min(xs), min(ys), max(xs), max(ys)))
    return cells


def ceil_div(a: int, b: int) -> int:
    return int(math.ceil(a / float(b)))
