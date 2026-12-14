"""Routing a layout another backend owns: automatic `current` placement handoff or a clear refusal,
and the GDS export pre-step of a session layout (saved-GDS fallback, backend message passed on)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.base import BackendContext, CapabilityInfo
from aicdo.backends.fake import FakeBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.core.jobs import JobState
from aicdo.core.stages import compatible, stage_backends
from aicdo.ir import LayoutRef
from aicdo.ir.physical import PlacedInstance, Placement
from aicdo.ops.base import OpRequest, OpResult
from tests.conftest import make_engine

NETLIST = "* x\n.subckt a b\nR1 b 0 1k\n.ends\n"
SESSION = LayoutRef(kind="session", backend="aicl-copilot-studio", canvas="aicdo_a")


class _Native(FakeBackend):
    name = "native"

    def capabilities(self) -> dict[str, CapabilityInfo]:
        caps = super().capabilities()
        caps["layout.route"] = CapabilityInfo(
            features={
                "placement_from": True,
                "handoff_fallback": "on native IHP devices rebuilt from the netlist",
            }
        )
        return caps


class _Hinting(FakeBackend):
    """A router without handoff that says what to do instead (`route_hint`)."""

    def capabilities(self) -> dict[str, CapabilityInfo]:
        caps = super().capabilities()
        caps["layout.route"] = CapabilityInfo(
            features={"route_hint": "MAGICAL routes only its own placement: place with MAGICAL "
            "first, or route with native using the router magical.anaroute"}
        )
        return caps


class _Aicl(FakeBackend):
    """AICL stand-in: an export that fails like the editor with a lost canvas."""

    name = "aicl-copilot-studio"
    exports: list[dict[str, Any]] = []

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op == "layout.export_gds":
            type(self).exports.append(request.model_dump())
            return OpResult(ok=False, messages=["canvas aicdo_a is not open; run Placing again"])
        return await super().handle(op, request, ctx)


def _engine(tmp_path: Path) -> Any:
    reg = BackendRegistry(discover=False)
    reg.register(_Native)
    reg.register(_Aicl)
    reg.register(_Hinting, name="magical")
    reg.register(FakeBackend, name="align")
    return make_engine(tmp_path / "p", reg)


async def _place(eng: Any, backend: str, tmp_path: Path, status: str = "done") -> str:
    f = tmp_path / f"placement_{backend}.json"
    f.write_text(Placement(placements=[PlacedInstance(name="R1", x=0, y=0)]).model_dump_json())

    async def run(_jc: Any) -> dict[str, Any]:
        return {"ok": True, "messages": [], "artifacts": [
            {"kind": "placement", "path": str(f), "metadata": {}}
        ]}  # fmt: skip

    job = eng.jobs.submit("layout.place", backend, {}, run)
    await eng.jobs.wait(job.id)

    def setup(d: Any) -> None:
        st = d.stage("placing")
        st.last_job, st.status, st.backend = job.id, status, backend

    await eng.designs.update("a", setup)
    return str(job.id)


async def _design(eng: Any, layout: LayoutRef) -> Any:
    eng.designs.create("a", pdk="ihp-sg13g2", netlist_text=NETLIST)

    def setup(d: Any) -> None:
        d.layout = layout

    return await eng.designs.update("a", setup)


LAYOUTS = {
    "aicl-copilot-studio": SESSION,
    "align": LayoutRef(kind="align_run", backend="align", run_dir="/r"),
    "magical": LayoutRef(kind="magical_run", backend="magical", run_dir="/r"),
}


@pytest.mark.parametrize("owner", ["aicl-copilot-studio", "align", "magical"])
async def test_native_routes_the_owners_current_placement_automatically(
    tmp_path: Path, owner: str
) -> None:
    eng = _engine(tmp_path)
    await _design(eng, LAYOUTS[owner])
    job = await _place(eng, owner, tmp_path)
    d = eng.designs.get("a")
    c = await compatible(eng, "routing", "route", "native", d)
    assert c.ok and c.placement_from == "current" and not c.needs_export
    assert c.reason.startswith(f"routes the {owner} placement on native IHP devices")
    assert f"(job {job})" in c.reason and "WARNING:" in c.reason
    # the Routing backend list (what the web fetches) carries the same answer
    row = next(x for x in await stage_backends(eng, d, "routing", "route") if x.backend == "native")
    assert row.ok and row.placement_from == "current"


async def test_aicl_session_is_still_routed_by_aicl_itself(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    d = await _design(eng, SESSION)
    await _place(eng, "aicl-copilot-studio", tmp_path)
    c = await compatible(eng, "routing", "route", "aicl-copilot-studio", d)
    assert c.ok and c.placement_from is None and "open canvas" in c.reason


async def test_routers_without_handoff_refuse_a_foreign_layout(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    d = await _design(eng, SESSION)
    await _place(eng, "aicl-copilot-studio", tmp_path)
    mag = await compatible(eng, "routing", "route", "magical", d)
    assert not mag.ok and not mag.needs_export
    assert "MAGICAL routes only its own placement" in mag.reason
    assert "magical.anaroute" in mag.reason and "place with MAGICAL first" in mag.reason
    al = await compatible(eng, "routing", "route", "align", d)
    assert not al.ok and "only its own placement" in al.reason
    # a plain GDS or a run's GDS preview is no router input either
    d.layout = LayoutRef(kind="gds", path="/x.gds", backend="magical")
    assert not (await compatible(eng, "routing", "route", "align", d)).ok
    d.layout = LayoutRef(kind="magical_run", backend="magical", run_dir="/r", preview_path="/p.gds")
    assert not (await compatible(eng, "routing", "route", "align", d)).ok


async def test_native_refuses_without_a_usable_current_placement(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    d = await _design(eng, LAYOUTS["align"])
    c = await compatible(eng, "routing", "route", "native", d)
    assert not c.ok and "run Placing first" in c.reason
    await _place(eng, "align", tmp_path, status="stale")  # the cell was rebuilt since
    c = await compatible(eng, "routing", "route", "native", eng.designs.get("a"))
    assert not c.ok and "run Placing first" in c.reason
    # a placement that is not the layout owner's does not belong to this layout
    await _place(eng, "aicl-copilot-studio", tmp_path)
    c = await compatible(eng, "routing", "route", "native", eng.designs.get("a"))
    assert not c.ok and "current placement is from aicl" in c.reason


async def test_run_stage_hands_the_placement_off_without_an_export(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    await _design(eng, SESSION)
    await _place(eng, "aicl-copilot-studio", tmp_path)
    _Aicl.exports = []
    job = await eng.flow.run_stage("a", "routing", backend="native")
    done = await eng.jobs.wait(job.id)
    assert done.state == JobState.SUCCEEDED and done.backend == "native"
    assert done.request["placement_path"] == str(tmp_path / "placement_aicl-copilot-studio.json")
    assert "placement_from" not in done.request
    assert _Aicl.exports == []  # no GDS export of the AICL canvas
    assert eng.designs.get("a").stages["routing"].backend == "native"


async def test_explicit_placement_from_still_wins(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    await _design(eng, SESSION)
    first = await _place(eng, "aicl-copilot-studio", tmp_path)
    job = await eng.flow.run_stage(
        "a", "routing", backend="native", params={"placement_from": first}
    )
    assert (await eng.jobs.wait(job.id)).state == JobState.SUCCEEDED


async def test_export_failure_passes_the_backend_message_on(tmp_path: Path) -> None:
    from aicdo.core.stages import StageError

    eng = _engine(tmp_path)
    ref = SESSION.model_copy(update={"preview_path": "/saved/7-place/c.gds"})
    _Aicl.exports = []
    with pytest.raises(StageError) as err:
        await eng.flow._export(ref, "verification", None)
    assert "canvas aicdo_a is not open; run Placing again" in str(err.value)
    assert "no GDS" not in str(err.value)
    assert _Aicl.exports[0]["fallback_gds"] == "/saved/7-place/c.gds"
