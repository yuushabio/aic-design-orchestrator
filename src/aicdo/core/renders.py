"""Renders of a design: the succeeded cell / placing / routing jobs and the layouts they produced.

Stage jobs are tagged with their design (``request["_stage"]``, see `Engine.submit`). When a layout
job finishes, `snapshot_render` copies its GDS (and routing / placement JSON) into
``<job run dir>/render/`` so the render stays viewable after a later run overwrote the shared
native run directory. `design_renders` lists them per backend, newest first; `resolve_render`
finds the file the viewer should dump.
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from aicdo.core.gallery import GALLERY_GDS, build_gallery, read_gallery
from aicdo.core.jobs import Job, JobContext, JobState
from aicdo.ir.backendname import BackendName
from aicdo.ir.layoutref import LayoutRef

if TYPE_CHECKING:
    from aicdo.core.design import Design
    from aicdo.core.engine import Engine
    from aicdo.core.layoutview import NetData

#: stage -> ops whose succeeded jobs are renders of that stage
STAGE_OPS: dict[str, tuple[str, ...]] = {
    "cell": ("layout.create_from_netlist", "layout.import_gds"),
    "placing": ("layout.place",),
    "routing": ("layout.route",),
}
_ALL_OPS = {op for ops in STAGE_OPS.values() for op in ops}
WIDTHS_ADJUSTED = "widths adjusted: "  # prefix of the ALIGN quantize warnings
RENDER_DIR = "render"
_KEEP_JSON = ("routing.json", "placement.json")


class RenderInfo(BaseModel):
    job: str
    backend: BackendName
    op: str
    action: str | None = None
    stage: str
    created_at: str
    finished_at: str | None = None
    layout: LayoutRef | None = None
    gds: str | None = Field(None, description="GDS the viewer shows (file name or path)")
    cell: str | None = None
    viewable: bool = False
    reason: str | None = Field(None, description="Why the render cannot be viewed")
    snapshot: bool = Field(False, description="The GDS is this job's own copy")
    current: bool = Field(False, description="This render is the design's current layout")
    gallery: bool = Field(False, description="The GDS is a gallery of all generated devices")
    preview: bool = Field(
        False, description="The job's own preview layout (what the design showed) has a snapshot"
    )
    metrics: dict[str, float | int | str] = Field(default_factory=dict)
    drc: int | None = Field(None, description="DRC violations of a later verification job")
    badges: list[str] = Field(default_factory=list, description='e.g. "mock PDK", "template cell"')
    render_only: bool = Field(False, description="Run for comparison; not applied to the design")
    placement: bool = Field(
        False, description="The job exported a placement another backend can route"
    )


class BackendRenders(BaseModel):
    backend: BackendName
    renders: list[RenderInfo]


class DesignRenders(BaseModel):
    design: str
    stage: str
    backends: list[BackendRenders]


def _tag(job: Job) -> dict[str, Any]:
    t = job.request.get("_stage")
    return t if isinstance(t, dict) else {}


def _since(job: Job, design: Design) -> bool:
    """A job of this design, not of an earlier, deleted design with the same name."""
    return (job.created_at or "") >= (design.created_at or "")


def _belongs(job: Job, design: str, stage: str) -> bool:
    tag = _tag(job)
    if tag:
        return tag.get("design") == design and tag.get("stage") == stage
    # untagged (older) jobs: only cell creation names its design
    return stage == "cell" and job.request.get("name") == design and job.op in STAGE_OPS[stage]


def _result_gds(result: dict[str, Any]) -> list[tuple[Path, dict[str, Any]]]:
    out: list[tuple[Path, dict[str, Any]]] = []
    for a in result.get("artifacts") or []:
        if a.get("kind") == "gds" and a.get("path"):
            out.append((Path(str(a["path"])), a.get("metadata") or {}))
    return out


def snapshot_render(job: Job, result: dict[str, Any] | None) -> None:
    """Copy the GDS and routing/placement JSON of a finished layout job into its run directory."""
    if result is None or not result.get("ok", True) or job.op not in _ALL_OPS:
        return
    dest = Path(job.run_dir) / RENDER_DIR
    files = [p for p, _ in _result_gds(result)]
    files += [
        Path(str(a["path"]))
        for a in result.get("artifacts") or []
        if a.get("path") and Path(str(a["path"])).name in _KEEP_JSON
    ]
    for src in files:
        if not src.is_file():
            continue
        with contextlib.suppress(OSError):
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest / src.name)


async def finish_render(eng: Engine, job: Job, result: dict[str, Any] | None) -> None:
    """Snapshot a finished layout job and build its cell gallery (a failing gallery is skipped)."""
    snapshot_render(job, result)
    await build_gallery(eng, job, result)


def _snapshot_gds(job: Job) -> Path | None:
    d = Path(job.run_dir) / RENDER_DIR
    if not d.is_dir():
        return None
    if (d / GALLERY_GDS).is_file() and read_gallery(job):
        return d / GALLERY_GDS
    gds = sorted(d.glob("*.gds"))
    pref = [p for p in gds if p.name in ("routed.gds", "placed.gds")]
    found = pref or gds
    return found[0] if found else None


def _source(job: Job) -> tuple[Path | None, bool, str | None, str | None]:
    """(gds file, is a snapshot, cell, reason when there is none)."""
    result = job.result or {}
    layout = LayoutRef.model_validate(result["layout"]) if result.get("layout") else None
    cell = (layout.preview_cell or layout.cell) if layout else None
    snap = _snapshot_gds(job)
    if snap is not None:
        gal = read_gallery(job) if snap.name == GALLERY_GDS else None
        return snap, True, str(gal["cell"]) if gal and gal.get("cell") else cell, None
    for p, meta in _result_gds(result):
        if p.is_file():
            return p, False, cell or meta.get("cell"), None
    if layout is None:  # an import job names its GDS only in the request
        layout = _job_layout(job)
        cell = cell or (layout.cell if layout else None)
    if layout is not None:
        gds = layout.gds_path()
        if gds and Path(gds).is_file():
            return Path(gds), False, cell, None
        if layout.kind == "session":
            return (
                None,
                False,
                cell,
                f"{layout.backend} canvas {layout.canvas}: no GDS exported yet",
            )
    return None, False, cell, "this job produced no GDS"


def _preview_snapshot(job: Job) -> tuple[Path, str | None] | None:
    """The stage's own layout, which may be its primary GDS or a separate preview."""
    result = job.result or {}
    if not result.get("layout"):
        return None
    layout = LayoutRef.model_validate(result["layout"])
    path = layout.preview_path or layout.gds_path()
    if not path:
        return None
    original = Path(path)
    snapshot = Path(job.run_dir) / RENDER_DIR / original.name
    for candidate in (snapshot, original):
        if candidate.is_file():
            return candidate, layout.preview_cell or layout.cell
    return None


