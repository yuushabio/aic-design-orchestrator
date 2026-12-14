"""Deleting jobs: filters, the in-use protection and a dry run.

A job is deleted with its database row and its run directory (``.aicdo/runs/<id>/``). Run
directories hold files live state points to (a design's current layout, its device library, the
placement a later run routed, a saved GDS), so `in_use_jobs` computes, from every design's state,
the jobs that must stay, and `clear_jobs` never deletes one of them: it reports them as skipped
with the reason. Queued and running jobs are never deleted either.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, field_validator

from aicdo.core.jobs import Job, JobState

if TYPE_CHECKING:
    from aicdo.core.design import Design
    from aicdo.core.engine import Engine

TERMINAL = (JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED)


class JobInUse(Exception):
    """The job cannot be deleted: live state points at it (the message says what)."""


class JobFilter(BaseModel):
    """Which finished jobs to delete; every given field must match (none: all finished jobs)."""

    ids: list[str] | None = Field(None, description="Only these job ids")
    design: str | None = Field(
        None,
        description="Jobs of this design (tagged `_stage.design`, or a flow parent of it); when "
        "the design exists only jobs created after it count, so an earlier design of the same "
        "name is not touched",
    )
    stage: str | None = Field(None, description="Jobs of this stage (cell, placing, ...)")
    action: str | None = Field(None, description="Jobs of this stage action")
    states: list[JobState] | None = Field(
        None, description="Only these finished states (default: succeeded, failed and cancelled)"
    )
    older_than: str | None = Field(
        None, description="Only jobs created before this ISO 8601 timestamp (UTC when naive)"
    )

    @field_validator("older_than")
    @classmethod
    def _iso(cls, v: str | None) -> str | None:
        if v is not None:
            try:
                _when(v)
            except ValueError:
                raise ValueError(f"older_than: {v!r} is not an ISO 8601 timestamp") from None
        return v


class SkippedJob(BaseModel):
    id: str
    reason: str


class CleanupReport(BaseModel):
    dry_run: bool
    deleted: list[str] = Field(default_factory=list, description="Deleted (or would be) jobs")
    skipped: list[SkippedJob] = Field(default_factory=list, description="Kept jobs, with why")
    bytes: int = Field(0, description="Run directory bytes freed (or that would be)")


# ---------------------------------------------------------------- what a job is of


def _tag(job: Job) -> dict[str, Any]:
    t = job.request.get("_stage")
    return t if isinstance(t, dict) else {}


def _str(v: Any) -> str | None:
    return v if isinstance(v, str) and v else None


def job_design(job: Job) -> str | None:
    """The design a job ran for: its stage tag, else (flow parents) the request's `design`."""
    return _str(_tag(job).get("design")) or _str(job.request.get("design"))


def job_stage(job: Job) -> str | None:
    return _str(_tag(job).get("stage")) or _str(job.request.get("stage"))


def job_action(job: Job) -> str | None:
    return _str(_tag(job).get("action")) or _str(job.request.get("action"))


