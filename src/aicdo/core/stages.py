"""Stage registry: the flow stages, their actions, input resolution and output application."""

from __future__ import annotations

import contextlib
import json
import re
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from aicdo.core.design import (
    STAGE_ORDER,
    Design,
    DesignError,
    DesignStore,
    NetlistFileExists,
    NetlistOrigin,
    mark_downstream_stale,
    netlist_file_name,
    template_netlist_file,
    text_hash,
)
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.backendname import BackendName
from aicdo.ir.cellspec import Constraints
from aicdo.ir.devicelib import DeviceLibrary, LibraryError
from aicdo.ir.handoff import library_fits
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import parse_spice
from aicdo.ir.physical import Placement
from aicdo.ops.catalogue import get_op
from aicdo.ops.domains import default_keys
from aicdo.pdks.names import detect_pdk

if TYPE_CHECKING:
    from aicdo.core.engine import Engine


class StageError(Exception):
    pass


class UnknownStage(StageError, KeyError):
    pass


class UnknownAction(StageError, KeyError):
    pass


class StageIncompatible(StageError):
    """No (or the requested) backend can run this stage action on the design."""


class MissingInputs(StageError):
    """The design lacks something the action reads (netlist, layout)."""


class StageAction(BaseModel):
    id: str
    label: str
    op: str | None = Field(None, description="Operation to run; None for edits without a job")
    reads: list[str] = Field(default_factory=list, description="Required design fields")
    writes: list[str] = Field(default_factory=list, description="Design fields it replaces")
    request_defaults: dict[str, Any] = Field(default_factory=dict)


class StageDef(BaseModel):
    id: str
    label: str
    default_action: str
    actions: list[StageAction]

    def action(self, action_id: str | None) -> StageAction:
        wanted = action_id or self.default_action
        for a in self.actions:
            if a.id == wanted:
                return a
        raise UnknownAction(f"stage {self.id!r} has no action {wanted!r}")


def _a(
    id: str,
    label: str,
    op: str | None,
    reads: list[str] | None = None,
    writes: list[str] | None = None,
    **defaults: Any,
) -> StageAction:
    return StageAction(
        id=id, label=label, op=op, reads=reads or [], writes=writes or [], request_defaults=defaults
    )


STAGES: list[StageDef] = [
    StageDef(
        id="netlist",
        label="Netlist",
        default_action="check",
        actions=[
            _a("edit", "Edit", None, writes=["netlist"]),
            _a("import", "Import", "netlist.import", writes=["netlist"]),
            _a("check", "Check", "netlist.check", ["netlist"]),
            _a("analyze", "Find constraints", "netlist.analyze", ["netlist"], ["constraints"]),
            _a("from_template", "From template", "netlist.from_template", writes=["netlist"]),
            _a("convert_cdl", "Convert to CDL", "netlist.convert", ["netlist"], to="cdl"),
            _a(
                "convert_spice",
                "Convert to SPICE",
                "netlist.to_standard",
                ["netlist"],
                ["netlist"],
            ),
            _a("to_schematic", "To schematic", "schematic.create", ["netlist"]),
            _a("from_schematic", "From schematic", "netlist.export", writes=["netlist"]),
        ],
    ),
    StageDef(
        id="cell",
        label="Cell creation",
        default_action="from_netlist",
        actions=[
            _a(
                "from_netlist",
                "From netlist",
                "layout.create_from_netlist",
                ["netlist"],
                ["layout"],
            ),
            _a("import_gds", "Import GDS", "layout.import_gds", writes=["layout"]),
        ],
    ),
    StageDef(
        id="placing",
        label="Placing",
        default_action="place",
        actions=[_a("place", "Place", "layout.place", ["layout"], ["layout"])],
    ),
    StageDef(
        id="routing",
        label="Routing",
        default_action="route",
        actions=[_a("route", "Route", "layout.route", ["layout"], ["layout"])],
    ),
    StageDef(
        id="verification",
        label="Verification",
        default_action="drc",
        actions=[
            _a("drc", "DRC", "verify.drc", ["layout"]),
            _a("lvs", "LVS", "verify.lvs", ["layout", "netlist"]),
            _a("check", "Internal checks", "layout.check", ["layout"]),
        ],
    ),
    StageDef(
        id="simulation",
        label="Simulation",
        default_action="run",
        actions=[_a("run", "Simulate", "sim.run", ["netlist"])],
    ),
    StageDef(
        id="generation",
        label="Generation",
        default_action="generate",
        actions=[_a("generate", "Generate", "generator.generate", ["netlist"], ["layout"])],
    ),
]
assert tuple(s.id for s in STAGES) == STAGE_ORDER
_BY_ID = {s.id: s for s in STAGES}

STAGE_ENTRY_POINT_GROUP = "aicdo.stages"
_EXTRA: dict[str, StageDef] = {}
_stage_eps_loaded = False
stage_load_errors: dict[str, str] = {}


def register_stage(stage: StageDef) -> None:
    """Add a stage after the built-in ones (plugins; also reachable via `aicdo.stages`)."""
    if stage.id in _BY_ID:
        raise ValueError(f"stage {stage.id!r} already exists")
    _EXTRA[stage.id] = stage


def _load_stage_entry_points() -> None:
    """Each `aicdo.stages` entry point is a StageDef, or a callable returning one or a list."""
    global _stage_eps_loaded
    if _stage_eps_loaded:
        return
    _stage_eps_loaded = True
    for ep in entry_points(group=STAGE_ENTRY_POINT_GROUP):
        try:
            obj = ep.load()
            value = obj() if callable(obj) and not isinstance(obj, StageDef) else obj
            for sd in value if isinstance(value, list | tuple) else [value]:
                register_stage(StageDef.model_validate(sd))
        except Exception as exc:
            stage_load_errors[ep.name] = f"{type(exc).__name__}: {exc}"


def all_stages() -> list[StageDef]:
    """Built-in stages, then registered and entry-point stages."""
    _load_stage_entry_points()
    return [*STAGES, *_EXTRA.values()]


def get_stage(stage_id: str) -> StageDef:
    if stage_id in _BY_ID:
        return _BY_ID[stage_id]
    _load_stage_entry_points()
    try:
        return _EXTRA[stage_id]
    except KeyError:
        known = ", ".join([*_BY_ID, *_EXTRA])
        raise UnknownStage(f"unknown stage {stage_id!r}; known: {known}") from None


