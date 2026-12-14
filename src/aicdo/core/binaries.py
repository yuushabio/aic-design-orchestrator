"""Locate external tools and explain why one cannot be used.

`locate_binary` resolves a configured path (with `~` and `$VARS` expanded), then PATH, then
fallback locations, and keeps a human-readable reason when nothing usable is found.
`probe_tool` turns a `Located` into (version, reason) by running it.
"""

from __future__ import annotations

import glob
import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from aicdo.core.runner import probe_version_detail


def expand_path(value: str | os.PathLike[str]) -> str:
    """Expand a leading `~` and `$VAR` / `${VAR}` references."""
    return os.path.expandvars(os.path.expanduser(str(value)))


@dataclass
class Located:
    path: str | None
    reason: str = ""  # why nothing usable was found (empty when `path` is set)
    searched: list[str] | None = None


def _path_dirs() -> list[str]:
    return [d for d in os.environ.get("PATH", "").split(os.pathsep) if d]


def locate_binary(
    setting: str | None,
    name: str,
    fallback_globs: Sequence[str] = (),
    *,
    label: str = "binary",
    extra_dirs: Sequence[str | os.PathLike[str]] = (),
) -> Located:
    """Resolve a tool: explicit setting, then `extra_dirs`, then PATH, then fallback globs.

    `label` names the setting in the reason, e.g. "[backends.align] binary". An explicit setting
    is never silently replaced by another candidate.
    """
    if setting:
        raw = str(setting)
        expanded = expand_path(raw)
        note = f" (expanded from {raw!r})" if expanded != raw else ""
        if "$" in expanded:
            note += " (contains an unset environment variable)"
        found = shutil.which(expanded)
        if found:
            return Located(found)
        p = Path(expanded)
        if p.is_file():
            return Located(expanded)  # not executable: the version probe says so
        if p.is_dir():
            why = f"is a directory, not a program{note}"
        elif os.sep in expanded:
            why = f"does not exist{note}"
        else:
            why = f"is not on PATH{note}"
        return Located(
            None,
            f"{label} is set to {raw!r}, but {expanded!r} {why}. Fix the path in the config, or "
            f"remove the setting to search PATH and the default install locations.",
            [],
        )
    searched: list[str] = []
    for d in extra_dirs:
        cand = Path(expand_path(d)) / name
        searched.append(str(cand))
        if cand.is_file():
            return Located(str(cand))
    on_path = shutil.which(name)
    if on_path:
        return Located(on_path)
    dirs = _path_dirs()
    searched.append(f"PATH ({len(dirs)} dir(s)) for {name!r}")
    for pattern in fallback_globs:
        searched.append(pattern)
        hits = sorted(glob.glob(expand_path(pattern)))
        if hits:
            return Located(hits[-1])
    return Located(
        None,
        f"{name!r} not found and {label} is not set. Searched: " + "; ".join(searched)
        + f". Install it, or set {label} to its full path.",
        searched,
    )


async def probe_tool(
    located: Located | str | None,
    args: Sequence[str],
    regex: str,
    *,
    timeout: float = 10.0,
    label: str = "binary",
) -> tuple[str | None, str]:
    """(version, reason): run the located tool; the reason is empty on success."""
    if isinstance(located, str):
        located = Located(located)
    if located is None or located.path is None:
        return None, located.reason if located else f"{label}: no binary"
    res = await probe_version_detail(located.path, args, regex, timeout)
    return res.version, res.reason
