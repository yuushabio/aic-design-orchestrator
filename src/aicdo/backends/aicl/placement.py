"""AICL placement <-> the neutral `Placement` IR (placement handoff).

* ``export placement`` (``aicl.placement/1``, dbu) -> `Placement` with a `PlacementSource`.
  AICL cells can group several netlist devices (``XM1_XM2``). The export gives only the group's
  box; per-device offsets are derived by ``split`` on a scratch copy of the canvas (see
  ``split_members`` in the backend). A group that cannot be split stays one entry, marked
  unresolved.
* `Placement` -> the JSON ``place --from`` applies (``rows``), one row per AICL cell.

Pure functions, no I/O.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from aicdo.ir.handoff import members_of
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import parse_spice
from aicdo.ir.physical import (
    ORIENTS,
    PlacedInstance,
    Placement,
    PlacementGroup,
    PlacementSource,
)

SCHEMA = "aicl.placement/1"


class AiclPlacementError(ValueError):
    pass


@dataclass(frozen=True)
class CellRow:
    """One row of ``ls cells``: lower-left and size in um."""

    name: str
    kind: str
    x: float
    y: float
    w: float
    h: float
    orient: str


def parse_cells(text: str) -> list[CellRow]:
    """Rows of ``ls cells`` (header ``cell kind x y w h orient``, footer ``N cell(s)``)."""
    out: list[CellRow] = []
    for line in text.splitlines():
        p = line.split()
        if len(p) != 7 or p[0] == "cell":
            continue
        try:
            out.append(
                CellRow(p[0], p[1], float(p[2]), float(p[3]), float(p[4]), float(p[5]), p[6])
            )
        except ValueError:
            continue
    return out


def netlist_devices(text: str, top: str | None = None) -> list[str]:
    """Device names of the (sub)circuit the AICL canvas was built from."""
    nl = parse_spice(text)
    circuit = nl.find_subckt(top) if top else None
    if circuit is None:
        circuit = nl if nl.devices else (nl.subckts[0] if nl.subckts else nl)
    return [d.name for d in circuit.devices]


def _dbu(v: float, per_um: float) -> int:
    return round(v * per_um)


def from_export(
    data: dict[str, Any],
    devices: list[str] | None = None,
    split: dict[str, list[CellRow]] | None = None,
    pdk: str | None = None,
    backend: str = "aicl-copilot-studio",
) -> Placement:
    """`Placement` of an ``export placement`` reply.

    ``devices`` are the netlist's device names (decides which cell names are groups); ``split``
    maps a group cell to the per-device rows ``split`` produced on a scratch canvas (um).
    """
    if data.get("schema") != SCHEMA:
        raise AiclPlacementError(f"not an {SCHEMA} file (schema {data.get('schema')!r})")
    per_um = 1.0 / float(data.get("dbu_um") or 0.001)
    known = set(devices or [])
    split = split or {}
    entries: list[PlacedInstance] = []
    sizes: dict[str, tuple[int, int]] = {}
    mapping: dict[str, str] = {}
    groups: list[PlacementGroup] = []
    notes: list[str] = []
    for inst in data.get("instances", []):
        name = str(inst["name"])
        x, y, w, h = int(inst["x"]), int(inst["y"]), int(inst["w"]), int(inst["h"])
        orient = str(inst.get("orient", "R0"))
        if orient not in ORIENTS:
            raise AiclPlacementError(f"{name}: unknown orientation {orient!r}")
        members = members_of(name, known) if known else None
        if members is None and name in split:
            members = [r.name for r in split[name]]
        if members is None or len(members) < 2 and name not in split:
            entries.append(PlacedInstance(name=name, x=x, y=y, orient=orient))
            sizes[name] = (w, h)
            mapping[name] = name
            continue
        rows = split.get(name)
        if rows:
            for r in rows:
                entries.append(
                    PlacedInstance(
                        name=r.name, x=_dbu(r.x, per_um), y=_dbu(r.y, per_um),
                        orient=r.orient,
                    )
                )  # fmt: skip
                sizes[r.name] = (_dbu(r.w, per_um), _dbu(r.h, per_um))
                mapping[r.name] = r.name
            groups.append(
                PlacementGroup(
                    name=name,
                    devices=[r.name for r in rows],
                    x=x,
                    y=y,
                    w=w,
                    h=h,
                    orient=orient,
                    resolved=True,
                    method="split",
                )  # fmt: skip
            )
            notes.append(
                f"group {name}: per-device positions come from `split` on a scratch copy; the "
                f"devices abut left to right, the real group is narrower (shared diffusion)"
            )
        else:
            entries.append(PlacedInstance(name=name, x=x, y=y, orient=orient))
            sizes[name] = (w, h)
            for m in members:
                mapping[m] = name
            groups.append(
                PlacementGroup(
                    name=name,
                    devices=list(members),
                    x=x,
                    y=y,
                    w=w,
                    h=h,
                    orient=orient,
                    resolved=False,
                    method="unresolved",
                )  # fmt: skip
            )
            notes.append(
                f"group {name}: members {', '.join(members)} have no per-device positions "
                "(unresolved); a consumer needing them refuses it or estimates"
            )
    bbox = data.get("bbox") or []
    metrics: dict[str, float | int | str] = {}
    if len(bbox) == 4:
        metrics["bbox_w_um"] = round((bbox[2] - bbox[0]) / per_um, 3)
        metrics["bbox_h_um"] = round((bbox[3] - bbox[1]) / per_um, 3)
    return Placement(
        placements=entries,
        metrics=metrics,
        source=PlacementSource(
            backend=backend,
            pdk=pdk or data.get("process"),
            cell=str(data.get("module") or data.get("canvas") or ""),
            dbu_per_um=round(per_um),
            devices=mapping,
            sizes=sizes,
            groups=groups,
            notes=notes,
        ),
    )


def place_from_json(rows: list[tuple[str, int, int, str]], dbu_per_um: int) -> str:
    """The file ``place --from`` reads: ``rows`` of (cell, x, y, orient) in dbu."""
    return json.dumps(
        {
            "schema": SCHEMA,
            "dbu_um": 1.0 / dbu_per_um,
            "instances": [{"name": n, "x": x, "y": y, "orient": o} for n, x, y, o in rows],
        },
        indent=1,
    )


ARRANGE_CHOICES = ("side by side", "as built")


def arrange_mode(value: Any) -> str:
    """``side by side`` (default) or ``as built``; spellings with ``_`` / ``-`` are accepted."""
    text = str(value if value is not None else "side by side").strip().lower()
    text = re.sub(r"[\s_-]+", " ", text)
    if text in ("", "side by side", "side", "row", "grid", "true", "on"):
        return "side by side"
    if text in ("as built", "built", "pile", "none", "off", "false"):
        return "as built"
    raise AiclPlacementError(f"arrange: {value!r} is not one of {', '.join(ARRANGE_CHOICES)}")


def arrange_rows(
    cells: list[CellRow], dbu_per_um: int = 1000, gap_um: float = 2.0
) -> list[tuple[str, int, int, str]]:
    """Row-wrapped (about square) ``place --from`` rows for ``cells``, in the given order.

    Lower-left of each cell's box (as ``ls cells`` reports it) goes to the row position, orient
    kept; the block starts at the origin. Same wrapping rule as native's ``grid_instances``.
    """
    items = list(cells)
    total = sum((c.w + gap_um) * (c.h + gap_um) for c in items) or 1.0
    row_w = max(total**0.5, max((c.w for c in items), default=0.0))
    out: list[tuple[str, int, int, str]] = []
    x = y = row_h = 0.0
    for c in items:
        if x and x + c.w > row_w:
            x, y, row_h = 0.0, y + row_h + gap_um, 0.0
        out.append((c.name, round(x * dbu_per_um), round(y * dbu_per_um), c.orient))
        x += c.w + gap_um
        row_h = max(row_h, c.h)
    return out


_SPLIT = re.compile(r"split into ([\w.,\s\[\]-]+?):", re.I)


def split_members(text: str) -> list[str]:
    """Device names in ``XM1_XM2 split into XM1, XM2: place again ...``."""
    m = _SPLIT.search(text)
    return [s.strip() for s in m.group(1).split(",")] if m else []


def session_ref(canvas: str, backend: str = "aicl-copilot-studio") -> LayoutRef:
    return LayoutRef(kind="session", backend=backend, canvas=canvas)
