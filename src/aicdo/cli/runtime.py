"""One async interface over the in-process Engine and a remote server, so the CLI has one path."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Protocol

from aicdo.api.schemas import OpInfo
from aicdo.backends.base import AlgorithmInfo
from aicdo.client import AsyncAicdoClient
from aicdo.core.algolist import AlgorithmEntry, stage_algorithms
from aicdo.core.cleanup import CleanupReport, JobFilter, clear_jobs, delete_job
from aicdo.core.design import Design, DesignError, check_pdk
from aicdo.core.engine import BackendInfo, Engine
from aicdo.core.jobs import Job, JobEvent, JobState
from aicdo.core.router import RoutingDecision
from aicdo.core.template_designs import apply_template
from aicdo.ir.abstract import AbstractBlock
from aicdo.ops.catalogue import get_op
from aicdo.plugins.registry import PluginInfo
from aicdo.templates import TemplateError


class Runtime(Protocol):
    remote: bool

    async def backends(self, probe: bool) -> list[BackendInfo]: ...
    async def algorithms(self, backend: str, kind: str) -> list[AlgorithmInfo]: ...
    async def stage_algorithms(
        self, stage: str, design: str | None = None, placement_from: str | None = None
    ) -> list[AlgorithmEntry]: ...
    async def ops(self, domain: str | None) -> list[OpInfo]: ...
    async def plugins(self, kind: str | None) -> list[PluginInfo]: ...
    async def plugins_reload(self) -> list[PluginInfo]: ...
    async def op(self, name: str) -> OpInfo: ...
    async def explain(self, op: str, backend: str | None) -> RoutingDecision: ...
    async def submit(self, op: str, body: dict[str, Any], backend: str | None) -> Job: ...
    async def job(self, job_id: str) -> Job: ...
    async def jobs(self, state: JobState | None) -> list[Job]: ...
    async def cancel(self, job_id: str) -> bool: ...
    async def job_delete(self, job_id: str) -> int: ...
    async def jobs_clear(self, filt: JobFilter, dry_run: bool) -> CleanupReport: ...
    def events(self, job_id: str, from_seq: int = 0) -> AsyncIterator[JobEvent]: ...
    async def design_list(self) -> list[Design]: ...
    async def design_new(
        self,
        name: str,
        pdk: str | None,
        top: str | None,
        netlist: str | None,
        template: str | None = None,
        netlist_file: str | None = None,
    ) -> Design: ...
    async def design_get(self, name: str) -> Design: ...
    async def design_abstracts(
        self, name: str, update: list[AbstractBlock] | None, clear: bool
    ) -> Design: ...
    async def design_delete(self, name: str, jobs: bool = False) -> CleanupReport | None: ...
    async def design_netlist(self, name: str) -> str: ...
    async def stage_run(
        self,
        design: str,
        stage: str,
        action: str | None,
        backend: str | None,
        params: dict[str, Any],
    ) -> Job: ...
    async def flow_run(
        self, design: str, stages: list[str] | None, backends: dict[str, str]
    ) -> Job: ...
    async def aclose(self) -> None: ...


def _merge_abstracts(old: list[AbstractBlock], new: list[AbstractBlock]) -> list[AbstractBlock]:
    """`new` blocks replace the old ones of the same cell; the others are kept."""
    wanted = {b.cell for b in new}
    return [*(b for b in old if b.cell not in wanted), *new]


def make_engine(project_dir: Path) -> Engine:
    """Engine factory for in-process mode (tests replace this to inject a registry)."""
    return Engine.from_dir(project_dir)


class LocalRuntime:
    remote = False

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    async def backends(self, probe: bool) -> list[BackendInfo]:
        return await self.engine.list_backends(probe=probe)

    async def algorithms(self, backend: str, kind: str) -> list[AlgorithmInfo]:
        return await self.engine.algorithms(backend, kind)

    async def stage_algorithms(
        self, stage: str, design: str | None = None, placement_from: str | None = None
    ) -> list[AlgorithmEntry]:
        d = self.engine.designs.get(design) if design else None
        return await stage_algorithms(self.engine, d, stage, None, placement_from)

    async def ops(self, domain: str | None) -> list[OpInfo]:
        return [OpInfo.from_spec(s) for s in self.engine.list_ops(domain)]

    async def plugins(self, kind: str | None) -> list[PluginInfo]:
        return self.engine.plugins.list_plugins(kind)

    async def plugins_reload(self) -> list[PluginInfo]:
        return self.engine.plugins.reload()

    async def op(self, name: str) -> OpInfo:
        return OpInfo.from_spec(get_op(name))

    async def explain(self, op: str, backend: str | None) -> RoutingDecision:
        return await self.engine.explain(op, backend)

    async def submit(self, op: str, body: dict[str, Any], backend: str | None) -> Job:
        return await self.engine.submit(op, body, backend)

    async def job(self, job_id: str) -> Job:
        job = self.engine.jobs.get(job_id)
        if not job.state.terminal:
            job = await self.engine.jobs.wait(job_id)
        return job

    async def jobs(self, state: JobState | None) -> list[Job]:
        return self.engine.jobs.list(state)

    async def cancel(self, job_id: str) -> bool:
        ok = self.engine.jobs.cancel(job_id)
        if ok:
            await self.engine.jobs.wait(job_id)
        return ok

    async def job_delete(self, job_id: str) -> int:
        return delete_job(self.engine, job_id)

    async def jobs_clear(self, filt: JobFilter, dry_run: bool) -> CleanupReport:
        return clear_jobs(self.engine, filt, dry_run=dry_run)

    def events(self, job_id: str, from_seq: int = 0) -> AsyncIterator[JobEvent]:
        return self.engine.jobs.subscribe(job_id, from_seq)

    async def design_list(self) -> list[Design]:
        return self.engine.designs.list_designs()

    async def design_new(
        self,
        name: str,
        pdk: str | None,
        top: str | None,
        netlist: str | None,
        template: str | None = None,
        netlist_file: str | None = None,
    ) -> Design:
        store = self.engine.designs
        pdk = check_pdk(pdk)
        if template and netlist is not None:
            raise DesignError("give a netlist or a template, not both")
        design = store.create(name, pdk=pdk or self.engine.project.config.pdk, top=top)
        if template:
            try:
                apply_template(store, design, template, netlist_file=netlist_file)
            except TemplateError:
                store.delete(design.name)  # nothing half-made is left behind
                raise
            store.save(design)
        elif netlist is not None:
            store.set_netlist(design, netlist)
            store.save(design)
        return design

    async def design_get(self, name: str) -> Design:
        return self.engine.designs.get(name)

    async def design_netlist(self, name: str) -> str:
        store = self.engine.designs
        return store.read_netlist(store.get(name)) or ""

    async def design_abstracts(
        self, name: str, update: list[AbstractBlock] | None, clear: bool
    ) -> Design:
        def apply(d: Design) -> None:
            blocks = [] if clear else _merge_abstracts(d.abstracts, update or [])
            self.engine.designs.set_abstracts(d, blocks)

        if update is None and not clear:
            return self.engine.designs.get(name)
        return await self.engine.designs.update(name, apply)

    async def design_delete(self, name: str, jobs: bool = False) -> CleanupReport | None:
        await self.engine.release_layout(self.engine.designs.get(name))
        self.engine.designs.delete(name)
        return clear_jobs(self.engine, JobFilter(design=name)) if jobs else None

    async def stage_run(
        self,
        design: str,
        stage: str,
        action: str | None,
        backend: str | None,
        params: dict[str, Any],
    ) -> Job:
        return await self.engine.flow.run_stage(design, stage, action, backend, params)

    async def flow_run(
        self, design: str, stages: list[str] | None, backends: dict[str, str]
    ) -> Job:
        return await self.engine.flow.run_flow(design, stages, backends)

    async def aclose(self) -> None:
        await self.engine.aclose()


class RemoteRuntime:
    remote = True

    def __init__(self, url: str, token: str | None) -> None:
        self.client = AsyncAicdoClient(url, token)

    async def backends(self, probe: bool) -> list[BackendInfo]:
        return await self.client.backends(probe)

    async def algorithms(self, backend: str, kind: str) -> list[AlgorithmInfo]:
        return await self.client.algorithms(backend, kind)

    async def stage_algorithms(
        self, stage: str, design: str | None = None, placement_from: str | None = None
    ) -> list[AlgorithmEntry]:
        return await self.client.stage_algorithms(stage, design, None, placement_from)

    async def ops(self, domain: str | None) -> list[OpInfo]:
        return await self.client.ops(domain)

    async def plugins(self, kind: str | None) -> list[PluginInfo]:
        return await self.client.plugins(kind)

    async def plugins_reload(self) -> list[PluginInfo]:
        return await self.client.reload_plugins()

    async def op(self, name: str) -> OpInfo:
        return await self.client.op(name)

    async def explain(self, op: str, backend: str | None) -> RoutingDecision:
        return await self.client.explain(op, backend)

    async def submit(self, op: str, body: dict[str, Any], backend: str | None) -> Job:
        return await self.client.submit(op, body, backend)

    async def job(self, job_id: str) -> Job:
        return await self.client.job(job_id)

    async def jobs(self, state: JobState | None) -> list[Job]:
        return await self.client.jobs(state)

    async def cancel(self, job_id: str) -> bool:
        return await self.client.cancel(job_id)

    async def job_delete(self, job_id: str) -> int:
        return await self.client.delete_job(job_id)

    async def jobs_clear(self, filt: JobFilter, dry_run: bool) -> CleanupReport:
        return await self.client.clear_jobs(filt, dry_run)

    def events(self, job_id: str, from_seq: int = 0) -> AsyncIterator[JobEvent]:
        return self.client.events(job_id, from_seq)

    async def design_list(self) -> list[Design]:
        return await self.client.designs()

    async def design_new(
        self,
        name: str,
        pdk: str | None,
        top: str | None,
        netlist: str | None,
        template: str | None = None,
        netlist_file: str | None = None,
    ) -> Design:
        return await self.client.create_design(name, pdk, top, netlist, template, netlist_file)

    async def design_get(self, name: str) -> Design:
        return await self.client.design(name)

    async def design_netlist(self, name: str) -> str:
        return (await self.client.netlist(name)).text

    async def design_abstracts(
        self, name: str, update: list[AbstractBlock] | None, clear: bool
    ) -> Design:
        d = await self.client.design(name)
        if update is None and not clear:
            return d
        blocks = [] if clear else _merge_abstracts(d.abstracts, update or [])
        return await self.client.set_abstracts(name, blocks)

    async def design_delete(self, name: str, jobs: bool = False) -> CleanupReport | None:
        return await self.client.delete_design(name, jobs)

    async def stage_run(
        self,
        design: str,
        stage: str,
        action: str | None,
        backend: str | None,
        params: dict[str, Any],
    ) -> Job:
        return await self.client.run_stage(design, stage, action, backend, params)

    async def flow_run(
        self, design: str, stages: list[str] | None, backends: dict[str, str]
    ) -> Job:
        return await self.client.run_flow(design, stages, backends)

    async def aclose(self) -> None:
        await self.client.aclose()