# ---------------------------------------------------------------- compatibility


class BackendCompat(BaseModel):
    backend: BackendName
    ok: bool
    reason: str
    needs_export: bool = False
    placement_from: str | None = Field(
        None, description="Set when the stage routes the design's placement (placement handoff)"
    )
    recreates_cell: bool = False
    uses_library: bool = False
    devices_from: str | None = Field(
        None,
        description="Cell creation: the backend whose device generator makes the devices "
        "(MAGICAL on a real PDK uses native's)",
    )
    template_driven: bool = Field(
        False,
        description="The backend runs this action from one of its generator templates, not from "
        "the netlist (BAG): From template with any backend, Cell creation with BAG",
    )
    takes: list[str] = Field(
        default_factory=list,
        description="Request fields of the action's op that only some backends take (the op "
        "marks them `x-feature: <capability feature>`) and this backend does: it declares that "
        "feature. The web shows such a field only for the backends that take it",
    )
    options_schema: dict[str, Any] = Field(
        default_factory=dict,
        description="JSON Schema (object) of the backend's own `options` of the action, from the "
        "capability feature `options_schema`; the web shows them as form fields. A property "
        "with `x-bind: constraints.<kind>` declares a constraint kind the backend consumes "
        "(`aicdo.ir.constraint_schema`)",
    )


def feature_fields(op: str) -> dict[str, str]:
    """Request fields of `op` that only backends with a capability feature take, as
    {field: feature}: the fields whose schema carries `x-feature` (ops/catalogue.py)."""
    out: dict[str, str] = {}
    for name, info in get_op(op).request_model.model_fields.items():
        extra = info.json_schema_extra
        feat = extra.get("x-feature") if isinstance(extra, dict) else None
        if isinstance(feat, str) and feat:
            out[name] = feat
    return out


def template_driven(backend: Any, op: str | None) -> bool:
    """Whether `backend` runs `op` from a template: `netlist.from_template` always is (the
    template comes from `generator.list_templates`); a cell creator that requires the
    `template` option (BAG) is."""
    if op == "netlist.from_template":
        return bool(backend.supports("generator.list_templates"))
    if op == "generator.generate":  # a generator that draws only from a template says so
        cap = backend.capabilities().get(op)
        return bool(cap and cap.features.get("template_driven"))
    if op == "layout.create_from_netlist":
        cap = backend.capabilities().get(op)
        return bool(cap and cap.features.get("requires_option") == "template")
    return False


async def op_features(engine: Engine, backend: str, op: str) -> dict[str, Any]:
    """Features of `backend`'s capability for `op` (none when it does not load or lacks the op)."""
    try:
        cap = (await engine.get_backend(backend)).capabilities().get(op)
    except Exception:  # noqa: BLE001 - a backend that does not load declares nothing
        return {}
    return dict(cap.features) if cap else {}


def missing_inputs(design: Design, action: StageAction) -> list[str]:
    out: list[str] = []
    if "netlist" in action.reads and design.netlist is None:
        out.append("netlist")
    if "layout" in action.reads and design.layout is None:
        out.append("layout")
    return out


class PlacementSource(BaseModel):
    """A placement another job made (stage param ``placement_from``)."""

    job: str
    backend: BackendName
    path: str
    op: str = ""


def _placement_artifact(result: dict[str, Any] | None) -> str | None:
    for a in (result or {}).get("artifacts", []):
        if a.get("kind") == ArtifactKind.PLACEMENT.value and a.get("path"):
            return str(a["path"])
    return None


def resolve_placement(engine: Engine, design: Design, ref: str) -> PlacementSource:
    """The placement JSON of job `ref`, or of the design's current placing job (`current`).

    The job's own render snapshot is preferred (a shared run directory may have been rewritten
    by a later run). Raises `MissingInputs` when there is no such placement.
    """
    from aicdo.core.jobs import JobState

    wanted = ref.strip()
    if wanted in ("", "current"):
        last = design.stages.get("placing")
        job_id = last.last_job if last is not None else None
        if not job_id:
            raise MissingInputs("placement_from=current: the design has no placing job yet")
    else:
        job_id = wanted
    try:
        job = engine.jobs.get(job_id)
    except KeyError:
        raise MissingInputs(f"placement_from: unknown job {job_id!r}") from None
    if job.state != JobState.SUCCEEDED:
        raise MissingInputs(f"placement_from: job {job_id} did not succeed ({job.state.value})")
    art = _placement_artifact(job.result)
    if art is None:
        raise MissingInputs(
            f"placement_from: job {job_id} ({job.backend} {job.op}) exported no placement"
        )
    snap = Path(job.run_dir) / "render" / "placement.json"
    path = str(snap) if snap.is_file() else art
    if not Path(path).is_file():
        raise MissingInputs(f"placement_from: the placement file of job {job_id} is gone")
    return PlacementSource(job=job.id, backend=job.backend, path=path, op=job.op)


def effective_pdk(
    engine: Engine, design: Design, op: str | None, pdk: str | None = None
) -> str | None:
    """The PDK a stage job runs on: the picked `pdk`, else (cell creation) the PDK the netlist's
    device models identify, else the design's PDK, else the project's."""
    if pdk:
        return pdk
    if op == "layout.create_from_netlist":
        found = detect_pdk(engine.designs.read_netlist(design))
        if found:
            return found
    return design.pdk or engine.project.config.pdk


def _lacks_op(c: BackendCompat, op: str | None) -> bool:
    return c.reason == f"does not support {op}"


def _missing_run_file(cap: Any, ref: LayoutRef) -> str | None:
    """The reason when the capability's feature `requires_run_file` (`{ref_kind, glob, reason}`)
    names a file the run directory of `ref` does not have yet (a check that reads what a later
    stage writes), else None."""
    need = cap.features.get("requires_run_file") if cap else None
    if not isinstance(need, dict) or ref.kind != need.get("ref_kind") or not ref.run_dir:
        return None
    if any(Path(ref.run_dir).glob(str(need.get("glob") or "*"))):
        return None
    return str(need.get("reason") or "the run has not produced the file this action reads")


