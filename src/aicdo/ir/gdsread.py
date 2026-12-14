"""Tool-free GDSII reading and flattening: what a device library needs of a generator's cell.

A generator (BAG) writes a hierarchical GDS: the cell is made of sub-cells placed with rotations
and mirrors. A device library wants one flat cell per device (`ir/gdsbbox.py` rejects references)
and the pin shapes (a polygon and a label on the pin layer). This module reads the stream into
elements, flattens a cell, writes it back as one flat cell and lists the labelled shapes of a
layer, all in plain Python so a backend does not need KLayout for it.

Supported: BOUNDARY, PATH, BOX, TEXT, SREF and AREF with reflection, rotation and magnification.
Rotations that are not multiples of 90 degrees, and magnifications that make a point leave the
integer grid, are rounded to the grid.
"""

from __future__ import annotations

import math
import struct
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from aicdo.ir.gdslib import GdsLibError, _structures, _write

_BOUNDARY, _PATH, _TEXT, _SREF, _AREF, _BOX = 0x08, 0x09, 0x0C, 0x0A, 0x0B, 0x2D
_ENDEL, _LAYER, _DATATYPE, _XY, _SNAME, _STRING = 0x11, 0x0D, 0x0E, 0x10, 0x12, 0x19
_TEXTTYPE, _WIDTH, _STRANS, _MAG, _ANGLE, _COLROW = 0x16, 0x0F, 0x1A, 0x1B, 0x1C, 0x13
_BOXTYPE, _PATHTYPE, _STRNAME, _UNITS = 0x2E, 0x21, 0x06, 0x03

Point = tuple[int, int]


@dataclass
class Element:
    """One shape or reference of a cell, in the cell's dbu."""

    kind: str  # "boundary" | "path" | "text" | "sref" | "aref"
    layer: int = 0
    datatype: int = 0  # datatype, texttype or boxtype
    xy: list[Point] = field(default_factory=list)
    width: int = 0  # paths
    pathtype: int = 0
    text: str = ""
    sname: str = ""  # references
    reflect: bool = False
    mag: float = 1.0
    angle: float = 0.0
    cols: int = 1
    rows: int = 1

    def bbox(self) -> tuple[int, int, int, int]:
        xs, ys = [p[0] for p in self.xy], [p[1] for p in self.xy]
        pad = self.width // 2 if self.kind == "path" else 0
        return min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad


@dataclass
class GdsFile:
    cells: dict[str, list[Element]]
    units: bytes  # the UNITS record body (user unit per dbu, metres per dbu)

    def dbu_per_um(self) -> float:
        """Database units per micrometre (1000 for the usual 1 nm unit; 1000 when absent)."""
        return 1e-6 / _real8(self.units[8:16]) if len(self.units) >= 16 else 1000.0

    def roots(self) -> list[str]:
        """Cells nothing else references, in file order."""
        used = {e.sname for els in self.cells.values() for e in els if e.sname}
        return [n for n in self.cells if n not in used]


def _real8(b: bytes) -> float:
    sign = -1.0 if b[0] & 0x80 else 1.0
    exp = (b[0] & 0x7F) - 64
    mant = int.from_bytes(b[1:8], "big") / float(1 << 56)
    return sign * mant * (16.0**exp)


