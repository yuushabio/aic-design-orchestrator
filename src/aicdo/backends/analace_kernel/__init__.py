"""ANALACE Kernel backend: drives the ANALACE Kernel worker (`aicl.headless/1`) out of process.

One long-lived ``analace-kernel-headless serve`` subprocess per aicdo project, talking JSON
lines on stdio (see `worker`). Never imports or copies AICL code; see
docs/backends/analace-kernel.md.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aicdo.backends.aicl import commands, shared
from aicdo.backends.aicl import placement as editor_placement
from aicdo.backends.aicl.client import AbstractError
from aicdo.backends.analace_kernel import algorithms as algos
from aicdo.backends.analace_kernel import imports, symroute
from aicdo.backends.analace_kernel import placement as lplacement
from aicdo.backends.analace_kernel.worker import (
    DEFAULT_TIMEOUT,
    PROTOCOL,
    Worker,
    WorkerDied,
    WorkerError,
    WorkerTimeout,
    WorkerUnavailable,
    default_command,
    split_command,
)
from aicdo.backends.base import (
    AlgorithmInfo,
    Backend,
    BackendContext,
    CapabilityInfo,
    ProbeResult,
    UnsupportedOperation,
    unavailable,
)
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.cellspec import Constraints, PlacementStyle
from aicdo.ir.devicelib import DeviceLibrary, LibraryError
from aicdo.ir.handoff import (
    HandoffError,
    box_overlaps,
    group_positions,
    library_fits,
    members_of,
)
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.physical import Placement, PlacementSymmetry
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    DrcResult,
    ExportLayoutRequest,
    LayoutRefResult,
    LvsRequest,
    LvsResult,
    PlaceRequest,
    ReleaseRequest,
    RouteRequest,
)
from aicdo.pdks.names import IHP, SKY130

__all__ = ["AnalaceKernelBackend"]

NAME = "analace-kernel"

_SUPPORTED = [
    "layout.export_gds",
    "layout.create_from_netlist",
    "layout.place",
    "layout.route",
    "layout.release",
    "verify.drc",
    "verify.lvs",
]
_ENGINE_TTL = 60.0  # seconds a fetched `engines` catalogue is reused
_STYLE_WORD = {
    PlacementStyle.LINEAR: "linear",
    PlacementStyle.INTERDIGITATED: "interdigitated",
    PlacementStyle.COMMON_CENTROID: "common-centroid",
}
#: composer styles the kernel builds a matching group with
GROUP_STYLES = tuple(_STYLE_WORD)
_CELL_NAME = re.compile(r"^[\w.\-\[\]]+$")
PIN_JOIN_MODES = ("must_join", "off")

_log = logging.getLogger(__name__)


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name) or "design"


def canvas_part(name: str) -> str:
    """A design-name part the kernel accepts (letters, digits, ``_``). A name that had other
    characters gets a short hash of the original, so two names never collide."""
    clean = re.sub(r"[^A-Za-z0-9_]", "_", name) or "design"
    if clean == name:
        return clean
    return f"{clean}_{hashlib.sha1(name.encode()).hexdigest()[:6]}"


def _um(v: float) -> str:
    return f"{v:g}"


@dataclass
class PublishedSymmetry:
    """A placement's published symmetry with what maps it onto the kernel design."""

    symmetry: PlacementSymmetry | None
    cell_of: Callable[[str], str | None]
    offset_um: float = 0.0
    supply: tuple[str, ...] = ()
    notes: list[str] = field(default_factory=list)

    @classmethod
    def of(
        cls, pl: Placement, cellmap: Mapping[str, list[str]], offset_um: float, library: bool
    ) -> PublishedSymmetry:
        """Frame: the design's coordinates are the placement's (um) minus ``offset_um`` (the
        placement's lower-left when the cells are rebuilt; none on a device library, where the
        cells sit as placed). Names: the cell holding the device, as `placement.apply` names it."""
        owner = {d.lower(): c for c, members in cellmap.items() for d in members}
        src = pl.source
        entry_devs: dict[str, list[str]] = {}
        for dev, entry in (src.devices if src else {}).items():
            entry_devs.setdefault(entry, []).append(dev)

        def cell_of(name: str) -> str | None:
            for cand in (name, *entry_devs.get(name, [])):
                low = cand.lower()
                if low in owner:
                    return owner[low]
                if low.removeprefix("x") in owner:
                    return owner[low.removeprefix("x")]
            return None

        notes = []
        if library and pl.symmetry is not None and pl.symmetry.axis_um is not None:
            notes.append(
                "note: route_symmetry=placer: the axis is passed as the placer made it; the cells "
                "sit as placed on the device library (shape-box margins not adjusted)"
            )
        return cls(pl.symmetry, cell_of, offset_um, (), notes)


def _flat_stats(stats: Any, prefix: str = "route_stat") -> dict[str, float | int | str]:
    """The numeric entries of the router's ``stats`` (nested keys joined with ``_``)."""
    out: dict[str, float | int | str] = {}
    if isinstance(stats, Mapping):
        for k, v in stats.items():
            key = f"{prefix}_{re.sub(r'[^A-Za-z0-9]+', '_', str(k)).strip('_')}"
            if isinstance(v, bool):
                out[key] = int(v)
            elif isinstance(v, int | float):
                out[key] = v
            elif isinstance(v, Mapping):
                out.update(_flat_stats(v, key))
    return out


