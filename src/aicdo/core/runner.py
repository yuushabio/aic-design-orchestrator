"""Subprocess runner with log capture, timeout and cancellation."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import signal
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from pathlib import Path
from typing import Any, NamedTuple

from pydantic import BaseModel

#: Where `run_tool` reports the commands it runs (the job's log); set by the engine around a job
#: and by the worker host around a call, so every backend's subprocesses are logged the same way.
tool_log: ContextVar[Callable[[str], None] | None] = ContextVar("aicdo_tool_log", default=None)


def _say(line: str) -> None:
    sink = tool_log.get()
    if sink is not None:
        sink(line)


class ToolResult(BaseModel):
    argv: list[str]
    returncode: int | None
    timed_out: bool = False
    cancelled: bool = False
    duration: float = 0.0
    log_path: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out and not self.cancelled


def _kill_group(proc: asyncio.subprocess.Process, sig: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, sig)


async def _terminate(proc: asyncio.subprocess.Process, grace: float = 1.0) -> None:
    if proc.returncode is not None:
        return
    _kill_group(proc, signal.SIGTERM)
    try:
        await asyncio.wait_for(proc.wait(), grace)
    except TimeoutError:
        _kill_group(proc, signal.SIGKILL)
        await proc.wait()


async def run_tool(
    argv: Sequence[str],
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float | None = None,
    log_path: str | Path | None = None,
    cancel_event: asyncio.Event | None = None,
) -> ToolResult:
    """Run a tool; stdout+stderr go to `log_path` (or are discarded)."""
    argv = list(argv)
    start = time.monotonic()
    _say(
        f"run: {' '.join(argv)} (cwd={cwd or '.'}, log={log_path or 'discarded'}"
        + (f", timeout={timeout:g}s" if timeout else "")
        + ")"
    )
    res = await _run_tool(argv, cwd, env, timeout, log_path, cancel_event, start)
    how = (
        "timed out" if res.timed_out else "cancelled" if res.cancelled else f"exit {res.returncode}"
    )
    _say(
        f"run done: {Path(argv[0]).name} {how} in {res.duration:.1f}s"
        + (f" ({res.error})" if res.error else "")
    )
    return res


async def _run_tool(
    argv: list[str],
    cwd: str | Path | None,
    env: Mapping[str, str] | None,
    timeout: float | None,
    log_path: str | Path | None,
    cancel_event: asyncio.Event | None,
    start: float,
) -> ToolResult:
    full_env = {**os.environ, **env} if env else None
    log_file = None
    if log_path:
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        log_file = open(log_path, "wb")  # noqa: SIM115
    sink = log_file if log_file else asyncio.subprocess.DEVNULL
    try:
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(cwd) if cwd else None,
                env=full_env,
                stdout=sink,
                stderr=asyncio.subprocess.STDOUT,
                stdin=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            return ToolResult(
                argv=argv,
                returncode=127,
                error=f"cannot start {argv[0]!r}: {exc}",
                log_path=str(log_path) if log_path else None,
            )
        waiter = asyncio.ensure_future(proc.wait())
        cancel_task = (
            asyncio.ensure_future(cancel_event.wait()) if cancel_event is not None else None
        )
        waits: set[asyncio.Future[Any]] = {waiter}
        if cancel_task:
            waits.add(cancel_task)
        timed_out = cancelled = False
        try:
            done, _ = await asyncio.wait(
                waits, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
            if waiter not in done:
                if cancel_task and cancel_task in done:
                    cancelled = True
                else:
                    timed_out = True
                await _terminate(proc)
        except asyncio.CancelledError:
            await _terminate(proc)
            raise
        finally:
            if cancel_task:
                cancel_task.cancel()
            waiter.cancel()
        return ToolResult(
            argv=argv,
            returncode=proc.returncode,
            timed_out=timed_out,
            cancelled=cancelled,
            duration=time.monotonic() - start,
            log_path=str(log_path) if log_path else None,
        )
    finally:
        if log_file:
            log_file.close()


class VersionProbe(NamedTuple):
    """Outcome of `probe_version_detail`: the version, or why there is none."""

    version: str | None
    reason: str = ""
    output: str = ""


def _tail(text: str, lines: int = 10) -> str:
    rows = [r for r in text.strip().splitlines() if r.strip()]
    return "\n".join(rows[-lines:])


async def probe_version_detail(
    binary: str,
    args: Sequence[str] = ("--version",),
    regex: str = r"(\d+(?:\.\d+)+)",
    timeout: float = 10.0,
) -> VersionProbe:
    """Run `binary args`; return the first regex match (group 1 if present) or the reason.

    Reasons: not found / not executable (with the path), the OSError text, a timeout after N s,
    a non-zero exit with the last ~10 output lines, or output without a version match.
    The probe runs in a throwaway directory: some tools (e.g. ALIGN) write logs into their cwd.
    """
    shown = " ".join([binary, *args])
    if os.sep in binary:
        p = Path(binary)
        if not p.exists():
            return VersionProbe(None, f"not found: {binary} does not exist")
        if p.is_dir():
            return VersionProbe(None, f"not executable: {binary} is a directory")
        if not os.access(binary, os.X_OK):
            return VersionProbe(None, f"not executable: {binary} (no exec permission; chmod +x)")
    with tempfile.TemporaryDirectory(prefix="aicdo-probe-") as scratch:
        try:
            proc = await asyncio.create_subprocess_exec(
                binary,
                *args,
                cwd=scratch,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                stdin=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            return VersionProbe(None, f"cannot run {binary!r}: {exc}")
        try:
            raw, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except TimeoutError:
            await _terminate(proc)
            return VersionProbe(None, f"`{shown}` timed out after {timeout:g} s")
    out = raw.decode(errors="replace")
    m = re.search(regex, out)
    if not m:
        if proc.returncode not in (0, None):
            tail = _tail(out)
            return VersionProbe(
                None,
                f"`{shown}` exited with code {proc.returncode}" + (f":\n{tail}" if tail else ""),
                out,
            )
        tail = _tail(out)
        return VersionProbe(
            None,
            f"`{shown}` printed no version (pattern {regex!r})" + (f":\n{tail}" if tail else ""),
            out,
        )
    return VersionProbe(m.group(1) if m.groups() else m.group(0), "", out)


async def probe_version(
    binary: str,
    args: Sequence[str] = ("--version",),
    regex: str = r"(\d+(?:\.\d+)+)",
    timeout: float = 10.0,
) -> str | None:
    """Like `probe_version_detail` but only the version (None on any failure)."""
    return (await probe_version_detail(binary, args, regex, timeout)).version
