"""Config loading: layered TOML files, deep-merged, lowest to highest priority.

1. ~/.config/aicdo/config.toml (global user defaults, only if it exists)
2. <project>/aicdo.toml (committed project file)
3. <project>/.aicdo/config.toml (machine-local, overrides the project file)
4. AICDO_CONFIG (explicit file, if set; a missing file raises)
"""

from __future__ import annotations

import logging
import os
import re
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator

from aicdo.ir.backendname import canonical_backend, warn_renamed

log = logging.getLogger(__name__)


class ConfigError(Exception):
    """A config file is missing, unparsable or invalid; the message is one readable line."""


class Config(BaseModel):
    pdk: str | None = None
    pdk_root: str | None = None
    pdk_roots: dict[str, str] = Field(
        default_factory=dict,
        description="Per-PDK roots (`[pdk_roots]` name = path), for projects using several PDKs; "
        "`pdk_root` may instead be a directory that holds them all",
    )
    defaults: dict[str, str] = Field(default_factory=dict)

    @field_validator("defaults")
    @classmethod
    def _default_backends(cls, value: dict[str, str]) -> dict[str, str]:
        """`[defaults]` ids that are old names of a backend resolve to the current one (warned)."""
        return {
            k: canonical_backend(v, "[defaults] in the config") if isinstance(v, str) else v
            for k, v in value.items()
        }
    backends: dict[str, dict[str, Any]] = Field(default_factory=dict)
    server: dict[str, Any] = Field(default_factory=dict)
    stages: dict[str, Any] = Field(
        default_factory=dict,
        description="Per-stage settings, e.g. [stages.routing] backend; "
        '[stages] foreign_cell = "rebuild" | "error" (backends that cannot use the cell)',
    )
    plugins: dict[str, Any] = Field(
        default_factory=dict,
        description="[plugins] paths = [...] and one [plugins.<name>] python = ... per worker",
    )
    files: dict[str, Any] = Field(
        default_factory=dict,
        description="[files] roots = [...]: extra directories the web's file browser may list "
        "(besides the project, the design and the PDK roots)",
    )
    templates: dict[str, Any] = Field(
        default_factory=dict,
        description="[templates] dir = \"...\": root of the per-backend user template directories "
        "(default <project>/.aicdo/templates); `[backends.<name>] user_template_dir` overrides "
        "one backend's",
    )
    sources: list[str] = Field(default_factory=list, description="Config files that were read")
    origins: dict[str, str] = Field(
        default_factory=dict,
        description="`backends.<name>.<key>` -> the (highest-priority) config file that set it",
    )

    def backend_origins(self, name: str, aliases: Sequence[str] = ()) -> dict[str, str]:
        """Setting key -> config file that set `[backends.<name>] key` (last layer wins);
        `[backends.<old id>]` tables of `aliases` count too, the current id's table winning."""
        out: dict[str, str] = {}
        for n in (*reversed(aliases), name):
            prefix = f"backends.{n}."
            for k, v in self.origins.items():
                if k.startswith(prefix):
                    out[k[len(prefix) :]] = v
        return out

    def file_roots(self) -> list[str]:
        """`[files] roots`: extra directories the file browser may show."""
        raw = self.files.get("roots", [])
        return [str(p) for p in raw] if isinstance(raw, list) else []

    def files_any_dir(self) -> bool:
        """`[files] any_dir` (default true): the file browser also offers Home and `/`."""
        v = self.files.get("any_dir", True)
        if isinstance(v, bool):
            return v
        return str(v).strip().lower() not in ("0", "false", "no", "off")

    def stage_backend(self, stage: str) -> str | None:
        table = self.stages.get(stage)
        value = table.get("backend") if isinstance(table, dict) else None
        if not value:
            return None
        return canonical_backend(str(value), f"[stages.{stage}] backend in the config")

    def foreign_cell(self) -> str | None:
        """`[stages] foreign_cell`: "rebuild" | "error" (None: unset)."""
        value = self.stages.get("foreign_cell")
        return str(value).lower() if isinstance(value, str) and value else None

    def plugin_paths(self) -> list[str]:
        """Extra plugin files/directories from `[plugins] paths`."""
        raw = self.plugins.get("paths", [])
        return [str(p) for p in raw] if isinstance(raw, list) else []

    def plugin_workers(self) -> dict[str, dict[str, Any]]:
        """`[plugins.<name>]` tables that name a `python` interpreter (out-of-process plugins)."""
        return {
            k: dict(v) for k, v in self.plugins.items() if isinstance(v, dict) and v.get("python")
        }

    def backend_settings(self, name: str, aliases: Sequence[str] = ()) -> dict[str, Any]:
        """`[backends.<name>]`, with a leading `~` of string values (paths) expanded.

        A table under an old id (`aliases`, see `Backend.aliases`) is still read, with a warning;
        when both exist they are merged and the current id's table wins (also warned).
        """
        merged: dict[str, Any] = {}
        for old in reversed(aliases):  # `aliases` is newest first: the newer table wins
            if old in self.backends:
                where = f"[backends.{old}] in the config (rename the table to [backends.{name}])"
                warn_renamed(old, name, where)
                if name in self.backends:
                    log.warning(
                        "config has both [backends.%s] and [backends.%s]: merged, the latter wins",
                        old, name,
                    )  # fmt: skip
                merged.update(self.backends[old])
        merged.update(self.backends.get(name, {}))
        return {k: _expand_home(v) for k, v in merged.items()}


