"""The reference algorithms are plain plugins: they import no backend, are registered through the
same entry-point groups as third-party plugins, and carry picker metadata."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from aicdo.backends.base import BackendContext
from aicdo.backends.native import NativeBackend
from aicdo.plugins import PluginRegistry
from aicdo.plugins.reference import REFERENCE_GROUP
from aicdo.plugins.templates import write_template

REF_DIR = Path(__file__).resolve().parents[2] / "src/aicdo/plugins/reference"


def _imports(path: Path) -> list[str]:
    out: list[str] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.append(node.module)
    return out


@pytest.mark.parametrize("path", sorted(REF_DIR.glob("*.py")), ids=lambda p: p.name)
def test_reference_plugins_import_no_backend(path: Path) -> None:
    bad = [m for m in _imports(path) if m.startswith("aicdo.backends")]
    assert not bad, f"{path.name} imports backend code (native or any other): {bad}"


def test_reference_plugins_are_entry_points_with_metadata() -> None:
    infos = {(i.kind, i.name): i for i in PluginRegistry().list_plugins()}
    for key in [
        ("placer", "rows"),
        ("placer", "anneal"),
        ("router", "maze"),
        ("constraint_finder", "pairs"),
    ]:
        info = infos[key]
        assert info.origin == "entry_point" and info.error is None
        assert info.source and info.source.startswith("aicdo.plugins.reference.")
        assert info.group == REFERENCE_GROUP
        assert info.title and info.title != info.name


def test_project_plugin_group_defaults_to_project(tmp_path: Path) -> None:
    write_template(tmp_path, "placer", "mine")
    infos = {i.name: i for i in PluginRegistry(tmp_path).list_plugins("placer")}
    assert infos["mine"].group == "Project plugins"
    assert infos["mine"].title == "Single-row placer (template)"
    assert infos["rows"].group == REFERENCE_GROUP


async def test_native_algorithms_are_grouped_and_defaults_are_config(tmp_path: Path) -> None:
    write_template(tmp_path, "router", "mine")
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path / "job")
    algs = {a.name: a for a in await NativeBackend().algorithms("router", ctx)}
    assert algs["maze"].group == REFERENCE_GROUP and algs["maze"].default
    assert algs["maze"].label.startswith("maze: ")
    assert algs["mine"].group == "Project plugins" and not algs["mine"].default
    ctx.settings["router"] = "mine"  # `[backends.native] router = "mine"`
    algs = {a.name: a for a in await NativeBackend().algorithms("router", ctx)}
    assert algs["mine"].default and not algs["maze"].default
