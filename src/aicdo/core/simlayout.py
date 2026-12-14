"""Simulating a layout: extract a netlist from it, then run `sim.run` on the extracted netlist.

The Simulation stage can simulate the design's netlist (the Netlist stage's) or any SPICE file as
usual. This module adds the *layout* source: a layout produced by an earlier stage (Cell creation,
Placing, Routing, or any render of those) is extracted first,

- *devices only*: `verify.lvs` writes the extracted netlist next to its report, or
- *with parasitics*: `verify.pex` of a backend that has it,

and the same testbench then runs on that netlist. Extraction and simulation are jobs of one parent
`stage.run` job, so the extracted netlist stays an artifact of the run.

A layout that lives in a session (an editor canvas) has no file to extract. A backend whose
`sim.run` declares the capability feature `post_layout_options` can simulate its own canvas after
extraction (one job, the feature maps each extraction mode to request options). Any other session
layout is exported to GDS first, like every other stage that needs a file.

Backends are picked by capability: `extracts_netlist` on `verify.lvs`, the op `verify.pex`, and
`post_layout_options` on `sim.run`. Nothing here names a backend.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from aicdo.core.jobs import Job, JobContext, JobState
from aicdo.core.renders import STAGE_OPS, _job_layout
from aicdo.core.stages import (
    StageError,
    build_request,
    effective_pdk,
    get_stage,
    layout_path_of,
)
from aicdo.ir.backendname import BackendName
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist_convert import from_lvs_cards
from aicdo.pdks import load_pdk
from aicdo.pdks.model import pdk_roots_of

if TYPE_CHECKING:
    from aicdo.core.design import Design
    from aicdo.core.engine import Engine

Mode = Literal["devices", "parasitics"]
MODES: tuple[Mode, ...] = ("devices", "parasitics")
_MODE_OP: dict[str, str] = {"devices": "verify.lvs", "parasitics": "verify.pex"}


class ExtractBackend(BaseModel):
    backend: BackendName
    ok: bool
    reason: str
    via: Literal["extract", "session"] = Field(
        "extract",
        description="extract: a separate extraction job on the layout file; session: the "
        "backend that owns the canvas simulates it after its own extraction (one job)",
    )


class ExtractChoice(BaseModel):
    mode: Mode
    label: str
    ok: bool
    reason: str = Field(description="Why it can run, or why it is greyed out")
    backends: list[ExtractBackend] = Field(default_factory=list)


class SimSources(BaseModel):
    """What the Simulation stage can simulate for a layout source."""

    design: str
    job: str | None = None
    layout: LayoutRef | None = None
    choices: list[ExtractChoice]


class SimLayoutBody(BaseModel):
    job: str | None = Field(
        None, description="Render job whose layout is simulated; null = current"
    )
    mode: Mode = "devices"
    extract_backend: BackendName | None = Field(
        None, description="Backend that extracts (default: first)"
    )
    backend: BackendName | None = Field(None, description="Simulator backend (default: chosen)")
    params: dict[str, Any] = Field(
        default_factory=dict, description="sim.run params: analyses, sources, measures, ..."
    )


# ---------------------------------------------------------------- pure helpers


def extracted_netlist(result: dict[str, Any] | None) -> str | None:
    """Path of the extracted SPICE netlist among a job result's artifacts, or None."""
    for art in (result or {}).get("artifacts") or []:
        if art.get("kind") == "spice" and art.get("path"):
            return str(art["path"])
    return None


_SUBCKT = re.compile(r"^\s*\.subckt\s+(\S+)", re.IGNORECASE | re.MULTILINE)


def extracted_top(text: str, design_top: str | None, cell: str | None) -> str | None:
    """The subcircuit of an extracted netlist to simulate: the design top when it is there, else
    the layout cell, else the only subcircuit, else None (flat netlist or ambiguous)."""
    names: list[str] = _SUBCKT.findall(text)
    lower = {n.lower(): n for n in names}
    for want in (design_top, cell):
        if want and want.lower() in lower:
            return lower[want.lower()]
    return names[0] if len(names) == 1 else None


