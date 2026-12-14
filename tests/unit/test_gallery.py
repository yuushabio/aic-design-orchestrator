"""Cell galleries, the render `current` flag and the options "Create with all backends" adds."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from aicdo.api import create_app
from aicdo.core import gallery
from aicdo.core.engine import Engine
from aicdo.core.jobs import Job
from aicdo.core.renders import cell_render_options, finish_render
from aicdo.ir.layoutref import LayoutRef
from tests.conftest import make_engine
from tests.unit.test_layoutview import reg
from tests.unit.test_renders import add_job, layout_result

V1 = "/api/v1"


@pytest.fixture
def eng(tmp_path: Path) -> Engine:
    return make_engine(tmp_path / "p", reg())


@pytest.fixture
def client(eng: Engine) -> Iterator[TestClient]:
    with TestClient(create_app(eng)) as c:
        yield c


def _job(eng: Engine, backend: str, result: dict[str, Any], **kw: Any) -> Job:
    tag = {"design": "d", "stage": "cell", "action": "from_netlist", "render_only": True}
    return add_job(eng, "layout.create_from_netlist", backend, tag, result, **kw)


def _touch(d: Path, *names: str) -> list[dict[str, Any]]:
    d.mkdir(parents=True, exist_ok=True)
    arts = []
    for n in names:
        (d / n).write_bytes(b"gds")
        arts.append({"kind": "gds", "path": str(d / n), "metadata": {}})
    return arts


# ---------------------------------------------------------------- gallery sources


def test_native_gallery_has_one_item_per_netlist_device(eng: Engine, tmp_path: Path) -> None:
    run = tmp_path / "native"
    run.mkdir()
    problem = {
        "blocks": {"nmos_a": {"cell": "nmos_a", "gds_path": "devices.gds"}},
        "instances": [
            {"name": "XM1", "block": "nmos_a"},
            {"name": "XM2", "block": "nmos_a"},  # matched: the same cell
        ],
    }
    (run / "problem.json").write_text(json.dumps({"problem": problem}))
    arts = _touch(run, "devices.gds")
    res = {
        "ok": True,
        "artifacts": arts,
        "layout": LayoutRef(kind="native", run_dir=str(run)).model_dump(),
    }
    job = _job(eng, "native", res)
    dest = Path(job.run_dir) / "render"
    _touch(dest, "devices.gds")
    params = gallery.gallery_params(job, res, dest, {"gallery": {"items": "problem"}})
    assert params is not None and params["mode"] == "grid"
    assert [(i["label"], i["cell"]) for i in params["items"]] == [
        ("XM1", "nmos_a"),
        ("XM2", "nmos_a"),
    ]


def test_magical_and_align_galleries_use_their_device_files(eng: Engine) -> None:
    arts = [
        {"kind": "gds", "path": "/x/XM1.gds", "metadata": {"role": "device", "cell": "XM1"}},
        {"kind": "gds", "path": "/x/XM2.gds", "metadata": {"role": "device", "cell": "XM2"}},
        {"kind": "gds", "path": "/x/top.gds", "metadata": {"role": "other"}},
    ]
    job = _job(eng, "magical", {"ok": True, "artifacts": arts})
    dest = Path(job.run_dir) / "render"
    _touch(dest, "XM1.gds", "XM2.gds", "top.gds")
    by_role = {"gallery": {"meta": {"role": "device"}}}
    params = gallery.gallery_params(job, {"ok": True, "artifacts": arts}, dest, by_role)
    assert params is not None and [i["label"] for i in params["items"]] == ["XM1", "XM2"]
    prim = [
        {"kind": "gds", "path": "/y/DP.gds", "metadata": {"stage": "primitive", "cell": "DP"}},
        {"kind": "gds", "path": "/y/CM.gds", "metadata": {"stage": "primitive", "cell": "CM"}},
    ]
    job = _job(eng, "align", {"ok": True, "artifacts": prim})
    dest = Path(job.run_dir) / "render"
    _touch(dest, "DP.gds", "CM.gds")
    by_stage = {"gallery": {"meta": {"stage": "primitive"}}}
    params = gallery.gallery_params(job, {"ok": True, "artifacts": prim}, dest, by_stage)
    assert params is not None and [i["label"] for i in params["items"]] == ["DP", "CM"]


def test_aicl_and_bag_show_the_exported_cell_as_it_is(eng: Engine) -> None:
    for backend in ("aicl-copilot-studio", "bag"):
        arts = [{"kind": "gds", "path": "/z/c.gds", "metadata": {"cell": "TOPC"}}]
        job = _job(eng, backend, {"ok": True, "artifacts": arts})
        dest = Path(job.run_dir) / "render"
        _touch(dest, "c.gds")
        params = gallery.gallery_params(job, {"ok": True, "artifacts": arts}, dest)
        assert params is not None and params["mode"] == "direct"
        assert params["items"][0]["cell"] == "TOPC"


def test_aicl_device_hint_counts_the_netlist_devices(eng: Engine) -> None:
    text = ".subckt T a b\nR1 a b 1k\nR2 a b 2k\nR3 a b 3k\n.ends T\n"
    arts = [{"kind": "gds", "path": "/z/c.gds", "metadata": {}}]
    job = _job(
        eng, "aicl-copilot-studio", {"ok": True, "artifacts": arts}, request={"netlist_text": text, "top": "T"}  # noqa: E501
    )
    dest = Path(job.run_dir) / "render"
    _touch(dest, "c.gds")
    params = gallery.gallery_params(
        job, {"ok": True, "artifacts": arts}, dest, {"gallery": {"devices_hint": True}}
    )
    assert params is not None and params["devices_hint"] == 3


def test_no_gds_no_gallery(eng: Engine) -> None:
    job = _job(eng, "native", {"ok": True, "artifacts": []})
    assert gallery.gallery_params(job, {"ok": True, "artifacts": []}, Path(job.run_dir)) is None


async def test_gallery_failure_does_not_fail_the_render(
    eng: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aicdo.core import runner

    async def broken(*a: Any, **k: Any) -> Any:
        raise OSError("no klayout")

    monkeypatch.setattr(runner, "run_tool", broken)
    gds = tmp_path / "c.gds"
    gds.write_bytes(b"x")
    res = layout_result(gds)
    job = _job(eng, "aicl-copilot-studio", res)
    await finish_render(eng, job, res)  # snapshot is kept, no exception
    assert (Path(job.run_dir) / "render" / "c.gds").is_file()
    assert gallery.read_gallery(job) is None


@pytest.mark.requires_klayout
@pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed")
async def test_gallery_script_with_real_klayout(eng: Engine, tmp_path: Path) -> None:
    """Two device GDS files become one gallery cell with a labelled instance each."""
    maker = tmp_path / "make.py"
    maker.write_text(
        "import pya\n"
        "for name, w in (('A', 2000), ('B', 3000)):\n"
        "    ly = pya.Layout(); ly.dbu = 0.001\n"
        "    c = ly.create_cell(name)\n"
        "    c.shapes(ly.layer(8, 0)).insert(pya.Box(0, 0, w, 1000))\n"
        f"    ly.write('{tmp_path}/' + name + '.gds')\n"
    )
    subprocess.run(["klayout", "-b", "-nc", "-zz", "-r", str(maker)], check=True, timeout=120)
    arts = [
        {
            "kind": "gds",
            "path": str(tmp_path / f"{n}.gds"),
            "metadata": {"role": "device", "cell": n},
        }
        for n in ("A", "B")
    ]
    from aicdo.backends.base import CapabilityInfo
    from aicdo.backends.fake import FakeBackend

    class DeviceFiles(FakeBackend):  # its `gallery` feature picks the device files
        def capabilities(self) -> dict[str, CapabilityInfo]:
            return {
                "layout.create_from_netlist": CapabilityInfo(
                    features={"gallery": {"meta": {"role": "device"}}}
                )
            }

    eng.registry.register(DeviceFiles, name="devfiles")
    res = {"ok": True, "artifacts": arts}
    job = _job(eng, "devfiles", res)
    await finish_render(eng, job, res)
    meta = gallery.read_gallery(job)
    assert meta is not None and meta["devices"] == 2 and meta["labels"] == ["A", "B"]
    assert meta["cell"] == gallery.GALLERY_CELL
    assert meta["device_area_um2"] == pytest.approx(2.0 + 3.0)
    assert meta["cell_bbox_um2"] > meta["device_area_um2"]  # spacing between the devices


# ---------------------------------------------------------------- current flag


def test_current_is_the_render_the_design_layout_came_from(
    client: TestClient, eng: Engine, tmp_path: Path
) -> None:
    eng.designs.create("d", pdk=None, top="TOP")
    old = tmp_path / "old.gds"
    new = tmp_path / "new.gds"
    old.write_bytes(b"o")
    new.write_bytes(b"n")
    tag = {"design": "d", "stage": "placing", "action": "place"}
    j_old = add_job(eng, "layout.place", "native", tag, layout_result(old))
    j_new = add_job(eng, "layout.place", "native", tag, layout_result(new))
    # a render run for comparison never becomes the design's layout, even if it matches
    j_cmp = add_job(eng, "layout.place", "aicl-copilot-studio", {**tag, "render_only": True}, layout_result(new))  # noqa: E501
    # the stage's last job is the older one: that must not make it "current"
    d = eng.designs.get("d")
    d.layout = LayoutRef(kind="gds", path=str(new), cell="TOP")
    d.stage("placing").last_job = j_old.id
    eng.designs.save(d)
    body = client.get(f"{V1}/designs/d/renders", params={"stage": "placing"}).json()
    cur = {r["job"]: r["current"] for b in body["backends"] for r in b["renders"]}
    assert cur == {j_old.id: False, j_new.id: True, j_cmp.id: False}


def test_no_layout_no_current(client: TestClient, eng: Engine, tmp_path: Path) -> None:
    eng.designs.create("d", pdk=None, top="TOP")
    gds = tmp_path / "a.gds"
    gds.write_bytes(b"a")
    tag = {"design": "d", "stage": "placing", "action": "place"}
    add_job(eng, "layout.place", "native", tag, layout_result(gds))
    body = client.get(f"{V1}/designs/d/renders", params={"stage": "placing"}).json()
    assert [r["current"] for b in body["backends"] for r in b["renders"]] == [False]


# ---------------------------------------------------------------- options and badges


def test_cell_render_options_come_from_the_render_options_feature() -> None:
    canvas = {
        "render_options": [
            {"options": {"export_gds": True}, "design_options": {"canvas": "aicdo_{design}_cells"}}
        ]
    }
    assert cell_render_options(canvas, "ihp-sg13g2", "d") == {
        "export_gds": True,
        "canvas": "aicdo_d_cells",
    }
    assert cell_render_options(canvas, "ihp-sg13g2") == {"export_gds": True}
    only_ihp = {"render_options": [{"options": {"quantize": True}, "pdk": "ihp"}]}
    assert cell_render_options(only_ihp, "IHP-SG13G2") == {"quantize": True}
    assert cell_render_options(only_ihp, "sky130") == {}
    assert cell_render_options(only_ihp, None) == {}
    assert cell_render_options({}, "ihp-sg13g2") == {}


def test_widths_adjusted_badge_comes_from_the_run_messages(
    client: TestClient, eng: Engine, tmp_path: Path
) -> None:
    eng.designs.create("d", pdk=None, top="TOP")
    gds = tmp_path / "a.gds"
    gds.write_bytes(b"a")
    res = layout_result(gds)
    res["messages"] = ["widths adjusted: XM1 (sg13_lv_nmos) w=4u nf=2 m=1 -> w=1.3u nf=2 m=3"]
    add_job(
        eng, "layout.create_from_netlist", "align",
        {"design": "d", "stage": "cell", "action": "from_netlist", "badges": ["x"]}, res,
    )  # fmt: skip
    body = client.get(f"{V1}/designs/d/renders", params={"stage": "cell"}).json()
    (render,) = [r for b in body["backends"] for r in b["renders"]]
    assert render["badges"] == ["x", "widths adjusted"]


def test_magical_gallery_prefers_a_real_pdk_run_dir(eng: Engine, tmp_path: Path) -> None:
    from aicdo.backends.magical import MagicalBackend

    feats = MagicalBackend().capabilities()["layout.create_from_netlist"].features
    run = tmp_path / "run"
    run.mkdir()
    problem = {
        "blocks": {"b": {"cell": "b", "gds_path": "devices.gds"}},
        "instances": [{"name": f"X{i}", "block": "b"} for i in range(5)],
    }
    (run / "problem.json").write_text(json.dumps({"problem": problem}))
    res = {
        "ok": True,
        "artifacts": _touch(run, "devices.gds"),
        "layout": LayoutRef(kind="native", run_dir=str(run)).model_dump(),
    }
    job = _job(eng, "magical", res)
    dest = Path(job.run_dir) / "render"
    _touch(dest, "devices.gds")
    params = gallery.gallery_params(job, res, dest, feats)
    assert params is not None and params["mode"] == "grid" and len(params["items"]) == 5
