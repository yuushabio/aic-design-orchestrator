"""Data for the web layout viewer: a GDS dumped by KLayout as JSON, DRC markers, routed nets.

`resolve_gds` finds the GDS behind a design layout; `dump_view` runs the generated KLayout
script (`layout.view_dump`) and caches the JSON under `<project>/.aicdo/layoutview/` keyed by
the file path, mtime, size, cell, shape limit and layer-properties file.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, model_validator

from aicdo.backends.klayout.parsers import parse_lyrdb_markers, split_rule_description
from aicdo.backends.klayout.scripts import build_script
from aicdo.core import runner
from aicdo.core.design import Design
from aicdo.core.stages import StageError
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.physical import Routing
from aicdo.pdks import load_pdk

if TYPE_CHECKING:
    from aicdo.core.engine import Engine

DEFAULT_MAX_SHAPES = 200_000
_CACHE_VERSION = 2
#: one lock per dump key (project state dir + cache key): see `dump_view`
_DUMP_LOCKS: dict[str, asyncio.Lock] = {}

PALETTE = [
    "#e6194b", "#3cb44b", "#4363d8", "#f58231", "#911eb4", "#46f0f0",
    "#f032e6", "#bcf60c", "#fabebe", "#008080", "#e6beff", "#9a6324",
]  # fmt: skip


class ViewError(Exception):
    """The layout cannot be shown; `status` is the HTTP code to answer with."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


class CellNode(BaseModel):
    name: str
    children: list[str] = Field(default_factory=list)


class ViewLayer(BaseModel):
    key: str = Field(description="`layer/datatype`")
    layer: int
    datatype: int
    name: str
    color: str
    frame: str
    pattern: str = Field(description="solid, hollow, dots, hatch-l, hatch-r or cross")
    boxes: list[int] = Field(default_factory=list, description="x1,y1,x2,y2 per box (dbu)")
    polys: list[list[int]] = Field(default_factory=list, description="x,y,... per polygon (dbu)")
    count: int = 0
    pin: bool = Field(False, description="A pin-purpose layer (its name says `pin`)")


class ViewLabel(BaseModel):
    text: str
    layer: int
    datatype: int
    x: int
    y: int
    size: int = Field(0, description="Text height (dbu); 0 when the file gives none")
    angle: int = Field(0, description="Rotation in quarter turns, composed with the instance path")
    depth: int = Field(0, description="0 = a label of the shown cell, n = n instance levels down")
    cell: str = Field("", description="The cell the label is drawn in")


class NetWire(BaseModel):
    net: str
    layer: str
    width: int
    points: list[int] = Field(description="x,y,... centre-line (dbu)")


class NetVia(BaseModel):
    net: str
    via: str
    x: int
    y: int


class NetData(BaseModel):
    wires: list[NetWire] = Field(default_factory=list)
    vias: list[NetVia] = Field(default_factory=list)
    unrouted: list[str] = Field(default_factory=list)


class LayoutView(BaseModel):
    dbu: float = Field(description="Database unit in um")
    cell: str
    tops: list[str]
    cells: list[CellNode]
    bbox: list[int] = Field(description="x1,y1,x2,y2 (dbu)")
    layers: list[ViewLayer]
    labels: list[ViewLabel] = Field(default_factory=list)
    total_shapes: int
    shown_shapes: int
    truncated: bool = False
    nets: NetData | None = Field(None, description="Per-net routing (native layouts only)")


class MarkerShape(BaseModel):
    kind: str
    points: list[list[float]] = Field(description="[x, y] pairs in um")


class MarkerItem(BaseModel):
    cell: str = ""
    shapes: list[MarkerShape]
    bbox: list[float] = Field(description="x1,y1,x2,y2 in um")


class MarkerCategory(BaseModel):
    name: str
    description: str = ""
    title: str = Field("", description="The rule text of `description` without section and limit")
    limit: str = Field("", description="The rule's limit as the deck states it, e.g. `0.21 um`")
    count: int
    items: list[MarkerItem]

    @model_validator(mode="after")
    def _split_description(self) -> MarkerCategory:
        if self.description and not (self.title or self.limit):
            self.title, self.limit = split_rule_description(self.name, self.description)
        return self


