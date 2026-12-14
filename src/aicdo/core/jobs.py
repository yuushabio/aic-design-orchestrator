"""Asyncio job manager with SQLite persistence and event streaming."""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import sqlite3
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from aicdo.ir.backendname import BackendName


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in (JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED)


def _now() -> str:
    return datetime.now(UTC).isoformat()


class JobEvent(BaseModel):
    seq: int
    ts: str
    kind: str  # "state" | "progress" | "log"
    data: dict[str, Any] = Field(default_factory=dict)


class Job(BaseModel):
    id: str
    op: str
    backend: BackendName
    request: dict[str, Any]
    state: JobState = JobState.QUEUED
    run_dir: str
    events: list[JobEvent] = Field(default_factory=list)
    result: dict[str, Any] | None = None
    error: str | None = None
    created_at: str = Field(default_factory=_now)
    started_at: str | None = None
    finished_at: str | None = None

    @property
    def log_lines(self) -> list[str]:
        return [str(e.data.get("line", "")) for e in self.events if e.kind == "log"]

    @property
    def progress_events(self) -> list[JobEvent]:
        return [e for e in self.events if e.kind == "progress"]


class JobContext:
    """Handle given to the executor to report progress and observe cancellation."""

    def __init__(self, manager: JobManager, job: Job, cancel_event: asyncio.Event) -> None:
        self._m = manager
        self.job = job
        self.run_dir = Path(job.run_dir)
        self.cancel_event = cancel_event
        #: values to blank out of every log line (set by the engine from the backend settings)
        self.secrets: list[str] = []
        #: warning lines logged so far (listed again at the end of the log)
        self.warnings: list[str] = []

    def progress(self, fraction: float, message: str = "") -> None:
        self._m._emit(self.job, "progress", {"fraction": fraction, "message": message})

    def event(self, kind: str, data: dict[str, Any]) -> None:
        """Emit a custom event (e.g. ``child`` for flow jobs)."""
        self._m._emit(self.job, kind, data)

    def log(self, line: str) -> None:
        from aicdo.core.joblog import is_warning, redact

        line = redact(line, self.secrets)
        if is_warning(line) and line not in self.warnings:
            self.warnings.append(line)
        self._m._emit(self.job, "log", {"line": line})
        with open(self.run_dir / "job.log", "a") as f:
            f.write(line + "\n")


