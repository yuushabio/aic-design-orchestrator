from __future__ import annotations

from pathlib import Path

import pytest

from aicdo.backends.fake import FakeBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.core.engine import Engine
from aicdo.core.project import Project


@pytest.fixture(autouse=True)
def _isolate_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("AICDO_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AICDO_FAKE_BACKEND", "1")  # the fake backend is discovered in tests only


@pytest.fixture
def registry() -> BackendRegistry:
    reg = BackendRegistry(discover=False)
    reg.register(FakeBackend)
    return reg


def make_engine(root: Path, registry: BackendRegistry, toml: str = "") -> Engine:
    root.mkdir(parents=True, exist_ok=True)
    if toml:
        (root / "aicdo.toml").write_text(toml)
    return Engine(Project.load(root), registry)
