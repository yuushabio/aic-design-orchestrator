from __future__ import annotations

import json
import shutil
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from aicdo.api import create_app
from aicdo.backends.core import CoreBackend
from aicdo.backends.fake import FakeBackend
from aicdo.backends.klayout.parsers import (
    parse_lyrdb_markers,
    parse_marker_value,
    split_rule_description,
)
from aicdo.backends.klayout.scripts import build_script
from aicdo.backends.registry import BackendRegistry
from aicdo.client import AicdoClient
from aicdo.core import layoutview as lv
from aicdo.core import runner
from aicdo.core.engine import Engine
from aicdo.core.runner import ToolResult
from tests.conftest import make_engine

V1 = "/api/v1"
FIX = Path(__file__).parent.parent / "fixtures" / "klayout"

LYP = """<?xml version='1.0' encoding='UTF-8'?>
<layer-properties>
  <properties>
    <frame-color>#ff0000</frame-color><fill-color>#00ff00</fill-color>
    <dither-pattern>I9</dither-pattern><name>Metal1.drawing</name><source>8/0@1</source>
  </properties>
  <properties>
    <name>group</name><source>*/*@*</source>
    <group-members>
      <frame-color>#0000ff</frame-color><fill-color>#0000ff</fill-color>
      <dither-pattern>I1</dither-pattern><name>Metal2.drawing</name><source>10/0@1</source>
    </group-members>
  </properties>
</layer-properties>
"""

# what the klayout script would write (layer 8/0 is in the lyp, 99/1 is not)
DUMP: dict[str, Any] = {
    "ok": True,
    "dbu": 0.001,
    "cell": "TOP",
    "tops": ["TOP"],
    "cells": [{"name": "SUB", "children": []}, {"name": "TOP", "children": ["SUB"]}],
    "bbox": [0, 0, 4000, 2000],
    "layers": [
        {"layer": 99, "datatype": 1, "gds_name": "", "boxes": [0, 0, 10, 10],
         "polys": [], "count": 1},
        {"layer": 8, "datatype": 0, "gds_name": "", "boxes": [0, 0, 4000, 500],
         "polys": [[0, 0, 0, 2000, 1000, 2000]], "count": 2},
    ],
    "labels": [{"text": "VDD", "layer": 8, "datatype": 0, "x": 5, "y": 6}],
    "total_shapes": 3,
    "shown_shapes": 3,
    "truncated": False,
}  # fmt: skip


class FakeKLayout:
    """Replaces `runner.run_tool`: writes DUMP to the `result` variable instead of running."""

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self.data = DUMP if data is None else data
        self.calls: list[list[str]] = []
        self.params: list[dict[str, Any]] = []

    async def __call__(self, argv: list[str], **_: Any) -> ToolResult:
        self.calls.append(list(argv))
        arg = {a.split("=", 1)[0]: a.split("=", 1)[1] for a in argv if "=" in a}
        self.params.append(json.loads(Path(arg["params"]).read_text()))
        result = arg["result"]
        Path(result).write_text(json.dumps(self.data))
        return ToolResult(argv=argv, returncode=0)


@pytest.fixture
def fake_klayout(monkeypatch: pytest.MonkeyPatch) -> FakeKLayout:
    fk = FakeKLayout()
    monkeypatch.setattr(runner, "run_tool", fk)
    return fk


def reg() -> BackendRegistry:
    r = BackendRegistry(discover=False)
    r.register(CoreBackend)
    r.register(FakeBackend)
    return r


@pytest.fixture
def eng(tmp_path: Path) -> Engine:
    return make_engine(tmp_path / "p", reg())


@pytest.fixture
def client(eng: Engine) -> Iterator[TestClient]:
    with TestClient(create_app(eng)) as c:
        yield c


def _design_with(eng: Engine, name: str, layout: dict[str, Any]) -> None:
    from aicdo.ir.layoutref import LayoutRef

    d = eng.designs.create(name, pdk=None, top="TOP")
    d.layout = LayoutRef.model_validate(layout)
    eng.designs.save(d)


# ---- pure parsing ------------------------------------------------------------------


def test_parse_lyp(tmp_path: Path) -> None:
    f = tmp_path / "t.lyp"
    f.write_text(LYP)
    layers = lv.parse_lyp(f)
    assert [e["key"] for e in layers] == ["8/0", "10/0"]  # the wildcard group is skipped
    assert layers[0] == {
        "key": "8/0", "name": "Metal1.drawing", "color": "#00ff00", "frame": "#ff0000",
        "pattern": "hatch-r",
    }  # fmt: skip
    assert layers[1]["pattern"] == "solid"


