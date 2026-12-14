"""Lazy plugin discovery: entry points, project files, config paths and out-of-process workers.

Modelled on `aicdo.backends.registry`: nothing is imported until the registry is asked for
a listing or a plugin, and a plugin that fails to load is reported with its error instead of
breaking the listing.

Sources, from lowest to highest priority (a later source shadows an earlier one):

1. entry points `aicdo.<kind>s` (`aicdo.placers`, `aicdo.routers`, ...),
2. python files of `[plugins] paths = [...]` in the config,
3. `<project>/plugins/*.py`,
4. `[plugins.<name>] python = "..."` workers (the plugin runs in that interpreter).

Files use the decorators of `aicdo.plugins.base`; they are re-imported when their mtime
changes (or a file appears/disappears).
"""

from __future__ import annotations

import hashlib
import importlib.util
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from aicdo.core.config import Config, load_config
from aicdo.plugins import base
from aicdo.plugins.base import Plugin, PluginContext
from aicdo.plugins.invoke import invoke
from aicdo.plugins.kinds import get_kind, list_kinds
from aicdo.plugins.worker import WorkerClient, make_worker_plugin

Origin = Literal["entry_point", "project_file", "config_path", "worker"]
#: Picker group of a plugin that names none, by where it was found.
ORIGIN_GROUPS: dict[str, str] = {
    "entry_point": "Installed plugins",
    "config_path": "Config plugins",
    "project_file": "Project plugins",
    "worker": "Worker plugins",
}
_PRIORITY: dict[str, int] = {"entry_point": 0, "config_path": 1, "project_file": 2, "worker": 3}
UNKNOWN_KIND = "unknown"
#: aicdo's own plugins by entry-point group, mirroring pyproject.toml. A fallback for installs
#: whose metadata predates an entry (e.g. an editable install that cannot be rebuilt offline).
BUILTIN_PLUGINS: dict[str, dict[str, str]] = {
    "aicdo.placers": {
        "rows": "aicdo.plugins.reference.rows:RowsPlacer",
        "anneal": "aicdo.plugins.reference.anneal:AnnealPlacer",
        "magical.ideaplace": "aicdo.backends.magical.plugins:IdeaPlace",
        "magical.ideaplace_hier": "aicdo.backends.magical.plugins:IdeaPlaceHier",
    },
    "aicdo.routers": {
        "maze": "aicdo.plugins.reference.maze:MazeRouter",
        "magical.anaroute": "aicdo.backends.magical.plugins:Anaroute",
    },
    "aicdo.constraint_finders": {
        "pairs": "aicdo.plugins.reference.pairs:PairsFinder",
        "align.topology": "aicdo.backends.align.plugin:AlignTopology",
    },
}


class PluginError(Exception):
    pass


class PluginNotFound(PluginError, KeyError):
    pass


class PluginLoadError(PluginError):
    pass


class PluginInfo(BaseModel):
    name: str
    kind: str
    origin: Origin
    version: str = ""
    title: str = ""
    description: str = ""
    group: str = Field("", description="Picker group: the plugin's own, else by origin")
    provider: str = Field("", description="Backend id or provider name; empty: by group")
    options_schema: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    source: str | None = Field(None, description="File, entry point or interpreter")


@dataclass
class _Entry:
    name: str
    kind: str
    origin: Origin
    source: str
    make: Callable[[], Plugin] | None = None
    error: str | None = None
    instance: Plugin | None = None

    def load(self) -> Plugin:
        if self.instance is not None:
            return self.instance
        if self.error is not None or self.make is None:
            raise PluginLoadError(self.error or "not loadable")
        try:
            inst = self.make()
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
            raise PluginLoadError(self.error) from exc
        if not inst.name:
            inst.name = self.name
        self.instance = inst
        return inst


def _error_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


# ------------------------------------------------------------------ loading helpers


