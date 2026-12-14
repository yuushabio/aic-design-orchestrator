"""Tests for scripts/lib/copytree.sh (copy without overwriting, any coreutils version)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

LIB = Path(__file__).resolve().parents[2] / "scripts" / "lib" / "copytree.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash needed")


def test_copy_noclobber_keeps_existing_files_and_survives_set_e(tmp_path: Path) -> None:
    src, dst = tmp_path / "src", tmp_path / "dst"
    for rel in ("limbo/a.h", "limbo/sub/b.hpp", "limbo/sub dir/c with space.tcc"):
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(f"new {rel}")
    (dst / "limbo").mkdir(parents=True)
    (dst / "limbo" / "a.h").write_text("installed")
    script = (
        f'set -euo pipefail; . "{LIB}"; cd "{src}"; '
        f'find limbo -type f -print0 | copy_noclobber "{src}" "{dst}"; echo done'
    )
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
    assert run.returncode == 0 and run.stdout.strip() == "done" and run.stderr == ""
    assert (dst / "limbo" / "a.h").read_text() == "installed"  # not overwritten
    assert (dst / "limbo/sub/b.hpp").read_text() == "new limbo/sub/b.hpp"
    assert (dst / "limbo/sub dir/c with space.tcc").read_text().startswith("new ")
