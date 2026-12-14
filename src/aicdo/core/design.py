"""Design store: a named design remembers its netlist, layout, stage state and results.

Layout on disk::

    .aicdo/designs/<name>/design.json
    .aicdo/designs/<name>/files/...     netlist, uploads, exported layouts
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import shutil
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.artifact import Artifact
from aicdo.ir.backendname import BackendName
from aicdo.ir.cellspec import Constraints
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import header_ports, parse_spice

NETLIST_FILE = "netlist.sp"
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_DATA_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_FILE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.+-]{0,127}$")

_NETLIST_EXTS = (".sp", ".spice", ".cir", ".cdl", ".net", ".spi")


def netlist_file_name(name: str | None, default: str | None = None) -> str | None:
    """A safe netlist file name under files/ from user text: the basename, unsafe characters
    replaced by '_', ``.sp`` appended when it has no SPICE extension. None when `name` is empty
    and there is no `default` (the stem of `default` is used, with the same rules)."""
    raw = (name or "").strip() or (default or "").strip()
    if not raw:
        return None
    base = Path(raw.replace("\\", "/")).name
    base = re.sub(r"[^A-Za-z0-9_.+-]", "_", base).lstrip(".-+") or "netlist"
    if not base.lower().endswith(_NETLIST_EXTS):
        base += ".sp"
    return base[:128]


_GENERIC_STEMS = {"gen", "spec", "specs", "template", "default", "main", "params"}


def template_netlist_file(template: str) -> str:
    """The default netlist file name for a template: its name plus ``.sp``. A template file
    contributes its stem (or its folder's name when the stem is generic, as in ``inv/gen.yaml``),
    a dotted class path its last component, a plain id itself. ``netlist.sp`` when nothing is
    usable. The web UI mirrors this rule (`defaultNetlistFile`)."""
    t = template.strip().replace("\\", "/")
    parts = [p for p in t.split("/") if p]
    if t.lower().endswith((".yaml", ".yml")) and parts:
        stem = parts[-1].rsplit(".", 1)[0]
        if stem.lower() in _GENERIC_STEMS and len(parts) > 1:
            stem = parts[-2]
    elif parts:
        stem = parts[-1].rsplit(".", 1)[-1] if len(parts) == 1 else parts[-1]
    else:
        stem = ""
    return netlist_file_name(stem or "netlist") or NETLIST_FILE


StageStatusName = Literal["idle", "running", "done", "failed", "stale"]


class DesignError(Exception):
    pass


class DesignNotFound(DesignError, KeyError):
    pass


class DesignExists(DesignError):
    pass


class NetlistFileExists(DesignError):
    """The requested netlist file name is another file of the design (never overwritten)."""


class InvalidDesignName(DesignError, ValueError):
    pass


class InvalidDesignValue(InvalidDesignName):
    """A design field (PDK, top cell) the project cannot accept."""


class UnsafePath(DesignError, ValueError):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat()


class StageState(BaseModel):
    backend: BackendName | None = None
    action: str | None = None
    params: dict[str, object] = Field(default_factory=dict)
    status: StageStatusName = "idle"
    last_job: str | None = None
    outputs: list[Artifact] = Field(default_factory=list)
    summary: str = ""


class NetlistOrigin(BaseModel):
    """How the design netlist was made when a generator template did it (`netlist.from_template`):
    Cell creation of a template-driven backend takes the template and parameters from here, and a
    netlist edited since (its hash differs from `sha256`) is reported as stale."""

    op: str = "netlist.from_template"
    backend: BackendName | None = None
    template: str
    params: dict[str, object] = Field(default_factory=dict)
    job: str | None = None
    sha256: str = Field("", description="Hash of the netlist text the run produced")


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class Design(BaseModel):
    name: str
    pdk: str | None = None
    top: str | None = None
    netlist: str | None = Field(
        None, description="Netlist file relative to files/ (the SPICE text is the source of truth)"
    )
    netlist_name: str | None = Field(
        None,
        description="Original file name of an uploaded netlist (the text is stored as `netlist`); "
        "None for netlists typed in the editor or created otherwise",
    )
    netlist_origin: NetlistOrigin | None = Field(
        None, description="The template run that made the netlist, when one did (see NetlistOrigin)"
    )
    netlist_template: str | None = Field(
        None,
        description="Id of the netlist template (aicdo.templates) the netlist was started from; "
        "its metadata suggests a simulation testbench. Cleared when another netlist replaces it",
    )
    layout: LayoutRef | None = None
    constraints: Constraints | None = Field(
        None, description="Layout constraints (written by netlist.analyze, fed to place/create)"
    )
    abstracts: list[AbstractBlock] = Field(
        default_factory=list,
        description="Layouts made elsewhere that the cell stage uses as abstract blocks "
        "(AICL, native)",
    )
    stages: dict[str, StageState] = Field(default_factory=dict)
    created_at: str = Field(default_factory=_now)
    updated_at: str = Field(default_factory=_now)

    def stage(self, stage_id: str) -> StageState:
        return self.stages.setdefault(stage_id, StageState())


class FileInfo(BaseModel):
    name: str
    size: int


def check_pdk(name: str | None) -> str | None:
    """The canonical name of a shipped PDK (`ihp` -> `ihp-sg13g2`), `name` for a descriptor file;
    else `InvalidDesignValue` listing the known ones. `None` passes (the project default)."""
    if not name:
        return name
    from aicdo.pdks import available_pdks
    from aicdo.pdks.names import canonical_pdk

    known = available_pdks()
    if canonical_pdk(name) in known:
        return canonical_pdk(name)
    if Path(name).is_file():
        return name
    raise InvalidDesignValue(f"unknown PDK {name!r}; known PDKs: {', '.join(known)}")


def netlist_tops(text: str) -> list[str]:
    """The cells of netlist `text` that can be a design's top: its subckts, or for a flat
    netlist the xschem ``**.subckt`` header name."""
    nl = parse_spice(text)
    names = [s.name for s in nl.subckts]
    if not names and nl.devices:
        header = header_ports(text)[0]
        names = [header] if header else []
    return names


def detect_top(
    text: str, current: str | None = None, hint: str | None = None, replace: bool = False
) -> str | None:
    """The top cell of netlist `text`: `current` while the netlist still has it, else `hint`
    (a name the producing tool reported), else the only subckt (or the only one no other subckt
    instantiates), else the xschem header's ``**.subckt NAME``. A netlist with nothing to go by
    keeps `current` (``None`` when `replace`: a stale name would fail every later stage)."""
    nl = parse_spice(text)
    names = netlist_tops(text)
    by_lower = {n.lower(): n for n in names}
    for cand in (current, hint):
        if cand and cand.lower() in by_lower:
            return by_lower[cand.lower()]
    if len(names) == 1:
        return names[0]
    if names and nl.subckts:
        used = {d.model.lower() for s in nl.subckts for d in s.devices if d.model}
        roots = [n for n in names if n.lower() not in used]
        if len(roots) == 1:
            return roots[0]
    if not names and hint and replace:  # a flat netlist: the tool's own name for the circuit
        return hint
    return None if replace else current


class DesignStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._locks: dict[str, asyncio.Lock] = {}

    # -- paths ------------------------------------------------------------------
    @staticmethod
    def check_name(name: str) -> str:
        if not _NAME_RE.match(name) or name in (".", ".."):
            raise InvalidDesignName(
                f"invalid design name {name!r} (letters, digits, '_', '-', '.'; max 64)"
            )
        return name

    def dir(self, name: str) -> Path:
        return self.root / self.check_name(name)

    def files_dir(self, name: str) -> Path:
        return self.dir(name) / "files"

    def resolve_file(self, name: str, rel: str) -> Path:
        """A path inside the design's files/ folder; traversal and symlink escapes raise."""
        base = self.files_dir(name).resolve()
        target = (base / rel).resolve()
        if not rel or rel.startswith("/") or not target.is_relative_to(base) or target == base:
            raise UnsafePath(f"invalid file path {rel!r}")
        return target

    def netlist_path(self, design: Design) -> Path | None:
        if design.netlist is None:
            return None
        return self.resolve_file(design.name, design.netlist)

    # -- locking ------------------------------------------------------------------
    def lock(self, name: str) -> asyncio.Lock:
        return self._locks.setdefault(name, asyncio.Lock())

    async def update(self, name: str, fn: Callable[[Design], None]) -> Design:
        """Read-modify-write one design under its lock."""
        async with self.lock(name):
            design = self.get(name)
            fn(design)
            self.save(design)
            return design

    # -- CRUD -----------------------------------------------------------------------
    def exists(self, name: str) -> bool:
        return (self.dir(name) / "design.json").is_file()

    def create(
        self,
        name: str,
        pdk: str | None = None,
        top: str | None = None,
        netlist_text: str | None = None,
    ) -> Design:
        if self.exists(name):
            raise DesignExists(f"design {name!r} already exists")
        design = Design(name=name, pdk=pdk, top=top)
        self.files_dir(name).mkdir(parents=True, exist_ok=True)
        if netlist_text is not None:
            self.set_netlist(design, netlist_text)
        self.save(design)
        return design

    def get(self, name: str) -> Design:
        path = self.dir(name) / "design.json"
        if not path.is_file():
            raise DesignNotFound(f"unknown design {name!r}")
        return Design.model_validate_json(path.read_text())

    def list_designs(self) -> list[Design]:
        if not self.root.is_dir():
            return []
        out: list[Design] = []
        for d in sorted(self.root.iterdir()):
            if (d / "design.json").is_file():
                out.append(Design.model_validate_json((d / "design.json").read_text()))
        return out

    def save(self, design: Design) -> None:
        design.updated_at = _now()
        d = self.dir(design.name)
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / "design.json.tmp"
        tmp.write_text(json.dumps(design.model_dump(mode="json"), indent=2))
        tmp.replace(d / "design.json")

    def delete(self, name: str) -> Design:
        design = self.get(name)
        shutil.rmtree(self.dir(name))
        self._locks.pop(name, None)
        return design

    # -- files ----------------------------------------------------------------------
    def write_netlist(
        self, design: Design, text: str, name: str | None = None, file: str | None = None
    ) -> None:
        """Store the netlist text and mark every downstream stage stale (caller saves).

        `name` is the original file name when the text came from an uploaded file. `file` is the
        file name to store the netlist under in files/ (sanitised, see `netlist_file_name`); the
        default is the design's current netlist file (``netlist.sp`` for a new design). A `file`
        that is another file of the design raises `NetlistFileExists` (nothing is overwritten).
        When the name changes, the previous netlist file is removed (it held the old netlist).
        """
        target_name = netlist_file_name(file) if file else None
        target_name = target_name or design.netlist or NETLIST_FILE
        path = self.resolve_file(design.name, target_name)
        if path.exists() and target_name != design.netlist:
            raise NetlistFileExists(
                f"the file {target_name!r} already exists in design {design.name!r}; "
                "choose another netlist file name"
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        previous = design.netlist
        if previous and previous != target_name:
            old = self.resolve_file(design.name, previous)
            if old.is_file():
                old.unlink()
        design.netlist = target_name
        design.netlist_name = Path(name.replace("\\", "/")).name if name else None
        mark_downstream_stale(design, "netlist")
        design.stage("netlist").status = "done"

    def set_netlist(
        self,
        design: Design,
        text: str,
        name: str | None = None,
        hint: str | None = None,
        replace: bool = False,
        file: str | None = None,
    ) -> None:
        """`write_netlist`, plus keep `top` valid for the new text (see `detect_top`).

        `replace`: the text replaces the netlist of another circuit (From template, From
        schematic, Convert, import), so a `top` that cannot be found in it is cleared."""
        self.write_netlist(design, text, name, file)
        design.top = detect_top(text, design.top, hint, replace)
        if replace:
            design.netlist_template = None

    def set_top(self, design: Design, top: str | None) -> None:
        """Change the top cell (caller saves). With a netlist, `top` must be one of its subckts;
        every stage after the netlist goes stale."""
        top = (top or "").strip() or None
        if top is not None:
            text = self.read_netlist(design)
            tops = netlist_tops(text) if text else []
            if tops and top.lower() not in {t.lower() for t in tops}:
                raise InvalidDesignValue(
                    f"top {top!r} is not a subcircuit of the netlist ({', '.join(tops)})"
                )
            top = next((t for t in tops if t.lower() == top.lower()), top)
        if top != design.top:
            design.top = top
            mark_downstream_stale(design, "netlist")

    def set_abstracts(self, design: Design, blocks: list[AbstractBlock]) -> None:
        """Declare the design's abstract blocks (caller saves); the cell stage and later go stale.

        A block taken ``from_design`` must name another existing design.
        """
        seen: set[str] = set()
        for b in blocks:
            if b.cell in seen:
                raise DesignError(f"abstract cell {b.cell!r} is declared twice")
            seen.add(b.cell)
            if b.from_design is not None:
                if b.from_design == design.name:
                    raise DesignError(f"abstract {b.cell!r}: a design cannot contain itself")
                if not self.exists(b.from_design):
                    raise DesignNotFound(f"abstract {b.cell!r}: unknown design {b.from_design!r}")
        design.abstracts = blocks
        mark_downstream_stale(design, "netlist")

    def read_netlist(self, design: Design) -> str | None:
        path = self.netlist_path(design)
        return path.read_text() if path is not None and path.is_file() else None

    def uploads_dir(self, name: str) -> Path:
        return self.dir(name) / "uploads"

    # -- data files (JSON sidecars the UI keeps per design, e.g. the schematic layout) ----------
    def data_path(self, name: str, key: str) -> Path:
        """`<design>/data/<key>.json`; the key is a plain name (no path separators)."""
        if not _DATA_KEY_RE.match(key):
            raise UnsafePath(f"invalid data key {key!r}")
        return self.dir(name) / "data" / f"{key}.json"

    def read_data(self, name: str, key: str) -> object | None:
        """The stored JSON value, or None when the design has no such file."""
        path = self.data_path(name, key)
        if not path.is_file():
            return None
        value: object = json.loads(path.read_text())
        return value

    def write_data(self, name: str, key: str, value: object) -> None:
        path = self.data_path(name, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(value, indent=2))
        tmp.replace(path)

    def delete_data(self, name: str, key: str) -> bool:
        path = self.data_path(name, key)
        if not path.is_file():
            return False
        path.unlink()
        return True

    def save_upload_batch(
        self, name: str, items: list[tuple[str, bytes]], batch: str | None = None
    ) -> tuple[str, list[tuple[str, Path, int]]]:
        """Store several uploaded files together under uploads/<batch>/ (a schematic + symbols).

        Names are reduced to a safe basename; a duplicate name gets a numeric suffix. Returns the
        batch id and (stored name, absolute path, size) per file.
        """
        from aicdo.core.files import UnsafeFsPath, safe_upload_name

        stamp = batch or f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
        if not _FILE_RE.match(stamp):
            raise UnsafePath(f"invalid batch name {stamp!r}")
        folder = self.uploads_dir(name) / stamp
        folder.mkdir(parents=True, exist_ok=True)
        out: list[tuple[str, Path, int]] = []
        used: set[str] = set()
        for filename, data in items:
            try:
                base = safe_upload_name(filename)
            except UnsafeFsPath as exc:
                raise UnsafePath(str(exc)) from None
            stored, n = base, 1
            while stored in used:
                stem, dot, ext = base.partition(".")
                stored, n = f"{stem}_{n}{dot}{ext}", n + 1
            used.add(stored)
            path = folder / stored
            path.write_bytes(data)
            out.append((stored, path, len(data)))
        return stamp, out

    def save_file(self, name: str, filename: str, data: bytes) -> str:
        """Store an uploaded file under files/ (basename only); returns its relative name."""
        base = Path(filename.replace("\\", "/")).name
        if not _FILE_RE.match(base):
            raise UnsafePath(f"invalid file name {filename!r}")
        path = self.resolve_file(name, base)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return base

    def list_files(self, name: str) -> list[FileInfo]:
        base = self.files_dir(name).resolve()
        if not base.is_dir():
            return []
        return [
            FileInfo(name=p.relative_to(base).as_posix(), size=p.stat().st_size)
            for p in sorted(base.rglob("*"))
            if p.is_file() and p.resolve().is_relative_to(base)
        ]


#: Pipeline order of the stage ids (kept here so the store can mark staleness).
STAGE_ORDER = ("netlist", "cell", "placing", "routing", "verification", "simulation", "generation")


def mark_downstream_stale(design: Design, stage: str) -> None:
    """Stages after `stage` that already ran (done or failed) become stale."""
    if stage not in STAGE_ORDER:
        return
    idx = STAGE_ORDER.index(stage)
    for later in STAGE_ORDER[idx + 1 :]:
        st = design.stages.get(later)
        if st is not None and st.status in ("done", "failed"):
            st.status = "stale"
