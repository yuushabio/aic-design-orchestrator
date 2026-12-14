"""Parsers for KLayout report databases and logs."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any


def parse_lyrdb(path: str | Path) -> dict[str, int]:
    """Violation count per category from a .lyrdb (report-database XML)."""
    root = ET.parse(path).getroot()
    counts: Counter[str] = Counter()
    for item in root.iterfind("./items/item"):
        cat = (item.findtext("category") or "").strip().strip("'\"")
        counts[cat or "<uncategorized>"] += 1
    return dict(counts)


_MATCH_RE = re.compile(r"Netlists match", re.IGNORECASE)
_MISMATCH_RE = re.compile(r"Netlists don'?t match|Netlist mismatch", re.IGNORECASE)


def parse_lvs_log(text: str) -> bool | None:
    """True/False if the log states the LVS outcome, else None."""
    if _MISMATCH_RE.search(text):
        return False
    if _MATCH_RE.search(text):
        return True
    return None


def parse_lvsdb(path: str | Path) -> bool | None:
    """Match verdict from the circuit cross-reference (Z section) of a .lvsdb.

    Each `X(circuit_a circuit_b status)` entry has status 1 for a match; any other status
    (mismatch, warning, skipped) counts as a failure. None if no cross-reference is present.
    """
    text = Path(path).read_text(errors="replace")
    idx = text.find("\nZ(")
    if idx < 0:
        return None
    statuses = re.findall(r"^ X\(\S+\s+\S+\s+(\d+)\s*$", text[idx:], re.MULTILINE)
    if not statuses:
        return None
    return all(s == "1" for s in statuses)


_VALUE_RE = re.compile(r"^\s*([a-z-]+)\s*:\s*(.*)$", re.DOTALL)
_NUM = r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"
_PT_RE = re.compile(rf"({_NUM})\s*,\s*({_NUM})")


def _points(text: str) -> list[list[float]]:
    return [[float(x), float(y)] for x, y in _PT_RE.findall(text)]


def parse_marker_value(value: str) -> list[dict[str, Any]]:
    """Shapes (kind + points in um) of one report-database value string.

    `edge-pair: (a;b)|(c;d)` gives two edges (KLayout writes `|`; older files `/`); `polygon`,
    `box`, `edge`, `path` and `point` one shape each (a polygon keeps its outer contour only, a
    hole follows after `/`). Other or unparsable values give no shape.
    """
    m = _VALUE_RE.match(value)
    if m is None:
        return []
    kind, rest = m.group(1), m.group(2)
    if kind == "edge-pair":
        return [
            {"kind": "edge", "points": pts}
            for part in re.split(r"[|/]", rest)
            if len(pts := _points(part)) == 2
        ]
    if kind == "polygon":
        pts = _points(rest.split("/")[0])
        return [{"kind": kind, "points": pts}] if pts else []
    if kind == "point":
        pts = _points(rest)[:1]
        return [{"kind": kind, "points": pts}] if pts else []
    if kind in ("box", "edge", "path"):
        # a path reads `(pts) w=.. bx=..`: the attributes after the point list carry no points
        pts = _points(rest.split(")")[0] + ")") if kind == "path" else _points(rest)
        return [{"kind": kind, "points": pts}] if pts else []
    return []


_LIMIT_RE = re.compile(
    rf"\s*(?:\bis\b|=|:)?\s*(?P<v>{_NUM})\s*(?P<u>[uµμ]m|nm)\.?\s*$", re.IGNORECASE
)
_SECTION_RE = re.compile(r"^\s*(?P<sec>\d+(?:\.\d+)*\.?)\s+")


def split_rule_description(name: str, description: str) -> tuple[str, str]:
    """`(title, limit)` of a DRC rule description as decks write them.

    `5.17. M2.b: Min. Metal2 (drawing + filler) space or notch: 0.21 μm.` gives
    `("Min. Metal2 (drawing + filler) space or notch", "0.21 um")`: the leading section number and
    rule name are dropped and the trailing number with its unit is the limit. A description with no
    such parts is returned as the title, with an empty limit.
    """
    text = description.strip()
    at = text.find(name) if name else -1
    if at >= 0 and re.fullmatch(r"[\d.\s]*", text[:at]):  # "5.17. M2.b:" or "5.1.NW.b1 :"
        text = text[at + len(name) :].lstrip(" :-\t")
    else:
        text = _SECTION_RE.sub("", text, count=1)
    limit = ""
    m = _LIMIT_RE.search(text)
    if m:
        limit = f"{m.group('v')} {m.group('u').lower().replace('µ', 'u').replace('μ', 'u')}"
        text = text[: m.start()].rstrip(" :=,")
        if text.endswith(" is"):
            text = text[:-3].rstrip(" :=,")
    return text.strip(), limit


def parse_lyrdb_markers(path: str | Path, max_items: int = 5000) -> dict[str, Any]:
    """DRC markers of a .lyrdb grouped by category; coordinates are in um.

    Returns `{top_cell, categories: [{name, description, count, items: [{cell, shapes, bbox}]}],
    truncated}`. At most `max_items` items are kept in total (`count` is always the full number).
    """
    root = ET.parse(path).getroot()
    descr: dict[str, str] = {}
    for cat in root.iterfind(".//categories//category"):
        name = (cat.findtext("name") or "").strip().strip("'\"")
        if name:
            descr[name] = (cat.findtext("description") or "").strip()
    cats: dict[str, dict[str, Any]] = {}
    kept = 0
    truncated = False
    for item in root.iterfind("./items/item"):
        name = (item.findtext("category") or "").strip().strip("'\"") or "<uncategorized>"
        entry = cats.setdefault(
            name, {"name": name, "description": descr.get(name, ""), "count": 0, "items": []}
        )
        entry["count"] += 1
        if kept >= max_items:
            truncated = True
            continue
        shapes: list[dict[str, Any]] = []
        for v in item.iterfind("./values/value"):
            shapes.extend(parse_marker_value(v.text or ""))
        if not shapes:
            continue
        xs = [p[0] for s in shapes for p in s["points"]]
        ys = [p[1] for s in shapes for p in s["points"]]
        entry["items"].append(
            {
                "cell": (item.findtext("cell") or "").strip(),
                "shapes": shapes,
                "bbox": [min(xs), min(ys), max(xs), max(ys)],
            }
        )
        kept += 1
    return {
        "top_cell": (root.findtext("top-cell") or "").strip(),
        "categories": sorted(cats.values(), key=lambda c: str(c["name"])),
        "truncated": truncated,
    }


def tail(path: str | Path | None, lines: int = 15) -> str:
    """Last lines of a log file (empty if unreadable)."""
    if not path:
        return ""
    try:
        return "\n".join(Path(path).read_text(errors="replace").splitlines()[-lines:])
    except OSError:
        return ""
