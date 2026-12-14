"""Client side of the worker protocol: a Backend that lives in another process."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from collections import deque
from typing import Any

from aicdo.backends.base import (
    Backend,
    BackendContext,
    CapabilityInfo,
    ProbeResult,
    UnsupportedOperation,
)
from aicdo.core.worker import protocol as p
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import get_op


class WorkerError(RuntimeError):
    pass


class WorkerProxy(Backend):
    def __init__(
        self,
        name: str,
        python: str | None = None,
        factory: str | None = None,
        env: dict[str, str] | None = None,
        startup_timeout: float = 30.0,
    ) -> None:
        self.name = name
        self.title = ""
        self.python = python or sys.executable
        self.factory = factory
        self.env = env or {}
        self.startup_timeout = startup_timeout
        self._caps: dict[str, CapabilityInfo] | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._contexts: dict[int, BackendContext] = {}
        self._reader: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self.stderr_tail: deque[str] = deque(maxlen=50)
        self._start_lock = asyncio.Lock()

    # -- process management -------------------------------------------------
    async def _start(self) -> asyncio.subprocess.Process:
        async with self._start_lock:
            if self._proc is not None and self._proc.returncode is None:
                return self._proc
            argv = [self.python, "-m", "aicdo.core.worker.host", "--backend", self.name]
            if self.factory:
                argv += ["--factory", self.factory]
            try:
                self._proc = await asyncio.create_subprocess_exec(
                    *argv,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env={**os.environ, **self.env},
                    limit=64 * 1024 * 1024,
                )
            except OSError as exc:
                raise WorkerError(f"cannot start worker with {self.python!r}: {exc}") from exc
            self._reader = asyncio.create_task(self._read_loop(self._proc))
            self._stderr_task = asyncio.create_task(self._drain_stderr(self._proc))
            return self._proc

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        async for raw in proc.stderr:
            self.stderr_tail.append(raw.decode(errors="replace").rstrip())

    async def _read_loop(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        try:
            async for raw in proc.stdout:
                try:
                    msg = p.decode(raw)
                except ValueError:
                    continue
                self._on_message(msg)
        finally:
            await proc.wait()
            tail = "\n".join(self.stderr_tail)
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(
                        WorkerError(f"worker {self.name!r} exited (code {proc.returncode})\n{tail}")
                    )

    def _on_message(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        params = msg.get("params") or {}
        if method in ("progress", "log"):
            ctx = self._contexts.get(int(params.get("id") or 0))
            if ctx is not None:
                if method == "progress":
                    ctx.progress(float(params.get("fraction", 0.0)), str(params.get("message", "")))
                else:
                    ctx.log(str(params.get("line", "")))
            return
        fut = self._pending.get(int(msg.get("id") or 0))
        if fut is None or fut.done():
            return
        if "error" in msg:
            err = msg["error"]
            if err.get("code") == p.UNSUPPORTED_OPERATION:
                fut.set_exception(UnsupportedOperation(self.name, "?", err.get("message", "")))
            else:
                detail = f"\n{err['data']}" if err.get("data") else ""
                fut.set_exception(WorkerError(f"{err.get('message')}{detail}"))
        else:
            fut.set_result(msg.get("result"))

    async def _call(
        self, method: str, params: dict[str, Any], ctx: BackendContext | None = None
    ) -> Any:
        proc = await self._start()
        assert proc.stdin is not None
        self._next_id += 1
        id_ = self._next_id
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[id_] = fut
        if ctx is not None:
            self._contexts[id_] = ctx
        try:
            proc.stdin.write(p.encode(p.request(id_, method, params)))
            await proc.stdin.drain()
            return await fut
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                proc.stdin.write(p.encode(p.notification("cancel", {"id": id_})))
                await proc.stdin.drain()
            raise
        finally:
            self._pending.pop(id_, None)
            self._contexts.pop(id_, None)

    # -- Backend interface ---------------------------------------------------
    async def ensure_ready(self) -> None:
        if self._caps is not None:
            return
        res = await asyncio.wait_for(self._call("capabilities", {}), self.startup_timeout)
        self.title = res.get("title", "")
        self._caps = {k: CapabilityInfo.model_validate(v) for k, v in res["capabilities"].items()}

    def capabilities(self) -> dict[str, CapabilityInfo]:
        if self._caps is None:
            raise WorkerError(f"worker {self.name!r} not started; await ensure_ready() first")
        return self._caps

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        res = await self._call("probe", {"ctx": ctx.to_wire()})
        return ProbeResult.model_validate(res)

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        spec = get_op(op)
        try:
            res = await self._call(
                "handle",
                {"op": op, "request": request.model_dump(mode="json"), "ctx": ctx.to_wire()},
                ctx,
            )
        except UnsupportedOperation as exc:
            raise UnsupportedOperation(self.name, op, str(exc)) from None
        return spec.result_model.model_validate(res)

    async def aclose(self) -> None:
        proc = self._proc
        if proc is None or proc.returncode is not None:
            return
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self._call("shutdown", {}), 3)
        try:
            await asyncio.wait_for(proc.wait(), 3)
        except TimeoutError:
            proc.kill()
            await proc.wait()
        for t in (self._reader, self._stderr_task):
            if t:
                with contextlib.suppress(BaseException):
                    await t
        self._proc = None
