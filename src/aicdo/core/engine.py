"""Engine: the facade the CLI and API use. Ties config, registry, router and jobs together."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from aicdo.backends.base import (
    AlgorithmInfo,
    Backend,
    BackendContext,
    CapabilityInfo,
    ProbeResult,
)
from aicdo.backends.registry import BackendRegistry, default_registry
from aicdo.core import joblog
from aicdo.core.design import Design, DesignStore
from aicdo.core.flow import FlowRunner
from aicdo.core.jobs import Job, JobContext, JobManager
from aicdo.core.project import Project
from aicdo.core.router import Router, RoutingDecision
from aicdo.core.runner import tool_log
from aicdo.core.worker.proxy import WorkerProxy
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import parse_spice, unconnected_report
from aicdo.ops.base import OpRequest, OpResult, OpSpec
from aicdo.ops.catalogue import (
    ListTemplatesRequest,
    ListTemplatesResult,
    SimRequest,
    TemplateInfo,
    get_op,
    list_ops,
)
from aicdo.pdks.model import pdk_roots_of
from aicdo.plugins.registry import PluginRegistry, set_plugin_registry
from aicdo.sim.deck import expose_nets
from aicdo.templates.user import TemplatesUnsupported, user_template_dir


class UnconnectedTerminals(ValueError):
    """A layout op was asked to work from a netlist that still has unconnected terminals."""

    def __init__(self, op: str, terminals: list[str]) -> None:
        self.op, self.terminals = op, terminals
        super().__init__(
            f"{op}: the netlist has unconnected terminals ({', '.join(terminals)}); "
            "connect them in the schematic editor first"
        )


#: Ops whose layout would be meaningless from a netlist with unconnected terminals, with the request
#: fields that carry the netlist (inline text first, then a path).
_NEEDS_CONNECTED = {
    "layout.create_from_netlist": ("netlist_text", "netlist_path"),
    "verify.lvs": ("netlist_path",),
}


def _expose_request(req: OpRequest, run_dir: Path, root: Path) -> OpRequest:
    """A `sim.run` request that names internal nets (`expose`) runs on a copy of the netlist in
    the run directory whose top subcircuit has them as ports; the other backends need not know."""
    nets = list(getattr(req, "expose", None) or [])
    if not nets or not isinstance(req, SimRequest) or not req.top:
        return req
    src = Path(req.netlist_path)
    src = src if src.is_absolute() else root / src
    out = run_dir / f"exposed_{src.name}"
    out.write_text(expose_nets(src.read_text(errors="replace"), req.top, nets))
    return req.model_copy(update={"netlist_path": str(out), "expose": []})


def refuse_unconnected(op: str, req: OpRequest) -> None:
    """Raise `UnconnectedTerminals` when the op's netlist has `__nc_` placeholder terminals."""
    fields = _NEEDS_CONNECTED.get(op)
    if not fields:
        return
    for name in fields:
        val = getattr(req, name, None)
        if not val:
            continue
        try:
            text = val if name.endswith("text") else Path(val).read_text(errors="replace")
        except OSError:
            return
        found = unconnected_report(parse_spice(text))
        if found:
            raise UnconnectedTerminals(op, found)
        return


class BackendInfo(BaseModel):
    name: str
    title: str = ""
    domains: list[str]
    ops: list[str]
    capabilities: dict[str, CapabilityInfo] = {}
    worker: bool
    probe: ProbeResult | None = None
    error: str | None = None


#: Called when a job's op finished: (job, result dict or None, error text or None).
#: Runs before the job turns terminal, so waiters see the effects.
FinishHook = Callable[[Job, dict[str, Any] | None, str | None], Awaitable[None]]


class OperationFailed(RuntimeError):
    def __init__(self, job: Job) -> None:
        self.job = job
        super().__init__(f"job {job.id} ({job.op}) {job.state.value}: {job.error or ''}")