def test_style_merge_orders_lyp_first_then_palette(tmp_path: Path) -> None:
    f = tmp_path / "t.lyp"
    f.write_text(LYP)
    out = lv._styled(DUMP["layers"], lv.parse_lyp(f))
    assert [layer.key for layer in out] == ["8/0", "99/1"]
    assert out[0].name == "Metal1.drawing" and out[0].color == "#00ff00"
    assert out[1].name == "99/1" and out[1].color == lv.PALETTE[0]
    assert out[1].pattern == "solid"


def test_marker_values() -> None:
    ep = parse_marker_value("edge-pair: (0,0;0,1)/(1.5,0;1.5,-1)")
    assert [s["kind"] for s in ep] == ["edge", "edge"]
    assert ep[1]["points"] == [[1.5, 0.0], [1.5, -1.0]]
    assert parse_marker_value("polygon: (0,0;0,1;1,1)")[0]["points"][2] == [1.0, 1.0]
    assert parse_marker_value("box: (0,0;2,3)")[0]["kind"] == "box"
    path = parse_marker_value("path: (0,0;4,0) w=0.2 bx=0 ex=0 r=false")
    assert path[0]["points"] == [[0.0, 0.0], [4.0, 0.0]]
    assert parse_marker_value("text: ('abc')") == []
    assert parse_marker_value("garbage") == []


def test_parse_markers_fixture() -> None:
    m = parse_lyrdb_markers(FIX / "drc_two_cats.lyrdb")
    assert m["top_cell"] == "TOP"
    a, b = m["categories"]
    assert (a["name"], a["count"], len(a["items"]), a["description"]) == ("M1.a", 2, 2, "x")
    assert a["items"][1]["bbox"] == [5.0, 0.0, 6.0, 1.0]
    assert (b["name"], b["count"]) == ("M1.b", 1)  # quotes stripped
    assert parse_lyrdb_markers(FIX / "drc_clean.lyrdb")["categories"] == []
    capped = parse_lyrdb_markers(FIX / "drc_two_cats.lyrdb", max_items=1)
    assert capped["truncated"] and sum(c["count"] for c in capped["categories"]) == 3
    assert sum(len(c["items"]) for c in capped["categories"]) == 1


def test_view_script_is_valid_python() -> None:
    compile(build_script("layout.view_dump"), "view.py", "exec")


# ---- endpoints -----------------------------------------------------------------------


def test_view_gds_is_cached(
    client: TestClient, eng: Engine, tmp_path: Path, fake_klayout: FakeKLayout
) -> None:
    gds = tmp_path / "a.gds"
    gds.write_bytes(b"x")
    _design_with(eng, "d", {"kind": "gds", "path": str(gds), "cell": "TOP"})
    r = client.get(f"{V1}/designs/d/layout/view", params={"max_shapes": 5000})
    assert r.status_code == 200
    body = r.json()
    assert body["dbu"] == 0.001 and body["cell"] == "TOP" and body["bbox"] == [0, 0, 4000, 2000]
    assert [layer["key"] for layer in body["layers"]] == ["8/0", "99/1"]  # no PDK: palette
    assert body.get("nets") is None and body["truncated"] is False
    assert body["labels"][0]["text"] == "VDD"
    argv = fake_klayout.calls[0]
    assert argv[0] == "klayout" and "-b" in argv
    params = fake_klayout.params[0]
    assert params["cell"] == "TOP" and params["max_shapes"] == 5000
    assert client.get(f"{V1}/designs/d/layout/view", params={"max_shapes": 5000}).status_code == 200
    assert len(fake_klayout.calls) == 1  # served from the cache
    assert (eng.project.state_dir / "layoutview").is_dir()
    # a changed file or another cell is a cache miss
    gds.write_bytes(b"xy")
    client.get(f"{V1}/designs/d/layout/view", params={"max_shapes": 5000})
    client.get(f"{V1}/designs/d/layout/view", params={"max_shapes": 5000, "cell": "SUB"})
    assert len(fake_klayout.calls) == 3


def test_view_errors(
    client: TestClient, eng: Engine, tmp_path: Path, fake_klayout: FakeKLayout
) -> None:
    assert client.get(f"{V1}/designs/nope/layout/view").status_code == 404
    eng.designs.create("e", pdk=None, top=None)
    r = client.get(f"{V1}/designs/e/layout/view")
    assert r.status_code == 409 and "no layout" in r.json()["detail"]
    _design_with(eng, "r", {"kind": "align_run", "run_dir": str(tmp_path / "run")})
    r = client.get(f"{V1}/designs/r/layout/view")
    assert r.status_code == 409 and "no GDS yet" in r.json()["detail"]
    _design_with(eng, "m", {"kind": "gds", "path": str(tmp_path / "missing.gds")})
    assert client.get(f"{V1}/designs/m/layout/view").status_code == 404
    assert not fake_klayout.calls


