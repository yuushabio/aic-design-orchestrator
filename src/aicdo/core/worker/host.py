"""Worker host: runs one backend and serves JSON-RPC on stdin/stdout.

python -m aicdo.core.worker.host --backend NAME [--factory pkg.mod:Class]
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib
import sys
import traceback
from typing import IO, Any

from aicdo.backends.base import Backend, BackendContext, UnsupportedOperation
from aicdo.backends.registry import BackendRegistry
from aicdo.core.worker import protocol as p
from aicdo.ops.catalogue import get_op


def load_backend(name: str, factory: str | None) -> Backend:
    if factory:
        mod, _, attr = factory.partition(":")
        obj = getattr(importlib.import_module(mod), attr)
        return obj() if isinstance(obj, type) else obj  # type: ignore[no-any-return]
    return BackendRegistry().get(name)


class Host:
    def __init__(self, backend: Backend, out: IO[bytes]) -> None:
        self.backend = backend
        self.out = out
        self._cancel: dict[Any, asyncio.Event] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._stop = asyncio.Event()

    def send(self, msg: dict[str, Any]) -> None:
        self.out.write(p.encode(msg))
        self.out.flush()

    async def _handle_call(self, id_: Any, params: dict[str, Any]) -> None:
        try:
            op: str = params["op"]
            spec = get_op(op)
            req = spec.request_model.model_validate(params.get("request", {}))
            ctx = BackendContext.from_wire(params["ctx"])
            cancel = asyncio.Event()
            self._cancel[id_] = cancel
            ctx.cancel_event = cancel
            ctx.on_progress = lambda f, m: self.send(
                p.notification("progress", {"id": id_, "fraction": f, "message": m})
            )
            ctx.on_log = lambda line: self.send(p.notification("log", {"id": id_, "line": line}))
            from aicdo.core.runner import tool_log

            tool_log.set(ctx.log)  # this call's task: the tools it runs are logged to the job
            res = await self.backend.handle(op, req, ctx)
            self.send(p.result(id_, res.model_dump(mode="json")))
        except UnsupportedOperation as exc:
            self.send(p.error(id_, p.UNSUPPORTED_OPERATION, str(exc)))
        except asyncio.CancelledError:
            self.send(p.error(id_, p.BACKEND_ERROR, "cancelled"))
        except Exception as exc:
            self.send(
                p.error(
                    id_, p.BACKEND_ERROR, f"{type(exc).__name__}: {exc}", traceback.format_exc()
                )
            )
        finally:
            self._cancel.pop(id_, None)

    async def dispatch(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        id_ = msg.get("id")
        params: dict[str, Any] = msg.get("params") or {}
        if method == "cancel":
            ev = self._cancel.get(params.get("id"))
            if ev:
                ev.set()
            for t in list(self._tasks):
                if getattr(t, "rpc_id", None) == params.get("id"):
                    t.cancel()
            return
        try:
            if method == "capabilities":
                self.send(
                    p.result(
                        id_,
                        {
                            "name": self.backend.name,
                            "title": self.backend.title,
                            "domains": sorted(self.backend.domains),
                            "capabilities": {
                                k: v.model_dump(mode="json")
                                for k, v in self.backend.capabilities().items()
                            },
                        },
                    )
                )
            elif method == "probe":
                ctx = BackendContext.from_wire(params["ctx"])
                pr = await self.backend.probe(ctx)
                self.send(p.result(id_, pr.model_dump(mode="json")))
            elif method == "handle":
                task = asyncio.create_task(self._handle_call(id_, params))
                task.rpc_id = id_  # type: ignore[attr-defined]
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            elif method == "shutdown":
                self.send(p.result(id_, True))
                self._stop.set()
            else:
                self.send(p.error(id_, p.METHOD_NOT_FOUND, f"unknown method {method!r}"))
        except Exception as exc:
            self.send(p.error(id_, p.INTERNAL_ERROR, f"{type(exc).__name__}: {exc}"))

    async def serve(self, stdin: IO[bytes]) -> None:
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader()
        await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), stdin)
        while not self._stop.is_set():
            line_task = asyncio.ensure_future(reader.readline())
            stop_task = asyncio.ensure_future(self._stop.wait())
            done, _ = await asyncio.wait(
                {line_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if line_task not in done:
                line_task.cancel()
                break
            line = line_task.result()
            stop_task.cancel()
            if not line:
                break
            try:
                msg = p.decode(line)
            except ValueError as exc:
                self.send(p.error(None, p.PARSE_ERROR, str(exc)))
                continue
            await self.dispatch(msg)
        for t in list(self._tasks):
            t.cancel()
        with contextlib.suppress(Exception):
            await self.backend.aclose()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="aicdo-worker")
    ap.add_argument("--backend", required=True)
    ap.add_argument("--factory", default=None, help="module:Class, bypasses entry points")
    args = ap.parse_args(argv)
    proto_out = sys.stdout.buffer
    stdin = sys.stdin.buffer
    sys.stdout = sys.stderr  # backend code must not corrupt the protocol stream
    backend = load_backend(args.backend, args.factory)
    asyncio.run(Host(backend, proto_out).serve(stdin))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