def load_plugin_file(path: Path) -> list[type[Plugin]]:
    """Import a plugin file and return the classes it registered with the decorators."""
    path = path.resolve()
    mod_name = "aicdo_plugin_" + hashlib.sha1(str(path).encode()).hexdigest()[:10]
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot import {path}")
    module = importlib.util.module_from_spec(spec)
    base.drain_collected()
    sys.modules[mod_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(mod_name, None)
        base.drain_collected()
        raise
    return base.drain_collected()


def _instantiate(obj: Any) -> Plugin:
    inst = obj() if isinstance(obj, type) else obj
    if not isinstance(inst, Plugin):
        raise TypeError(f"{obj!r} is not a Plugin")
    return inst


def _group_entry_points(group: str) -> list[EntryPoint]:
    """Installed entry points of `group`, then built-ins whose name no real one provides."""
    eps = list(entry_points(group=group))
    seen = {ep.name for ep in eps}
    for name, value in BUILTIN_PLUGINS.get(group, {}).items():
        if name not in seen:
            eps.append(EntryPoint(name=name, value=value, group=group))
    return eps


def find_in_entry_points(name: str, kind: str | None = None) -> Plugin | None:
    """Load plugin `name` from the entry points of this interpreter (used by the host)."""
    kinds = [get_kind(kind)] if kind else list_kinds()
    for k in kinds:
        for ep in _group_entry_points(k.entry_point_group):
            if ep.name == name:
                inst = _instantiate(ep.load())
                inst.kind = k.name
                if not inst.name:
                    inst.name = name
                return inst
    return None


def _worker_maker(client: WorkerClient) -> Callable[[], Plugin]:
    def make() -> Plugin:
        return make_worker_plugin(client)

    return make


def _entry_point_entries() -> list[_Entry]:
    out: list[_Entry] = []
    for kind in list_kinds():
        for ep in _group_entry_points(kind.entry_point_group):
            out.append(_ep_entry(ep, kind.name))
    return out


def _ep_entry(ep: EntryPoint, kind: str) -> _Entry:
    def make() -> Plugin:
        inst = _instantiate(ep.load())
        inst.kind = kind
        return inst

    return _Entry(ep.name, kind, "entry_point", ep.value, make)


@dataclass
class _FileState:
    stamp: tuple[int, int]
    entries: list[_Entry] = field(default_factory=list)


def _file_entries(path: Path, origin: Origin) -> list[_Entry]:
    try:
        classes = load_plugin_file(path)
    except BaseException as exc:
        if isinstance(exc, KeyboardInterrupt):
            raise
        return [_Entry(path.stem, UNKNOWN_KIND, origin, str(path), error=_error_text(exc))]
    out: list[_Entry] = []
    for cls in classes:
        out.append(_Entry(cls.name or path.stem, cls.kind, origin, str(path), make=cls))
    if not out:
        out.append(
            _Entry(
                path.stem,
                UNKNOWN_KIND,
                origin,
                str(path),
                error="no plugin registered (use @placer/@router/@constraint_finder)",
            )
        )
    return out


def _stamp(path: Path) -> tuple[int, int]:
    st = path.stat()
    return (st.st_mtime_ns, st.st_size)


class PluginRegistry:
    def __init__(
        self,
        project_root: Path | str | None = None,
        config: Config | None = None,
        entry_points_enabled: bool = True,
    ) -> None:
        self.root = Path(project_root).resolve() if project_root else None
        if config is None:
            config = load_config(self.root) if self.root else Config()
        self.config = config
        self._ep_enabled = entry_points_enabled
        self._ep_entries: list[_Entry] | None = None
        self._files: dict[Path, tuple[Origin, _FileState]] = {}
        self._workers: list[_Entry] | None = None
        self._clients: list[WorkerClient] = []
        self._lock = threading.RLock()

    # -- sources ------------------------------------------------------------------
    def _plugin_files(self) -> list[tuple[Path, Origin]]:
        found: list[tuple[Path, Origin]] = []
        for raw in self.config.plugin_paths():
            p = Path(raw).expanduser()
            if not p.is_absolute() and self.root:
                p = self.root / p
            if p.is_dir():
                found += [(f, "config_path") for f in sorted(p.glob("*.py"))]
            elif p.is_file():
                found.append((p, "config_path"))
        if self.root and (self.root / "plugins").is_dir():
            found += [
                (f, "project_file")
                for f in sorted((self.root / "plugins").glob("*.py"))
                if not f.name.startswith("_")
            ]
        return [(p.resolve(), o) for p, o in found]

    def _refresh_files(self) -> None:
        wanted = dict(self._plugin_files())
        for gone in set(self._files) - set(wanted):
            del self._files[gone]
        for path, origin in wanted.items():
            try:
                stamp = _stamp(path)
            except OSError:
                self._files.pop(path, None)
                continue
            cur = self._files.get(path)
            if cur is None or cur[1].stamp != stamp or cur[0] != origin:
                self._files[path] = (origin, _FileState(stamp, _file_entries(path, origin)))

    def _worker_entries(self) -> list[_Entry]:
        if self._workers is not None:
            return self._workers
        out: list[_Entry] = []
        for name, cfg in self.config.plugin_workers().items():
            python = str(cfg["python"])
            client = WorkerClient(
                python,
                name,
                kind=cfg.get("kind"),
                factory=cfg.get("factory"),
                file=cfg.get("file"),
                env={str(k): str(v) for k, v in (cfg.get("env") or {}).items()},
            )
            self._clients.append(client)
            ent = _Entry(
                name,
                str(cfg.get("kind") or UNKNOWN_KIND),
                "worker",
                python,
                make=_worker_maker(client),
            )
            if not cfg.get("kind"):  # the kind is only known after the worker described itself
                try:
                    inst = self._load(ent)
                    ent.kind = inst.kind
                except PluginLoadError:
                    pass
            out.append(ent)
        self._workers = out
        return out

    def _combined(self) -> dict[tuple[str, str], _Entry]:
        with self._lock:
            if self._ep_entries is None:
                self._ep_entries = _entry_point_entries() if self._ep_enabled else []
            self._refresh_files()
            groups: list[_Entry] = [*self._ep_entries]
            for origin_rank in ("config_path", "project_file"):
                for _, (origin, st) in self._files.items():
                    if origin == origin_rank:
                        groups += st.entries
            groups += self._worker_entries()
            out: dict[tuple[str, str], _Entry] = {}
            for e in groups:
                key = (e.kind, e.name)
                if e.kind == UNKNOWN_KIND:
                    key = (e.kind, f"{e.source}:{e.name}")
                prev = out.get(key)
                if prev is None or _PRIORITY[e.origin] >= _PRIORITY[prev.origin]:
                    out[key] = e
            return out

    # -- public API ----------------------------------------------------------------
    def reload(self) -> list[PluginInfo]:
        """Forget everything cached (instances, imported files, workers) and rediscover."""
        with self._lock:
            for e in self._ep_entries or []:
                if e.instance is not None:
                    e.instance.close()
            for c in self._clients:
                c.close()
            self._clients, self._workers = [], None
            self._files.clear()
            self._ep_entries = None
            return self.list_plugins()

    def close(self) -> None:
        with self._lock:
            for c in self._clients:
                c.close()
            self._clients, self._workers = [], None

    def names(self, kind: str) -> list[str]:
        return sorted(n for (k, n), e in self._combined().items() if k == kind and not e.error)

    def info(self, entry: _Entry) -> PluginInfo:
        info = PluginInfo(
            name=entry.name,
            kind=entry.kind,
            origin=entry.origin,
            source=entry.source,
            error=entry.error,
        )
        if entry.error is None:
            try:
                p = self._load(entry)
                info.version, info.description = p.version, p.description
                info.title = p.title or p.name
                info.group = p.group or ORIGIN_GROUPS[entry.origin]
                info.provider = p.provider
                info.options_schema = p.options_schema()
            except Exception:
                info.error = entry.error or "failed to load"
        else:
            info.error = entry.error
        if not info.group:
            info.group = ORIGIN_GROUPS[entry.origin]
        if not info.title:
            info.title = entry.name
        return info

    def list_plugins(self, kind: str | None = None) -> list[PluginInfo]:
        """All plugins (broken ones with `error` set). Broken files of unknown kind always show."""
        rows = [
            self.info(e)
            for (k, _), e in sorted(self._combined().items())
            if kind is None or k in (kind, UNKNOWN_KIND)
        ]
        return rows

    def get(self, kind: str, name: str) -> Plugin:
        get_kind(kind)
        entry = self._combined().get((kind, name))
        if entry is None:
            known = ", ".join(self.names(kind)) or "none"
            raise PluginNotFound(f"no {kind} plugin {name!r}; known: {known}")
        return self._load(entry)

    def _load(self, entry: _Entry) -> Plugin:
        token = base.ACTIVE_CONFIG.set(self.config)
        try:
            return entry.load()
        finally:
            base.ACTIVE_CONFIG.reset(token)

    def run(
        self,
        kind: str,
        name: str,
        request: BaseModel,
        options: BaseModel | dict[str, Any] | None = None,
        ctx: PluginContext | None = None,
    ) -> BaseModel:
        """Load plugin `name` and run it on `request` (options validated by the plugin)."""
        plugin = self.get(kind, name)
        ctx = ctx or PluginContext()
        if plugin.provider and not ctx.provider_settings:
            ctx.provider_settings = self.config.backend_settings(plugin.provider)
        return invoke(plugin, get_kind(kind), request, options, ctx)

    def place(
        self,
        name: str,
        problem: BaseModel,
        options: BaseModel | dict[str, Any] | None = None,
        ctx: PluginContext | None = None,
    ) -> Any:
        return self.run("placer", name, problem, options, ctx)

    def route(
        self,
        name: str,
        problem: BaseModel,
        options: BaseModel | dict[str, Any] | None = None,
        ctx: PluginContext | None = None,
    ) -> Any:
        return self.run("router", name, problem, options, ctx)

    def find(
        self,
        name: str,
        netlist: BaseModel,
        options: BaseModel | dict[str, Any] | None = None,
        ctx: PluginContext | None = None,
    ) -> Any:
        return self.run("constraint_finder", name, netlist, options, ctx)


# ------------------------------------------------------------------ shared instances

_REGISTRIES: dict[Path, PluginRegistry] = {}


def get_plugin_registry(project_root: Path | str) -> PluginRegistry:
    """The registry for a project (created on first use, shared with the engine)."""
    root = Path(project_root).resolve()
    reg = _REGISTRIES.get(root)
    if reg is None:
        reg = _REGISTRIES[root] = PluginRegistry(root)
    return reg


def set_plugin_registry(project_root: Path | str, registry: PluginRegistry) -> None:
    _REGISTRIES[Path(project_root).resolve()] = registry
