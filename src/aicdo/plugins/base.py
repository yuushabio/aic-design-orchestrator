"""Plugin base classes, the context handed to plugins, and the registration decorators."""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar

from pydantic import BaseModel, ConfigDict

from aicdo.ir.cellspec import Constraints
from aicdo.ir.constraint_schema import with_constraints
from aicdo.ir.netlist import Netlist
from aicdo.ir.physical import Placement, PlacementProblem, Routing, RoutingProblem

if TYPE_CHECKING:
    from aicdo.backends.base import BackendContext


class NoOptions(BaseModel):
    """Options of a plugin that has none."""

    model_config = ConfigDict(extra="forbid")


class RawOptions(BaseModel):
    """Unvalidated options (used where the real model lives in another interpreter)."""

    model_config = ConfigDict(extra="allow")


@dataclass
class PluginContext:
    """What a plugin may use besides its input: where to write, log and report progress."""

    project_root: Path | None = None
    run_dir: Path | None = None
    pdk: str | None = None
    pdk_root: str | None = None
    pdk_roots: dict[str, str] = field(default_factory=dict)
    settings: dict[str, Any] = field(default_factory=dict)
    #: `[backends.<provider>]` of the project config for the plugin's `provider` (filled by the
    #: registry; not sent to workers)
    provider_settings: dict[str, Any] = field(default_factory=dict)
    options: BaseModel | None = None
    on_log: Callable[[str], None] | None = None
    on_progress: Callable[[float, str], None] | None = None

    def log(self, line: str) -> None:
        if self.on_log:
            self.on_log(line)

    def progress(self, fraction: float, message: str = "") -> None:
        if self.on_progress:
            self.on_progress(fraction, message)

    def work_dir(self) -> Path:
        """A directory the plugin may write to (the run dir, created on demand)."""
        d = self.run_dir or Path.cwd()
        d.mkdir(parents=True, exist_ok=True)
        return d

    @classmethod
    def from_backend(cls, bctx: BackendContext, settings: dict[str, Any] | None = None) -> Any:
        return cls(
            project_root=bctx.project_root,
            run_dir=bctx.run_dir,
            pdk=bctx.pdk,
            pdk_root=bctx.pdk_root,
            pdk_roots=dict(bctx.pdk_roots),
            settings=settings or {},
            on_log=bctx.on_log,
            on_progress=bctx.on_progress,
        )

    def to_wire(self) -> dict[str, Any]:
        return {
            "project_root": str(self.project_root) if self.project_root else None,
            "run_dir": str(self.run_dir) if self.run_dir else None,
            "pdk": self.pdk,
            "pdk_root": self.pdk_root,
            "pdk_roots": self.pdk_roots,
            "settings": self.settings,
        }

    @classmethod
    def from_wire(cls, d: dict[str, Any]) -> PluginContext:
        return cls(
            project_root=Path(d["project_root"]) if d.get("project_root") else None,
            run_dir=Path(d["run_dir"]) if d.get("run_dir") else None,
            pdk=d.get("pdk"),
            pdk_root=d.get("pdk_root"),
            pdk_roots=d.get("pdk_roots") or {},
            settings=d.get("settings") or {},
        )


#: Config of the registry that is loading a plugin; lets a plugin's constructor (availability
#: check) read the project config, which a `PluginContext` is not yet there to carry.
ACTIVE_CONFIG: ContextVar[Any] = ContextVar("aicdo_plugin_config", default=None)


def active_provider_settings(provider: str) -> dict[str, Any]:
    """`[backends.<provider>]` of the config of the registry now loading a plugin (else empty)."""
    cfg = ACTIVE_CONFIG.get()
    return cfg.backend_settings(provider) if cfg is not None else {}


class Plugin:
    """Common base of every plugin.

    Subclass one of `Placer`, `Router`, `ConstraintFinder` (or set `kind` yourself for a custom
    kind). `Options` is a pydantic model; the UI builds its form from the JSON schema.
    """

    kind: str = ""
    name: str = ""
    version: str = "0.1.0"
    description: str = ""
    #: human-readable name for pickers (default: the id)
    title: str = ""
    #: picker group ("Reference (AICDO)", "MAGICAL", ...); default: by where the plugin came from
    group: str = ""
    #: who offers the plugin in the Backend select of Placing / Routing: a backend id (its own
    #: engines are listed with it) or a provider name ("aicdo"); default: the group
    provider: str = ""
    Options: ClassVar[type[BaseModel]] = NoOptions
    #: kinds of the design's shared constraints the plugin consumes (`symmetry_pairs`,
    #: `matching_groups`, ... see `aicdo.ir.constraint_schema.KINDS`): each becomes a field of
    #: the options form, edited on the design. A kind not listed here is never shown
    constraints: ClassVar[tuple[str, ...]] = ()
    #: composer styles the plugin builds matching groups with (default: only kept together)
    matching_styles: ClassVar[tuple[str, ...]] = ()

    def parse_options(self, raw: BaseModel | dict[str, Any] | None) -> BaseModel:
        if isinstance(raw, self.Options):
            return raw
        data = raw.model_dump() if isinstance(raw, BaseModel) else (raw or {})
        return self.Options.model_validate(data)

    def options_schema(self) -> dict[str, Any]:
        """JSON schema of the options form: the `Options` model, plus one field per constraint
        kind in `constraints` (see `aicdo.ir.constraint_schema`)."""
        schema = self.Options.model_json_schema()
        if not self.constraints:
            return schema
        return with_constraints(schema, self.constraints, styles=self.matching_styles or None)

    def close(self) -> None:  # noqa: B027 - optional hook
        """Release resources (workers override this)."""


class Placer(Plugin):
    kind = "placer"

    def place(self, problem: PlacementProblem, options: Any, ctx: PluginContext) -> Placement:
        raise NotImplementedError


class Router(Plugin):
    kind = "router"

    def route(self, problem: RoutingProblem, options: Any, ctx: PluginContext) -> Routing:
        raise NotImplementedError


class ConstraintFinder(Plugin):
    kind = "constraint_finder"

    def find(self, netlist: Netlist, ctx: PluginContext) -> Constraints:
        """Options, if any, are in `ctx.options`."""
        raise NotImplementedError


# ------------------------------------------------------------------ decorators

_T = TypeVar("_T", bound=type[Plugin])

#: Plugin classes decorated since the last `collect()`; used while a plugin file is imported.
_COLLECTED: list[type[Plugin]] = []


def plugin(kind: str, name: str) -> Callable[[_T], _T]:
    """Mark a class as plugin `name` of `kind` (the generic form of `@placer(...)`)."""

    def deco(cls: _T) -> _T:
        cls.kind = kind
        cls.name = name
        _COLLECTED.append(cls)
        return cls

    return deco


def placer(name: str) -> Callable[[_T], _T]:
    return plugin("placer", name)


def router(name: str) -> Callable[[_T], _T]:
    return plugin("router", name)


def constraint_finder(name: str) -> Callable[[_T], _T]:
    return plugin("constraint_finder", name)


def drain_collected() -> list[type[Plugin]]:
    out = list(_COLLECTED)
    _COLLECTED.clear()
    return out