async def compatible(
    engine: Engine,
    stage: str,
    action: str | None,
    backend: str,
    design: Design,
    placement_from: str | None = None,
    pdk: str | None = None,
    foreign_cell: str | None = None,
    source: str | None = None,
) -> BackendCompat:
    """`_compatible`, plus the `template_driven` flag of the action on that backend."""
    c = await _compatible(
        engine, stage, action, backend, design, placement_from, pdk, foreign_cell, source
    )
    op = get_stage(stage).action(action).op
    if c.ok and op:
        with contextlib.suppress(Exception):
            cap = (await engine.get_backend(backend)).capabilities().get(op)
            if cap and isinstance(cap.features.get("options_schema"), dict):
                c.options_schema = dict(cap.features["options_schema"])
            if cap:
                c.takes = [f for f, feat in feature_fields(op).items() if cap.features.get(feat)]
    if op in ("netlist.from_template", "layout.create_from_netlist", "generator.generate"):
        # a backend that fails to load keeps the default: its reason already says so
        with contextlib.suppress(Exception):
            c.template_driven = template_driven(await engine.get_backend(backend), op)
    if op == "layout.create_from_netlist":
        with contextlib.suppress(Exception):
            cap = (await engine.get_backend(backend)).capabilities().get(op)
            table = (cap.features.get("devices_from") if cap else None) or {}
            eff = (effective_pdk(engine, design, op, pdk) or "").lower()
            src = next((v for k, v in table.items() if str(k).lower() == eff), None)
            if src and not str(src).startswith(backend):
                c.devices_from = str(src)
                notes = (cap.features.get("devices_note") if cap else None) or {}
                note = next((v for k, v in notes.items() if str(k).lower() == eff), None)
                if c.ok:
                    why = note or (
                        f"{backend} has no device generator for {eff}: its own runs only on its "
                        "mock PDK"
                    )
                    c.reason = f"{c.reason}; the devices come from {src} ({why})"
    return c


def _source_refusal(backend: Any, op: str, source: str) -> str | None:
    """Why `backend` cannot take the source file `source` for `op`: the capability's `accepts`
    feature lists the file suffixes it reads (none declared: any)."""
    cap = backend.capabilities().get(op)
    accepts = [str(x).lower() for x in (cap.features.get("accepts") if cap else None) or []]
    suffix = Path(source).suffix.lower()
    if accepts and suffix not in accepts:
        return f"does not read {suffix or 'this'} sources (accepts {', '.join(accepts)})"
    return None


async def _compatible(
    engine: Engine,
    stage: str,
    action: str | None,
    backend: str,
    design: Design,
    placement_from: str | None = None,
    pdk: str | None = None,
    foreign_cell: str | None = None,
    source: str | None = None,
) -> BackendCompat:
    """Can `backend` run this stage action on the design as it is now, and why not.

    `foreign_cell` ("rebuild" | "error"; default the config's `[stages] foreign_cell`, else
    "rebuild") says what a backend that cannot use the design's cell does: rebuild it, or not ok.

    With `placement_from` (Routing) the answer is about routing that placement, whichever
    backend made it, instead of the design's own layout. `pdk` is the process picked for the
    job (default: see `effective_pdk`); a backend that does not support it is not ok.
    """
    act = get_stage(stage).action(action)
    if act.op is None:
        return BackendCompat(backend=backend, ok=False, reason="built in, no backend")
    try:
        b = await engine.get_backend(backend)
    except Exception as exc:
        return BackendCompat(backend=backend, ok=False, reason=f"failed to load: {exc}")
    if not b.supports(act.op):
        return BackendCompat(backend=backend, ok=False, reason=f"does not support {act.op}")
    if (why := b.pdk_support(act.op, effective_pdk(engine, design, act.op, pdk))) is not None:
        return BackendCompat(backend=backend, ok=False, reason=why)
    if source and (why := _source_refusal(b, act.op, source)) is not None:
        return BackendCompat(backend=backend, ok=False, reason=why)
    pr = await engine.probe_backend(backend)
    if not pr.available:
        why = pr.details.get("error") or pr.details.get("reason") or "tool not found"
        return BackendCompat(backend=backend, ok=False, reason=f"unavailable ({why})")
    if placement_from is not None and act.op == "layout.route":
        return _handoff_compat(engine, backend, b.capabilities(), design, placement_from)
    ref = design.layout
    if "layout" not in act.reads or ref is None:
        return BackendCompat(backend=backend, ok=True, reason="available")
    ref = await _with_owner(engine, ref)
    if (why := _missing_run_file(b.capabilities().get(act.op), ref)) is not None:
        return BackendCompat(backend=backend, ok=False, reason=why)
    if act.op == "layout.route" and backend != _owner_of(ref):
        # no router continues a layout of another backend (not from its GDS either): it routes the
        # placement the owner exported, on its own devices, or it refuses
        return _auto_handoff_compat(engine, backend, b.capabilities(), design, ref)
    policy = foreign_policy(engine, foreign_cell)
    lib = _library_of(ref) if act.op == "layout.place" and backend != _owner_of(ref) else None
    if lib is not None:
        if b.consumes_device_library(act.op) and b.pdk_support(act.op, lib.pdk) is None:
            return BackendCompat(
                backend=backend,
                ok=True,
                uses_library=True,
                reason=f"places the {lib.producer} device library ({len(lib.devices)} device "
                f"cell(s), {lib.instance_count} instance(s)); the cell is not rebuilt",
            )
        return _recreate_compat(
            engine, backend, b, design, ref, pdk, policy, lib.producer, "device library"
        )
    if ref.kind == "gds":
        return BackendCompat(backend=backend, ok=True, reason="uses the GDS layout")
    if act.op == "layout.place" and backend != _owner_of(ref):
        # a placer works on a cell it created itself: another backend's cell (or its device
        # preview) is no input, so the cell is rebuilt from the netlist first
        return _recreate_compat(engine, backend, b, design, ref, pdk, policy)
    if ref.kind == "session":
        if backend == ref.backend:
            return BackendCompat(
                backend=backend, ok=True, reason=f"uses the open canvas {ref.canvas}"
            )
        owner = ref.backend or ""
        try:
            ob = await engine.get_backend(owner)
        except Exception:
            ob = None
        if ob is None or not ob.supports("layout.export_gds"):
            return BackendCompat(
                backend=backend,
                ok=False,
                reason=f"layout is a {owner} session and {owner} cannot export it",
            )
        return BackendCompat(
            backend=backend,
            ok=True,
            needs_export=True,
            reason=f"layout is a {owner} session: GDS is exported from {owner} first",
        )
    # run directories (a kind the owning backend declares with `ref`): only the owner continues them
    owner = ref.backend or ""
    feats = await op_features(engine, owner, "layout.create_from_netlist") if owner else {}
    label = str(feats.get("ref_label") or owner or ref.kind)
    if backend == owner:
        return BackendCompat(backend=backend, ok=True, reason=f"continues the {label} run")
    if ref.preview_path:
        return BackendCompat(backend=backend, ok=True, reason=f"uses the {label} run's GDS preview")
    if feats.get("ref_no_gds"):
        return BackendCompat(backend=backend, ok=False, reason=str(feats["ref_no_gds"]))
    return BackendCompat(
        backend=backend,
        ok=False,
        reason=f"layout is a {label} run without a GDS: only {owner} can continue it",
    )