def _norm(p: str | None) -> str | None:
    return str(Path(p).resolve()) if p else None


def _origin(job: Job) -> str | None:
    """The shared GDS path a job wrote (what later verification jobs read)."""
    result = job.result or {}
    if result.get("layout"):
        gds = LayoutRef.model_validate(result["layout"]).gds_path()
        if gds:
            return _norm(gds)
    arts = _result_gds(result)
    return _norm(str(arts[0][0])) if arts else None


def _verify_path(job: Job) -> str | None:
    req = job.request
    lp = req.get("layout_path")
    if not lp and isinstance(req.get("layout"), dict):
        lp = req["layout"].get("path") or req["layout"].get("preview_path")
    return _norm(str(lp)) if lp else None


def _job_layout(job: Job) -> LayoutRef | None:
    """The layout a finished job left on the design (what `apply_result` stores)."""
    result = job.result or {}
    if not result.get("ok", True):
        return None
    if result.get("layout"):
        return LayoutRef.model_validate(result["layout"])
    if job.op == "layout.import_gds" and job.request.get("gds_path"):
        return LayoutRef(
            kind="gds",
            path=str(job.request["gds_path"]),
            cell=result.get("top_cell") or job.request.get("top_cell"),
            backend=job.backend,
        )
    return None


def _badges(job: Job, result: dict[str, Any]) -> list[str]:
    """The tagged badges plus the ones the run itself earned ("widths adjusted" by ALIGN)."""
    out = [str(b) for b in _tag(job).get("badges", [])]
    if any(str(m).startswith(WIDTHS_ADJUSTED) for m in result.get("messages") or []):
        out.append("widths adjusted")
    return out


def _runtime_s(job: Job) -> float | None:
    if not job.finished_at:
        return None
    try:
        t0 = datetime.fromisoformat(job.started_at or job.created_at)
        t1 = datetime.fromisoformat(job.finished_at)
    except ValueError:
        return None
    return round(max((t1 - t0).total_seconds(), 0.0), 2)


