"""Backends report WHY they are unavailable: probe reasons, `~` expansion, ALIGN's align_home."""

from __future__ import annotations

import stat
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from aicdo.api import create_app
from aicdo.backends.align import AlignBackend
from aicdo.backends.base import BackendContext
from aicdo.backends.magic import MagicBackend, find_binary
from aicdo.backends.ngspice import NgspiceBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.cli import runtime
from aicdo.cli.main import app
from aicdo.core.binaries import expand_path, locate_binary
from aicdo.core.config import load_config
from aicdo.core.engine import Engine
from aicdo.core.project import Project
from aicdo.core.runner import probe_version, probe_version_detail
from tests.conftest import make_engine


def script(path: Path, body: str, mode: int = 0o755) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(mode)
    return path


def ctx_for(tmp_path: Path, **settings: Any) -> BackendContext:
    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "run", settings=settings)


# ---------------------------------------------------------------- probe_version_detail


async def test_detail_ok(tmp_path: Path) -> None:
    exe = script(tmp_path / "tool", "echo tool 1.2.3")
    res = await probe_version_detail(str(exe))
    assert res.version == "1.2.3" and res.reason == ""
    assert await probe_version(str(exe)) == "1.2.3"  # old signature unchanged


async def test_detail_missing(tmp_path: Path) -> None:
    res = await probe_version_detail(str(tmp_path / "nope"))
    assert res.version is None and "not found" in res.reason and "nope" in res.reason


async def test_detail_not_executable(tmp_path: Path) -> None:
    exe = script(tmp_path / "tool", "echo 1.2.3", mode=0o644)
    res = await probe_version_detail(str(exe))
    assert res.version is None and "not executable" in res.reason and str(exe) in res.reason


async def test_detail_exit_code_with_output_tail(tmp_path: Path) -> None:
    body = "\n".join(f"echo line{i}" for i in range(30)) + "\nexit 1"
    res = await probe_version_detail(str(script(tmp_path / "tool", body)))
    assert res.version is None
    assert "exited with code 1" in res.reason
    assert "line29" in res.reason and "line19" not in res.reason  # the last ~10 lines only


async def test_detail_no_version(tmp_path: Path) -> None:
    res = await probe_version_detail(str(script(tmp_path / "tool", "echo hello")))
    assert res.version is None and "printed no version" in res.reason and "hello" in res.reason


async def test_detail_timeout(tmp_path: Path) -> None:
    res = await probe_version_detail(str(script(tmp_path / "tool", "sleep 30")), timeout=0.3)
    assert res.version is None and "timed out after 0.3 s" in res.reason


async def test_detail_oserror(tmp_path: Path) -> None:
    exe = tmp_path / "tool"
    exe.write_text("#!/nonexistent/interpreter\n")
    exe.chmod(0o755)
    res = await probe_version_detail(str(exe))
    assert res.version is None and "cannot run" in res.reason


# ---------------------------------------------------------------- locate / expansion