def merge_options(params: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    """`params` with `extra` merged into its `options` (extra wins)."""
    out = dict(params)
    out["options"] = {**(params.get("options") or {}), **extra}
    return out


def session_options(feature: Any, mode: str) -> dict[str, Any] | None:
    """The request options a `post_layout_options` feature gives for an extraction mode."""
    if not isinstance(feature, dict):
        return None
    opts = feature.get(mode)
    return dict(opts) if isinstance(opts, dict) else None


# ---------------------------------------------------------------- what is possible


def source_ref(eng: Engine, design: Design, job: str | None) -> LayoutRef:
    """The layout a render job made (job None: the design's current layout)."""
    if job is None:
        if design.layout is None:
            raise StageError("the design has no layout yet: run Cell creation first")
        return design.layout
    try:
        j = eng.jobs.get(job)
    except KeyError:
        raise StageError(f"unknown job {job!r}") from None
    ops = {op for group in STAGE_OPS.values() for op in group}
    tag = (j.request.get("_stage") or {}) if isinstance(j.request, dict) else {}
    if j.op not in ops or j.state != JobState.SUCCEEDED or tag.get("design") != design.name:
        raise StageError(f"job {job} is not a finished layout job of design {design.name!r}")
    ref = _job_layout(j)
    if ref is None:
        raise StageError(f"job {job} left no layout to simulate")
    return ref


async def _extractors(
    eng: Engine, design: Design, mode: Mode, ref: LayoutRef
) -> list[ExtractBackend]:
    op = _MODE_OP[mode]
    pdk = effective_pdk(eng, design, op, None)
    out: list[ExtractBackend] = []
    for name in eng.registry.names():
        try:
            b = await eng.get_backend(name)
        except Exception as exc:
            out.append(ExtractBackend(backend=name, ok=False, reason=f"failed to load: {exc}"))
            continue
        caps = b.capabilities()
        if ref.kind == "session" and ref.backend == name:
            sim = caps.get("sim.run")
            if sim is not None and session_options(sim.features.get("post_layout_options"), mode):
                pr = await eng.probe_backend(name)
                ok = pr.available
                reason = (
                    f"simulates its own canvas {ref.canvas} after extraction"
                    if ok
                    else "unavailable (tool not found)"
                )
                out.append(ExtractBackend(backend=name, ok=ok, reason=reason, via="session"))
                continue
        cap = caps.get(op)
        if cap is None or not b.supports(op):
            continue
        if mode == "devices" and not cap.features.get("extracts_netlist"):
            continue
        if (why := b.pdk_support(op, pdk)) is not None:
            out.append(ExtractBackend(backend=name, ok=False, reason=why))
            continue
        pr = await eng.probe_backend(name)
        if not pr.available:
            why = pr.details.get("error") or pr.details.get("reason") or "tool not found"
            out.append(ExtractBackend(backend=name, ok=False, reason=f"unavailable ({why})"))
            continue
        out.append(
            ExtractBackend(backend=name, ok=True, reason="extracts a netlist from the layout")
        )
    return out


async def sim_sources(eng: Engine, design: Design, job: str | None = None) -> SimSources:
    """The extraction choices for a layout source, each with the backends that can do it or the
    reason it is greyed out."""
    try:
        ref = source_ref(eng, design, job)
    except StageError as exc:
        why = str(exc)
        return SimSources(
            design=design.name,
            job=job,
            choices=[ExtractChoice(mode=m, label=_label(m), ok=False, reason=why) for m in MODES],
        )
    choices: list[ExtractChoice] = []
    for mode in MODES:
        backends = await _extractors(eng, design, mode, ref)
        usable = [b for b in backends if b.ok]
        if usable:
            reason = f"extracted by {usable[0].backend}" + (
                f" (or {', '.join(b.backend for b in usable[1:])})" if len(usable) > 1 else ""
            )
        elif backends:
            reason = "; ".join(f"{b.backend}: {b.reason}" for b in backends)
        elif mode == "parasitics":
            reason = "no available backend extracts parasitics (verify.pex)"
        else:
            reason = "no available backend extracts a netlist from a layout"
        if usable and ref.kind != "session" and layout_path_of(ref) is None:
            usable, reason = [], "this layout has no GDS to extract from"
        choices.append(
            ExtractChoice(
                mode=mode, label=_label(mode), ok=bool(usable), reason=reason, backends=backends
            )
        )
    return SimSources(design=design.name, job=job, layout=ref, choices=choices)


def _label(mode: str) -> str:
    return "Devices only" if mode == "devices" else "With parasitics"


# ---------------------------------------------------------------- running


async def run_layout_sim(eng: Engine, design_name: str, body: SimLayoutBody) -> Job:
    """Start the chain for a layout source; returns the parent job (op `stage.run`)."""
    design = eng.designs.get(design_name)
    if eng.designs.netlist_path(design) is None:
        raise StageError("the design has no netlist: extraction compares the layout against it")
    ref = source_ref(eng, design, body.job)
    sources = await sim_sources(eng, design, body.job)
    choice = next(c for c in sources.choices if c.mode == body.mode)
    usable = [b for b in choice.backends if b.ok]
    if body.extract_backend:
        picked = next((b for b in choice.backends if b.backend == body.extract_backend), None)
        if picked is None or not picked.ok:
            why = picked.reason if picked else "it cannot extract this layout"
            raise StageError(f"extraction by {body.extract_backend} is not possible: {why}")
        usable = [picked]
    if not usable:
        raise StageError(f"{choice.label}: {choice.reason}")
    use = usable[0]
    flow = eng.flow

    async def execute(jc: JobContext) -> dict[str, Any]:
        notes: list[str] = []
        artifacts: list[dict[str, Any]] = []
        try:
            params = dict(body.params)
            sim_backend = body.backend
            if use.via == "session":
                # the owner of the canvas extracts and simulates in one job
                caps = (await eng.get_backend(use.backend)).capabilities()["sim.run"]
                opts = session_options(caps.features.get("post_layout_options"), body.mode) or {}
                if ref.canvas:
                    opts = {**opts, "canvas": ref.canvas}
                params = merge_options(params, opts)
                sim_backend = use.backend
                notes.append(f"{use.backend}: simulating its canvas {ref.canvas} ({choice.label})")
            else:
                text, path = await _extract(eng, flow, design.name, ref, body, use, jc, notes)
                meta = {"role": "extracted", "mode": body.mode}
                artifacts.append({"kind": "spice", "path": path, "metadata": meta})
                top = extracted_top(text, design.top, ref.cell)
                if top is None and "top" not in params:
                    notes.append(
                        "warning: the extracted netlist has no single top subcircuit; "
                        "set the top subcircuit of the simulation"
                    )
                params = {**params, "netlist_path": path, **({"top": top} if top else {})}
            plan = await flow.plan(design.name, "simulation", "run", sim_backend, params)
            job = await flow._execute(plan, jc, notes)
        except StageError as exc:
            return {"ok": False, "messages": [*notes, str(exc)], "stages": [],
                    "artifacts": artifacts}  # fmt: skip
        return {
            "ok": job.state == JobState.SUCCEEDED,
            "messages": notes,
            "stages": [flow._row(plan, job)],
            "artifacts": artifacts,
        }

    request = {"design": design.name, "stage": "simulation", "action": "run"}
    return eng.jobs.submit(
        "stage.run", "flow", request, eng.logged("stage.run", request, execute), use_slot=False
    )


async def _extract(
    eng: Engine,
    flow: Any,
    design_name: str,
    ref: LayoutRef,
    body: SimLayoutBody,
    use: ExtractBackend,
    jc: JobContext,
    notes: list[str],
) -> tuple[str, str]:
    """Run the extraction job; returns (netlist text, path)."""
    design = eng.designs.get(design_name)
    op = _MODE_OP[body.mode]
    if ref.kind == "session":
        gds_ref = await flow._export(ref, "simulation", jc)
    else:
        path = layout_path_of(ref)
        if path is None:
            raise StageError("this layout has no GDS to extract from")
        gds_ref = LayoutRef(kind="gds", path=path, cell=ref.preview_cell or ref.cell,
                            backend=ref.backend)  # fmt: skip
    act = get_stage("verification").action("lvs")
    request = build_request(eng.designs, design, act, {}, eng.project.config.pdk, gds_ref)
    if op == "verify.pex":
        request = {k: v for k, v in request.items() if k in ("layout_path", "cell", "pdk")}
        request["mode"] = "rc"
    pdk = effective_pdk(eng, design, op, None)
    job = await eng.submit(
        op, request, use.backend, pdk=pdk,
        tag={"design": design_name, "stage": "simulation", "action": "extract",
             **({"pdk": pdk} if pdk else {})},
    )  # fmt: skip
    jc.event(
        "child", {"job": job.id, "stage": "simulation", "action": "extract", "role": "extract"}
    )
    jc.log(f"extracting from the layout with {use.backend} ({op}): job {job.id}")
    job = await flow._wait(job.id, jc)
    if job.state != JobState.SUCCEEDED or not (job.result or {}).get("ok", True):
        msgs = (job.result or {}).get("messages") or []
        raise StageError(
            f"extraction failed: {job.error or '; '.join(map(str, msgs)) or 'no result'}"
        )
    path = extracted_netlist(job.result)
    if path is None or not Path(path).is_file():
        raise StageError(f"{use.backend} wrote no extracted netlist ({op} produced no SPICE file)")
    if (job.result or {}).get("match") is False:
        notes.append(
            "warning: LVS did not match the design netlist: the extracted netlist is "
            "simulated anyway, check the Verification stage"
        )
    for m in (job.result or {}).get("messages") or []:
        notes.append(str(m))
    if jc.cancel_event.is_set():
        raise asyncio.CancelledError
    return _simulatable(eng, design, Path(path), notes)


def _simulatable(eng: Engine, design: Design, extracted: Path, notes: list[str]) -> tuple[str, str]:
    """The extracted netlist as a simulator reads it: an extractor writes the PDK's transistors as
    plain cards (`M$1 ... sg13_lv_nmos`), the models of the PDK are subcircuits called with `X`."""
    text = extracted.read_text(errors="replace")
    pdk = effective_pdk(eng, design, "sim.run", None)
    if not pdk:
        return text, str(extracted)
    cfg = eng.project.config
    try:
        desc = load_pdk(pdk, cfg.pdk_root, pdk_roots_of(cfg.pdk_root, cfg.pdk_roots))
    except (FileNotFoundError, ValueError) as exc:
        notes.append(f"warning: PDK {pdk} not loaded ({exc}): the extracted netlist is used as is")
        return text, str(extracted)
    converted, count = from_lvs_cards(text, desc.device_cards)
    if not count:
        return text, str(extracted)
    out = extracted.with_name(f"{extracted.stem}_sim{extracted.suffix}")
    out.write_text(converted)
    notes.append(f"{count} extracted device(s) written as X calls for the {pdk} models")
    return converted, str(out)
