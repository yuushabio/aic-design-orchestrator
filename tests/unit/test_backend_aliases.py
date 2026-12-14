"""Renamed backends: an old id (`Backend.aliases`) still resolves, each use with a warning.

The generic mechanism is tested with a stub backend; the real rename is `aicl-local` ->
`analace-kernel` (requests, stored designs, `[defaults]`, `[stages.*]`, `[backends.*]`, state dir).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import ClassVar

import pytest

from aicdo.backends import Backend, BackendContext, BackendRegistry, CapabilityInfo, ProbeResult
from aicdo.backends.analace_kernel import AnalaceKernelBackend
from aicdo.core.config import load_config
from aicdo.ir.backendname import canonical_backend, reset_alias_warnings
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.base import OpRequest, OpResult


class Renamed(Backend):
    name = "new-id"
    aliases: ClassVar[tuple[str, ...]] = ("old-id",)

    def capabilities(self) -> dict[str, CapabilityInfo]:
        return {}

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        return ProbeResult(available=True)

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        raise NotImplementedError


@pytest.fixture(autouse=True)
def _fresh_warnings() -> None:
    reset_alias_warnings()


def test_registry_resolves_an_alias_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    reg = BackendRegistry(discover=False)
    reg.register(Renamed)
    assert reg.aliases_of("new-id") == ("old-id",)
    with caplog.at_level(logging.WARNING):
        assert reg.canonical("old-id", "the --backend option") == "new-id"
        assert reg.get("old-id").name == "new-id"
    assert "backend 'old-id' was renamed to 'new-id'; update the --backend option" in caplog.text
    caplog.clear()
    assert reg.canonical("new-id") == "new-id" and reg.canonical("other") == "other"
    assert not caplog.records


def test_registered_id_wins_over_an_alias() -> None:
    reg = BackendRegistry(discover=False)
    reg.register(Renamed)
    reg.register(Renamed, name="old-id")
    assert reg.resolve_alias("old-id") is None


def test_stored_designs_and_requests_resolve_the_old_id(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        ref = LayoutRef(kind="session", backend="aicl-local", canvas="c")
        assert ref.backend == "analace-kernel"
        assert canonical_backend("aicl-local", "a flow") == "analace-kernel"
    assert "backend 'aicl-local' was renamed to 'analace-kernel'" in caplog.text
    current = LayoutRef(kind="session", backend="analace-kernel", canvas="c")
    assert current.backend == "analace-kernel"
    assert LayoutRef(kind="session", backend="aicl", canvas="c").backend == "aicl-copilot-studio"


def test_config_defaults_and_stage_backend_resolve(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "aicdo.toml").write_text(
        '[defaults]\nplacing = "aicl-local"\n[stages.route]\nbackend = "aicl-local"\n'
    )
    with caplog.at_level(logging.WARNING):
        cfg = load_config(tmp_path, {"HOME": str(tmp_path / "nohome")})
        assert cfg.defaults["placing"] == "analace-kernel"
        assert cfg.stage_backend("route") == "analace-kernel"
    assert "[defaults] in the config" in caplog.text
    assert "[stages.route] backend in the config" in caplog.text


def test_old_backend_table_is_read_and_merged_with_the_new_one(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "aicdo.toml").write_text(
        '[backends.aicl-local]\nwork_dir = "/old"\ntimeout_s = 5\n'
        '[backends.analace-kernel]\nwork_dir = "/new"\n'
    )
    cfg = load_config(tmp_path, {"HOME": str(tmp_path / "nohome")})
    aliases = AnalaceKernelBackend.aliases
    with caplog.at_level(logging.WARNING):
        s = cfg.backend_settings("analace-kernel", aliases)
    assert s == {"work_dir": "/new", "timeout_s": 5}  # the new table wins, the rest merges
    assert "[backends.aicl-local] in the config" in caplog.text
    assert "both [backends.aicl-local] and [backends.analace-kernel]" in caplog.text
    assert cfg.backend_origins("analace-kernel", aliases).keys() == {"work_dir", "timeout_s"}
    assert cfg.backend_settings("analace-kernel") == {"work_dir": "/new"}  # no aliases: as before


def test_old_table_alone_is_still_used(tmp_path: Path) -> None:
    (tmp_path / "aicdo.toml").write_text('[backends.aicl-local]\nwork_dir = "/old"\n')
    cfg = load_config(tmp_path, {"HOME": str(tmp_path / "nohome")})
    assert cfg.backend_settings("analace-kernel", ("aicl-local",)) == {"work_dir": "/old"}


def test_default_registry_knows_the_kernel_alias() -> None:
    from aicdo.backends.registry import default_registry

    assert default_registry.has("analace-kernel") and not default_registry.has("aicl-local")
    assert default_registry.resolve_alias("aicl-local") == "analace-kernel"


def test_old_state_dir_is_renamed_not_deleted(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    old = tmp_path / ".aicdo" / "aicl-local"
    old.mkdir(parents=True)
    (old / "worker.log").write_text("log")
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path)
    with caplog.at_level(logging.WARNING):
        new = AnalaceKernelBackend._state_dir(ctx)
    assert new == tmp_path / ".aicdo" / "analace-kernel"
    assert (new / "worker.log").read_text() == "log"
    assert not old.exists() and "renamed the state dir" in caplog.text


def test_existing_new_state_dir_leaves_the_old_one_alone(tmp_path: Path) -> None:
    (tmp_path / ".aicdo" / "aicl-local").mkdir(parents=True)
    (tmp_path / ".aicdo" / "analace-kernel").mkdir()
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path)
    AnalaceKernelBackend._state_dir(ctx)
    assert (tmp_path / ".aicdo" / "aicl-local").is_dir()


def test_chained_old_ids_resolve_straight_to_the_current_one(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from aicdo.backends.registry import default_registry

    assert AnalaceKernelBackend.aliases == ("aicl-kernel", "aicl-local")
    assert default_registry.resolve_alias("aicl-kernel") == "analace-kernel"
    assert default_registry.resolve_alias("aicl-local") == "analace-kernel"
    (tmp_path / "aicdo.toml").write_text(
        '[backends.aicl-local]\nwork_dir = "/oldest"\ntimeout_s = 5\n'
        '[backends.aicl-kernel]\nwork_dir = "/old"\n'
    )
    cfg = load_config(tmp_path, {"HOME": str(tmp_path / "nohome")})
    with caplog.at_level(logging.WARNING):
        s = cfg.backend_settings("analace-kernel", AnalaceKernelBackend.aliases)
    assert s == {"work_dir": "/old", "timeout_s": 5}  # newer table wins over the older one
    old = tmp_path / ".aicdo" / "aicl-kernel"
    old.mkdir(parents=True)
    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path)
    assert AnalaceKernelBackend._state_dir(ctx).is_dir() and not old.exists()
