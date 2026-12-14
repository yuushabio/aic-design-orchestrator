"""`ir/gdsread.py`: tool-free GDS reading, flattening, flat writing and pin shapes."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from aicdo.ir import gdsread
from aicdo.ir.gdslib import GdsLibError, _real8, _rec, add_placed_top, add_row_top


def _poly(layer: int, dt: int, x1: int, y1: int, x2: int, y2: int) -> bytes:
    xy = struct.pack(">10i", x1, y1, x2, y1, x2, y2, x1, y2, x1, y1)
    return (
        _rec(0x08, 0) + _rec(0x0D, 2, struct.pack(">h", layer))
        + _rec(0x0E, 2, struct.pack(">h", dt)) + _rec(0x10, 3, xy) + _rec(0x11, 0)
    )  # fmt: skip


def _text(layer: int, dt: int, x: int, y: int, s: str) -> bytes:
    body = s.encode() + b"\0" * (len(s) % 2)
    return (
        _rec(0x0C, 0) + _rec(0x0D, 2, struct.pack(">h", layer))
        + _rec(0x16, 2, struct.pack(">h", dt)) + _rec(0x10, 3, struct.pack(">ii", x, y))
        + _rec(0x19, 6, body) + _rec(0x11, 0)
    )  # fmt: skip


def _sref(name: str, x: int, y: int, reflect: bool = False, angle: float = 0.0) -> bytes:
    out = _rec(0x0A, 0) + _rec(0x12, 6, name.encode() + b"\0" * (len(name) % 2))
    if reflect or angle:
        out += _rec(0x1A, 1, struct.pack(">H", 0x8000 if reflect else 0))
        if angle:
            out += _rec(0x1C, 5, _real8(angle))
    return out + _rec(0x10, 3, struct.pack(">ii", x, y)) + _rec(0x11, 0)


def _aref(name: str, cols: int, rows: int, pts: tuple[int, ...]) -> bytes:
    return (
        _rec(0x0B, 0) + _rec(0x12, 6, name.encode() + b"\0" * (len(name) % 2))
        + _rec(0x13, 2, struct.pack(">hh", cols, rows)) + _rec(0x10, 3, struct.pack(">6i", *pts))
        + _rec(0x11, 0)
    )  # fmt: skip


def _cell(name: str, body: bytes) -> bytes:
    return _rec(0x05, 2, b"\0" * 24) + _rec(0x06, 6, name.encode() + b"\0" * (len(name) % 2)) \
        + body + _rec(0x07, 0)  # fmt: skip


def write(path: Path, cells: dict[str, bytes]) -> Path:
    head = (
        _rec(0x00, 2, struct.pack(">h", 600)) + _rec(0x01, 2, b"\0" * 24)
        + _rec(0x02, 6, b"LIB\0") + _rec(0x03, 5, _real8(0.001) + _real8(1e-9))
    )  # fmt: skip
    path.write_bytes(head + b"".join(_cell(n, b) for n, b in cells.items()) + _rec(0x04, 0))
    return path


def test_read_and_roots(tmp_path: Path) -> None:
    f = write(tmp_path / "a.gds", {"sub": _poly(8, 0, 0, 0, 100, 50), "top": _sref("sub", 10, 20)})
    g = gdsread.read_gds(f)
    assert g.roots() == ["top"] and g.dbu_per_um() == pytest.approx(1000.0)
    assert [(e.kind, e.layer, e.datatype) for e in g.cells["sub"]] == [("boundary", 8, 0)]
    assert g.cells["sub"][0].bbox() == (0, 0, 100, 50)


def test_flatten_translates_mirrors_and_rotates(tmp_path: Path) -> None:
    body = _sref("sub", 10, 20) + _sref("sub", 0, 0, reflect=True) + _sref("sub", 0, 0, angle=90.0)
    g = gdsread.read_gds(
        write(tmp_path / "a.gds", {"sub": _poly(8, 0, 0, 0, 100, 50), "top": body})
    )
    boxes = [e.bbox() for e in gdsread.flatten(g, "top")]
    assert boxes == [
        (10, 20, 110, 70),  # translated
        (0, -50, 100, 0),  # reflected about the x axis
        (-50, 0, 0, 100),  # rotated 90 degrees counter-clockwise
    ]


def test_flatten_aref_and_nesting(tmp_path: Path) -> None:
    cells = {
        "leaf": _poly(8, 0, 0, 0, 10, 10),
        "mid": _aref("leaf", 3, 2, (0, 0, 60, 0, 0, 40)),  # pitch 20 in x, 20 in y
        "top": _sref("mid", 100, 100),
    }
    g = gdsread.read_gds(write(tmp_path / "a.gds", cells))
    boxes = sorted(e.bbox()[:2] for e in gdsread.flatten(g, "top"))
    assert boxes == sorted((100 + 20 * c, 100 + 20 * r) for r in range(2) for c in range(3))


def test_flatten_errors(tmp_path: Path) -> None:
    g = gdsread.read_gds(write(tmp_path / "a.gds", {"top": _sref("ghost", 0, 0)}))
    with pytest.raises(GdsLibError, match="missing cell ghost"):
        gdsread.flatten(g, "top")
    with pytest.raises(GdsLibError, match="not in the GDS"):
        gdsread.flatten(g, "nope")
    loop = gdsread.read_gds(write(tmp_path / "b.gds", {"a": _sref("a", 0, 0)}))
    with pytest.raises(GdsLibError, match="references itself"):
        gdsread.flatten(loop, "a")


def test_write_flat_drops_and_shifts(tmp_path: Path) -> None:
    body = _sref("sub", 0, 0) + _text(8, 25, 5, 5, "A")
    src = write(
        tmp_path / "a.gds",
        {"sub": _poly(8, 0, 0, 0, 100, 50) + _poly(8, 25, 0, 0, 100, 50), "top": body},
    )
    g = gdsread.read_gds(src)
    out = tmp_path / "flat.gds"
    gdsread.write_cell(
        g.units, gdsread.shifted(gdsread.flatten(g, "top"), 7, 9), out, "flat",
        keep_texts=False, drop=[(8, 25)],
    )  # fmt: skip
    f = gdsread.read_gds(out)
    assert list(f.cells) == ["flat"] and f.dbu_per_um() == pytest.approx(1000.0)
    assert [(e.kind, e.layer, e.datatype, e.bbox()) for e in f.cells["flat"]] == [
        ("boundary", 8, 0, (7, 9, 107, 59))
    ]
    # flat writing without shifting keeps the text
    gdsread.write_flat(g, "top", out)
    assert [e.kind for e in gdsread.read_gds(out).cells["top"]] == ["boundary", "boundary", "text"]


def test_pin_shapes_are_boundaries_that_hold_a_same_layer_label(tmp_path: Path) -> None:
    body = (
        _poly(10, 25, 0, 0, 300, 200) + _text(10, 25, 150, 100, "D")
        + _poly(10, 25, 1000, 0, 1300, 200) + _text(10, 25, 5000, 5000, "G")  # label off any shape
        + _poly(10, 0, 0, 0, 300, 200) + _text(30, 25, 150, 100, "S")  # other layer / datatype
    )  # fmt: skip
    g = gdsread.read_gds(write(tmp_path / "a.gds", {"top": body}))
    found = gdsread.pin_shapes(gdsread.flatten(g, "top"), [(10, 25), (30, 25)])
    assert found == {"D": [(10, 25, 0, 0, 300, 200)]}


def test_add_row_top_places_cells_side_by_side(tmp_path: Path) -> None:
    src = write(
        tmp_path / "a.gds", {"a": _poly(8, 0, 0, 0, 100, 50), "b": _poly(8, 0, 0, 0, 80, 50)}
    )
    out = tmp_path / "p.gds"
    assert add_row_top(src, out, "row", [("a", 100, 50), ("b", 80, 50)], 20) == 2
    g = gdsread.read_gds(out)
    assert [(e.sname, e.xy[0]) for e in g.cells["row"]] == [("a", (0, 0)), ("b", (120, 0))]
    assert g.roots() == ["row"]
    with pytest.raises(GdsLibError, match="'zzz' not in"):
        add_row_top(src, out, "row", [("zzz", 1, 1)], 0)


def test_add_placed_top_places_cells_at_the_given_origins(tmp_path: Path) -> None:
    src = write(tmp_path / "a.gds", {"a": _poly(8, 0, 0, 0, 100, 50)})
    out = tmp_path / "p.gds"
    assert add_placed_top(src, out, "top", [("a", 0, 0), ("a", 100, 0), ("a", 0, 50)]) == 3
    g = gdsread.read_gds(out)
    assert [e.xy[0] for e in g.cells["top"]] == [(0, 0), (100, 0), (0, 50)]
    with pytest.raises(GdsLibError, match="'zzz' not in"):
        add_placed_top(src, out, "top", [("zzz", 0, 0)])


def test_zero_padding_after_endlib_is_not_corrupt(tmp_path: Path) -> None:
    """GDS written in tape blocks (the IHP standard cells) ends in zero bytes after ENDLIB."""
    from aicdo.ir import gdsbbox

    f = write(tmp_path / "a.gds", {"c": _poly(1, 0, 0, 0, 100, 50)})
    f.write_bytes(f.read_bytes() + bytes(1000))
    assert set(gdsread.read_gds(f).cells) == {"c"}
    assert gdsbbox.cell_bboxes(f) == {"c": (0, 0, 100, 50)}