class MarkerSet(BaseModel):
    job: str
    file: str
    top_cell: str = ""
    categories: list[MarkerCategory]
    truncated: bool = False


# ---- layer properties -------------------------------------------------------------


def _pattern(dither: str) -> str:
    m = re.fullmatch(r"([IC])(\d+)", dither.strip())
    if m is None:
        return "solid"
    n = int(m.group(2))
    if m.group(1) == "C":  # custom patterns are not parsed; spread them over the hatchings
        return ("hatch-l", "hatch-r", "cross", "dots")[n % 4]
    if n == 0:
        return "hollow"
    if n == 1:
        return "solid"
    if n in (2, 3):
        return "dots"
    if 4 <= n <= 6:
        return "hatch-l"
    if 7 <= n <= 9:
        return "hatch-r"
    if 10 <= n <= 14:
        return "cross"
    return "dots"


def parse_lyp(path: str | Path) -> list[dict[str, Any]]:
    """Layer entries of a KLayout `.lyp` in file order: key, name, color, frame, pattern.

    Wildcard sources (`*/*`) and groups without a source are skipped.
    """
    root = ET.parse(path).getroot()
    out: list[dict[str, Any]] = []
    for props in root.iter():
        if props.tag not in ("properties", "group-members"):
            continue
        src = (props.findtext("source") or "").split("@")[0].strip()
        m = re.fullmatch(r"(\d+)/(\d+)", src)
        if m is None:
            continue
        fill = (props.findtext("fill-color") or props.findtext("frame-color") or "#888888").strip()
        frame = (props.findtext("frame-color") or fill).strip()
        out.append(
            {
                "key": f"{int(m.group(1))}/{int(m.group(2))}",
                "name": (props.findtext("name") or "").strip(),
                "color": fill,
                "frame": frame,
                "pattern": _pattern(props.findtext("dither-pattern") or "I1"),
            }
        )
    return out


def _styled(raw: list[dict[str, Any]], lyp: list[dict[str, Any]]) -> list[ViewLayer]:
    """Merge dumped layers with lyp styles; lyp order first (top of the list), then the rest."""
    by_key = {f"{r['layer']}/{r['datatype']}": r for r in raw}
    out: list[ViewLayer] = []
    for entry in lyp:
        r = by_key.pop(entry["key"], None)
        if r is None:
            continue
        out.append(_layer(r, entry, r.get("gds_name") or ""))
    for i, key in enumerate(sorted(by_key, key=lambda k: tuple(map(int, k.split("/"))))):
        r = by_key[key]
        color = PALETTE[i % len(PALETTE)]
        style = {"name": r.get("gds_name") or key, "color": color, "frame": color}
        out.append(_layer(r, {**style, "pattern": "solid"}, key))
    return out


_PIN_NAME = re.compile(r"(^|[^a-z])pins?($|[^a-z])", re.IGNORECASE)


def _layer(r: dict[str, Any], style: dict[str, Any], fallback: str) -> ViewLayer:
    return ViewLayer(
        key=f"{r['layer']}/{r['datatype']}",
        layer=r["layer"],
        datatype=r["datatype"],
        name=style.get("name") or fallback or f"{r['layer']}/{r['datatype']}",
        color=style["color"],
        frame=style["frame"],
        pattern=style["pattern"],
        boxes=r["boxes"],
        polys=r["polys"],
        count=r["count"],
        pin=bool(_PIN_NAME.search(style.get("name") or fallback or "")),
    )


# ---- resolving ----------------------------------------------------------------------


async def resolve_gds(eng: Engine, design: Design) -> tuple[str, str | None]:
    """The GDS file and cell behind a design's layout (exporting a session layout if needed)."""
    ref = design.layout
    if ref is None:
        raise ViewError("the design has no layout yet")
    gds = ref.gds_path()
    if gds is None:
        if ref.kind == "session":
            try:
                gds = await eng.flow.export_cached(design)
            except StageError as exc:
                raise ViewError(str(exc)) from None
        else:
            raise ViewError(f"this {ref.kind} layout has no GDS yet; run the next stage first")
    if not Path(gds).is_file():
        raise ViewError(f"layout file {gds!r} does not exist", 404)
    return gds, ref.preview_cell or ref.cell


