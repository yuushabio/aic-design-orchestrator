from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from aicdo.backends.aicl import AiclBackend, commands, parsers
from aicdo.backends.aicl.client import (
    AiclAuthError,
    AiclConnectionError,
    AiclRateLimited,
    AiclScopeError,
    AiclServerError,
    CommandClient,
    CommandReply,
    split_statements,
)
from aicdo.backends.base import BackendContext, UnsupportedOperation
from aicdo.ir.artifact import ArtifactKind
from aicdo.ir.cellspec import CellSpec, Constraints, MatchingGroup, PlacementStyle
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import Netlist
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    ExportLayoutRequest,
    GenerateRequest,
    ImportGdsRequest,
    ListTemplatesRequest,
    LvsRequest,
    PlaceRequest,
    ReleaseRequest,
    RouteRequest,
    SimRequest,
)

URL = "http://aicl.test"
FIXTURE = json.loads((Path(__file__).parent.parent / "fixtures/aicl/commands.json").read_text())
TABLE = {c["name"]: c for c in FIXTURE["commands"]}
GDS = b"\x00\x06\x00\x02\x02\x58" + b"x" * 2000


def reply(
    lines: list[tuple[str, str]], ok: bool = True, files: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    return {
        "ok": ok,
        "lines": [{"kind": k, "text": t} for k, t in lines],
        "files": files or [],
        "session": "a" * 32,
        "output": "\n".join(t for _, t in lines),
    }


def gds_file(name: str = "ota5.gds") -> dict[str, Any]:
    return {"name": name, "data": base64.b64encode(GDS).decode(), "size": len(GDS)}


def spec(**kw: Any) -> CellSpec:
    return CellSpec(name="ota5", pdk="ihp-sg13g2", **kw)


@pytest.fixture
def ctx(tmp_path: Path) -> BackendContext:
    return BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        pdk="ihp-sg13g2",
        settings={"url": URL, "token": "aicl_abc_secret"},
    )


# ------------------------------------------------------------------ translation


def test_split_statements_quotes_and_comments() -> None:
    assert split_statements("build x # c\nplace; route 'a;b'") == [
        "build x",
        "place",
        "route 'a;b'",
    ]


def test_map_process() -> None:
    assert commands.map_process("ihp-sg13g2") == "ihpSG13G2"
    assert commands.map_process("other") == "other"


def test_generate_plan_sample() -> None:
    req = GenerateRequest(spec=spec(), template="ota5")
    plan = commands.generate_plan(req)
    assert plan.steps == [
        "build --sample ota5 --process ihpSG13G2 --into new --name aicdo_ota5",
        "legalize",
        "route",
        "export gds",
    ]


def test_generate_plan_groups_checks_options() -> None:
    cons = Constraints(
        matching_groups=[
            MatchingGroup(devices=["M1", "M2"], style=PlacementStyle.INTERDIGITATED),
            MatchingGroup(devices=["M3", "M4"], style=PlacementStyle.COMMON_CENTROID, name="LOAD"),
            MatchingGroup(devices=["M5", "M6"]),
        ],
        aspect_ratio=2.0,
    )
    req = GenerateRequest(
        spec=spec(constraints=cons),
        template="ota5",
        options={"drc": True, "lvs": "yes", "router": "ATLAS_ROUTER", "boundary": "on"},
    )
    plan = commands.generate_plan(req)
    assert plan.steps == [
        "build --sample ota5 --process ihpSG13G2 --into new --name aicdo_ota5 --no-place",
        "group M1,M2 --as interdigitated",
        "group M3,M4 --as common-centroid --name LOAD",
        "place",
        "legalize",
        "route --router ATLAS_ROUTER",
        "drc",
        "lvs",
        "export gds boundary=on",
    ]
    assert plan.notes == ["aspect_ratio not mapped"]


def test_generate_plan_library_reference_sends_no_files() -> None:
    req = GenerateRequest(spec=spec(netlist_path="library:nets/x.spice"))
    plan = commands.generate_plan(req)
    assert plan.steps[0].startswith("build nets/x.spice") and plan.netlist is None
    assert plan.files == {}


def test_generate_plan_inline_netlist_is_attached() -> None:
    nl = Netlist.from_spice(".subckt ota5 a b\nR1 a b 1k\n.ends\n")
    plan = commands.generate_plan(GenerateRequest(spec=spec(netlist=nl)))
    assert plan.netlist is not None and plan.netlist.path == "aicdo_ota5.spice"
    assert list(plan.files) == ["aicdo_ota5.spice"]
    assert ".subckt" in plan.files["aicdo_ota5.spice"]
    assert plan.steps[0] == (
        "build aicdo_ota5.spice --process ihpSG13G2 --into new --name aicdo_ota5"
    )


def test_generate_plan_local_netlist_file_is_attached(tmp_path: Path) -> None:
    f = tmp_path / "x.cir"
    f.write_text("* netlist\n")
    req = GenerateRequest(spec=CellSpec(name="my amp!", pdk="ihp-sg13g2", netlist_path=str(f)))
    plan = commands.generate_plan(req)
    assert plan.files == {"aicdo_my_amp_.spice": "* netlist\n"}
    assert plan.steps[0].startswith("build aicdo_my_amp_.spice")


def test_generate_plan_unsupported() -> None:
    with pytest.raises(UnsupportedOperation, match="not found"):
        commands.generate_plan(GenerateRequest(spec=spec(netlist_path="/nonexistent/x.spice")))
    with pytest.raises(UnsupportedOperation, match="template"):
        commands.generate_plan(GenerateRequest(spec=spec()))
    with pytest.raises(UnsupportedOperation, match="outputs"):
        commands.generate_plan(GenerateRequest(spec=spec(), template="ota5", outputs=["lef"]))


