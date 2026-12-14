"""Verification verdicts: a completed check with violations / a mismatch is a succeeded job, an
LVS without verdict is neither match nor mismatch, the lyrdb markers of real KLayout output, the
strict LVS option and the compat of checks that need a routed run."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.aicl import parsers as aicl_parsers
from aicdo.backends.aicl.client import CommandReply
from aicdo.backends.base import BackendContext, CapabilityInfo
from aicdo.backends.fake import FakeBackend
from aicdo.backends.klayout import KLayoutBackend
from aicdo.backends.klayout.parsers import parse_lyrdb_markers, parse_marker_value
from aicdo.backends.registry import BackendRegistry
from aicdo.core.jobs import JobState
from aicdo.core.stages import compatible, stage_backends
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import DrcResult, LvsRequest, LvsResult
from tests.conftest import make_engine
from tests.unit.test_klayout import FIX, FakeRun, _pdk_with_decks, patch_run, rd_vars

# ---------------------------------------------------------------- lyrdb markers (item 1)


def test_edge_pair_with_pipe_separator() -> None:
    # real KLayout DRC output separates the two edges with `|`
    ep = parse_marker_value("edge-pair: (0,2;0,2.1)|(0.1,2.1;0.1,2)")
    assert [s["kind"] for s in ep] == ["edge", "edge"]
    assert ep[1]["points"] == [[0.1, 2.1], [0.1, 2.0]]
    old = parse_marker_value("edge-pair: (0,0;0,1)/(1,0;1,1)")
    assert [s["points"] for s in old] == [[[0, 0], [0, 1]], [[1, 0], [1, 1]]]


def test_other_marker_shapes() -> None:
    assert parse_marker_value("edge: (0,0;3,3)")[0] == {"kind": "edge", "points": [[0, 0], [3, 3]]}
    assert parse_marker_value("point: (1.5,2)")[0] == {"kind": "point", "points": [[1.5, 2.0]]}
    # a hole follows after `/`: only the outer contour is drawn
    poly = parse_marker_value("polygon: (0,0;0,9;9,9;9,0/2,2;2,3;3,3)")
    assert poly[0]["points"] == [[0, 0], [0, 9], [9, 9], [9, 0]]
    assert parse_marker_value("polygon: ()") == []


def test_real_klayout_report_has_marker_items() -> None:
    m = parse_lyrdb_markers(FIX / "drc_real_edge_pairs.lyrdb")
    cats = {c["name"]: c for c in m["categories"]}
    assert cats["M1.a"]["count"] == 2 and len(cats["M1.a"]["items"]) == 2
    item = cats["M1.a"]["items"][0]
    assert len(item["shapes"]) == 2 and item["bbox"] == [0.0, 2.0, 0.1, 2.1]
    assert sum(len(c["items"]) for c in m["categories"]) == 3


# ---------------------------------------------------------------- job state (items 1, 2)


@pytest.fixture
def ctx(tmp_path: Path) -> BackendContext:
    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "run")


async def test_klayout_drc_violations_succeed(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    ctx.pdk, ctx.pdk_root = "ihp-sg13g2", str(_pdk_with_decks(tmp_path))
    fake = FakeRun()
    fake.files = {"report": (FIX / "drc_real_edge_pairs.lyrdb").read_text()}
    patch_run(monkeypatch, fake)
    from aicdo.ops.catalogue import DrcRequest

    res = await KLayoutBackend().handle("verify.drc", DrcRequest(layout_path="a.gds"), ctx)
    assert isinstance(res, DrcResult)
    assert res.ok and res.violations == 3  # the tool ran: violations are the verdict


async def test_klayout_lvs_without_verdict_is_not_a_mismatch(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    ctx.pdk, ctx.pdk_root = "ihp-sg13g2", str(_pdk_with_decks(tmp_path))
    net = tmp_path / "n.cdl"
    net.write_text(".SUBCKT T\n.ENDS\n")
    fake = FakeRun()
    fake.files = {"report": "<empty/>", "_log": "nothing to see\n"}
    patch_run(monkeypatch, fake)
    res = await KLayoutBackend().handle(
        "verify.lvs", LvsRequest(layout_path="a.gds", netlist_path=str(net), cell="T"), ctx
    )
    assert isinstance(res, LvsResult)
    assert res.ok and res.match is None and "no verdict" in res.messages[-1]


async def test_klayout_strict_lvs_option(
    monkeypatch: pytest.MonkeyPatch, ctx: BackendContext, tmp_path: Path
) -> None:
    ctx.pdk, ctx.pdk_root = "ihp-sg13g2", str(_pdk_with_decks(tmp_path))
    net = tmp_path / "n.cdl"
    net.write_text(".SUBCKT T\n.ENDS\n")
    ctx.settings = {"lvs_vars": {"implicit_nets": "VDD,VSS"}}
    fake = FakeRun()
    fake.files = {"report": (FIX / "lvs_match.lvsdb").read_text(), "_log": "Netlists match\n"}
    patch_run(monkeypatch, fake)
    be = KLayoutBackend()
    plain = LvsRequest(layout_path="a.gds", netlist_path=str(net), cell="T")
    await be.handle("verify.lvs", plain, ctx)
    assert rd_vars(fake.calls[0])["implicit_nets"] == "VDD,VSS"
    req = plain.model_copy(update={"options": {"strict": True}})
    res = await be.handle("verify.lvs", req, ctx)
    v = rd_vars(fake.calls[1])
    assert v["implicit_nets"] == "" and v["ignore_top_ports_mismatch"] == "false"
    assert any("strict" in m for m in res.messages)


def test_strict_declared_as_capability_option() -> None:
    cap = KLayoutBackend().capabilities()["verify.lvs"]
    props = cap.features["options_schema"]["properties"]
    assert props["strict"]["type"] == "boolean"
    assert "options_schema" not in KLayoutBackend().capabilities()["verify.drc"].features


def _lvs_reply(**result: Any) -> CommandReply:
    lines = [{"kind": "out", "text": "LVS unknown"}]
    return CommandReply.from_json(
        "lvs", {"ok": True, "lines": lines, "results": [{"check": "lvs", **result}]}
    )


def test_aicl_unknown_verdict_has_no_match() -> None:
    out = aicl_parsers.parse_lvs(_lvs_reply(verdict="unknown", on="runner"))
    assert out is not None and out.match is None and out.verdict == "unknown"
    out = aicl_parsers.parse_lvs(_lvs_reply(verdict="mismatch"))
    assert out is not None and out.match is False
    out = aicl_parsers.parse_lvs(_lvs_reply(verdict="match"))
    assert out is not None and out.match is True
    out = aicl_parsers.parse_lvs(_lvs_reply(verdict="unknown", matched=False))
    assert out is not None and out.match is False  # an explicit flag wins


# ---------------------------------------------------------------- compat (item 5)


class NeedsRoute(FakeBackend):
    name = "needsroute"

    def capabilities(self) -> dict[str, CapabilityInfo]:
        caps = super().capabilities()
        caps["layout.check"] = CapabilityInfo(
            features={
                "requires_run_file": {
                    "ref_kind": "align_run",
                    "glob": "work/3_pnr/*.errors",
                    "reason": "no .errors file found; run layout.route first",
                }
            }
        )
        return caps


async def test_check_unavailable_before_route(tmp_path: Path) -> None:
    reg = BackendRegistry(discover=False)
    reg.register(NeedsRoute)
    eng = make_engine(tmp_path / "p", reg)
    eng.designs.create("d", pdk="mock", netlist_text="* x\n.subckt t a\n.ends\n")
    d = eng.designs.get("d")
    run = tmp_path / "run"
    run.mkdir()
    d.layout = LayoutRef(kind="align_run", run_dir=str(run), cell="T", backend="needsroute")
    c = await compatible(eng, "verification", "check", "needsroute", d)
    assert not c.ok and c.reason == "no .errors file found; run layout.route first"
    listed = await stage_backends(eng, d, "verification", "check")
    assert [x.backend for x in listed] == ["needsroute"] and not listed[0].ok
    (run / "work" / "3_pnr").mkdir(parents=True)
    (run / "work" / "3_pnr" / "T_0.errors").write_text("x\n")
    assert (await compatible(eng, "verification", "check", "needsroute", d)).ok


def test_align_declares_the_run_file_check() -> None:
    from aicdo.backends.align import AlignBackend

    need = AlignBackend().capabilities()["layout.check"].features["requires_run_file"]
    assert need["ref_kind"] == "align_run" and "layout.route" in need["reason"]


# ---------------------------------------------------------------- generic job state


async def test_job_with_violations_is_succeeded(tmp_path: Path) -> None:
    eng = make_engine(tmp_path / "p", BackendRegistry(discover=False))
    job = eng.jobs.submit("verify.drc", "fake", {}, _violations)
    done = await eng.jobs.wait(job.id)
    assert done.state == JobState.SUCCEEDED and done.result is not None


async def _violations(_jc: Any) -> dict[str, Any]:
    return DrcResult(violations=5).model_dump(mode="json")
