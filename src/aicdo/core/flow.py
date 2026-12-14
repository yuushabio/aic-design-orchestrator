"""Running stages and flows against a design.

A single stage is one op job (plus an automatic GDS export job when the design's layout is a
session of another backend). A flow is a parent job that runs stages in order; it never holds
a concurrency slot, so its children can always run.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aicdo.core.jobs import Job, JobContext, JobState
from aicdo.core.renders import finish_render
from aicdo.core.stages import (
    BackendCompat,
    MissingInputs,
    StageAction,
    StageError,
    apply_result,
    build_request,
    check_netlist_target,
    choose_backend,
    effective_pdk,
    gds_from_artifacts,
    get_stage,
    missing_inputs,
    op_features,
    resolve_placement,
    template_driven,
    with_generation_origin,
    with_netlist_origin,
)
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import get_op

if TYPE_CHECKING:
    from aicdo.core.design import Design
    from aicdo.core.engine import Engine

DEFAULT_FLOW = ["cell", "placing", "routing"]


@dataclass
class StagePlan:
    design: str
    stage: str
    action: StageAction
    compat: BackendCompat
    params: dict[str, Any]

    @property
    def backend(self) -> str:
        return self.compat.backend


def _fail(d: Any, stage: str, msg: str) -> None:
    d.stage(stage).status = "failed"
    d.stage(stage).summary = msg


def parse_stage_spec(spec: str) -> tuple[str, str | None]:
    stage, _, action = spec.partition(":")
    return stage, (action or None)


def rebuild_failure(backend: str, stage: str, why: str, hint: str | None = None) -> str:
    """Error of a failed cell rebuild: names the pre-step and points at its options.

    The rebuild runs Cell creation with the stage's backend and the stage param `cell_options`
    (the GUI: "Cell rebuild options (<backend>)" under "Rebuild the cell with <backend>").
    `hint` is the backend's `rebuild_hint` feature: an example option to name.
    """
    example = f" (e.g. {hint})" if hint else ""
    return (
        f"{backend} could not create the cell (the {stage} stage rebuilds it first): {why}; "
        f"set the cell rebuild options{example}, stage param cell_options, or run Cell creation "
        f"with {backend}"
    )


class FlowRunner:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        # design name -> (layout state key, exported GDS path); see `preview`
        self._preview_gds: dict[str, tuple[str, str]] = {}

    # -- planning -----------------------------------------------------------------
    async def plan(
        self,
        design_name: str,
        stage: str,
        action: str | None = None,
        backend: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> StagePlan:
        design = self.engine.designs.get(design_name)
        act = get_stage(stage).action(action)
        if act.op is None:
            raise StageError(f"{stage}:{act.id} is an edit and runs no job")
        if missing := missing_inputs(design, act):
            raise MissingInputs(f"{stage}:{act.id} needs the design's {', '.join(missing)}")
        pf = (params or {}).get("placement_from")
        if pf is not None and act.op != "layout.route":
            raise StageError("placement_from applies to the routing stage only")
        picked = (params or {}).get("pdk")
        fc = (params or {}).get("foreign_cell")
        co = (params or {}).get("cell_options")
        if co is not None and not isinstance(co, dict):
            raise StageError("cell_options must be an object (the options of the cell rebuild)")
        compat = await choose_backend(
            self.engine,
            stage,
            act.id,
            design,
            backend,
            str(pf) if pf is not None else None,
            str(picked) if picked else None,
            str(fc) if fc else None,
            str(src) if (src := (params or {}).get("source_path")) else None,
        )
        return StagePlan(design_name, stage, act, compat, dict(params or {}))

    # -- execution ----------------------------------------------------------------
    async def _submit(self, plan: StagePlan, export: LayoutRef | None = None) -> Job:
        eng = self.engine
        store = eng.designs
        assert plan.action.op is not None

        def mark(d: Any) -> None:
            st = d.stage(plan.stage)
            st.status, st.backend, st.action = "running", plan.backend, plan.action.id
            st.summary = ""

        if plan.action.op == "netlist.from_template":
            check_netlist_target(store, store.get(plan.design), plan.params)  # before it runs
        design = await store.update(plan.design, mark)
        op_params = dict(plan.params)
        # planner parameters, not op parameters: the foreign-cell policy and the options of the
        # cell rebuild (`_recreate_cell` sends those as the rebuild's `options`)
        op_params.pop("foreign_cell", None)
        op_params.pop("cell_options", None)
        if op_params.get("placement_from") is None and plan.compat.placement_from:
            op_params["placement_from"] = plan.compat.placement_from  # automatic handoff
        if (pf := op_params.pop("placement_from", None)) is not None:
            # placement handoff: route the placement of another job (path into the op request)
            try:
                src = resolve_placement(eng, design, str(pf))
            except StageError as exc:
                msg = str(exc)
                await store.update(plan.design, lambda d: _fail(d, plan.stage, msg))
                raise
            op_params["placement_path"] = src.path
            export = None  # no GDS export: the placement is routed on the backend's own devices
        elif (
            plan.action.op == "layout.route"
            and "fallback_placement" not in op_params
            and design.layout is not None
            and design.layout.kind == "session"
            and "fallback_placement" in get_op(plan.action.op).request_model.model_fields
        ):
            # the design's current placement, to rebuild the session if the backend lost it
            with contextlib.suppress(StageError):
                op_params["fallback_placement"] = resolve_placement(eng, design, "current").path
        picked = str(op_params["pdk"]) if op_params.get("pdk") else None
        job_pdk = effective_pdk(eng, design, plan.action.op, picked)
        if "pdk" not in get_op(plan.action.op).request_model.model_fields:
            op_params.pop("pdk", None)  # reaches the backend through its context instead
        request = build_request(
            store, design, plan.action, op_params, eng.project.config.pdk, export
        )
        origin_notes: list[str] = []
        if plan.action.op == "generator.generate" and template_driven(
            await eng.get_backend(plan.backend), plan.action.op
        ):
            request = with_generation_origin(design, request)
        if plan.action.op == "layout.create_from_netlist" and template_driven(
            await eng.get_backend(plan.backend), plan.action.op
        ):
            request, origin_notes = with_netlist_origin(store, design, request)

        takes_abstracts = "abstracts" in get_op(plan.action.op).request_model.model_fields

        async def finish(job: Job, result: dict[str, Any] | None, error: str | None) -> None:
            if result is not None and takes_abstracts:
                # always say what the job was given, so a missing block is visible in the log
                given = [
                    f"{b.get('subckt') or b.get('cell')} <- {Path(str(b.get('gds_path'))).name}"
                    for b in request.get("abstracts") or []
                ]
                msgs = result.setdefault("messages", [])
                if isinstance(msgs, list):
                    msgs.insert(
                        0,
                        f"abstract blocks given to {plan.backend}: {'; '.join(given)}"
                        if given
                        else f"abstract blocks given to {plan.backend}: none "
                        f"(the design declares {len(design.abstracts)})",
                    )
            if result is not None and request.get("abstracts"):
                # the `abstracts` feature of the op: the backend consumes the abstract blocks
                feats = await op_features(eng, plan.backend, plan.action.op or "")
                msgs = result.setdefault("messages", [])
                if not feats.get("abstracts") and isinstance(msgs, list):
                    msgs.append(
                        f"warning: this design declares abstract blocks, which {plan.backend} "
                        f"does not use; it ignored them"
                    )

            if result is not None and origin_notes:
                msgs = result.setdefault("messages", [])
                if isinstance(msgs, list):
                    msgs.extend(origin_notes)

            def apply(d: Any) -> None:
                apply_result(
                    store, d, plan.stage, plan.action, job.id, plan.backend,
                    plan.params, request, result, error,
                )  # fmt: skip

            await store.update(plan.design, apply)
            await finish_render(eng, job, result)

        try:
            return await eng.submit(
                plan.action.op, request, plan.backend, on_finish=finish, pdk=job_pdk,
                tag={
                    "design": plan.design, "stage": plan.stage, "action": plan.action.id,
                    **({"pdk": job_pdk} if job_pdk else {}),
                },
            )  # fmt: skip
        except Exception as exc:
            msg = str(exc)

            def failed(d: Any) -> None:
                d.stage(plan.stage).status = "failed"
                d.stage(plan.stage).summary = msg

            await store.update(plan.design, failed)
            raise

    async def _wait(self, job_id: str, jc: JobContext | None) -> Job:
        job = await self.engine.jobs.wait(job_id)
        if jc is not None and jc.cancel_event.is_set():
            self.engine.jobs.cancel(job_id)
            raise asyncio.CancelledError
        return job

    async def _export(self, ref: LayoutRef, stage: str, jc: JobContext | None) -> LayoutRef:
        eng = self.engine
        req: dict[str, Any] = {"layout_path": ref.canvas, "cell": ref.cell}
        if ref.preview_path:
            req["fallback_gds"] = ref.preview_path  # the saved GDS, for a canvas that is gone
        job = await eng.submit("layout.export_gds", req, ref.backend)
        if jc is not None:
            jc.event("child", {"job": job.id, "stage": stage, "role": "export"})
            jc.log(f"exporting GDS from {ref.backend}: job {job.id}")
        job = await self._wait(job.id, jc)
        gds = gds_from_artifacts(job.result or {}) if job.state == JobState.SUCCEEDED else None
        if gds is None:
            msgs = (job.result or {}).get("messages") or []
            why = job.error or "; ".join(str(m) for m in msgs) or "no GDS"
            raise StageError(f"GDS export from {ref.backend} failed: {why}")
        if jc is not None:
            for m in (job.result or {}).get("messages") or []:
                if "not open" in str(m):
                    jc.log(f"warning: {m}")
        return LayoutRef(kind="gds", path=gds, cell=ref.cell, backend=ref.backend)

    async def _recreate_cell(
        self, plan: StagePlan, jc: JobContext | None, notes: list[str] | None
    ) -> None:
        """Rebuild the cell with the plan's backend from the netlist; the Cell stage records it."""
        msg = f"{plan.backend}: creating the cell from the netlist first"
        if notes is not None:
            notes.append(msg)
        if jc is not None:
            jc.log(msg)
        params: dict[str, Any] = {"pdk": plan.params["pdk"]} if plan.params.get("pdk") else {}
        if isinstance(co := plan.params.get("cell_options"), dict) and co:
            params["options"] = dict(co)  # the stage param `cell_options` -> the rebuild's options
        cplan = await self.plan(plan.design, "cell", "from_netlist", plan.backend, params)
        job = await self._submit(cplan)
        if jc is not None:
            jc.event("child", {"job": job.id, "stage": "cell", "action": "from_netlist",
                               "role": "recreate"})  # fmt: skip
            jc.log(f"stage cell:from_netlist on {plan.backend}: job {job.id}")
        job = await self._wait(job.id, jc)
        if job.state != JobState.SUCCEEDED:
            msgs = (job.result or {}).get("messages") or []
            why = job.error or "; ".join(str(m) for m in msgs) or job.state.value
            hint = (await op_features(self.engine, plan.backend, "layout.create_from_netlist")).get(
                "rebuild_hint"
            )
            raise StageError(rebuild_failure(plan.backend, plan.stage, why, hint))

    async def _execute(
        self, plan: StagePlan, jc: JobContext | None, notes: list[str] | None = None
    ) -> Job:
        """Run one planned stage to completion (cell rebuild / export pre-steps included)."""
        export: LayoutRef | None = None
        try:
            if plan.compat.recreates_cell:
                await self._recreate_cell(plan, jc, notes)
            if plan.compat.needs_export:
                design = self.engine.designs.get(plan.design)
                assert design.layout is not None
                export = await self._export(design.layout, plan.stage, jc)
        except StageError as exc:
            msg = str(exc)  # a failed pre-step fails the stage (its status says why)
            await self.engine.designs.update(plan.design, lambda d: _fail(d, plan.stage, msg))
            raise
        job = await self._submit(plan, export)
        if jc is not None:
            jc.event(
                "child",
                {"job": job.id, "stage": plan.stage, "action": plan.action.id, "role": "stage"},
            )
            jc.log(f"stage {plan.stage}:{plan.action.id} on {plan.backend}: job {job.id}")
        return await self._wait(job.id, jc)

    async def run_stage(
        self,
        design: str,
        stage: str,
        action: str | None = None,
        backend: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> Job:
        """Start a stage action; returns its job (a parent job when an export pre-step runs)."""
        plan = await self.plan(design, stage, action, backend, params)
        if not (plan.compat.needs_export or plan.compat.recreates_cell):
            return await self._submit(plan)

        async def execute(jc: JobContext) -> dict[str, Any]:
            notes: list[str] = []
            try:
                job = await self._execute(plan, jc, notes)
            except StageError as exc:
                return {"ok": False, "messages": [*notes, str(exc)], "stages": []}
            return {
                "ok": job.state == JobState.SUCCEEDED,
                "messages": notes,
                "stages": [self._row(plan, job)],
            }

        request = {"design": design, "stage": stage, "action": plan.action.id}
        return self.engine.jobs.submit(
            "stage.run",
            "flow",
            request,
            self.engine.logged("stage.run", request, execute),
            use_slot=False,
        )

    async def export_cached(self, design: Design, jc: JobContext | None = None) -> str:
        """GDS of a session layout: exported once per design state, then reused."""
        ref = design.layout
        assert ref is not None
        key = f"{design.updated_at}|{ref.model_dump_json()}"
        hit = self._preview_gds.get(design.name)
        if hit is not None and hit[0] == key and Path(hit[1]).is_file():
            if jc is not None:
                jc.log("using cached GDS export")
            return hit[1]
        gds = str((await self._export(ref, "preview", jc)).path)
        self._preview_gds[design.name] = (key, gds)
        return gds

    async def preview(self, design_name: str) -> Job:
        """Render the design's layout to a PNG with klayout; returns a parent job.

        The result is `{ok, messages, job, artifact}`: `job` is the screenshot job holding the
        PNG `artifact`. A session layout is exported to GDS first; that GDS is cached per
        design until the design (or its layout ref) changes.
        """
        design = self.engine.designs.get(design_name)
        if design.layout is None:
            raise MissingInputs("the design has no layout yet")
        lay = design.layout
        if lay.kind in ("align_run", "native", "magical_run") and not lay.preview_path:
            raise StageError(f"this {lay.kind} layout has no GDS yet; run the next stage first")

        async def execute(jc: JobContext) -> dict[str, Any]:
            d = self.engine.designs.get(design_name)
            ref = d.layout
            assert ref is not None
            try:
                if ref.kind == "gds":
                    gds, cell = str(ref.path), ref.cell
                elif ref.kind != "session" and ref.preview_path:
                    gds, cell = ref.preview_path, ref.preview_cell or ref.cell
                else:
                    gds = await self.export_cached(d, jc)
                    cell = ref.cell
                req: dict[str, Any] = {"layout_path": gds}
                if cell:
                    req["cell"] = cell
                job = await self.engine.submit("layout.screenshot", req, "klayout")
                jc.event("child", {"job": job.id, "stage": "preview", "role": "stage"})
                job = await self._wait(job.id, jc)
            except StageError as exc:
                return {"ok": False, "messages": [str(exc)]}
            png = next(
                (a["path"] for a in (job.result or {}).get("artifacts", [])
                 if str(a.get("path", "")).lower().endswith(".png")),
                None,
            )  # fmt: skip
            if job.state != JobState.SUCCEEDED or png is None:
                return {"ok": False, "messages": [job.error or "preview produced no image"]}
            return {"ok": True, "messages": [], "job": job.id, "artifact": Path(png).name}

        request = {"design": design_name}
        return self.engine.jobs.submit(
            "layout.preview",
            "flow",
            request,
            self.engine.logged("layout.preview", request, execute),
            use_slot=False,
        )

    @staticmethod
    def _row(plan: StagePlan, job: Job) -> dict[str, Any]:
        return {
            "stage": plan.stage,
            "action": plan.action.id,
            "backend": plan.backend,
            "job": job.id,
            "state": job.state.value,
        }

    async def run_flow(
        self,
        design: str,
        stages: list[str] | None = None,
        backends: dict[str, str] | None = None,
        params: dict[str, dict[str, Any]] | None = None,
    ) -> Job:
        """Run stages ("stage" or "stage:action") in order as one parent job.

        Stops at the first failure; later stages are reported as skipped.
        """
        self.engine.designs.get(design)  # fail fast on an unknown design
        specs = [parse_stage_spec(s) for s in (stages or DEFAULT_FLOW)]
        for st, act in specs:
            get_stage(st).action(act)
        backends = backends or {}
        params = params or {}

        async def execute(jc: JobContext) -> dict[str, Any]:
            rows: list[dict[str, Any]] = []
            ok, messages = True, []
            for i, (st, act) in enumerate(specs):
                label = f"{st}:{act}" if act else st
                if jc.cancel_event.is_set():
                    raise asyncio.CancelledError
                jc.progress(i / len(specs), label)
                if not ok:
                    rows.append({"stage": st, "action": act, "state": "skipped"})
                    continue
                try:
                    a = get_stage(st).action(act).id
                    plan = await self.plan(
                        design,
                        st,
                        a,
                        backends.get(label) or backends.get(st),
                        params.get(label) or params.get(st),
                    )
                    job = await self._execute(plan, jc)
                except StageError as exc:
                    ok = False
                    messages.append(f"{label}: {exc}")
                    jc.log(f"stage {label} failed: {exc}")
                    rows.append({"stage": st, "action": act, "state": "failed", "error": str(exc)})
                    continue
                rows.append(self._row(plan, job))
                if job.state != JobState.SUCCEEDED:
                    ok = False
                    messages.append(f"{label}: job {job.id} {job.state.value}")
            jc.progress(1.0, "done")
            return {"ok": ok, "messages": messages, "stages": rows}

        request = {
            "design": design,
            "stages": [f"{s}:{a}" if a else s for s, a in specs],
            "backends": backends,
        }
        return self.engine.jobs.submit(
            "flow.run",
            "flow",
            request,
            self.engine.logged("flow.run", request, execute),
            use_slot=False,
        )