def test_view_run_layouts_use_preview_and_nets(
    client: TestClient, eng: Engine, tmp_path: Path, fake_klayout: FakeKLayout
) -> None:
    run = tmp_path / "run"
    run.mkdir()
    gds = run / "place.gds"
    gds.write_bytes(b"x")
    _design_with(
        eng, "n", {"kind": "native", "run_dir": str(run), "cell": "TOP", "preview_path": str(gds)}
    )
    assert client.get(f"{V1}/designs/n/layout/view").json().get("nets") is None
    routing = {
        "wires": [
            {
                "net": "vdd",
                "layer": "Metal1",
                "points": [{"x": 0, "y": 0}, {"x": 90, "y": 0}],
                "width": 20,
            }
        ],
        "vias": [{"net": "vdd", "via": "Via1", "x": 90, "y": 0}],
        "unrouted": ["out"],
    }  # fmt: skip
    (run / "routing.json").write_text(json.dumps(routing))
    nets = client.get(f"{V1}/designs/n/layout/view").json()["nets"]
    assert nets["wires"] == [
        {"net": "vdd", "layer": "Metal1", "width": 20, "points": [0, 0, 90, 0]}
    ]
    assert nets["vias"][0]["via"] == "Via1" and nets["unrouted"] == ["out"]
    assert len(fake_klayout.calls) == 1  # nets are added outside the cache
    _design_with(eng, "a", {"kind": "align_run", "run_dir": str(run), "preview_path": str(gds)})
    assert client.get(f"{V1}/designs/a/layout/view").json().get("nets") is None  # only native