def lyp_for(eng: Engine, pdk: str | None) -> Path | None:
    name = pdk or eng.project.config.pdk
    if not name:
        return None
    try:
        desc = load_pdk(name, eng.project.config.pdk_root, eng.project.config.pdk_roots)
        lyp = desc.resolve(desc.layer_properties)
    except (FileNotFoundError, ValueError):
        return None
    return lyp if lyp is not None and lyp.is_file() else None


# ---- dumping ------------------------------------------------------------------------


def _cache_key(gds: Path, cell: str | None, max_shapes: int, lyp: Path | None) -> str:
    st = gds.stat()
    parts = [str(_CACHE_VERSION), str(gds.resolve()), str(st.st_mtime_ns), str(st.st_size)]
    parts += [cell or "", str(max_shapes)]
    if lyp is not None:
        parts += [str(lyp), str(lyp.stat().st_mtime_ns)]
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:24]


async def dump_view(
    eng: Engine,
    gds: str,
    cell: str | None = None,
    max_shapes: int = DEFAULT_MAX_SHAPES,
    pdk: str | None = None,
) -> bytes:
    """JSON (`LayoutView` without nets) for a GDS file, from the cache or a KLayout batch run."""
    path = Path(gds)
    lyp = lyp_for(eng, pdk)
    work = eng.project.state_dir / "layoutview"
    work.mkdir(parents=True, exist_ok=True)
    key = _cache_key(path, cell, max_shapes, lyp)
    cached = work / f"{key}.json"
    if cached.is_file():
        return cached.read_bytes()
    # one dump per key at a time: the canvas asks for the same view in parallel, and the
    # run's script, params and result files must not be shared between two runs
    async with _DUMP_LOCKS.setdefault(f"{work}/{key}", asyncio.Lock()):
        if cached.is_file():
            return cached.read_bytes()
        data = await _run_dump(eng, path, cell, max_shapes, work, key)
    return _finish_view(data, lyp, cached)


def _log_tail(log: Path, lines: int = 8) -> str:
    try:
        text = log.read_text(errors="replace")
    except OSError:
        return ""
    return " | ".join(ln.strip() for ln in text.strip().splitlines()[-lines:] if ln.strip())


async def _run_dump(
    eng: Engine, path: Path, cell: str | None, max_shapes: int, work: Path, key: str
) -> dict[str, Any]:
    """Run the KLayout dump script once; the result dict. Raises `ViewError` with KLayout's own
    message (the script's error, else the tail of its log)."""
    run = f"{key}.{uuid.uuid4().hex[:8]}"
    script, params = work / f"{run}.py", work / f"{run}.params.json"
    result, log = work / f"{run}.out", work / f"{run}.log"
    script.write_text(build_script("layout.view_dump"))
    params.write_text(
        json.dumps({"gds_path": str(path.resolve()), "cell": cell, "max_shapes": max_shapes})
    )
    binary = str(eng.project.config.backend_settings("klayout").get("binary") or "klayout")
    argv = [binary, "-b", "-nc", "-zz", "-r", str(script)]
    argv += ["-rd", f"params={params}", "-rd", f"result={result}"]
    res = await runner.run_tool(argv, cwd=work, timeout=300, log_path=log)
    data: dict[str, Any] = {}
    if result.is_file():
        try:
            data = json.loads(result.read_text())
        except ValueError:
            data = {}
    if not (res.ok and data.get("ok")):
        why = data.get("error") or res.error or _log_tail(log) or "klayout wrote no result"
        code = f" (exit code {res.returncode})" if res.returncode else ""
        timed = " (timed out)" if res.timed_out else ""
        # the run's files stay for inspection: the log path is in the message
        raise ViewError(f"layout dump failed: {why}{code}{timed}; log {log}")
    for f in (script, params, result, log):
        f.unlink(missing_ok=True)
    return data


