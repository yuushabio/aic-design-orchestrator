"""The `aicl.headless/1` worker: one long-lived subprocess speaking JSON lines on stdio.

One request per line ``{"id", "op", "args"}``, one reply per line ``{"id", "ok": true, "result"}``
or ``{"id", "ok": false, "error": {"code", "message", "op"}}``. stdout carries replies only;
stderr (the worker's logs, the C++ engines) is drained into a log file so it cannot stall the
worker. One worker holds one session (its designs live in its memory), so a worker that died and
was restarted has lost every design: `Worker.generation` counts the starts, and callers compare it
with the generation a design was built in.

No AICL code is imported or copied: this talks to the worker through its protocol only.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shlex
import shutil
import signal
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

__all__ = [
    "DEFAULT_TIMEOUT",
    "PROTOCOL",
    "Worker",
    "WorkerDied",
    "WorkerError",
    "WorkerTimeout",
    "WorkerUnavailable",
    "default_command",
]

PROTOCOL = "aicl.headless/1"
DEFAULT_TIMEOUT = 1800.0
CONSOLE_SCRIPT = "analace-kernel-headless"
_log = logging.getLogger(__name__)
_STARTUP_TIMEOUT = 120.0
_GRACE = 20.0  # seconds beyond an op's own `timeout_s` before the client gives up on the worker
_CODE = "from analace_kernel.bin.headless.cli import main; main()"



def _trace(body: Mapping[str, Any]) -> None:
    """Opt-in: append every worker request (op and args) to the JSONL file `$AICDO_ANALACE_TRACE`,
    to replay a step in the kernel's own headless runner (bug reports to the kernel side). Off
    unless the variable is set."""
    path = os.environ.get("AICDO_ANALACE_TRACE")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"op": body.get("op"), "args": body.get("args")}) + "\n")

class WorkerUnavailable(Exception):
    """The worker cannot be started (missing command, no PDK setup, ...)."""


class WorkerDied(Exception):
    """The worker exited or broke the protocol while a request was in flight."""


class WorkerTimeout(Exception):
    """The worker did not answer in time and was killed (its designs are gone)."""


class WorkerError(Exception):
    """The worker answered ``ok: false``."""

    def __init__(self, code: str, message: str, op: str = "") -> None:
        self.code = code
        self.message = message
        self.op = op
        super().__init__(f"{op}: {message}" if op else message)


def default_command(work_dir: str | None) -> list[str] | None:
    """The worker command when none is configured, or None when nothing is installed.

    In order: ``analace-kernel-headless`` on PATH, ``<work_dir>/.venv/bin/analace-kernel-headless``,
    then that venv's interpreter running the ``analace_kernel`` code
    (``python -c "...main()" serve``) when ``<work_dir>/analace_kernel`` exists.
    """
    found = shutil.which(CONSOLE_SCRIPT)
    if found:
        return [found, "serve"]
    if work_dir:
        root = Path(work_dir).expanduser()
        bin_dir = root / ".venv" / "bin"
        if (bin_dir / CONSOLE_SCRIPT).is_file():
            return [str(bin_dir / CONSOLE_SCRIPT), "serve"]
        py = bin_dir / "python"
        if py.is_file() and (root / "analace_kernel").is_dir():
            return [str(py), "-c", _CODE, "serve"]
    return None


def split_command(value: object) -> list[str]:
    """A configured ``command``: a list (argv) or one string (split like a shell)."""
    if isinstance(value, str):
        return shlex.split(value)
    if isinstance(value, Sequence):
        return [str(v) for v in value]
    return []


class Worker:
    """One ``analace-kernel-headless serve`` subprocess, started on the first call."""

    def __init__(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        cwd: str | Path | None = None,
        log_path: Path | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.argv = list(argv)
        self.env = dict(env or {})
        self.cwd = str(cwd) if cwd else None
        self.log_path = log_path
        self.timeout = timeout
        #: Starts so far; a design built in an earlier generation is gone.
        self.generation = 0
        #: Starts after a crash (not the first one).
        self.restarts = 0
        #: The process the session was `open`ed for in this generation.
        self.process: str | None = None
        #: abstract cells imported in this session (name -> fingerprint); the worker has no
        #: replace or remove op, so the backend keeps track
        self.abstracts: dict[str, str] = {}
        #: op name -> its argument names, from `describe` (None: not asked in this generation)
        self.ops: dict[str, frozenset[str]] | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._drain: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self._next_id = 0
        self._ever_started = False

    # ------------------------------------------------------------ lifecycle

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def _start(self) -> None:
        env = {**os.environ, **self.env}
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self.argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=self.cwd,
                limit=1 << 28,  # a reply is one line
                start_new_session=True,
            )
        except (OSError, ValueError) as exc:
            raise WorkerUnavailable(f"cannot start {' '.join(self.argv[:2])}: {exc}") from exc
        self.generation += 1
        if self._ever_started:
            self.restarts += 1
        self._ever_started = True
        self.process = None
        self.abstracts = {}
        self.ops = None
        self._drain = asyncio.create_task(self._drain_stderr(self._proc))

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        sink = None
        try:
            if self.log_path is not None:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                sink = self.log_path.open("ab")
                sink.write(f"--- worker start {self.generation}: {' '.join(self.argv)}\n".encode())
            while chunk := await proc.stderr.read(65536):
                if sink is not None:
                    sink.write(chunk)
                    sink.flush()
        except (OSError, asyncio.CancelledError):
            pass
        finally:
            if sink is not None:
                sink.close()

    async def _kill(self) -> None:
        proc, self._proc = self._proc, None
        self.process = None
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), 10)
        if self._drain is not None:
            self._drain.cancel()
            with contextlib.suppress(BaseException):
                await self._drain
            self._drain = None

    async def aclose(self) -> None:
        """Shut the worker down: ``close`` and EOF on stdin, then kill what is left."""
        proc = self._proc
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(Exception):
                if proc.stdin is not None:
                    proc.stdin.close()
                await asyncio.wait_for(proc.wait(), 10)
        await self._kill()

    # ------------------------------------------------------------ requests

    async def call(
        self, op: str, args: Mapping[str, Any] | None = None, timeout_s: float | None = None
    ) -> Any:
        """Run ``op`` and return its ``result``.

        Raises `WorkerError` (``ok: false``), `WorkerDied` (the process ended; it restarts on the
        next call, with an empty session), `WorkerTimeout` (killed), `WorkerUnavailable`.
        """
        limit = float(timeout_s if timeout_s is not None else self.timeout)
        async with self._lock:
            if not self.running:
                await self._kill()
                await self._start()
            proc = self._proc
            assert proc is not None and proc.stdin is not None and proc.stdout is not None
            self._next_id += 1
            rid = self._next_id
            body = {"id": rid, "op": op, "args": {**(args or {}), "timeout_s": limit}}
            _trace(body)
            try:
                proc.stdin.write((json.dumps(body) + "\n").encode())
                await proc.stdin.drain()
                reply = await asyncio.wait_for(self._read_reply(proc, rid), limit + _GRACE)
            except TimeoutError:
                await self._kill()
                raise WorkerTimeout(
                    f"{op}: no answer within {limit + _GRACE:.0f} s; the worker was killed "
                    "(its designs are gone)"
                ) from None
            except (BrokenPipeError, ConnectionResetError) as exc:
                code = await self._reap()
                raise WorkerDied(f"{op}: the worker is gone ({exc}; exit {code})") from None
            except WorkerDied:
                await self._reap()
                raise
            if reply.get("ok"):
                return reply.get("result")
            err = reply.get("error") or {}
            raise WorkerError(
                str(err.get("code") or "failed"),
                str(err.get("message") or ""),
                str(err.get("op") or op),
            )

    async def _reap(self) -> int | None:
        proc = self._proc
        code: int | None = None
        if proc is not None:
            with contextlib.suppress(Exception):
                code = await asyncio.wait_for(proc.wait(), 5)
        await self._kill()
        return code

    async def _read_reply(self, proc: asyncio.subprocess.Process, rid: int) -> dict[str, Any]:
        assert proc.stdout is not None
        while True:
            try:
                line = await proc.stdout.readline()
            except (ValueError, asyncio.LimitOverrunError) as exc:
                raise WorkerDied(f"unreadable reply: {exc}") from None
            if not line:
                code = await asyncio.wait_for(proc.wait(), 5)
                raise WorkerDied(f"the worker exited (code {code}) before it answered")
            try:
                reply = json.loads(line)
            except ValueError:
                raise WorkerDied(
                    f"the worker broke the protocol (stdout line: {line[:120]!r})"
                ) from None
            if isinstance(reply, dict) and reply.get("id") == rid:
                return reply
            # a reply to an earlier request (timed out and abandoned): skip it