def _uncovered_devices(engine: Engine, design: Design, placement_path: str) -> list[str]:
    """Netlist devices (top circuit) the placement file has no entry for; empty when it covers
    them, or when the netlist or placement cannot be read (the run then says why)."""
    from aicdo.ir.handoff import entry_of
    from aicdo.ir.netlist import parse_spice

    try:
        text = engine.designs.read_netlist(design)
        placement = Placement.model_validate_json(Path(placement_path).read_text())
        if text is None:
            return []
        nl = parse_spice(text)
        top = nl.find_subckt(design.top) if design.top else None
        circuit = top or (nl.subckts[0] if nl.subckts and not nl.devices else nl)
        names = [d.name for d in circuit.devices]
    except (OSError, ValueError):
        return []
    return [n for n in names if entry_of(placement, n) is None]


def _lib_fits_placement(lib: DeviceLibrary, placement_path: str) -> bool:
    """True when the placement file was made on the library's device cells."""
    try:
        placement = Placement.model_validate_json(Path(placement_path).read_text())
        lib = lib.for_placement(placement)
        return library_fits(lib.load_problem(), placement) is None
    except (OSError, ValueError, LibraryError):
        return False


def _auto_handoff_compat(
    engine: Engine, backend: str, caps: dict[str, Any], design: Design, ref: LayoutRef
) -> BackendCompat:
    """Routing a layout another backend owns: route its current placement, or say why not."""
    owner = _owner_of(ref)
    who = f"the {owner} layout" if owner else "this layout"
    cap = caps.get("layout.route")
    if not (cap and cap.features.get("placement_from")):
        if cap and cap.features.get("route_hint"):
            hint = str(cap.features["route_hint"])
        else:
            hint = f"only {owner or 'its owner'} can continue it; {backend} routes only its own "
            hint += f"placement: place with {backend} first"
        return BackendCompat(backend=backend, ok=False, reason=f"cannot route {who} ({hint})")
    placing = design.stages.get("placing")
    if placing is None or placing.status != "done":
        return BackendCompat(
            backend=backend,
            ok=False,
            reason=f"cannot route {who} directly and there is no current placement to hand "
            "off: run Placing first",
        )
    c = _handoff_compat(engine, backend, caps, design, "current")
    if not c.ok:
        return BackendCompat(
            backend=backend,
            ok=False,
            reason=f"cannot route {who} directly and its placement cannot be handed off: "
            f"{c.reason}",
        )
    src = resolve_placement(engine, design, "current")
    if owner and src.backend != owner:
        return BackendCompat(
            backend=backend,
            ok=False,
            reason=f"the current placement is from {src.backend}, not from {who}: place again",
        )
    return c.model_copy(update={"placement_from": "current"})


def _owner_of(ref: LayoutRef) -> str:
    """The backend that owns the layout (see `_with_owner` for refs that name none)."""
    return ref.backend or ""


async def _with_owner(engine: Engine, ref: LayoutRef) -> LayoutRef:
    """`ref` with its owner filled in. Every backend names itself on the refs it makes; for an old
    run-directory ref without one, the owner is the backend that declares the ref's kind (the
    `ref` feature of its `layout.create_from_netlist`)."""
    if ref.backend or ref.kind in ("gds", "session"):
        return ref
    for name in engine.registry.names():
        if (await op_features(engine, name, "layout.create_from_netlist")).get("ref") == ref.kind:
            return ref.model_copy(update={"backend": name})
    return ref


FOREIGN_CELL_POLICIES = ("rebuild", "error")


def foreign_policy(engine: Engine, explicit: str | None = None) -> str:
    """ "rebuild" or "error": the stage param, else `[stages] foreign_cell`, else "rebuild"."""
    for v in (explicit, engine.project.config.foreign_cell()):
        if v and str(v).lower() in FOREIGN_CELL_POLICIES:
            return str(v).lower()
    return "rebuild"


def _library_of(ref: LayoutRef) -> DeviceLibrary | None:
    """The design layout's device library, when it names one that still exists."""
    if not ref.device_lib or not Path(ref.device_lib).is_file():
        return None
    try:
        lib = DeviceLibrary.load(ref.device_lib)
        lib.check()
    except LibraryError:
        return None
    return lib


def _lvs_top(netlist: Path, cell: str | None) -> str | None:
    """The top subckt of an LVS netlist for a layout `cell`: the subckt of that name; else the
    one that names a prefix of it (a placement variant ``TOP_0`` of ``TOP``); else the only
    subckt no other one instantiates; else `cell` as it is."""
    try:
        subs = parse_spice(netlist.read_text(errors="replace")).subckts
    except Exception:  # noqa: BLE001 - an unreadable netlist: trust the ref
        return cell
    low = {sub.name.lower(): sub.name for sub in subs}
    if cell and cell.lower() in low:
        return low[cell.lower()]
    if cell:
        pre = [n for k, n in low.items() if re.fullmatch(rf"{re.escape(k)}_\d+", cell.lower())]
        if len(pre) == 1:
            return pre[0]
    used = {(d.model or "").lower() for sub in subs for d in sub.devices}
    roots = [sub.name for sub in subs if sub.name.lower() not in used]
    return roots[0] if len(roots) == 1 else cell