class AnalaceKernelBackend(Backend):
    name = NAME
    title = "ANALACE Kernel"
    # newest first: renamed from `aicl-kernel`, which was renamed from `aicl-local`
    aliases = ("aicl-kernel", "aicl-local")
    pdks = {IHP: None, SKY130: None}

    def __init__(self) -> None:
        #: project root -> (command signature, worker)
        self._workers: dict[str, tuple[tuple[Any, ...], Worker]] = {}
        self._engines: tuple[float, str, list[dict[str, Any]]] | None = None
        #: workers replaced by a settings change, shut down on the next call
        self._retired: list[Worker] = []
        #: Why `algorithms()` last came back empty.
        self.algorithms_reason = ""

    # ------------------------------------------------------------ capabilities

    def capabilities(self) -> dict[str, CapabilityInfo]:
        caps = {op: CapabilityInfo(features={"session": True}) for op in _SUPPORTED}
        session = {"session": True, "abstracts": True}
        caps["layout.create_from_netlist"] = CapabilityInfo(
            features={
                **session,
                "render_options": [
                    {
                        "options": {"export_gds": True},
                        "design_options": {"canvas": "aicdo_{design}_cells"},
                    }
                ],
                "gallery": {"devices_hint": True},
            },
            note="design.from_netlist in the headless worker (design name = options.canvas, "
            "else aicdo_<name>); the design lives in the worker's memory until "
            "layout.release or a worker restart",
        )
        caps["layout.place"] = CapabilityInfo(
            features={**session, "exports_placement": True, "consumes_device_library": True},
            note="a session ref from analace-kernel: place [placer, options] (legalize with "
            "options.legalize=true); then placement.export -> placement.json (kind placement). "
            "A layout with a device library (any backend's) is imported as abstract cells and "
            "built first, then placed",
        )
        caps["layout.route"] = CapabilityInfo(
            features={
                **session,
                "export_gds": True,
                "placement_from": True,
                "handoff_fallback": "on a fresh AICL design with its own devices",
                "handoff_library": "on the {producer} device cells (abstracts from the "
                "device library) in the local AICL worker",
            },
            note="needs a session ref from analace-kernel (not a GDS): route [router, options]; "
            "failed nets make the job not ok. With placement_path (stage param placement_from) "
            "it builds a fresh design, placement.apply the other backend's placement, then routes",
        )
        caps["layout.release"] = CapabilityInfo(
            features=session, note="releases the design in the worker (idempotent)"
        )
        return caps

    # ------------------------------------------------------------ worker

    @staticmethod
    def _state_dir(ctx: BackendContext) -> Path:
        """`.aicdo/analace-kernel`; a state dir of an old id is renamed to it once (warned)."""
        base = Path(ctx.project_root) / ".aicdo"
        new = base / NAME
        if not new.exists():
            for old in AnalaceKernelBackend.aliases:
                if (base / old).is_dir():
                    with contextlib.suppress(OSError):
                        (base / old).rename(new)
                        _log.warning("renamed the state dir .aicdo/%s to .aicdo/%s", old, NAME)
                        break
        return new

    def _worker(self, ctx: BackendContext) -> Worker:
        """The project's worker (not started yet); `WorkerUnavailable` when no command is set."""
        s = ctx.settings
        work_dir = str(s.get("work_dir") or os.environ.get("AICL_COP_WORK_DIR") or "") or None
        argv = split_command(s.get("command")) or default_command(work_dir) or []
        if not argv:
            raise WorkerUnavailable(
                "no worker command: searched PATH and <work_dir>/.venv/bin for "
                "analace-kernel-headless, and <work_dir>/analace_kernel; install "
                "analace-kernel-headless (the analace_kernel package), or set `command` (argv) and "
                "`work_dir` under "
                "[backends.analace-kernel]"
            )
        env: dict[str, str] = {str(k): str(v) for k, v in dict(s.get("env") or {}).items()}
        if work_dir:
            root = Path(work_dir).expanduser()
            env.setdefault("AICL_COP_WORK_DIR", str(root))
            if (root / "analace_kernel").is_dir():
                # a checkout without an installed package: the interpreter finds it by path
                env.setdefault("PYTHONPATH", str(root))
        timeout = float(s.get("timeout_s") or DEFAULT_TIMEOUT)
        key = str(ctx.project_root)
        sig = (tuple(argv), tuple(sorted(env.items())), timeout)
        have = self._workers.get(key)
        if have is not None and have[0] == sig:
            return have[1]
        state = self._state_dir(ctx)
        state.mkdir(parents=True, exist_ok=True)
        w = Worker(argv, env=env, cwd=state, log_path=state / "worker.log", timeout=timeout)
        self._workers[key] = (sig, w)
        if have is not None:  # settings changed: the old worker goes on the next call
            self._retired.append(have[1])
        return w

    async def _session(self, ctx: BackendContext, process: str | None = None) -> Worker:
        """The worker with a session open for ``process`` (from the context's PDK by default)."""
        while self._retired:
            await self._retired.pop().aclose()
        w = self._worker(ctx)
        process = process or commands.map_process(ctx.pdk or "ihp-sg13g2")
        if not w.running or w.process != process:
            ctx.log(
                f"worker: {' '.join(w.argv)} (cwd={w.cwd}, log={w.log_path}); "
                f"opening a session for process {process}"
            )
            lib = self._state_dir(ctx) / "library"
            lib.mkdir(parents=True, exist_ok=True)
            await w.call("open", {"process": process, "library": str(lib)})
            w.process = process
            w.abstracts = {}
        return w

    async def aclose(self) -> None:
        """Shut every worker down."""
        workers = [w for _, w in self._workers.values()]
        self._workers.clear()
        workers.extend(self._retired)
        self._retired = []
        for w in workers:
            await w.aclose()

    # ------------------------------------------------------------ catalogue

    async def _engine_list(self, ctx: BackendContext) -> list[dict[str, Any]] | None:
        now = time.monotonic()
        key = str(ctx.project_root)
        if self._engines and self._engines[1] == key and now - self._engines[0] < _ENGINE_TTL:
            return self._engines[2]
        try:
            w = self._worker(ctx)
            engines: list[dict[str, Any]] = []
            for kind in ("placer", "router"):
                got = await w.call("engines", {"kind": kind}, 120)
                engines.extend(got.get("engines", []))
        except (WorkerUnavailable, WorkerError, WorkerDied, WorkerTimeout) as exc:
            self.algorithms_reason = str(exc)
            return None
        self.algorithms_reason = ""
        self._engines = (now, key, engines)
        return engines

    async def algorithms(self, kind: str, ctx: BackendContext) -> list[AlgorithmInfo]:
        if kind == "cell":
            from aicdo.backends.algorithms import algorithm, prop
            from aicdo.ir.constraint_schema import constraint_fields

            return [
                algorithm(
                    "build",
                    "The ANALACE Kernel `design.from_netlist`: builds the design for a process; "
                    "devices of one structure are grouped into one cell unless "
                    "split_structures is on.",
                    {
                        "canvas": prop("string", "Design name (default aicdo_<name>)"),
                        "split_structures": {
                            "type": "boolean",
                            "default": False,
                            "title": "One cell per device",
                            "description": "Build every automatically detected multi-device "
                            "structure (a pair sharing a diffusion) as one cell per device. "
                            "Groups cannot be split after the build, and a placement export "
                            "needs per-device cells to be routed by another backend.",
                        },
                        "size_scale": {
                            "type": "number",
                            "default": 1.0,
                            "exclusiveMinimum": 0,
                            "title": "Size scale",
                            "description": "Factor on the device sizes of the netlist (W and "
                            "L) when the kernel builds the cells; 1 builds them as written.",
                            "x-group": "Kernel build",
                        },
                        "import_digital_cells": {
                            "type": "boolean",
                            "default": False,
                            "title": "Import digital cells",
                            "description": "Let the kernel import the standard cells that "
                            "digital subcircuits of the netlist refer to.",
                            "x-group": "Kernel build",
                        },
                        "arrange": {
                            "type": "string",
                            "enum": list(editor_placement.ARRANGE_CHOICES),
                            "default": "side by side",
                            "title": "Arrange cells",
                            "description": "side by side: the new cells are put in a wrapped, "
                            "roughly square row in netlist order with a 2 um gap "
                            "(placement.apply; no placer, no legalize). as built: the worker's "
                            "own pile at the origin. Placing re-places everything either way.",
                        },
                        # each group is built as one cell by the kernel's composer of its
                        # style (design.from_netlist `groups`); the path names the subcircuit
                        **constraint_fields(["matching_groups"], styles=GROUP_STYLES, path=True),
                    },
                    label="AICL build (local)",
                    default=True,
                )
            ]
        if kind not in ("placer", "router"):
            return []
        engines = await self._engine_list(ctx)
        return algos.algorithms_from_engines(engines, kind) if engines else []

    async def _catalogue(self, ctx: BackendContext) -> dict[str, list[AlgorithmInfo]]:
        """The placer/router catalogue (cached), to resolve engine names and check options."""
        engines = await self._engine_list(ctx)
        if not engines:
            return {}
        return {k: algos.algorithms_from_engines(engines, k) for k in ("placer", "router")}

    # ------------------------------------------------------------ probe

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        details: dict[str, Any] = {}
        try:
            w = self._worker(ctx)
        except WorkerUnavailable as exc:
            return unavailable(f"[backends.analace-kernel] worker not configured: {exc}")
        details["command"] = list(w.argv)
        first = Path(w.argv[0])
        if first.is_absolute() and not first.is_file():
            return unavailable(
                f"worker command not found: {first} ([backends.analace-kernel] python / worker "
                "command); set it to the interpreter of the AICL worker venv",
                **details,
            )
        if not first.is_absolute() and shutil.which(w.argv[0]) is None:
            return unavailable(
                f"worker command not found: {first} ([backends.analace-kernel] python / worker "
                "command); set it to the interpreter of the AICL worker venv",
                **details,
            )
        details["log"] = str(w.log_path)
        warnings: list[str] = []
        try:
            ver = await w.call("version", {}, 120)
            procs = await w.call("processes", {}, 120)
            engines: list[dict[str, Any]] = []
            for kind in ("placer", "router"):
                engines.extend((await w.call("engines", {"kind": kind}, 120)).get("engines", []))
        except (WorkerUnavailable, WorkerError, WorkerDied, WorkerTimeout) as exc:
            return unavailable(f"worker probe failed: {exc}", **details)
        protocol = str(ver.get("protocol"))
        engine_ver = ver.get("analace-kernel")
        for text in warnings:
            _log.warning("analace-kernel: %s", text)
        details.update(
            protocol=protocol,
            analace_kernel=engine_ver,
            warnings=warnings,
            processes=procs.get("processes", []),
            invalid_processes=procs.get("invalid", {}),
            placers=[e["name"] for e in engines if e.get("kind") == "placer" and e.get("headless")],
            routers=[e["name"] for e in engines if e.get("kind") == "router" and e.get("headless")],
            restarts=w.restarts,
            features=await self._features(w),
        )
        if protocol != PROTOCOL:
            return unavailable(
                f"worker protocol {protocol!r}, expected {PROTOCOL!r}: update the AICL worker",
                version=protocol,
                **details,
            )
        return ProbeResult(
            available=True, version=f"{protocol} (analace-kernel {engine_ver})", details=details
        )

    async def _features(self, w: Worker) -> dict[str, bool]:
        try:
            return {
                "abstract.import substrate_nodes": await self._has_arg(
                    w, "abstract.import", "substrate_nodes"
                ),
                "abstract.import subckt": await self._has_arg(w, "abstract.import", "subckt"),
                "abstract.release": await self._has_op(w, "abstract.release"),
                "design.unroute": await self._has_op(w, "design.unroute"),
            }
        except (WorkerUnavailable, WorkerError, WorkerDied, WorkerTimeout) as exc:
            return {f"describe failed: {exc}": False}

    # ------------------------------------------------------------ dispatch

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op not in _SUPPORTED:
            raise UnsupportedOperation(self.name, op)
        run_dir = Path(ctx.run_dir)
        try:
            ctx.progress(0.0, f"analace-kernel {op}")
            w = await self._session(ctx)
            result = await self._dispatch(w, op, request, ctx, run_dir)
        except WorkerError as exc:
            msg = f"analace-kernel {op} failed: {self._explain(exc)}"
            return OpResult(ok=False, messages=[msg])
        except (WorkerUnavailable, WorkerDied, WorkerTimeout) as exc:
            extra = (
                "; the worker restarts on the next call with an empty session (its designs are "
                "rebuilt from the netlist and the saved placement)"
                if isinstance(exc, WorkerDied | WorkerTimeout)
                else ""
            )
            return OpResult(ok=False, messages=[f"analace-kernel {op} failed: {exc}{extra}"])
        except (
            AbstractError,
            algos.AlgorithmOptionError,
            editor_placement.AiclPlacementError,
        ) as exc:
            return OpResult(ok=False, messages=[f"analace-kernel {op} failed: {exc}"])
        ctx.progress(1.0, "done")
        return result

    @staticmethod
    def _explain(exc: WorkerError) -> str:
        text = exc.message or str(exc)
        if exc.code == "state" and "route" in exc.op:
            text += (
                " (the worker cannot re-route a routed design, and design.reset would also "
                "undo the placement: run Placing again)"
            )
        return f"{text} [{exc.code}]"

    async def _dispatch(
        self, w: Worker, op: str, request: OpRequest, ctx: BackendContext, run_dir: Path
    ) -> OpResult:
        if op == "verify.drc" and isinstance(request, DrcRequest):
            return await self._drc(w, request, run_dir)
        if op == "verify.lvs" and isinstance(request, LvsRequest):
            return await self._lvs(w, request, run_dir, ctx.pdk)
        if op == "layout.export_gds" and isinstance(request, ExportLayoutRequest):
            return await self._export_gds(w, request, run_dir)
        result: OpResult
        if op == "layout.create_from_netlist" and isinstance(request, CreateFromNetlistRequest):
            result = await self._create(w, request, ctx, run_dir)
        elif op == "layout.place" and isinstance(request, PlaceRequest):
            result = await self._place(w, request, run_dir, ctx)
        elif op == "layout.route" and isinstance(request, RouteRequest):
            result = await self._route(w, request, run_dir, ctx)
        elif op == "layout.release" and isinstance(request, ReleaseRequest):
            return await self._release(w, request)
        else:
            raise UnsupportedOperation(self.name, op, "unexpected request type")
        await self._attach_preview(w, result, run_dir)
        return result

    # ------------------------------------------------------------ helpers

    def _canvas_of(self, layout: LayoutRef, op: str) -> str:
        if layout.kind != "session" or layout.backend != self.name or not layout.canvas:
            raise UnsupportedOperation(
                self.name,
                op,
                f"needs a session layout from {self.name} (got kind={layout.kind!r}"
                f"{', backend=' + repr(layout.backend) if layout.backend else ''}); the worker "
                f"cannot load a GDS - run layout.create_from_netlist with {self.name} first",
            )
        return layout.canvas

    def _ref(self, canvas: str, **extra: Any) -> LayoutRef:
        return LayoutRef(kind="session", backend=self.name, canvas=canvas, **extra)

    @staticmethod
    async def _ops(w: Worker) -> dict[str, frozenset[str]]:
        """What the worker offers (op -> argument names), asked once per worker start through
        `describe`: newer ops and arguments are used only when it lists them."""
        if w.ops is None:
            got = await w.call("describe", {}, 120)
            ops: dict[str, frozenset[str]] = {}
            for o in got.get("ops", []) if isinstance(got, dict) else []:
                props = (o.get("args") or {}).get("properties") or {}
                ops[str(o["name"])] = frozenset(props)
            w.ops = ops
        return w.ops

    async def _has_op(self, w: Worker, op: str) -> bool:
        return op in await self._ops(w)

    async def _has_arg(self, w: Worker, op: str, arg: str) -> bool:
        return arg in (await self._ops(w)).get(op, frozenset())

    @staticmethod
    async def _designs(w: Worker) -> dict[str, dict[str, Any]]:
        got = await w.call("design.list", {}, 120)
        return {str(d["name"]): d for d in got.get("designs", [])}

    async def _missing(self, w: Worker, layout: LayoutRef) -> str | None:
        """A message when ``layout`` is a design of this backend the worker no longer has."""
        if layout.kind != "session" or layout.backend != self.name or not layout.canvas:
            return None
        if layout.canvas in await self._designs(w):
            return None
        return (
            f"design {layout.canvas} is not in the AICL worker "
            "(the worker restarted, or the design was released)"
        )

    @staticmethod
    async def _cells(w: Worker, canvas: str) -> list[editor_placement.CellRow]:
        got = await w.call("design.cells", {"name": canvas}, 120)
        return lplacement.rows_from_cells(got.get("cells", []))

    @staticmethod
    def _truthy(options: Mapping[str, Any], key: str, default: bool = False) -> bool:
        return commands.truthy(options.get(key, default))

    @staticmethod
    def _timeout(options: Mapping[str, Any]) -> float | None:
        raw = options.get("timeout_s")
        return float(str(raw)) if raw not in (None, "") else None

    @staticmethod
    def _groups(cons: Constraints | None) -> tuple[list[dict[str, Any]], list[str]]:
        """``groups`` of ``design.from_netlist`` for the matching groups with a composer style,
        plus warnings for the groups that are not sent (no style, <2 devices, a device in two
        groups of one subcircuit path, a name the kernel would not take)."""
        out: list[dict[str, Any]] = []
        msgs: list[str] = []
        used: dict[tuple[str, str], str] = {}  # (path, device) -> group label
        for i, g in enumerate(cons.matching_groups if cons else []):
            label = g.name or f"#{i + 1} ({', '.join(g.devices)})"
            word = _STYLE_WORD.get(g.style)
            if word is None:
                msgs.append(
                    f"warning: matching group {label} not sent to the kernel: it has no "
                    "composer style (set linear, interdigitated or common_centroid)"
                )
                continue
            devices = list(dict.fromkeys(g.devices))
            if len(devices) < 2:
                msgs.append(
                    f"warning: matching group {label} not sent to the kernel: a composer "
                    "group needs at least 2 devices"
                )
                continue
            path = g.path.strip().strip("/")
            clash = sorted({d for d in devices if (path, d) in used})
            if clash:
                where = f" in {path}" if path else ""
                msgs.append(
                    f"warning: matching group {label} not sent to the kernel: device(s) "
                    + ", ".join(f"{d} (already in group {used[(path, d)]})" for d in clash)
                    + f"{where}; a device may be in one group only"
                )
                continue
            for d in devices:
                used[(path, d)] = label
            group: dict[str, Any] = {"devices": devices, "style": word}
            if g.name:
                if _CELL_NAME.match(g.name):
                    group["name"] = g.name
                else:
                    msgs.append(
                        f"warning: matching group name {g.name!r} is not a valid cell name; "
                        "the kernel names the group itself"
                    )
            if path:
                group["path"] = path
            out.append(group)
        return out, msgs

    @staticmethod
    def _build_options(options: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """``options`` of ``design.from_netlist`` from the cell options: only what is set to a
        non-default value (size_scale, split_structures, import_digital_cells)."""
        out: dict[str, Any] = {}
        msgs: list[str] = []
        raw = options.get("size_scale")
        if raw not in (None, ""):
            try:
                scale = float(str(raw))
            except ValueError:
                scale = 0.0
            if scale > 0:
                if scale != 1.0:
                    out["size_scale"] = scale
            else:
                msgs.append(f"warning: size_scale {raw!r} is not a positive number; ignored")
        if commands.truthy(options.get("split_structures", False)):
            out["split_structures"] = True
        if commands.truthy(options.get("import_digital_cells", False)):
            out["import_digital_cells"] = True
        return out, msgs

    @staticmethod
    def _notes(cons: Constraints | None) -> list[str]:
        notes: list[str] = []
        if cons is not None:
            if cons.symmetry_pairs:
                notes.append("note: symmetry_pairs not mapped (route symmetry is a router option: "
                    "route_symmetry=placer hands ATLAS the placer's published symmetry)")
            if cons.aspect_ratio is not None:
                notes.append("note: aspect_ratio not mapped (use placer.constraints.aspect)")
        return notes

    async def _release_existing(self, w: Worker, canvas: str) -> str | None:
        if canvas in await self._designs(w):
            await w.call("design.release", {"name": canvas}, 120)
            return f"released the existing design {canvas}"
        return None

    # ------------------------------------------------------------ abstracts

    @staticmethod
    def _pin_join_mode(ctx: BackendContext, options: Mapping[str, Any]) -> str:
        """``must_join`` (default) or ``off``; ``relabel`` (the editor backend's) is refused."""
        for source in (options, ctx.settings):
            raw = source.get("pin_join")
            if raw not in (None, ""):
                mode = str(raw).strip().lower().replace("-", "_")
                if mode == "relabel":
                    raise AbstractError(
                        "pin_join=relabel is not supported by analace-kernel: the worker straps "
                        "the separate pieces of a pin itself (join_pins); use must_join or off"
                    )
                if mode not in PIN_JOIN_MODES:
                    raise AbstractError(
                        f"pin_join={raw!r} is not one of {', '.join(PIN_JOIN_MODES)}"
                    )
                return mode
            if "split_label_pins" in source and not commands.truthy(source["split_label_pins"]):
                return "off"
        return "must_join"

    async def _import_abstracts(
        self,
        w: Worker,
        blocks: list[AbstractBlock],
        ctx: BackendContext,
        pdk: str | None,
        work: Path,
        options: Mapping[str, Any],
        msgs: list[str],
    ) -> list[str]:
        """Import ``blocks`` as abstract cells of the session; returns their names.

        The blocks' `substrate_nodes` are sent as `abstract.import substrate_nodes` when the
        worker lists that argument; otherwise a `warning:` says the body nodes cannot be bound."""
        if not blocks:
            return []
        substrate = {b.subckt_name: b.substrate_nodes for b in blocks if b.substrate_nodes}
        if substrate and not await self._has_arg(w, "abstract.import", "substrate_nodes"):
            msgs.append(
                "warning: this AICL worker's abstract.import has no `substrate_nodes`: the body "
                "node(s) "
                + "; ".join(f"{n}: {', '.join(v)}" for n, v in sorted(substrate.items()))
                + " cannot be bound to the substrate, so LVS may mismatch on them"
            )
            blocks = [b.model_copy(update={"substrate_nodes": []}) for b in blocks]
        mode = self._pin_join_mode(ctx, options)
        named = [b.model_copy(update={"design": b.subckt_name}) for b in blocks]
        joins: dict[str, list[str]] = {}
        if mode == "must_join":
            joins, notes = await shared.join_candidates(named, ctx, pdk, work)
            msgs.extend(notes)
        plan = imports.plan_imports(blocks, joins, work, w.abstracts)
        if plan.conflicts and await self._has_op(w, "abstract.release"):
            for name in sorted(plan.conflicts):
                await w.call("abstract.release", {"name": name}, self._timeout(options))
                w.abstracts.pop(name, None)
            msgs.append(
                "released the changed abstract cell(s) and imported them again: "
                + ", ".join(sorted(plan.conflicts))
            )
            plan = imports.plan_imports(blocks, joins, work, w.abstracts)
        if plan.conflicts:
            # this worker has no abstract.release: only a new session helps
            msgs.append(
                "warning: restarted the AICL worker to re-import "
                + ", ".join(sorted(plan.conflicts))
                + " (this worker has no abstract.release; its other designs are gone and are "
                "rebuilt from their netlists when a job needs them)"
            )
            process = w.process
            await w.aclose()
            await w.call(
                "open", {"process": process, "library": str(self._state_dir(ctx) / "library")}
            )
            w.process = process
            w.abstracts = {}
            plan = imports.plan_imports(blocks, joins, work, w.abstracts)
        for call in plan.calls:
            got = await w.call("abstract.import", call.args, self._timeout(options))
            w.abstracts.update(call.fingerprints)
            for item in got.get("imported", []) if isinstance(got, dict) else []:
                msgs.append(
                    f"abstract {item.get('name')}: {item.get('w')} x {item.get('h')} um, "
                    f"pins {', '.join(item.get('pins', []))}"
                )
        if plan.reused:
            msgs.append(
                f"abstract cell(s) already in the worker, reused: {', '.join(sorted(plan.reused))}"
            )
        if joins:
            msgs.append(
                "joined the separate pieces of pin(s): "
                + "; ".join(f"{d}: {', '.join(p)}" for d, p in sorted(joins.items()))
            )
        return plan.names

    # ------------------------------------------------------------ create

    async def _create(
        self, w: Worker, req: CreateFromNetlistRequest, ctx: BackendContext, run_dir: Path
    ) -> LayoutRefResult:
        out_dir = Path(req.out_dir) if req.out_dir else run_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        local: str | None = None
        if req.netlist_text is not None:
            path = out_dir / f"{_safe(req.name)}.spice"
            path.write_text(req.netlist_text)
            local = str(path)
        netlist = req.netlist_path or local
        if not netlist or not Path(netlist).expanduser().is_file():
            return LayoutRefResult(
                ok=False, messages=[f"analace-kernel create failed: netlist {netlist!r} not found"]
            )
        pdk = ctx.pdk or "ihp-sg13g2"
        canvas = commands.canvas_name(commands.create_generate_request(req, pdk, local))
        msgs: list[str] = []
        names: list[str] | None = None
        if req.abstracts:
            names = await self._import_abstracts(
                w, req.abstracts, ctx, pdk, out_dir, req.options, msgs
            )
        groups, group_msgs = self._groups(req.constraints)
        build_opts, opt_msgs = self._build_options(req.options)
        msgs.extend([*group_msgs, *opt_msgs])
        built = await self._build(
            w, canvas, str(Path(netlist).expanduser().resolve()), req.top,
            groups=groups, split=False, build_options=build_opts,
            abstracts=names, timeout=self._timeout(req.options),
        )  # fmt: skip
        msgs.extend(built.pop("messages"))
        msgs.extend(self._notes(req.constraints))
        if names and not any(c.get("kind") == "AbstractCell" for c in built["cells"]):
            msgs.append(
                f"warning: abstract(s) {', '.join(names)} imported, but the netlist has no "
                "instance bound to them: the worker built those subcircuits from devices. The "
                "abstract's name must be a subcircuit the netlist instances (check the block's "
                "cell / subckt names)"
            )
        kinds: dict[str, int] = {}
        for c in built["cells"]:
            kinds[str(c.get("kind", "?"))] = kinds.get(str(c.get("kind", "?")), 0) + 1
        by_kind = ", ".join(f"{n} {k}" for k, n in sorted(kinds.items()))
        msgs.append(
            f"built design {canvas} ({len(built['cells'])} cell(s)"
            + (f": {by_kind}" if by_kind else "")
            + ", not placed)"
        )
        mode = editor_placement.arrange_mode(req.options.get("arrange"))
        if mode == "side by side":
            msgs.append(await self._arrange(w, canvas, out_dir))
        arts: list[Artifact] = []
        if self._truthy(req.options, "export_gds"):  # for the cell gallery
            gds = await self._export(w, canvas, out_dir / f"{_safe(canvas)}.gds")
            arts.append(Artifact(kind=ArtifactKind.GDS, path=gds))
        return LayoutRefResult(messages=msgs, artifacts=arts, layout=self._ref(canvas))

    async def _build(
        self,
        w: Worker,
        canvas: str,
        netlist: str,
        top: str | None,
        *,
        groups: list[dict[str, Any]],
        split: bool,
        abstracts: list[str] | None,
        timeout: float | None,
        build_options: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """``design.from_netlist`` (a design of that name is released first)."""
        msgs: list[str] = []
        if note := await self._release_existing(w, canvas):
            msgs.append(note)
        args: dict[str, Any] = {"name": canvas, "path": netlist}
        if top:
            args["top"] = top
        if groups:
            args["groups"] = groups
        opts = dict(build_options or {})
        if split:
            opts["split_structures"] = True
        if opts:
            args["options"] = opts
        if abstracts:
            args["abstracts"] = abstracts
        got = await w.call("design.from_netlist", args, timeout)
        got = dict(got)
        got["messages"] = msgs
        return got

    async def _arrange(self, w: Worker, canvas: str, out_dir: Path) -> str:
        """Put the cells in a wrapped row with ``placement.apply`` (no placer, no legalize)."""
        try:
            rows = editor_placement.arrange_rows(await self._cells(w, canvas))
            if not rows:
                return "arrange: no cells listed; left as built"
            payload = lplacement.apply_payload(rows, 1000)
            (out_dir / "analace_kernel_arrange.json").write_text(json.dumps(payload, indent=1))
            await w.call("placement.apply", {"name": canvas, "placement": payload, "strict": True})
        except WorkerError as exc:
            return f"arrange failed ({exc.message}); cells left as built"
        return f"arranged {len(rows)} cell(s) side by side (option arrange)"

    async def _export(
        self, w: Worker, canvas: str, out: Path, *, labels: str = "ports", boundary: bool = True
    ) -> str:
        """``export.gds`` of the design to ``out`` (outline and ports, so DRC/LVS can use it)."""
        out.parent.mkdir(parents=True, exist_ok=True)
        got = await w.call(
            "export.gds",
            {"name": canvas, "out": str(out), "boundary": boundary, "labels": labels},
        )
        return str(got.get("gds") or out)

    async def _attach_preview(self, w: Worker, result: OpResult, run_dir: Path) -> None:
        """Keep a GDS of the design a job leaves, as the layout's ``preview_path``.

        The worker loses its designs when it restarts; the saved GDS still serves exports
        (DRC/LVS, preview, other backends) of the last state.
        """
        if not isinstance(result, LayoutRefResult) or not result.ok or result.layout is None:
            return
        ref = result.layout
        if ref.kind != "session" or ref.backend != self.name or not ref.canvas:
            return
        result.layout = ref = ref.model_copy(update={"preview_path": None})
        have = next(
            (
                a.path
                for a in result.artifacts
                if a.kind == ArtifactKind.GDS and Path(a.path).is_file()
            ),
            None,
        )
        canvas = str(ref.canvas)
        if have is None:
            try:
                have = await self._export(w, canvas, run_dir / f"{_safe(canvas)}_canvas.gds")
            except (WorkerError, WorkerDied, WorkerTimeout) as exc:
                result.messages.append(f"note: could not save a GDS of the design: {exc}")
                return
        result.layout = ref.model_copy(update={"preview_path": have})

    # ------------------------------------------------------------ device library

    async def _build_library(
        self,
        w: Worker,
        device_lib: str | DeviceLibrary,
        name: str | None,
        out_dir: Path,
        ctx: BackendContext,
        options: Mapping[str, Any],
        verb: str,
        canvas: str | None = None,
    ) -> OpResult | tuple[DeviceLibrary, LayoutRefResult, Path, list[str]]:
        """Import a device library (a file or a loaded, maybe `for_placement`, library) as
        abstract cells and build a (not placed) design of it."""
        try:
            lib = (
                device_lib
                if isinstance(device_lib, DeviceLibrary)
                else DeviceLibrary.load(str(device_lib))
            )
            lib.check()
        except LibraryError as exc:
            return LayoutRefResult(ok=False, messages=[f"analace-kernel {verb} failed: {exc}"])
        blocks, _sub, top = shared.library_blocks(lib, out_dir)
        pdk = ctx.pdk or lib.pdk
        msgs: list[str] = []
        names = await self._import_abstracts(w, blocks, ctx, pdk, out_dir, options, msgs)
        canvas = canvas or str(options.get("canvas") or f"aicdo_{canvas_part(name or lib.cell)}")
        built = await self._build(
            w, canvas, str(top), lib.cell, groups=[], split=False, abstracts=names,
            timeout=self._timeout(options),
        )  # fmt: skip
        msgs.extend(built.pop("messages"))
        pre = [
            f"{'placing' if verb == 'place' else 'routing'} the {lib.producer} device library: "
            f"{len(blocks)} device cell(s) imported as abstract cells, "
            f"{lib.instance_count} instance(s)",
            *msgs,
            f"built design {canvas} ({len(built['cells'])} cell(s), not placed)",
        ]
        made = LayoutRefResult(layout=self._ref(canvas))
        return lib, made, top, pre

    async def _place_library(
        self, w: Worker, req: PlaceRequest, run_dir: Path, ctx: BackendContext
    ) -> OpResult:
        out_dir = Path(req.out_dir) if req.out_dir else run_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        imp = await self._build_library(
            w, str(req.layout.device_lib), req.name, out_dir, ctx, req.options, "place"
        )
        if isinstance(imp, OpResult):
            return imp
        lib, made, top, pre = imp
        placed = await self._place(
            w,
            req.model_copy(
                update={"layout": made.layout, "netlist_path": str(top), "out_dir": str(out_dir)}
            ),
            run_dir, ctx, library=lib,
        )  # fmt: skip
        placed.messages = [*pre, *placed.messages]
        placed.messages += shared.library_origin_export(lib, placed)
        placed.messages += shared.library_metrics(lib, placed)
        if isinstance(placed, LayoutRefResult) and placed.layout is not None:
            placed.layout = placed.layout.model_copy(update={"device_lib": req.layout.device_lib})
        return placed

    # ------------------------------------------------------------ place

    async def _place(
        self,
        w: Worker,
        req: PlaceRequest,
        run_dir: Path,
        ctx: BackendContext,
        library: DeviceLibrary | None = None,
    ) -> OpResult:
        foreign = req.layout.kind != "session" or req.layout.backend != self.name
        if library is None and req.layout.device_lib and foreign:
            return await self._place_library(w, req, run_dir, ctx)
        out_dir = Path(req.out_dir) if req.out_dir else run_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        pre: list[str] = []
        gone = await self._missing(w, req.layout)
        if gone:
            # the worker lost the design (restarted): rebuild it instead of failing
            if req.layout.device_lib and library is None:
                res = await self._place_library(w, req, run_dir, ctx)
                res.messages = [
                    f"warning: {gone}; rebuilt it from the device library",
                    *res.messages,
                ]
                return res
            if not req.netlist_path or not Path(req.netlist_path).is_file():
                return LayoutRefResult(
                    ok=False,
                    messages=[f"analace-kernel place failed: {gone}; run Cell creation again"],
                )
            opts = {
                k: v
                for k, v in req.options.items()
                if k in ("pin_join", "split_structures", "size_scale", "import_digital_cells")
            }
            made = await self._create(
                w,
                CreateFromNetlistRequest(
                    netlist_path=req.netlist_path, name=req.name or str(req.layout.canvas),
                    out_dir=str(out_dir),
                    options={**opts, "canvas": str(req.layout.canvas), "arrange": "as built"},
                ),
                ctx, out_dir,
            )  # fmt: skip
            if not made.ok:
                return LayoutRefResult(
                    ok=False, messages=[f"{gone}; recreating it failed", *made.messages]
                )
            pre = [f"warning: {gone}; recreated it from the netlist", *made.messages]
        canvas = self._canvas_of(req.layout, "layout.place")
        catalogue = await self._catalogue(ctx)
        placer_req = req.placer or req.options.get("placer")
        engine, opts_, cons = algos.resolve(
            catalogue.get("placer"),
            "placer",
            str(placer_req) if placer_req else None,
            dict(req.options),
        )
        args: dict[str, Any] = {"name": canvas, "placer": engine}
        if opts_:
            args["options"] = opts_
        if cons:
            args["constraints"] = algos.nest_constraints(cons, "placer")
        if "hierarchy" in req.options:
            args["hierarchy"] = self._truthy(req.options, "hierarchy")
        got = await w.call("place", args, self._timeout(req.options))
        msgs = [*pre, *self._notes(req.constraints)]
        msgs.extend(self._overlap_notes(got.get("overlaps"), "after placing"))
        if self._truthy(req.options, "legalize"):
            leg = await w.call("legalize", {"name": canvas}, self._timeout(req.options))
            moved = leg.get("moved") or []
            msgs.append(
                f"legalized: {len(moved)} cell(s) moved, "
                f"{len(leg.get('remaining') or [])} problem(s) left"
            )
            msgs.extend(f"note: {n}" for n in leg.get("notes") or [])
        msgs.append(
            f"placed design {canvas} with {engine} in {got.get('elapsed_s', '?')} s "
            f"({len(got.get('cells', []))} cell(s))"
        )
        arts: list[Artifact] = []
        # the placer's own report (units, graphs, symmetry ...) minus the per-cell boxes, for users
        reply = out_dir / "place_reply.json"
        reply.write_text(json.dumps(lplacement.slim_reply(got), indent=1, default=str))
        arts.append(
            Artifact(
                kind=ArtifactKind.OTHER, path=str(reply),
                metadata={"format": "json", "what": "place_reply", "backend": self.name},
            )  # fmt: skip
        )
        # the symmetry the placer published rides in placement.json to a route in another process
        sym = lplacement.symmetry_from_reply(got.get("symmetry"))
        exported, exp_msgs = await self._export_placement(
            w, canvas, req.netlist_path, out_dir, ctx.pdk, sym
        )
        msgs += exp_msgs
        if sym is not None:
            msgs.append(
                f"placer published symmetry: {len(sym.device_pairs)} cell pair(s), "
                f"{len(sym.self_devices)} on the axis, {len(sym.net_pairs)} net pair(s)"
            )
        if exported is not None:
            arts.append(exported)
        return LayoutRefResult(messages=msgs, artifacts=arts, layout=req.layout)

    @staticmethod
    def _overlap_notes(overlaps: Any, when: str) -> list[str]:
        if not overlaps:
            return []
        shown = ", ".join(
            "/".join(map(str, o)) if isinstance(o, list | tuple) else str(o) for o in overlaps[:8]
        )
        return [f"warning: {len(overlaps)} overlapping cell pair(s) {when}: {shown}"]

    async def _export_placement(
        self,
        w: Worker,
        canvas: str,
        netlist_path: str | None,
        out_dir: Path,
        pdk: str | None,
        symmetry: PlacementSymmetry | None = None,
    ) -> tuple[Artifact | None, list[str]]:
        """``placement.export`` of the design as ``placement.json`` (kind placement), with the
        symmetry the placer published (a later route, maybe in another worker, reads it back)."""
        try:
            data = await w.call("placement.export", {"name": canvas}, 120)
            devices: list[str] | None = None
            if netlist_path and Path(netlist_path).is_file():
                devices = editor_placement.netlist_devices(Path(netlist_path).read_text())
            placement = lplacement.from_export(data, devices, pdk)
            if symmetry is not None:
                placement = placement.model_copy(update={"symmetry": symmetry})
        except WorkerError as exc:
            return None, [f"placement export failed: {exc.message}"]
        except (ValueError, KeyError, editor_placement.AiclPlacementError) as exc:
            return None, [f"placement export unreadable: {exc}"]
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / "placement.json"
        path.write_text(json.dumps(placement.model_dump(mode="json"), indent=1))
        src = placement.source
        msgs = [
            f"exported the placement: {len(placement.placements)} entr(ies) for "
            f"{len(src.devices) if src else 0} device(s)"
        ]
        for g in src.groups if src else []:
            msgs.append(
                f"warning: group {g.name} = {'+'.join(g.devices)} stays one cell: the worker "
                "cannot split it after the build (per-device positions unknown; build with "
                "split_structures=true for one cell per device)"
            )
        art = Artifact(
            kind=ArtifactKind.PLACEMENT, path=str(path),
            metadata={"format": "json", "what": "placement", "backend": self.name},
        )  # fmt: skip
        return art, msgs

    # ------------------------------------------------------------ route

    async def _route(
        self, w: Worker, req: RouteRequest, run_dir: Path, ctx: BackendContext
    ) -> OpResult:
        if req.placement_path:
            return await self._route_handoff(w, req, run_dir, ctx)
        gone = await self._missing(w, req.layout)
        if gone:
            return await self._route_rebuilt(w, req, run_dir, ctx, gone)
        canvas = self._canvas_of(req.layout, "layout.route")
        out_dir = Path(req.out_dir) if req.out_dir else run_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        return await self._run_route(w, canvas, req, ctx, out_dir, [], req.layout)

    async def _run_route(
        self,
        w: Worker,
        canvas: str,
        req: RouteRequest,
        ctx: BackendContext,
        out_dir: Path,
        pre: list[str],
        layout: LayoutRef,
        metrics: dict[str, float | int | str] | None = None,
        published: PublishedSymmetry | None = None,
    ) -> LayoutRefResult:
        """``route`` the design; failed nets make the result not ok (each is a warning)."""
        try:
            sym_mode = symroute.mode_of(req.options, ctx.settings)
        except symroute.SymmetryModeError as exc:
            return LayoutRefResult(ok=False, messages=[f"analace-kernel route failed: {exc}"])
        catalogue = await self._catalogue(ctx)
        router_req = req.router or req.options.get("router")
        engine, opts, cons = algos.resolve(
            catalogue.get("router"),
            "router",
            str(router_req) if router_req else None,
            dict(req.options),
        )
        sym_plan: symroute.SymmetryPlan | None = None
        if sym_mode == "placer":
            props = {}
            for a in catalogue.get("router") or []:
                if a.name == engine:
                    props = a.options_schema.get("properties", {})
            sym_plan, sym_msgs = self._route_symmetry(engine, props, opts, published)
            pre = [*pre, *sym_msgs]
        args: dict[str, Any] = {"name": canvas, "router": engine}
        if note := await self._unroute(w, canvas, req.nets, req.options):
            pre = [*pre, note]
        if req.nets:
            args["nets"] = list(req.nets)
        if opts:
            args["options"] = opts
        if cons:
            args["constraints"] = algos.nest_constraints(cons, "router")
        if "hierarchy" in req.options:
            args["hierarchy"] = self._truthy(req.options, "hierarchy")
        got = await w.call("route", args, self._timeout(req.options))
        routed, failed = list(got.get("routed") or []), list(got.get("failed") or [])
        msgs = [*pre, f"routed {len(routed)} net(s) of design {canvas} with {engine}"]
        msgs += [f"warning: net {n} failed to route" for n in failed]
        arts: list[Artifact] = []
        stats = got.get("stats")
        m_extra: dict[str, float | int | str] = {}
        record: dict[str, Any] = {"route_symmetry": sym_mode, "engine": engine}
        if sym_plan is not None:
            record["passed"] = sym_plan.summary()
            m_extra.update(symroute.counts(sym_plan))
            msgs.append(
                f"route_symmetry=placer: passed {len(sym_plan.cells)} cell pair(s), "
                f"{len(sym_plan.nets)} net pair(s), axis "
                + (f"{sym_plan.axis} um" if sym_plan.axis is not None else "not set")
            )
        record["stats"] = stats
        if sym_mode != "none" or stats:
            path = out_dir / "route_stats.json"
            path.write_text(json.dumps(record, indent=1, default=str))
            arts.append(
                Artifact(
                    kind=ArtifactKind.OTHER, path=str(path),
                    metadata={"format": "json", "what": "route_stats", "backend": self.name},
                )  # fmt: skip
            )
        m_extra.update(_flat_stats(stats))
        if self._truthy(req.options, "export_gds") or failed:
            gds = await self._export(w, canvas, out_dir / f"{_safe(canvas)}.gds")
            arts.append(Artifact(kind=ArtifactKind.GDS, path=gds))
        m = dict(metrics or {})
        m.update(routed_nets=len(routed), failed_nets=len(failed))
        m.update(m_extra)
        if failed:
            msgs.append(f"analace-kernel route failed: {len(failed)} net(s) not routed")
        return LayoutRefResult(
            ok=not failed, messages=msgs, artifacts=arts, layout=layout, metrics=m
        )

    @staticmethod
    def _route_symmetry(
        engine: str,
        props: Mapping[str, Any],
        opts: dict[str, Any],
        published: PublishedSymmetry | None,
    ) -> tuple[symroute.SymmetryPlan | None, list[str]]:
        """Fold the placer's published symmetry into the router options ``opts`` (in place).

        Returns the plan that was passed (None: nothing) and the messages. Router options the
        user gave explicitly win; an engine without the symmetry options routes without."""
        none = "route_symmetry=placer: "
        if published is None or published.symmetry is None:
            return None, [f"warning: {none}the placement published no symmetry; routed without"]
        missing = [k for k in symroute.OPTION_KEYS if k not in props]
        if missing:
            return None, [
                f"warning: {none}{engine} does not declare the router option(s) "
                f"{', '.join(missing)}; routed without symmetry"
            ]
        plan = symroute.plan(
            published.symmetry, published.cell_of, published.offset_um, published.supply
        )
        msgs = [*published.notes, *plan.messages]
        for key in symroute.OPTION_KEYS:
            if key in opts:
                msgs.append(
                    f"note: {none}the explicit router option {key} wins over the placement's"
                )
                if key == "symmetry_axis":
                    plan.axis = None
                elif key == "symmetric_cells":
                    plan.cells = []
                else:
                    plan.nets = []
        opts.update(plan.options())
        if not plan.options():
            msgs.append(f"warning: {none}nothing left to pass; routed without symmetry")
            return None, msgs
        return plan, msgs

    async def _unroute(
        self, w: Worker, canvas: str, nets: list[str] | None, options: Mapping[str, Any]
    ) -> str | None:
        """Drop the routes of an already routed design (`design.unroute`, placement kept) so it
        can be routed again; a worker without that op leaves the refusal to `route` (it names
        the design as routed: place again)."""
        design = (await self._designs(w)).get(canvas) or {}
        have = {str(n) for n in design.get("routed") or []}
        if not have or (nets and not have & set(nets)):
            return None
        if not await self._has_op(w, "design.unroute"):
            return None
        await w.call("design.unroute", {"name": canvas}, self._timeout(options))
        return (
            f"design {canvas} was already routed ({len(have)} net(s)): dropped its routes "
            "(design.unroute, placement kept) and routed again"
        )

    async def _route_rebuilt(
        self, w: Worker, req: RouteRequest, run_dir: Path, ctx: BackendContext, gone: str
    ) -> OpResult:
        """Route a lost design: rebuild it from the flow's placement, then the handoff route."""
        saved = Path(req.fallback_placement).expanduser() if req.fallback_placement else None
        if saved is None or not saved.is_file():
            return LayoutRefResult(
                ok=False,
                messages=[
                    f"analace-kernel route failed: {gone}, and the flow has no placement to "
                    "rebuild it from; run Placing again"
                ],
            )
        canvas = str(req.layout.canvas)
        opts = {**req.options, "canvas": canvas}
        res = await self._route_handoff(
            w, req.model_copy(update={"placement_path": str(saved), "options": opts}), run_dir, ctx
        )
        job = saved.parent.parent if saved.parent.name == "render" else saved.parent
        res.messages = [
            f"warning: design {canvas} was gone; rebuilt it from the placement of job "
            f"{job.name} (positions as placed; the cells are re-imported)",
            *res.messages,
        ]
        return res

    async def _route_handoff(
        self, w: Worker, req: RouteRequest, run_dir: Path, ctx: BackendContext
    ) -> OpResult:
        """Route a placement made elsewhere: fresh design, ``placement.apply``, ``route``."""
        out_dir = Path(req.out_dir) if req.out_dir else run_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        raw = Path(str(req.placement_path)).expanduser()
        if not raw.is_file():
            return LayoutRefResult(ok=False, messages=[f"placement_path not found: {raw}"])
        if not req.netlist_path or not Path(req.netlist_path).is_file():
            return LayoutRefResult(
                ok=False,
                messages=["routing a foreign placement needs the design's netlist (netlist_path)"],
            )
        foreign = Placement.model_validate_json(raw.read_text())
        opts = dict(req.options)
        devices = editor_placement.netlist_devices(Path(req.netlist_path).read_text(), req.top)
        canvas = str(opts.get("canvas") or f"aicdo_{canvas_part(req.name or 'handoff')}_ho")
        src_name = foreign.source.backend if foreign.source else "another backend"
        lib_file = str(req.layout.device_lib) if req.layout.device_lib else ""
        lib: DeviceLibrary | None = None
        no_lib_why = f"{src_name} left no device library"
        lib_probe: DeviceLibrary | None = None
        if lib_file:
            try:
                # the library as the placement used it (a variant of a cell the producer drew)
                lib_probe = DeviceLibrary.load(lib_file).for_placement(foreign)
                lib_probe.check()
                bad = library_fits(lib_probe.load_problem(), foreign)
            except (LibraryError, OSError, ValueError) as exc:
                bad = f"cannot read the device library: {exc}"
            if bad:
                no_lib_why = f"the {src_name} placement does not fit the device library ({bad})"
                lib_probe = None
        msgs: list[str]
        if lib_probe is not None:
            imp = await self._build_library(
                w, lib_probe, req.name or "handoff", out_dir, ctx, opts, "route", canvas
            )
            if isinstance(imp, OpResult):
                return imp
            lib, _made, _top, pre = imp
            msgs = [
                f"routes the {src_name} placement on the {lib.producer} device cells "
                f"(abstracts from the device library) in AICL design {canvas}",
                *pre,
            ]
        else:
            msgs = []
            built = await self._build(
                w, canvas, str(Path(req.netlist_path).resolve()), req.top, groups=[],
                split=self._truthy(opts, "split_groups"), abstracts=None,
                timeout=self._timeout(opts),
            )  # fmt: skip
            own = src_name == self.name  # our own placement: same cells, no caveat
            if not own or lib_file:
                msgs.append(
                    f"warning: {no_lib_why}: AICL rebuilds the cells with its own devices and "
                    f"copies the {src_name} positions; the routed cells are not {src_name}'s"
                )
            msgs.append(f"routes the {src_name} placement on a fresh AICL design {canvas}")
            msgs.extend(built["messages"])
            if self._truthy(opts, "split_groups"):
                msgs.append("groups built as one cell per device (option split_groups)")
        metrics: dict[str, float | int | str] = {}
        published: PublishedSymmetry | None = None
        try:
            rows = await self._cells(w, canvas)
            cellmap: dict[str, list[str]] = {}
            unmapped: list[str] = []
            insts = {i.lower(): i for d in lib.devices for i in d.instances} if lib else {}
            for r in rows:
                if lib is not None:
                    low = r.name.lower()
                    key = low if low in insts else low.removeprefix("x")
                    m = [insts[key]] if key in insts else None
                else:
                    m = members_of(r.name, set(devices))
                if m is None:
                    unmapped.append(r.name)
                else:
                    cellmap[r.name] = m
            if unmapped:
                raise HandoffError(
                    f"AICL cell(s) {', '.join(unmapped)} do not map to "
                    + ("library instances" if lib else "netlist devices")
                )
            pos, problems = group_positions(foreign, cellmap, float(opts.get("adjacency_um", 0.5)))  # type: ignore[arg-type]
            if problems:
                raise HandoffError(
                    "cannot map the placement onto the AICL cells: "
                    + "; ".join(problems)
                    + ". Set split_groups=true to place the grouped devices as separate cells."
                )
            dbu = foreign.source.dbu_per_um if foreign.source else 1000
            if lib is not None:
                if any(len(p.devices) != 1 for p in pos):
                    raise HandoffError("a device library cell maps to more than one device")
                rows_out = shared.library_rows(lib, foreign, pos, {r.name: r for r in rows}, msgs)
            else:
                ox, oy = min(p.x for p in pos), min(p.y for p in pos)
                rows_out = [(p.cell, p.x - ox, p.y - oy, p.orient) for p in pos]
            published = PublishedSymmetry.of(
                foreign, cellmap, 0.0 if lib is not None else ox / dbu, lib is not None
            )
            payload = lplacement.apply_payload(rows_out, dbu)
            (out_dir / "analace_kernel_placement.json").write_text(json.dumps(payload, indent=1))
            msgs += [p.note for p in pos if p.note]
            await w.call(
                "placement.apply", {"name": canvas, "placement": payload, "strict": True},
                self._timeout(opts),
            )  # fmt: skip
            after = await self._cells(w, canvas)
            ov = box_overlaps({r.name: (r.x, r.y, r.w, r.h) for r in after})
            legalize = self._truthy(opts, "legalize")
            if ov:
                msgs.append(
                    f"WARNING: {len(ov)} overlapping AICL cell pair(s) after applying the "
                    f"{src_name} positions (device sizes differ): "
                    + ", ".join(f"{a}/{b}" for a, b in ov)
                    + ("" if legalize else "; option legalize=true pushes them apart")
                )
            else:
                msgs.append("no overlapping cells after applying the placement")
            if legalize:
                await w.call("legalize", {"name": canvas}, self._timeout(opts))
                left = box_overlaps(
                    {r.name: (r.x, r.y, r.w, r.h) for r in await self._cells(w, canvas)}
                )
                msgs.append(
                    "legalized: " + (f"{len(left)} overlap(s) left" if left else "no overlaps left")
                )
            metrics["handoff_overlaps"] = len(ov)
        except HandoffError as exc:
            with contextlib.suppress(WorkerError, WorkerDied, WorkerTimeout):
                await w.call("design.release", {"name": canvas}, 60)
            return LayoutRefResult(ok=False, messages=[*msgs, str(exc)])
        ref = self._ref(canvas, device_lib=None)
        return await self._run_route(
            w, canvas, req, ctx, out_dir, msgs, ref, metrics, published
        )

    # ------------------------------------------------------------ release

    async def _release(self, w: Worker, req: ReleaseRequest) -> OpResult:
        canvas = self._canvas_of(req.layout, "layout.release")
        if canvas not in await self._designs(w):
            return OpResult(messages=[f"design {canvas} is not in the worker"])
        await w.call("design.release", {"name": canvas}, 120)
        return OpResult(messages=[f"released design {canvas}"])

    # ------------------------------------------------------------ verify

    async def _check_target(
        self, w: Worker, layout_path: str, cell: str | None, fallback: str | None, what: str
    ) -> tuple[dict[str, Any] | None, str | None, str | None, str | None]:
        """``(worker args, warning, failure, canvas)`` for a check of a design or a GDS file."""
        raw = (layout_path or "").strip()
        if commands.is_gds_file(raw):
            args: dict[str, Any] = {"gds": str(Path(raw).resolve())}
            if cell:
                args["top"] = cell
            return args, None, None, None
        if raw in commands.CURRENT_CANVAS or raw.lower().endswith(commands.GDS_SUFFIXES):
            return (
                None,
                None,
                (f"{what} needs a design of this worker or a GDS file that exists (got {raw!r})"),
                None,
            )
        if raw in await self._designs(w):
            return {"name": raw}, None, None, raw
        saved = Path(fallback) if fallback else None
        if saved is not None and saved.is_file():
            return (
                {"gds": str(saved.resolve()), "top": cell or raw},
                f"warning: design {raw} is not in the AICL worker (restarted, or released); "
                f"checked the GDS saved after job {saved.parent.name}",
                None,
                raw,
            )
        return (
            None,
            None,
            (
                f"design {raw} is not in the AICL worker (restarted, or released), and no GDS was "
                f"saved for it. Run Routing (or Placing) with {self.name} again to rebuild the "
                "design, "
                f"or run {what} with another backend"
            ),
            None,
        )

    @staticmethod
    def _tool_artifacts(
        res: dict[str, Any],
        out_dir: Path,
        name: str,
        text: str,
        meta: dict[str, Any],
        kind: ArtifactKind,
    ) -> list[Artifact]:
        out_dir.mkdir(parents=True, exist_ok=True)
        report = out_dir / name
        report.write_text(text + "\n")
        arts = [Artifact(kind=kind, path=str(report), metadata=meta)]
        files = (res.get("artifacts") or {}) if isinstance(res.get("artifacts"), dict) else {}
        for key in ("report", "tool_log"):
            p = files.get(key)
            if p and Path(str(p)).is_file():
                dest = out_dir / f"{Path(name).stem}_{Path(str(p)).name}"
                with contextlib.suppress(OSError):
                    shutil.copyfile(str(p), dest)
                    arts.append(
                        Artifact(kind=ArtifactKind.OTHER, path=str(dest), metadata={"what": key})
                    )
        return arts

    async def _drc(self, w: Worker, req: DrcRequest, run_dir: Path) -> OpResult:
        args, note, why, _canvas = await self._check_target(
            w, req.layout_path, req.cell, req.fallback_gds, "DRC"
        )
        if why or args is None:
            return DrcResult(ok=False, messages=[why or "no target"])
        got = await w.call("drc", args, self._timeout(req.options))
        res = got.get("result") or {}
        out_dir = Path(req.out_dir) if req.out_dir else run_dir
        head = [note] if note else []
        if res.get("status") not in (None, "completed"):
            return DrcResult(
                ok=False,
                messages=[
                    *head,
                    f"analace-kernel DRC failed: {res.get('message') or got.get('summary')}",
                ],
            )
        total = int(res.get("total_violations") or 0)
        by_rule = {str(k): int(v) for k, v in (res.get("counts_by_rule") or {}).items()}
        msgs = ["DRC clean"] if got.get("clean") else [f"DRC: {total} violation(s)"]
        msgs[0] += f" ({got.get('summary')})"
        msgs += [f"{n} x {rule}" for rule, n in by_rule.items()]
        for k in ("caveats",):
            msgs += [f"note: {c}" for c in res.get(k) or []]
        meta = {"violations": total, "categories": by_rule, "backend": res.get("backend")}
        arts = self._tool_artifacts(
            res, out_dir, "drc.rpt", "\n".join([str(got.get("summary")), *msgs[1:]]), meta,
            ArtifactKind.DRC_REPORT,
        )  # fmt: skip
        return DrcResult(
            violations=total, categories=by_rule, messages=[*head, *msgs], artifacts=arts,
            engine=str(res.get("backend") or "") or None,
            deck=str(res.get("deck") or "") or None,
            runtime_s=float(res["runtime_s"]) if res.get("runtime_s") is not None else None,
        )  # fmt: skip

    async def _lvs(
        self, w: Worker, req: LvsRequest, run_dir: Path, ctx_pdk: str | None = None
    ) -> OpResult:
        args, note, why, canvas = await self._check_target(
            w, req.layout_path, req.cell, req.fallback_gds, "LVS"
        )
        if why or args is None:
            return LvsResult(ok=False, messages=[why or "no target"])
        out_dir = Path(req.out_dir) if req.out_dir else run_dir
        mode = str(req.options.get("schematic") or "netlist").strip().lower()
        if mode not in ("netlist", "design"):
            return LvsResult(
                ok=False, messages=[f"option schematic={mode!r} is not one of netlist, design"]
            )
        msgs: list[str] = [note] if note else []
        if mode == "netlist":
            # the layout's top cell is the design: the schematic's top is named like it; the
            # extracted devices are plain M/R/C cards (see shared.netlist_for_canvas)
            top = canvas or req.cell or args.get("top")
            flat, why_not = (
                shared.netlist_for_canvas_why(req, str(top), out_dir, ctx_pdk)
                if top
                else (None, "no top cell")
            )
            if flat is not None:
                args["schematic"] = flat
                msgs.append("compared against the request netlist (flattened, top renamed)")
            else:
                msgs.append(
                    f"warning: the request netlist could not be flattened ({why_not}); the "
                    "worker's own netlist is used"
                )
        got = await w.call("lvs", args, self._timeout(req.options))
        res = got.get("result") or {}
        if res.get("status") not in (None, "completed"):
            return LvsResult(
                ok=False,
                messages=[
                    *msgs,
                    f"analace-kernel LVS failed: {res.get('message') or got.get('summary')}",
                ],
            )
        match = got.get("matched")
        mism = [str(m) for m in res.get("mismatches") or []]
        if match is None:
            msgs.append(f"LVS: no verdict (verdict {res.get('verdict')!r}; {got.get('summary')})")
        else:
            head = "LVS match" if match else f"LVS {res.get('verdict') or 'mismatch'}"
            msgs.append(f"{head} ({got.get('summary')})")
        msgs += mism
        meta = {"match": match, "backend": res.get("backend"), "verdict": res.get("verdict"),
                "schematic_source": res.get("schematic_source")}  # fmt: skip
        arts = self._tool_artifacts(
            res, out_dir, "lvs.rpt", "\n".join([str(got.get("summary")), *mism]), meta,
            ArtifactKind.LVS_REPORT,
        )  # fmt: skip
        return LvsResult(
            match=bool(match) if match is not None else None,
            mismatches=mism, messages=msgs, artifacts=arts,
            engine=str(res.get("backend") or "") or None,
            runtime_s=float(res["runtime_s"]) if res.get("runtime_s") is not None else None,
        )  # fmt: skip

    async def _export_gds(self, w: Worker, req: ExportLayoutRequest, run_dir: Path) -> OpResult:
        canvas = req.layout_path.strip()
        out = Path(req.out_path) if req.out_path else run_dir / f"{_safe(canvas)}.gds"
        if canvas not in await self._designs(w):
            saved = Path(req.fallback_gds) if req.fallback_gds else None
            if saved is None or not saved.is_file():
                return OpResult(
                    ok=False,
                    messages=[
                        f"design {canvas} is not in the AICL worker (restarted, or released), and "
                        f"no GDS was saved for it; run Placing or Routing with {self.name} again "
                        "to rebuild the design"
                    ],
                )
            out.parent.mkdir(parents=True, exist_ok=True)
            if out.resolve() != saved.resolve():
                shutil.copyfile(saved, out)
            return OpResult(
                messages=[
                    f"warning: design {canvas} is not in the AICL worker; exported the GDS saved "
                    f"after job {saved.parent.name}"
                ],
                artifacts=[Artifact(kind=ArtifactKind.GDS, path=str(out))],
            )
        gds = await self._export(w, canvas, out)
        return OpResult(
            messages=[f"wrote {Path(gds).name}"],
            artifacts=[Artifact(kind=ArtifactKind.GDS, path=gds)],
        )
