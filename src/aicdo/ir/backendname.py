"""Backend ids with renames: an old id (a `Backend.aliases` entry) resolves to the current one.

Generic: no backend is named here. The backend registry installs the resolver; until then (or for
a name it does not know) the name passes through unchanged. Every use of an old id logs a warning
saying what to update, never silently (once per id and place, so loading a design does not spam).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Annotated

from pydantic import BeforeValidator

log = logging.getLogger("aicdo.backends.aliases")

_resolver: Callable[[str], str | None] | None = None
_warned: set[tuple[str, str]] = set()


def set_resolver(fn: Callable[[str], str | None] | None) -> None:
    """The registry's `canonical id of an alias, else None` lookup."""
    global _resolver
    _resolver = fn


def reset_alias_warnings() -> None:
    _warned.clear()


def warn_renamed(old: str, new: str, where: str) -> None:
    if (old, where) in _warned:
        return
    _warned.add((old, where))
    log.warning("backend %r was renamed to %r; update %s", old, new, where or "the caller")


def canonical_backend(name: str, where: str = "") -> str:
    """The current id of `name` (an alias resolves, with a warning naming `where` to update)."""
    if _resolver is None or not isinstance(name, str):
        return name
    new = _resolver(name)
    if new is None or new == name:
        return name
    warn_renamed(name, new, where)
    return new


def _before(value: object) -> object:
    return (
        canonical_backend(value, "a stored design / request") if isinstance(value, str) else value
    )


#: A backend id field: an old (aliased) id is replaced by the current one, with a warning.
BackendName = Annotated[str, BeforeValidator(_before)]