Executor = Callable[[JobContext], Awaitable[dict[str, Any]]]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, seq INTEGER, op TEXT, backend TEXT, request TEXT, state TEXT,
  run_dir TEXT, events TEXT, result TEXT, error TEXT,
  created_at TEXT, started_at TEXT, finished_at TEXT
)"""


class JobManager:
    def __init__(self, project_root: Path, max_concurrent: int = 4) -> None:
        self.state_dir = Path(project_root) / ".aicdo"
        self.runs_dir = self.state_dir / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.state_dir / "jobs.db"
        self._db = sqlite3.connect(self.db_path, check_same_thread=False)
        self._db.execute(_SCHEMA)
        self._db.commit()
        self._sem = asyncio.Semaphore(max_concurrent)
        self._jobs: dict[str, Job] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._cancel: dict[str, asyncio.Event] = {}
        self._conds: dict[str, asyncio.Condition] = {}
        self._counter = 0
        self._load()

    # -- persistence -------------------------------------------------------
    _COLUMNS = (
        "SELECT id, seq, op, backend, request, state, run_dir, events, result, error, "
        "created_at, started_at, finished_at FROM jobs"
    )

    def sync(self) -> None:
        """Pick up jobs other processes (a CLI run next to `aicdo serve`) wrote to the database.

        Jobs this manager runs itself are authoritative in memory and never overwritten. A finished
        job whose row is gone (deleted by another process) is dropped.
        """
        rows = self._db.execute(f"{self._COLUMNS} ORDER BY seq").fetchall()
        seen = {r[0] for r in rows}
        gone = [k for k, j in self._jobs.items() if k not in seen and j.state.terminal]
        for job_id in gone:
            self._forget(job_id)
        for r in rows:
            mine = r[0] in self._tasks
            known = self._jobs.get(r[0])
            if mine or (known is not None and known.state.terminal):
                continue
            self._jobs[r[0]] = self._row_job(r)
            self._counter = max(self._counter, r[1])

    def _forget(self, job_id: str) -> None:
        self._jobs.pop(job_id, None)
        self._conds.pop(job_id, None)
        self._cancel.pop(job_id, None)
        self._tasks.pop(job_id, None)

    @staticmethod
    def _row_job(r: Any) -> Job:
        return Job(
            id=r[0],
            op=r[2],
            backend=r[3],
            request=json.loads(r[4]),
            state=JobState(r[5]),
            run_dir=r[6],
            events=[JobEvent.model_validate(e) for e in json.loads(r[7] or "[]")],
            result=json.loads(r[8]) if r[8] else None,
            error=r[9],
            created_at=r[10],
            started_at=r[11],
            finished_at=r[12],
        )

    def _load(self) -> None:
        rows = self._db.execute(f"{self._COLUMNS} ORDER BY seq").fetchall()
        for r in rows:
            job = Job(
                id=r[0],
                op=r[2],
                backend=r[3],
                request=json.loads(r[4]),
                state=JobState(r[5]),
                run_dir=r[6],
                events=[JobEvent.model_validate(e) for e in json.loads(r[7] or "[]")],
                result=json.loads(r[8]) if r[8] else None,
                error=r[9],
                created_at=r[10],
                started_at=r[11],
                finished_at=r[12],
            )
            self._counter = max(self._counter, r[1])
            if not job.state.terminal:
                job.state = JobState.FAILED
                job.error = "interrupted: manager restarted"
                job.finished_at = _now()
                self._persist(job, r[1])
            self._jobs[job.id] = job

    def _persist(self, job: Job, seq: int | None = None) -> None:
        if seq is None:
            row = self._db.execute("SELECT seq FROM jobs WHERE id=?", (job.id,)).fetchone()
            seq = row[0] if row else self._counter
        self._db.execute(
            "INSERT OR REPLACE INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                job.id,
                seq,
                job.op,
                job.backend,
                json.dumps(job.request),
                job.state.value,
                job.run_dir,
                json.dumps([e.model_dump() for e in job.events]),
                json.dumps(job.result) if job.result is not None else None,
                job.error,
                job.created_at,
                job.started_at,
                job.finished_at,
            ),
        )
        self._db.commit()

    # -- events ---------------------------------------------------------------
    def _emit(self, job: Job, kind: str, data: dict[str, Any]) -> None:
        job.events.append(JobEvent(seq=len(job.events), ts=_now(), kind=kind, data=data))
        cond = self._conds.get(job.id)
        if cond is not None:
            asyncio.get_running_loop().create_task(self._notify(cond))

    @staticmethod
    async def _notify(cond: asyncio.Condition) -> None:
        async with cond:
            cond.notify_all()

    def _set_state(self, job: Job, state: JobState) -> None:
        job.state = state
        now = _now()
        if state == JobState.RUNNING:
            job.started_at = now
        if state.terminal:
            job.finished_at = now
        self._emit(job, "state", {"state": state.value})
        self._persist(job)

    async def subscribe(self, job_id: str, from_seq: int = 0) -> AsyncIterator[JobEvent]:
        """Yield events from `from_seq` (replaying history) until the job is terminal."""
        job = self.get(job_id)
        cond = self._conds.setdefault(job_id, asyncio.Condition())
        idx = from_seq
        while True:
            while idx < len(job.events):
                yield job.events[idx]
                idx += 1
            if job.state.terminal:
                return
            async with cond:
                if idx >= len(job.events) and not job.state.terminal:
                    await cond.wait()

    # -- public API ------------------------------------------------------------
    def get(self, job_id: str) -> Job:
        job = self._jobs.get(job_id)
        if job is None or (job_id not in self._tasks and not job.state.terminal):
            self.sync()  # may be another process's job
            job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(f"unknown job {job_id!r}")
        return job

    def list(self, state: JobState | None = None) -> list[Job]:
        self.sync()
        jobs = list(self._jobs.values())
        return [j for j in jobs if state is None or j.state == state]

    def submit(
        self,
        op: str,
        backend: str,
        request: dict[str, Any],
        executor: Executor,
        use_slot: bool = True,
    ) -> Job:
        """Queue a job. Must be called from within the running event loop.

        Jobs that only orchestrate other jobs (flows) pass ``use_slot=False`` so they never
        hold one of the concurrency slots their children need.
        """
        row = self._db.execute("SELECT MAX(seq) FROM jobs").fetchone()
        self._counter = max(self._counter, row[0] or 0) + 1
        job_id = f"{self._counter:05d}-{uuid.uuid4().hex[:6]}"
        run_dir = self.runs_dir / job_id
        run_dir.mkdir(parents=True, exist_ok=True)
        job = Job(id=job_id, op=op, backend=backend, request=request, run_dir=str(run_dir))
        self._jobs[job_id] = job
        self._conds[job_id] = asyncio.Condition()
        self._cancel[job_id] = asyncio.Event()
        self._emit(job, "state", {"state": job.state.value})
        self._persist(job, self._counter)
        task = asyncio.get_running_loop().create_task(self._run(job, executor, use_slot))
        task.add_done_callback(lambda _t: self._finalize_cancelled(job))
        self._tasks[job_id] = task
        return job

    def _finalize_cancelled(self, job: Job) -> None:
        # A task cancelled before its first step never runs the handlers in _run.
        if not job.state.terminal:
            self._set_state(job, JobState.CANCELLED)

    async def _run(self, job: Job, executor: Executor, use_slot: bool = True) -> None:
        cancel = self._cancel[job.id]
        try:
            async with self._sem if use_slot else contextlib.nullcontext():
                if cancel.is_set():
                    raise asyncio.CancelledError
                self._set_state(job, JobState.RUNNING)
                result = await executor(JobContext(self, job, cancel))
                job.result = result
                ok = result.get("ok", True)
                self._set_state(job, JobState.SUCCEEDED if ok else JobState.FAILED)
        except asyncio.CancelledError:
            self._set_state(job, JobState.CANCELLED)
        except Exception as exc:
            job.error = f"{type(exc).__name__}: {exc}"
            self._set_state(job, JobState.FAILED)
        finally:
            cond = self._conds.get(job.id)
            if cond is not None:
                async with cond:
                    cond.notify_all()

    async def wait(self, job_id: str) -> Job:
        task = self._tasks.get(job_id)
        if task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(task)
        return self.get(job_id)

    def cancel(self, job_id: str) -> bool:
        """Request cancellation. Returns False if the job is already finished."""
        job = self.get(job_id)
        if job.state.terminal:
            return False
        self._cancel[job_id].set()
        task = self._tasks.get(job_id)
        if task is not None:
            task.cancel()
        return True

    def run_dir_size(self, job_id: str) -> int:
        """Bytes the job's run directory holds (0 when it is gone)."""
        root = Path(self.get(job_id).run_dir)
        if not root.is_dir():
            return 0
        total = 0
        for p in root.rglob("*"):
            with contextlib.suppress(OSError):
                if p.is_file() and not p.is_symlink():
                    total += p.stat().st_size
        return total

    def delete(self, job_id: str) -> int:
        """Remove a finished job: its database row and its run directory. Returns the bytes freed.

        Raises `KeyError` for an unknown job and `ValueError` for one still queued or running. A
        run directory outside this project's runs folder is left alone (only the row goes).
        """
        job = self.get(job_id)
        if not job.state.terminal:
            raise ValueError(f"job {job_id} is {job.state.value}; cancel it first")
        freed = self.run_dir_size(job_id)
        run_dir = Path(job.run_dir)
        runs = self.runs_dir.resolve()
        if (
            run_dir.is_dir()
            and run_dir.resolve().is_relative_to(runs)
            and run_dir.resolve() != runs
        ):
            shutil.rmtree(run_dir, ignore_errors=True)
        else:
            freed = 0
        self._db.execute("DELETE FROM jobs WHERE id=?", (job_id,))
        self._db.commit()
        self._forget(job_id)
        return freed

    def close(self) -> None:
        for t in self._tasks.values():
            t.cancel()
        self._db.close()
