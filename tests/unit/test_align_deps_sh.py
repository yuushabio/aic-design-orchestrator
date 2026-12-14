# ruff: noqa: E501
"""Tests for scripts/align/deps.sh (fmt/spdlog/lp_solve detection with fake dirs; nothing is built)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

DEPS = Path(__file__).resolve().parents[2] / "scripts" / "align" / "deps.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("cmake") is None, reason="bash and cmake needed"
)


def _fake_fmt(prefix: Path) -> None:
    d = prefix / "lib/cmake/fmt"
    d.mkdir(parents=True)
    (d / "fmt-config.cmake").write_text("set(fmt_FOUND TRUE)\n")
    (d / "fmt-config-version.cmake").write_text(
        'set(PACKAGE_VERSION "10.1.1")\nset(PACKAGE_VERSION_COMPATIBLE TRUE)\n'
    )


def _fake_spdlog(prefix: Path) -> None:
    (prefix / "include/spdlog").mkdir(parents=True)
    (prefix / "include/spdlog/spdlog.h").write_text("// stub\n")


def _fake_lpsolve(prefix: Path) -> None:
    (prefix / "lib/lp_solve").mkdir(parents=True)
    (prefix / "lib/lp_solve/liblpsolve55.so").write_text("")
    (prefix / "include/lpsolve").mkdir(parents=True, exist_ok=True)
    (prefix / "include/lpsolve/lp_lib.h").write_text("// stub\n")


def _bash(script: str, **env: str) -> str:
    full = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", **env}
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=full, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _detect(**env: str) -> str:
    return _bash(f'. "{DEPS}"; align_deps_detect; echo "missing=[$ALIGN_DEPS_MISSING]"', **env)


def test_detect_fake_prefix_has_both(tmp_path: Path) -> None:
    _fake_fmt(tmp_path)
    _fake_spdlog(tmp_path)
    _fake_lpsolve(tmp_path)
    assert _detect(CMAKE_PREFIX_PATH=str(tmp_path)) == "missing=[]"


def test_detect_spdlog_through_cpath(tmp_path: Path) -> None:
    _fake_fmt(tmp_path)
    _fake_lpsolve(tmp_path)
    inc = tmp_path / "other"
    (inc / "spdlog").mkdir(parents=True)
    (inc / "spdlog/spdlog.h").write_text("//\n")
    assert _detect(CMAKE_PREFIX_PATH=str(tmp_path), CPATH=str(inc)) == "missing=[]"


def test_detect_reports_fmt_missing_when_cmake_cannot_find_it(tmp_path: Path) -> None:
    fake = tmp_path / "cmake"
    fake.write_text("#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)
    out = _bash(f'. "{DEPS}"; align_deps_detect "{fake}"; echo "missing=[$ALIGN_DEPS_MISSING]"')
    assert out.startswith("missing=[fmt")


def test_present_and_env(tmp_path: Path) -> None:
    script = (
        f'. "{DEPS}"; align_deps_present "{tmp_path}" && echo yes || echo no; '
        f'align_deps_env "{tmp_path}"; echo "$CMAKE_PREFIX_PATH|$CPATH|$CMAKE_INCLUDE_PATH"'
    )
    out = _bash(script, CMAKE_PREFIX_PATH="/old", CPATH="/oldinc").split()
    assert out[0] == "no"
    assert out[1] == f"{tmp_path}:/old|{tmp_path}/include:/oldinc|{tmp_path}/include"
    _fake_fmt(tmp_path)
    _fake_spdlog(tmp_path)
    assert _bash(f'. "{DEPS}"; align_deps_present "{tmp_path}" && echo yes || echo no') == "yes"


def test_detect_lpsolve_through_cmake_prefix_path(tmp_path: Path) -> None:
    _fake_fmt(tmp_path)
    _fake_spdlog(tmp_path)
    _fake_lpsolve(tmp_path)
    have = _bash(f'. "{DEPS}"; align_deps_have_lpsolve && echo yes || echo no', CMAKE_PREFIX_PATH=str(tmp_path))
    assert have == "yes"


def test_lpsolve_missing_is_reported_and_what_to_build(tmp_path: Path) -> None:
    fake = tmp_path / "cmake"  # a cmake that finds fmt (first call) but no lp_solve
    fake.write_text('#!/bin/sh\ngrep -q lpsolve "$2/CMakeLists.txt" && exit 1\nexit 0\n')
    fake.chmod(0o755)
    _fake_spdlog(tmp_path)
    out = _bash(
        f'. "{DEPS}"; align_deps_detect "{fake}"; echo "missing=[$ALIGN_DEPS_MISSING]"; '
        'echo "what=[$(align_deps_what)]"',
        CMAKE_PREFIX_PATH=str(tmp_path),
    )
    assert out.splitlines() == ["missing=[lpsolve]", "what=[lpsolve]"]


def test_what_to_build() -> None:
    def what(missing: str) -> str:
        return _bash(f'. "{DEPS}"; align_deps_what "{missing}"')

    assert what("") == ""
    assert what("fmt") == "fmt spdlog"
    assert what("spdlog lpsolve") == "fmt spdlog lpsolve"
    assert what("lpsolve") == "lpsolve"


def test_present_checks_lpsolve_when_asked(tmp_path: Path) -> None:
    def present(what: str) -> str:
        return _bash(f'. "{DEPS}"; align_deps_present "{tmp_path}" "{what}" && echo yes || echo no')

    assert present("lpsolve") == "no"
    _fake_lpsolve(tmp_path)
    assert present("lpsolve") == "yes"
    assert present("fmt lpsolve") == "no"


def test_lpsolve_sources_are_pinned_with_sha256() -> None:
    out = _bash(
        f'. "{DEPS}"; echo "$LPSOLVE_ORIG_SHA256 $LPSOLVE_DEBIAN_SHA256 $SUITESPARSE_SHA256 $LPSOLVE_DEB_VER"; '
        'echo "$LPSOLVE_ORIG_URLS $LPSOLVE_DEBIAN_URLS" | tr " " "\\n" | grep -c "snapshot.debian.org/file/"'
    ).splitlines()
    assert [len(x) for x in out[0].split()[:3]] == [64, 64, 64] and out[0].endswith("5.5.2.14-5")
    assert out[1] == "2"  # a snapshot.debian.org fallback for both Debian files
