"""MAGICAL placements as the neutral `Placement` IR (the placement handoff).

After `layout.place` the backend writes ``placement.json`` next to its result and returns it as
an artifact of kind ``placement``, like the native, AICL and ALIGN backends do, so a MAGICAL
placement can be routed by another backend (``placement_from``). Two sources:

* the mock-PDK flow: the driver reports every child's offset, flip and size in nm
  (`placement_from_nodes`);
* the IHP / sky130 path: the native engine already wrote ``placement.json`` for the
  ``magical.ideaplace`` plugin; `relabel_native` marks it as made by MAGICAL.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.physical import PlacedInstance, Placement, PlacementSource

#: MAGICAL's database unit: positions from the driver are nm
DBU_PER_UM = 1000
PLACER_NOTE = "placed by MAGICAL IdeaPlaceEx"


def placement_from_nodes(
    nodes: Sequence[Mapping[str, Any]],
    pdk: str | None,
    cell: str | None,
    metrics: Mapping[str, float | int | str] | None = None,
) -> Placement:
    """`Placement` of the driver's node list (name, x, y, w, h in nm, flip = mirrored about x)."""
    entries: list[PlacedInstance] = []
    sizes: dict[str, tuple[int, int]] = {}
    for n in nodes:
        name = str(n["name"])
        entries.append(
            PlacedInstance(
                name=name, x=int(n["x"]), y=int(n["y"]), orient="MX" if n.get("flip") else "R0"
            )
        )
        sizes[name] = (int(n["w"]), int(n["h"]))
    return Placement(
        placements=entries,
        metrics=dict(metrics or {}),
        source=PlacementSource(
            backend="magical",
            pdk=pdk,
            cell=cell,
            dbu_per_um=DBU_PER_UM,
            devices={e.name: e.name for e in entries},
            sizes=sizes,
            notes=[PLACER_NOTE],
        ),
    )


def write_placement(base: Path, placement: Placement) -> Artifact:
    """Write ``<base>/placement.json`` and describe it as a ``placement`` artifact."""
    path = base / "placement.json"
    path.write_text(json.dumps(placement.model_dump(mode="json"), indent=1))
    return Artifact(
        kind=ArtifactKind.PLACEMENT,
        path=str(path),
        metadata={"format": "json", "what": "placement", "backend": "magical"},
    )


def relabel_native(base: Path) -> Artifact | None:
    """Mark the native engine's ``placement.json`` of a MAGICAL run as made by MAGICAL."""
    path = base / "placement.json"
    if not path.is_file():
        return None
    placement = Placement.model_validate_json(path.read_text())
    if placement.source is not None:
        placement.source.backend = "magical"
        if PLACER_NOTE not in placement.source.notes:
            placement.source.notes.append(PLACER_NOTE)
    return write_placement(base, placement)
