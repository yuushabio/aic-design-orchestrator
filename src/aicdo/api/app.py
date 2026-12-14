"""FastAPI application factory."""

from __future__ import annotations

import hmac
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar

from fastapi import (
    APIRouter,
    Body,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from aicdo import __version__
from aicdo.api.schemas import (
    AbstractScan,
    AbstractScanBody,
    AbstractScanCell,
    ArtifactFile,
    CancelResponse,
    ClearJobsBody,
    ConfigLayerInfo,
    ConfigStatus,
    DeleteResponse,
    DesignCreate,
    DesignPatch,
    DevicePatch,
    FlowBody,
    FromTemplateBody,
    Health,
    JobActivity,
    NetlistBody,
    NetlistState,
    NetlistTemplateDetail,
    NetlistTemplateInfo,
    OpInfo,
    PdkInfo,
    PluginInfo,
    RolesBody,
    SaveTemplateBody,
    SimCheck,
    SimPorts,
    SimReadiness,
    SimTestbenches,
    SplitSubcktBody,
    SplitSubcktResult,
    StageRunBody,
    TestbenchBody,
    UploadBatch,
    UploadedFile,
    UploadResult,
)
from aicdo.backends.base import AlgorithmInfo
from aicdo.backends.registry import UnknownBackend
from aicdo.core.algolist import StageAlgorithms, stage_algorithm_lists
from aicdo.core.cleanup import (
    CleanupReport,
    JobFilter,
    JobInUse,
    clear_jobs,
    delete_job,
    in_use_jobs,
)
from aicdo.core.design import (
    Design,
    DesignError,
    DesignExists,
    DesignNotFound,
    FileInfo,
    InvalidDesignName,
    NetlistFileExists,
    UnsafePath,
    check_pdk,
    detect_top,
    mark_downstream_stale,
    netlist_tops,
)
from aicdo.core.engine import BackendInfo, Engine, OperationFailed, UnconnectedTerminals
from aicdo.core.files import FileRoot, FsListing, UnsafeFsPath, file_roots, list_dir
from aicdo.core.jobs import Job, JobContext, JobState
from aicdo.core.layoutview import (
    DEFAULT_MAX_SHAPES,
    MarkerSet,
    ViewError,
    dump_view,
    load_markers,
    resolve_gds,
    routing_nets,
    with_nets,
)
from aicdo.core.project import Project
from aicdo.core.renders import (
    STAGE_OPS,
    CellRendersBody,
    DesignRenders,
    design_renders,
    resolve_render,
    snapshot_render,
    start_cell_renders,
)
from aicdo.core.router import RoutingDecision, RoutingError
from aicdo.core.simlayout import SimLayoutBody, SimSources, run_layout_sim, sim_sources
from aicdo.core.stages import (
    BackendCompat,
    StageDef,
    StageError,
    StageStatus,
    UnknownAction,
    UnknownStage,
    all_stages,
    stage_backends,
    stage_statuses,
)
from aicdo.core.template_designs import apply_template, split_subckt
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.cellspec import Constraints, matching_group_errors
from aicdo.ir.devicelib import DeviceLibrary, LibraryError, LibrarySummary
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import device_table, parse_spice, patch_device
from aicdo.ops.catalogue import ListTemplatesResult, TemplateInfo, UnknownOperation, get_op
from aicdo.pdks import PdkDevice, available_pdks, load_pdk, pdk_roots_of, resolve_overlay
from aicdo.pdks.names import canonical_pdk, detect_pdk
from aicdo.plugins.kinds import get_kind
from aicdo.sim import testbench as tbmod
from aicdo.sim.deck import internal_nets
from aicdo.templates import (
    TemplateError,
    TemplateExists,
    TemplateReadOnly,
    TemplatesUnsupported,
    UnknownTemplate,
    UnsupportedPdk,
    get_template,
    list_templates,
    render_template,
)

STATIC_DIR = Path(__file__).parent / "static"
CORS_ORIGINS = [
    "http://127.0.0.1:5173",
    "http://localhost:5173",
]


def _engine(request: Request) -> Engine:
    eng: Engine | None = request.app.state.engine
    if eng is None:  # lifespan did not run
        raise HTTPException(503, "engine not initialised")
    return eng


def _token_ok(expected: str | None, supplied: str | None) -> bool:
    return expected is None or (supplied is not None and hmac.compare_digest(expected, supplied))


def _bearer(header: str | None) -> str | None:
    if header and header.lower().startswith("bearer "):
        return header[7:].strip()
    return None


async def _require_auth(request: Request) -> None:
    if not _token_ok(request.app.state.token, _bearer(request.headers.get("authorization"))):
        raise HTTPException(401, "invalid or missing bearer token")


async def _auto_reload(request: Request, response: Response) -> None:
    """Re-read the config files when one changed (checked at most once a second).

    A broken file never fails the request: the last good config stays active and the message goes
    out in the `X-Aicdo-Config-Error` header (and `GET /config`).
    """
    eng: Engine | None = request.app.state.engine
    if eng is None:
        return
    request.state.config_reloaded = await eng.refresh_config()
    if eng.project.error:
        msg = eng.project.error.encode("ascii", "backslashreplace").decode()
        response.headers["X-Aicdo-Config-Error"] = msg[:500]


_T = TypeVar("_T")


def _config_status(eng: Engine, reloaded: bool) -> ConfigStatus:
    p = eng.project
    return ConfigStatus(
        layers=[
            ConfigLayerInfo(path=str(x.path), exists=x.exists, active=x.active, mtime=x.mtime)
            for x in p.layers()
        ],
        version=p.version,
        loaded_at=p.loaded_at,
        error=p.error,
        error_at=p.error_at,
        reloaded=reloaded,
        restart_required=p.restart_required(),
    )


def _job(eng: Engine, job_id: str) -> Job:
    try:
        return eng.jobs.get(job_id)
    except KeyError:
        raise HTTPException(404, f"unknown job {job_id!r}") from None


def _job_pdk(eng: Engine, job: Job) -> str | None:
    """PDK a job ran with: its request, else its design's, else None (project PDK applies)."""
    req = job.request
    if isinstance(req.get("pdk"), str) and req["pdk"]:
        return str(req["pdk"])
    stage = req.get("_stage")
    if isinstance(stage, dict) and isinstance(stage.get("pdk"), str) and stage["pdk"]:
        return str(stage["pdk"])
    name = stage.get("design") if isinstance(stage, dict) else req.get("design")
    if isinstance(name, str):
        try:
            pdk = eng.designs.get(name).pdk
        except Exception:  # deleted or invalid design: try the spec, then the project PDK
            pdk = None
        if pdk:
            return pdk
    spec = req.get("spec")  # generator.generate jobs carry the PDK in their CellSpec
    if isinstance(spec, dict) and isinstance(spec.get("pdk"), str) and spec["pdk"]:
        return str(spec["pdk"])
    return None


MAX_UPLOAD = 64 * 1024 * 1024
#: Backend id of the jobs that record an uploaded file (no backend runs them)
UPLOAD_BACKEND = "upload"


async def _sim_readiness(eng: Engine, design: Design, job: str | None) -> SimReadiness:
    """The three prerequisites of a simulation, each with what was found or why it is missing."""
    try:
        compat = await stage_backends(eng, design, "simulation", "run")
    except Exception as exc:  # a stage without backends: report, do not fail the page
        compat = []
        sim_why = str(exc)
    else:
        sim_why = "; ".join(f"{c.backend}: {c.reason}" for c in compat) or "no simulator backend"
    ready = [c.backend for c in compat if c.ok]
    simulator = SimCheck(
        ok=bool(ready), label="Simulator", detail=", ".join(ready) if ready else sim_why
    )
    cfg = eng.project.config
    pdk = design.pdk or cfg.pdk
    corners: list[str] = []
    default_corner: str | None = None
    if not pdk:
        models = SimCheck(ok=False, label="Device models", detail="the design has no PDK")
    else:
        try:
            desc = load_pdk(canonical_pdk(pdk) or pdk, cfg.pdk_root, cfg.pdk_roots)
        except (FileNotFoundError, ValueError) as exc:
            models = SimCheck(ok=False, label="Device models", detail=str(exc))
        else:
            found: list[str] = []
            missing: list[str] = []
            for sim_name, setup in desc.sim.items():
                root = None
                root_note = ""
                if setup.overlay:
                    found_root = resolve_overlay(cfg.backend_settings(sim_name), desc, sim_name)
                    if found_root.error or found_root.root is None:
                        missing.append(
                            f"{sim_name}: "
                            + (found_root.error or "no converted model root configured")
                        )
                        continue
                    root = found_root.root
                    root_note = f"{sim_name}, models from {found_root.source}"
                try:
                    libs = desc.sim_libs(sim_name, root=root)
                except ValueError as exc:
                    missing.append(f"{sim_name}: {exc}")
                    continue
                gone = [p for p, _ in libs if not p.is_file()]
                if gone or not libs:
                    missing.append(f"{sim_name}: {gone[0] if gone else 'no model library'}")
                else:
                    found.append(root_note if root else sim_name)
                    if not corners:
                        corners, default_corner = setup.corners(), setup.default_corner
            if found:
                models = SimCheck(
                    ok=True, label="Device models", detail=f"{desc.name} ({', '.join(found)})"
                )
            else:
                why = "; ".join(missing) or f"{desc.name} has no simulation setup"
                models = SimCheck(ok=False, label="Device models", detail=why)
    sources = await sim_sources(eng, design, job)
    usable = [c.label for c in sources.choices if c.ok]
    extraction = SimCheck(
        ok=bool(usable),
        label="Extraction",
        detail=", ".join(usable)
        if usable
        else (sources.choices[0].reason if sources.choices else ""),
    )
    return SimReadiness(
        simulator=simulator,
        models=models,
        extraction=extraction,
        pdk=pdk,
        corners=corners,
        default_corner=default_corner,
    )


def _design(eng: Engine, name: str) -> Design:
    try:
        return eng.designs.get(name)
    except DesignNotFound:
        raise HTTPException(404, f"unknown design {name!r}") from None


def _netlist_state(eng: Engine, design: Design) -> NetlistState:
    text = eng.designs.read_netlist(design) or ""
    diags: list[Any] = []
    nl = parse_spice(text, diags)
    return NetlistState(
        text=text,
        name=(design.netlist_name or design.netlist) if design.netlist else None,
        diagnostics=diags,
        devices=device_table(nl),
        detected_pdk=detect_pdk(text),
        subckts=netlist_tops(text),
    )


async def _record_gds_import(eng: Engine, design: str, stored: str, ref: LayoutRef) -> str:
    """Record an uploaded GDS as a finished ``layout.import_gds`` job of the cell stage.

    The upload needs no backend, but the cell stage lists its layouts as the renders of its
    jobs: without a job the imported GDS is not one of them, and the canvas keeps showing an
    earlier cell. The job's run directory keeps a snapshot of the file.
    """
    result = {
        "ok": True,
        "messages": [f"imported {stored}" + (f" (cell {ref.cell})" if ref.cell else "")],
        "artifacts": [{"kind": "gds", "path": ref.path, "metadata": {"cell": ref.cell}}],
        "layout": ref.model_dump(mode="json", exclude_none=True),
        "top_cell": ref.cell,
    }

    async def execute(jc: JobContext) -> dict[str, Any]:
        jc.log(f"upload: {stored}")
        snapshot_render(jc.job, result)
        return result

    request = {
        "gds_path": ref.path,
        "top_cell": ref.cell,
        "_stage": {"design": design, "stage": "cell", "action": "import_gds"},
    }
    job = eng.jobs.submit("layout.import_gds", UPLOAD_BACKEND, request, execute)
    return (await eng.jobs.wait(job.id)).id


def _store_netlist(design: Design, eng: Engine, text: str, name: str | None = None) -> None:
    eng.designs.set_netlist(design, text, name)


def _op(name: str) -> Any:
    try:
        return get_op(name)
    except UnknownOperation as exc:
        raise HTTPException(404, str(exc.args[0])) from None


def create_app(
    engine_or_cfg: Engine | Project | str | Path | None = None,
    *,
    token: str | None = None,
) -> FastAPI:
    """Build the API. Accepts an Engine, a Project, or a project directory.

    A bearer token is required when `token`, `AICDO_API_TOKEN` or config `[server] token` is set.
    """
    given: Engine | None = engine_or_cfg if isinstance(engine_or_cfg, Engine) else None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        eng = given
        if eng is None:
            if isinstance(engine_or_cfg, Project):
                eng = Engine(engine_or_cfg)
            else:
                given_dir = None if isinstance(engine_or_cfg, Engine) else engine_or_cfg
                eng = Engine.from_dir(Path.cwd() if given_dir is None else given_dir)
        app.state.engine = eng
        if app.state.token is None:
            cfg_tok = eng.project.config.server.get("token")
            app.state.token = os.environ.get("AICDO_API_TOKEN") or (
                str(cfg_tok) if cfg_tok else None
            )
        try:
            yield
        finally:
            await eng.aclose()
            app.state.engine = None

    app = FastAPI(
        title="Analog IC Design Orchestrator",
        description=(
            "Analog IC Design Orchestrator (AICDO): one API over many EDA backends "
            "(KLayout, Magic, xschem, Virtuoso, ALIGN, MAGICAL, BAG, AICL)."
        ),
        version=__version__,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.engine = given
    app.state.token = token or os.environ.get("AICDO_API_TOKEN") or None
    if given is not None and app.state.token is None:
        cfg_tok = given.project.config.server.get("token")
        app.state.token = str(cfg_tok) if cfg_tok else None

    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Aicdo-Job"],
    )

    @app.exception_handler(RoutingError)
    async def _routing(_: Request, exc: RoutingError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    def _status(code: int) -> Any:
        async def handler(_: Request, exc: Exception) -> JSONResponse:
            detail = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
            return JSONResponse({"detail": str(detail)}, status_code=code)

        return handler

    app.add_exception_handler(DesignNotFound, _status(404))
    app.add_exception_handler(UnknownStage, _status(404))
    app.add_exception_handler(UnknownAction, _status(404))
    app.add_exception_handler(DesignExists, _status(409))
    app.add_exception_handler(NetlistFileExists, _status(409))
    app.add_exception_handler(StageError, _status(409))
    app.add_exception_handler(JobInUse, _status(409))
    app.add_exception_handler(UnconnectedTerminals, _status(409))
    app.add_exception_handler(InvalidDesignName, _status(422))
    app.add_exception_handler(UnknownTemplate, _status(404))
    app.add_exception_handler(TemplateExists, _status(409))
    app.add_exception_handler(TemplateReadOnly, _status(403))
    app.add_exception_handler(TemplatesUnsupported, _status(422))
    app.add_exception_handler(UnsupportedPdk, _status(422))
    app.add_exception_handler(TemplateError, _status(422))
    app.add_exception_handler(UnsafePath, _status(400))

    @app.exception_handler(ViewError)
    async def _view_error(_: Request, exc: ViewError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.exception_handler(ValidationError)
    async def _validation(_: Request, exc: ValidationError) -> JSONResponse:
        return JSONResponse(
            {"detail": exc.errors(include_url=False, include_context=False, include_input=False)},
            status_code=422,
        )

    api = APIRouter(prefix="/api/v1", dependencies=[Depends(_require_auth), Depends(_auto_reload)])
    public = APIRouter(prefix="/api/v1")

    @public.get("/health", response_model=Health)
    async def health(request: Request) -> Health:
        eng = _engine(request)
        return Health(
            version=__version__, project=str(eng.project.root), pdk=eng.project.config.pdk
        )

    @api.get("/config", response_model=ConfigStatus)
    async def config_status(request: Request) -> ConfigStatus:
        """The config files in use and whether the last (automatic) reload failed."""
        eng = _engine(request)
        return _config_status(eng, bool(getattr(request.state, "config_reloaded", False)))

    @api.post("/config/reload", response_model=ConfigStatus)
    async def config_reload(request: Request) -> ConfigStatus:
        """Read the config files again now; an invalid file keeps the last good config (`error`)."""
        eng = _engine(request)
        automatic = bool(getattr(request.state, "config_reloaded", False))
        changed = await eng.refresh_config(force=True)
        return _config_status(eng, automatic or changed)

    @api.get("/pdks", response_model=list[PdkInfo])
    async def pdks(request: Request) -> list[PdkInfo]:
        """The shipped PDK descriptors with their resolved roots (what a design can pick)."""
        cfg = _engine(request).project.config
        roots = pdk_roots_of(cfg.pdk_root, cfg.pdk_roots)
        out: list[PdkInfo] = []
        for name in available_pdks():
            desc = load_pdk(name, cfg.pdk_root, cfg.pdk_roots)
            root = roots.get(name)
            out.append(
                PdkInfo(
                    name=name,
                    description=desc.description,
                    root=root,
                    installed=bool(root) and desc.root_matches(root or ""),
                    default=name == cfg.pdk,
                    drc_variants=desc.drc_deck_variants(),
                )
            )
        return out

    @api.get("/pdks/{name}/devices", response_model=list[PdkDevice])
    async def pdk_devices(request: Request, name: str) -> list[PdkDevice]:
        """The primitives the schematic editor can add for a PDK (from its descriptor)."""
        cfg = _engine(request).project.config
        try:
            desc = load_pdk(canonical_pdk(name) or name, cfg.pdk_root, cfg.pdk_roots)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from None
        return desc.devices

    @api.get("/backends", response_model=list[BackendInfo])
    async def backends(request: Request, probe: bool = False) -> list[BackendInfo]:
        return await _engine(request).list_backends(probe=probe)

    @api.get("/backends/{name}/algorithms", response_model=list[AlgorithmInfo])
    async def backend_algorithms(
        request: Request,
        name: str,
        kind: Literal["placer", "router", "cell"] = "placer",
        pdk: str | None = None,
    ) -> list[AlgorithmInfo]:
        """Placers or routers the backend offers, with option schemas (empty if none)."""
        try:
            return await _engine(request).algorithms(name, kind, pdk or None)
        except UnknownBackend:
            raise HTTPException(404, f"unknown backend {name!r}") from None

    @api.get("/backends/{name}/templates", response_model=ListTemplatesResult)
    async def backend_templates(
        request: Request, name: str, pdk: str | None = None
    ) -> ListTemplatesResult:
        """Generator templates of the backend for a PDK (BAG specs, ...), without starting a job."""
        try:
            return await _engine(request).templates(name, pdk or None)
        except UnknownBackend:
            raise HTTPException(404, f"unknown backend {name!r}") from None

    @api.post("/backends/{name}/templates", response_model=TemplateInfo, status_code=201)
    async def backend_template_copy(
        request: Request, name: str, body: SaveTemplateBody
    ) -> TemplateInfo:
        """Save a copy of a listed template (bundled or user) under a new name, `params` as its
        defaults (omitted: unchanged). 409 when the name is taken, 422 for a bad name."""
        if not body.name:
            raise HTTPException(422, "`name` is required: the name of the new template")
        return await _template_call(
            request, name,
            lambda e: e.save_template(name, body.template, body.name, body.params, body.pdk),
        )  # fmt: skip

    @api.put("/backends/{name}/templates", response_model=TemplateInfo)
    async def backend_template_save(
        request: Request, name: str, body: SaveTemplateBody
    ) -> TemplateInfo:
        """Overwrite a user template with `params`; a bundled one is 403 (copy it instead)."""
        if body.name:
            raise HTTPException(422, "`name` is for POST (a copy); PUT overwrites `template`")
        return await _template_call(
            request, name,
            lambda e: e.save_template(name, body.template, None, body.params, body.pdk),
        )  # fmt: skip

    @api.delete("/backends/{name}/templates", status_code=204)
    async def backend_template_delete(
        request: Request, name: str, template: str, pdk: str | None = None
    ) -> Response:
        """Delete a user template (`template` is its listed name); a bundled one is 403."""
        await _template_call(
            request, name, lambda e: e.delete_template(name, template, pdk or None)
        )
        return Response(status_code=204)

    async def _template_call(
        request: Request, name: str, call: Callable[[Engine], Awaitable[_T]]
    ) -> _T:
        try:
            return await call(_engine(request))
        except UnknownBackend:
            raise HTTPException(404, f"unknown backend {name!r}") from None

    # ---- netlist templates ---------------------------------------------------------
    def _template_info(t: Any, pdk: str | None) -> dict[str, Any]:
        info: dict[str, Any] = t.model_dump()
        info["supported"] = None if not pdk else canonical_pdk(pdk) in t.pdks
        return info

    @api.get("/netlist-templates", response_model=list[NetlistTemplateInfo])
    async def netlist_templates(pdk: str | None = None) -> list[NetlistTemplateInfo]:
        """The backend-independent netlist templates (with `pdk`, each says if it supports it)."""
        return [NetlistTemplateInfo(**_template_info(t, pdk)) for t in list_templates()]

    @api.get("/netlist-templates/{template_id}", response_model=NetlistTemplateDetail)
    async def netlist_template(template_id: str, pdk: str | None = None) -> NetlistTemplateDetail:
        """One template with its netlist text rendered for `pdk` (no text for an unsupported PDK,
        with the reason in `message`)."""
        t = get_template(template_id)
        detail = NetlistTemplateDetail(**_template_info(t, pdk))
        if pdk:
            try:
                r = render_template(template_id, pdk)
            except UnsupportedPdk as exc:
                detail.message = str(exc)
            else:
                detail.pdk, detail.text = r.pdk, r.text
                detail.subckts, detail.vdd = r.subckts, r.vdd
        return detail

    def _roots(eng: Engine, design: str | None) -> list[FileRoot]:
        cfg = eng.project.config
        ddir = None
        if design:
            _design(eng, design)
            ddir = eng.designs.dir(design)
        return file_roots(
            eng.project.root,
            pdk_roots_of(cfg.pdk_root, cfg.pdk_roots),
            cfg.file_roots(),
            design,
            ddir,
            eng.backend_file_roots(),
            cfg.files_any_dir(),
        )

    @api.get("/files/roots", response_model=list[FileRoot])
    async def files_roots(request: Request, design: str | None = None) -> list[FileRoot]:
        """Directories the file browser may list: project, design, backend directories (a BAG
        workspace), PDK roots, `[files] roots`, and Home and `/` (unless `[files] any_dir` is
        false)."""
        return _roots(_engine(request), design)

    @api.get("/files", response_model=FsListing)
    async def files_list(
        request: Request, root: str, path: str = "", design: str | None = None
    ) -> FsListing:
        """Entries of `path` under `root` (a root id), directories first; never outside the root."""
        eng = _engine(request)
        match = next((r for r in _roots(eng, design) if r.id == root), None)
        if match is None:
            raise HTTPException(404, f"unknown root {root!r}")
        try:
            return list_dir(root, Path(match.path), path)
        except UnsafeFsPath as exc:
            raise HTTPException(400, str(exc)) from None
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from None
        except PermissionError:
            raise HTTPException(403, f"cannot read {path!r}") from None

    @api.get("/plugins", response_model=list[PluginInfo])
    async def plugins(request: Request, kind: str | None = None) -> list[PluginInfo]:
        """Placers, routers, constraint finders (and custom kinds), broken ones with `error`."""
        if kind is not None:
            try:
                get_kind(kind)
            except KeyError as exc:
                raise HTTPException(404, str(exc.args[0])) from None
        return _engine(request).plugins.list_plugins(kind)

    @api.post("/plugins/reload", response_model=list[PluginInfo])
    async def plugins_reload(request: Request) -> list[PluginInfo]:
        return _engine(request).plugins.reload()

    @api.get("/ops", response_model=list[OpInfo])
    async def ops(request: Request, domain: str | None = None) -> list[OpInfo]:
        return [OpInfo.from_spec(s) for s in _engine(request).list_ops(domain)]

    @api.get("/ops/{op}", response_model=OpInfo)
    async def op_info(op: str) -> OpInfo:
        return OpInfo.from_spec(_op(op))

    @api.post("/explain/{op}", response_model=RoutingDecision)
    async def explain(request: Request, op: str, backend: str | None = None) -> RoutingDecision:
        _op(op)
        return await _engine(request).explain(op, backend)

    @api.post("/ops/{op}", response_model=Job)
    async def submit(
        request: Request,
        op: str,
        body: Annotated[dict[str, Any], Body(default_factory=dict)],
        backend: str | None = None,
        wait: bool = False,
    ) -> Any:
        eng = _engine(request)
        _op(op)
        job = await eng.submit(op, body, backend)
        if not wait:
            return job
        job = await eng.jobs.wait(job.id)
        headers = {"X-Aicdo-Job": job.id}
        if job.result is None:
            err = OperationFailed(job)
            return JSONResponse(
                {"detail": str(err), "job": job.model_dump(mode="json")},
                status_code=500,
                headers=headers,
            )
        return JSONResponse(job.result, headers=headers)

    @api.get("/jobs", response_model=list[Job])
    async def jobs(request: Request, state: JobState | None = None) -> list[Job]:
        return _engine(request).jobs.list(state)

    @api.get("/jobs/activity", response_model=list[JobActivity])
    async def jobs_activity(request: Request) -> list[JobActivity]:
        """Every job as a slim row (id, op, state, design/stage/action, times; no events or result).

        The cheap thing to poll: the web UI diffs it to notice a job that started or reached a final
        state, whoever started it (another stage, the CLI, a flow), and re-read what it wrote.
        """
        out: list[JobActivity] = []
        for j in _engine(request).jobs.list():
            st = j.request.get("_stage")
            st = st if isinstance(st, dict) else {}
            out.append(
                JobActivity(
                    id=j.id,
                    op=j.op,
                    backend=str(j.backend),
                    state=j.state,
                    design=st.get("design") if isinstance(st.get("design"), str) else None,
                    stage=st.get("stage") if isinstance(st.get("stage"), str) else None,
                    action=st.get("action") if isinstance(st.get("action"), str) else None,
                    created_at=j.created_at,
                    finished_at=j.finished_at,
                )
            )
        return out

    @api.get("/jobs/in-use", response_model=dict[str, str])
    async def jobs_in_use(request: Request) -> dict[str, str]:
        """Job id -> why it cannot be deleted (a design's current layout, last stage job, ...)."""
        return in_use_jobs(_engine(request))

    @api.post("/jobs/clear", response_model=CleanupReport)
    async def jobs_clear(
        request: Request, body: Annotated[ClearJobsBody, Body(default_factory=ClearJobsBody)]
    ) -> CleanupReport:
        """Delete the finished jobs the filter selects (rows and run directories), never a job a
        design still uses nor a running one; those are reported as skipped. `dry_run` only reports
        what would go and the bytes it would free. No filter means every finished job."""
        filt = JobFilter.model_validate(body.model_dump(exclude={"dry_run"}))
        return clear_jobs(_engine(request), filt, dry_run=body.dry_run)

    @api.get("/jobs/{job_id}", response_model=Job)
    async def job(request: Request, job_id: str) -> Job:
        return _job(_engine(request), job_id)

    @api.delete("/jobs/{job_id}", response_model=DeleteResponse, response_model_exclude_none=True)
    async def delete_one_job(request: Request, job_id: str) -> DeleteResponse:
        """Delete one finished job and its run directory; 409 when it is running or in use."""
        eng = _engine(request)
        _job(eng, job_id)
        return DeleteResponse(deleted=job_id, freed=delete_job(eng, job_id))

    @api.post("/jobs/{job_id}/cancel", response_model=CancelResponse)
    async def cancel(request: Request, job_id: str) -> CancelResponse:
        eng = _engine(request)
        _job(eng, job_id)
        cancelled = eng.jobs.cancel(job_id)
        j = await eng.jobs.wait(job_id) if cancelled else _job(eng, job_id)
        return CancelResponse(cancelled=cancelled, job=j)

    @api.get("/jobs/{job_id}/artifacts", response_model=list[ArtifactFile])
    async def list_artifacts(request: Request, job_id: str) -> list[ArtifactFile]:
        run_dir = Path(_job(_engine(request), job_id).run_dir).resolve()
        return [
            ArtifactFile(name=p.relative_to(run_dir).as_posix(), size=p.stat().st_size)
            for p in sorted(run_dir.rglob("*"))
            if p.is_file() and p.resolve().is_relative_to(run_dir)
        ]

    @api.get("/jobs/{job_id}/artifacts/{name:path}/view")
    async def artifact_view(
        request: Request,
        job_id: str,
        name: str,
        cell: str | None = None,
        max_shapes: Annotated[int, Query(ge=1000, le=5_000_000)] = DEFAULT_MAX_SHAPES,
        pdk: str | None = None,
    ) -> Response:
        """Viewer JSON (layers, polygons, labels) of a GDS/OASIS artifact of a job.

        Layer names come from the PDK's .lyp: the `pdk` query parameter, else the job's own PDK
        (request `pdk`, else the PDK of the design it ran for), else the project PDK.
        """
        eng = _engine(request)
        jb = _job(eng, job_id)
        run_dir = Path(jb.run_dir).resolve()
        target = (run_dir / name).resolve()
        if not name or not target.is_relative_to(run_dir):
            raise HTTPException(400, "invalid artifact path")
        if not target.is_file():
            raise HTTPException(404, f"no such artifact {name!r}")
        if target.suffix.lower() not in (".gds", ".gdsii", ".gds2", ".oas", ".oasis"):
            raise HTTPException(422, f"{name!r} is not a layout file")
        body = await dump_view(eng, str(target), cell, max_shapes, pdk or _job_pdk(eng, jb))
        return Response(body, media_type="application/json")

    @api.get("/jobs/{job_id}/artifacts/{name:path}")
    async def artifact(request: Request, job_id: str, name: str) -> FileResponse:
        run_dir = Path(_job(_engine(request), job_id).run_dir).resolve()
        target = (run_dir / name).resolve()
        if not name or not target.is_relative_to(run_dir):
            raise HTTPException(400, "invalid artifact path")
        if not target.is_file():
            raise HTTPException(404, f"no such artifact {name!r}")
        return FileResponse(target, filename=target.name)

    # ---- designs ----------------------------------------------------------------
    @api.get("/designs", response_model=list[Design])
    async def designs(request: Request) -> list[Design]:
        return _engine(request).designs.list_designs()

    @api.post("/designs", response_model=Design)
    async def create_design(request: Request, body: DesignCreate) -> Design:
        eng = _engine(request)
        pdk = check_pdk(body.pdk)
        if body.template and body.netlist is not None:
            raise HTTPException(422, "give a netlist or a template, not both")
        design = eng.designs.create(body.name, pdk=pdk or eng.project.config.pdk, top=body.top)
        if body.template:
            try:
                apply_template(eng.designs, design, body.template, netlist_file=body.netlist_file)
            except TemplateError:
                eng.designs.delete(design.name)  # nothing half-made is left behind
                raise
            eng.designs.save(design)
        elif body.netlist is not None:
            _store_netlist(design, eng, body.netlist, body.netlist_name)
            eng.designs.save(design)
        return design

    @api.get("/designs/{name}", response_model=Design)
    async def get_design(request: Request, name: str) -> Design:
        return _design(_engine(request), name)

    @api.patch("/designs/{name}", response_model=Design)
    async def patch_design(request: Request, name: str, body: DesignPatch) -> Design:
        """Change the design's top cell (one of the netlist's subckts) and/or PDK; the stages
        after the netlist go stale."""
        eng = _engine(request)
        _design(eng, name)
        new_pdk = check_pdk(body.pdk)

        def apply(d: Design) -> None:
            if body.top is not None:
                eng.designs.set_top(d, body.top)
                if d.top is None:  # cleared: detect it again from the netlist
                    text = eng.designs.read_netlist(d)
                    d.top = detect_top(text, None) if text else None
            if new_pdk and new_pdk != d.pdk:
                d.pdk = new_pdk
                mark_downstream_stale(d, "netlist")

        return await eng.designs.update(name, apply)

    @api.delete("/designs/{name}", response_model=DeleteResponse, response_model_exclude_none=True)
    async def delete_design(request: Request, name: str, jobs: bool = False) -> DeleteResponse:
        """Delete a design and its files; with `jobs`, also its finished jobs (they would be
        orphaned), except ones another design still uses."""
        eng = _engine(request)
        await eng.release_layout(_design(eng, name))  # best effort: free a session canvas
        eng.designs.delete(name)
        report = clear_jobs(eng, JobFilter(design=name)) if jobs else None
        return DeleteResponse(deleted=name, jobs=report)

    @api.post("/designs/{name}/release", response_model=Design)
    async def release_design(request: Request, name: str) -> Design:
        eng = _engine(request)
        design = _design(eng, name)
        ref = design.layout
        if ref is None or ref.kind != "session":
            raise HTTPException(409, "the design has no session layout to release")
        if not await eng.release_layout(design):
            raise HTTPException(502, f"could not release {ref.canvas!r} on {ref.backend}")

        def clear(d: Design) -> None:
            d.layout = None
            for st in d.stages.values():
                if st.status == "done":
                    st.status = "stale"

        return await eng.designs.update(name, clear)

    @api.put("/designs/{name}/abstracts", response_model=Design)
    async def put_abstracts(request: Request, name: str, body: list[AbstractBlock]) -> Design:
        """Declare the layouts made elsewhere that the design's cell stage uses as abstracts."""
        eng = _engine(request)
        _design(eng, name)

        def apply(d: Design) -> None:
            try:
                eng.designs.set_abstracts(d, body)
            except DesignNotFound as exc:
                raise HTTPException(404, str(exc.args[0])) from None
            except DesignError as exc:
                raise HTTPException(422, str(exc)) from None

        return await eng.designs.update(name, apply)

    @api.put("/designs/{name}/constraints", response_model=Design)
    async def put_constraints(request: Request, name: str, body: Constraints) -> Design:
        """Replace the design's layout constraints (the matching groups the Cell stage edits);
        the cell stage and later go stale."""
        eng = _engine(request)
        _design(eng, name)
        errors = matching_group_errors(body.matching_groups)
        if errors:
            raise HTTPException(422, "; ".join(errors))

        def apply(d: Design) -> None:
            d.constraints = None if body.is_empty() else body
            mark_downstream_stale(d, "netlist")

        return await eng.designs.update(name, apply)

    @api.post("/designs/{name}/abstracts/scan", response_model=AbstractScan)
    async def scan_abstracts(request: Request, name: str, body: AbstractScanBody) -> AbstractScan:
        """List the top cells of a GDS (AICL ``abstract scan``) and which have a ``.subckt``."""
        eng = _engine(request)
        _design(eng, name)
        req: dict[str, Any] = {"gds_path": body.gds_path}
        subckts: dict[str, list[str]] = {}
        if body.netlist_path:
            req["netlist_path"] = body.netlist_path
            try:
                text = Path(body.netlist_path).read_text(errors="replace")
            except OSError as exc:
                msg = f"cannot read netlist {body.netlist_path!r}: {exc}"
                raise HTTPException(422, msg) from None
            subckts = {sc.name: list(sc.ports) for sc in parse_spice(text).subckts}
        try:
            job = await eng.submit("layout.import_gds", req, body.backend or "aicl-copilot-studio")
        except (RoutingError, UnknownBackend) as exc:
            raise HTTPException(422, str(exc)) from None
        job = await eng.jobs.wait(job.id)
        res = job.result or {}
        if job.state != JobState.SUCCEEDED or res.get("ok") is False:
            msgs = res.get("messages") or [job.error or "scan failed"]
            raise HTTPException(422, "; ".join(str(m) for m in msgs))
        lower = {k.lower(): k for k in subckts}
        cells = []
        for c in res.get("cells") or []:
            key = c if c in subckts else lower.get(str(c).lower())
            cells.append(
                AbstractScanCell(
                    cell=c,
                    has_subckt=key is not None if subckts else None,
                    ports=subckts.get(key, []) if key else [],
                )
            )
        return AbstractScan(
            cells=cells,
            subckts=sorted(subckts),
            messages=[str(m) for m in res.get("messages") or []],
            job=job.id,
        )

    @api.get("/designs/{name}/netlist", response_model=NetlistState)
    async def get_netlist(request: Request, name: str) -> NetlistState:
        eng = _engine(request)
        return _netlist_state(eng, _design(eng, name))

    @api.put("/designs/{name}/netlist", response_model=NetlistState)
    async def put_netlist(request: Request, name: str, body: NetlistBody) -> NetlistState:
        eng = _engine(request)
        _design(eng, name)
        design = await eng.designs.update(
            name, lambda d: _store_netlist(d, eng, body.text, d.netlist_name)
        )
        return _netlist_state(eng, design)

    @api.post("/designs/{name}/netlist/from-template", response_model=NetlistState)
    async def netlist_from_template(
        request: Request, name: str, body: FromTemplateBody
    ) -> NetlistState:
        """Set the design's netlist from a template rendered for its PDK; later stages go stale."""
        eng = _engine(request)
        _design(eng, name)
        pdk = check_pdk(body.pdk) or eng.project.config.pdk

        def apply(d: Design) -> None:
            apply_template(eng.designs, d, body.template, pdk, body.netlist_file)

        design = await eng.designs.update(name, apply)
        return _netlist_state(eng, design)

    @api.post("/designs/{name}/subckts/split", response_model=SplitSubcktResult)
    async def split_design_subckt(
        request: Request, name: str, body: SplitSubcktBody
    ) -> SplitSubcktResult:
        """Make a subcircuit of the design's netlist a design of its own and an abstract block
        (``from_design``) of this one, to be laid out separately."""
        eng = _engine(request)
        _design(eng, name)
        made: list[Design] = []

        def apply(d: Design) -> None:
            try:
                made.append(split_subckt(eng.designs, d, body.subckt, body.name))
            except DesignExists:
                raise
            except DesignError as exc:
                raise HTTPException(422, str(exc)) from None

        design = await eng.designs.update(name, apply)
        return SplitSubcktResult(design=design, sub=made[0])

    @api.patch("/designs/{name}/netlist/devices/{dev}", response_model=NetlistState)
    async def patch_netlist_device(
        request: Request, name: str, dev: str, body: DevicePatch, scope: str | None = None
    ) -> NetlistState:
        eng = _engine(request)
        _design(eng, name)

        def apply(d: Design) -> None:
            text = eng.designs.read_netlist(d)
            if text is None:
                raise KeyError("design has no netlist")
            eng.designs.write_netlist(
                d, patch_device(text, dev, body.changes(), scope), d.netlist_name
            )

        try:
            design = await eng.designs.update(name, apply)
        except KeyError as exc:
            raise HTTPException(404, str(exc.args[0])) from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return _netlist_state(eng, design)

    @api.get("/designs/{name}/data/{key}")
    async def get_design_data(request: Request, name: str, key: str) -> Any:
        """A JSON sidecar the UI keeps per design (`schematic_layout`: hand-placed symbols).

        `null` when the design has no such file (a normal state, not an error)."""
        eng = _engine(request)
        _design(eng, name)
        try:
            return eng.designs.read_data(name, key)
        except UnsafePath as exc:
            raise HTTPException(422, str(exc)) from None

    @api.put("/designs/{name}/data/{key}")
    async def put_design_data(
        request: Request, name: str, key: str, body: Annotated[Any, Body()]
    ) -> Any:
        eng = _engine(request)
        _design(eng, name)
        try:
            eng.designs.write_data(name, key, body)
        except UnsafePath as exc:
            raise HTTPException(422, str(exc)) from None
        return body

    @api.delete(
        "/designs/{name}/data/{key}",
        response_model=DeleteResponse,
        response_model_exclude_none=True,
    )
    async def delete_design_data(request: Request, name: str, key: str) -> DeleteResponse:
        eng = _engine(request)
        _design(eng, name)
        try:
            eng.designs.delete_data(name, key)
        except UnsafePath as exc:
            raise HTTPException(422, str(exc)) from None
        return DeleteResponse(deleted=key)

    @api.get("/designs/{name}/files", response_model=list[FileInfo])
    async def design_files(request: Request, name: str) -> list[FileInfo]:
        eng = _engine(request)
        _design(eng, name)
        return eng.designs.list_files(name)

    @api.post("/designs/{name}/files", response_model=UploadResult | UploadBatch)
    async def upload_file(
        request: Request,
        name: str,
        file: Annotated[UploadFile | None, File()] = None,
        files: Annotated[list[UploadFile], File()] = [],  # noqa: B006
        role: Annotated[str, Form()] = "other",
        cell: Annotated[str | None, Form()] = None,
    ) -> UploadResult | UploadBatch:
        """`file` + `role`: a netlist or GDS that becomes design data. `files` (several): a batch
        stored together under uploads/<batch>/, returned with absolute paths for path fields."""
        eng = _engine(request)
        _design(eng, name)
        if files:
            items: list[tuple[str, bytes]] = []
            total = 0
            for f in files:
                blob = await f.read(MAX_UPLOAD + 1)
                total += len(blob)
                if len(blob) > MAX_UPLOAD or total > MAX_UPLOAD:
                    raise HTTPException(
                        413, f"upload too large (max {MAX_UPLOAD // (1024 * 1024)} MB)"
                    )
                items.append((f.filename or "upload", blob))
            try:
                batch, saved = eng.designs.save_upload_batch(name, items)
            except UnsafePath as exc:
                raise HTTPException(422, str(exc)) from None
            return UploadBatch(
                batch=batch,
                dir=str(eng.designs.uploads_dir(name) / batch),
                files=[UploadedFile(name=n, path=str(p), size=sz) for n, p, sz in saved],
            )
        if file is None:
            raise HTTPException(422, "give `file` (with a role) or `files`")
        if role not in ("netlist", "gds", "other"):
            raise HTTPException(422, "role must be netlist, gds or other")
        data = await file.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "file too large")
        stored = eng.designs.save_file(name, file.filename or "upload", data)
        nl_state: NetlistState | None = None
        import_job: str | None = None
        gds_ref: LayoutRef | None = None
        if role == "gds":
            gds_ref = LayoutRef(
                kind="gds",
                path=str(eng.designs.resolve_file(name, stored)),
                cell=cell or _design(eng, name).top,
            )
            import_job = await _record_gds_import(eng, name, stored, gds_ref)

        def apply(d: Design) -> None:
            if role == "netlist":
                try:
                    text = data.decode()
                except UnicodeDecodeError:
                    raise HTTPException(422, "netlist must be UTF-8 text") from None
                _store_netlist(d, eng, text, file.filename or None)
            elif gds_ref is not None:
                d.layout = gds_ref
                st = d.stage("cell")
                st.status, st.action, st.summary = "done", "import_gds", f"uploaded {stored}"
                st.last_job = import_job
                mark_downstream_stale(d, "cell")

        design = await eng.designs.update(name, apply)
        if role == "netlist":
            nl_state = _netlist_state(eng, design)
        return UploadResult(name=stored, role=role, size=len(data), design=design, netlist=nl_state)

    @api.get("/designs/{name}/files/{rel:path}")
    async def design_file(request: Request, name: str, rel: str) -> FileResponse:
        eng = _engine(request)
        _design(eng, name)
        target = eng.designs.resolve_file(name, rel)
        if not target.is_file():
            raise HTTPException(404, f"no such file {rel!r}")
        return FileResponse(target, filename=target.name)

    @api.get("/designs/{name}/layout/view")
    async def layout_view(
        request: Request,
        name: str,
        cell: str | None = None,
        max_shapes: Annotated[int, Query(ge=1000, le=5_000_000)] = DEFAULT_MAX_SHAPES,
    ) -> Response:
        """Viewer JSON of the design's layout: layers, flattened polygons, labels, cell tree."""
        eng = _engine(request)
        design = _design(eng, name)
        gds, ref_cell = await resolve_gds(eng, design)
        body = await dump_view(eng, gds, cell or ref_cell, max_shapes, design.pdk)
        return Response(with_nets(body, routing_nets(design.layout)), media_type="application/json")

    @api.get("/designs/{name}/device-library", response_model=LibrarySummary | None)
    async def device_library(request: Request, name: str) -> LibrarySummary | None:
        """The design layout's device library (producer, device cells), or null."""
        design = _design(_engine(request), name)
        ref = design.layout
        if ref is None or not ref.device_lib or not Path(ref.device_lib).is_file():
            return None
        try:
            return DeviceLibrary.load(ref.device_lib).summary()
        except LibraryError:
            return None

    @api.get("/designs/{name}/renders", response_model=DesignRenders)
    async def renders(
        request: Request, name: str, stage: Annotated[str, Query()] = "routing"
    ) -> DesignRenders:
        """Succeeded cell/placing/routing jobs of the design per backend, newest first."""
        eng = _engine(request)
        design = _design(eng, name)
        if stage not in STAGE_OPS:
            raise HTTPException(422, f"stage must be one of {', '.join(STAGE_OPS)}")
        return design_renders(eng, design, stage)

    @api.post("/designs/{name}/renders/cell", response_model=Job)
    async def create_cell_renders(
        request: Request,
        name: str,
        body: Annotated[CellRendersBody, Body(default_factory=CellRendersBody)],
    ) -> Job:
        """Create the cell on several backends (one after the other, each in its own run
        directory) without replacing the design's layout; each result is a render."""
        return await start_cell_renders(_engine(request), name, body)

    @api.get("/designs/{name}/renders/{job}/view")
    async def render_view(
        request: Request,
        name: str,
        job: str,
        cell: str | None = None,
        max_shapes: Annotated[int, Query(ge=1000, le=5_000_000)] = DEFAULT_MAX_SHAPES,
        preview: bool = False,
    ) -> Response:
        """Viewer JSON of one render (a job's own layout copy, with its routed nets). `preview`
        shows the job's own preview layout (what the design showed after it) instead of the
        gallery, when it has one."""
        eng = _engine(request)
        design = _design(eng, name)
        gds, ref_cell, nets = resolve_render(eng, design, job, preview)
        pdk = design.pdk or _job_pdk(eng, _job(eng, job))
        body = await dump_view(eng, gds, cell or ref_cell, max_shapes, pdk)
        return Response(with_nets(body, nets), media_type="application/json")

    @api.get("/designs/{name}/layout/markers", response_model=MarkerSet)
    async def layout_markers(request: Request, name: str, job: str) -> MarkerSet:
        """DRC markers per category, parsed from the `.lyrdb` report in the job's run directory."""
        eng = _engine(request)
        _design(eng, name)
        return load_markers(job, _job(eng, job).run_dir)

    # ---- simulation: testbenches and layout sources ---------------------------------
    @api.get("/sim/testbenches", response_model=SimTestbenches)
    async def sim_testbenches() -> SimTestbenches:
        """The testbench kinds (port slots, parameters with defaults, metrics) and the roles."""
        return SimTestbenches(kinds=tbmod.kinds(), roles=list(tbmod.ROLES))

    @api.post("/sim/testbench", response_model=tbmod.TestbenchResult)
    async def sim_testbench(body: TestbenchBody) -> tbmod.TestbenchResult:
        """The `sim.run` request pieces (analyses, sources, elements, measures, save) of a
        testbench kind for the given port roles and parameters. A missing role is a 422 whose
        message says which one to assign."""
        try:
            return tbmod.generate(
                body.kind, body.roles, body.params, body.bias, body.extra, body.nets
            )
        except tbmod.TestbenchError as exc:
            raise HTTPException(422, str(exc)) from None

    @api.post("/sim/roles", response_model=dict[str, str])
    async def sim_roles(body: RolesBody) -> dict[str, str]:
        """A role per port, guessed from the port names."""
        return tbmod.guess_roles(body.ports)

    @api.get("/designs/{name}/sim/ports", response_model=SimPorts)
    async def sim_ports(
        request: Request, name: str, path: str | None = None, top: str | None = None
    ) -> SimPorts:
        """The subcircuits and the ports of the top subcircuit of the design's netlist, or of the
        SPICE file `path`. `top` picks the subcircuit (default: the design's top)."""
        eng = _engine(request)
        design = _design(eng, name)
        if path:
            file = Path(path)
            file = file if file.is_absolute() else eng.project.root / file
            try:
                text = file.read_text(errors="replace")
            except OSError as exc:
                raise HTTPException(422, f"cannot read {path!r}: {exc}") from None
        else:
            text = eng.designs.read_netlist(design) or ""
        subckts = parse_spice(text).subckts
        names = [s.name for s in subckts]
        want = top or (design.top if not path else None)
        chosen = next((s for s in subckts if want and s.name.lower() == want.lower()), None)
        if chosen is None and len(subckts) == 1:
            chosen = subckts[0]
        return SimPorts(
            subckts=names,
            top=chosen.name if chosen else None,
            ports=list(chosen.ports) if chosen else [],
            nets=internal_nets(text, chosen.name) if chosen else [],
        )

    @api.get("/designs/{name}/sim/sources", response_model=SimSources)
    async def sim_layout_sources(request: Request, name: str, job: str | None = None) -> SimSources:
        """What simulating a layout of the design needs: the extraction choices (devices only,
        with parasitics) for the layout of render `job` (default: the current one), each with the
        backends that can do it or the reason it is not possible."""
        eng = _engine(request)
        return await sim_sources(eng, _design(eng, name), job)

    @api.get("/designs/{name}/sim/readiness", response_model=SimReadiness)
    async def sim_readiness(request: Request, name: str, job: str | None = None) -> SimReadiness:
        """Can the design be simulated here: a simulator backend that is ready, the PDK's device
        models on disk (with the corners they offer), and a backend that extracts a layout."""
        eng = _engine(request)
        design = _design(eng, name)
        return await _sim_readiness(eng, design, job)

    @api.post("/designs/{name}/sim/layout", response_model=Job)
    async def sim_layout(request: Request, name: str, body: SimLayoutBody) -> Job:
        """Simulate a layout: extract a netlist from it (a job), then run the testbench of
        `params` on that netlist (a job). Returns the parent job."""
        return await run_layout_sim(_engine(request), name, body)

    # ---- stages and flows -----------------------------------------------------------
    @api.get("/stages", response_model=list[StageDef])
    async def stages() -> list[StageDef]:
        return all_stages()

    @api.get("/designs/{name}/stages", response_model=list[StageStatus])
    async def design_stages(request: Request, name: str) -> list[StageStatus]:
        eng = _engine(request)
        return await stage_statuses(eng, _design(eng, name))

    @api.get("/designs/{name}/stages/{stage}/backends", response_model=list[BackendCompat])
    async def stage_action_backends(
        request: Request,
        name: str,
        stage: str,
        action: str | None = None,
        placement_from: str | None = None,
        pdk: str | None = None,
        foreign_cell: str | None = None,
    ) -> list[BackendCompat]:
        """Which backends can run the stage action; with `placement_from` (Routing), which can
        route that placement (a job id or `current`) and what they do with it. `pdk` is the process
        picked for the job (default: the netlist's for cell creation, else the design's).
        `foreign_cell` (rebuild | error) is the policy for backends that cannot use the cell."""
        eng = _engine(request)
        return await stage_backends(
            eng, _design(eng, name), stage, action, placement_from, pdk, foreign_cell
        )

    @api.get("/designs/{name}/stages/{stage}/algorithms", response_model=StageAlgorithms)
    async def stage_action_algorithms(
        request: Request,
        name: str,
        stage: str,
        action: str | None = None,
        placement_from: str | None = None,
        pdk: str | None = None,
        foreign_cell: str | None = None,
    ) -> StageAlgorithms:
        """The placers / routers the stage offers (Placing, Routing) by provider: `providers`
        (the Backend select: aicdo, MAGICAL, ANALACE Kernel, user plugins...) and `entries`
        (the routers: plugins, which run on the backend that hosts them, and backends' own
        engines), each with availability and whether it can take this design's placement
        (`placement_from`: `current` or a job id)."""
        eng = _engine(request)
        return await stage_algorithm_lists(
            eng, _design(eng, name), stage, action, placement_from, pdk, foreign_cell
        )

    @api.get("/stages/{stage}/algorithms", response_model=StageAlgorithms)
    async def stage_algorithm_list(
        request: Request, stage: str, action: str | None = None, pdk: str | None = None
    ) -> StageAlgorithms:
        """Same list without a design: availability only, compatibility is not judged."""
        return await stage_algorithm_lists(_engine(request), None, stage, action, None, pdk)

    @api.post("/designs/{name}/stages/{stage}/run", response_model=Job)
    async def run_stage(
        request: Request,
        name: str,
        stage: str,
        body: Annotated[StageRunBody, Body(default_factory=StageRunBody)],
    ) -> Job:
        eng = _engine(request)
        return await eng.flow.run_stage(name, stage, body.action, body.backend, body.params)

    @api.post("/designs/{name}/preview", response_model=Job)
    async def preview(request: Request, name: str, wait: bool = False) -> Job:
        """Render the design's layout (exporting a session canvas first) to a PNG."""
        eng = _engine(request)
        job = await eng.flow.preview(name)
        return await eng.jobs.wait(job.id) if wait else job

    @api.post("/designs/{name}/flow", response_model=Job)
    async def run_flow(
        request: Request,
        name: str,
        body: Annotated[FlowBody, Body(default_factory=FlowBody)],
    ) -> Job:
        eng = _engine(request)
        return await eng.flow.run_flow(name, body.stages, body.backends, body.params)

    app.include_router(public)
    app.include_router(api)

    @app.websocket("/api/v1/jobs/{job_id}/events")
    async def events(
        ws: WebSocket,
        job_id: str,
        from_seq: int = Query(0, ge=0),
        token: str | None = None,
    ) -> None:
        supplied = token or _bearer(ws.headers.get("authorization"))
        if not _token_ok(ws.app.state.token, supplied):
            await ws.close(code=4401)
            return
        eng: Engine | None = ws.app.state.engine
        if eng is None:
            await ws.close(code=1011)
            return
        try:
            eng.jobs.get(job_id)
        except KeyError:
            await ws.close(code=4404)
            return
        await ws.accept()
        try:
            async for ev in eng.jobs.subscribe(job_id, from_seq):
                await ws.send_text(ev.model_dump_json())
            await ws.close(code=1000)
        except (WebSocketDisconnect, RuntimeError):
            return

    if (STATIC_DIR / "index.html").is_file():
        app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="ui")
    else:

        @app.get("/", include_in_schema=False)
        async def root() -> dict[str, str]:
            return {
                "name": "Analog IC Design Orchestrator",
                "docs": "/api/docs",
                "openapi": "/api/openapi.json",
            }

    return app


def app_factory() -> FastAPI:
    """uvicorn factory (for --reload): project dir from AICDO_PROJECT, else cwd."""
    return create_app(os.environ.get("AICDO_PROJECT") or Path.cwd())
