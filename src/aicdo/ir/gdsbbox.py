"""Bounding boxes of the cells of a flat GDS file (no external tool needed).

Only what the device-library handoff needs: the box of the drawn shapes (boundaries, paths,
boxes; texts are ignored) of a cell, in database units. Cells with references are rejected
(device cells of a library are flat).
"""

from __future__ import annotations

import struct
from pathlib import Path


class GdsError(ValueError):
    pass


_BOUNDARY, _PATH, _BOX, _SREF, _AREF = 0x08, 0x09, 0x2D, 0x0A, 0x0B
_BGNSTR, _ENDSTR, _STRNAME, _ENDEL, _XY, _WIDTH = 0x05, 0x07, 0x06, 0x11, 0x10, 0x0F


def _records(data: bytes):  # type: ignore[no-untyped-def]
    i = 0
    while i + 4 <= len(data):
        n, rt = struct.unpack_from(">HB", data, i)
        if n < 4:
            if not any(data[i:]):  # zero padding after ENDLIB (tape blocks, e.g. the IHP cells)
                return
            raise GdsError("corrupt GDS record")
        yield rt, data[i + 4 : i + n]
        i += n


def cell_bboxes(path: str | Path) -> dict[str, tuple[int, int, int, int]]:
    """Cell name -> (x1, y1, x2, y2) of its drawn shapes, in dbu of the file."""
    out: dict[str, tuple[int, int, int, int]] = {}
    name = ""
    box: list[int] | None = None
    el = 0
    width = 0
    for rt, body in _records(Path(path).read_bytes()):
        if rt == _BGNSTR:
            box = None
        elif rt == _STRNAME:
            name = body.rstrip(b"\0").decode("ascii", "replace")
        elif rt in (_SREF, _AREF):
            raise GdsError(f"cell {name} has references (hierarchical GDS)")
        elif rt in (_BOUNDARY, _PATH, _BOX):
            el, width = rt, 0
        elif rt == _WIDTH:
            width = abs(struct.unpack(">i", body[:4])[0])
        elif rt == _XY and el:
            pts = struct.unpack(f">{len(body) // 4}i", body)
            xs, ys = pts[0::2], pts[1::2]
            pad = width // 2 if el == _PATH else 0
            b = [min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad]
            box = b if box is None else [
                min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3])
            ]  # fmt: skip
        elif rt == _ENDEL:
            el = 0
        elif rt == _ENDSTR and box is not None:
            out[name] = (box[0], box[1], box[2], box[3])
    return out