def design_renders(eng: Engine, design: Design, stage: str) -> DesignRenders:
    ops = STAGE_OPS.get(stage)
    if ops is None:
        raise ValueError(f"stage {stage!r} has no renders; use cell, placing or routing")
    done = eng.jobs.list(JobState.SUCCEEDED)
    done = [j for j in done if _since(j, design)]
    jobs = [j for j in done if j.op in ops and _belongs(j, design.name, stage)]
    jobs.sort(key=lambda j: j.id, reverse=True)
    drc_jobs = sorted(
        (j for j in done if j.op == "verify.drc" and _tag(j).get("design") == design.name),
        key=lambda j: j.id,
    )
    layout_jobs = sorted(
        (j for j in done if j.op in _ALL_OPS and _tag(j).get("design") == design.name),
        key=lambda j: j.id,
    )
    current_job = next(
        (
            j.id
            for j in sorted(layout_jobs, key=lambda j: j.id, reverse=True)
            if not _tag(j).get("render_only")
            and design.layout is not None
            and _job_layout(j) == design.layout
        ),
        None,
    )

    def drc_of(job: Job) -> int | None:
        """Violations of the first DRC run on this job's GDS before another job rewrote it."""
        origin = _origin(job)
        if origin is None:
            return None
        later = [j for j in layout_jobs if j.id > job.id and _origin(j) == origin]
        limit = later[0].id if later else None
        for v in drc_jobs:
            if v.id > job.id and (limit is None or v.id < limit) and _verify_path(v) == origin:
                viol = (v.result or {}).get("violations")
                return int(viol) if isinstance(viol, int | float) else None
        return None

    by_backend: dict[str, list[RenderInfo]] = {}
    for j in jobs:
        gds, snap, cell, reason = _source(j)
        result = j.result or {}
        metrics = {
            k: v
            for k, v in (result.get("metrics") or {}).items()
            if isinstance(v, int | float | str)
        }
        gal = read_gallery(j) if snap else None
        if gal:
            for k in ("devices", "cell_bbox_um2", "device_area_um2"):
                if isinstance(gal.get(k), int | float):
                    metrics[k] = gal[k]
        if (rt := _runtime_s(j)) is not None:
            metrics["runtime_s"] = rt
        info = RenderInfo(
            job=j.id,
            backend=j.backend,
            op=j.op,
            action=_tag(j).get("action"),
            stage=stage,
            created_at=j.created_at,
            finished_at=j.finished_at,
            layout=LayoutRef.model_validate(result["layout"]) if result.get("layout") else None,
            gds=(gds.name if snap and gds else str(gds) if gds else None),
            cell=cell,
            viewable=gds is not None,
            reason=reason,
            snapshot=snap,
            current=j.id == current_job,
            gallery=gal is not None,
            preview=_preview_snapshot(j) is not None,
            metrics=metrics,
            drc=drc_of(j),
            badges=_badges(j, result),
            render_only=bool(_tag(j).get("render_only")),
            placement=any(a.get("kind") == "placement" for a in result.get("artifacts") or []),
        )
        by_backend.setdefault(j.backend, []).append(info)
    return DesignRenders(
        design=design.name,
        stage=stage,
        backends=[BackendRenders(backend=b, renders=r) for b, r in sorted(by_backend.items())],
    )


def resolve_render(
    eng: Engine, design: Design, job_id: str, preview: bool = False
) -> tuple[str, str | None, NetData | None]:
    """(GDS path, cell, nets) of one render of the design; raises `ViewError` if not viewable."""
    from aicdo.core.layoutview import ViewError, nets_from_file

    try:
        job = eng.jobs.get(job_id)
    except KeyError:
        raise ViewError(f"unknown job {job_id!r}", 404) from None
    stage = next((s for s, ops in STAGE_OPS.items() if job.op in ops), None)
    if (
        stage is None
        or job.state != JobState.SUCCEEDED
        or not _since(job, design)
        or not _belongs(job, design.name, stage)
    ):
        raise ViewError(f"job {job_id} is not a render of design {design.name!r}", 404)
    gds, snap, cell, reason = _source(job)
    if preview and (own := _preview_snapshot(job)) is not None:
        gds, snap, cell, reason = own[0], True, own[1], None
    if gds is None:
        raise ViewError(reason or "no layout to show")
    nets = nets_from_file(Path(job.run_dir) / RENDER_DIR / "routing.json") if snap else None
    return str(gds), cell, nets


# ---------------------------------------------------------------- create with several backends


class CellRendersBody(BaseModel):
    backends: list[str] | None = Field(None, description="Default: every backend that can run it")
    options: dict[str, dict[str, Any]] = Field(
        default_factory=dict, description="Per backend: request options for the create"
    )


def _pdk_rule_applies(rule: dict[str, Any], pdk: str | None) -> bool:
    """A feature rule's PDK condition: `pdk` (substring must be in the PDK name) and `unless_pdk`
    (none of its substrings may be; a string or a list), both case-insensitive; no condition
    applies always."""
    low = (pdk or "").lower()
    if (want := rule.get("pdk")) and str(want).lower() not in low:
        return False
    skip = rule.get("unless_pdk") or []
    return not any(str(k).lower() in low for k in ([skip] if isinstance(skip, str) else skip))


