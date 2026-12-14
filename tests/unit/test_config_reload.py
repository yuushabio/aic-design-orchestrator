"""Config reload without restarting the server: file changes are picked up, a broken file keeps the
last good config and reports the error, and the API exposes the status and a manual reload."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aicdo.api import create_app
from aicdo.backends.registry import BackendRegistry
from aicdo.core.engine import Engine
from aicdo.core.project import Project
from tests.conftest import make_engine

V1 = "/api/v1"


def _bump_mtime(path: Path) -> None:
    """Make the file's mtime differ even on coarse-grained filesystems."""
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    _bump_mtime(path)


# ---------------------------------------------------------------- Project


def test_edit_is_picked_up(tmp_path: Path) -> None:
    root = tmp_path / "p"
    _write(root / "aicdo.toml", 'pdk = "ihp-sg13g2"\n')
    p = Project.load(root)
    assert p.config.pdk == "ihp-sg13g2" and p.version == 1
    assert p.check() is False  # nothing changed
    _write(root / "aicdo.toml", 'pdk = "sky130A"\n[defaults]\nrouting = "native"\n')
    p.check(now=1e12)  # past the rate limit
    assert p.config.pdk == "sky130A" and p.config.defaults == {"routing": "native"}
    assert p.version == 2 and p.error is None


def test_new_and_removed_layer_files_are_noticed(tmp_path: Path) -> None:
    root = tmp_path / "p"
    _write(root / "aicdo.toml", 'pdk = "ihp-sg13g2"\n')
    p = Project.load(root)
    local = root / ".aicdo" / "config.toml"
    assert [x.exists for x in p.layers()] == [False, True, False]
    _write(local, 'pdk = "sky130A"\n')  # machine-local layer created later
    assert p.check(now=1e12) is True and p.config.pdk == "sky130A"
    assert [x.exists for x in p.layers()] == [False, True, True]
    local.unlink()
    assert p.check(now=2e12) is True and p.config.pdk == "ihp-sg13g2"


def test_broken_file_keeps_last_good_and_reports_position(tmp_path: Path) -> None:
    root = tmp_path / "p"
    toml = root / "aicdo.toml"
    _write(toml, 'pdk = "ihp-sg13g2"\n')
    p = Project.load(root)
    _write(toml, 'pdk = "sky130A"\n[defaults\nrouting = 1\n')
    assert p.check(now=1e12) is False
    assert p.config.pdk == "ihp-sg13g2"  # last good config still active
    assert (
        p.error is not None and str(toml) in p.error and "line 2" in p.error and "column" in p.error
    )
    assert p.error_at is not None
    assert p.version == 1
    # the same broken file is not parsed again and again
    err = p.error
    assert p.check(now=2e12) is False and p.error == err
    # fixing it clears the error and applies the change
    _write(toml, 'pdk = "sky130A"\n')
    assert p.check(now=3e12) is True
    assert p.error is None and p.config.pdk == "sky130A" and p.version == 2


def test_invalid_value_keeps_last_good(tmp_path: Path) -> None:
    root = tmp_path / "p"
    toml = root / "aicdo.toml"
    _write(toml, 'pdk = "ihp-sg13g2"\n')
    p = Project.load(root)
    _write(toml, "pdk = 12\n")
    assert p.reload() is False
    assert p.error is not None and "pdk" in p.error
    assert p.config.pdk == "ihp-sg13g2"


def test_check_is_rate_limited(tmp_path: Path) -> None:
    root = tmp_path / "p"
    toml = root / "aicdo.toml"
    _write(toml, 'pdk = "ihp-sg13g2"\n')
    p = Project.load(root)
    assert p.check(now=100.0) is False  # first look: nothing changed
    _write(toml, 'pdk = "sky130A"\n')
    assert p.check(now=100.2) is False  # within the TTL: not even looked at
    assert p.config.pdk == "ihp-sg13g2"
    assert p.check(now=101.5) is True and p.config.pdk == "sky130A"


def test_unchanged_content_is_not_a_change(tmp_path: Path) -> None:
    root = tmp_path / "p"
    toml = root / "aicdo.toml"
    _write(toml, 'pdk = "ihp-sg13g2"\n')
    p = Project.load(root)
    _bump_mtime(toml)  # touched, same content
    assert p.reload() is False and p.version == 1 and p.error is None


def test_server_keys_need_a_restart(tmp_path: Path) -> None:
    root = tmp_path / "p"
    toml = root / "aicdo.toml"
    _write(toml, "[server]\nport = 8000\n")
    p = Project.load(root)
    assert p.restart_required() == []
    _write(toml, "[server]\nport = 9000\nhost = '0.0.0.0'\n")
    p.reload()
    assert p.restart_required() == ["[server] host", "[server] port"]


