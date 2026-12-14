from __future__ import annotations

import os
import sys
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any

import pytest

from aicdo.ir.cellspec import Constraints
from aicdo.ir.netlist import parse_spice
from aicdo.ir.physical import Placement, PlacementProblem
from aicdo.plugins import (
    PluginContext,
    PluginKind,
    PluginNotFound,
    PluginRegistry,
    get_kind,
    get_plugin_registry,
    list_kinds,
    register_kind,
)
from aicdo.plugins import kinds as kinds_mod
from aicdo.plugins import registry as reg_mod
from tests.unit.plugin_fixtures import problem

PLACER_SRC = """
from pydantic import BaseModel
from aicdo.ir.physical import PlacedInstance, Placement
from aicdo.plugins import Placer, placer


@placer("{name}")
class P(Placer):
    version = "{version}"
    description = "file placer"

    class Options(BaseModel):
        gap: int = {gap}

    def place(self, problem, options, ctx):
        ctx.log("hello from file")
        x = 0
        out = []
        for inst in problem.instances:
            out.append(PlacedInstance(name=inst.name, x=x, y=0))
            x += problem.blocks[inst.block].width + options.gap
        return Placement(placements=out, messages=["v{version}"])
"""


def write_plugin(path: Path, name: str = "fileplacer", version: str = "1", gap: int = 0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(PLACER_SRC.format(name=name, version=version, gap=gap))


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path / "proj"
    r.mkdir()
    return r


def bump_mtime(path: Path) -> None:
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))


# ---- kinds ----------------------------------------------------------------------------


def test_builtin_kinds() -> None:
    names = {k.name for k in list_kinds()}
    assert {"placer", "router", "constraint_finder"} <= names
    k = get_kind("placer")
    assert k.request_model is PlacementProblem and k.result_model is Placement
    assert k.stage == "placing" and k.entry_point_group == "aicdo.placers"
    assert get_kind("constraint_finder").entry_point_group == "aicdo.constraint_finders"
    with pytest.raises(KeyError):
        get_kind("nope")


def test_register_custom_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(kinds_mod, "_KINDS", dict(kinds_mod._KINDS))
    k = register_kind(PluginKind("legalizer", Placement, Placement, "placing", "legalize", "run"))
    assert get_kind("legalizer") is k
    with pytest.raises(ValueError):
        register_kind(k)
    register_kind(k, replace=True)