def _run_lvs_netlist(ref: LayoutRef | None) -> tuple[Path, str] | None:
    """`(netlist_lvs.sp, top cell)` of the run directory a layout ref lives in (the directory
    that holds its ``problem.json``), when the run wrote a flat LVS netlist."""
    if ref is None:
        return None
    if ref.run_dir:
        run = Path(ref.run_dir)
    elif ref.kind == "gds" and ref.path:
        run = Path(ref.path).resolve().parent
    else:
        return None
    problem, nl = run / "problem.json", run / "netlist_lvs.sp"
    if not nl.is_file():
        return None
    if not problem.is_file():
        # a run without a problem (hierarchical netlist): only a ref that names the run
        # directory itself is trusted; its layout cell may be a placement variant of the top
        # (``TOP_0``), so the top is the subckt of the file the cell stands for
        top = _lvs_top(nl, ref.cell) if ref.run_dir else None
        return (nl, top) if top else None
    try:
        cell = json.loads(problem.read_text()).get("cell")
    except (OSError, ValueError):
        return None
    return (nl, str(cell)) if cell else None


def _recreate_compat(
    engine: Engine,
    backend: str,
    b: Any,
    design: Design,
    ref: LayoutRef,
    pdk: str | None,
    policy: str = "rebuild",
    producer: str | None = None,
    what: str = "cell",
) -> BackendCompat:
    owner = producer or _owner_of(ref)
    op = "layout.create_from_netlist"
    if policy == "error":
        why = (
            f"cannot use the {owner} device library; rebuild disabled"
            if what == "device library"
            else f"cannot place the {owner} cell (no device library); rebuild disabled"
        )
        return BackendCompat(backend=backend, ok=False, reason=why)
    if not b.supports(op):
        return BackendCompat(
            backend=backend,
            ok=False,
            reason=f"layout was made by {owner}, and {backend} cannot create a cell to place",
        )
    if design.netlist is None:
        return BackendCompat(
            backend=backend,
            ok=False,
            reason=f"layout was made by {owner}: {backend} needs the netlist to rebuild the cell",
        )
    if (why := b.pdk_support(op, effective_pdk(engine, design, op, pdk))) is not None:
        return BackendCompat(backend=backend, ok=False, reason=why)
    return BackendCompat(
        backend=backend,
        ok=True,
        recreates_cell=True,
        reason=f"cannot place the {owner} {what}: rebuilds the cell with {backend} from the "
        "netlist first",
    )


def _handoff_compat(
    engine: Engine, backend: str, caps: dict[str, Any], design: Design, placement_from: str
) -> BackendCompat:
    try:
        src = resolve_placement(engine, design, placement_from)
    except MissingInputs as exc:
        return BackendCompat(backend=backend, ok=False, reason=str(exc))
    cap = caps.get("layout.route")
    if not (cap and cap.features.get("placement_from")):
        return BackendCompat(
            backend=backend,
            ok=False,
            reason=f"cannot route the {src.backend} placement (no placement handoff support)",
        )
    if design.netlist is None:
        return BackendCompat(
            backend=backend, ok=False, reason="routing a foreign placement needs the netlist"
        )
    pdk = (design.pdk or engine.project.config.pdk or "").lower()
    only = str(cap.features.get("handoff_only_pdk") or "").lower()
    if only and pdk and only not in pdk:
        label = cap.features.get("handoff_only_pdk_label") or only
        return BackendCompat(
            backend=backend, ok=False, reason=f"{backend} devices exist only for {label}, not {pdk}"
        )
    # what the backend does with the placement comes from its own capability features
    # (`handoff_fallback`: rebuilds devices; `handoff_library`: routes the producer's cells)
    feats = cap.features
    what = str(feats.get("handoff_fallback") or "on devices rebuilt from the netlist")
    lib = _library_of(design.layout) if design.layout is not None else None
    reason = f"routes the {src.backend} placement {{what}} (job {src.job})"
    if lib is not None and feats.get("handoff_library") and _lib_fits_placement(lib, src.path):
        what = str(feats["handoff_library"]).format(producer=lib.producer)
        return BackendCompat(backend=backend, ok=True, reason=reason.format(what=what))
    reason = reason.format(what=what)
    # rebuilding devices from the netlist needs a position for every netlist device
    if gap := _uncovered_devices(engine, design, src.path):
        return BackendCompat(
            backend=backend,
            ok=False,
            reason=reason
            + f". The {src.backend} placement has no position for {', '.join(gap)}; it is "
            "not per netlist device (placed library cells?), so the cells cannot be rebuilt "
            f"for {backend}"
            + (
                ""
                if lib is not None and feats.get("handoff_library")
                else f" ({backend} cannot route the {lib.producer if lib else src.backend} "
                "device cells)"
            ),
        )
    if src.backend != backend:
        if lib is None:
            why = f"{src.backend} left no device library"
        elif not feats.get("handoff_library"):
            why = f"{backend} cannot route another backend's device cells"
        else:
            why = f"the {src.backend} placement does not fit the {lib.producer} device library"
        reason += (
            f". WARNING: {why}: {backend} rebuilds the cells {what} and copies the positions; "
            f"the routed cells are not {src.backend}'s"
        )
    return BackendCompat(backend=backend, ok=True, reason=reason)


async def stage_backends(
    engine: Engine,
    design: Design,
    stage: str,
    action: str | None,
    placement_from: str | None = None,
    pdk: str | None = None,
    foreign_cell: str | None = None,
) -> list[BackendCompat]:
    """`compatible` for every backend that has the action's op (the Routing source select)."""
    act = get_stage(stage).action(action)
    out: list[BackendCompat] = []
    for name in engine.registry.names():
        c = await compatible(engine, stage, act.id, name, design, placement_from, pdk, foreign_cell)
        if c.ok or not _lacks_op(c, act.op):
            out.append(c)
    return out


class ActionStatus(BaseModel):
    id: str
    label: str
    op: str | None
    reads: list[str]
    writes: list[str]
    missing_inputs: list[str] = Field(default_factory=list)
    default_backend: str | None = None
    backends: list[BackendCompat] = Field(default_factory=list)
    foreign_cell: str = Field("rebuild", description="Config policy for backends that rebuild")


class StageStatus(BaseModel):
    id: str
    label: str
    default_action: str
    state: Any  # StageState dump
    actions: list[ActionStatus]


def config_default_backend(engine: Engine, stage: str, op: str) -> list[str]:
    """Preference order for auto-choosing: [stages.<id>] backend, then the domain default."""
    cfg = engine.project.config
    out: list[str] = []
    if (sb := cfg.stage_backend(stage)) is not None:
        out.append(sb)
    for key in default_keys(op):
        if (db := cfg.defaults.get(key)) is not None:
            out.append(db)
            break
    return out


