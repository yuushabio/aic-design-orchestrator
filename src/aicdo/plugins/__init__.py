"""Plugin framework: placers, routers and constraint finders (and your own kinds)."""

from aicdo.plugins.base import (
    ConstraintFinder,
    NoOptions,
    Placer,
    Plugin,
    PluginContext,
    Router,
    constraint_finder,
    placer,
    plugin,
    router,
)
from aicdo.plugins.invoke import invoke
from aicdo.plugins.kinds import (
    CONSTRAINT_FINDER,
    PLACER,
    ROUTER,
    PluginKind,
    get_kind,
    list_kinds,
    register_kind,
)
from aicdo.plugins.registry import (
    PluginError,
    PluginInfo,
    PluginLoadError,
    PluginNotFound,
    PluginRegistry,
    get_plugin_registry,
    set_plugin_registry,
)

__all__ = [
    "CONSTRAINT_FINDER",
    "PLACER",
    "ROUTER",
    "ConstraintFinder",
    "NoOptions",
    "Placer",
    "Plugin",
    "PluginContext",
    "PluginError",
    "PluginInfo",
    "PluginKind",
    "PluginLoadError",
    "PluginNotFound",
    "PluginRegistry",
    "Router",
    "constraint_finder",
    "get_kind",
    "get_plugin_registry",
    "invoke",
    "list_kinds",
    "placer",
    "plugin",
    "register_kind",
    "router",
    "set_plugin_registry",
]