def test_view_klayout_failure(
    client: TestClient, eng: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gds = tmp_path / "a.gds"
    gds.write_bytes(b"x")
    _design_with(eng, "d", {"kind": "gds", "path": str(gds)})
    monkeypatch.setattr(
        runner, "run_tool", FakeKLayout({"ok": False, "error": "RuntimeError: bad"})
    )
    r = client.get(f"{V1}/designs/d/layout/view")
    assert r.status_code == 409 and "bad" in r.json()["detail"]


def _job(client: TestClient) -> dict[str, Any]:
    job = client.post(
        f"{V1}/ops/generator.generate", json={"spec": {"name": "n", "pdk": "p"}}
    ).json()
    for _ in range(200):
        j: dict[str, Any] = client.get(f"{V1}/jobs/{job['id']}").json()
        if j["state"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_artifact_view_and_markers(
    client: TestClient, eng: Engine, fake_klayout: FakeKLayout
) -> None:
    j = _job(client)
    run = Path(j["run_dir"])
    run.mkdir(parents=True, exist_ok=True)
    (run / "out.gds").write_bytes(b"x")
    (run / "notes.txt").write_text("hi")
    r = client.get(f"{V1}/jobs/{j['id']}/artifacts/out.gds/view")
    assert r.status_code == 200 and r.json()["cell"] == "TOP"
    assert client.get(f"{V1}/jobs/{j['id']}/artifacts/notes.txt/view").status_code == 422
    assert client.get(f"{V1}/jobs/{j['id']}/artifacts/nope.gds/view").status_code == 404
    assert client.get(f"{V1}/jobs/{j['id']}/artifacts/..%2Fx.gds/view").status_code in (400, 404)
    assert client.get(f"{V1}/jobs/{j['id']}/artifacts/notes.txt").status_code == 200  # old route

    eng.designs.create("d", pdk=None, top=None)
    r = client.get(f"{V1}/designs/d/layout/markers", params={"job": j["id"]})
    assert r.status_code == 404 and "lyrdb" in r.json()["detail"]
    shutil.copy(FIX / "drc_two_cats.lyrdb", run / "x_drc.lyrdb")
    r = client.get(f"{V1}/designs/d/layout/markers", params={"job": j["id"]})
    assert r.status_code == 200
    body = r.json()
    assert body["file"] == "x_drc.lyrdb" and body["job"] == j["id"]
    assert [(c["name"], c["count"]) for c in body["categories"]] == [("M1.a", 2), ("M1.b", 1)]
    assert client.get(f"{V1}/designs/d/layout/markers", params={"job": "zzz"}).status_code == 404
    assert client.get(f"{V1}/designs/d/layout/markers").status_code == 422


def test_python_client(eng: Engine, tmp_path: Path, fake_klayout: FakeKLayout) -> None:
    import threading

    import uvicorn

    gds = tmp_path / "a.gds"
    gds.write_bytes(b"x")
    _design_with(eng, "d", {"kind": "gds", "path": str(gds), "cell": "TOP"})
    server = uvicorn.Server(
        uvicorn.Config(create_app(eng), host="127.0.0.1", port=0, log_level="warning")
    )
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(300):
        if server.started:
            break
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        with AicdoClient(f"http://127.0.0.1:{port}") as c:
            view = c.layout_view("d", max_shapes=5000)
            assert view.cell == "TOP" and view.layers[0].key == "8/0"
            assert view.cells[1].children == ["SUB"]
    finally:
        server.should_exit = True
        t.join(timeout=10)


def test_artifact_view_uses_job_pdk(
    client: TestClient, eng: Engine, tmp_path: Path, fake_klayout: FakeKLayout
) -> None:
    """No project pdk: layer names still come from the lyp of the job's / design's PDK."""
    lyp = tmp_path / "t.lyp"
    lyp.write_text(LYP)
    seen: list[str | None] = []

    def fake_lyp(_eng: Engine, pdk: str | None) -> Path | None:
        seen.append(pdk)
        return lyp if pdk == "ihp-sg13g2" else None

    lv_lyp = lv.lyp_for
    lv.lyp_for = fake_lyp  # type: ignore[assignment]
    try:
        assert eng.project.config.pdk is None
        j = _job(client)
        run = Path(j["run_dir"])
        run.mkdir(parents=True, exist_ok=True)
        (run / "out.gds").write_bytes(b"x")
        url = f"{V1}/jobs/{j['id']}/artifacts/out.gds/view"

        def names() -> list[str]:
            return [x["name"] for x in client.get(url).json()["layers"]]

        assert names()[-1] == "99/1"  # spec pdk "p": no lyp
        assert "Metal1.drawing" in [
            x["name"] for x in client.get(url, params={"pdk": "ihp-sg13g2"}).json()["layers"]
        ]
        # the job's request pdk
        job = eng.jobs.get(j["id"])
        job.request["pdk"] = "ihp-sg13g2"
        assert "Metal1.drawing" in names()
        # the design the job ran for
        del job.request["pdk"]
        d = eng.designs.create("dd", pdk="ihp-sg13g2", top=None)
        job.request["_stage"] = {"design": d.name}
        assert "Metal1.drawing" in names()
        # a generator.generate job: the PDK sits in its spec
        del job.request["_stage"]
        job.request["spec"] = {"pdk": "ihp-sg13g2"}
        assert "Metal1.drawing" in names()
    finally:
        lv.lyp_for = lv_lyp


class SlowKLayout(FakeKLayout):
    """Like the real tool for one run: the params file must exist when it starts, and a second
    run sharing a name with the first would find it removed."""

    async def __call__(self, argv: list[str], **kw: Any) -> ToolResult:
        import asyncio

        arg = {a.split("=", 1)[0]: a.split("=", 1)[1] for a in argv if "=" in a}
        await asyncio.sleep(0.05)
        if not Path(arg["params"]).is_file():
            return ToolResult(argv=argv, returncode=1)  # as KLayout: no params, no result
        return await super().__call__(argv, **kw)


async def test_parallel_dumps_of_one_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The canvas asks for the same view several times at once: one KLayout run, one answer."""
    import asyncio

    eng = make_engine(tmp_path / "p", reg())
    gds = tmp_path / "a.gds"
    gds.write_bytes(b"x")
    fk = SlowKLayout()
    monkeypatch.setattr(runner, "run_tool", fk)
    bodies = await asyncio.gather(*(lv.dump_view(eng, str(gds)) for _ in range(4)))
    assert len(fk.calls) == 1 and len({bytes(b) for b in bodies}) == 1
    work = eng.project.state_dir / "layoutview"
    assert sorted(p.suffix for p in work.iterdir()) == [".json"]  # no stray run files


async def test_dump_failure_shows_klayout_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No result file: the message carries the tail of KLayout's own output."""
    eng = make_engine(tmp_path / "p", reg())
    gds = tmp_path / "a.gds"
    gds.write_bytes(b"x")

    async def crash(argv: list[str], log_path: Path | None = None, **_: Any) -> ToolResult:
        assert log_path is not None
        Path(log_path).write_text("ERROR: Unexpected: cell 'foo' has no definition\n")
        return ToolResult(argv=argv, returncode=139, log_path=str(log_path))

    monkeypatch.setattr(runner, "run_tool", crash)
    with pytest.raises(lv.ViewError) as ei:
        await lv.dump_view(eng, str(gds))
    msg = str(ei.value)
    assert "cell 'foo' has no definition" in msg and "exit code 139" in msg
    assert "klayout error" not in msg


@pytest.mark.parametrize(
    ("name", "desc", "title", "limit"),
    [
        (
            "M2.b",
            "5.17. M2.b: Min. Metal2 (drawing + filler) space or notch: 0.21 μm.",
            "Min. Metal2 (drawing + filler) space or notch",
            "0.21 um",
        ),
        ("M2.a", "5.17. M2.a: Min. Metal2 width: 0.2 μm.", "Min. Metal2 width", "0.2 um"),
        (
            "NW.b1",
            "5.1.NW.b1 : Min. PWell width between NWell regions (different net)  is 1.8 um",
            "Min. PWell width between NWell regions (different net)",
            "1.8 um",
        ),
        ("X", "some rule without numbers", "some rule without numbers", ""),
    ],
)
def test_split_rule_description(name: str, desc: str, title: str, limit: str) -> None:
    assert split_rule_description(name, desc) == (title, limit)


def test_marker_category_fills_title_and_limit() -> None:
    c = lv.MarkerCategory(
        name="M2.b", description="5.17. M2.b: Min. Metal2 space: 0.21 μm.", count=3, items=[]
    )
    assert (c.title, c.limit) == ("Min. Metal2 space", "0.21 um")
    # an explicit title from the backend (aicl markers) is kept
    c2 = lv.MarkerCategory(name="r", description="d 1 um", title="mine", count=0, items=[])
    assert (c2.title, c2.limit) == ("mine", "")


def _pin_layer(name: str) -> bool:
    style = {"name": name, "color": "#fff", "frame": "#fff", "pattern": "solid"}
    raw = {"layer": 8, "datatype": 2, "boxes": [], "polys": [], "count": 0}
    return lv._layer(raw, style, "").pin


def test_pin_layer_names() -> None:
    assert _pin_layer("Metal1.pin") and _pin_layer("pin") and _pin_layer("M1_PIN")
    assert not _pin_layer("Metal1.drawing") and not _pin_layer("spinner")


@pytest.mark.requires_klayout
@pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed")
async def test_dump_view_texts_and_pins(tmp_path: Path) -> None:
    """The dump carries text labels with size, angle, hierarchy depth and owning cell;
    top-cell labels come first and duplicates are dropped."""
    import subprocess

    mk, gds = tmp_path / "mk.py", tmp_path / "t.gds"
    mk.write_text(
        "import pya\n"
        "ly = pya.Layout(); ly.dbu = 0.001\n"
        "top = ly.create_cell('TOP'); sub = ly.create_cell('SUB')\n"
        "m1, pin = ly.layer(8, 0), ly.layer(8, 2)\n"
        "sub.shapes(m1).insert(pya.Box(0, 0, 1000, 200))\n"
        "sub.shapes(pin).insert(pya.Box(0, 0, 100, 200))\n"
        "t = pya.Text('A', 10, 20); t.size = 300\n"
        "sub.shapes(pin).insert(t)\n"
        "sub.shapes(pin).insert(pya.Text('A', 10, 20))\n"
        "top.shapes(pin).insert(pya.Text('VOUT', 5, 6))\n"
        "top.insert(pya.CellInstArray(sub.cell_index(), pya.Trans(1, False, 2000, 0)))\n"
        f"ly.write({str(gds)!r})\n"
    )
    subprocess.run(["klayout", "-b", "-nc", "-zz", "-r", str(mk)], check=True, timeout=120)
    eng = make_engine(tmp_path / "p", BackendRegistry(discover=False))
    view = json.loads(await lv.dump_view(eng, str(gds)))
    labels = view["labels"]
    assert [(lb["text"], lb["depth"], lb["cell"]) for lb in labels] == [
        ("VOUT", 0, "TOP"),
        ("A", 1, "SUB"),
    ]
    assert labels[0]["x"] == 5 and labels[0]["layer"] == 8 and labels[0]["datatype"] == 2
    assert labels[0]["size"] == 0 and labels[1]["size"] == 300 and labels[1]["angle"] == 1
    assert {layer["key"] for layer in view["layers"]} == {"8/0", "8/2"}
