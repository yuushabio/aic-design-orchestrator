"""Built-in plugin fallback: aicdo's own plugins resolve even when install metadata lacks them."""

from __future__ import annotations

import tomllib
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from aicdo.plugins import registry as reg
from aicdo.plugins.registry import BUILTIN_PLUGINS, PluginRegistry

GROUPS = ("aicdo.placers", "aicdo.routers", "aicdo.constraint_finders")


def _patch(monkeypatch: pytest.MonkeyPatch, real: list[EntryPoint]) -> None:
    monkeypatch.setattr(reg, "entry_points", lambda group: [e for e in real if e.group == group])


def test_builtin_map_matches_pyproject() -> None:
    root = Path(__file__).resolve().parents[2]
    eps = tomllib.loads((root / "pyproject.toml").read_text())["project"]["entry-points"]
    assert {g: dict(eps[g]) for g in GROUPS} == BUILTIN_PLUGINS


def test_missing_entry_point_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    from aicdo.backends.magical import plugins as mp

    monkeypatch.setattr(mp, "check_installed", lambda home: home)
    _patch(monkeypatch, [])
    r = PluginRegistry(entry_points_enabled=True)
    assert "magical.ideaplace_hier" in r.names("placer")
    assert "rows" in r.names("placer")
    assert "maze" in r.names("router")
    assert "pairs" in r.names("constraint_finder")
    plugin = r.get("placer", "magical.ideaplace_hier")
    assert plugin.name == "magical.ideaplace_hier"
    assert plugin.kind == "placer"
    assert reg.find_in_entry_points("magical.ideaplace_hier", "placer") is not None


def test_real_entry_point_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    real = EntryPoint("rows", "aicdo.plugins.reference.anneal:AnnealPlacer", "aicdo.placers")
    _patch(monkeypatch, [real])
    eps = [e for e in reg._group_entry_points("aicdo.placers") if e.name == "rows"]
    assert eps == [real]
    r = PluginRegistry(entry_points_enabled=True)
    info = [i for i in r.list_plugins("placer") if i.name == "rows"]
    assert len(info) == 1
    assert info[0].source == real.value
