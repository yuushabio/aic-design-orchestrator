"""Layout operations expressed as SKILL calls on a SkillSession (synchronous)."""

from __future__ import annotations

from typing import Any

from aicdo.backends.virtuoso.common import CellView, LayerMap, dbu_per_uu, open_cv
from aicdo.backends.virtuoso.session import SkillError, SkillSession
from aicdo.ir.geometry import Box, Instance, Label, Path, Polygon, Shape, Transform

# (mirror_x, rotation) -> Cadence orientation (MX* = mirror about x, then rotate)
_ORIENT = {
    (False, 0): "R0",
    (False, 90): "R90",
    (False, 180): "R180",
    (False, 270): "R270",
    (True, 0): "MX",
    (True, 90): "MXR90",
    (True, 180): "MY",
    (True, 270): "MYR90",
}


def orientation(t: Transform) -> str:
    return _ORIENT[(t.mirror_x, t.rotation)]


def create_cell(session: SkillSession, cv: CellView, dbu_per_um: int) -> list[str]:
    """Create an empty maskLayout cellview; an existing one is left untouched."""
    if session.call("ddGetObj", cv.lib, cv.cell, cv.view) is not None:
        return [f"{cv} already exists; left unchanged"]
    handle = open_cv(session, cv, "w")
    actual = dbu_per_uu(session, handle, dbu_per_um)
    session.call("dbSave", handle)
    session.call("dbClose", handle)
    msgs = [f"created {cv}"]
    if actual != dbu_per_um:
        msgs.append(f"note: cellview DBUPerUU is {actual} (tech file), requested {dbu_per_um}")
    return msgs


def _um(v: int, dbu: int) -> float:
    return v / dbu


def _pt(x: int, y: int, dbu: int) -> list[float]:
    return [_um(x, dbu), _um(y, dbu)]


def _add_shape(
    session: SkillSession, handle: Any, shape: Shape, lmap: LayerMap, dbu: int, label_height: float
) -> None:
    lp = lmap.resolve(shape.layer)
    if isinstance(shape, Box):
        b = shape.normalized()
        session.call("dbCreateRect", handle, lp, [_pt(b.x1, b.y1, dbu), _pt(b.x2, b.y2, dbu)])
    elif isinstance(shape, Polygon):
        session.call("dbCreatePolygon", handle, lp, [_pt(p.x, p.y, dbu) for p in shape.points])
    elif isinstance(shape, Path):
        session.call(
            "dbCreatePath", handle, lp, [_pt(p.x, p.y, dbu) for p in shape.points],
            _um(shape.width, dbu),
        )  # fmt: skip
    elif isinstance(shape, Label):
        session.call(
            "dbCreateLabel", handle, lp, _pt(shape.x, shape.y, dbu), shape.text,
            "centerCenter", "R0", "roman", label_height,
        )  # fmt: skip
    else:  # pragma: no cover
        raise SkillError(f"unsupported shape {type(shape).__name__}")


def add_shapes(
    session: SkillSession,
    cv: CellView,
    shapes: list[Shape],
    lmap: LayerMap,
    dbu_fallback: int,
    label_height: float = 0.1,
) -> int:
    # resolve every layer first so a bad map does not leave a half-written cellview
    for s in shapes:
        lmap.resolve(s.layer)
    handle = open_cv(session, cv, "a")
    dbu = dbu_per_uu(session, handle, dbu_fallback)
    for s in shapes:
        _add_shape(session, handle, s, lmap, dbu, label_height)
    session.call("dbSave", handle)
    session.call("dbClose", handle)
    return len(shapes)


def place_instance(session: SkillSession, cv: CellView, inst: Instance, dbu_fallback: int) -> str:
    handle = open_cv(session, cv, "a")
    master_cv = CellView(cv.lib, inst.cell, cv.view)
    master = open_cv(session, master_cv, "r", None)
    dbu = dbu_per_uu(session, handle, dbu_fallback)
    t = inst.transform
    session.call("dbCreateInst", handle, master, inst.name, _pt(t.dx, t.dy, dbu), orientation(t))
    session.call("dbSave", handle)
    session.call("dbClose", master)
    session.call("dbClose", handle)
    return inst.name or inst.cell