def test_verify_and_export_steps() -> None:
    assert commands.drc_steps(DrcRequest(layout_path="current")) == ["drc"]
    assert commands.drc_steps(DrcRequest(layout_path="amp")) == ["open amp", "drc"]
    assert commands.lvs_steps(LvsRequest(layout_path="amp", netlist_path="x")) == [
        "open amp",
        "lvs",
    ]
    assert commands.export_gds_steps(ExportLayoutRequest(layout_path=".", cell="M1")) == [
        "export gds --cell M1"
    ]
    with pytest.raises(UnsupportedOperation):
        commands.drc_steps(DrcRequest(layout_path="a.gds"))
    assert commands.import_steps(ImportGdsRequest(gds_path="exports/x.cell.json")) == [
        "import exports/x.cell.json"
    ]
    with pytest.raises(UnsupportedOperation):
        commands.import_steps(ImportGdsRequest(gds_path="x.gds"))


def test_generated_commands_exist_in_fixture() -> None:
    """Every verb and flag we emit is in the vendored command table."""
    cons = Constraints(
        matching_groups=[MatchingGroup(devices=["A", "B"], style=PlacementStyle.INTERDIGITATED)]
    )
    req = GenerateRequest(
        spec=spec(constraints=cons),
        template="ota5",
        options={"drc": True, "lvs": True, "placer": "P", "router": "R"},
    )
    steps = commands.generate_plan(req).steps + ["open x", "export gds --cell c", "import f"]
    steps += ["ls samples"]
    for step in steps:
        words = step.split()
        spec_ = TABLE[words[0]]
        for w in words:
            if w.startswith("--"):
                assert w[2:] in spec_["valued"] + spec_["flags"], step


# ------------------------------------------------------------------ parsers


def _r(*lines: tuple[str, str]) -> CommandReply:
    return CommandReply.from_json("x", reply(list(lines)))


def test_parse_drc() -> None:
    clean = parsers.parse_drc(_r(("in", "drc"), ("ok", "DRC clean (klayout, 3.2 s)")))
    assert clean and clean.clean and clean.violations == 0
    bad = parsers.parse_drc(
        _r(
            ("error", "DRC: 3 violation(s)"),
            ("plain", "rule    count"),
            ("plain", "M1.a    2"),
            ("plain", "Cnt.b    1"),
        )
    )
    assert bad and bad.violations == 3 and bad.by_rule == {"M1.a": 2, "Cnt.b": 1}
    assert parsers.parse_drc(_r(("plain", "nothing"))) is None


def test_parse_lvs() -> None:
    m = parsers.parse_lvs(_r(("ok", "LVS match (klayout, 1.0 s)")))
    assert m and m.match
    bad = parsers.parse_lvs(_r(("error", "LVS mismatch: 2 differ")))
    assert bad and not bad.match and bad.verdict == "mismatch"


def test_parse_samples() -> None:
    rep = _r(
        ("plain", "sample    devices  process    title"),
        ("plain", "ota5      6        ihpSG13G2  Five-transistor OTA"),
        ("plain", "telescopic  10     ihpSG13G2  Telescopic OTA"),
    )
    t = parsers.parse_samples(rep)
    assert [x.name for x in t] == ["ota5", "telescopic"]
    assert t[0].description == "Five-transistor OTA" and t[0].pdks == ["ihpSG13G2"]


# ------------------------------------------------------------------ client


@respx.mock
async def test_auth_header_and_session_pinning() -> None:
    route = respx.post(f"{URL}/api/cmd").mock(
        return_value=httpx.Response(200, json=reply([("ok", "fine")]))
    )
    async with CommandClient(URL, "aicl_t") as c:
        out = await c.run("area; nets")
    assert len(out) == 2 and route.call_count == 2
    first, second = route.calls[0].request, route.calls[1].request
    assert first.headers["authorization"] == "Bearer aicl_t"
    assert "x-aicl-session" not in first.headers
    assert second.headers["x-aicl-session"] == "a" * 32
    assert json.loads(first.content) == {"command": "area"}


@respx.mock
async def test_stop_on_error() -> None:
    respx.post(f"{URL}/api/cmd").mock(
        return_value=httpx.Response(200, json=reply([("error", "no cell")], ok=False))
    )
    async with CommandClient(URL, "t") as c:
        out = await c.run("move; place")
    assert len(out) == 1 and not out[0].ok


@respx.mock
async def test_retry_on_429() -> None:
    waits: list[float] = []

    async def fake_sleep(s: float) -> None:
        waits.append(s)

    respx.post(f"{URL}/api/cmd").mock(
        side_effect=[
            httpx.Response(429, json={"detail": "slow"}, headers={"Retry-After": "7"}),
            httpx.Response(200, json=reply([("ok", "done")])),
        ]
    )
    async with CommandClient(URL, "t", sleep=fake_sleep) as c:
        out = await c.run("area")
    assert waits == [7.0] and out[0].ok


@respx.mock
async def test_429_gives_up() -> None:
    async def nosleep(_: float) -> None: ...

    respx.post(f"{URL}/api/cmd").mock(
        return_value=httpx.Response(429, json={"detail": "budget"}, headers={"Retry-After": "3600"})
    )
    async with CommandClient(URL, "t", sleep=nosleep) as c:
        with pytest.raises(AiclRateLimited) as ei:
            await c.run("area")
    assert ei.value.retry_after == 3600


@pytest.mark.parametrize(
    ("status", "exc"),
    [(401, AiclAuthError), (403, AiclScopeError), (503, AiclServerError), (504, AiclServerError)],
)
@respx.mock
async def test_error_mapping(status: int, exc: type[Exception]) -> None:
    respx.post(f"{URL}/api/cmd").mock(return_value=httpx.Response(status, json={"detail": "no"}))
    async with CommandClient(URL, "t") as c:
        with pytest.raises(exc, match="no"):
            await c.run("area")


@respx.mock
async def test_connection_error() -> None:
    respx.post(f"{URL}/api/cmd").mock(side_effect=httpx.ConnectError("refused"))
    async with CommandClient(URL, "t") as c:
        with pytest.raises(AiclConnectionError):
            await c.run("area")


