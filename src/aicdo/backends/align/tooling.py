"""Locate the real ALIGN install behind a ``schematic2layout.py`` that may be a shim or symlink."""

from __future__ import annotations

import functools
import os
import subprocess
from pathlib import Path

TOOLS_HOME = Path.home() / "Workspace" / "tools" / "ALIGN-public"
_PKG_PROBE = "import align,pathlib;print(pathlib.Path(align.__file__).resolve().parent.parent)"


def resolve_binary(binary: str) -> Path:
    """Follow symlinks and pyenv shims to the script that really holds the entry point."""
    path = Path(binary)
    if path.parent.name == "shims":
        real = _pyenv_which(path.name, path.parent.parent)
        if real is not None:
            path = real
    return path.resolve()


def _pyenv_which(name: str, shim_root: Path | None = None) -> Path | None:
    roots: list[Path] = [shim_root] if shim_root else []
    if os.environ.get("PYENV_ROOT"):
        roots.append(Path(os.environ["PYENV_ROOT"]))
    roots.append(Path.home() / ".pyenv")
    for root in roots:
        pyenv = root / "bin" / "pyenv"
        if not pyenv.is_file():
            continue
        try:
            out = subprocess.run(
                [str(pyenv), "which", name],
                capture_output=True,
                text=True,
                timeout=20,
                env={**os.environ, "PYENV_ROOT": str(root)},
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if out.returncode == 0 and out.stdout.strip():
            return Path(out.stdout.strip())
        hits = sorted((root / "versions").glob(f"*/bin/{name}"))
        if hits:
            return hits[-1]
    return None


def shebang_python(script: Path) -> str | None:
    """The interpreter named by the script's ``#!`` line, if it exists."""
    try:
        first = script.read_text(errors="replace").splitlines()[0]
    except (OSError, IndexError):
        return None
    if not first.startswith("#!"):
        return None
    parts = first[2:].split()
    if not parts or Path(parts[0]).name == "env":
        return None
    return parts[0] if Path(parts[0]).is_file() else None


def align_python(binary: str | None) -> str | None:
    """Python interpreter that has ``align`` installed (used for gdsconv and gen_pl_gds)."""
    if not binary:
        return None
    return shebang_python(resolve_binary(binary))


@functools.lru_cache(maxsize=16)
def _package_home(python: str) -> Path | None:
    try:
        out = subprocess.run([python, "-c", _PKG_PROBE], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    lines = out.stdout.strip().splitlines()
    return Path(lines[-1]) if out.returncode == 0 and lines else None


def home_candidates(binary: str | None) -> list[Path]:
    """Possible ALIGN source trees (with ``pdks/``), most specific first."""
    cands: list[Path] = []
    if binary:
        real = resolve_binary(binary)
        # <root>/venv/bin/schematic2layout.py -> <root>/ALIGN-public
        cands.append(real.parent.parent.parent / "ALIGN-public")
        # <ALIGN-public>/<venv>/bin/schematic2layout.py
        cands.append(real.parent.parent.parent)
        py = shebang_python(real)
        if py:
            home = _package_home(py)
            if home is not None:
                cands.append(home)
    cands.append(TOOLS_HOME)
    return cands


def find_home(binary: str | None) -> Path:
    """First candidate that has a ``pdks/`` directory (else the default install location)."""
    for cand in home_candidates(binary):
        if (cand / "pdks").is_dir():
            return cand
    return TOOLS_HOME