def _expand_home(value: Any) -> Any:
    if isinstance(value, str) and (value == "~" or value.startswith("~/")):
        return str(Path(value).expanduser())
    if isinstance(value, list):
        return [_expand_home(v) for v in value]
    return value


def _global_candidate(env: Mapping[str, str]) -> Path:
    home = Path(env.get("HOME") or Path.home())
    return home / ".config" / "aicdo" / "config.toml"


def _global_config_path(env: Mapping[str, str]) -> Path | None:
    p = _global_candidate(env)
    return p if p.is_file() else None


def user_config_path(project_dir: Path | None, env: Mapping[str, str] | None = None) -> Path | None:
    """The single highest-priority user-level file (not aicdo.toml), for display.

    AICDO_CONFIG, else <project>/.aicdo/config.toml, else ~/.config/aicdo/config.toml.
    Each candidate except AICDO_CONFIG is only returned if it exists. Nothing is ever created.
    `load_config` reads all the layers, not just this one.
    """
    env = os.environ if env is None else env
    explicit = env.get("AICDO_CONFIG")
    if explicit:
        return Path(explicit)
    if project_dir is not None:
        p = project_dir / ".aicdo" / "config.toml"
        if p.is_file():
            return p
    return _global_config_path(env)


def config_layers(project_dir: Path | None, env: Mapping[str, str] | None = None) -> list[Path]:
    """Config files to read, lowest priority first. A set AICDO_CONFIG is always included."""
    env = os.environ if env is None else env
    layers: list[Path] = []
    g = _global_config_path(env)
    if g is not None:
        layers.append(g)
    if project_dir is not None:
        for p in (project_dir / "aicdo.toml", project_dir / ".aicdo" / "config.toml"):
            if p.is_file():
                layers.append(p)
    explicit = env.get("AICDO_CONFIG")
    if explicit:
        layers.append(Path(explicit))
    return layers


def config_candidates(project_dir: Path | None, env: Mapping[str, str] | None = None) -> list[Path]:
    """Every file a config layer can come from, lowest priority first, whether or not it exists.

    Used to show where config may live and to notice a file being created. Nothing is created.
    """
    env = os.environ if env is None else env
    out = [_global_candidate(env)]
    if project_dir is not None:
        out += [project_dir / "aicdo.toml", project_dir / ".aicdo" / "config.toml"]
    explicit = env.get("AICDO_CONFIG")
    if explicit:
        out.append(Path(explicit))
    return out


def deep_merge(base: dict[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, Mapping) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _read(path: Path) -> dict[str, Any]:
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        raise ConfigError(f"config error: file not found: {path}") from None
    except OSError as exc:
        raise ConfigError(f"config error: cannot read {path}: {exc.strerror or exc}") from None
    try:
        return tomllib.loads(raw.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise ConfigError(f"config error in {path}: not valid UTF-8 ({exc.reason})") from None
    except tomllib.TOMLDecodeError as exc:
        msg = str(exc)
        m = re.match(r"^(.*) \(at (?:line (\d+), column (\d+)|end of document)\)$", msg, re.S)
        if m and m.group(2):
            raise ConfigError(
                f"config error in {path} line {m.group(2)}, column {m.group(3)}: {m.group(1)}"
            ) from None
        raise ConfigError(f"config error in {path}: {m.group(1) if m else msg}") from None


def _validation_message(exc: ValidationError, sources: list[str]) -> str:
    parts = []
    for e in exc.errors():
        key = ".".join(str(x) for x in e["loc"]) or "<root>"
        parts.append(f"{key}: {e['msg']}")
    where = " + ".join(sources) if sources else "defaults"
    return f"config error in {where}: invalid value for {'; '.join(parts)}"


def load_config(project_dir: Path | None, env: Mapping[str, str] | None = None) -> Config:
    """Deep-merge every config layer (see `config_layers`); later layers win.

    Raises `ConfigError` (one readable line) on a missing explicit file, bad TOML or bad values.
    """
    data: dict[str, Any] = {}
    sources: list[str] = []
    origins: dict[str, str] = {}
    for path in config_layers(project_dir, env):
        layer = _read(path)  # a missing explicit AICDO_CONFIG raises
        data = deep_merge(data, layer)
        sources.append(str(path))
        tables = layer.get("backends")
        for bname, table in (tables.items() if isinstance(tables, dict) else ()):
            for key in table if isinstance(table, dict) else ():
                origins[f"backends.{bname}.{key}"] = str(path)
    data["sources"] = sources
    data["origins"] = origins
    try:
        return Config.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(_validation_message(exc, sources)) from None