def test_explicit_env_file_is_a_layer(tmp_path: Path) -> None:
    root = tmp_path / "p"
    extra = tmp_path / "extra.toml"
    _write(root / "aicdo.toml", 'pdk = "ihp-sg13g2"\n')
    _write(extra, 'pdk = "sky130A"\n')
    p = Project.load(root, {"AICDO_CONFIG": str(extra), "HOME": str(tmp_path / "h")})
    assert p.config.pdk == "sky130A"
    assert [x.path for x in p.layers()][-1] == extra and p.layers()[-1].active
    _write(extra, 'pdk = "ihp-sg13g2"\n[defaults]\nplacing = "x"\n')
    assert p.check(now=1e12) is True and p.config.defaults == {"placing": "x"}


# ---------------------------------------------------------------- Engine


async def test_engine_refreshes_router_defaults_and_probes(
    tmp_path: Path, registry: BackendRegistry
) -> None:
    root = tmp_path / "p"
    eng = make_engine(root, registry, '[defaults]\nrouting = "fake"\n')
    eng._probes["fake"] = object()  # type: ignore[assignment]
    assert eng.router.defaults == {"routing": "fake"}
    _write(root / "aicdo.toml", '[defaults]\nrouting = "native"\n')
    assert await eng.refresh_config(force=True) is True
    assert eng.router.defaults == {"routing": "native"}
    assert eng._probes == {}
    # a broken file leaves the engine on the last good config
    _write(root / "aicdo.toml", "[defaults\n")
    assert await eng.refresh_config(force=True) is False
    assert eng.router.defaults == {"routing": "native"} and eng.project.error
    await eng.aclose()


# ---------------------------------------------------------------- API


@pytest.fixture
def served(tmp_path: Path, registry: BackendRegistry) -> Iterator[tuple[TestClient, Engine, Path]]:
    root = tmp_path / "p"
    eng = make_engine(root, registry, 'pdk = "ihp-sg13g2"\n')
    eng.project.check_ttl = 0.0  # look at the files on every request
    with TestClient(create_app(eng)) as c:
        yield c, eng, root / "aicdo.toml"


def test_status_lists_layers(served: tuple[TestClient, Engine, Path]) -> None:
    c, _, toml = served
    s = c.get(f"{V1}/config").json()
    assert s["error"] is None and s["version"] == 1 and s["reloaded"] is False
    paths = [x["path"] for x in s["layers"]]
    assert str(toml) in paths
    me = next(x for x in s["layers"] if x["path"] == str(toml))
    assert me["exists"] and me["active"] and me["mtime"] is not None
    assert s["restart_required"] == []


def test_requests_pick_up_a_changed_file(served: tuple[TestClient, Engine, Path]) -> None:
    c, eng, toml = served
    assert c.get(f"{V1}/pdks").status_code == 200
    _write(toml, 'pdk = "sky130A"\n')
    s = c.get(f"{V1}/config").json()
    assert s["reloaded"] is True and s["version"] == 2
    assert eng.project.config.pdk == "sky130A"
    assert c.get(f"{V1}/config").json()["reloaded"] is False


def test_broken_file_does_not_break_the_server(served: tuple[TestClient, Engine, Path]) -> None:
    c, eng, toml = served
    _write(toml, 'pdk = "sky130A"\n[defaults\n')
    r = c.get(f"{V1}/designs")  # any request: still served from the last good config
    assert r.status_code == 200
    assert "line 2" in r.headers["X-Aicdo-Config-Error"]
    s = c.get(f"{V1}/config").json()
    assert (
        s["error"] and str(toml) in s["error"] and "line 2" in s["error"] and "column" in s["error"]
    )
    assert eng.project.config.pdk == "ihp-sg13g2"
    _write(toml, 'pdk = "sky130A"\n')
    assert c.get(f"{V1}/config").json()["error"] is None
    assert "X-Aicdo-Config-Error" not in c.get(f"{V1}/designs").headers


def test_manual_reload(served: tuple[TestClient, Engine, Path]) -> None:
    c, eng, toml = served
    eng.project.check_ttl = 3600.0  # no automatic check in between
    eng.project.check(now=0.5)
    toml.write_text(
        'pdk = "sky130A"\n'
    )  # same-size edit within the same mtime tick is still read by a forced reload
    r = c.post(f"{V1}/config/reload").json()
    assert r["reloaded"] is True and r["error"] is None and r["version"] == 2
    again = c.post(f"{V1}/config/reload").json()
    assert again["reloaded"] is False and again["version"] == 2
    toml.write_text("not toml [\n")
    bad = c.post(f"{V1}/config/reload").json()
    assert bad["reloaded"] is False and bad["error"] and "line 1" in bad["error"]
    assert eng.project.config.pdk == "sky130A"


def test_reload_needs_the_token(tmp_path: Path, registry: BackendRegistry) -> None:
    eng = make_engine(tmp_path / "p", registry, 'pdk = "ihp-sg13g2"\n')
    with TestClient(create_app(eng, token="s3")) as c:
        assert c.post(f"{V1}/config/reload").status_code == 401
        assert c.get(f"{V1}/config").status_code == 401
        h = {"Authorization": "Bearer s3"}
        assert c.post(f"{V1}/config/reload", headers=h).status_code == 200