def read_gds(path: str | Path) -> GdsFile:
    """Parse a GDS stream into `GdsFile`. Raises `GdsLibError` for a corrupt file."""
    try:
        head, raw = _structures(Path(path))
    except OSError as exc:
        raise GdsLibError(f"cannot read {path}: {exc}") from exc
    units = next((b for rt, _dt, b in head if rt == _UNITS), b"")
    cells: dict[str, list[Element]] = {}
    for name, recs in raw.items():
        els: list[Element] = []
        cur: Element | None = None
        for rt, _dt, body in recs:
            if rt in (_BOUNDARY, _PATH, _TEXT, _SREF, _AREF, _BOX):
                kind = {_BOUNDARY: "boundary", _PATH: "path", _TEXT: "text", _SREF: "sref",
                        _AREF: "aref", _BOX: "boundary"}[rt]  # fmt: skip
                cur = Element(kind)
            elif cur is None:
                continue
            elif rt == _LAYER:
                cur.layer = struct.unpack(">h", body[:2])[0]
            elif rt in (_DATATYPE, _TEXTTYPE, _BOXTYPE):
                cur.datatype = struct.unpack(">h", body[:2])[0]
            elif rt == _WIDTH:
                cur.width = abs(struct.unpack(">i", body[:4])[0])
            elif rt == _PATHTYPE:
                cur.pathtype = struct.unpack(">h", body[:2])[0]
            elif rt == _XY:
                pts = struct.unpack(f">{len(body) // 4}i", body)
                cur.xy = list(zip(pts[0::2], pts[1::2], strict=False))
            elif rt == _STRING:
                cur.text = body.rstrip(b"\0").decode("ascii", "replace")
            elif rt == _SNAME:
                cur.sname = body.rstrip(b"\0").decode("ascii", "replace")
            elif rt == _STRANS:
                cur.reflect = bool(struct.unpack(">H", body[:2])[0] & 0x8000)
            elif rt == _MAG:
                cur.mag = _real8(body[:8])
            elif rt == _ANGLE:
                cur.angle = _real8(body[:8])
            elif rt == _COLROW:
                cur.cols, cur.rows = struct.unpack(">hh", body[:4])
            elif rt == _ENDEL:
                els.append(cur)
                cur = None
        cells[name] = els
    return GdsFile(cells=cells, units=units)


def _apply(p: Point, ref: Element, origin: Point) -> Point:
    x, y = float(p[0]), float(p[1])
    if ref.reflect:
        y = -y
    x, y = x * ref.mag, y * ref.mag
    if ref.angle:
        a = math.radians(ref.angle)
        x, y = x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)
    return round(x) + origin[0], round(y) + origin[1]


def _origins(ref: Element) -> list[Point]:
    if ref.kind == "sref":
        return [ref.xy[0]]
    (x0, y0), (x1, y1), (x2, y2) = ref.xy[:3]
    cols, rows = max(ref.cols, 1), max(ref.rows, 1)
    out: list[Point] = []
    for r in range(rows):
        for c in range(cols):
            out.append(
                (
                    round(x0 + c * (x1 - x0) / cols + r * (x2 - x0) / rows),
                    round(y0 + c * (y1 - y0) / cols + r * (y2 - y0) / rows),
                )
            )
    return out


def flatten(gds: GdsFile, top: str) -> list[Element]:
    """Every shape and text of `top` with all references resolved (boundaries, paths, texts)."""
    if top not in gds.cells:
        raise GdsLibError(f"cell {top!r} not in the GDS (cells: {', '.join(gds.cells)})")

    def walk(name: str, chain: tuple[str, ...]) -> list[Element]:
        if name in chain:
            raise GdsLibError(f"cell {name} references itself")
        out: list[Element] = []
        for el in gds.cells[name]:
            if el.kind in ("sref", "aref"):
                if el.sname not in gds.cells:
                    raise GdsLibError(f"cell {name} references the missing cell {el.sname}")
                sub = walk(el.sname, (*chain, name))
                for org in _origins(el):
                    for s in sub:
                        out.append(
                            Element(
                                s.kind, s.layer, s.datatype,
                                [_apply(p, el, org) for p in s.xy],
                                round(s.width * el.mag), s.pathtype, s.text,
                            )
                        )  # fmt: skip
            else:
                out.append(el)
        return out

    return walk(top, ())


def shifted(elements: Iterable[Element], dx: int, dy: int) -> list[Element]:
    """Copies of `elements` moved by (dx, dy) (references are not expected: flatten first)."""
    return [
        Element(
            e.kind,
            e.layer,
            e.datatype,
            [(x + dx, y + dy) for x, y in e.xy],
            e.width,
            e.pathtype,
            e.text,
            e.sname,
        )
        for e in elements
    ]


