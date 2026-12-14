from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from aicdo.core.runner import probe_version, run_tool


async def test_success_and_log(tmp_path: Path) -> None:
    log = tmp_path / "l" / "out.log"
    r = await run_tool(
        [sys.executable, "-c", "print('hi'); import sys; print('err', file=sys.stderr)"],
        cwd=tmp_path,
        log_path=log,
    )
    assert r.ok and r.returncode == 0
    text = log.read_text()
    assert "hi" in text and "err" in text


async def test_nonzero(tmp_path: Path) -> None:
    r = await run_tool([sys.executable, "-c", "raise SystemExit(3)"])
    assert not r.ok and r.returncode == 3


async def test_missing_binary() -> None:
    r = await run_tool(["/nonexistent/tool"])
    assert r.returncode == 127 and r.error


async def test_timeout() -> None:
    r = await run_tool([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5)
    assert r.timed_out and not r.ok and r.duration < 10


async def test_cancel() -> None:
    ev = asyncio.Event()
    task = asyncio.create_task(
        run_tool([sys.executable, "-c", "import time; time.sleep(30)"], cancel_event=ev)
    )
    await asyncio.sleep(0.3)
    ev.set()
    r = await asyncio.wait_for(task, 10)
    assert r.cancelled and not r.ok


async def test_probe_version() -> None:
    v = await probe_version(sys.executable, ["--version"])
    assert v and v[0].isdigit()
    assert await probe_version("/nonexistent/tool") is None
    assert await probe_version(sys.executable, ["--version"], r"zzz(\d)") is None
