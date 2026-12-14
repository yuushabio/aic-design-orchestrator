"""Shared helpers: cellview addressing and layer mapping."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from aicdo.backends.virtuoso.session import SkillError, SkillSession
from aicdo.ir.geometry import Layer


@dataclass(frozen=True)
class CellView:
    lib: str
    cell: str
    view: str

    def __str__(self) -> str:
        return f"{self.lib}/{self.cell}/{self.view}"


def parse_cellview(
    path: str, cell: str | None, default_lib: str | None, default_view: str
) -> CellView:
    """Map a request path to a cellview.

    `path` is either a library name (``mylib``; empty means the `default_lib` setting) or a full
    ``lib/cell/view``. When ``cell`` is given it always names the cell; the view comes from the
    path when it is spelled out, else `default_view`.
    """
    parts = [p for p in path.strip().strip("/").split("/") if p] if path else []
    if len(parts) == 0:
        lib, view = default_lib, default_view
        pcell = None
    elif len(parts) == 1:
        lib, view, pcell = parts[0], default_view, None
    elif len(parts) == 3:
        lib, pcell, view = parts
    else:
        raise ValueError(f"path {path!r} must be 'lib' or 'lib/cell/view'")
    the_cell = cell or pcell
    if not lib:
        raise ValueError("no library: give 'lib' in the path or set the default_lib setting")
    if not the_cell:
        raise ValueError("no cell name given")
    return CellView(lib, the_cell, view)


class LayerMap:
    """IR (gds layer, datatype) -> Virtuoso [layer, purpose], from the `layer_map` setting.

    Keys are "L/D" (or "L" for any datatype); values are ["M1", "drawing"].
    """

    def __init__(self, table: dict[str, Any] | None) -> None:
        self._t = {str(k): list(v) for k, v in (table or {}).items()}

    def resolve(self, layer: Layer) -> list[str]:
        for key in (f"{layer.layer}/{layer.datatype}", str(layer.layer)):
            if key in self._t:
                return self._t[key]
        raise SkillError(
            f"layer {layer.layer}/{layer.datatype} has no entry in the 'layer_map' setting"
        )


def dbu_per_uu(session: SkillSession, cv: Any, fallback: int) -> int:
    """The cellview's DBUPerUU (from its tech file); `fallback` if it cannot be determined."""
    try:
        tf = session.call("techGetTechFile", cv)
        val = session.call("techGetDBUPerUU", tf) if tf is not None else None
    except SkillError:
        val = None
    return int(val) if val else fallback


def open_cv(
    session: SkillSession, cv: CellView, mode: str, cvtype: str | None = "maskLayout"
) -> Any:
    handle = session.call("dbOpenCellViewByType", cv.lib, cv.cell, cv.view, cvtype, mode)
    if handle is None:
        raise SkillError(f"cannot open {cv} (mode {mode!r})")
    return handle
