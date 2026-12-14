"""QA fixes: a stale `Design.top`, source-aware backend choice, top/PDK editing, CLI errors."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from aicdo.api import create_app
from aicdo.backends.core import CoreBackend
from aicdo.backends.magic import MagicBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.backends.xschem import XschemBackend, summarize_netlist
from aicdo.cli.main import app as cli_app
from aicdo.core.design import DesignStore, InvalidDesignValue, check_pdk, detect_top
from aicdo.core.stages import _source_refusal, apply_result, compatible, get_stage
from aicdo.ir.netlist import Netlist
from tests.conftest import make_engine

FIX = Path(__file__).parent.parent / "fixtures" / "xschem" / "ota5t.spice"
OTA = FIX.read_text()
V1 = "/api/v1"

TEMPLATE_NETLIST = ".subckt qa_bag vdd vss a\nR1 a vss 1k\n.ends\n"
TWO = ".subckt leaf a b\nR1 a b 1k\n.ends\n.subckt top a b\nX1 a b leaf\n.ends\n"
FLAT = "**.subckt flat a b\n*.ipin a\n*.opin b\nR1 a b 1k\n**.ends\n.end\n"


# ---------------------------------------------------------------- item 1: stale top


def test_detect_top_rules() -> None:
    assert detect_top(TEMPLATE_NETLIST, "ota5t", replace=True) == "qa_bag"
    assert detect_top(TWO, "leaf") == "leaf"  # still there: kept
    assert detect_top(TWO, "gone", replace=True) == "top"  # the one no subckt instantiates
    assert detect_top(TWO, "gone", hint="leaf") == "leaf"  # the tool's own name
    assert detect_top(FLAT, "x", replace=True) == "flat"
    assert detect_top("R1 a b 1k\n", "old", replace=True) is None  # nothing to go by: cleared
    assert detect_top("R1 a b 1k\n", "old") == "old"  # an edit keeps it
    assert detect_top("R1 a b 1k\n", None, hint="named", replace=True) == "named"


def test_from_template_result_resets_the_top(tmp_path: Path) -> None:
    store = DesignStore(tmp_path / "d")
    design = store.create("qa", pdk="ihp-sg13g2", netlist_text=OTA)
    assert design.top == "ota5t"
    sp = tmp_path / "qa.sp"
    sp.write_text(TEMPLATE_NETLIST)
    arts = [{"kind": "spice", "path": str(sp), "metadata": {"cell": "qa_bag"}}]
    action = get_stage("netlist").action("from_template")
    apply_result(
        store, design, "netlist", action, "j1", "bag", {}, {"template": "ota_5t"},
        {"ok": True, "artifacts": arts}, None,
    )  # fmt: skip
    assert design.top == "qa_bag"


def test_import_result_resets_the_top(tmp_path: Path) -> None:
    store = DesignStore(tmp_path / "d")
    design = store.create("qa", pdk="ihp-sg13g2", netlist_text=OTA)
    other = tmp_path / "other.sp"
    other.write_text(TEMPLATE_NETLIST)
    apply_result(
        store, design, "netlist", get_stage("netlist").action("import"), "j1", "core", {},
        {"path": str(other)}, {"ok": True}, None,
    )  # fmt: skip
    assert design.top == "qa_bag"


def test_convert_summary_says_original_kept_once(tmp_path: Path) -> None:
    store = DesignStore(tmp_path / "d")
    design = store.create("qa", pdk="ihp-sg13g2")
    sp, cdl = tmp_path / "qa.sp", tmp_path / "qa.cdl"
    sp.write_text(TEMPLATE_NETLIST)
    cdl.write_text("* original\n")
    arts = [
        {"kind": "spice", "path": str(sp), "metadata": {}},
        {"kind": "cdl", "path": str(cdl), "metadata": {"role": "original"}},
    ]
    result = {
        "ok": True,
        "artifacts": arts,
        "messages": ["standard SPICE for qa", f"the original netlist is kept as {cdl}"],
    }
    action = get_stage("netlist").action("convert_spice")
    apply_result(store, design, "netlist", action, "j1", "core", {}, {}, result, None)
    summary = design.stages["netlist"].summary
    assert summary.lower().count("original netlist") == 1
    assert "original netlist kept as qa.cdl" in summary


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    reg = BackendRegistry(discover=False)
    reg.register(CoreBackend)
    with TestClient(create_app(make_engine(tmp_path / "p", reg))) as c:
        yield c


def test_patch_design_top_and_pdk(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "d", "netlist": TWO})
    d = client.get(f"{V1}/designs/d").json()
    assert d["top"] == "top"
    nl = client.get(f"{V1}/designs/d/netlist").json()
    assert nl["subckts"] == ["leaf", "top"]
    r = client.patch(f"{V1}/designs/d", json={"top": "leaf"})
    assert r.status_code == 200 and r.json()["top"] == "leaf"
    r = client.patch(f"{V1}/designs/d", json={"top": "nope"})
    assert r.status_code == 422 and "not a subcircuit" in r.text
    r = client.patch(f"{V1}/designs/d", json={"pdk": "ihp"})
    assert r.json()["pdk"] == "ihp-sg13g2"
    r = client.patch(f"{V1}/designs/d", json={"pdk": "nopdk"})
    assert r.status_code == 422 and "known PDKs" in r.text
    r = client.patch(f"{V1}/designs/d", json={"top": ""})  # cleared: detected again
    assert r.json()["top"] == "top"
    assert client.patch(f"{V1}/designs/missing", json={"top": "x"}).status_code == 404


def test_patch_top_marks_later_stages_stale(client: TestClient, tmp_path: Path) -> None:
    client.post(f"{V1}/designs", json={"name": "d", "netlist": TWO})
    eng = client.app.state.engine  # type: ignore[attr-defined]
    d = eng.designs.get("d")
    d.stage("cell").status = "done"
    eng.designs.save(d)
    client.patch(f"{V1}/designs/d", json={"top": "leaf"})
    assert eng.designs.get("d").stages["cell"].status == "stale"


# ---------------------------------------------------------------- unknown PDKs


def test_check_pdk() -> None:
    assert check_pdk(None) is None
    assert check_pdk("ihp") == "ihp-sg13g2"
    with pytest.raises(InvalidDesignValue, match="known PDKs: ihp-sg13g2"):
        check_pdk("nopdk")


def test_api_create_refuses_unknown_pdk(client: TestClient) -> None:
    r = client.post(f"{V1}/designs", json={"name": "x", "pdk": "nopdk"})
    assert r.status_code == 422 and "unknown PDK 'nopdk'" in r.text


def test_cli_design_new_unknown_pdk_and_bad_older_than(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "aicdo.toml").write_text('pdk = "ihp-sg13g2"\n')
    runner = CliRunner()
    base = ["--project", str(proj)]
    r = runner.invoke(cli_app, [*base, "design", "new", "x", "--pdk", "nopdk"])
    assert r.exit_code == 1 and "unknown PDK 'nopdk'; known PDKs:" in r.output
    assert "Traceback" not in r.output
    r = runner.invoke(cli_app, [*base, "jobs", "clear", "--older-than", "3x", "--all"])
    assert r.exit_code == 1 and "--older-than: '3x'" in r.output
    assert "Traceback" not in r.output and len(r.output.strip().splitlines()) == 1


def test_cli_help_texts() -> None:
    runner = CliRunner()
    for cmd, needles in (
        (["stage", "run", "--help"], ["Action of the stage", "Backend to run on"]),
        (["design", "new", "--help"], ["PDK of the design", "Top cell"]),
        (["backends", "probe", "--help"], ["as JSON"]),
        (["backends", "list", "--help"], ["availability"]),
    ):
        out = " ".join(runner.invoke(cli_app, cmd).output.split())
        for n in needles:
            assert n in out, (cmd, n)
    assert "default: True" not in runner.invoke(cli_app, ["backends", "probe", "--help"]).output


# ---------------------------------------------------------------- item 2: source-aware choice


def test_source_suffix_filters_backends_by_accepts() -> None:
    xs, mg = XschemBackend(), MagicBackend()
    assert _source_refusal(xs, "netlist.export", "/a/ota.sch") is None
    assert _source_refusal(mg, "netlist.export", "/a/ota.sch") is not None
    assert "accepts .mag" in (_source_refusal(mg, "netlist.export", "/a/ota.sch") or "")
    assert _source_refusal(mg, "netlist.export", "/a/ota.GDS") is None
    assert _source_refusal(xs, "netlist.export", "/a/ota.gds") is not None
    assert _source_refusal(xs, "schematic.export", "/a/x.sch") is None  # no accepts declared


async def test_compatible_reports_the_source_type(tmp_path: Path) -> None:
    reg = BackendRegistry(discover=False)
    reg.register(XschemBackend)
    reg.register(MagicBackend)
    eng = make_engine(tmp_path / "p", reg)
    design = eng.designs.create("d", pdk="ihp-sg13g2")
    c = await compatible(eng, "netlist", "from_schematic", "magic", design, source="/a/ota.sch")
    assert not c.ok and "does not read .sch sources" in c.reason
    c = await compatible(eng, "netlist", "from_schematic", "xschem", design, source="/a/ota.sch")
    assert "does not read" not in c.reason  # (ok only when the tool is installed)


def test_generation_is_template_driven_only_where_the_backend_says_so() -> None:
    from aicdo.backends.align import AlignBackend
    from aicdo.backends.bag import BagBackend
    from aicdo.core.design import Design, NetlistOrigin
    from aicdo.core.stages import template_driven, with_generation_origin

    assert template_driven(BagBackend(), "generator.generate")
    assert not template_driven(AlignBackend(), "generator.generate")
    d = Design(name="d", netlist_origin=NetlistOrigin(template="ota_5t", params={"seg": 2}))
    assert with_generation_origin(d, {"spec": {}}) == {
        "spec": {}, "template": "ota_5t", "params": {"seg": 2}
    }  # fmt: skip
    own = {"spec": {}, "template": "inv"}
    assert with_generation_origin(d, own) == own  # an explicit template wins
    assert with_generation_origin(Design(name="e"), {"spec": {}}) == {"spec": {}}


def test_xschem_summary_reports_header_ports_and_name() -> None:
    text = "** sch_path: /x/inv_1.sch\n" + FLAT
    nl = Netlist.from_spice(text)
    s = summarize_netlist(nl, "file_stem", text)
    assert s["top"] == "flat" and s["ports"] == ["a", "b"]
    bare = "*.ipin a\nR1 a b 1k\n"
    s2 = summarize_netlist(Netlist.from_spice(bare), "stem", bare)
    assert s2["top"] == "stem" and s2["ports"] == ["a"]