async def choose_backend(
    engine: Engine,
    stage: str,
    action: str | None,
    design: Design,
    explicit: str | None,
    placement_from: str | None = None,
    pdk: str | None = None,
    foreign_cell: str | None = None,
    source: str | None = None,
) -> BackendCompat:
    act = get_stage(stage).action(action)
    assert act.op is not None
    if explicit is not None:
        explicit = engine.canonical(explicit)
        c = await compatible(
            engine, stage, act.id, explicit, design, placement_from, pdk, foreign_cell, source
        )
        if not c.ok:
            raise StageIncompatible(f"backend {explicit!r} cannot run {stage}:{act.id}: {c.reason}")
        return c
    tried: list[BackendCompat] = []
    rebuild: BackendCompat | None = None  # never silently recreate when the owner can run
    names = [*config_default_backend(engine, stage, act.op), *engine.registry.names()]
    for name in dict.fromkeys(names):
        if name not in engine.registry.names():
            continue
        c = await compatible(
            engine, stage, act.id, name, design, placement_from, pdk, foreign_cell, source
        )
        tried.append(c)
        if c.ok and c.recreates_cell:
            rebuild = rebuild or c
        elif c.ok:
            return c
    if rebuild is not None:
        return rebuild
    lines = "".join(f"\n  - {c.backend}: {c.reason}" for c in tried)
    raise StageIncompatible(f"no backend can run {stage}:{act.id}{lines}")


async def stage_statuses(engine: Engine, design: Design) -> list[StageStatus]:
    out: list[StageStatus] = []
    for sd in all_stages():
        acts: list[ActionStatus] = []
        for a in sd.actions:
            compats: list[BackendCompat] = []
            if a.op is not None:
                for name in engine.registry.names():
                    # the UI offers the rebuild; its checkbox sends foreign_cell=error
                    c = await compatible(engine, sd.id, a.id, name, design, foreign_cell="rebuild")
                    if c.ok or not _lacks_op(c, a.op):
                        compats.append(c)
            ok = {c.backend for c in compats if c.ok}
            prefs = config_default_backend(engine, sd.id, a.op) if a.op else []
            pref = [x for x in prefs if x in ok]
            acts.append(
                ActionStatus(
                    id=a.id,
                    label=a.label,
                    op=a.op,
                    reads=a.reads,
                    writes=a.writes,
                    missing_inputs=missing_inputs(design, a),
                    default_backend=pref[0] if pref else None,
                    backends=compats,
                    foreign_cell=foreign_policy(engine),
                )
            )
        state = design.stages.get(sd.id)
        out.append(
            StageStatus(
                id=sd.id,
                label=sd.label,
                default_action=sd.default_action,
                state=(state.model_dump(mode="json") if state else {"status": "idle"}),
                actions=acts,
            )
        )
    return out


# ---------------------------------------------------------------- inputs


def layout_path_of(ref: LayoutRef) -> str | None:
    """What `layout_path` means for a ref: the GDS file, or the canvas name of a session."""
    if ref.kind == "gds":
        return ref.path
    if ref.kind == "session":
        return ref.canvas
    return ref.preview_path  # run directories: their GDS preview, if any


def layout_cell_of(ref: LayoutRef) -> str | None:
    """The top cell inside the file `layout_path_of` names (a run's preview has its own top)."""
    if ref.kind in ("gds", "session"):
        return ref.cell
    return ref.preview_cell or ref.cell


_SUBCKT_DEF = re.compile(r"^\s*\.subckt\s+(\S+)", re.IGNORECASE | re.MULTILINE)


def _subckt_names(text: str) -> set[str]:
    """Lower-case names a netlist defines (``.subckt``) or instantiates (the model of an X card)."""
    names = {m.group(1).lower() for m in _SUBCKT_DEF.finditer(text)}
    for raw in text.splitlines():
        line = raw.strip()
        if line[:1] in ("x", "X"):
            toks = [t for t in line.split() if "=" not in t]
            if len(toks) >= 3:
                names.add(toks[-1].lower())
    return names


def _check_bound(
    design: Design, cell: str, bind: str, used: set[str], top_text: str | None
) -> None:
    """An abstract replaces the subcircuit ``bind`` of the design's netlist; one the netlist
    neither defines nor instantiates would be built from devices without a word: an error."""
    if bind.lower() in used:
        return
    defined = sorted(
        {m.group(1) for m in _SUBCKT_DEF.finditer(top_text or "")} - {design.top or ""}
    )
    raise MissingInputs(
        f"abstract {cell!r} is bound to subcircuit {bind!r}, which the netlist of design "
        f"{design.name!r} does not instantiate; no instance would use it and the design would be "
        f"built from devices. Subcircuits of the netlist: {', '.join(defined) or 'none'}. "
        "Set the abstract's subcircuit to one of them (AbstractBlock.subckt)."
    )


def _rename_subckt(text: str, old: str, new: str) -> str:
    """``text`` with the definition of subcircuit ``old`` (its ``.subckt`` and ``.ends`` lines)
    renamed ``new``."""
    esc = re.escape(old)
    text = re.sub(rf"^(\s*\.subckt\s+){esc}(?=\s|$)", rf"\g<1>{new}", text, flags=re.I | re.M)
    return re.sub(rf"^(\s*\.ends\s+){esc}(?=\s|$)", rf"\g<1>{new}", text, flags=re.I | re.M)


