"""ALIGN stage outputs: primitive GDS, placement GDS, ``.errors`` summaries, GDS cell lists."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aicdo.core.runner import run_tool
from aicdo.ir.artifact import Artifact, ArtifactKind

# Run with ALIGN's own interpreter (it has ``align`` and ``gdspy``); argv = in1 out1 in2 out2 ...
_CONVERT = (
    "import sys\n"
    "from align.gdsconv.json2gds import convert_GDSjson_GDS as c\n"
    "a = sys.argv[1:]\n"
    "[c(i, o) for i, o in zip(a[0::2], a[1::2])]\n"
)

# Prefix of a line of ALIGN's ``<variant>.errors`` file -> category.
_ERROR_PREFIXES: tuple[tuple[str, str], ...] = (
    ("DIFFERENT WIDTH", "different_width"),
    ("POSTPROCESSOR ERROR", "postprocessor"),
    ("DRC ERROR", "drc"),
    ("SHORT", "short"),
    ("OPEN", "open"),
)


@dataclass
class ErrorSummary:
    """Counts of the SHORT / OPEN / DRC ... lines of an ALIGN ``.errors`` file."""

    categories: dict[str, int] = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(self.categories.values())

    def metrics(self) -> dict[str, float | int | str]:
        out: dict[str, float | int | str] = {"errors": self.total}
        for key in ("short", "open", "drc"):
            out[{"short": "shorts", "open": "opens", "drc": "drc_errors"}[key]] = (
                self.categories.get(key, 0)
            )
        return out

    def text(self) -> str:
        if not self.total:
            return "no SHORT / OPEN / DRC errors"
        return ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in self.categories.items())


def parse_errors(text: str) -> ErrorSummary:
    """Parse the text of an ALIGN ``.errors`` file."""
    summary = ErrorSummary()
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        for prefix, category in _ERROR_PREFIXES:
            if line.startswith(prefix):
                summary.categories[category] = summary.categories.get(category, 0) + 1
                summary.lines.append(line)
                break
    return summary


def read_errors(path: Path) -> ErrorSummary:
    return parse_errors(path.read_text(errors="replace"))


def gds_cells(path: Path) -> list[str]:
    """Cell names (STRNAME records) of a GDSII stream."""
    data = path.read_bytes()
    names: list[str] = []
    pos = 0
    while pos + 4 <= len(data):
        size, rtype = struct.unpack(">HH", data[pos : pos + 4])
        if size < 4:
            break
        if rtype == 0x0606:
            names.append(data[pos + 4 : pos + size].rstrip(b"\x00").decode(errors="replace"))
        pos += size
    return names


def gds_dbu_um(path: Path) -> float | None:
    """Database unit in micrometres (UNITS record of a GDSII stream)."""
    data = path.read_bytes()
    pos = 0
    while pos + 4 <= len(data):
        size, rtype = struct.unpack(">HH", data[pos : pos + 4])
        if size < 4:
            break
        if rtype == 0x0305 and size >= 20:
            return _real8(data[pos + 12 : pos + 20]) * 1e6
        pos += size
    return None


def _real8(b: bytes) -> float:
    sign = -1.0 if b[0] & 0x80 else 1.0
    exp = (b[0] & 0x7F) - 64
    mant = int.from_bytes(b[1:8], "big") / float(1 << 56)
    return sign * mant * 16.0**exp


def best_variant(dump: Any) -> tuple[str, dict[str, Any]] | None:
    """(variant name, placement verilog) of the lowest-cost entry of ``__placer_dump__.json``."""
    try:
        alternatives = dump[2]
        metrics = dump[3]
    except (IndexError, KeyError, TypeError):
        return None
    best: tuple[float, str, dict[str, Any]] | None = None
    for item in alternatives or []:
        try:
            name, verilog = item[0], item[1]
        except (IndexError, KeyError, TypeError):
            continue
        row = metrics.get(name) if isinstance(metrics, dict) else None
        cost = row.get("cost") if isinstance(row, dict) else None
        key = float(cost) if isinstance(cost, int | float) else float("inf")
        if best is None or key < best[0]:
            best = (key, str(name), verilog)
    return (best[1], best[2]) if best else None


def _leaf_names(verilog: dict[str, Any]) -> list[str]:
    return [
        str(leaf["concrete_name"]) for leaf in verilog.get("leaves", []) if "concrete_name" in leaf
    ]


async def _python(
    python: str, args: list[str], cwd: Path, log: Path, timeout: float,
    cancel: asyncio.Event | None,
) -> bool:  # fmt: skip
    res = await run_tool(
        [python, *args], cwd=cwd, timeout=timeout, log_path=log, cancel_event=cancel
    )
    return res.ok


async def convert_gds_json(
    python: str,
    pairs: list[tuple[Path, Path]],
    log: Path,
    timeout: float = 600.0,
    cancel: asyncio.Event | None = None,
) -> bool:
    """Convert ``*.gds.json`` files to GDSII with ALIGN's ``json2gds`` (one interpreter run)."""
    todo = [(i, o) for i, o in pairs if i.is_file()]
    if not todo:
        return True
    argv = ["-c", _CONVERT, *[str(p) for pair in todo for p in pair]]
    return await _python(python, argv, log.parent, log, timeout, cancel)