def test_custom_kind_plugin_from_file(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(kinds_mod, "_KINDS", dict(kinds_mod._KINDS))
    register_kind(PluginKind("legalizer", Placement, Placement, "placing", "legalize", "run"))
    (root / "plugins").mkdir()
    (root / "plugins" / "leg.py").write_text(
        "from aicdo.plugins import Plugin, plugin\n"
        "@plugin('legalizer', 'noop')\n"
        "class Noop(Plugin):\n"
        "    def run(self, request, options, ctx):\n"
        "        request.messages.append('legalized')\n"
        "        return request\n"
    )
    reg = PluginRegistry(root, entry_points_enabled=False)
    out = reg.run("legalizer", "noop", Placement())
    assert isinstance(out, Placement) and out.messages == ["legalized"]
    assert [i.kind for i in reg.list_plugins("legalizer")] == ["legalizer"]


# ---- project files ----------------------------------------------------------------------


def test_project_file_plugin_and_reload(root: Path) -> None:
    f = root / "plugins" / "mine.py"
    write_plugin(f, version="1", gap=0)
    reg = PluginRegistry(root, entry_points_enabled=False)
    infos = reg.list_plugins()
    assert [(i.name, i.kind, i.origin, i.version, i.error) for i in infos] == [
        ("fileplacer", "placer", "project_file", "1", None)
    ]
    assert infos[0].description == "file placer"
    assert infos[0].options_schema["properties"]["gap"]["default"] == 0
    assert infos[0].source == str(f.resolve())

    logs: list[str] = []
    ctx = PluginContext(on_log=logs.append)
    p = problem(2)
    out = reg.place("fileplacer", p, {"gap": 10}, ctx)
    assert [pl.x for pl in out.placements] == [0, 1010] and logs == ["hello from file"]
    assert out.messages == ["v1"]
    with pytest.raises(ValueError):  # options are validated by the plugin's model
        reg.place("fileplacer", p, {"gap": "wide"})

    # change the file: picked up without an explicit reload (mtime changed)
    write_plugin(f, version="2", gap=7)
    bump_mtime(f)
    assert reg.list_plugins()[0].version == "2"
    assert reg.place("fileplacer", p, {}).placements[1].x == 1007
    # rename the plugin inside the file: the old name goes away
    write_plugin(f, name="renamed", version="3")
    bump_mtime(f)
    assert [i.name for i in reg.list_plugins()] == ["renamed"]
    with pytest.raises(PluginNotFound):
        reg.get("placer", "fileplacer")
    # delete the file
    f.unlink()
    assert reg.list_plugins() == []


def test_unchanged_file_is_not_reimported(root: Path) -> None:
    f = root / "plugins" / "mine.py"
    write_plugin(f)
    reg = PluginRegistry(root, entry_points_enabled=False)
    first = reg.get("placer", "fileplacer")
    assert reg.get("placer", "fileplacer") is first
    reg.reload()
    assert reg.get("placer", "fileplacer") is not first


def test_broken_plugin_is_listed_with_error(root: Path) -> None:
    write_plugin(root / "plugins" / "good.py")
    (root / "plugins" / "syntax.py").write_text("def broken(:\n")
    (root / "plugins" / "boom.py").write_text("raise RuntimeError('import failed')\n")
    (root / "plugins" / "empty.py").write_text("x = 1\n")
    (root / "plugins" / "badinit.py").write_text(
        "from aicdo.plugins import Placer, placer\n"
        "@placer('badinit')\n"
        "class B(Placer):\n"
        "    def __init__(self):\n"
        "        raise ValueError('cannot init')\n"
    )
    reg = PluginRegistry(root, entry_points_enabled=False)
    by = {i.name: i for i in reg.list_plugins()}
    assert by["fileplacer"].error is None
    assert by["syntax"].error is not None and "SyntaxError" in by["syntax"].error
    assert by["boom"].error == "RuntimeError: import failed"
    assert by["empty"].error is not None and "no plugin registered" in by["empty"].error
    assert by["badinit"].kind == "placer" and "cannot init" in (by["badinit"].error or "")
    assert reg.names("placer") == ["fileplacer"]
    # a kind filter still shows the files whose kind is unknown
    assert {i.name for i in reg.list_plugins("router")} == {"syntax", "boom", "empty"}
    # the good plugin keeps working
    assert reg.place("fileplacer", problem(1)).placements
    with pytest.raises(Exception, match="cannot init"):
        reg.get("placer", "badinit")
    # fixing the file clears the error
    (root / "plugins" / "boom.py").write_text("x = 2\n")
    bump_mtime(root / "plugins" / "boom.py")
    assert (
        next(i for i in reg.list_plugins() if i.name == "boom").error
        != "RuntimeError: import failed"
    )


def test_config_paths(root: Path, tmp_path: Path) -> None:
    extra = tmp_path / "shared"
    write_plugin(extra / "one.py", name="shared1")
    write_plugin(tmp_path / "single.py", name="shared2")
    (root / "aicdo.toml").write_text(
        f'[plugins]\npaths = ["{extra}", "{tmp_path / "single.py"}"]\n'
    )
    reg = PluginRegistry(root, entry_points_enabled=False)
    by = {i.name: i.origin for i in reg.list_plugins()}
    assert by == {"shared1": "config_path", "shared2": "config_path"}


def test_project_file_shadows_config_path(root: Path, tmp_path: Path) -> None:
    write_plugin(tmp_path / "ext" / "a.py", name="dup", version="cfg")
    write_plugin(root / "plugins" / "b.py", name="dup", version="proj")
    (root / "aicdo.toml").write_text(f'[plugins]\npaths = ["{tmp_path / "ext"}"]\n')
    reg = PluginRegistry(root, entry_points_enabled=False)
    infos = reg.list_plugins()
    assert len(infos) == 1 and infos[0].origin == "project_file" and infos[0].version == "proj"


# ---- entry points -----------------------------------------------------------------------


def test_entry_point_plugins(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    eps = {
        "aicdo.placers": [
            EntryPoint("row", "tests.unit.plugin_fixtures:RowPlacer", "aicdo.placers"),
            EntryPoint("ghost", "tests.unit.nowhere:Nope", "aicdo.placers"),
        ],
        "aicdo.routers": [
            EntryPoint("noroute", "tests.unit.plugin_fixtures:EmptyRouter", "aicdo.routers")
        ],
        "aicdo.constraint_finders": [
            EntryPoint(
                "samepair", "tests.unit.plugin_fixtures:SamePairFinder", "aicdo.constraint_finders"
            )
        ],
    }
    calls: list[str] = []

    def fake_entry_points(group: str) -> list[EntryPoint]:
        calls.append(group)
        return eps.get(group, [])

    monkeypatch.setattr(reg_mod, "entry_points", fake_entry_points)
    reg = PluginRegistry(root)
    assert calls == []  # lazy: nothing scanned yet
    by = {(i.kind, i.name): i for i in reg.list_plugins()}
    assert (
        by[("placer", "row")].origin == "entry_point" and by[("placer", "row")].version == "1.2.3"
    )
    assert by[("placer", "row")].options_schema["properties"]["gap"]["type"] == "integer"
    assert by[("placer", "ghost")].error is not None  # broken, still listed
    assert ("router", "noroute") in by and ("constraint_finder", "samepair") in by
    out = reg.place("row", problem(2), {"gap": 5})
    assert [p.x for p in out.placements] == [0, 1005]
    found = reg.find(
        "samepair", parse_spice(".subckt t a\nM1 d g s b nmos\nM2 d g s b nmos\n.ends\n").subckts[0]
    )
    assert isinstance(found, Constraints) and found.symmetry_pairs[0].b == "M2"
    assert reg.route("noroute", build_routing()).unrouted == ["n1", "n2"]


def build_routing() -> Any:
    from aicdo.ir.physical import build_routing_problem
    from tests.unit.plugin_fixtures import placement

    return build_routing_problem(problem(2), placement(("a", 0, 0), ("b", 2000, 0)))


def test_get_unknown_plugin_message(root: Path) -> None:
    write_plugin(root / "plugins" / "a.py")
    reg = PluginRegistry(root, entry_points_enabled=False)
    with pytest.raises(PluginNotFound, match="known: fileplacer"):
        reg.get("placer", "nope")
    with pytest.raises(KeyError):
        reg.get("nokind", "x")


def test_shared_registry_per_root(root: Path) -> None:
    assert get_plugin_registry(root) is get_plugin_registry(str(root))


# ---- out-of-process (worker) plugins ----------------------------------------------------


def worker_project(root: Path, tmp_path: Path) -> Path:
    src = tmp_path / "elsewhere" / "wp.py"
    write_plugin(src, name="workerplacer", version="9")
    (root / "aicdo.toml").write_text(
        f'[plugins.workerplacer]\npython = "{sys.executable}"\nkind = "placer"\nfile = "{src}"\n'
    )
    return src


def test_worker_plugin(root: Path, tmp_path: Path) -> None:
    worker_project(root, tmp_path)
    reg = PluginRegistry(root, entry_points_enabled=False)
    try:
        infos = reg.list_plugins("placer")
        assert [(i.name, i.origin, i.version, i.error) for i in infos] == [
            ("workerplacer", "worker", "9", None)
        ]
        assert infos[0].options_schema["properties"]["gap"]["default"] == 0
        logs: list[str] = []
        out = reg.place("workerplacer", problem(3), {"gap": 20}, PluginContext(on_log=logs.append))
        assert [p.x for p in out.placements] == [0, 1020, 2040]
        assert logs == ["hello from file"]
        # a second call reuses the process
        assert reg.place("workerplacer", problem(1)).placements[0].x == 0
    finally:
        reg.close()


def test_worker_plugin_errors_are_reported(root: Path, tmp_path: Path) -> None:
    src = tmp_path / "bad.py"
    src.write_text(
        "from aicdo.plugins import Placer, placer\n"
        "@placer('failing')\n"
        "class F(Placer):\n"
        "    def place(self, problem, options, ctx):\n"
        "        raise RuntimeError('worker exploded')\n"
    )
    (root / "aicdo.toml").write_text(
        f'[plugins.failing]\npython = "{sys.executable}"\nkind = "placer"\nfile = "{src}"\n'
        f'[plugins.missing]\npython = "{tmp_path / "no-such-python"}"\nkind = "placer"\n'
    )
    reg = PluginRegistry(root, entry_points_enabled=False)
    try:
        by = {i.name: i for i in reg.list_plugins()}
        assert by["failing"].error is None
        assert by["missing"].error is not None  # listed with its error
        with pytest.raises(Exception, match="worker exploded"):
            reg.place("failing", problem(1))
        # the worker survives a plugin exception
        with pytest.raises(Exception, match="worker exploded"):
            reg.place("failing", problem(1))
    finally:
        reg.close()


def test_worker_plugin_from_entry_point_in_other_interpreter(root: Path, tmp_path: Path) -> None:
    """Without file/factory the host looks the name up in its own entry points (none here)."""
    (root / "aicdo.toml").write_text(
        f'[plugins.nothere]\npython = "{sys.executable}"\nkind = "placer"\n'
    )
    reg = PluginRegistry(root, entry_points_enabled=False)
    try:
        info = reg.list_plugins()[0]
        assert info.name == "nothere" and info.error is not None
    finally:
        reg.close()


def test_worker_factory(root: Path) -> None:
    (root / "aicdo.toml").write_text(
        f'[plugins.rowf]\npython = "{sys.executable}"\nkind = "placer"\n'
        'factory = "tests.unit.plugin_fixtures:RowPlacer"\n'
    )
    reg = PluginRegistry(root, entry_points_enabled=False)
    try:
        out = reg.place("rowf", problem(2), {"gap": 1})
        assert [p.x for p in out.placements] == [0, 1001]
        assert reg.list_plugins()[0].version == "1.2.3"
    finally:
        reg.close()
