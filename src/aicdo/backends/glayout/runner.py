"""Running gLayout: one worker process per call, in gLayout's own venv.

gLayout (Python 3.10/3.11, gdsfactory 7.7, numpy 1.24) cannot be imported into aicdo's
interpreter, and aicdo is not installed in gLayout's venv, so the call crosses a process
boundary with JSON files: `worker.py <command> request.json result.json` is run with the venv's
Python (`run_tool`, so the call is logged to the job, cancellable and has a timeout). The same
shape as BAG's `run_bag.sh` and MAGICAL's py3.8 worker, without the JSON-RPC loop: a call draws
every cell it needs in one process, so the import cost (a few seconds) is paid once.

`WorkerRunner` is the seam the unit tests replace with a fake worker.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable
from pathlib import Path
from typing import Any, Protocol

from aicdo.core.runner import run_tool

WORKER = Path(__file__).resolve().with_name("worker.py")
DEFAULT_TIMEOUT = 900.0


class GLayoutError(Exception):
    """gLayout failed or cannot be run (a message for the user)."""


class WorkerRunner(Protocol):
    """`await runner(python, command, request, work, **options) -> result dict` (the worker's
    JSON result, `ok` true). Raises `GLayoutError` when the worker cannot run, crashes, writes no
    result or reports `ok: false`."""

    def __call__(
        self,
        python: str,
        command: str,
        request: dict[str, Any],
        work: Path,
        *,
        env: dict[str, str] | None = ...,
        timeout: float | None = ...,
        cancel_event: Any = ...,
    ) -> Awaitable[dict[str, Any]]: ...


def tail(text: str, n: int = 5) -> str:
    return " | ".join(text.strip().splitlines()[-n:])


async def run_worker(
    python: str,
    command: str,
    request: dict[str, Any],
    work: Path,
    *,
    env: dict[str, str] | None = None,
    timeout: float | None = DEFAULT_TIMEOUT,
    cancel_event: Any = None,
) -> dict[str, Any]:
    """Run the worker script with gLayout's Python and return its result."""
    work.mkdir(parents=True, exist_ok=True)
    req = work / f"glayout_{command}.request.json"
    res = work / f"glayout_{command}.result.json"
    log = work / f"glayout_{command}.log"
    req.write_text(json.dumps(request))
    res.unlink(missing_ok=True)
    full_env = {"MPLBACKEND": "Agg", "PYTHONPATH": "", "PYTHONNOUSERSITE": "1", **(env or {})}
    out = await run_tool(
        [python, str(WORKER), command, str(req), str(res)],
        cwd=work,
        env=full_env,
        timeout=timeout,
        log_path=log,
        cancel_event=cancel_event,
    )
    text = log.read_text(errors="replace") if log.is_file() else ""
    if out.cancelled:
        raise GLayoutError("gLayout cancelled")
    if out.timed_out:
        raise GLayoutError(f"gLayout {command} timed out after {timeout:g} s")
    if out.error:
        raise GLayoutError(out.error)
    if not res.is_file():
        raise GLayoutError(
            f"gLayout {command} exited with {out.returncode} and wrote no result: {tail(text)}"
        )
    try:
        data = json.loads(res.read_text())
    except ValueError as exc:
        raise GLayoutError(
            f"gLayout {command} wrote an unreadable result ({exc}): {tail(text)}"
        ) from exc
    if not data.get("ok"):
        raise GLayoutError(f"gLayout {command} failed: {data.get('error') or tail(text)}")
    return data  # type: ignore[no-any-return]