async def primitive_gds(
    python: str | None,
    work: Path,
    out_dir: Path,
    log: Path,
    names: list[str] | None = None,
    cancel: asyncio.Event | None = None,
) -> list[Artifact]:
    """Convert ALIGN's ``2_primitives/*.gds.json`` into GDS files in ``out_dir``."""
    if python is None:
        return []
    out_dir.mkdir(parents=True, exist_ok=True)
    srcs = sorted((work / "2_primitives").glob("*.gds.json"))
    if names is not None:
        wanted = set(names)
        srcs = [s for s in srcs if s.name[: -len(".gds.json")] in wanted]
    pairs = [(s, out_dir / (s.name[: -len(".gds.json")] + ".gds")) for s in srcs]
    pairs = [(i, o) for i, o in pairs if not o.is_file() or o.stat().st_mtime < i.stat().st_mtime]
    await convert_gds_json(python, pairs, log, cancel=cancel)
    return [
        Artifact(
            kind=ArtifactKind.GDS,
            path=str(out_dir / (s.name[: -len(".gds.json")] + ".gds")),
            metadata={"cell": s.name[: -len(".gds.json")], "format": "gds", "stage": "primitive"},
        )
        for s in srcs
        if (out_dir / (s.name[: -len(".gds.json")] + ".gds")).is_file()
    ]


def primitives_preview_json(work: Path, top: str, out_json: Path, gap: int = 1000) -> int:
    """One ``gds.json`` with every primitive of ``work/2_primitives`` and a top cell
    ``<top>_primitives`` that places them in a row, ``gap`` database units apart (ALIGN writes nm).

    For viewing the cell before placing, like native's ``<cell>_devices``. Returns the number of
    primitives placed (0: nothing written)."""
    header: Any = None
    lib: dict[str, Any] | None = None
    structs: dict[str, dict[str, Any]] = {}
    refs: list[dict[str, Any]] = []
    x = 0
    for src in sorted((work / "2_primitives").glob("*.gds.json")):
        try:
            data = json.loads(src.read_text())
            this = data["bgnlib"][0]
        except (OSError, ValueError, KeyError, IndexError):
            continue
        header = header if header is not None else data.get("header")
        lib = lib or this
        for st in this.get("bgnstr", []):
            structs.setdefault(st["strname"], st)
        name = src.name[: -len(".gds.json")]
        st = structs.get(name) or (this.get("bgnstr") or [None])[-1]
        if not st:
            continue
        xy = [e["xy"] for e in st.get("elements", []) if e.get("type") != "sref" and e.get("xy")]
        xs = [v for pts in xy for v in pts[0::2]]
        ys = [v for pts in xy for v in pts[1::2]]
        if not xs:
            continue
        refs.append({"type": "sref", "sname": st["strname"], "xy": [x - min(xs), -min(ys)]})
        x += max(xs) - min(xs) + gap
    if not refs or lib is None:
        return 0
    top_st = {"time": lib.get("time"), "strname": f"{top}_primitives", "elements": refs}
    meta = {k: v for k, v in lib.items() if k != "bgnstr"}
    out = {"header": header, "bgnlib": [{**meta, "bgnstr": [*structs.values(), top_st]}]}
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(out))
    return len(refs)


def _strans(sx: int, sy: int) -> dict[str, int]:
    """GDS SREF transform of an ALIGN placement transformation (x' = oX + sX*x, y' = oY + sY*y)."""
    if sx >= 0:
        return {} if sy >= 0 else {"strans": 32768}
    return {"angle": 180} if sy < 0 else {"strans": 32768, "angle": 180}