def resolve_abstracts(store: DesignStore, design: Design) -> list[AbstractBlock]:
    """The design's abstract blocks with every ``from_design`` replaced by files.

    A block taken from another design uses that design's GDS layout and netlist and replaces an
    earlier import of the same cell (the other design may have been regenerated). The other design
    needs a ``gds`` layout (a session canvas must be exported first, e.g. by running its routing
    with ``export_gds``).

    Three names are kept apart: the GDS cell (the source layout's cell, not the block's ``cell``,
    which a backend binds the abstract to), the subcircuit the source netlist defines (its top),
    and the subcircuit the design's own netlist instantiates (what a backend binds the abstract
    to). The last is the block's ``subckt``, else its ``cell`` if the design's netlist uses that
    name, else the source's top. When the source netlist names its subcircuit differently, a
    renamed copy of it is written to the design's ``abstracts/`` folder, so that the subcircuit
    the worker binds to exists in the netlist it is given.
    """
    out: list[AbstractBlock] = []
    top_text = store.read_netlist(design)
    used = _subckt_names(top_text) if top_text else set()
    for b in design.abstracts:
        if b.from_design is None:
            _check_bound(design, b.cell, b.subckt_name, used, top_text)
            out.append(b)
            continue
        try:
            src = store.get(b.from_design)
        except DesignError:
            raise MissingInputs(f"abstract {b.cell!r}: unknown design {b.from_design!r}") from None
        ref = src.layout
        if ref is None or ref.kind != "gds" or not ref.path:
            raise MissingInputs(
                f"abstract {b.cell!r}: design {src.name!r} has no GDS layout "
                "(run its cell/generation stage, with a GDS export, first)"
            )
        nl = store.netlist_path(src)
        gds_cell = ref.cell or b.cell
        if b.subckt:
            bind = b.subckt
        else:
            wanted = [b.cell, *([src.top] if src.top else [])]
            bind = next((c for c in wanted if c.lower() in used), b.cell)
        _check_bound(design, b.cell, bind, used, top_text)
        nl_path = str(nl) if nl is not None and nl.is_file() else None
        if nl_path is not None and src.top and src.top.lower() != bind.lower():
            # the source netlist defines its top under another name than the design uses
            derived = store.dir(design.name) / "abstracts" / f"{_safe_file(b.cell)}.sp"
            derived.parent.mkdir(parents=True, exist_ok=True)
            derived.write_text(_rename_subckt(Path(nl_path).read_text(), src.top, bind))
            nl_path = str(derived)
        out.append(
            b.model_copy(
                update={
                    "cell": gds_cell,
                    "gds_path": ref.path,
                    "netlist_path": nl_path,
                    "subckt": bind if bind != gds_cell else None,
                    "from_design": None,
                    "replace": True,
                }
            )
        )
    return out


def _safe_file(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name)