def cell_badges(features: dict[str, Any], pdk: str | None) -> list[str]:
    """Labels the viewer shows next to a cell render: the backend's `render_badges` feature of
    `layout.create_from_netlist`, a list of ``{"label", "pdk"?, "unless_pdk"?}`` rules."""
    return [
        str(r["label"])
        for r in features.get("render_badges") or []
        if _pdk_rule_applies(r, pdk)
    ]


def cell_render_options(
    features: dict[str, Any], pdk: str | None, design: str = ""
) -> dict[str, Any]:
    """Request options "Create with all backends" adds for a backend: its `render_options`
    feature, a list of ``{"options", "design_options"?, "pdk"?, "unless_pdk"?}`` rules
    (`design_options` only with a design name; their strings may use ``{design}``)."""
    out: dict[str, Any] = {}
    for rule in features.get("render_options") or []:
        if not _pdk_rule_applies(rule, pdk):
            continue
        out.update(rule.get("options") or {})
        if design:
            for k, v in (rule.get("design_options") or {}).items():
                out[k] = v.format(design=design) if isinstance(v, str) else v
    return out


async def start_cell_renders(
    eng: Engine, design_name: str, body: CellRendersBody | None = None
) -> Job:
    """Run `layout.create_from_netlist` on several backends, one after the other, each in its own
    run directory, without touching the design's layout. Every succeeded run is a render."""
    from aicdo.core.stages import (
        MissingInputs,
        build_request,
        compatible,
        get_stage,
        missing_inputs,
        op_features,
    )

    body = body or CellRendersBody()
    design = eng.designs.get(design_name)
    act = get_stage("cell").action("from_netlist")
    if missing := missing_inputs(design, act):
        raise MissingInputs(f"cell:from_netlist needs the design's {', '.join(missing)}")
    names = body.backends or eng.registry.names()
    plan: list[str] = []
    skipped: dict[str, str] = {}
    for name in names:
        compat = await compatible(eng, "cell", act.id, name, design)
        if compat.ok:
            plan.append(name)
        elif body.backends or "does not support" not in compat.reason:
            skipped[name] = compat.reason

    async def execute(jc: JobContext) -> dict[str, Any]:
        runs: list[dict[str, Any]] = []
        for name in plan:  # one at a time: ALIGN and friends are heavy
            if jc.cancel_event.is_set():
                raise asyncio.CancelledError
            try:
                algos = await eng.algorithms(name, "cell", design.pdk)
            except Exception as exc:  # noqa: BLE001 - a backend without a catalogue still runs
                jc.log(f"{name}: no cell catalogue ({exc})")
                algos = []
            pick = next((a for a in algos if a.default and a.available), None)
            extra = dict((pick.options_schema.get("x-request") or {}) if pick else {})
            features = await op_features(eng, name, "layout.create_from_netlist")
            extra.update(
                cell_render_options(features, design.pdk or eng.project.config.pdk, design_name)
            )
            if features.get("requires_option") == "template" and pick is None:
                jc.log(f"{name}: no usable template; skipped")
                runs.append({"backend": name, "ok": False, "error": "no usable template"})
                continue
            params: dict[str, Any] = {
                "out_dir": str(
                    eng.project.state_dir / "renders" / design_name / f"{name}-{int(time.time())}"
                ),
                "options": {**extra, **body.options.get(name, {})},
            }
            request = build_request(eng.designs, design, act, params, eng.project.config.pdk)
            tag = {
                "design": design_name, "stage": "cell", "action": act.id, "render_only": True,
                "badges": cell_badges(features, design.pdk),
            }  # fmt: skip

            async def snap(job: Job, result: dict[str, Any] | None, error: str | None) -> None:
                await finish_render(eng, job, result)

            jc.log(f"creating the cell on {name}")
            try:
                job = await eng.submit(
                    act.op or "", request, name, on_finish=snap, pdk=design.pdk, tag=tag
                )
            except Exception as exc:  # noqa: BLE001
                jc.log(f"{name}: {exc}")
                runs.append({"backend": name, "ok": False, "error": str(exc)})
                continue
            jc.event("child", {"job": job.id, "stage": "cell", "role": f"render:{name}"})
            done = await eng.jobs.wait(job.id)
            runs.append({"backend": name, "job": job.id, "ok": done.state == JobState.SUCCEEDED})
        return {"ok": True, "runs": runs, "skipped": skipped}

    request = {"design": design_name, "stage": "cell", "action": "render_all", "backends": plan}
    return eng.jobs.submit("render.cell", "flow", request, execute, use_slot=False)
