"""The only seam to SKILL: a small session protocol plus the lazy skillbridge implementation."""

from __future__ import annotations

import importlib
from typing import Any, Protocol, runtime_checkable


class SkillError(Exception):
    """A SKILL call failed, returned nil where an object was required, or skillbridge is absent."""


@runtime_checkable
class SkillSession(Protocol):
    def call(self, fn: str, *args: Any) -> Any:
        """Call the SKILL function `fn` (e.g. "dbCreateRect") with Python args; returns its value.

        Lists become SKILL lists, None becomes nil, remote objects stay opaque handles.
        """
        ...

    def close(self) -> None: ...


class SkillbridgeSession:
    """SkillSession over a skillbridge Workspace (imported lazily)."""

    def __init__(self, workspace: Any) -> None:
        self._ws = workspace

    def call(self, fn: str, *args: Any) -> Any:
        try:
            return self._ws[fn](*args)
        except Exception as exc:
            raise SkillError(f"{fn} failed: {exc}") from exc

    def close(self) -> None:
        close = getattr(self._ws, "close", None)
        if callable(close):
            close()


def skillbridge_version() -> str | None:
    try:
        from importlib import metadata

        return metadata.version("skillbridge")
    except Exception:
        return None


def open_skillbridge(workspace_id: str | None = None) -> SkillSession:
    """Open a skillbridge Workspace; raises SkillError if the package or server is missing."""
    try:
        mod = importlib.import_module("skillbridge")
    except ImportError as exc:
        raise SkillError("skillbridge is not installed (pip install 'aicdo[virtuoso]')") from exc
    try:
        ws = mod.Workspace.open(workspace_id) if workspace_id else mod.Workspace.open()
    except Exception as exc:
        raise SkillError(f"cannot connect to Virtuoso (is pyStartServer running?): {exc}") from exc
    return SkillbridgeSession(ws)
