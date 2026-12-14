"""Out-of-process plugins: a plugin running in another interpreter, over the worker JSON-RPC.

The protocol is the one of `aicdo.core.worker` (newline-delimited JSON-RPC 2.0 on stdio). The
other side is `python -m aicdo.plugins.host`, which needs `aicdo` importable there.
"""

from __future__ import annotations

import contextlib
import os
import queue
import subprocess
import threading
from collections import deque
from typing import Any

from pydantic import BaseModel

from aicdo.core.worker import protocol as p
from aicdo.plugins.base import (
    ConstraintFinder,
    Placer,
    Plugin,
    PluginContext,
    RawOptions,
    Router,
)
from aicdo.plugins.kinds import PluginKind, get_kind


class PluginWorkerError(RuntimeError):
    pass


class WorkerClient:
    """One plugin host process, started on first use."""

    def __init__(
        self,
        python: str,
        name: str,
        kind: str | None = None,
        factory: str | None = None,
        file: str | None = None,
        env: dict[str, str] | None = None,
        command: list[str] | None = None,
    ) -> None:
        #: full argv of the host process, for hosts that are not `aicdo.plugins.host`
        self.command = command
        self.python, self.name, self.kind = python, name, kind
        self.factory, self.file, self.env = factory, file, env or {}
        self._proc: subprocess.Popen[bytes] | None = None
        self._msgs: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._stderr: deque[str] = deque(maxlen=40)
        self._lock = threading.Lock()
        self._next = 0

    def _start(self) -> subprocess.Popen[bytes]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        if self.command:
            argv = list(self.command)
        else:
            argv = [self.python, "-m", "aicdo.plugins.host", "--name", self.name]
            if self.kind:
                argv += ["--kind", self.kind]
            if self.factory:
                argv += ["--factory", self.factory]
            if self.file:
                argv += ["--file", self.file]
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env={**os.environ, **self.env},
            )
        except OSError as exc:
            raise PluginWorkerError(f"cannot start {self.python!r}: {exc}") from exc
        self._proc = proc
        self._msgs = queue.Queue()
        threading.Thread(target=self._read, args=(proc, self._msgs), daemon=True).start()
        threading.Thread(target=self._drain, args=(proc,), daemon=True).start()
        return proc

    @staticmethod
    def _read(proc: subprocess.Popen[bytes], out: queue.Queue[dict[str, Any] | None]) -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            try:
                out.put(p.decode(raw))
            except ValueError:
                continue
        out.put(None)

    def _drain(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stderr is not None
        for raw in proc.stderr:
            self._stderr.append(raw.decode(errors="replace").rstrip())

    def call(
        self,
        method: str,
        params: dict[str, Any],
        ctx: PluginContext | None = None,
        timeout: float = 3600.0,
    ) -> Any:
        with self._lock:
            proc = self._start()
            assert proc.stdin is not None
            self._next += 1
            id_ = self._next
            try:
                proc.stdin.write(p.encode(p.request(id_, method, params)))
                proc.stdin.flush()
            except OSError as exc:
                raise PluginWorkerError(f"worker {self.name!r} is gone: {exc}") from exc
            while True:
                try:
                    msg = self._msgs.get(timeout=timeout)
                except queue.Empty:
                    proc.kill()
                    raise PluginWorkerError(
                        f"worker {self.name!r} timed out after {timeout:.0f}s"
                    ) from None
                if msg is None:
                    tail = "\n".join(self._stderr)
                    raise PluginWorkerError(
                        f"worker {self.name!r} exited (code {proc.poll()})\n{tail}"
                    )
                if msg.get("method") == "log":
                    if ctx is not None:
                        ctx.log(str((msg.get("params") or {}).get("line", "")))
                    continue
                if msg.get("method") == "progress":
                    if ctx is not None:
                        q = msg.get("params") or {}
                        ctx.progress(float(q.get("fraction", 0.0)), str(q.get("message", "")))
                    continue
                if msg.get("id") != id_:
                    continue
                if "error" in msg:
                    err = msg["error"]
                    detail = f"\n{err['data']}" if err.get("data") else ""
                    raise PluginWorkerError(f"{err.get('message')}{detail}")
                return msg.get("result")

    def close(self) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        with contextlib.suppress(PluginWorkerError):
            self.call("shutdown", {}, timeout=3)
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
        self._proc = None


class _WorkerMixin(Plugin):
    """A plugin whose code runs in a worker (`make_worker_plugin` fills the private fields)."""

    _client: WorkerClient
    _kind: PluginKind
    _schema: dict[str, Any]
    Options = RawOptions

    def options_schema(self) -> dict[str, Any]:
        return self._schema

    def _run(self, request: BaseModel, options: Any, ctx: PluginContext) -> BaseModel:
        opts = self.parse_options(options)
        ctx.options = opts
        raw = self._client.call(
            "run",
            {
                "request": request.model_dump(mode="json"),
                "options": opts.model_dump(mode="json"),
                "ctx": ctx.to_wire(),
            },
            ctx,
        )
        return self._kind.result_model.model_validate(raw)

    def close(self) -> None:
        self._client.close()


class _WorkerPlacer(_WorkerMixin, Placer):
    def place(self, problem: Any, options: Any, ctx: PluginContext) -> Any:
        return self._run(problem, options, ctx)


class _WorkerRouter(_WorkerMixin, Router):
    def route(self, problem: Any, options: Any, ctx: PluginContext) -> Any:
        return self._run(problem, options, ctx)


class _WorkerFinder(_WorkerMixin, ConstraintFinder):
    def find(self, netlist: Any, ctx: PluginContext) -> Any:
        return self._run(netlist, ctx.options, ctx)


class _WorkerGeneric(_WorkerMixin):
    """Custom kinds: callers use `.run(request, options, ctx)`."""

    def run(self, request: Any, options: Any, ctx: PluginContext) -> Any:
        return self._run(request, options, ctx)


_WORKER_CLASSES: dict[str, type[_WorkerMixin]] = {
    "placer": _WorkerPlacer,
    "router": _WorkerRouter,
    "constraint_finder": _WorkerFinder,
}


def make_worker_plugin(client: WorkerClient, describe_timeout: float = 60.0) -> Plugin:
    """Start (or reuse) the worker, ask it to describe its plugin and wrap it."""
    info = client.call("describe", {}, timeout=describe_timeout)
    kind = get_kind(str(info["kind"]))
    cls = _WORKER_CLASSES.get(kind.name, _WorkerGeneric)
    inst = cls()
    inst._client = client
    inst._kind = kind
    inst._schema = dict(info.get("options_schema") or {})
    inst.name = str(info.get("name") or client.name)
    inst.version = str(info.get("version") or "")
    inst.description = str(info.get("description") or "")
    inst.title = str(info.get("title") or "")
    inst.group = str(info.get("group") or "")
    inst.provider = str(info.get("provider") or "")
    inst.kind = kind.name
    return inst
