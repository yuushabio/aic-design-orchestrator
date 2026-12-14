"""Run one bench case on a scratch design, so the real design is never touched.

Each case copies the design's PDK, top and netlist into a throw-away design, creates the cell,
places, optionally routes and verifies it there, and deletes the copy. Design constraints are not
copied: the cell is created from the netlist alone.
"""

from __future__ import annotations

import contextlib
import itertools
import time
from pathlib import Path
from typing import Any

from aicdo.cli.runtime import Runtime
from aicdo.core.algolist import UnknownAlgorithm, find_entry, request_of
from aicdo.core.jobs import Job, JobState
from aicdo.plugins.bench import BenchCase

_counter = itertools.count(1)


class BenchStageError(RuntimeError):
    pass


async def _stage(
    rt: Runtime,
    design: str,
    stage: str,
    action: str | None,
    backend: str | None,
    params: dict[str, Any],
) -> Job:
    job = await rt.stage_run(design, stage, action, backend, params)
    async for _ in rt.events(job.id):
        pass
    return await rt.job(job.id)


Resolved = dict[tuple[str, str], tuple[str, str]]


async def resolve_bench_ids(
    rt: Runtime, placers: list[str], routers: list[str], backend: str | None = None
) -> Resolved:
    """(stage, id) -> (backend, name to send) for the placer / router ids of a bench that are
    looked up in the Placing / Routing lists (`aicdo placers list`, `aicdo routers list`); a
    plugin runs on `backend` when one is given, else on its host."""
    out: Resolved = {}
    for stage, ids in (("placing", placers), ("routing", routers)):
        if not ids:
            continue
        entries = await rt.stage_algorithms(stage)
        for ref in ids:
            try:
                found = find_entry(entries, ref)
            except UnknownAlgorithm:
                continue  # not in the list: its cases fail with a clear row error
            if not found.available:
                raise BenchStageError(f"{found.id} is unavailable: {found.reason}")
            host, extra = request_of(found)
            out[(stage, ref)] = (
                backend if backend and found.kind == "plugin" else host,
                extra.get(found.field, ""),
            )
    return out


async def klayout_available(rt: Runtime) -> bool:
    """Is the klayout backend usable (so the DRC/LVS columns can be filled)?"""
    for info in await rt.backends(True):
        if info.name == "klayout":
            return bool(info.probe and info.probe.available)
    return False


def _run_dir(layout: dict[str, Any] | None) -> Path | None:
    """The native run directory behind a layout ref (a native run, or its routed GDS)."""
    if not layout:
        return None
    if layout.get("kind") == "native" and layout.get("run_dir"):
        return Path(layout["run_dir"])
    if layout.get("kind") == "gds" and layout.get("path"):
        cand = Path(layout["path"]).resolve().parent
        return cand if (cand / "problem.json").is_file() else None
    return None


def _why(job: Job) -> str:
    """Why a job failed: its error, else its first message."""
    msgs = (job.result or {}).get("messages") or []
    return job.error or (str(msgs[0]) if msgs else job.state.value)


async def verify_case(rt: Runtime, design: str, run_dir: Path | None) -> dict[str, Any]:
    """DRC and LVS (klayout) of the design's current layout: `drc_violations`, `lvs_match`."""
    out: dict[str, Any] = {"drc_violations": None, "lvs_match": None}
    errors: list[str] = []
    drc = await _stage(rt, design, "verification", "drc", "klayout", {})
    if drc.state == JobState.SUCCEEDED:
        out["drc_violations"] = (drc.result or {}).get("violations")
    else:
        errors.append(f"drc: {_why(drc)}")
    lvs_params: dict[str, Any] = {}
    if run_dir is not None:
        # the IHP LVS deck needs the run's M-card netlist, not X cards
        lvs_params["netlist_path"] = str(run_dir / "netlist_lvs.sp")
    lvs = await _stage(rt, design, "verification", "lvs", "klayout", lvs_params)
    if lvs.state == JobState.SUCCEEDED:
        out["lvs_match"] = (lvs.result or {}).get("match")
    else:
        errors.append(f"lvs: {_why(lvs)}")
    if errors:
        out["verify_error"] = "; ".join(errors)
    return out


async def run_case(
    rt: Runtime,
    case: BenchCase,
    backend: str | None,
    verify: bool,
    tag: str | None = None,
    resolved: Resolved | None = None,
) -> dict[str, Any]:
    """Metrics of one placer/router combination, computed on a scratch copy of the design.

    `resolved` (`resolve_bench_ids`) says which backend runs each placer / router; without it the
    names go to `backend` as given."""

    def pick(stage: str, ref: str | None) -> tuple[str | None, str | None]:
        if resolved is None:
            return backend, ref
        if (stage, ref or "") not in resolved:
            raise BenchStageError(
                f"no {stage} algorithm {ref!r} (aicdo placers list / aicdo routers list)"
            )
        return resolved[(stage, ref or "")]

    src = await rt.design_get(case.design)
    text = await rt.design_netlist(case.design)
    if not text:
        raise BenchStageError(f"design {case.design!r} has no netlist")
    stamp = tag or time.strftime("%y%m%d%H%M%S")
    scratch = f"bench-{stamp}-{next(_counter)}"
    await rt.design_new(scratch, src.pdk, src.top, text)
    try:
        metrics: dict[str, Any] = {}
        pb, pname = pick("placing", case.placer)
        steps: list[tuple[str, str | None, dict[str, Any]]] = [
            ("cell", pb, {}),  # the cell is made by the backend that places it
            ("placing", pb, {"placer": pname, "options": case.placer_options}),
        ]
        if case.router:
            rb, rname = pick("routing", case.router)
            steps.append(("routing", rb, {"router": rname, "options": case.router_options}))
        run_dir: Path | None = None
        for stage, sbackend, params in steps:
            job = await _stage(rt, scratch, stage, None, sbackend, params)
            if job.state != JobState.SUCCEEDED:
                raise BenchStageError(f"{stage}: {_why(job)}")
            res = job.result or {}
            run_dir = _run_dir(res.get("layout")) or run_dir
            if stage != "cell":
                metrics.update(res.get("metrics") or {})
        if verify and case.router:
            metrics.update(await verify_case(rt, scratch, run_dir))
        return metrics
    finally:
        with contextlib.suppress(Exception):
            await rt.design_delete(scratch)