def write_cell(
    units: bytes,
    elements: Iterable[Element],
    out: Path,
    name: str,
    keep_texts: bool = True,
    drop: Iterable[tuple[int, int]] = (),
) -> str:
    """Write flat `elements` (boundaries, paths, texts) as the only cell `name` of ``out``;
    ``drop`` lists (layer, datatype) pairs left out. `units` is the UNITS record body of the
    source (`GdsFile.units`). Returns the cell name."""
    skip = set(drop)
    cell = name
    recs: list[tuple[int, int, bytes]] = [
        (0x05, 2, b"\0" * 24),
        (_STRNAME, 6, cell.encode("ascii") + b"\0" * (len(cell) % 2)),
    ]
    for el in elements:
        if (el.layer, el.datatype) in skip:
            continue
        if el.kind == "text":
            if not keep_texts:
                continue
            s = el.text.encode("ascii", "replace")
            s += b"\0" * (len(s) % 2)
            recs += [
                (_TEXT, 0, b""),
                (_LAYER, 2, struct.pack(">h", el.layer)),
                (_TEXTTYPE, 2, struct.pack(">h", el.datatype)),
                (_XY, 3, struct.pack(">ii", *el.xy[0])),
                (_STRING, 6, s),
                (_ENDEL, 0, b""),
            ]
            continue
        flat = [c for p in el.xy for c in p]
        if el.kind == "boundary":
            recs += [
                (_BOUNDARY, 0, b""),
                (_LAYER, 2, struct.pack(">h", el.layer)),
                (_DATATYPE, 2, struct.pack(">h", el.datatype)),
                (_XY, 3, struct.pack(f">{len(flat)}i", *flat)),
                (_ENDEL, 0, b""),
            ]
        else:
            recs += [
                (_PATH, 0, b""),
                (_LAYER, 2, struct.pack(">h", el.layer)),
                (_DATATYPE, 2, struct.pack(">h", el.datatype)),
                (_PATHTYPE, 2, struct.pack(">h", el.pathtype)),
                (_WIDTH, 3, struct.pack(">i", el.width)),
                (_XY, 3, struct.pack(f">{len(flat)}i", *flat)),
                (_ENDEL, 0, b""),
            ]
    recs.append((0x07, 0, b""))
    head = [(0x00, 2, struct.pack(">h", 600)), (0x01, 2, b"\0" * 24), (0x02, 6, b"LIB\0")]
    head.append((_UNITS, 5, units))
    _write(head, {cell: recs}, out)
    return cell


def write_flat(
    src: GdsFile,
    top: str,
    out: Path,
    name: str | None = None,
    keep_texts: bool = True,
    drop: Iterable[tuple[int, int]] = (),
) -> str:
    """Write the flattened `top` as the only cell of ``out`` (see `write_cell`)."""
    return write_cell(src.units, flatten(src, top), out, name or top, keep_texts, drop)


def pin_shapes(
    elements: Iterable[Element], layers: Iterable[tuple[int, int]]
) -> dict[str, list[tuple[int, int, int, int, int, int]]]:
    """Labelled shapes: label text -> [(layer, datatype, x1, y1, x2, y2)] of the boundaries on
    `layers` ((layer, datatype) pairs) that contain a label of that name on the same layer and
    datatype. Boundaries are taken by their bounding box (pins are rectangles)."""
    want = set(layers)
    els = list(elements)
    shapes = [e for e in els if e.kind == "boundary" and (e.layer, e.datatype) in want]
    out: dict[str, list[tuple[int, int, int, int, int, int]]] = {}
    for t in (e for e in els if e.kind == "text" and (e.layer, e.datatype) in want):
        tx, ty = t.xy[0]
        for s in shapes:
            if (s.layer, s.datatype) != (t.layer, t.datatype):
                continue
            x1, y1, x2, y2 = s.bbox()
            if x1 <= tx <= x2 and y1 <= ty <= y2:
                row = (s.layer, s.datatype, x1, y1, x2, y2)
                if row not in out.setdefault(t.text, []):
                    out[t.text].append(row)
    return out