def _strings(value: Any) -> Iterator[str]:
    """Every string inside a JSON-like value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list | tuple):
        for v in value:
            yield from _strings(v)


def _children(job: Job) -> list[str]:
    """Jobs a flow parent started (its `child` events)."""
    return [
        str(e.data["job"])
        for e in job.events
        if e.kind == "child" and isinstance(e.data.get("job"), str)
    ]


# ---------------------------------------------------------------- in-use protection


def in_use_jobs(eng: Engine, designs: list[Design] | None = None) -> dict[str, str]:
    """Job id -> why it must stay, computed from every design's state.

    A job is in use when a design points at it or at a file in its run directory: the current
    layout (its GDS, run directory, preview GDS or device library), a stage's last job, a stage's
    placement source or recorded outputs, any other referenced file, and the placement or fallback
    files (`placement_path`, `fallback_*`) the design's last jobs took from other jobs, which a
    rerun or a lost-canvas rebuild reads again. A flow parent stays while one of its children is
    in use.
    """
    jobs = {j.id: j for j in eng.jobs.list()}
    runs = eng.jobs.runs_dir.resolve()
    out: dict[str, str] = {}

    def job_of_path(p: str) -> str | None:
        if not p or "/" not in p and "\\" not in p:
            return None
        try:
            rel = Path(p).resolve().relative_to(runs)
        except (ValueError, OSError):
            return None
        return rel.parts[0] if rel.parts and rel.parts[0] in jobs else None

    def claim(job_id: str | None, reason: str) -> None:
        if job_id and job_id in jobs and job_id not in out:
            out[job_id] = reason

    for d in designs if designs is not None else eng.designs.list_designs():
        who = f"in use by design {d.name}"
        lay = d.layout
        if lay is not None:
            for field in ("path", "run_dir", "preview_path", "device_lib"):
                v = getattr(lay, field)
                if isinstance(v, str):
                    claim(job_of_path(v), f"{who}: current layout ({field})")
        for sid, st in d.stages.items():
            claim(st.last_job, f"{who}: last {sid} job")
            pf = st.params.get("placement_from")
            if isinstance(pf, str) and pf and pf != "current":
                claim(pf, f"{who}: placement source of {sid}")
            for a in st.outputs:
                claim(job_of_path(a.path), f"{who}: output of {sid}")
        for s in _strings(d.model_dump(mode="json")):
            claim(job_of_path(s), f"{who}: referenced file")
        for sid, st in d.stages.items():
            j = jobs.get(st.last_job or "")
            if j is None:
                continue
            for key, v in j.request.items():
                if key == "placement_path" or key.startswith("fallback_"):
                    for s in _strings(v):
                        jid = job_of_path(s)
                        if jid and jid != j.id:
                            claim(jid, f"{who}: {key} of the last {sid} job")

    parent_of = {c: j.id for j in jobs.values() for c in _children(j)}
    changed = True
    while changed:  # a parent of a parent (flow -> stage.run -> op) stays too
        changed = False
        for child, parent in parent_of.items():
            if child in out and parent not in out:
                out[parent] = f"parent flow of in-use job {child}"
                changed = True
    return out


# ---------------------------------------------------------------- deleting


def _when(iso: str | None) -> datetime | None:
    if not iso:
        return None
    t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _matches(job: Job, f: JobFilter, designs: dict[str, Design], before: datetime | None) -> bool:
    """The filter's identity fields (not the state: non-terminal matches are reported as kept)."""
    if f.ids is not None and job.id not in f.ids:
        return False
    if f.design is not None:
        if job_design(job) != f.design:
            return False
        d = designs.get(f.design)
        if d is not None and (job.created_at or "") < (d.created_at or ""):
            return False
    if f.stage is not None and job_stage(job) != f.stage:
        return False
    if f.action is not None and job_action(job) != f.action:
        return False
    if before is not None:
        try:
            created = _when(job.created_at)
        except ValueError:
            return False
        if created is None or created >= before:
            return False
    return True


def clear_jobs(eng: Engine, filt: JobFilter | None = None, dry_run: bool = False) -> CleanupReport:
    """Delete the finished jobs the filter selects, except the ones in use; or just report them.

    Unknown ids are skipped ("unknown job"); queued and running jobs are kept ("still running").
    """
    f = filt or JobFilter()
    designs = {d.name: d for d in eng.designs.list_designs()}
    in_use = in_use_jobs(eng, list(designs.values()))
    before = _when(f.older_than)
    states = tuple(f.states) if f.states else TERMINAL
    report = CleanupReport(dry_run=dry_run)
    jobs = eng.jobs.list()
    known = {j.id for j in jobs}
    for jid in f.ids or []:
        if jid not in known:
            report.skipped.append(SkippedJob(id=jid, reason="unknown job"))
    for job in sorted(jobs, key=lambda j: j.id):
        if not _matches(job, f, designs, before):
            continue
        if not job.state.terminal:
            report.skipped.append(SkippedJob(id=job.id, reason=f"still {job.state.value}"))
            continue
        if job.state not in states:
            continue
        if (why := in_use.get(job.id)) is not None:
            report.skipped.append(SkippedJob(id=job.id, reason=why))
            continue
        report.deleted.append(job.id)
        report.bytes += eng.jobs.run_dir_size(job.id) if dry_run else eng.jobs.delete(job.id)
    return report


def delete_job(eng: Engine, job_id: str) -> int:
    """Delete one finished job that is not in use; returns the bytes freed.

    Raises `KeyError` for an unknown job and `JobInUse` (with the reason) for a job that must stay.
    """
    eng.jobs.get(job_id)  # KeyError when unknown
    report = clear_jobs(eng, JobFilter(ids=[job_id]))
    if report.skipped:
        raise JobInUse(f"job {job_id} was not deleted: {report.skipped[0].reason}")
    return report.bytes