@respx.mock
async def test_files_are_sent_in_the_body() -> None:
    route = respx.post(f"{URL}/api/cmd").mock(
        return_value=httpx.Response(200, json=reply([("ok", "fine")]))
    )
    async with CommandClient(URL, "t") as c:
        await c.run("build a.spice", files={"a.spice": "R1 a b 1k"})
        await c.run("area")
    assert json.loads(route.calls[0].request.content) == {
        "command": "build a.spice",
        "files": {"a.spice": "R1 a b 1k"},
    }
    assert json.loads(route.calls[1].request.content) == {"command": "area"}


# ------------------------------------------------------------------ backend


@respx.mock
async def test_probe(ctx: BackendContext) -> None:
    respx.get(f"{URL}/api/health").mock(
        return_value=httpx.Response(200, json={"ok": True, "auth": "password", "edition": "local"})
    )
    respx.post(f"{URL}/api/cmd").mock(
        return_value=httpx.Response(200, json=reply([("plain", "commands")]))
    )
    respx.get(f"{URL}/api/runners/status").mock(return_value=httpx.Response(404))
    res = await AiclBackend().probe(ctx)
    assert res.available and res.version == "local" and res.details["token_ok"] is True
    assert res.details["runners"]["available"] is False  # older editor: 404, not an error


@respx.mock
async def test_probe_down(ctx: BackendContext) -> None:
    respx.get(f"{URL}/api/health").mock(side_effect=httpx.ConnectError("refused"))
    res = await AiclBackend().probe(ctx)
    assert not res.available and "error" in res.details


@respx.mock
async def test_full_generate_flow(ctx: BackendContext) -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        cmd = json.loads(request.content)["command"]
        sent.append(cmd)
        if cmd == "drc":
            return httpx.Response(
                200, json=reply([("in", cmd), ("ok", "DRC clean (klayout, 2.0 s)")])
            )
        if cmd == "lvs":
            return httpx.Response(
                200, json=reply([("in", cmd), ("ok", "LVS match (klayout, 1.0 s)")])
            )
        if cmd.startswith("export gds"):
            return httpx.Response(200, json=reply([("ok", "ota5.gds (2 kB)")], files=[gds_file()]))
        return httpx.Response(200, json=reply([("in", cmd), ("ok", "ok")]))

    respx.post(f"{URL}/api/cmd").mock(side_effect=handler)
    req = GenerateRequest(spec=spec(), template="ota5", options={"drc": True, "lvs": True})
    res = await AiclBackend().handle("generator.generate", req, ctx)
    assert res.ok, res.messages
    assert sent == [
        "build --sample ota5 --process ihpSG13G2 --into new --name aicdo_ota5",
        "legalize",
        "route",
        "drc",
        "lvs",
        "export gds",
        "close aicdo_ota5",
    ]
    gds = [a for a in res.artifacts if a.kind == ArtifactKind.GDS]
    assert len(gds) == 1
    assert Path(gds[0].path).read_bytes() == GDS
    assert gds[0].metadata["drc_violations"] == 0 and gds[0].metadata["lvs_match"] is True
    assert "DRC clean" in res.messages


@respx.mock
async def test_generate_custom_netlist_sends_files_with_build_only(ctx: BackendContext) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if body["command"].startswith("export gds"):
            return httpx.Response(200, json=reply([("ok", "x.gds")], files=[gds_file()]))
        return httpx.Response(200, json=reply([("in", body["command"]), ("ok", "ok")]))

    respx.post(f"{URL}/api/cmd").mock(side_effect=handler)
    nl = Netlist.from_spice(".subckt ota5 a b\nR1 a b 1k\n.ends\n")
    res = await AiclBackend().handle(
        "generator.generate", GenerateRequest(spec=spec(netlist=nl)), ctx
    )
    assert res.ok, res.messages
    assert bodies[0]["command"] == (
        "build aicdo_ota5.spice --process ihpSG13G2 --into new --name aicdo_ota5"
    )
    assert ".subckt" in bodies[0]["files"]["aicdo_ota5.spice"]
    assert all("files" not in b for b in bodies[1:])
    assert bodies[-1]["command"] == "close aicdo_ota5"


@respx.mock
async def test_generate_closes_canvas_after_failure_and_can_keep_it(ctx: BackendContext) -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        cmd = json.loads(request.content)["command"]
        sent.append(cmd)
        if cmd == "route":
            return httpx.Response(200, json=reply([("error", "route failed")], ok=False))
        if cmd.startswith("export gds"):
            return httpx.Response(200, json=reply([("ok", "x.gds")], files=[gds_file()]))
        return httpx.Response(200, json=reply([("in", cmd), ("ok", "ok")]))

    respx.post(f"{URL}/api/cmd").mock(side_effect=handler)
    b = AiclBackend()
    res = await b.handle("generator.generate", GenerateRequest(spec=spec(), template="ota5"), ctx)
    assert not res.ok and sent[-1] == "close aicdo_ota5"

    sent.clear()
    req = GenerateRequest(
        spec=spec(), template="ota5", options={"keep_canvas": True, "canvas": "mine"}
    )
    await b.handle("generator.generate", req, ctx)
    assert sent[0].endswith("--into new --name mine")
    assert not any(c.startswith("close") for c in sent)


@respx.mock
async def test_generate_step_failure(ctx: BackendContext) -> None:
    respx.post(f"{URL}/api/cmd").mock(
        return_value=httpx.Response(200, json=reply([("error", "no example x")], ok=False))
    )
    req = GenerateRequest(spec=spec(), template="x")
    res = await AiclBackend().handle("generator.generate", req, ctx)
    assert not res.ok and "no example x" in res.messages[-1]


@respx.mock
async def test_http_error_becomes_failed_result(ctx: BackendContext) -> None:
    respx.post(f"{URL}/api/cmd").mock(
        return_value=httpx.Response(401, json={"detail": "bad token"})
    )
    res = await AiclBackend().handle("verify.drc", DrcRequest(layout_path="current"), ctx)
    assert not res.ok and "bad token" in res.messages[0]