def test_expand_path_home_and_vars(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MYTOOLS", str(tmp_path))
    assert expand_path("~/x") == str(Path.home() / "x")
    assert expand_path("$MYTOOLS/bin/t") == f"{tmp_path}/bin/t"
    assert expand_path("${MYTOOLS}/t") == f"{tmp_path}/t"


def test_find_binary_expands_tilde_and_vars(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    exe = script(tmp_path / "home" / "tools" / "tool", "echo 1.0")  # HOME is tmp_path/home
    assert find_binary("~/tools/tool", "tool", []) == str(exe)
    monkeypatch.setenv("TOOLDIR", str(exe.parent))
    assert find_binary("$TOOLDIR/tool", "tool", []) == str(exe)


def test_locate_reason_names_key_value_and_searched(monkeypatch: pytest.MonkeyPatch) -> None:
    loc = locate_binary("~/missing/tool", "tool", [], label="[backends.x] binary")
    assert loc.path is None
    assert "[backends.x] binary" in loc.reason and "'~/missing/tool'" in loc.reason
    assert "does not exist" in loc.reason and "expanded from" in loc.reason
    monkeypatch.setenv("PATH", "/nonexistent-a:/nonexistent-b")
    loc = locate_binary(None, "tool", ["/opt/none/*/tool"], label="[backends.x] binary")
    assert loc.path is None
    assert "PATH (2 dir(s))" in loc.reason and "/opt/none/*/tool" in loc.reason
    assert "[backends.x] binary is not set" in loc.reason


# ---------------------------------------------------------------- backends


async def test_ngspice_configured_missing(tmp_path: Path) -> None:
    r = await NgspiceBackend().probe(ctx_for(tmp_path, binary="~/no/ngspice"))
    assert not r.available
    assert "[backends.ngspice] binary" in r.reason and "~/no/ngspice" in r.reason


async def test_ngspice_exit_nonzero(tmp_path: Path) -> None:
    exe = script(tmp_path / "ngspice", "echo boom >&2\nexit 3")
    r = await NgspiceBackend().probe(ctx_for(tmp_path, binary=str(exe)))
    assert not r.available and "exited with code 3" in r.reason and "boom" in r.reason


async def test_ngspice_not_executable(tmp_path: Path) -> None:
    exe = script(tmp_path / "ngspice", "echo 'ngspice-44'", mode=0o644)
    r = await NgspiceBackend().probe(ctx_for(tmp_path, binary=str(exe)))
    assert not r.available and "not executable" in r.reason


async def test_ngspice_tilde_binary_available(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    script(tmp_path / "bin" / "ngspice", "echo 'ngspice-44.2'")
    r = await NgspiceBackend().probe(ctx_for(tmp_path, binary="~/bin/ngspice"))
    assert r.available and r.version == "44.2" and r.reason == ""


async def test_magic_reason(tmp_path: Path) -> None:
    exe = script(tmp_path / "magic", "echo no-version-here")
    r = await MagicBackend().probe(ctx_for(tmp_path, binary=str(exe)))
    assert not r.available and "printed no version" in r.reason


async def test_align_home_lookup(tmp_path: Path) -> None:
    banner = "echo 'schematic2layout.py 0.9.8'"
    home = tmp_path / "align"
    exe = script(home / "venv-x" / "bin" / "schematic2layout.py", banner)
    ctx = ctx_for(tmp_path, align_home=str(home))
    assert AlignBackend.binary(ctx) == str(exe)
    r = await AlignBackend().probe(ctx)
    assert r.available and r.version == "0.9.8"
    for sub in ("bin", ".venv/bin"):
        d = tmp_path / sub.replace("/", "_") / "align"
        e = script(d / sub / "schematic2layout.py", banner)
        assert AlignBackend.binary(ctx_for(tmp_path, align_home=str(d))) == str(e)


async def test_align_home_tilde(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    exe = script(tmp_path / "ALIGN" / "bin" / "schematic2layout.py", "echo 'schematic2layout.py 1'")
    ctx = ctx_for(tmp_path, align_home="~/ALIGN")
    assert AlignBackend.binary(ctx) == str(exe)
    assert AlignBackend.align_home(ctx) == tmp_path / "ALIGN"


async def test_align_explicit_binary_beats_home(tmp_path: Path) -> None:
    script(tmp_path / "align" / "bin" / "schematic2layout.py", "echo 'schematic2layout.py 1'")
    ctx = ctx_for(tmp_path, align_home=str(tmp_path / "align"), binary="/no/such/s2l.py")
    assert AlignBackend.binary(ctx) is None
    r = await AlignBackend().probe(ctx)
    assert not r.available
    assert "[backends.align] binary" in r.reason and "/no/such/s2l.py" in r.reason


async def test_align_not_found_names_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PATH", "/nonexistent-a")
    r = await AlignBackend().probe(ctx_for(tmp_path, align_home=str(tmp_path / "gone")))
    if r.available:  # an ALIGN at one of the default install locations of this machine
        pytest.skip("ALIGN found at a default location")
    assert "align_home" in r.reason and "gone" in r.reason and "Searched" in r.reason


async def test_align_module_not_found_names_interpreter(tmp_path: Path) -> None:
    exe = tmp_path / "align" / "bin" / "schematic2layout.py"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\necho \"ModuleNotFoundError: No module named 'align'\" >&2\nexit 1\n")
    exe.chmod(stat.S_IRWXU)
    r = await AlignBackend().probe(ctx_for(tmp_path, align_home=str(tmp_path / "align")))
    assert not r.available
    assert "cannot import ALIGN" in r.reason and "'/bin/sh'" in r.reason
    assert "No module named 'align'" in r.reason


# ---------------------------------------------------------------- config origin


def test_config_origins_later_layer_wins(tmp_path: Path) -> None:
    (tmp_path / ".aicdo").mkdir()
    (tmp_path / "aicdo.toml").write_text('[backends.align]\nbinary = "/a"\nalign_home = "/h"\n')
    (tmp_path / ".aicdo" / "config.toml").write_text('[backends.align]\nbinary = "/b"\n')
    origins = load_config(tmp_path).backend_origins("align")
    assert origins["binary"].endswith(".aicdo/config.toml")
    assert origins["align_home"].endswith("aicdo.toml") and ".aicdo" not in origins["align_home"]


# ---------------------------------------------------------------- CLI and API


def _project(tmp_path: Path) -> Path:
    d = tmp_path / "proj"
    d.mkdir()
    (d / "aicdo.toml").write_text('[backends.ngspice]\nbinary = "~/no/such/ngspice"\n')
    return d


def _ngspice_registry() -> BackendRegistry:
    reg = BackendRegistry(discover=False)
    reg.register(NgspiceBackend)
    return reg


def test_api_backend_list_has_reason(tmp_path: Path) -> None:
    engine = make_engine(_project(tmp_path), _ngspice_registry())
    with TestClient(create_app(engine)) as c:
        b = c.get("/api/v1/backends", params={"probe": True}).json()
    probe = b[0]["probe"]
    assert probe["available"] is False
    assert "[backends.ngspice] binary" in probe["reason"] and "no/such/ngspice" in probe["reason"]
    assert "aicdo.toml" in probe["reason"]  # which config file set it, and the files loaded


def test_cli_shows_reason(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    reg = _ngspice_registry()
    monkeypatch.setattr(runtime, "make_engine", lambda r: Engine(Project.load(r), reg))
    d = _project(tmp_path)
    cli = CliRunner()
    r = cli.invoke(app, ["--project", str(d), "backends", "list", "--probe"], terminal_width=300)
    assert r.exit_code == 0, r.output
    flat = " ".join(r.output.split())
    assert "ngspice is unavailable" in flat and "no/such/ngspice" in flat
    assert "config files loaded" in flat and str(d / "aicdo.toml") in flat
    r = cli.invoke(app, ["--project", str(d), "backends", "probe", "ngspice"], terminal_width=300)
    assert r.exit_code == 0 and "reason" in r.output and "no/such/ngspice" in r.output
