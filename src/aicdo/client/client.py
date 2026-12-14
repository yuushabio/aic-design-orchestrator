"""Typed HTTP/WebSocket client mirroring `aicdo.core.engine.Engine` (sync and async)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any, Literal, overload
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
from pydantic import TypeAdapter
from websockets.asyncio.client import connect as aconnect
from websockets.sync.client import connect as sconnect

from aicdo.api.schemas import (
    ArtifactFile,
    CancelResponse,
    DeleteResponse,
    Health,
    NetlistState,
    NetlistTemplateDetail,
    NetlistTemplateInfo,
    OpInfo,
    PluginInfo,
    SplitSubcktResult,
    UploadResult,
)
from aicdo.backends.base import AlgorithmInfo
from aicdo.core.algolist import AlgorithmEntry, StageAlgorithms
from aicdo.core.cleanup import CleanupReport, JobFilter
from aicdo.core.design import Design, FileInfo
from aicdo.core.engine import BackendInfo, OperationFailed
from aicdo.core.jobs import Job, JobEvent, JobState
from aicdo.core.layoutview import LayoutView, MarkerSet
from aicdo.core.router import RoutingDecision
from aicdo.core.stages import StageDef, StageStatus
from aicdo.ir.abstract import AbstractBlock
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import get_op

API = "/api/v1"


class AicdoClientError(RuntimeError):
    def __init__(self, status: int, detail: Any) -> None:
        self.status = status
        self.detail = detail
        super().__init__(f"HTTP {status}: {detail}")


def _body(request: OpRequest | dict[str, Any]) -> dict[str, Any]:
    return request.model_dump(mode="json") if isinstance(request, OpRequest) else dict(request)


def _check(resp: httpx.Response) -> httpx.Response:
    if resp.is_success:
        return resp
    try:
        detail: Any = resp.json().get("detail", resp.text)
    except Exception:
        detail = resp.text
    raise AicdoClientError(resp.status_code, detail)


def _ws_url(base: str, path: str, params: dict[str, Any]) -> str:
    parts = urlsplit(base)
    scheme = "wss" if parts.scheme == "https" else "ws"
    query = "&".join(f"{k}={quote(str(v))}" for k, v in params.items() if v is not None)
    return urlunsplit((scheme, parts.netloc, parts.path.rstrip("/") + path, query, ""))


def _result(op: str, data: dict[str, Any]) -> OpResult:
    return get_op(op).result_model.model_validate(data)


def _failed(resp: httpx.Response) -> OperationFailed | None:
    """A wait=true call that ended without a result carries the failed job."""
    if resp.status_code == 500:
        try:
            return OperationFailed(Job.model_validate(resp.json()["job"]))
        except Exception:
            return None
    return None


_BACKENDS = TypeAdapter(list[BackendInfo])
_ALGORITHMS = TypeAdapter(list[AlgorithmInfo])
_ENTRIES = TypeAdapter(StageAlgorithms)
_OPS = TypeAdapter(list[OpInfo])
_PLUGINS = TypeAdapter(list[PluginInfo])
_JOBS = TypeAdapter(list[Job])
_FILES = TypeAdapter(list[ArtifactFile])
_DESIGNS = TypeAdapter(list[Design])
_DFILES = TypeAdapter(list[FileInfo])
_STAGE_DEFS = TypeAdapter(list[StageDef])
_STAGE_STATUS = TypeAdapter(list[StageStatus])


def _compact(**kw: Any) -> dict[str, Any]:
    return {k: v for k, v in kw.items() if v is not None}


def _headers(token: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"} if token else {}


class AicdoClient:
    """Synchronous client."""

    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        timeout: float | None = 600.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self._http = httpx.Client(
            base_url=self.base_url + API,
            headers=_headers(token),
            timeout=timeout,
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> AicdoClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def health(self) -> Health:
        return Health.model_validate(_check(self._http.get("/health")).json())

    def backends(self, probe: bool = False) -> list[BackendInfo]:
        return _BACKENDS.validate_python(
            _check(self._http.get("/backends", params={"probe": probe})).json()
        )

    def algorithms(self, backend: str, kind: str = "placer") -> list[AlgorithmInfo]:
        """Placers or routers (`kind`) a backend offers, with their option schemas."""
        r = _check(self._http.get(f"/backends/{backend}/algorithms", params={"kind": kind}))
        return _ALGORITHMS.validate_python(r.json())

    def stage_algorithms(
        self, stage: str, design: str | None = None, action: str | None = None,
        placement_from: str | None = None, pdk: str | None = None,
    ) -> list[AlgorithmEntry]:
        """The flat list of placers / routers of `stage` (Placing, Routing); with a `design`,
        compatibility with its placement too."""
        base = f"/designs/{design}/stages/{stage}" if design else f"/stages/{stage}"
        url = f"{base}/algorithms"
        params = _compact(action=action, placement_from=placement_from, pdk=pdk)
        return _ENTRIES.validate_python(_check(self._http.get(url, params=params)).json()).entries

    def plugins(self, kind: str | None = None) -> list[PluginInfo]:
        params = {"kind": kind} if kind else None
        return _PLUGINS.validate_python(_check(self._http.get("/plugins", params=params)).json())

    def reload_plugins(self) -> list[PluginInfo]:
        return _PLUGINS.validate_python(_check(self._http.post("/plugins/reload")).json())

    def ops(self, domain: str | None = None) -> list[OpInfo]:
        params = {"domain": domain} if domain else None
        return _OPS.validate_python(_check(self._http.get("/ops", params=params)).json())

    def op(self, name: str) -> OpInfo:
        return OpInfo.model_validate(_check(self._http.get(f"/ops/{name}")).json())

    def explain(self, op: str, backend: str | None = None) -> RoutingDecision:
        params = {"backend": backend} if backend else None
        r = _check(self._http.post(f"/explain/{op}", params=params))
        return RoutingDecision.model_validate(r.json())

    def submit(
        self, op: str, request: OpRequest | dict[str, Any], backend: str | None = None
    ) -> Job:
        params: dict[str, Any] = {"wait": False}
        if backend:
            params["backend"] = backend
        r = _check(self._http.post(f"/ops/{op}", params=params, json=_body(request)))
        return Job.model_validate(r.json())

    @overload
    def run(
        self,
        op: str,
        request: OpRequest | dict[str, Any],
        backend: str | None = None,
        wait: Literal[True] = True,
    ) -> OpResult: ...
    @overload
    def run(
        self,
        op: str,
        request: OpRequest | dict[str, Any],
        backend: str | None,
        wait: Literal[False],
    ) -> Job: ...
    def run(
        self,
        op: str,
        request: OpRequest | dict[str, Any],
        backend: str | None = None,
        wait: bool = True,
    ) -> OpResult | Job:
        if not wait:
            return self.submit(op, request, backend)
        params: dict[str, Any] = {"wait": True}
        if backend:
            params["backend"] = backend
        r = self._http.post(f"/ops/{op}", params=params, json=_body(request))
        if (err := _failed(r)) is not None:
            raise err
        return _result(op, _check(r).json())

    def job(self, job_id: str) -> Job:
        return Job.model_validate(_check(self._http.get(f"/jobs/{job_id}")).json())

    def jobs(self, state: JobState | None = None) -> list[Job]:
        params = {"state": state.value} if state else None
        return _JOBS.validate_python(_check(self._http.get("/jobs", params=params)).json())

    def cancel(self, job_id: str) -> bool:
        r = _check(self._http.post(f"/jobs/{job_id}/cancel"))
        return CancelResponse.model_validate(r.json()).cancelled

    def delete_job(self, job_id: str) -> int:
        """Delete a finished job and its run directory; returns the bytes freed (409: in use)."""
        r = _check(self._http.delete(f"/jobs/{job_id}"))
        return DeleteResponse.model_validate(r.json()).freed or 0

    def clear_jobs(self, filt: JobFilter | None = None, dry_run: bool = False) -> CleanupReport:
        """Delete the finished jobs `filt` selects (all when None), never in-use or running ones."""
        body = {
            **(filt or JobFilter()).model_dump(mode="json", exclude_none=True),
            "dry_run": dry_run,
        }
        return CleanupReport.model_validate(
            _check(self._http.post("/jobs/clear", json=body)).json()
        )

    def jobs_in_use(self) -> dict[str, str]:
        """Job id -> why a design still needs it."""
        data: dict[str, str] = _check(self._http.get("/jobs/in-use")).json()
        return data

    def artifacts(self, job_id: str) -> list[ArtifactFile]:
        return _FILES.validate_python(_check(self._http.get(f"/jobs/{job_id}/artifacts")).json())

    def download_artifact(self, job_id: str, name: str, dest: str | Path | None = None) -> bytes:
        r = _check(self._http.get(f"/jobs/{job_id}/artifacts/{quote(name)}"))
        if dest is not None:
            Path(dest).write_bytes(r.content)
        return r.content

    # -- designs, stages, flows ----------------------------------------------------
    def designs(self) -> list[Design]:
        return _DESIGNS.validate_python(_check(self._http.get("/designs")).json())

    def design(self, name: str) -> Design:
        return Design.model_validate(_check(self._http.get(f"/designs/{name}")).json())

    def create_design(
        self,
        name: str,
        pdk: str | None = None,
        top: str | None = None,
        netlist: str | None = None,
        template: str | None = None,
        netlist_file: str | None = None,
    ) -> Design:
        body = _compact(
            name=name, pdk=pdk, top=top, netlist=netlist, template=template,
            netlist_file=netlist_file,
        )
        return Design.model_validate(_check(self._http.post("/designs", json=body)).json())

    def delete_design(self, name: str, jobs: bool = False) -> CleanupReport | None:
        """Delete a design; with `jobs`, also its jobs (returns what was deleted and kept)."""
        r = _check(self._http.delete(f"/designs/{name}", params={"jobs": "true"} if jobs else None))
        return DeleteResponse.model_validate(r.json()).jobs

    def set_abstracts(self, name: str, blocks: list[AbstractBlock]) -> Design:
        """Declare the design's abstract blocks (layouts made elsewhere, AICL cell stage)."""
        body = [b.model_dump(mode="json", exclude_none=True) for b in blocks]
        r = _check(self._http.put(f"/designs/{name}/abstracts", json=body))
        return Design.model_validate(r.json())

    def release_design(self, name: str) -> Design:
        """Free the design's session layout (closes the AICL canvas) and clear it."""
        return Design.model_validate(_check(self._http.post(f"/designs/{name}/release")).json())

    def netlist(self, name: str) -> NetlistState:
        return NetlistState.model_validate(
            _check(self._http.get(f"/designs/{name}/netlist")).json()
        )

    def patch_design(self, name: str, top: str | None = None, pdk: str | None = None) -> Design:
        """Change a design's top cell (empty string: detect again) and/or PDK."""
        body = _compact(top=top, pdk=pdk)
        return Design.model_validate(_check(self._http.patch(f"/designs/{name}", json=body)).json())

    def put_netlist(self, name: str, text: str) -> NetlistState:
        r = _check(self._http.put(f"/designs/{name}/netlist", json={"text": text}))
        return NetlistState.model_validate(r.json())

    def patch_device(
        self, name: str, device: str, changes: dict[str, Any], scope: str | None = None
    ) -> NetlistState:
        r = _check(
            self._http.patch(
                f"/designs/{name}/netlist/devices/{quote(device)}",
                params=_compact(scope=scope),
                json=changes,
            )
        )
        return NetlistState.model_validate(r.json())

    def upload_file(
        self,
        name: str,
        path: str | Path,
        role: str = "other",
        cell: str | None = None,
        filename: str | None = None,
    ) -> UploadResult:
        p = Path(path)
        r = _check(
            self._http.post(
                f"/designs/{name}/files",
                files={"file": (filename or p.name, p.read_bytes())},
                data=_compact(role=role, cell=cell),
            )
        )
        return UploadResult.model_validate(r.json())

    def design_files(self, name: str) -> list[FileInfo]:
        return _DFILES.validate_python(_check(self._http.get(f"/designs/{name}/files")).json())

    def download_design_file(self, name: str, rel: str, dest: str | Path | None = None) -> bytes:
        r = _check(self._http.get(f"/designs/{name}/files/{quote(rel)}"))
        if dest is not None:
            Path(dest).write_bytes(r.content)
        return r.content

    def layout_view(
        self, name: str, cell: str | None = None, max_shapes: int | None = None
    ) -> LayoutView:
        """Layers, flattened shapes, labels and cell tree of the design's layout."""
        r = self._http.get(
            f"/designs/{name}/layout/view", params=_compact(cell=cell, max_shapes=max_shapes)
        )
        return LayoutView.model_validate(_check(r).json())

    def artifact_view(
        self, job_id: str, name: str, cell: str | None = None, max_shapes: int | None = None
    ) -> LayoutView:
        """Viewer JSON of a GDS artifact of a job."""
        r = self._http.get(
            f"/jobs/{job_id}/artifacts/{quote(name)}/view",
            params=_compact(cell=cell, max_shapes=max_shapes),
        )
        return LayoutView.model_validate(_check(r).json())

    def layout_markers(self, name: str, job: str) -> MarkerSet:
        """DRC markers per category from the `.lyrdb` of a verification job."""
        r = self._http.get(f"/designs/{name}/layout/markers", params={"job": job})
        return MarkerSet.model_validate(_check(r).json())

    def stage_defs(self) -> list[StageDef]:
        return _STAGE_DEFS.validate_python(_check(self._http.get("/stages")).json())

    def design_stages(self, name: str) -> list[StageStatus]:
        r = _check(self._http.get(f"/designs/{name}/stages"))
        return _STAGE_STATUS.validate_python(r.json())

    def run_stage(
        self,
        name: str,
        stage: str,
        action: str | None = None,
        backend: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> Job:
        body = _compact(action=action, backend=backend, params=params or {})
        r = _check(self._http.post(f"/designs/{name}/stages/{stage}/run", json=body))
        return Job.model_validate(r.json())

    def run_flow(
        self,
        name: str,
        stages: list[str] | None = None,
        backends: dict[str, str] | None = None,
        params: dict[str, dict[str, Any]] | None = None,
    ) -> Job:
        body = _compact(stages=stages, backends=backends or {}, params=params or {})
        return Job.model_validate(
            _check(self._http.post(f"/designs/{name}/flow", json=body)).json()
        )

    def events(self, job_id: str, from_seq: int = 0) -> Iterator[JobEvent]:
        url = _ws_url(self.base_url, f"{API}/jobs/{job_id}/events", {"from_seq": from_seq})
        with sconnect(url, additional_headers=_headers(self.token)) as ws:
            for msg in ws:
                yield JobEvent.model_validate_json(msg)


class AsyncAicdoClient:
    """Asynchronous client with the same surface as `AicdoClient`."""

    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        timeout: float | None = 600.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self._http = httpx.AsyncClient(
            base_url=self.base_url + API,
            headers=_headers(token),
            timeout=timeout,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> AsyncAicdoClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def health(self) -> Health:
        return Health.model_validate(_check(await self._http.get("/health")).json())

    async def backends(self, probe: bool = False) -> list[BackendInfo]:
        r = _check(await self._http.get("/backends", params={"probe": probe}))
        return _BACKENDS.validate_python(r.json())

    async def algorithms(self, backend: str, kind: str = "placer") -> list[AlgorithmInfo]:
        r = _check(await self._http.get(f"/backends/{backend}/algorithms", params={"kind": kind}))
        return _ALGORITHMS.validate_python(r.json())

    async def stage_algorithms(
        self, stage: str, design: str | None = None, action: str | None = None,
        placement_from: str | None = None, pdk: str | None = None,
    ) -> list[AlgorithmEntry]:
        """The flat list of placers / routers of `stage` (Placing, Routing); with a `design`,
        compatibility with its placement too."""
        base = f"/designs/{design}/stages/{stage}" if design else f"/stages/{stage}"
        url = f"{base}/algorithms"
        params = _compact(action=action, placement_from=placement_from, pdk=pdk)
        r = _check(await self._http.get(url, params=params))
        return _ENTRIES.validate_python(r.json()).entries

    async def plugins(self, kind: str | None = None) -> list[PluginInfo]:
        params = {"kind": kind} if kind else None
        r = _check(await self._http.get("/plugins", params=params))
        return _PLUGINS.validate_python(r.json())

    async def reload_plugins(self) -> list[PluginInfo]:
        return _PLUGINS.validate_python(_check(await self._http.post("/plugins/reload")).json())

    async def ops(self, domain: str | None = None) -> list[OpInfo]:
        params = {"domain": domain} if domain else None
        return _OPS.validate_python(_check(await self._http.get("/ops", params=params)).json())

    async def op(self, name: str) -> OpInfo:
        return OpInfo.model_validate(_check(await self._http.get(f"/ops/{name}")).json())

    async def explain(self, op: str, backend: str | None = None) -> RoutingDecision:
        params = {"backend": backend} if backend else None
        r = _check(await self._http.post(f"/explain/{op}", params=params))
        return RoutingDecision.model_validate(r.json())

    async def submit(
        self, op: str, request: OpRequest | dict[str, Any], backend: str | None = None
    ) -> Job:
        params: dict[str, Any] = {"wait": False}
        if backend:
            params["backend"] = backend
        r = _check(await self._http.post(f"/ops/{op}", params=params, json=_body(request)))
        return Job.model_validate(r.json())

    @overload
    async def run(
        self,
        op: str,
        request: OpRequest | dict[str, Any],
        backend: str | None = None,
        wait: Literal[True] = True,
    ) -> OpResult: ...
    @overload
    async def run(
        self,
        op: str,
        request: OpRequest | dict[str, Any],
        backend: str | None,
        wait: Literal[False],
    ) -> Job: ...
    async def run(
        self,
        op: str,
        request: OpRequest | dict[str, Any],
        backend: str | None = None,
        wait: bool = True,
    ) -> OpResult | Job:
        if not wait:
            return await self.submit(op, request, backend)
        params: dict[str, Any] = {"wait": True}
        if backend:
            params["backend"] = backend
        r = await self._http.post(f"/ops/{op}", params=params, json=_body(request))
        if (err := _failed(r)) is not None:
            raise err
        return _result(op, _check(r).json())

    async def job(self, job_id: str) -> Job:
        return Job.model_validate(_check(await self._http.get(f"/jobs/{job_id}")).json())

    async def jobs(self, state: JobState | None = None) -> list[Job]:
        params = {"state": state.value} if state else None
        return _JOBS.validate_python(_check(await self._http.get("/jobs", params=params)).json())

    async def cancel(self, job_id: str) -> bool:
        r = _check(await self._http.post(f"/jobs/{job_id}/cancel"))
        return CancelResponse.model_validate(r.json()).cancelled

    async def delete_job(self, job_id: str) -> int:
        r = _check(await self._http.delete(f"/jobs/{job_id}"))
        return DeleteResponse.model_validate(r.json()).freed or 0

    async def clear_jobs(
        self, filt: JobFilter | None = None, dry_run: bool = False
    ) -> CleanupReport:
        body = {
            **(filt or JobFilter()).model_dump(mode="json", exclude_none=True),
            "dry_run": dry_run,
        }
        r = _check(await self._http.post("/jobs/clear", json=body))
        return CleanupReport.model_validate(r.json())

    async def jobs_in_use(self) -> dict[str, str]:
        data: dict[str, str] = _check(await self._http.get("/jobs/in-use")).json()
        return data

    async def artifacts(self, job_id: str) -> list[ArtifactFile]:
        r = _check(await self._http.get(f"/jobs/{job_id}/artifacts"))
        return _FILES.validate_python(r.json())

    async def download_artifact(
        self, job_id: str, name: str, dest: str | Path | None = None
    ) -> bytes:
        r = _check(await self._http.get(f"/jobs/{job_id}/artifacts/{quote(name)}"))
        if dest is not None:
            Path(dest).write_bytes(r.content)
        return r.content

    # -- designs, stages, flows ----------------------------------------------------
    async def designs(self) -> list[Design]:
        return _DESIGNS.validate_python(_check(await self._http.get("/designs")).json())

    async def design(self, name: str) -> Design:
        return Design.model_validate(_check(await self._http.get(f"/designs/{name}")).json())

    async def create_design(
        self,
        name: str,
        pdk: str | None = None,
        top: str | None = None,
        netlist: str | None = None,
        template: str | None = None,
        netlist_file: str | None = None,
    ) -> Design:
        body = _compact(
            name=name, pdk=pdk, top=top, netlist=netlist, template=template,
            netlist_file=netlist_file,
        )
        return Design.model_validate(_check(await self._http.post("/designs", json=body)).json())

    async def delete_design(self, name: str, jobs: bool = False) -> CleanupReport | None:
        params = {"jobs": "true"} if jobs else None
        r = _check(await self._http.delete(f"/designs/{name}", params=params))
        return DeleteResponse.model_validate(r.json()).jobs

    async def set_abstracts(self, name: str, blocks: list[AbstractBlock]) -> Design:
        body = [b.model_dump(mode="json", exclude_none=True) for b in blocks]
        r = _check(await self._http.put(f"/designs/{name}/abstracts", json=body))
        return Design.model_validate(r.json())

    async def netlist_templates(self, pdk: str | None = None) -> list[NetlistTemplateInfo]:
        r = _check(await self._http.get("/netlist-templates", params=_compact(pdk=pdk)))
        return [NetlistTemplateInfo.model_validate(t) for t in r.json()]

    async def netlist_template(
        self, template_id: str, pdk: str | None = None
    ) -> NetlistTemplateDetail:
        url = f"/netlist-templates/{template_id}"
        r = _check(await self._http.get(url, params=_compact(pdk=pdk)))
        return NetlistTemplateDetail.model_validate(r.json())

    async def netlist_from_template(
        self, name: str, template: str, pdk: str | None = None, netlist_file: str | None = None
    ) -> NetlistState:
        body = _compact(template=template, pdk=pdk, netlist_file=netlist_file)
        r = _check(await self._http.post(f"/designs/{name}/netlist/from-template", json=body))
        return NetlistState.model_validate(r.json())

    async def split_subckt(
        self, name: str, subckt: str, new_name: str | None = None
    ) -> SplitSubcktResult:
        body = _compact(subckt=subckt, name=new_name)
        r = _check(await self._http.post(f"/designs/{name}/subckts/split", json=body))
        return SplitSubcktResult.model_validate(r.json())

    async def release_design(self, name: str) -> Design:
        r = _check(await self._http.post(f"/designs/{name}/release"))
        return Design.model_validate(r.json())

    async def netlist(self, name: str) -> NetlistState:
        return NetlistState.model_validate(
            _check(await self._http.get(f"/designs/{name}/netlist")).json()
        )

    async def patch_design(
        self, name: str, top: str | None = None, pdk: str | None = None
    ) -> Design:
        body = _compact(top=top, pdk=pdk)
        r = _check(await self._http.patch(f"/designs/{name}", json=body))
        return Design.model_validate(r.json())

    async def put_netlist(self, name: str, text: str) -> NetlistState:
        r = _check(await self._http.put(f"/designs/{name}/netlist", json={"text": text}))
        return NetlistState.model_validate(r.json())

    async def patch_device(
        self, name: str, device: str, changes: dict[str, Any], scope: str | None = None
    ) -> NetlistState:
        r = _check(
            await self._http.patch(
                f"/designs/{name}/netlist/devices/{quote(device)}",
                params=_compact(scope=scope),
                json=changes,
            )
        )
        return NetlistState.model_validate(r.json())

    async def upload_file(
        self,
        name: str,
        path: str | Path,
        role: str = "other",
        cell: str | None = None,
        filename: str | None = None,
    ) -> UploadResult:
        p = Path(path)
        r = _check(
            await self._http.post(
                f"/designs/{name}/files",
                files={"file": (filename or p.name, p.read_bytes())},
                data=_compact(role=role, cell=cell),
            )
        )
        return UploadResult.model_validate(r.json())

    async def design_files(self, name: str) -> list[FileInfo]:
        return _DFILES.validate_python(
            _check(await self._http.get(f"/designs/{name}/files")).json()
        )

    async def download_design_file(
        self, name: str, rel: str, dest: str | Path | None = None
    ) -> bytes:
        r = _check(await self._http.get(f"/designs/{name}/files/{quote(rel)}"))
        if dest is not None:
            Path(dest).write_bytes(r.content)
        return r.content

    async def layout_view(
        self, name: str, cell: str | None = None, max_shapes: int | None = None
    ) -> LayoutView:
        r = await self._http.get(
            f"/designs/{name}/layout/view", params=_compact(cell=cell, max_shapes=max_shapes)
        )
        return LayoutView.model_validate(_check(r).json())

    async def artifact_view(
        self, job_id: str, name: str, cell: str | None = None, max_shapes: int | None = None
    ) -> LayoutView:
        r = await self._http.get(
            f"/jobs/{job_id}/artifacts/{quote(name)}/view",
            params=_compact(cell=cell, max_shapes=max_shapes),
        )
        return LayoutView.model_validate(_check(r).json())

    async def layout_markers(self, name: str, job: str) -> MarkerSet:
        r = await self._http.get(f"/designs/{name}/layout/markers", params={"job": job})
        return MarkerSet.model_validate(_check(r).json())

    async def stage_defs(self) -> list[StageDef]:
        return _STAGE_DEFS.validate_python(_check(await self._http.get("/stages")).json())

    async def design_stages(self, name: str) -> list[StageStatus]:
        r = _check(await self._http.get(f"/designs/{name}/stages"))
        return _STAGE_STATUS.validate_python(r.json())

    async def run_stage(
        self,
        name: str,
        stage: str,
        action: str | None = None,
        backend: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> Job:
        body = _compact(action=action, backend=backend, params=params or {})
        r = _check(await self._http.post(f"/designs/{name}/stages/{stage}/run", json=body))
        return Job.model_validate(r.json())

    async def run_flow(
        self,
        name: str,
        stages: list[str] | None = None,
        backends: dict[str, str] | None = None,
        params: dict[str, dict[str, Any]] | None = None,
    ) -> Job:
        body = _compact(stages=stages, backends=backends or {}, params=params or {})
        return Job.model_validate(
            _check(await self._http.post(f"/designs/{name}/flow", json=body)).json()
        )

    async def events(self, job_id: str, from_seq: int = 0) -> AsyncIterator[JobEvent]:
        url = _ws_url(self.base_url, f"{API}/jobs/{job_id}/events", {"from_seq": from_seq})
        async with aconnect(url, additional_headers=_headers(self.token)) as ws:
            async for msg in ws:
                yield JobEvent.model_validate_json(msg)