@respx.mock
async def test_drc_lvs_ops(ctx: BackendContext) -> None:
    respx.post(f"{URL}/api/cmd").mock(
        side_effect=lambda r: httpx.Response(
            200,
            json=reply(
                [("error", "DRC: 2 violation(s)"), ("plain", "rule  count"), ("plain", "M1.a  2")]
                if json.loads(r.content)["command"] == "drc"
                else [("error", "LVS mismatch")]
            ),
        )
    )
    b = AiclBackend()
    drc = await b.handle("verify.drc", DrcRequest(layout_path="current"), ctx)
    assert drc.ok and drc.violations == 2  # type: ignore[attr-defined]
    lvs = await b.handle("verify.lvs", LvsRequest(layout_path="current", netlist_path="x"), ctx)
    assert lvs.ok and lvs.match is False  # type: ignore[attr-defined]


@respx.mock
async def test_export_gds_and_list_templates(ctx: BackendContext, tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        cmd = json.loads(request.content)["command"]
        if cmd == "ls samples":
            return httpx.Response(
                200,
                json=reply(
                    [
                        ("plain", "sample  devices  process    title"),
                        ("plain", "ota5    6        ihpSG13G2  Five-transistor OTA"),
                    ]
                ),
            )
        return httpx.Response(200, json=reply([("ok", "x")], files=[gds_file()]))

    respx.post(f"{URL}/api/cmd").mock(side_effect=handler)
    b = AiclBackend()
    out = tmp_path / "o" / "x.gds"
    res = await b.handle(
        "layout.export_gds", ExportLayoutRequest(layout_path="current", out_path=str(out)), ctx
    )
    assert res.ok and out.read_bytes() == GDS
    lt = await b.handle("generator.list_templates", ListTemplatesRequest(pdk="ihp-sg13g2"), ctx)
    assert [t.name for t in lt.templates] == ["ota5"]  # type: ignore[attr-defined]
    none = await b.handle("generator.list_templates", ListTemplatesRequest(pdk="other"), ctx)
    assert none.templates == []  # type: ignore[attr-defined]


async def test_unsupported(ctx: BackendContext) -> None:
    with pytest.raises(UnsupportedOperation):
        await AiclBackend().handle("netlist.export", DrcRequest(layout_path="x"), ctx)


def test_capabilities_and_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    b = AiclBackend()
    assert set(b.capabilities()) == {
        "generator.generate",
        "generator.list_templates",
        "layout.export_gds",
        "layout.import_gds",
        "layout.create_from_netlist",
        "layout.place",
        "layout.route",
        "layout.release",
        "verify.drc",
        "verify.lvs",
        "sim.run",
    }
    monkeypatch.setenv("AICDO_AICL_TOKEN", "envtok")
    c = AiclBackend.client(BackendContext(project_root=tmp_path, run_dir=tmp_path))
    assert c.token == "envtok" and c.url == "http://127.0.0.1:8781"


# ------------------------------------------------------------------ stage ops

SESSION = LayoutRef(kind="session", backend="aicl-copilot-studio", canvas="aicdo_ota5")


def _bare(res: Any) -> LayoutRef:
    """The layout ref without the saved-GDS `preview_path` every AICL job now records."""
    ref = res.layout
    assert ref.preview_path and Path(ref.preview_path).is_file()
    return ref.model_copy(update={"preview_path": None})  # type: ignore[no-any-return]


CANVAS_TABLE = "canvas        process    cells\naicdo_ota5   ihpSG13G2  3      active"
SPICE = ".subckt ota5 a b\nR1 a b 1k\n.ends\n"


def editor(canvases: list[str], sent: list[dict[str, Any]], fail: str = "") -> Any:
    """A tiny fake editor: tracks open canvases, answers the stage commands."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        cmd = body["command"]
        sent.append(body)
        if cmd == fail:
            return httpx.Response(200, json=reply([("error", "boom")], ok=False))
        if cmd == "ls canvases":
            if not canvases:
                return httpx.Response(200, json=reply([("plain", "no canvases")]))
            rows = ["canvas        process    cells"] + [f"{c}  ihpSG13G2  3" for c in canvases]
            return httpx.Response(200, json=reply([("plain", r) for r in rows]))
        if cmd.startswith("close "):
            canvases.remove(cmd.split()[1].strip("'"))
        if cmd.startswith("export gds"):
            return httpx.Response(200, json=reply([("ok", "ota5.gds")], files=[gds_file()]))
        return httpx.Response(200, json=reply([("in", cmd), ("ok", "ok")]))

    return handler


def test_parse_canvases() -> None:
    def rep(text: str) -> CommandReply:
        return CommandReply.from_json(
            "ls canvases", reply([("plain", t) for t in text.split("\n")])
        )

    assert parsers.parse_canvases(rep(CANVAS_TABLE)) == ["aicdo_ota5"]
    assert parsers.parse_canvases(rep("no canvases")) == []


def test_capabilities_advertise_stage_ops() -> None:
    caps = AiclBackend().capabilities()
    for op in ("layout.create_from_netlist", "layout.place", "layout.route", "layout.release"):
        assert caps[op].features["session"] is True
    assert "session ref" in caps["layout.place"].note
    assert caps["layout.route"].features["export_gds"] is True


@respx.mock
async def test_create_from_netlist_builds_onto_named_canvas(ctx: BackendContext) -> None:
    sent: list[dict[str, Any]] = []
    canvases: list[str] = []
    respx.post(f"{URL}/api/cmd").mock(side_effect=editor(canvases, sent))
    req = CreateFromNetlistRequest(netlist_text=SPICE, name="ota5", options={"arrange": "as built"})
    res = await AiclBackend().handle("layout.create_from_netlist", req, ctx)
    assert res.ok, res.messages
    assert _bare(res) == SESSION
    cmds = [b["command"] for b in sent]
    assert cmds == [
        "ls canvases",
        "build aicdo_ota5.spice --process ihpSG13G2 --no-place --into new --name aicdo_ota5",
        "open aicdo_ota5",
        "export gds boundary=on labels=ports",  # the saved GDS
    ]
    assert ".subckt ota5" in sent[1]["files"]["aicdo_ota5.spice"]
    assert "close aicdo_ota5" not in cmds  # the canvas stays open


CELLS = (
    "cell kind x y w h orient\n"
    "XM1 nmos 0 0 10 4 R0\nXM2 nmos 0 0 10 4 R0\nXM3 pmos 0 0 10 4 R0\n3 cell(s)"
)


def cells_editor(sent: list[dict[str, Any]]) -> Any:
    base = editor([], sent)

    def handler(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content)["command"] == "ls cells":
            sent.append({"command": "ls cells"})
            return httpx.Response(200, json=reply([("plain", r) for r in CELLS.split("\n")]))
        return base(request)  # type: ignore[no-any-return]

    return handler


@respx.mock
async def test_create_arranges_side_by_side_by_default(ctx: BackendContext) -> None:
    sent: list[dict[str, Any]] = []
    respx.post(f"{URL}/api/cmd").mock(side_effect=cells_editor(sent))
    req = CreateFromNetlistRequest(netlist_text=SPICE, name="ota5")
    res = await AiclBackend().handle("layout.create_from_netlist", req, ctx)
    assert res.ok, res.messages
    cmds = [b["command"] for b in sent]
    assert "place --from aicdo_arrange.json" in cmds
    assert not any(c.startswith(("legalize", "place --placer")) or c == "place" for c in cmds)
    body = next(b for b in sent if "place --from" in b["command"])["files"]["aicdo_arrange.json"]
    rows = json.loads(body)["instances"]
    # total area (10+2)*(4+2)*3 = 216 -> row width ~14.7 um: one cell per row, gap 2 um
    assert [(r["name"], r["x"], r["y"]) for r in rows] == [
        ("XM1", 0, 0),
        ("XM2", 0, 6000),
        ("XM3", 0, 12000),
    ]
    saved = "export gds boundary=on labels=ports"
    assert cmds.index("place --from aicdo_arrange.json") < cmds.index(saved)
    assert any("side by side" in m for m in res.messages)


@respx.mock
async def test_create_arrange_as_built_sends_no_place_from(ctx: BackendContext) -> None:
    sent: list[dict[str, Any]] = []
    respx.post(f"{URL}/api/cmd").mock(side_effect=cells_editor(sent))
    req = CreateFromNetlistRequest(netlist_text=SPICE, name="ota5", options={"arrange": "as built"})
    res = await AiclBackend().handle("layout.create_from_netlist", req, ctx)
    assert res.ok, res.messages
    assert not any("place --from" in b["command"] or b["command"] == "ls cells" for b in sent)


def test_arrange_rows_wrap_into_a_square_block() -> None:
    from aicdo.backends.aicl.placement import CellRow, arrange_rows

    cells = [CellRow(f"M{i}", "nmos", 5, 5, 4, 2, "R0") for i in range(6)]
    rows = arrange_rows(cells)
    assert [r[0] for r in rows] == [c.name for c in cells]
    assert rows[0][1:3] == (0, 0) and rows[1][1:3] == (6000, 0)  # 4 um + 2 um gap
    assert len({r[2] for r in rows}) > 1  # wrapped


async def test_cell_algorithm_has_arrange_option(ctx: BackendContext) -> None:
    (alg,) = await AiclBackend().algorithms("cell", ctx)
    prop = alg.options_schema["properties"]["arrange"]
    assert prop["enum"] == ["side by side", "as built"] and prop["default"] == "side by side"


@respx.mock
async def test_create_from_netlist_path_canvas_option_and_existing_canvas(
    ctx: BackendContext, tmp_path: Path
) -> None:
    sent: list[dict[str, Any]] = []
    canvases = ["mine"]
    respx.post(f"{URL}/api/cmd").mock(side_effect=editor(canvases, sent))
    nl = tmp_path / "x.sp"
    nl.write_text(SPICE)
    req = CreateFromNetlistRequest(netlist_path=str(nl), name="ota5", options={"canvas": "mine"})
    res = await AiclBackend().handle("layout.create_from_netlist", req, ctx)
    assert res.ok and res.layout.canvas == "mine"  # type: ignore[attr-defined]
    assert [b["command"] for b in sent][:2] == ["ls canvases", "close mine"]
    assert sent[2]["command"].endswith("--into new --name mine")
    assert "closed existing canvas mine" in res.messages


@respx.mock
async def test_create_failure_reports(ctx: BackendContext) -> None:
    build = "build aicdo_ota5.spice --process ihpSG13G2 --no-place --into new --name aicdo_ota5"
    respx.post(f"{URL}/api/cmd").mock(side_effect=editor([], [], fail=build))
    req = CreateFromNetlistRequest(netlist_text=SPICE, name="ota5")
    res = await AiclBackend().handle("layout.create_from_netlist", req, ctx)
    assert not res.ok and "boom" in res.messages[-1]


@respx.mock
async def test_place_groups_place_legalize(ctx: BackendContext) -> None:
    sent: list[dict[str, Any]] = []
    respx.post(f"{URL}/api/cmd").mock(side_effect=editor(["aicdo_ota5"], sent))
    cons = Constraints(
        matching_groups=[
            MatchingGroup(name="dp", devices=["M1", "M2"], style=PlacementStyle.INTERDIGITATED)
        ]
    )
    req = PlaceRequest(layout=SESSION, placer="RCA", constraints=cons)
    res = await AiclBackend().handle("layout.place", req, ctx)
    assert res.ok, res.messages
    assert _bare(res) == SESSION
    assert [b["command"] for b in sent] == [
        "ls canvases",
        "open aicdo_ota5",
        "group M1,M2 --as interdigitated --name dp",
        "place --placer RCA",
        "legalize",
        "open aicdo_ota5",
        "export placement",  # the placement handoff export; an editor without it is tolerated
        "open aicdo_ota5",
        "export gds boundary=on labels=ports",  # the saved GDS
    ]
    assert any("placement export unavailable" in m for m in res.messages)


@respx.mock
async def test_place_rejects_non_session_ref(ctx: BackendContext) -> None:
    gds = LayoutRef(kind="gds", path="/tmp/x.gds")
    with pytest.raises(UnsupportedOperation, match="session"):
        await AiclBackend().handle("layout.place", PlaceRequest(layout=gds), ctx)
    other = LayoutRef(kind="session", backend="other", canvas="c")
    with pytest.raises(UnsupportedOperation, match="session"):
        await AiclBackend().handle("layout.route", RouteRequest(layout=other), ctx)


@respx.mock
async def test_route_with_nets_router_and_gds_export(ctx: BackendContext) -> None:
    sent: list[dict[str, Any]] = []
    respx.post(f"{URL}/api/cmd").mock(side_effect=editor(["aicdo_ota5"], sent))
    req = RouteRequest(
        layout=SESSION, router="DIRECT", nets=["vout", "n1"], options={"export_gds": True}
    )
    res = await AiclBackend().handle("layout.route", req, ctx)
    assert res.ok, res.messages
    assert [b["command"] for b in sent] == [
        "ls canvases",
        "open aicdo_ota5",
        "route vout,n1 --router DIRECT",
        "export gds",
    ]
    gds = [a for a in res.artifacts if a.kind == ArtifactKind.GDS]
    assert len(gds) == 1 and Path(gds[0].path).read_bytes() == GDS
    assert _bare(res) == SESSION


@respx.mock
async def test_route_without_export_and_failure(ctx: BackendContext) -> None:
    sent: list[dict[str, Any]] = []
    respx.post(f"{URL}/api/cmd").mock(side_effect=editor(["aicdo_ota5"], sent, fail="route"))
    res = await AiclBackend().handle("layout.route", RouteRequest(layout=SESSION), ctx)
    assert not res.ok and "boom" in res.messages[0]
    assert not any(b["command"].startswith("export") for b in sent)


@respx.mock
async def test_release_closes_canvas_and_is_idempotent(ctx: BackendContext) -> None:
    sent: list[dict[str, Any]] = []
    canvases = ["aicdo_ota5"]
    respx.post(f"{URL}/api/cmd").mock(side_effect=editor(canvases, sent))
    res = await AiclBackend().handle("layout.release", ReleaseRequest(layout=SESSION), ctx)
    assert res.ok and canvases == []
    assert [b["command"] for b in sent] == ["ls canvases", "close aicdo_ota5"]
    again = await AiclBackend().handle("layout.release", ReleaseRequest(layout=SESSION), ctx)
    assert again.ok and "not open" in again.messages[0]


@respx.mock
async def test_place_recreates_a_lost_canvas_from_the_netlist(
    ctx: BackendContext, tmp_path: Path
) -> None:
    sent: list[dict[str, Any]] = []
    canvases: list[str] = []  # the editor restarted: the session canvas is gone
    respx.post(f"{URL}/api/cmd").mock(side_effect=editor(canvases, sent))
    nl = tmp_path / "ota5.sp"
    nl.write_text(SPICE)
    req = PlaceRequest(layout=SESSION, name="ota5", netlist_path=str(nl))
    res = await AiclBackend().handle("layout.place", req, ctx)
    assert res.ok, res.messages
    cmds = [b["command"] for b in sent]
    assert cmds[0] == "ls canvases"
    assert any(c.startswith("build ") and c.endswith("--name aicdo_ota5") for c in cmds)
    assert cmds.index("open aicdo_ota5") > next(
        i for i, c in enumerate(cmds) if c.startswith("build ")
    )
    assert "recreated it from the netlist" in res.messages[0]
    assert _bare(res) == SESSION


@respx.mock
async def test_place_or_route_of_a_lost_canvas_without_netlist_fails_clearly(
    ctx: BackendContext,
) -> None:
    sent: list[dict[str, Any]] = []
    respx.post(f"{URL}/api/cmd").mock(side_effect=editor([], sent))
    res = await AiclBackend().handle("layout.place", PlaceRequest(layout=SESSION), ctx)
    assert not res.ok and "not open in the AICL editor" in res.messages[0]
    assert "Cell creation" in res.messages[0]
    res = await AiclBackend().handle("layout.route", RouteRequest(layout=SESSION), ctx)
    assert not res.ok and "run Placing again" in res.messages[0]
    assert not any(b["command"].startswith("open") for b in sent)


# ------------------------------------------------------------------ saved GDS of a session canvas


@respx.mock
async def test_export_of_a_lost_canvas_uses_the_saved_gds(
    ctx: BackendContext, tmp_path: Path
) -> None:
    sent: list[dict[str, Any]] = []
    respx.post(f"{URL}/api/cmd").mock(side_effect=editor([], sent))  # editor restarted: no canvas
    saved = tmp_path / "7-place" / "aicdo_ota5_canvas.gds"
    saved.parent.mkdir()
    saved.write_bytes(GDS)
    req = ExportLayoutRequest(
        layout_path="aicdo_ota5", out_path=str(tmp_path / "out.gds"), fallback_gds=str(saved)
    )
    res = await AiclBackend().handle("layout.export_gds", req, ctx)
    assert res.ok, res.messages
    assert res.messages == [
        "canvas aicdo_ota5 is not open in the AICL editor; "
        "exported the GDS saved after job 7-place"
    ]
    assert (tmp_path / "out.gds").read_bytes() == GDS
    assert [b["command"] for b in sent] == ["ls canvases"]  # no failing `open`


@respx.mock
async def test_export_of_a_lost_canvas_without_saved_gds_explains(ctx: BackendContext) -> None:
    respx.post(f"{URL}/api/cmd").mock(side_effect=editor([], []))
    res = await AiclBackend().handle(
        "layout.export_gds", ExportLayoutRequest(layout_path="aicdo_ota5"), ctx
    )
    assert not res.ok
    msg = res.messages[0]
    assert "aicdo_ota5 is not open in the AICL editor" in msg
    assert "run Placing or Routing with AICL again" in msg and msg != "no GDS"


@respx.mock
async def test_export_of_an_open_canvas_is_unchanged(ctx: BackendContext, tmp_path: Path) -> None:
    sent: list[dict[str, Any]] = []
    respx.post(f"{URL}/api/cmd").mock(side_effect=editor(["aicdo_ota5"], sent))
    req = ExportLayoutRequest(
        layout_path="aicdo_ota5", out_path=str(tmp_path / "o.gds"), fallback_gds="/nope.gds"
    )
    res = await AiclBackend().handle("layout.export_gds", req, ctx)
    assert res.ok and (tmp_path / "o.gds").read_bytes() == GDS
    assert [b["command"] for b in sent] == ["ls canvases", "open aicdo_ota5", "export gds"]


@respx.mock
async def test_route_reuses_its_own_gds_as_preview(ctx: BackendContext) -> None:
    sent: list[dict[str, Any]] = []
    respx.post(f"{URL}/api/cmd").mock(side_effect=editor(["aicdo_ota5"], sent))
    req = RouteRequest(layout=SESSION, router="DIRECT", options={"export_gds": True})
    res = await AiclBackend().handle("layout.route", req, ctx)
    assert res.ok, res.messages
    gds = [a for a in res.artifacts if a.kind == ArtifactKind.GDS]
    assert res.layout.preview_path == gds[0].path  # type: ignore[attr-defined]
    assert [b["command"] for b in sent].count("export gds") == 1  # not exported twice


@respx.mock
async def test_place_replaces_the_stale_preview_of_the_incoming_ref(
    ctx: BackendContext, tmp_path: Path
) -> None:
    respx.post(f"{URL}/api/cmd").mock(side_effect=editor(["aicdo_ota5"], []))
    old = tmp_path / "old.gds"
    old.write_bytes(b"old")
    req = PlaceRequest(layout=SESSION.model_copy(update={"preview_path": str(old)}))
    res = await AiclBackend().handle("layout.place", req, ctx)
    assert res.ok, res.messages
    assert res.layout.preview_path != str(old)  # type: ignore[attr-defined]
    assert Path(res.layout.preview_path).read_bytes() == GDS  # type: ignore[attr-defined]


@respx.mock
async def test_drc_lvs_of_a_lost_canvas_say_why(ctx: BackendContext) -> None:
    sent: list[dict[str, Any]] = []
    respx.post(f"{URL}/api/cmd").mock(side_effect=editor([], sent))  # the canvas is gone
    b = AiclBackend()
    drc = await b.handle("verify.drc", DrcRequest(layout_path="aicdo_ota_ho"), ctx)
    assert not drc.ok and "not open in the AICL editor" in drc.messages[0]
    assert "run Routing (or Placing) with AICL again" in drc.messages[0]
    lvs = await b.handle(
        "verify.lvs", LvsRequest(layout_path="aicdo_ota_ho", netlist_path="x"), ctx
    )
    assert not lvs.ok and "AICL LVS checks an open canvas" in lvs.messages[0]
    assert not any(s["command"].startswith("open") for s in sent)


def verify_editor(canvases: list[str], sent: list[dict[str, Any]]) -> Any:
    base = editor(canvases, sent)

    def handler(request: httpx.Request) -> httpx.Response:
        cmd = json.loads(request.content)["command"]
        if cmd.startswith("verify drc") or cmd == "drc":
            sent.append(json.loads(request.content))
            return httpx.Response(200, json=reply([("ok", "DRC clean (klayout, 1 s)")]))
        if cmd.startswith("verify lvs") or cmd == "lvs":
            sent.append(json.loads(request.content))
            return httpx.Response(200, json=reply([("ok", "LVS match (klayout, 1 s)")]))
        return base(request)  # type: ignore[no-any-return]

    return handler


@respx.mock
async def test_drc_lvs_of_a_lost_canvas_check_the_saved_gds(
    ctx: BackendContext, tmp_path: Path
) -> None:
    sent: list[dict[str, Any]] = []
    respx.post(f"{URL}/api/cmd").mock(side_effect=verify_editor([], sent))  # canvas gone
    saved = tmp_path / "9-route" / "aicdo_ota5_canvas.gds"
    saved.parent.mkdir()
    saved.write_bytes(GDS)
    nl = tmp_path / "n.sp"
    nl.write_text(SPICE)
    b = AiclBackend()
    warn = (
        "warning: canvas aicdo_ota5 is not open in the AICL editor; "
        "checked the GDS saved after job 9-route"
    )
    drc = await b.handle(
        "verify.drc", DrcRequest(layout_path="aicdo_ota5", fallback_gds=str(saved)), ctx
    )
    assert drc.ok and drc.messages[0] == warn and "DRC clean" in drc.messages[1]
    lvs = await b.handle(
        "verify.lvs",
        LvsRequest(
            layout_path="aicdo_ota5", netlist_path=str(nl), top="ota5", fallback_gds=str(saved)
        ),
        ctx,
    )
    assert lvs.ok and lvs.messages[0] == warn and lvs.match is True  # type: ignore[attr-defined]
    cmds = [s["command"] for s in sent]
    assert any(c.startswith("verify drc --gds ") for c in cmds)
    lvs_cmd = next(c for c in cmds if c.startswith("verify lvs --gds "))
    assert "--netlist" in lvs_cmd
    assert not any(c.startswith("open") for c in cmds)


@respx.mock
async def test_lvs_of_the_saved_gds_gets_a_flat_m_card_netlist_named_like_the_canvas(
    ctx: BackendContext, tmp_path: Path
) -> None:
    sent: list[dict[str, Any]] = []
    respx.post(f"{URL}/api/cmd").mock(side_effect=verify_editor([], sent))
    saved = tmp_path / "9-route" / "c.gds"
    saved.parent.mkdir()
    saved.write_bytes(GDS)
    nl = tmp_path / "n.sp"
    nl.write_text(
        ".subckt ota5 a b\nXM1 a b b b sg13_lv_nmos w=4u l=0.5u\nR1 a b 1k\n.ends ota5\n"
    )
    req = LvsRequest(
        layout_path="aicdo_ota5", netlist_path=str(nl), top="ota5", fallback_gds=str(saved)
    )
    res = await AiclBackend().handle("verify.lvs", req, ctx)
    assert res.ok, res.messages
    cmd = next(s for s in sent if s["command"].startswith("verify lvs"))
    assert "--top aicdo_ota5" in cmd["command"]
    text = next(v for k, v in cmd["files"].items() if k.endswith(".spice"))
    assert ".subckt aicdo_ota5 a b" in text
    assert "MM1 a b b b sg13_lv_nmos" in text and "XM1" not in text
    assert "R1 a b" in text


@respx.mock
async def test_saved_gds_export_falls_back_to_the_plain_export(ctx: BackendContext) -> None:
    sent: list[dict[str, Any]] = []
    respx.post(f"{URL}/api/cmd").mock(
        side_effect=editor(["aicdo_ota5"], sent, fail="export gds boundary=on labels=ports")
    )
    res = await AiclBackend().handle("layout.place", PlaceRequest(layout=SESSION), ctx)
    assert res.ok, res.messages
    cmds = [s["command"] for s in sent]
    assert cmds[-1] == "export gds" and "export gds boundary=on labels=ports" in cmds
    assert res.layout.preview_path  # type: ignore[attr-defined]


@respx.mock
async def test_drc_lvs_of_an_open_canvas_ignore_the_fallback(
    ctx: BackendContext, tmp_path: Path
) -> None:
    sent: list[dict[str, Any]] = []
    respx.post(f"{URL}/api/cmd").mock(side_effect=verify_editor(["aicdo_ota5"], sent))
    saved = tmp_path / "s.gds"
    saved.write_bytes(GDS)
    res = await AiclBackend().handle(
        "verify.drc", DrcRequest(layout_path="aicdo_ota5", fallback_gds=str(saved)), ctx
    )
    assert res.ok and not any("warning" in m for m in res.messages)
    assert "open aicdo_ota5" in [s["command"] for s in sent]


@respx.mock
async def test_drc_lvs_without_saved_gds_still_fail_clearly(ctx: BackendContext) -> None:
    respx.post(f"{URL}/api/cmd").mock(side_effect=verify_editor([], []))
    b = AiclBackend()
    for fb in (None, "/no/such.gds"):
        drc = await b.handle("verify.drc", DrcRequest(layout_path="c", fallback_gds=fb), ctx)
        assert not drc.ok and "no GDS was saved" in drc.messages[0]
        lvs = await b.handle(
            "verify.lvs", LvsRequest(layout_path="c", netlist_path="x", fallback_gds=fb), ctx
        )
        assert not lvs.ok and "no GDS was saved" in lvs.messages[0]


@respx.mock
async def test_sim_on_a_lost_canvas_fails_clearly(ctx: BackendContext) -> None:
    sent: list[dict[str, Any]] = []
    respx.post(f"{URL}/api/cmd").mock(
        side_effect=editor([], sent, fail="open aicdo_ota5")  # the editor refuses to open it
    )
    res = await AiclBackend().handle(
        "sim.run", SimRequest(netlist_path="session:aicdo_ota5"), ctx
    )
    assert not res.ok and "canvas aicdo_ota5 is not open" in res.messages[0]
    assert "run Routing (or Placing) with AICL again" in res.messages[0]


@respx.mock
async def test_sim_without_a_canvas_says_it_needs_one(ctx: BackendContext) -> None:
    """A design with no AICL canvas passes the netlist path; the error must not call it a canvas."""
    sent: list[dict[str, Any]] = []
    respx.post(f"{URL}/api/cmd").mock(side_effect=editor([], sent, fail="open /x/netlist.sp"))
    res = await AiclBackend().handle("sim.run", SimRequest(netlist_path="/x/netlist.sp"), ctx)
    assert not res.ok
    assert res.messages[0] == (
        "aicl sim failed: AICL simulation needs an AICL canvas: run Cell creation/Placing with "
        "aicl first"
    )
    assert "/x/netlist.sp" not in res.messages[0]


def _lvs_after_lost_canvas(netlist: str, tmp_path: Path, ctx: BackendContext) -> Any:
    saved = tmp_path / "7-route" / "aicdo_ota5_canvas.gds"
    saved.parent.mkdir(exist_ok=True)
    saved.write_bytes(GDS)
    net = tmp_path / "ota.sp"
    net.write_text(netlist)
    req = LvsRequest(
        layout_path="aicdo_ota5", netlist_path=str(net), top="ota", fallback_gds=str(saved)
    )
    return AiclBackend().handle("verify.lvs", req, ctx)


@respx.mock
async def test_lvs_warns_when_the_reference_cannot_be_flattened(
    ctx: BackendContext, tmp_path: Path
) -> None:
    """A FlattenError used to fall back to the unflattened reference without a word."""
    respx.post(f"{URL}/api/cmd").mock(
        side_effect=lambda r: httpx.Response(
            200,
            json=reply(
                [("ok", "x")]
                if json.loads(r.content)["command"] == "ls canvases"
                else [("error", "LVS mismatch")]
            ),
        )
    )
    bad = (  # m=2.5 cannot be applied: not a positive integer
        ".subckt cell a b vss\nXM1 a b vss vss sg13_lv_nmos w=1u l=0.13u ng=1 m=1\n.ends\n"
        ".subckt ota a b vss\nX1 a b vss cell m=2.5\n.ends\n"
    )
    res = await _lvs_after_lost_canvas(bad, tmp_path, ctx)
    text = " ".join(res.messages)
    assert "warning: the netlist could not be flattened (flattening failed" in text
    assert "unflattened reference is compared" in text
    ok = ".subckt ota a b vss\nXM1 a b vss vss sg13_lv_nmos w=1u l=0.13u ng=1 m=1\n.ends\n"
    res = await _lvs_after_lost_canvas(ok, tmp_path, ctx)
    assert "could not be flattened" not in " ".join(res.messages)
