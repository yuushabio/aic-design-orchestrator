"""Tests for scripts/lib/progress.sh (the setup scripts' progress helpers)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

LIB = Path(__file__).resolve().parents[2] / "scripts" / "lib" / "progress.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash needed")

BODY = r"""
set -euo pipefail
. "{lib}"
for a in "$@"; do pg_opt "$a" || true; done
pg_begin 4 "Demo"
pg_step "Quick step"
pg_note "a note"
pg_step "Build thing" "{log}"
pg_run "{log}" bash -c 'for i in 1 2 3; do echo "line $i"; done; sleep 0.5'
pg_step "Idempotent step"
pg_skip "already built"
{fail}
pg_step "Last"
pg_finish
"""


def run(
    tmp_path: Path, *args: str, fail: bool = False, tty: bool = False
) -> subprocess.CompletedProcess[str]:
    log = tmp_path / "x.log"
    fail_cmd = ""
    if fail:
        fail_cmd = (
            f'pg_step "Failing build" "{log}"; '
            f"pg_run \"{log}\" bash -c 'seq 1 50; echo boom >&2; exit 7'"
        )
    sh = tmp_path / "t.sh"
    sh.write_text(BODY.format(lib=LIB, log=log, fail=fail_cmd))
    cmd = ["bash", str(sh), *args]
    if tty:
        cmd = ["script", "-q", "-c", " ".join(cmd), "/dev/null"]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60)


def test_success_plain(tmp_path: Path) -> None:
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "== Demo (4 steps)" in out
    assert "[1/4] Quick step" in out
    assert f"[2/4] Build thing, log: {tmp_path / 'x.log'}" in out
    assert "skipped: already built" in out
    assert "done in " in out
    assert "== Finished 4 steps in" in out and "(1 skipped)" in out
    assert "\r" not in out and "\x1b" not in out  # no animation off a TTY
    assert "line 3" in (tmp_path / "x.log").read_text()


def test_failure_prints_step_code_and_log_tail(tmp_path: Path) -> None:
    r = run(tmp_path, fail=True)
    assert r.returncode == 7
    assert 'FAILED: step 4/4 "Failing build" (exit code 7' in r.stderr
    assert f"log: {tmp_path / 'x.log'}" in r.stderr
    assert "boom" in r.stderr and "50" in r.stderr
    assert "[4/4] Last" not in r.stdout


def test_tty_has_spinner(tmp_path: Path) -> None:
    r = run(tmp_path, tty=True)
    assert r.returncode == 0
    assert "\x1b[K" in r.stdout and "line 3" in r.stdout


def test_quiet(tmp_path: Path) -> None:
    r = run(tmp_path, "--quiet")
    assert r.returncode == 0
    assert r.stdout == ""
    r = run(tmp_path, "-q", fail=True)
    assert r.returncode == 7 and "FAILED" in r.stderr


def test_verbose_streams_log(tmp_path: Path) -> None:
    r = run(tmp_path, "-v")
    assert r.returncode == 0
    assert "line 1" in r.stdout and "line 3" in r.stdout
    assert "line 3" in (tmp_path / "x.log").read_text()
    r = run(tmp_path)
    assert "line 1" not in r.stdout  # normal mode keeps it in the log only


def test_clone_skip_and_done(tmp_path: Path) -> None:
    src = tmp_path / "src"
    subprocess.run(["git", "init", "-q", str(src)], check=True)
    subprocess.run(
        ["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@t",
         "commit", "-q", "--allow-empty", "-m", "i"],
        check=True,
    )
    sh = tmp_path / "c.sh"
    clone = f'pg_clone "{src}" "{tmp_path}/dst"\n'
    sh.write_text(f'. "{LIB}"\n{clone}{clone}')
    r = subprocess.run(["bash", str(sh)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert "... done (" in r.stdout and "already present, skipped" in r.stdout


INSTALL_SCRIPTS = ["align/install.sh", "bag/install.sh", "bag/install_ihp.sh", "magical/install.sh"]


@pytest.mark.parametrize("rel", INSTALL_SCRIPTS)
def test_install_scripts_refuse_to_be_sourced(rel: str) -> None:
    script = LIB.parents[1] / rel
    # sourcing must return 1 with a message, and the parent shell must carry on afterwards
    cmd = f'. "{script}"; echo "rc=$?"; echo "still alive"'
    r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=30)
    assert "run with bash, do not source" in r.stderr
    assert "rc=1" in r.stdout and "still alive" in r.stdout
    # run normally the guard does not fire
    r2 = subprocess.run(["bash", str(script), "--bogus-flag"], capture_output=True, text=True,
                        timeout=30, stdin=subprocess.DEVNULL)
    assert not r2.stderr.startswith("run with bash")
