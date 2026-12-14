"""AICL structured results, markers, sim, runner status and the algorithm catalogue.

The JSON fixtures are replies recorded from the editor (no tokens); `drc_violations.json` is a
recorded clean reply with hand-made violations and markers.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from aicdo.backends.aicl import AiclBackend, algorithms, commands, markers, parsers, simulate
from aicdo.backends.aicl.client import CommandReply
from aicdo.backends.aicl.results import DrcCheck, SimCheck
from aicdo.backends.base import BackendContext, UnsupportedOperation
from aicdo.core.layoutview import ViewError, load_markers
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import DrcRequest, LvsRequest, PlaceRequest, RouteRequest, SimRequest

URL = "http://aicl.test"
FIX = Path(__file__).parent.parent / "fixtures/aicl"
SESSION = LayoutRef(kind="session", backend="aicl-copilot-studio", canvas="aicdo_ota5")


def fixture(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIX / name).read_text())
    return data


def as_reply(name: str) -> CommandReply:
    return CommandReply.from_json(name, {"session": "s" * 32, **fixture(name)})


@pytest.fixture
def ctx(tmp_path: Path) -> BackendContext:
    return BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        pdk="ihp-sg13g2",
        settings={"url": URL, "token": "aicl_abc_secret"},
    )


def mock_cmd(replies: dict[str, dict[str, Any]], seen: list[str] | None = None) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        cmd = json.loads(request.content)["command"]
        if seen is not None:
            seen.append(cmd)
        data = replies.get(cmd) or replies.get(cmd.split()[0]) or {"ok": True, "lines": []}
        return httpx.Response(200, json={"session": "a" * 32, "files": [], **data})

    respx.post(f"{URL}/api/cmd").mock(side_effect=handler)


# ---------------------------------------------------------------- A: structured results


def test_results_parsed_and_old_reply_has_none() -> None:
    r = as_reply("drc_violations.json")
    chk = r.result("drc")
    assert isinstance(chk, DrcCheck) and chk.on == "runner" and chk.total_violations == 3
    assert chk.markers[0].boxes[0] == [1000, 2000, 1180, 2400]
    old = CommandReply.from_json(
        "drc", {"ok": True, "lines": [{"kind": "ok", "text": "DRC clean"}]}
    )
    assert old.results == [] and old.result("drc") is None


def test_parse_drc_prefers_structured_over_text() -> None:
    out = parsers.parse_drc(as_reply("drc_violations.json"))
    assert out is not None and not out.clean and out.violations == 3
    assert out.by_rule == {"M1.b": 2, "Cnt.a": 1} and out.check is not None
    # structured numbers win even when the text lines say otherwise
    data = fixture("drc_violations.json")
    data["lines"] = [{"kind": "ok", "text": "DRC clean (klayout)"}]
    out = parsers.parse_drc(CommandReply.from_json("drc", data))
    assert out is not None and out.violations == 3


def test_parse_drc_text_fallback_without_results() -> None:
    data = fixture("drc_violations.json")
    data.pop("results")
    out = parsers.parse_drc(CommandReply.from_json("drc", data))
    assert out is not None and out.violations == 3 and out.by_rule == {"M1.b": 2, "Cnt.a": 1}
    assert out.check is None
    clean = fixture("drc_clean.json")
    clean.pop("results")
    out = parsers.parse_drc(CommandReply.from_json("drc", clean))
    assert out is not None and out.clean


def test_parse_lvs_structured_and_fallback() -> None:
    out = parsers.parse_lvs(as_reply("lvs_match.json"))
    assert out is not None and out.match and out.provenance.startswith("klayout on runner")
    data = fixture("lvs_match.json")
    data["results"][0].update(matched=False, verdict="mismatch", mismatches=["net n1 differs"])
    out = parsers.parse_lvs(CommandReply.from_json("lvs", data))
    assert out is not None and not out.match and out.verdict == "mismatch"
    assert out.mismatches == ["net n1 differs"]
    data.pop("results")
    out = parsers.parse_lvs(CommandReply.from_json("lvs", data))
    assert out is not None and out.match  # the text line says "LVS match"


@respx.mock
async def test_drc_op_metadata_and_markers_file(ctx: BackendContext, tmp_path: Path) -> None:
    mock_cmd({"drc": fixture("drc_violations.json")})
    res = await AiclBackend().handle(
        "verify.drc", DrcRequest(layout_path="current", out_dir=str(tmp_path / "o")), ctx
    )
    assert res.ok and res.violations == 3  # type: ignore[attr-defined]
    assert "on runner" in res.messages[0] and "6.1 s" in res.messages[0]
    rpt = next(a for a in res.artifacts if a.kind.value == "drc_report")
    assert rpt.metadata["on"] == "runner" and rpt.metadata["runtime_s"] == 6.1
    assert rpt.metadata["markers_file"] == markers.MARKERS_FILE
    assert (tmp_path / "o" / markers.MARKERS_FILE).is_file()


@respx.mock
async def test_lvs_op_metadata(ctx: BackendContext) -> None:
    mock_cmd({"lvs": fixture("lvs_match.json")})
    res = await AiclBackend().handle(
        "verify.lvs", LvsRequest(layout_path="current", netlist_path="x.spice"), ctx
    )
    assert res.ok and res.match  # type: ignore[attr-defined]
    assert "on runner" in res.messages[0]
    rpt = next(a for a in res.artifacts if a.kind.value == "lvs_report")
    assert rpt.metadata["on"] == "runner" and rpt.metadata["schematic_source"] == "generated"


# ---------------------------------------------------------------- B: markers in the viewer


def test_markers_payload_in_um() -> None:
    chk = as_reply("drc_violations.json").result("drc")
    assert isinstance(chk, DrcCheck)
    data = markers.markers_payload(chk)
    cats = {c["name"]: c for c in data["categories"]}
    assert cats["M1.b"]["count"] == 2 and len(cats["M1.b"]["items"]) == 2
    assert cats["M1.b"]["description"] == "min M1 space"
    item = cats["Cnt.a"]["items"][0]
    assert item["bbox"] == [0.3, 0.3, 0.46, 0.46]
    assert item["shapes"][0]["kind"] == "polygon" and len(item["shapes"][0]["points"]) == 4
    assert data["top_cell"] == "aicdo_t_ota5" and data["truncated"] is False


def test_markers_endpoint_reads_aicl_json(tmp_path: Path) -> None:
    chk = as_reply("drc_violations.json").result("drc")
    assert isinstance(chk, DrcCheck)
    markers.write_markers(chk, tmp_path / "job")
    ms = load_markers("j1", tmp_path / "job")
    assert ms.file == markers.MARKERS_FILE and ms.top_cell == "aicdo_t_ota5"
    assert sum(c.count for c in ms.categories) == 3
    assert ms.categories[0].items[0].bbox
    with pytest.raises(ViewError) as exc:
        load_markers("j2", tmp_path / "empty")
    assert exc.value.status == 404


# ---------------------------------------------------------------- C: sim.run


def test_sim_statement_and_plans() -> None:
    req = SimRequest(
        netlist_path="session:aicdo_ota5",
        corner="ss",
        options={
            "testbench": "amp_ota_single_ended",
            "post": True,
            "on": "runner",
            "role": "VOP=outp, VON=outn",
            "bias": "IBIAS=35u",
            "param.cload": "200f",
        },
    )
    steps, canvas, close = simulate.sim_plan(req)
    assert canvas == "aicdo_ota5" and not close
    assert steps[0] == "open aicdo_ota5"
    assert steps[1] == (
        "sim amp_ota_single_ended --post --corner ss --on runner "
        "--role VOP=outp --role VON=outn --bias IBIAS=35u cload=200f"
    )
    steps, canvas, close = simulate.sim_plan(
        SimRequest(netlist_path="x", options={"sample": "ota5"})
    )
    assert steps[0].startswith(
        "build --sample ota5 --process ihpSG13G2 --into new --name aicdo_sim"
    )
    assert steps[1:] == ["route", "sim"] and close
    with pytest.raises(UnsupportedOperation):
        simulate.sim_statement(SimRequest(netlist_path="c", options={"on": "cloud"}))


def test_sim_statement_parasitics() -> None:
    def stmt(**o: object) -> str:
        return simulate.sim_statement(SimRequest(netlist_path="c", options=dict(o)))

    assert stmt(post=True, parasitics="R", **{"param.cload": "1f"}) == (
        "sim --post parasitics=r cload=1f"
    )
    assert stmt(layout_only=True, parasitics="off") == "sim --layout-only parasitics=off"
    assert stmt(parasitics="on") == "sim"
    for bad in ({"parasitics": "x", "post": True}, {"parasitics": "c"}, {"param.parasitics": "r"}):
        with pytest.raises(UnsupportedOperation):
            stmt(**bad)


def test_sim_result_parasitics_message(tmp_path: Path) -> None:
    data = fixture("sim_pre.json")
    data["results"][0]["parasitics"] = {"mode": "r", "dropped_c": 12, "dropped_c_ff": 3.5}
    chk = CommandReply.from_json("sim", data).result("sim")
    assert isinstance(chk, SimCheck)
    msgs = simulate.sim_result(chk, tmp_path).messages
    assert "parasitics=r (left out: dropped_c=12, dropped_c_ff=3.5)" in msgs


def test_sim_result_maps_metrics_and_waves(tmp_path: Path) -> None:
    chk = as_reply("sim_pre.json").result("sim")
    assert isinstance(chk, SimCheck)
    res = simulate.sim_result(chk, tmp_path)
    assert res.ok
    assert res.measures["gain_db"] == pytest.approx(31.27335)
    assert res.measures["ugb_hz"] == pytest.approx(1.808273e7, rel=1e-4)
    assert res.measures["pm_deg"] == pytest.approx(51.2877, rel=1e-4)
    assert "v(onoise_total)" in res.measures
    names = {t.name for t in res.vectors}
    assert any("gdb" in n or "db" in n for n in names)
    kinds = {a.metadata.get("analysis") for a in res.artifacts if a.kind.value == "waveform"}
    assert {"op", "ac"} <= kinds
    assert "on server" in res.messages[0]


def test_sim_result_post_layout_deltas(tmp_path: Path) -> None:
    data = fixture("sim_pre.json")
    r = data["results"][0]
    r.update(post_layout=True)
    r["post"] = {**r["pre"], "metrics": {"gain_db": 30.0, "pm_deg": 49.0}}
    r["deltas"] = {"gain_db": [31.27, 30.0, -1.27]}
    r["waves"]["post"] = [w for w in r["waves"]["pre"] if w["kind"] == "ac"]
    chk = CommandReply.from_json("sim", data).result("sim")
    assert isinstance(chk, SimCheck)
    res = simulate.sim_result(chk, tmp_path)
    assert res.measures["post_gain_db"] == 30.0 and res.measures["delta_gain_db"] == -1.27
    assert any(t.name.endswith("@post") for t in res.vectors) or res.n_points


@respx.mock
async def test_sim_run_op(ctx: BackendContext, tmp_path: Path) -> None:
    seen: list[str] = []
    mock_cmd({"sim": fixture("sim_pre.json")}, seen)
    req = SimRequest(
        netlist_path="session:aicdo_ota5", out_dir=str(tmp_path / "s"), options={"on": "server"}
    )
    res = await AiclBackend().handle("sim.run", req, ctx)
    assert res.ok, res.messages
    assert seen == ["open aicdo_ota5", "sim --on server"]
    assert res.measures["gain_db"] > 30  # type: ignore[attr-defined]


@respx.mock
async def test_sim_run_old_editor_without_results(ctx: BackendContext) -> None:
    mock_cmd({"sim": {"ok": True, "lines": [{"kind": "plain", "text": "gain_db 31"}]}})
    res = await AiclBackend().handle("sim.run", SimRequest(netlist_path="current"), ctx)
    assert not res.ok and "structured" in res.messages[0]


# ---------------------------------------------------------------- D: probe


@respx.mock
async def test_probe_runner_status(ctx: BackendContext) -> None:
    respx.get(f"{URL}/api/health").mock(
        return_value=httpx.Response(200, json={"ok": True, "edition": "channel"})
    )
    respx.get(f"{URL}/api/runners/status").mock(
        return_value=httpx.Response(
            200,
            json={
                "runners": [
                    {
                        "id": "r1",
                        "name": "box",
                        "online": True,
                        "busy": False,
                        "version": "1.2",
                        "platform": "linux",
                        "last_seen": "now",
                        "processes": {},
                    }
                ],
                "paired": True,
                "online": True,
                "checks": {"verify": "runner", "simulate": "server"},
                "can": {"verify": True, "simulate": True},
            },
        )
    )
    mock_cmd(
        {
            "help": {"ok": True, "lines": [{"kind": "plain", "text": "commands"}]},
            "sim": {
                "ok": True,
                "lines": [
                    {"kind": "plain", "text": "testbench  name  group"},
                    {"kind": "plain", "text": "generic  Generic  g"},
                    {"kind": "plain", "text": "amp_ota_single_ended  OTA  amps"},
                ],
            },
        }
    )
    res = await AiclBackend().probe(ctx)
    rn = res.details["runners"]
    assert rn["available"] and rn["paired"] and rn["checks"]["verify"] == "runner"
    assert rn["runners"][0]["version"] == "1.2" and rn["runners"][0]["busy"] is False
    assert res.details["testbenches"] == ["generic", "amp_ota_single_ended"]


# ---------------------------------------------------------------- G: algorithms


def catalogue() -> dict[str, list[Any]]:
    data = algorithms.parse_schema(as_reply("options_schema.json"))
    assert data is not None
    return {k: algorithms.algorithms_from_schema(data, k) for k in ("placer", "router")}


def test_algorithm_catalogue_from_options_schema() -> None:
    cat = catalogue()
    assert [a.name for a in cat["placer"]] == ["ARC_PLACER", "RCA_PLACER"]
    assert [a.name for a in cat["router"]] == ["ATLAS_ROUTER", "DIRECT_ROUTER"]
    assert [a.name for a in cat["placer"] if a.default] == ["RCA_PLACER"]
    assert [a.name for a in cat["router"] if a.default] == ["ATLAS_ROUTER"]
    counts = {a.name: len(a.options_schema["properties"]) for k in cat for a in cat[k]}
    assert counts["ARC_PLACER"] == 0 and counts["RCA_PLACER"] == 9
    assert counts["ATLAS_ROUTER"] == 12 and counts["DIRECT_ROUTER"] == 9
    rca = next(a for a in cat["placer"] if a.name == "RCA_PLACER").options_schema["properties"]
    assert rca["steps"]["type"] == "integer" and rca["steps"]["maximum"] == 100000
    assert rca["steps"]["default"] == 2000 and "Annealing" in rca["steps"]["title"]
    assert rca["legalize"]["enum"] == ["padding", "shapes", "off"]
    assert rca["regroup"]["type"] == "boolean" and rca["regroup"]["default"] is True
    atlas = next(a for a in cat["router"] if a.name == "ATLAS_ROUTER").options_schema["properties"]
    assert atlas["power_mode"]["description"]
    assert atlas["symmetric_nets"]["type"] == "string"


def test_algorithm_options_validation_and_quoting() -> None:
    cat = catalogue()
    args = algorithms.algorithm_args(
        cat["router"],
        "router",
        "ATLAS",
        {"router.symmetric_nets": "inp,inn; outp,outn", "router.power_mode": "rail"},
    )
    assert args == " symmetric_nets='inp,inn; outp,outn' power_mode=rail"
    assert algorithms.algorithm_args(cat["placer"], "placer", None, {"placer.steps": 500}) == (
        " steps=500"
    )
    with pytest.raises(algorithms.AlgorithmOptionError, match="outside"):
        algorithms.algorithm_args(cat["placer"], "placer", None, {"placer.steps": 10**9})
    with pytest.raises(algorithms.AlgorithmOptionError, match="not one of"):
        algorithms.algorithm_args(cat["placer"], "placer", None, {"placer.legalize": "bogus"})
    with pytest.raises(algorithms.AlgorithmOptionError, match="no option 'nope'"):
        algorithms.algorithm_args(cat["router"], "router", None, {"router.nope": 1})
    with pytest.raises(algorithms.AlgorithmOptionError, match="unknown router"):
        algorithms.algorithm_args(cat["router"], "router", "XYZ", {"router.power_mode": "rail"})


def test_commands_pass_algorithm_options() -> None:
    cat = catalogue()
    steps, _ = commands.place_steps(
        PlaceRequest(layout=SESSION, placer="RCA_PLACER", options={"placer.seeds": 4}), cat
    )
    assert steps[1] == "place --placer RCA_PLACER seeds=4"
    steps = commands.route_steps(
        RouteRequest(layout=SESSION, router="ATLAS_ROUTER", options={"router.power_mode": "rail"}),
        cat,
    )
    assert steps[1] == "route --router ATLAS_ROUTER power_mode=rail"
    with pytest.raises(UnsupportedOperation, match="outside"):
        commands.place_steps(PlaceRequest(layout=SESSION, options={"placer.seeds": 99}), cat)


@respx.mock
async def test_algorithms_cached_and_old_editor_fallback(ctx: BackendContext) -> None:
    seen: list[str] = []
    mock_cmd({"options": fixture("options_schema.json")}, seen)
    b = AiclBackend()
    assert [a.name for a in await b.algorithms("placer", ctx)] == ["ARC_PLACER", "RCA_PLACER"]
    assert len(await b.algorithms("router", ctx)) == 2
    assert seen == ["options schema"]  # one call: cached for the TTL
    assert await b.algorithms("legalizer", ctx) == []
    respx.reset()
    mock_cmd({"options": {"ok": False, "lines": [{"kind": "error", "text": "unknown command"}]}})
    old = AiclBackend()
    assert await old.algorithms("placer", ctx) == []
    assert "options schema" in old.algorithms_reason


@respx.mock
async def test_place_op_validates_against_editor_schema(ctx: BackendContext) -> None:
    seen: list[str] = []
    canvases = {"ok": True, "lines": [
        {"kind": "plain", "text": "canvas        process    cells"},
        {"kind": "plain", "text": "aicdo_ota5  ihpSG13G2  3"},
    ]}  # fmt: skip
    mock_cmd({"options": fixture("options_schema.json"), "ls": canvases}, seen)
    req = PlaceRequest(layout=SESSION, placer="RCA", options={"placer.seeds": 4})
    res = await AiclBackend().handle("layout.place", req, ctx)
    assert res.ok
    assert "place --placer RCA seeds=4" in seen
    bad = PlaceRequest(layout=SESSION, options={"placer.seeds": 99})
    with pytest.raises(UnsupportedOperation, match="outside"):
        await AiclBackend().handle("layout.place", bad, ctx)


async def test_other_backends_algorithms(tmp_path: Path) -> None:
    from aicdo.backends.align import AlignBackend
    from aicdo.backends.magical import MagicalBackend
    from aicdo.backends.native import NativeBackend

    c = BackendContext(project_root=tmp_path, run_dir=tmp_path)
    nat = await NativeBackend().algorithms("placer", c)
    assert any(a.name == "rows" and a.default for a in nat)
    nat_r = await NativeBackend().algorithms("router", c)
    assert any(a.name == "maze" and a.default for a in nat_r)
    assert all(a.options_schema["type"] == "object" for a in nat + nat_r)
    assert [a.name for a in await MagicalBackend().algorithms("placer", c)] == ["ideaplace"]
    assert [a.name for a in await MagicalBackend().algorithms("router", c)] == ["anaroute"]
    align = await AlignBackend().algorithms("placer", c)
    assert align[0].name == "align" and "variants" in align[0].options_schema["properties"]
    assert await AlignBackend().algorithms("legalizer", c) == []


# ---------------------------------------------------------------- G: endpoint, client, CLI


@pytest.fixture
def fake_algorithms(monkeypatch: pytest.MonkeyPatch) -> None:
    from aicdo.backends.base import AlgorithmInfo
    from aicdo.backends.fake import FakeBackend

    async def algos(self: Any, kind: str, ctx: BackendContext) -> list[AlgorithmInfo]:
        if kind == "router":
            return []
        return [
            AlgorithmInfo(
                name="RCA_PLACER",
                label="RCA",
                description="annealer",
                default=True,
                options_schema={
                    "type": "object",
                    "properties": {
                        "steps": {"type": "integer", "default": 2000, "minimum": 0, "maximum": 9},
                        "style": {"type": "string", "enum": ["a", "b"]},
                    },
                },
            )
        ]

    monkeypatch.setattr(FakeBackend, "algorithms", algos)


def test_algorithms_endpoint(tmp_path: Path, fake_algorithms: None, registry: Any) -> None:
    from fastapi.testclient import TestClient

    from aicdo.api import create_app
    from tests.conftest import make_engine

    with TestClient(create_app(make_engine(tmp_path / "p", registry))) as c:
        r = c.get("/api/v1/backends/fake/algorithms", params={"kind": "placer"})
        assert r.status_code == 200
        body = r.json()
        assert body[0]["name"] == "RCA_PLACER" and body[0]["default"] is True
        assert body[0]["options_schema"]["properties"]["steps"]["maximum"] == 9
        assert c.get("/api/v1/backends/fake/algorithms", params={"kind": "router"}).json() == []
        assert c.get("/api/v1/backends/nope/algorithms").status_code == 404
        assert c.get("/api/v1/backends/fake/algorithms", params={"kind": "x"}).status_code == 422


def test_algorithms_cli(
    tmp_path: Path, fake_algorithms: None, registry: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from aicdo.cli import runtime
    from aicdo.cli.main import app
    from aicdo.core.engine import Engine
    from aicdo.core.project import Project

    root = tmp_path / "proj"
    root.mkdir()
    (root / "aicdo.toml").write_text('pdk = "ihp-sg13g2"\n')
    monkeypatch.setattr(runtime, "make_engine", lambda r: Engine(Project.load(r), registry))
    monkeypatch.delenv("AICDO_SERVER", raising=False)
    cli = CliRunner()
    base = ["--project", str(root), "backends"]
    r = cli.invoke(app, [*base, "algorithms", "fake"])
    assert r.exit_code == 0 and "RCA_PLACER" in r.output and "yes" in r.output
    out = cli.invoke(app, [*base, "algorithms", "fake", "--kind", "placer", "--json"]).output
    data = json.loads(out)
    assert data[0]["kind"] == "placer" and len(data[0]["options_schema"]["properties"]) == 2
    r = cli.invoke(app, [*base, "algorithms", "fake", "-k", "placer", "--name", "rca_placer"])
    assert r.exit_code == 0 and "steps" in r.output and "a|b" in r.output
    assert cli.invoke(app, [*base, "algorithms", "fake", "--kind", "bogus"]).exit_code == 1
    assert cli.invoke(app, [*base, "algorithms", "fake", "--name", "nope"]).exit_code == 1
    assert "fake" in cli.invoke(app, [*base, "--probe"]).output  # `backends --probe` still lists
