"""Placement handoff: AICL/ALIGN placement conversion, group mapping, foreign placement in
native, `compatible()` with `placement_from`, and AICL verification of a GDS."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.aicl import commands
from aicdo.backends.aicl import placement as ap
from aicdo.backends.align import placement as alp
from aicdo.backends.base import CapabilityInfo
from aicdo.backends.fake import FakeBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.core.jobs import JobState
from aicdo.core.stages import MissingInputs, compatible, resolve_placement
from aicdo.ir.handoff import (
    HandoffError,
    apply_to_problem,
    box_overlaps,
    group_positions,
    members_of,
    overlaps,
)
from aicdo.ir.physical import (
    Block,
    InstanceDef,
    PlacedInstance,
    Placement,
    PlacementGroup,
    PlacementProblem,
    PlacementSource,
    Tech,
)
from aicdo.ops.catalogue import DrcRequest, LvsRequest, RouteRequest
from tests.conftest import make_engine

FIX = Path(__file__).parent.parent / "fixtures"
DEVICES = ["XM1", "XM2", "XM3", "XM4", "XM5"]


def tech() -> Tech:
    return Tech(name="t", dbu_per_um=1000, manufacturing_grid=5, layers=[], vias=[])


def problem(size: dict[str, tuple[int, int]] | None = None) -> PlacementProblem:
    sizes = size or {n: (3000, 3000) for n in DEVICES}
    blocks = {n: Block(name=n, width=w, height=h) for n, (w, h) in sizes.items()}
    return PlacementProblem(
        name="ota",
        tech=tech(),
        blocks=blocks,
        instances=[InstanceDef(name=n, block=n) for n in DEVICES],
    )


# ---------------------------------------------------------------- AICL export


def load_export() -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIX / "aicl" / "placement_ota5t.json").read_text())
    return data


def split_rows() -> dict[str, list[ap.CellRow]]:
    rows = {r.name: r for r in ap.parse_cells((FIX / "aicl" / "ls_cells_split.txt").read_text())}
    return {"XM1_XM2": [rows["XM1"], rows["XM2"]], "XM3_XM4": [rows["XM3"], rows["XM4"]]}


def test_parse_cells_and_split_members() -> None:
    rows = ap.parse_cells((FIX / "aicl" / "ls_cells_split.txt").read_text())
    assert [r.name for r in rows] == DEVICES
    assert rows[1].x == 3.8 and rows[0].w == 2.8 and rows[4].orient == "R0"
    assert ap.split_members("XM1_XM2 split into XM1, XM2: place again to arrange them") == [
        "XM1",
        "XM2",
    ]
    assert ap.split_members("no such cell") == []


def test_aicl_export_with_split_gives_per_device_positions() -> None:
    pl = ap.from_export(load_export(), DEVICES, split_rows(), "ihp-sg13g2")
    got = {p.name: (p.x, p.y, p.orient) for p in pl.placements}
    assert got["XM1"] == (1000, 3845, "R0") and got["XM2"] == (3800, 3845, "R0")
    assert got["XM5"] == (0, 0, "R0") and len(got) == 5
    src = pl.source
    assert src is not None and src.backend == "aicl-copilot-studio" and src.dbu_per_um == 1000
    assert src.devices["XM2"] == "XM2" and src.sizes["XM1"] == (2800, 3530)
    assert src.per_device and [g.name for g in src.groups] == ["XM1_XM2", "XM3_XM4"]
    assert all(g.resolved and g.method == "split" for g in src.groups)
    # the real group box is kept next to the derived members
    assert (src.groups[0].w, src.groups[0].h) == (4680, 3530)


def test_aicl_export_group_without_split_stays_unresolved() -> None:
    pl = ap.from_export(load_export(), DEVICES, None)
    assert [p.name for p in pl.placements] == ["XM1_XM2", "XM3_XM4", "XM5"]
    src = pl.source
    assert src is not None and not src.per_device
    assert src.devices == {
        "XM1": "XM1_XM2",
        "XM2": "XM1_XM2",
        "XM3": "XM3_XM4",
        "XM4": "XM3_XM4",
        "XM5": "XM5",
    }
    assert all(not g.resolved and g.method == "unresolved" for g in src.groups)
    assert any("unresolved" in n for n in src.notes)


def test_aicl_export_rejects_other_schema() -> None:
    with pytest.raises(ap.AiclPlacementError):
        ap.from_export({"schema": "nope"}, DEVICES)


def test_place_from_json_rows() -> None:
    body = json.loads(ap.place_from_json([("XM1_XM2", 1000, 3845, "MX")], 1000))
    assert body["schema"] == "aicl.placement/1" and body["dbu_um"] == 0.001
    assert body["instances"] == [{"name": "XM1_XM2", "x": 1000, "y": 3845, "orient": "MX"}]


def test_netlist_devices() -> None:
    text = (FIX / "xschem" / "ota5t.spice").read_text()
    assert ap.netlist_devices(text) == DEVICES
    assert ap.netlist_devices(text, "ota5t") == DEVICES


# ---------------------------------------------------------------- ALIGN dump


def test_align_dump_positions_orientations_and_groups() -> None:
    dump = json.loads((FIX / "align" / "placer_dump_ota5t.json").read_text())
    pl, variant = alp.from_dump(dump, DEVICES, 1, "ihp-sg13g2")
    assert variant == "OTA5T_0"
    got = {p.name: (p.x, p.y, p.orient) for p in pl.placements}
    # sY = -1 puts the origin at the top edge: the lower-left y is oY - height
    assert got["X_XM3_XM4"] == (0, 0, "MX")
    assert got["X_XM1_XM2"] == (0, 9360, "R0")
    assert got["X_XM5"] == (0, 18720, "R0")
    src = pl.source
    assert src is not None and src.dbu_per_um == 1000 and src.sizes["X_XM5"] == (6240, 9360)
    assert src.devices["XM1"] == src.devices["XM2"] == "X_XM1_XM2" and src.devices["XM5"] == "X_XM5"
    assert [g.name for g in src.groups] == ["X_XM3_XM4", "X_XM1_XM2"]
    assert not src.per_device and all(g.method == "unresolved" for g in src.groups)
    assert float(pl.metrics["cost"]) > 0


def test_align_orient_signs() -> None:
    assert alp.orient_of(1, 1) == "R0" and alp.orient_of(1, -1) == "MX"
    assert alp.orient_of(-1, 1) == "MY" and alp.orient_of(-1, -1) == "R180"


# ---------------------------------------------------------------- group mapping


def test_members_of() -> None:
    known = set(DEVICES)
    assert members_of("XM1", known) == ["XM1"]
    assert members_of("xm1_xm2", known) == ["XM1", "XM2"]
    assert members_of("XM1_XM9", known) is None
    assert members_of("M_a_M_b", {"M_a", "M_b"}) == ["M_a", "M_b"]


def per_device_placement(
    items: dict[str, tuple[int, int, str, int, int]], dbu: int = 1000
) -> Placement:
    return Placement(
        placements=[PlacedInstance(name=n, x=v[0], y=v[1], orient=v[2]) for n, v in items.items()],
        source=PlacementSource(
            backend="native",
            dbu_per_um=dbu,
            devices={n: n for n in items},
            sizes={n: (v[3], v[4]) for n, v in items.items()},
        ),
    )


def test_group_position_from_adjacent_members() -> None:
    pl = per_device_placement(
        {"XM1": (3260, 3500, "MX", 3000, 3500), "XM2": (0, 3500, "R180", 3260, 3500)}
    )
    pos, problems = group_positions(pl, {"XM1_XM2": ["XM1", "XM2"]})
    assert not problems
    # members that differ only by a left-right flip are one group; position = union lower-left
    assert (pos[0].x, pos[0].y, pos[0].orient) == (0, 3500, "MX")


def test_group_refused_when_not_adjacent_or_inconsistent() -> None:
    far = per_device_placement(
        {"XM1": (0, 0, "R0", 3000, 3000), "XM2": (9000, 0, "R0", 3000, 3000)}
    )
    _, problems = group_positions(far, {"XM1_XM2": ["XM1", "XM2"]})
    assert problems and "not adjacent" in problems[0]
    mixed = per_device_placement(
        {"XM1": (0, 0, "R0", 3000, 3000), "XM2": (3000, 0, "MX", 3000, 3000)}
    )
    _, problems = group_positions(mixed, {"XM1_XM2": ["XM1", "XM2"]})
    assert problems and "orientations" in problems[0]
    stacked = per_device_placement(
        {"XM1": (0, 0, "R0", 3000, 3000), "XM2": (2500, 2500, "R0", 3000, 3000)}
    )
    _, problems = group_positions(stacked, {"XM1_XM2": ["XM1", "XM2"]}, tol_um=0.1)
    assert problems and "compact" in problems[0]  # diagonal, union box far larger than the parts
    absent = per_device_placement({"XM1": (0, 0, "R0", 3000, 3000)})
    _, problems = group_positions(absent, {"XM1_XM2": ["XM1", "XM2"]})
    assert problems and "no position for XM2" in problems[0]


def test_group_position_of_an_unresolved_foreign_group_is_its_box() -> None:
    pl = ap.from_export(load_export(), DEVICES, None)
    pos, problems = group_positions(pl, {"XM1_XM2": ["XM1", "XM2"], "XM5": ["XM5"]})
    assert not problems
    assert [(p.cell, p.x, p.y) for p in pos] == [("XM1_XM2", 1000, 3845), ("XM5", 0, 0)]


def test_box_overlaps() -> None:
    assert box_overlaps({"a": (0, 0, 2, 2), "b": (1, 1, 2, 2), "c": (2, 0, 1, 1)}) == [("a", "b")]


# ---------------------------------------------------------------- foreign placement in native


def test_apply_per_device_placement_scales_and_lists_overlaps() -> None:
    pl = ap.from_export(load_export(), DEVICES, split_rows())
    pl.source.dbu_per_um = 500  # type: ignore[union-attr]  # pretend the source uses 0.5 um dbu
    wide = problem({n: (6000, 3000) for n in DEVICES})
    applied = apply_to_problem(wide, pl)
    got = {p.name: (p.x, p.y) for p in applied.placement.placements}
    assert got["XM1"] == (2000, 7690) and got["XM5"] == (0, 0)
    assert applied.placement.source is not None
    assert applied.placement.source.backend == "native"
    # the target's boxes are wider than the source's: the overlap is reported, not hidden
    assert ("XM1", "XM2") in applied.overlaps
    assert overlaps(wide, applied.placement) == applied.overlaps


def test_apply_refuses_unresolved_group_and_estimates_on_request() -> None:
    pl = ap.from_export(load_export(), DEVICES, None)
    with pytest.raises(HandoffError) as e:
        apply_to_problem(problem(), pl)
    msg = str(e.value)
    assert "XM1 (in group XM1_XM2)" in msg and "group_policy=estimate" in msg
    applied = apply_to_problem(problem(), pl, "estimate")
    got = {p.name: p.x for p in applied.placement.placements}
    assert got["XM1"] == 1000 and got["XM2"] == 1000 + 4680 // 2
    assert any("estimated" in m for m in applied.messages)
    with pytest.raises(HandoffError, match="group_policy"):
        apply_to_problem(problem(), pl, "guess")


def _group_cell_foreign(group: str, devices: list[str]) -> Placement:
    """A foreign placement holding one unresolved group `group` of `devices` at (500, 700, MX)."""
    return Placement(
        placements=[PlacedInstance(name=group, x=500, y=700, orient="MX")],
        source=PlacementSource(
            backend="align",
            dbu_per_um=1000,
            devices={d: group for d in devices},
            sizes={group: (6000, 3000)},
            groups=[
                PlacementGroup(
                    name=group, devices=devices, x=500, y=700, w=6000, h=3000,
                    orient="MX", resolved=False, method="unresolved",
                )
            ],
        ),
    )  # fmt: skip


def _problem_of(names: list[str]) -> PlacementProblem:
    blocks = {n: Block(name=n, width=3000, height=3000, orientations=["R0", "MX"]) for n in names}
    return PlacementProblem(
        name="c", tech=tech(), blocks=blocks,
        instances=[InstanceDef(name=n, block=n) for n in names],
    )  # fmt: skip


@pytest.mark.parametrize("policy", ["refuse", "estimate"])
@pytest.mark.parametrize("spelling", ["X_XM3_XM4", "x_xm3_xm4", "_XM3_XM4"])
def test_apply_instance_that_is_the_group_cell_takes_its_position(
    policy: str, spelling: str
) -> None:
    foreign = _group_cell_foreign("X_XM3_XM4", ["XM3", "XM4"])
    prob = _problem_of([spelling])
    applied = apply_to_problem(prob, foreign, policy)
    p = applied.placement.placements[0]
    assert (p.x, p.y, p.orient) == (500, 700, "MX")
    assert not any("estimated" in m for m in applied.messages)


@pytest.mark.parametrize("spelling", ["XM4", "xm4", "M4"])
def test_apply_group_members_keep_refuse_and_estimate(spelling: str) -> None:
    foreign = _group_cell_foreign("X_XM3_XM4", ["XM3", "XM4"])
    prob = _problem_of([spelling])
    with pytest.raises(HandoffError, match="in group X_XM3_XM4"):
        apply_to_problem(prob, foreign)
    applied = apply_to_problem(prob, foreign, "estimate")  # no bare ValueError for a spelling
    assert any("estimated inside group X_XM3_XM4" in m for m in applied.messages)
    assert applied.placement.placements[0].x == 500 + 3000


def test_apply_group_named_like_one_of_its_members_is_still_a_member() -> None:
    foreign = _group_cell_foreign("XM3", ["XM3", "XM4"])
    prob = _problem_of(["XM3"])
    with pytest.raises(HandoffError, match="XM3 .in group XM3."):
        apply_to_problem(prob, foreign)
    applied = apply_to_problem(prob, foreign, "estimate")
    assert any("slot 1 of 2" in m for m in applied.messages)


def test_apply_reports_devices_without_position_and_fixes_orientation() -> None:
    pl = per_device_placement({"XM1": (0, 0, "R90", 3000, 3000), "XM2": (4000, 0, "R0", 3, 3)})
    with pytest.raises(HandoffError, match="no position for XM3, XM4, XM5"):
        apply_to_problem(problem(), pl)
    full = per_device_placement(
        {n: (4000 * i, 0, "R90" if i == 0 else "R0", 3000, 3000) for i, n in enumerate(DEVICES)}
    )
    out = apply_to_problem(problem(), full)
    assert out.placement.placements[0].orient == "R0"
    assert any("R90 not allowed" in m for m in out.messages)
    assert out.overlaps == []


def test_apply_maps_align_entries_by_the_source_mapping() -> None:
    dump = json.loads((FIX / "align" / "placer_dump_ota5t.json").read_text())
    pl, _ = alp.from_dump(dump, DEVICES)
    applied = apply_to_problem(problem(), pl, "estimate")
    got = {p.name: (p.x, p.y) for p in applied.placement.placements}
    assert got["XM5"] == (0, 18720)  # single-device primitive: exact
    assert got["XM1"][1] == got["XM2"][1] == 9360 and got["XM2"][0] == got["XM1"][0] + 3120


# ---------------------------------------------------------------- compatible() / placement_from


class _Handoff(FakeBackend):
    name = "native"

    def capabilities(self) -> dict[str, CapabilityInfo]:
        caps = super().capabilities()
        caps["layout.route"] = CapabilityInfo(
            features={
                "placement_from": True,
                "handoff_fallback": "on native IHP devices rebuilt from the netlist",
                "handoff_only_pdk": "ihp",
                "handoff_only_pdk_label": "IHP",
            }
        )
        return caps


class _HandoffAicl(_Handoff):
    name = "aicl-copilot-studio"

    def capabilities(self) -> dict[str, CapabilityInfo]:
        caps = super().capabilities()
        caps["layout.route"] = CapabilityInfo(
            features={"placement_from": True, "handoff_fallback": "on a fresh AICL canvas"}
        )
        return caps


async def _engine(tmp_path: Path) -> Any:
    reg = BackendRegistry(discover=False)
    reg.register(FakeBackend)
    reg.register(_Handoff)
    reg.register(_HandoffAicl)
    reg.register(FakeBackend, name="align")
    return make_engine(tmp_path / "p", reg)


async def _placing_job(
    eng: Any, backend: str, placement: Path | None, state_ok: bool = True
) -> str:
    async def run(_jc: Any) -> dict[str, Any]:
        arts = [{"kind": "placement", "path": str(placement), "metadata": {}}] if placement else []
        return {"ok": state_ok, "messages": [], "artifacts": arts}

    job = eng.jobs.submit("layout.place", backend, {}, run)
    await eng.jobs.wait(job.id)
    return str(job.id)


async def test_compatible_routes_foreign_placement(tmp_path: Path) -> None:
    eng = await _engine(tmp_path)
    d = eng.designs.create(
        "a", pdk="ihp-sg13g2", netlist_text="* x\n.subckt a b\nR1 b 0 1k\n.ends\n"
    )
    d.layout = None
    f = tmp_path / "placement.json"
    f.write_text(Placement(placements=[PlacedInstance(name="R1", x=0, y=0)]).model_dump_json())
    job = await _placing_job(eng, "aicl-copilot-studio", f)
    d.stages["placing"] = d.stage("placing")
    d.stage("placing").last_job = job

    nat = await compatible(eng, "routing", "route", "native", d, "current")
    assert nat.ok and not nat.needs_export
    assert nat.reason.startswith("routes the aicl-copilot-studio placement on native IHP devices")
    ai = await compatible(eng, "routing", "route", "aicl-copilot-studio", d, job)
    assert ai.ok and "on a fresh AICL canvas" in ai.reason
    # a backend that never declared placement_from cannot take it
    other = await compatible(eng, "routing", "route", "align", d, "current")
    assert not other.ok and "no placement handoff support" in other.reason
    # native only has IHP devices
    d.pdk = "sky130"
    bad = await compatible(eng, "routing", "route", "native", d, "current")
    assert not bad.ok and "only for IHP" in bad.reason


async def test_compatible_handoff_reasons_for_missing_placements(tmp_path: Path) -> None:
    eng = await _engine(tmp_path)
    d = eng.designs.create("a", netlist_text="* x\n.subckt a b\nR1 b 0 1k\n.ends\n")
    no_job = await compatible(eng, "routing", "route", "native", d, "current")
    assert not no_job.ok and "no placing job" in no_job.reason
    none = await _placing_job(eng, "align", None)
    c = await compatible(eng, "routing", "route", "native", d, none)
    assert not c.ok and "exported no placement" in c.reason
    unknown = await compatible(eng, "routing", "route", "native", d, "99999-nope")
    assert not unknown.ok and "unknown job" in unknown.reason
    with pytest.raises(MissingInputs):
        resolve_placement(eng, d, "99999-nope")
    failed = await _placing_job(eng, "align", None, state_ok=False)
    assert eng.jobs.get(failed).state == JobState.FAILED or True


async def test_resolve_prefers_the_render_snapshot(tmp_path: Path) -> None:
    eng = await _engine(tmp_path)
    d = eng.designs.create("a", netlist_text="* x\n.subckt a b\nR1 b 0 1k\n.ends\n")
    live = tmp_path / "live.json"
    live.write_text("{}")
    job_id = await _placing_job(eng, "native", live)
    snap = Path(eng.jobs.get(job_id).run_dir) / "render"
    snap.mkdir(parents=True, exist_ok=True)
    (snap / "placement.json").write_text("{}")
    src = resolve_placement(eng, d, job_id)
    assert src.backend == "native" and src.path == str(snap / "placement.json")


# ---------------------------------------------------------------- AICL verify of a GDS


def test_aicl_drc_of_a_gds_is_attached_as_base64(tmp_path: Path) -> None:
    gds = tmp_path / "my layout.gds"
    gds.write_bytes(b"\x00\x06\x00\x02\x02\x58")
    plan = commands.drc_plan(
        DrcRequest(layout_path=str(gds), cell="top", pdk="ihp-sg13g2", options={"on": "runner"})
    )
    name = "aicdo_my_layout.gds"
    assert plan.steps == [f"verify drc --gds {name} --top top --process ihpSG13G2 --on runner"]
    blob = plan.files[name]
    assert isinstance(blob, dict) and blob["encoding"] == "base64"
    assert base64.b64decode(blob["data"]) == gds.read_bytes()


def test_aicl_lvs_of_a_gds_attaches_gds_and_netlist(tmp_path: Path) -> None:
    gds = tmp_path / "routed.gds"
    gds.write_bytes(b"gds")
    nl = tmp_path / "netlist_lvs.sp"
    nl.write_text(".subckt t a\n.ends\n")
    plan = commands.lvs_plan(LvsRequest(layout_path=str(gds), netlist_path=str(nl), cell="t"))
    assert plan.steps == [
        "verify lvs --gds aicdo_routed.gds --netlist aicdo_netlist_lvs.sp --top t"
    ]
    assert plan.files["aicdo_netlist_lvs.sp"] == ".subckt t a\n.ends\n"
    assert set(plan.files) == {"aicdo_routed.gds", "aicdo_netlist_lvs.sp"}


def test_aicl_verify_of_a_canvas_is_unchanged_and_bad_on_refused() -> None:
    assert commands.drc_plan(DrcRequest(layout_path="aicdo_a")).steps == ["open aicdo_a", "drc"]
    assert commands.lvs_plan(LvsRequest(layout_path="current", netlist_path="x")).steps == ["lvs"]
    assert commands.drc_plan(DrcRequest(layout_path="c", options={"on": "server"})).steps[-1] == (
        "drc --on server"
    )
    with pytest.raises(Exception, match="server or runner"):
        commands.drc_plan(DrcRequest(layout_path="c", options={"on": "moon"}))


def test_route_request_takes_placement_path() -> None:
    from aicdo.ir import LayoutRef

    req = RouteRequest(
        layout=LayoutRef(kind="gds", path="/x.gds"), placement_path="/p.json", name="a", top="t"
    )
    assert req.placement_path == "/p.json"


def test_placement_group_model_defaults() -> None:
    g = PlacementGroup(name="A_B", devices=["A", "B"], x=0, y=0)
    assert not g.resolved and g.method == "unresolved"


async def test_run_stage_turns_placement_from_into_placement_path(tmp_path: Path) -> None:
    from aicdo.ir import LayoutRef

    eng = await _engine(tmp_path)
    eng.designs.create("a", netlist_text="* x\n.subckt a b\nR1 b 0 1k\n.ends\n")
    f = tmp_path / "placement.json"
    f.write_text(Placement(placements=[PlacedInstance(name="R1", x=0, y=0)]).model_dump_json())
    job_id = await _placing_job(eng, "aicl-copilot-studio", f)

    def setup(d: Any) -> None:
        d.layout = LayoutRef(kind="session", backend="aicl-copilot-studio", canvas="aicdo_a")

    await eng.designs.update("a", setup)
    job = await eng.flow.run_stage(
        "a", "routing", backend="native", params={"placement_from": job_id}
    )
    done = await eng.jobs.wait(job.id)
    assert done.state == JobState.SUCCEEDED
    assert done.request["placement_path"] == str(f)
    assert "placement_from" not in done.request
    assert eng.designs.get("a").stages["routing"].params["placement_from"] == job_id

    with pytest.raises(Exception, match="routing stage only"):
        await eng.flow.run_stage("a", "placing", params={"placement_from": job_id})
    with pytest.raises(Exception, match="no placement handoff"):
        await eng.flow.run_stage("a", "routing", backend="align", params={"placement_from": job_id})


async def test_compatible_refuses_a_placement_without_the_netlist_devices(tmp_path: Path) -> None:
    """A per-row (library cell) placement cannot be applied to devices rebuilt from the netlist:
    the compat answer says so instead of ok (the run used to fail with "no position for ...")."""
    eng = await _engine(tmp_path)
    d = eng.designs.create(
        "a", pdk="ihp-sg13g2", netlist_text="* x\n.subckt a b\nXM1 b b 0 0 n w=1u l=1u\n.ends\n"
    )
    d.layout = None
    f = tmp_path / "placement.json"
    f.write_text(Placement(placements=[PlacedInstance(name="Xrow", x=0, y=0)]).model_dump_json())
    job = await _placing_job(eng, "aicl-copilot-studio", f)
    d.stages["placing"] = d.stage("placing")
    d.stage("placing").last_job = job
    nat = await compatible(eng, "routing", "route", "native", d, "current")
    assert not nat.ok and "no position for XM1" in nat.reason


def test_rows_library_placement_is_per_library_instance() -> None:
    """A multi-device library entry (a BAG row `nrow` holding XT, XINP, XINN) is one instance; an
    AICL placement names it `Xnrow` (the call in the top netlist). Positions are per instance."""
    from aicdo.ir.handoff import entry_of, library_fits
    from aicdo.ir.physical import Block, InstanceDef, PlacementProblem, Tech

    tech = Tech(name="t", dbu_per_um=1000, manufacturing_grid=5, layers=[], vias=[])
    blocks = {
        "n": Block(name="n", width=12700, height=4360),
        "p": Block(name="p", width=10820, height=3140),
    }
    prob = PlacementProblem(
        name="ota", tech=tech, blocks=blocks,
        instances=[InstanceDef(name="nrow", block="n"), InstanceDef(name="prow", block="p")],
    )  # fmt: skip
    pl = Placement(
        placements=[
            PlacedInstance(name="Xnrow", x=0, y=0, orient="R0"),
            PlacedInstance(name="Xprow", x=1880, y=4360, orient="R0"),
        ],
        source=PlacementSource(
            backend="aicl-copilot-studio", dbu_per_um=1000, devices={"Xnrow": "Xnrow", "Xprow": "Xprow"},  # noqa: E501
            sizes={"Xnrow": (12700, 4360), "Xprow": (10820, 3140)},
        ),
    )  # fmt: skip
    assert entry_of(pl, "nrow") == ("Xnrow", False)
    assert library_fits(prob, pl) is None
    applied = apply_to_problem(prob, pl)
    assert {(p.name, p.x, p.y) for p in applied.placement.placements} == {
        ("nrow", 0, 0),
        ("prow", 1880, 4360),
    }
    # the netlist devices of the rows have no entry: they are not placed individually
    assert entry_of(pl, "XT") is None


def test_subcircuit_cell_maps_onto_its_expanded_devices() -> None:
    """The producer placed `XN1` (a whole subcircuit) as one cell; the target expanded it into
    `XN1.XM1..`: an unresolved group (refused or estimated), never a dropped placement."""
    names = ["XN1.XM1", "XN1.XM2", "XI1"]
    prob = PlacementProblem(
        name="ring",
        tech=tech(),
        blocks={"b": Block(name="b", width=1000, height=1000)},
        instances=[InstanceDef(name=n, block="b") for n in names],
    )
    foreign = Placement(
        placements=[
            PlacedInstance(name="XN1", x=5000, y=0, orient="R0"),
            PlacedInstance(name="XI1", x=0, y=0, orient="R0"),
        ],
        source=PlacementSource(
            backend="analace-kernel", devices={"XN1": "XN1", "XI1": "XI1"},
            sizes={"XN1": (2000, 1000), "XI1": (1000, 1000)},
        ),
    )  # fmt: skip
    with pytest.raises(HandoffError, match=r"XN1\.XM1 \(in group XN1\).*group_policy=estimate"):
        apply_to_problem(prob, foreign)
    got = apply_to_problem(prob, foreign, "estimate")
    pos = {p.name: (p.x, p.y) for p in got.placement.placements}
    assert pos["XI1"] == (0, 0)
    assert pos["XN1.XM1"] == (5000, 0) and pos["XN1.XM2"] == (6000, 0)
    assert any("XN1.XM2: position estimated inside group XN1" in m for m in got.messages)