def placement_preview_json(work: Path, verilog: dict[str, Any], out_json: Path) -> bool:
    """The placement as one ``gds.json``: the leaf primitives of ``work/2_primitives`` and one
    structure per placed module, instancing them with the placement's transformations.

    Built by aicdo because ALIGN's ``gen_pl_gds.py`` writes the leaf references without their
    shapes. False (nothing written) when a leaf has no ``gds.json`` (e.g. a black box)."""
    leaves = _leaf_names(verilog)
    header: Any = None
    lib: dict[str, Any] | None = None
    structs: dict[str, dict[str, Any]] = {}
    for name in leaves:
        src = work / "2_primitives" / f"{name}.gds.json"
        try:
            data = json.loads(src.read_text())
            this = data["bgnlib"][0]
        except (OSError, ValueError, KeyError, IndexError):
            return False
        header = header if header is not None else data.get("header")
        lib = lib or this
        for st in this.get("bgnstr", []):
            structs.setdefault(st["strname"], st)
        if name not in structs:
            return False
    if lib is None:
        return False
    mods: list[dict[str, Any]] = []
    for m in verilog.get("modules", []):
        refs = []
        for inst in m.get("instances", []):
            tr = inst.get("transformation") or {}
            refs.append({
                "type": "sref",
                "sname": inst["concrete_template_name"],
                **_strans(int(tr.get("sX", 1)), int(tr.get("sY", 1))),
                "xy": [int(tr.get("oX", 0)), int(tr.get("oY", 0))],
            })  # fmt: skip
        mods.append({"time": lib.get("time"), "strname": m["concrete_name"], "elements": refs})
    meta = {k: v for k, v in lib.items() if k != "bgnstr"}
    out = {"header": header, "bgnlib": [{**meta, "bgnstr": [*structs.values(), *mods]}]}
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(out))
    return True


async def placement_gds(
    python: str | None,
    home: Path,
    base: Path,
    dump_path: Path,
    blackbox_dir: Path | None = None,
    cancel: asyncio.Event | None = None,
    timeout: float = 600.0,
) -> tuple[Path | None, str]:
    """Build the GDS of the best placement with ALIGN's ``bin/gen_pl_gds.py``.

    Returns (gds path or None, message). ``base`` is the aicdo ALIGN run directory.
    """
    script = home / "bin" / "gen_pl_gds.py"
    if python is None:
        return None, "placement GDS skipped: ALIGN's python interpreter was not found"
    if not script.is_file():
        return None, f"placement GDS skipped: {script} not found"
    try:
        picked = best_variant(json.loads(dump_path.read_text()))
    except (OSError, ValueError):
        picked = None
    if picked is None:
        return None, "placement GDS skipped: no placement in __placer_dump__.json"
    variant, verilog = picked
    work = base / "work"
    out_dir = base / "preview"
    leaf_dir = out_dir / "leaves"
    shutil.rmtree(out_dir, ignore_errors=True)
    leaf_dir.mkdir(parents=True)
    leaves = _leaf_names(verilog)
    log = base / "gen_pl_gds.log"
    prims = await primitive_gds(python, work, leaf_dir, log, names=leaves, cancel=cancel)
    have = {a.metadata["cell"] for a in prims}
    for name in leaves:  # black-box leaves come from the user's GDS
        if (
            name not in have
            and blackbox_dir is not None
            and (blackbox_dir / f"{name}.gds").is_file()
        ):
            shutil.copyfile(blackbox_dir / f"{name}.gds", leaf_dir / f"{name}.gds")
    pl_json = out_dir / f"{variant}.placement_verilog.json"
    pl_json.write_text(json.dumps(verilog))
    final = out_dir / f"{variant}.placement.gds"
    own = out_dir / f"{variant}.placement.gds.json"
    if placement_preview_json(work, verilog, own):
        await convert_gds_json(python, [(own, final)], log, cancel=cancel)
        if final.is_file():
            return final, f"placement GDS of {variant}: {final}"
    ok = await _python(
        python,
        [str(script), "-p", str(pl_json), "-g", str(leaf_dir), "-t", variant],
        out_dir,
        log,
        timeout,
        cancel,
    )
    produced = out_dir / f"{variant}_out.gds"
    if not ok or not produced.is_file():
        tail = (
            " | ".join(log.read_text(errors="replace").strip().splitlines()[-3:])
            if log.is_file()
            else ""
        )
        return None, f"placement GDS failed: {tail}"
    produced.replace(final)
    return final, f"placement GDS of {variant}: {final}"


def top_variant_errors(work: Path, cell: str | None) -> Path | None:
    """The ``.errors`` file in ``work/3_pnr`` for ``cell`` (or the only one there)."""
    pnr = work / "3_pnr"
    if cell and (pnr / f"{cell}.errors").is_file():
        return pnr / f"{cell}.errors"
    found = sorted(pnr.glob("*.errors"))
    if cell:
        found = [f for f in found if f.stem.lower().startswith(cell.lower())] or found
    return found[0] if found else None


_IHP_MODEL = re.compile(r"sg13_(lv|hv)_[np]mos", re.I)


def uses_ihp_models(text: str) -> bool:
    return bool(_IHP_MODEL.search(text))
