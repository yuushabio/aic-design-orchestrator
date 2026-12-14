"""Lazy backend discovery via entry points, plus programmatic registration."""

from __future__ import annotations

import os
from importlib.metadata import EntryPoint, entry_points

from aicdo.backends.base import Backend
from aicdo.ir.backendname import set_resolver, warn_renamed

ENTRY_POINT_GROUP = "aicdo.backends"

#: Test-only backends: not discovered unless $AICDO_FAKE_BACKEND is set.
HIDDEN = frozenset({"fake"})


def _hidden_enabled() -> bool:
    return os.environ.get("AICDO_FAKE_BACKEND", "").strip().lower() in ("1", "true", "yes", "on")

_Entry = EntryPoint | type[Backend] | Backend


class UnknownBackend(KeyError):
    pass


class BackendRegistry:
    def __init__(self, discover: bool = True) -> None:
        self._entries: dict[str, _Entry] = {}
        self._instances: dict[str, Backend] = {}
        self._errors: dict[str, str] = {}
        self._discover = discover
        self._discovered = False

    def register(self, backend: type[Backend] | Backend, name: str | None = None) -> None:
        """Register a backend class or instance (used by tests and plugins)."""
        key = name or backend.name
        self._entries[key] = backend
        self._instances.pop(key, None)
        if isinstance(backend, Backend):
            self._instances[key] = backend

    def _ensure_discovered(self) -> None:
        if self._discovered or not self._discover:
            return
        self._discovered = True
        show_hidden = _hidden_enabled()
        for ep in entry_points(group=ENTRY_POINT_GROUP):
            if ep.name in HIDDEN and not show_hidden:
                continue
            self._entries.setdefault(ep.name, ep)

    def names(self) -> list[str]:
        self._ensure_discovered()
        return sorted(self._entries)

    def load_errors(self) -> dict[str, str]:
        return dict(self._errors)

    def has(self, name: str) -> bool:
        return name in self.names()

    def _class_of(self, name: str) -> object | None:
        entry = self._instances.get(name) or self._entries.get(name)
        try:
            return entry.load() if isinstance(entry, EntryPoint) else entry
        except Exception:  # noqa: BLE001 - a broken backend has no aliases to offer
            return None

    def aliases_of(self, name: str) -> tuple[str, ...]:
        """Old ids of `name` (`Backend.aliases`)."""
        self._ensure_discovered()
        return tuple(getattr(self._class_of(name), "aliases", ()) or ())

    def resolve_alias(self, name: str) -> str | None:
        """The registered backend that has `name` as an old id, else None (also None when
        `name` is itself registered)."""
        self._ensure_discovered()
        if name in self._entries or name in self._instances:
            return None
        for key in sorted({*self._entries, *self._instances}):
            if name in self.aliases_of(key):
                return key
        return None

    def canonical(self, name: str, where: str = "") -> str:
        """The current id of `name`: an old id resolves, with a warning to update `where`."""
        new = self.resolve_alias(name)
        if new is None:
            return name
        warn_renamed(name, new, where)
        return new

    def title(self, name: str) -> str:
        """Display name of a registered backend without constructing it (the id if unknown)."""
        self._ensure_discovered()
        entry = self._instances.get(name) or self._entries.get(name)
        try:
            cls = entry.load() if isinstance(entry, EntryPoint) else entry
        except Exception:
            return name
        return str(getattr(cls, "title", "") or name)

    def get(self, name: str) -> Backend:
        self._ensure_discovered()
        name = self.canonical(name, "the request or config naming it")
        if name in self._instances:
            return self._instances[name]
        if name not in self._entries:
            raise UnknownBackend(f"unknown backend {name!r}; known: {', '.join(self.names())}")
        entry = self._entries[name]
        try:
            cls = entry.load() if isinstance(entry, EntryPoint) else entry
            inst = cls() if isinstance(cls, type) else cls
        except Exception as exc:
            self._errors[name] = f"{type(exc).__name__}: {exc}"
            raise
        self._instances[name] = inst
        return inst


default_registry = BackendRegistry()
set_resolver(default_registry.resolve_alias)


def register(backend: type[Backend] | Backend, name: str | None = None) -> None:
    default_registry.register(backend, name)