def with_netlist_origin(
    store: DesignStore, design: Design, request: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """Cell creation of a template-driven backend: the template and parameters of the Netlist
    stage's From template run, when the request names no template of its own.

    Returns the request and the `warning:` lines for the result. A request with no template gets
    `options.specs_file` and `options.params` (JSON text) from `design.netlist_origin`, and
    `options.netlist_origin` = `template` (the netlist is as the run made it) or
    `template-edited` (its hash differs: it was edited since); the backend decides what an edited
    netlist means for its modes. A request that names another template than the recorded one is
    an explicit override, warned. With no record nothing is filled (the backend asks for a pick).
    """
    org = design.netlist_origin
    if org is None:
        return request, []
    opts = dict(request.get("options") or {})
    npath = store.netlist_path(design)
    edited = npath is None or not npath.is_file() or text_hash(npath.read_text()) != org.sha256
    own = opts.get("specs_file") or opts.get("template")
    if own:
        if str(own) != org.template:
            return request, [
                f"warning: this cell uses the template {own}, not {org.template} that made the "
                f"design netlist (Netlist stage, job {org.job or '?'}): the cell and the "
                "netlist may not match"
            ]
        return request, []
    opts["specs_file"] = org.template
    if org.params and "params" not in opts:
        opts["params"] = json.dumps(org.params, sort_keys=True)
    opts["netlist_origin"] = "template-edited" if edited else "template"
    return {**request, "options": opts}, []


def with_generation_origin(design: Design, request: dict[str, Any]) -> dict[str, Any]:
    """Generation on a template-driven backend with no template of its own: the template and
    parameters of the Netlist stage's From template run, when the design has one."""
    org = design.netlist_origin
    opts = request.get("options") or {}
    if org is None or request.get("template") or opts.get("specs_file"):
        return request
    out = {**request, "template": org.template}
    if org.params and not request.get("params"):
        out["params"] = dict(org.params)
    return out


def build_request(
    store: DesignStore,
    design: Design,
    action: StageAction,
    params: dict[str, Any],
    pdk: str | None,
    export: LayoutRef | None = None,
) -> dict[str, Any]:
    """Fill the op request from the design; explicit `params` always win.

    `export` replaces the design layout by an exported GDS ref (automatic pre-step).
    """
    assert action.op is not None
    fields = get_op(action.op).request_model.model_fields
    req: dict[str, Any] = {**action.request_defaults, **params}
    explicit = set(req)

    def fill(key: str, value: Any) -> None:
        if key in fields and key not in req and value is not None:
            req[key] = value

    npath = store.netlist_path(design)
    if npath is not None and "netlist_text" not in req and "text" not in req:
        for key in ("netlist_path", "path"):
            if key in fields:
                fill(key, str(npath))
                break
    ref = export or design.layout
    if action.op == "verify.lvs" and ref is not None and "netlist_path" not in explicit:
        # a layout built from the device library is compared against the library's LVS netlist
        # (M cards with the drawn devices); its top subcircuit is the library's cell
        # (an exported GDS ref does not carry the library: take the design layout's)
        lib = _library_of(ref) or (_library_of(design.layout) if design.layout else None)
        if lib is not None and lib.path(lib.netlist_lvs).is_file():
            req["netlist_path"] = str(lib.path(lib.netlist_lvs))
            fill("top", lib.cell)
        elif (flat := _run_lvs_netlist(ref) or _run_lvs_netlist(design.layout)) is not None:
            # a run without a device library (native with abstract blocks) still has the flat
            # LVS netlist next to its GDS: the abstracts' subcircuits are expanded in it
            req["netlist_path"] = str(flat[0])
            fill("top", flat[1])
    if (
        "fallback_gds" in fields
        and design.layout is not None
        and design.layout.kind == "session"
        and design.layout.preview_path
    ):
        fill("fallback_gds", design.layout.preview_path)  # the saved GDS, for a session gone
    if ref is not None and "layout" in action.reads:
        fill("layout", ref.model_dump(mode="json", exclude_none=True))
        fill("layout_path", layout_path_of(ref))
        fill("cell", layout_cell_of(ref))
    # an empty `abstracts` (a form's default) is not a choice: the design's blocks are the input
    if design.abstracts and "abstracts" in fields and not req.get("abstracts"):
        req["abstracts"] = [
            b.model_dump(mode="json", exclude_none=True) for b in resolve_abstracts(store, design)
        ]
    fill("name", design.name)
    fill("top", design.top)
    fill("pdk", design.pdk or pdk)
    if design.constraints is not None and not design.constraints.is_empty():
        # the design's constraints go to place/route/create requests unless params override
        fill("constraints", design.constraints.model_dump(mode="json"))
    if action.op == "generator.generate" and "spec" not in req:
        req["spec"] = {
            "name": design.name,
            "pdk": design.pdk or pdk or "",
            "netlist_path": str(npath) if npath else None,
            "top": design.top,
        }
        if design.constraints is not None and not design.constraints.is_empty():
            req["spec"]["constraints"] = design.constraints.model_dump(mode="json")
    return req


# ---------------------------------------------------------------- outputs


def _summary(op: str, result: dict[str, Any] | None, error: str | None) -> str:
    if result is None:
        return error or "failed"
    bits: list[str] = []
    if "violations" in result and result["violations"] is not None:
        bits.append(f"{result['violations']} violations")
    if "match" in result and result["match"] is not None:
        bits.append("LVS match" if result["match"] else "LVS mismatch")
    if op == "netlist.check":
        bits.append(f"{result.get('errors', 0)} errors, {result.get('warnings', 0)} warnings")
    if result.get("measures"):
        bits.append(f"{len(result['measures'])} measures")
    msgs = [str(m) for m in result.get("messages", [])][:2]
    parts = list(dict.fromkeys([*bits, *msgs]))  # drop repeats, e.g. "LVS match" twice
    return "; ".join(parts) or ("ok" if result.get("ok", True) else "failed")


#: Stage ops whose result keeps the design's device library on the layout.
_KEEP_LIBRARY_OPS = ("layout.place", "layout.route")


def template_netlist_target(request: dict[str, Any]) -> str | None:
    """The file the netlist of a `netlist.from_template` request is stored under: the request's
    `netlist_file`, else `<template name>.sp`. None when the request names no template."""
    template = request.get("template")
    if not template:
        return None
    return netlist_file_name(request.get("netlist_file"), template_netlist_file(str(template)))


def check_netlist_target(store: DesignStore, design: Design, params: dict[str, Any]) -> None:
    """Refuse a From template run whose netlist file name is another file of the design, before
    anything runs. Raises `NetlistFileExists`."""
    target = template_netlist_target(params)
    if target is None or target == design.netlist:
        return
    if store.resolve_file(design.name, target).exists():
        raise NetlistFileExists(
            f"the file {target!r} already exists in design {design.name!r}; "
            "choose another netlist file name"
        )


def apply_result(
    store: DesignStore,
    design: Design,
    stage: str,
    action: StageAction,
    job_id: str,
    backend: str,
    params: dict[str, Any],
    request: dict[str, Any],
    result: dict[str, Any] | None,
    error: str | None,
) -> None:
    """Record a finished job on the design (caller holds the lock and saves)."""
    assert action.op is not None
    st = design.stage(stage)
    ok = result is not None and bool(result.get("ok", True))
    st.backend, st.action, st.last_job, st.params = backend, action.id, job_id, params
    st.status = "done" if ok else "failed"
    st.summary = _summary(action.op, result, error)
    arts = (result or {}).get("artifacts", [])
    st.outputs = [Artifact.model_validate(a) for a in arts]
    if not ok or result is None:
        return
    changed = False
    if action.op == "netlist.import" and "path" in request:
        src = Path(str(request["path"]))
        store.set_netlist(design, src.read_text(), src.name, replace=True)
        design.netlist_origin = None
        changed = True
    elif action.op == "netlist.analyze":
        if result.get("constraints") is not None:
            design.constraints = Constraints.model_validate(result["constraints"])
            changed = True
    elif action.op in ("netlist.export", "netlist.from_template", "netlist.to_standard"):
        netlists = [a for a in arts if a.get("kind") in ("spice", "cdl")]
        keep = [a for a in netlists if (a.get("metadata") or {}).get("role") == "original"]
        art = next((a for a in netlists if a not in keep), None)
        if art is not None:
            ntext = Path(art["path"]).read_text()
            meta = art.get("metadata") or {}
            hint = result.get("top") or meta.get("top") or meta.get("cell")
            target = (
                template_netlist_target(request) if action.op == "netlist.from_template" else None
            )
            store.set_netlist(
                design, ntext, hint=str(hint) if hint else None, replace=True, file=target
            )
            changed = True
            design.netlist_origin = None
            if action.op == "netlist.from_template" and request.get("template"):
                params_ = request.get("params")
                design.netlist_origin = NetlistOrigin(
                    backend=backend, template=str(request["template"]),
                    params=dict(params_) if isinstance(params_, dict) else {},
                    job=job_id, sha256=text_hash(ntext),
                )  # fmt: skip
            kept: list[str] = []
            for orig in keep:  # the backend's own netlist, next to the design netlist
                src = Path(orig["path"])
                if src.is_file() and src.name != design.netlist:  # never over the netlist itself
                    kept.append(store.save_file(design.name, src.name, src.read_bytes()))
            if kept:
                # the backend's own "the original netlist is kept as <run path>" says it too: keep
                # only the line with the design's file
                parts = [
                    p
                    for p in st.summary.split("; ")
                    if not p.lower().startswith("the original netlist is kept as")
                ]
                st.summary = "; ".join(parts) + f"; original netlist kept as {', '.join(kept)}"
    elif result.get("layout"):
        new = LayoutRef.model_validate(result["layout"])
        old = design.layout
        if new.device_lib is None and old is not None and action.op in _KEEP_LIBRARY_OPS:
            new = new.model_copy(update={"device_lib": old.device_lib})
        design.layout = new
        changed = True
    elif action.op == "layout.import_gds":
        design.layout = LayoutRef(
            kind="gds",
            path=str(request["gds_path"]),
            cell=result.get("top_cell") or request.get("top_cell"),
            backend=backend,
        )
        changed = True
    elif action.op == "generator.generate":
        gds = next((a for a in arts if a.get("kind") == "gds"), None)
        if gds is not None:
            spec = request.get("spec", {})
            design.layout = LayoutRef(
                kind="gds", path=gds["path"], cell=spec.get("name"), backend=backend
            )
            changed = True
    if changed:
        mark_downstream_stale(design, stage)


def gds_from_artifacts(result: dict[str, Any]) -> str | None:
    for a in result.get("artifacts", []):
        if a.get("kind") == ArtifactKind.GDS.value:
            return str(a["path"])
    return None
