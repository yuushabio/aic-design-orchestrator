"""AICL DRC markers as `aicl_drc_markers.json`, read by the layout viewer's markers endpoint.

The file has the shape of `parse_lyrdb_markers` (`top_cell`, `categories[{name, description,
count, items[{cell, shapes, bbox}]}]`, `truncated`) with coordinates in um, so the viewer treats
AICL markers like KLayout ones. The editor reports boxes in dbu (`dbu_um` um each).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .results import DrcCheck

MARKERS_FILE = "aicl_drc_markers.json"


def markers_payload(check: DrcCheck) -> dict[str, Any]:
    scale = check.dbu_um or 0.001
    cats: dict[str, dict[str, Any]] = {
        rule: {"name": rule, "description": "", "count": n, "items": []}
        for rule, n in check.counts_by_rule.items()
    }
    for m in check.markers:
        name = m.rule or "<uncategorized>"
        cat = cats.setdefault(name, {"name": name, "description": "", "count": 0, "items": []})
        if m.description and not cat["description"]:
            cat["description"] = m.description
        for box in m.boxes:
            if len(box) != 4:
                continue
            x0, y0, x1, y1 = (round(v * scale, 6) for v in box)
            cat["items"].append(
                {
                    "cell": m.cell,
                    "shapes": [
                        {"kind": "polygon", "points": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]}
                    ],
                    "bbox": [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)],
                }
            )
    for cat in cats.values():
        cat["count"] = max(cat["count"], len(cat["items"]))
    return {
        "top_cell": check.cell,
        "categories": sorted(cats.values(), key=lambda c: str(c["name"])),
        "truncated": check.markers_truncated
        or any(c["count"] > len(c["items"]) for c in cats.values()),
    }


def write_markers(check: DrcCheck, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / MARKERS_FILE
    path.write_text(json.dumps(markers_payload(check)))
    return path
