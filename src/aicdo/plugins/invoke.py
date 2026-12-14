"""Calling a plugin the generic way (any kind), with option parsing and result validation."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from aicdo.plugins.base import Plugin, PluginContext
from aicdo.plugins.kinds import PluginKind


def invoke(
    plugin: Plugin,
    kind: PluginKind,
    request: BaseModel,
    options: BaseModel | dict[str, Any] | None,
    ctx: PluginContext,
) -> BaseModel:
    """Run `plugin`'s kind method on `request`; the result is validated against the kind."""
    opts = plugin.parse_options(options)
    ctx.options = opts
    fn = getattr(plugin, kind.method)
    out = fn(request, opts, ctx) if kind.takes_options else fn(request, ctx)
    if isinstance(out, kind.result_model):
        return out
    if isinstance(out, BaseModel | dict):
        data = out.model_dump() if isinstance(out, BaseModel) else out
        return kind.result_model.model_validate(data)
    want = kind.result_model.__name__
    raise TypeError(f"plugin {plugin.name!r} returned {type(out).__name__}, expected {want}")