def _finish_view(data: dict[str, Any], lyp: Path | None, cached: Path) -> bytes:
    styles = parse_lyp(lyp) if lyp is not None else []
    view = LayoutView(
        dbu=data["dbu"],
        cell=data["cell"],
        tops=data["tops"],
        cells=[CellNode(**c) for c in data["cells"]],
        bbox=data["bbox"],
        layers=_styled(data["layers"], styles),
        labels=[ViewLabel(**lb) for lb in data["labels"]],
        total_shapes=data["total_shapes"],
        shown_shapes=data["shown_shapes"],
        truncated=data["truncated"],
    )
    body = view.model_dump_json(exclude={"nets"}).encode()
    tmp = cached.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_bytes(body)
    os.replace(tmp, cached)
    return body


# ---- nets and markers -----------------------------------------------------------------


def routing_nets(ref: LayoutRef | None) -> NetData | None:
    """Per-net wires of a native layout from `<run_dir>/routing.json` (the `Routing` IR).

    The coordinates are the engine's integer dbu, the unit of the layout's GDS.
    """
    if ref is None:
        return None
    if ref.kind == "native" and ref.run_dir:
        run = Path(ref.run_dir)
    elif ref.kind == "gds" and ref.path:  # a routed GDS written into a native run directory
        run = Path(ref.path).resolve().parent
        if not (run / "problem.json").is_file():
            return None
    else:
        return None
    f = run / "routing.json"
    if not f.is_file():
        return None
    placement = run / "placement.json"
    if placement.is_file() and placement.stat().st_mtime_ns > f.stat().st_mtime_ns:
        return None  # the routing predates the current placement
    return nets_from_file(f)


def nets_from_file(f: Path) -> NetData | None:
    """Per-net wires from a ``routing.json`` file (None if missing or invalid)."""
    if not f.is_file():
        return None
    try:
        routing = Routing.model_validate_json(f.read_text())
    except ValueError:
        return None
    return NetData(
        wires=[
            NetWire(
                net=w.net,
                layer=w.layer,
                width=w.width,
                points=[c for p in w.points for c in (p.x, p.y)],
            )
            for w in routing.wires
        ],
        vias=[NetVia(net=v.net, via=v.via, x=v.x, y=v.y) for v in routing.vias],
        unrouted=list(routing.unrouted),
    )


def with_nets(body: bytes, nets: NetData | None) -> bytes:
    """Splice a `nets` member into the serialized view without re-parsing it."""
    if nets is None:
        return body
    return body[:-1] + b',"nets":' + nets.model_dump_json().encode() + b"}"


def find_lyrdb(run_dir: str | Path) -> Path | None:
    files = sorted(Path(run_dir).rglob("*.lyrdb"))
    return files[0] if files else None


AICL_MARKERS = "aicl_drc_markers.json"  # written by the aicl backend after a drc
VIRTUOSO_MARKERS = "virtuoso_drc_markers.json"  # Calibre/PVS DRC (same shape)


def _load_aicl_markers(job_id: str, f: Path) -> MarkerSet:
    try:
        data = json.loads(f.read_text())
        return MarkerSet(
            job=job_id,
            file=f.name,
            top_cell=data.get("top_cell", ""),
            categories=[MarkerCategory(**c) for c in data["categories"]],
            truncated=bool(data.get("truncated", False)),
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise ViewError(f"cannot parse {f.name}: {exc}", 422) from None


def load_markers(job_id: str, run_dir: str | Path) -> MarkerSet:
    f = find_lyrdb(run_dir)
    if f is None:
        for name in (AICL_MARKERS, VIRTUOSO_MARKERS):
            found = sorted(Path(run_dir).rglob(name))
            if found:
                return _load_aicl_markers(job_id, found[0])
        raise ViewError(f"job {job_id} has no .lyrdb DRC report", 404)
    try:
        data = parse_lyrdb_markers(f)
    except ET.ParseError as exc:
        raise ViewError(f"cannot parse {f.name}: {exc}", 422) from None
    return MarkerSet(
        job=job_id,
        file=f.name,
        top_cell=data["top_cell"],
        categories=[MarkerCategory(**c) for c in data["categories"]],
        truncated=data["truncated"],
    )
