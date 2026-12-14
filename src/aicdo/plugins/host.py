"""Plugin host: loads one plugin in this interpreter and serves it over stdio JSON-RPC.

    python -m aicdo.plugins.host --name NAME [--kind KIND] [--factory pkg.mod:Class]
                                  [--file plugin.py]

Without --factory/--file the plugin is looked up in the entry-point groups `aicdo.<kind>s`
(of every kind when --kind is not given). Methods: `describe`, `run`, `shutdown`.
"""

from __future__ import annotations

import argparse
import importlib
import sys
import traceback
from pathlib import Path
from typing import IO, Any

from aicdo.core.worker import protocol as p
from aicdo.plugins.base import Plugin, PluginContext
from aicdo.plugins.invoke import invoke
from aicdo.plugins.kinds import get_kind
from aicdo.plugins.registry import find_in_entry_points, load_plugin_file


def load_plugin(name: str, kind: str | None, factory: str | None, file: str | None) -> Plugin:
    if factory:
        mod, _, attr = factory.partition(":")
        obj = getattr(importlib.import_module(mod), attr)
        return obj() if isinstance(obj, type) else obj  # type: ignore[no-any-return]
    if file:
        for cls in load_plugin_file(Path(file)):
            if cls.name == name and (kind is None or cls.kind == kind):
                return cls()
        raise LookupError(f"{file} defines no plugin {name!r}")
    found = find_in_entry_points(name, kind)
    if found is None:
        raise LookupError(f"no plugin {name!r} in the aicdo entry points of this interpreter")
    return found


class PluginHost:
    def __init__(self, plugin: Plugin, out: IO[bytes]) -> None:
        self.plugin = plugin
        self.out = out

    def send(self, msg: dict[str, Any]) -> None:
        self.out.write(p.encode(msg))
        self.out.flush()

    def handle(self, msg: dict[str, Any]) -> bool:
        """Serve one message; False after `shutdown`."""
        id_ = msg.get("id")
        method = msg.get("method")
        params: dict[str, Any] = msg.get("params") or {}
        try:
            if method == "describe":
                self.send(
                    p.result(
                        id_,
                        {
                            "name": self.plugin.name,
                            "kind": self.plugin.kind,
                            "version": self.plugin.version,
                            "description": self.plugin.description,
                            "title": self.plugin.title,
                            "group": self.plugin.group,
                            "provider": self.plugin.provider,
                            "options_schema": self.plugin.options_schema(),
                        },
                    )
                )
            elif method == "run":
                kind = get_kind(self.plugin.kind)
                request = kind.request_model.model_validate(params["request"])
                ctx = PluginContext.from_wire(params.get("ctx") or {})
                ctx.on_log = lambda line: self.send(p.notification("log", {"line": line}))
                ctx.on_progress = lambda f, m: self.send(
                    p.notification("progress", {"fraction": f, "message": m})
                )
                result = invoke(self.plugin, kind, request, params.get("options"), ctx)
                self.send(p.result(id_, result.model_dump(mode="json")))
            elif method == "shutdown":
                self.send(p.result(id_, True))
                return False
            else:
                self.send(p.error(id_, p.METHOD_NOT_FOUND, f"unknown method {method!r}"))
        except Exception as exc:
            self.send(
                p.error(
                    id_, p.BACKEND_ERROR, f"{type(exc).__name__}: {exc}", traceback.format_exc()
                )
            )
        return True

    def serve(self, stdin: IO[bytes]) -> None:
        for line in stdin:
            if not line.strip():
                continue
            try:
                msg = p.decode(line)
            except ValueError as exc:
                self.send(p.error(None, p.PARSE_ERROR, str(exc)))
                continue
            if not self.handle(msg):
                break


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="aicdo-plugin-host")
    ap.add_argument("--name", required=True)
    ap.add_argument("--kind", default=None)
    ap.add_argument("--factory", default=None, help="module:Class, bypasses entry points")
    ap.add_argument("--file", default=None, help="plugin .py file using the decorators")
    args = ap.parse_args(argv)
    proto_out = sys.stdout.buffer
    stdin = sys.stdin.buffer
    sys.stdout = sys.stderr  # plugin code must not corrupt the protocol stream
    plugin = load_plugin(args.name, args.kind, args.factory, args.file)
    PluginHost(plugin, proto_out).serve(stdin)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