class Engine:
    def __init__(self, project: Project, registry: BackendRegistry | None = None) -> None:
        self.project = project
        self.registry = registry if registry is not None else default_registry
        self.jobs = JobManager(project.root)
        self.designs = DesignStore(project.state_dir / "designs")
        self.flow = FlowRunner(self)
        self.plugins = PluginRegistry(project.root, project.config)
        set_plugin_registry(project.root, self.plugins)
        self._proxies: dict[str, WorkerProxy] = {}
        self._probes: dict[str, ProbeResult] = {}
        self._plugins_cfg: dict[str, Any] = dict(project.config.plugins)
        self.router = Router(
            names=self.registry.names,
            get=self.get_backend,
            probe=self.probe_backend,
            defaults=project.config.defaults,
        )

    @classmethod
    def from_dir(cls, start_dir: str | Path, registry: BackendRegistry | None = None) -> Engine:
        return cls(Project.discover(start_dir), registry)

    # -- live config ----------------------------------------------------------------
    async def refresh_config(self, force: bool = False) -> bool:
        """Pick up config file changes (every request calls this; `force` re-reads regardless).

        True if the config changed. A broken file keeps the last good config (see `project.error`).
        """
        changed = self.project.reload() if force else self.project.check()
        if changed:
            await self._apply_config()
        return changed

    async def _apply_config(self) -> None:
        """Make the parts that cache config follow `project.config`."""
        cfg = self.project.config
        self.router.defaults = dict(cfg.defaults)
        self._probes.clear()  # backend settings (binary paths, ...) may have changed
        for name, proxy in list(self._proxies.items()):  # restart workers whose interpreter changed
            s = self._settings(name)
            if not self._use_worker(name) or (proxy.python, proxy.factory) != (
                s.get("python") or proxy.python,
                s.get("factory"),
            ):
                del self._proxies[name]
                await proxy.aclose()
        if dict(cfg.plugins) != self._plugins_cfg:
            self._plugins_cfg = dict(cfg.plugins)
            self.plugins.config = cfg
            self.plugins.reload()
        else:
            self.plugins.config = cfg

    # -- backends -----------------------------------------------------------------
    def canonical(self, name: str, where: str = "the request") -> str:
        """The current id of a backend name (an old id, see `Backend.aliases`, warns)."""
        return self.registry.canonical(name, where)

    def _settings(self, name: str) -> dict[str, Any]:
        settings = self.project.config.backend_settings(name, self.registry.aliases_of(name))
        # where the backend's user templates live (see aicdo.templates.user); the resolved
        # directory replaces a relative or `~` setting
        settings["user_template_dir"] = str(
            user_template_dir(self.project.root, name, settings,
                              self.project.config.templates)
        )  # fmt: skip
        return settings

    def _use_worker(self, name: str) -> bool:
        s = self._settings(name)
        return bool(s.get("worker", "python" in s))

    async def get_backend(self, name: str) -> Backend:
        name = self.canonical(name)
        if self._use_worker(name):
            if name not in self._proxies:
                s = self._settings(name)
                self._proxies[name] = WorkerProxy(
                    name, python=s.get("python"), factory=s.get("factory")
                )
            proxy = self._proxies[name]
            await proxy.ensure_ready()
            return proxy
        backend = self.registry.get(name)
        await backend.ensure_ready()
        return backend

    def _ctx(
        self, name: str, run_dir: Path, job_id: str = "", pdk: str | None = None
    ) -> BackendContext:
        cfg = self.project.config
        pdk = pdk or cfg.pdk
        roots = pdk_roots_of(cfg.pdk_root, cfg.pdk_roots)
        return BackendContext(
            project_root=self.project.root,
            run_dir=run_dir,
            job_id=job_id,
            pdk=pdk,
            pdk_root=roots.get(pdk or "", cfg.pdk_root),
            pdk_roots=roots,
            settings=self._settings(name),
        )

    async def probe_backend(self, name: str, refresh: bool = False) -> ProbeResult:
        if refresh or name not in self._probes:
            backend = await self.get_backend(name)
            try:
                res = await backend.probe(self._ctx(name, self.project.state_dir / "probe"))
            except Exception as exc:
                msg = f"{type(exc).__name__}: {exc}"
                res = ProbeResult(available=False, details={"error": msg}, reason=msg)
            if not res.available:
                res = self._explain_unavailable(name, res)
            self._probes[name] = res
        return self._probes[name]

    def _explain_unavailable(self, name: str, res: ProbeResult) -> ProbeResult:
        """Give an unavailable probe a reason (the backend's own, else from its details) and
        append where its settings came from: the config files loaded and which one set each key."""
        cfg = self.project.config
        reason = res.reason or str(res.details.get("error") or res.details.get("reason") or "")
        if not reason:
            reason = "the backend reported no reason (its probe returned unavailable)"
        lines = [reason]
        origins = cfg.backend_origins(name, self.registry.aliases_of(name))
        settings = self._settings(name)
        set_keys = [k for k in settings if k in origins]
        if set_keys:
            lines.append(
                f"[backends.{name}] set in config: "
                + ", ".join(f"{k} = {settings[k]!r} (from {origins[k]})" for k in set_keys)
            )
        else:
            lines.append(f"[backends.{name}] has no settings in any loaded config file")
        lines.append(
            "config files loaded (later wins): "
            + (", ".join(cfg.sources) if cfg.sources else "none")
        )
        return res.model_copy(update={"reason": "\n".join(lines)})

    def _backend_title(self, name: str) -> str:
        """Title of a backend that failed to load: the registered class's, else the id."""
        try:
            return self.registry.title(name)
        except Exception:
            return name

    async def list_backends(self, probe: bool = False) -> list[BackendInfo]:
        out: list[BackendInfo] = []
        for name in self.registry.names():
            try:
                b = await self.get_backend(name)
            except Exception as exc:
                out.append(
                    BackendInfo(
                        name=name,
                        title=self._backend_title(name),
                        domains=[],
                        ops=[],
                        worker=self._use_worker(name),
                        error=f"{type(exc).__name__}: {exc}",
                    )
                )
                continue
            info = BackendInfo(
                name=name,
                title=b.display_name,
                domains=sorted(b.domains),
                ops=sorted(b.capabilities()),
                capabilities=b.capabilities(),
                worker=self._use_worker(name),
            )
            if probe:
                info.probe = await self.probe_backend(name, refresh=True)
            out.append(info)
        return out

    async def algorithms(self, name: str, kind: str, pdk: str | None = None) -> list[AlgorithmInfo]:
        """Placers / routers (`kind`) the backend offers, with their option schemas."""
        if kind not in ("placer", "router", "cell"):
            raise ValueError(f"unknown algorithm kind {kind!r} (placer, router or cell)")
        backend = await self.get_backend(name)
        return await backend.algorithms(
            kind, self._ctx(name, self.project.state_dir / "probe", pdk=pdk)
        )

    def backend_file_roots(self) -> list[tuple[str, str, Path]]:
        """(backend, label, path) of the directories in-process backends offer the file browser
        (`Backend.file_roots`); worker backends are not started for this, failures are skipped."""
        out: list[tuple[str, str, Path]] = []
        for name in self.registry.names():
            if self._use_worker(name):
                continue
            try:
                b = self.registry.get(name)
                roots = b.file_roots(self._ctx(name, self.project.state_dir / "probe"))
            except Exception:  # noqa: BLE001 - a broken backend must not break the browser
                continue
            out.extend((name, label, Path(path)) for label, path in roots)
        return out

    async def templates(self, name: str, pdk: str | None = None) -> ListTemplatesResult:
        """Generator templates a backend offers for `pdk` (`generator.list_templates`, no job).

        A backend without that op lists none (with a message saying so).
        """
        backend = await self.get_backend(name)
        if "generator.list_templates" not in backend.capabilities():
            return ListTemplatesResult(
                ok=True, messages=[f"{name} has no generator templates"], templates=[]
            )
        ctx = self._ctx(name, self.project.state_dir / "probe", pdk=pdk)
        res = await backend.handle("generator.list_templates", ListTemplatesRequest(pdk=pdk), ctx)
        if isinstance(res, ListTemplatesResult):
            return res
        return ListTemplatesResult(ok=res.ok, messages=res.messages, templates=[])

    async def save_template(
        self,
        name: str,
        source: str,
        new_name: str | None,
        params: dict[str, Any] | None,
        pdk: str | None = None,
    ) -> TemplateInfo:
        """Save a user template of a backend (see `Backend.save_template`): a copy of `source`
        named `new_name` with `params` as defaults, or (no `new_name`) `source` itself updated."""
        backend = await self.get_backend(name)
        if not isinstance(backend, Backend):  # a worker proxy runs ops only
            raise TemplatesUnsupported(f"{name} runs as a worker: it keeps no user templates")
        return backend.save_template(
            self._ctx(name, self.project.state_dir / "probe", pdk=pdk), source, new_name, params
        )

    async def delete_template(self, name: str, template: str, pdk: str | None = None) -> None:
        """Delete a user template of a backend (a bundled one is refused)."""
        backend = await self.get_backend(name)
        if not isinstance(backend, Backend):
            raise TemplatesUnsupported(f"{name} runs as a worker: it keeps no user templates")
        ctx = self._ctx(name, self.project.state_dir / "probe", pdk=pdk)
        backend.delete_template(ctx, template)

    def list_ops(self, domain: str | None = None) -> list[OpSpec]:
        return list_ops(domain)

    async def explain(self, op: str, backend: str | None = None) -> RoutingDecision:
        if backend is not None:
            backend = self.canonical(backend)
        return await self.router.route(op, backend)

    # -- execution ----------------------------------------------------------------
    def _parse_request(self, op: str, request: OpRequest | dict[str, Any]) -> OpRequest:
        spec = get_op(op)
        if isinstance(request, OpRequest):
            return spec.request_model.model_validate(request.model_dump())
        return spec.request_model.model_validate(request)

    async def submit(
        self,
        op: str,
        request: OpRequest | dict[str, Any],
        backend: str | None = None,
        on_finish: FinishHook | None = None,
        pdk: str | None = None,
        tag: dict[str, Any] | None = None,
    ) -> Job:
        """`pdk` (a design's PDK) overrides the project PDK in the backend context.

        `tag` is stored in the job's request under ``_stage`` (design, stage, action) so jobs can
        be listed per design later; the backend never sees it.
        """
        req = self._parse_request(op, request)
        refuse_unconnected(op, req)
        if backend is not None:
            backend = self.canonical(backend)
        decision = await self.router.route(op, backend)
        name = decision.backend
        backend_obj = await self.get_backend(name)
        spec = get_op(op)

        async def execute(jc: JobContext) -> dict[str, Any]:
            clock = joblog.StepClock()
            ctx = self._ctx(name, jc.run_dir, jc.job.id, pdk)
            jc.secrets = joblog.secret_values(ctx.settings)
            for line in await self._job_header(jc, op, req, decision, name, backend_obj, ctx, tag):
                jc.log(line)
            ctx.cancel_event = jc.cancel_event

            def on_progress(fraction: float, message: str = "") -> None:
                jc.progress(fraction, message)
                if text := clock.line(fraction, message):
                    jc.log(text)

            ctx.on_progress = on_progress
            ctx.on_log = jc.log
            tool_log.set(jc.log)
            jc.log(joblog.section("Progress"))
            try:
                result: OpResult = await backend_obj.handle(
                    op, _expose_request(req, jc.run_dir, ctx.project_root), ctx
                )
                if not isinstance(result, spec.result_model):
                    result = spec.result_model.model_validate(result.model_dump())
                dumped = result.model_dump(mode="json")
            except asyncio.CancelledError:
                self._job_summary(jc, clock, None, "cancelled", cancelled=True)
                if on_finish is not None:
                    await on_finish(jc.job, None, "cancelled")
                raise
            except Exception as exc:
                err = f"{type(exc).__name__}: {exc}"
                self._job_summary(jc, clock, None, err)
                if on_finish is not None:
                    await on_finish(jc.job, None, err)
                raise
            if on_finish is not None:
                await on_finish(jc.job, dumped, None)
            self._job_summary(jc, clock, dumped, None)
            return dumped

        stored = req.model_dump(mode="json")
        if tag:
            stored["_stage"] = tag
        return self.jobs.submit(op, name, stored, execute)

    # -- job log ----------------------------------------------------------------
    def _layout_origin(self, ref: LayoutRef, tag: dict[str, Any] | None) -> str | None:
        """The job of the design's stages that produced the layout `ref` (best effort)."""
        if not tag or not tag.get("design"):
            return None
        try:
            design = self.designs.get(str(tag["design"]))
        except Exception:  # noqa: BLE001 - a log line must never fail a job
            return None
        want = (ref.kind, ref.canvas, ref.run_dir, ref.path)
        for st in design.stages.values():
            if not st.last_job:
                continue
            try:
                lay = (self.jobs.get(st.last_job).result or {}).get("layout") or {}
            except KeyError:
                continue
            if (lay.get("kind"), lay.get("canvas"), lay.get("run_dir"), lay.get("path")) == want:
                return st.last_job
        return None

    def _path_origin(self, path: str) -> str | None:
        """The job whose run directory holds `path` (None for files elsewhere)."""
        try:
            rel = Path(path).resolve().relative_to(self.jobs.runs_dir.resolve())
        except (ValueError, OSError):
            return None
        return rel.parts[0] if rel.parts else None

    async def _job_header(
        self,
        jc: JobContext,
        op: str,
        req: OpRequest,
        decision: RoutingDecision,
        name: str,
        backend_obj: Backend,
        ctx: BackendContext,
        tag: dict[str, Any] | None,
    ) -> list[str]:
        """Header and Inputs sections of a job log (never raises)."""
        lines = [joblog.section("Header"), f"job: {jc.job.id}   op: {op}"]
        try:
            tag = tag or {}
            if tag.get("stage"):
                lines.append(f"stage: {tag['stage']}   action: {tag.get('action', '')}")
            lines.append(f"design: {tag.get('design') or '(none)'}   pdk: {ctx.pdk or '(none)'}")
            probe = self._probes.get(name)
            ver = f" {probe.version}" if probe and probe.version else ""
            lines.append(f"backend: {name} - {backend_obj.display_name}{ver}")
            lines.append(f"routing: {decision.explanation}")
            lines.extend(
                f"  considered {c.backend}: {'accepted' if c.accepted else 'rejected'}, {c.reason}"
                for c in decision.candidates
                if c.backend != name
            )
            if self._use_worker(name):
                s = self._settings(name)
                lines.append(
                    f"worker: {s.get('python') or 'python'} -m aicdo.core.worker.host "
                    f"--backend {name}" + (f" --factory {s['factory']}" if s.get("factory") else "")
                )
            lines.append(f"run dir: {jc.run_dir}")
            lines.append(joblog.section("Inputs"))
            lines.extend(
                joblog.input_lines(
                    req, lambda ref: self._layout_origin(ref, tag), self._path_origin
                )
            )
        except Exception as exc:  # noqa: BLE001
            lines.append(f"(log header incomplete: {type(exc).__name__}: {exc})")
        return lines

    def _job_summary(
        self,
        jc: JobContext,
        clock: joblog.StepClock,
        result: dict[str, Any] | None,
        error: str | None,
        cancelled: bool = False,
    ) -> None:
        """Result and Warnings sections at the end of a job log."""
        try:
            for line in joblog.result_lines(
                result,
                seconds=clock.elapsed(),
                run_dir=jc.run_dir,
                error=error,
                cancelled=cancelled,
            ):
                jc.log(line)
            warns = [*jc.warnings]
            for w in joblog.collect_warnings(result):
                w = joblog.redact(w, jc.secrets)
                if w not in warns:
                    warns.append(w)
            if warns:
                jc.log(joblog.section(f"Warnings ({len(warns)})"))
                for w in warns:
                    jc.log(f"  - {joblog.short(w, 400)}")
        except Exception as exc:  # noqa: BLE001 - a summary must never fail a job
            jc.log(f"(log summary incomplete: {type(exc).__name__}: {exc})")

    def logged(
        self,
        op: str,
        request: dict[str, Any],
        executor: Callable[[JobContext], Awaitable[dict[str, Any]]],
    ) -> Callable[[JobContext], Awaitable[dict[str, Any]]]:
        """Wrap the executor of an orchestration job (a flow, a stage with pre-steps) so its log
        has the same Header / Progress / Result / Warnings sections as an op job's."""

        async def run(jc: JobContext) -> dict[str, Any]:
            clock = joblog.StepClock()
            jc.log(joblog.section("Header"))
            jc.log(f"job: {jc.job.id}   op: {op}   backend: flow (orchestrates child jobs)")
            jc.log(f"run dir: {jc.run_dir}")
            jc.log(joblog.section("Inputs"))
            for k, v in request.items():
                jc.log(f"{k}: {joblog.fmt_value(v, k)}")
            jc.log(joblog.section("Progress"))
            tool_log.set(jc.log)
            try:
                res = await executor(jc)
            except asyncio.CancelledError:
                self._job_summary(jc, clock, None, "cancelled", cancelled=True)
                raise
            except Exception as exc:
                self._job_summary(jc, clock, None, f"{type(exc).__name__}: {exc}")
                raise
            self._job_summary(jc, clock, res, None)
            return res

        return run

    async def run(
        self, op: str, request: OpRequest | dict[str, Any], backend: str | None = None
    ) -> OpResult:
        job = await self.submit(op, request, backend)
        job = await self.jobs.wait(job.id)
        if job.result is None or job.state.value != "succeeded":
            if job.result is not None and job.state.value == "failed":
                return get_op(op).result_model.model_validate(job.result)
            raise OperationFailed(job)
        return get_op(op).result_model.model_validate(job.result)

    async def release_layout(self, design: Design) -> bool:
        """Best effort: free the backend resources (a canvas) behind a session layout.

        Returns True when a release ran and succeeded; never raises.
        """
        ref = design.layout
        if ref is None or ref.kind != "session" or not ref.backend:
            return False
        try:
            req = {"layout": ref.model_dump(mode="json")}
            res = await self.run("layout.release", req, ref.backend)
        except Exception:  # noqa: BLE001 - the backend may be down or unconfigured
            return False
        return bool(res.ok)

    async def aclose(self) -> None:
        self.plugins.close()
        for p in self._proxies.values():
            await p.aclose()
        for name in self.registry.names():
            try:
                b = self.registry.get(name)
            except Exception:
                continue
            await b.aclose()
        self.jobs.close()
