"""Project discovery, layout and the live (reloadable) config."""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aicdo.core.config import Config, ConfigError, config_candidates, config_layers, load_config

PROJECT_FILE = "aicdo.toml"

#: Config files are re-checked at most this often (seconds) when requests come in.
CHECK_TTL = 1.0

_Stamp = tuple[int, int] | None


def find_project(start_dir: str | Path) -> Path | None:
    """Walk up from `start_dir` to the first directory containing aicdo.toml."""
    cur = Path(start_dir).resolve()
    for d in (cur, *cur.parents):
        if (d / PROJECT_FILE).is_file():
            return d
    return None


def _stamp(path: Path) -> _Stamp:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


@dataclass(frozen=True)
class LayerInfo:
    """One place a config layer can come from."""

    path: Path
    exists: bool
    mtime: float | None
    #: True when the file is read (it exists, or it is the explicit AICDO_CONFIG).
    active: bool


@dataclass
class Project:
    root: Path
    config: Config
    #: Environment used to find the config layers (None: the process environment).
    env: Mapping[str, str] | None = None
    #: Epoch seconds of the last successful read of the files, and how often the config changed.
    loaded_at: float = field(default_factory=time.time)
    version: int = 1
    #: The `ConfigError` text of the last failed reload (the old config stays active), and when.
    error: str | None = None
    error_at: float | None = None
    check_ttl: float = CHECK_TTL
    _stamps: list[tuple[Path, _Stamp]] = field(default_factory=list, repr=False)
    _checked: float = field(default=0.0, repr=False)
    _startup_server: dict[str, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self._stamps = self._current_stamps()
        self._startup_server = dict(self.config.server)

    @classmethod
    def load(cls, root: str | Path, env: Mapping[str, str] | None = None) -> Project:
        root = Path(root).resolve()
        return cls(root=root, config=load_config(root, env), env=env)

    @classmethod
    def discover(cls, start_dir: str | Path) -> Project:
        """Nearest project above start_dir, or start_dir itself as an implicit project."""
        root = find_project(start_dir) or Path(start_dir).resolve()
        return cls.load(root)

    # -- live config ------------------------------------------------------------------
    def _current_stamps(self) -> list[tuple[Path, _Stamp]]:
        return [(p, _stamp(p)) for p in config_candidates(self.root, self.env)]

    def layers(self) -> list[LayerInfo]:
        """The config files, lowest priority first (a missing one is listed, not read)."""
        reading = {p.resolve() for p in config_layers(self.root, self.env)}
        out: list[LayerInfo] = []
        for path, stamp in self._current_stamps():
            out.append(
                LayerInfo(
                    path=path,
                    exists=stamp is not None,
                    mtime=stamp[0] / 1e9 if stamp else None,
                    active=path.resolve() in reading,
                )
            )
        return out

    def restart_required(self) -> list[str]:
        """`[server]` keys whose value changed since start: they only take effect on restart."""
        now = self.config.server
        keys = sorted(set(now) | set(self._startup_server))
        return [f"[server] {k}" for k in keys if now.get(k) != self._startup_server.get(k)]

    def reload(self) -> bool:
        """Read every layer again. True if the config changed.

        A broken file keeps the last good config active and records the error (`error`, with file,
        line and column); a good load clears it.
        """
        stamps = (
            self._current_stamps()
        )  # before reading, so an edit during the read is seen next time
        self._checked = time.monotonic()
        self._stamps = stamps
        try:
            cfg = load_config(self.root, self.env)
        except ConfigError as exc:
            self.error = str(exc)
            self.error_at = time.time()
            return False
        self.error = None
        self.error_at = None
        self.loaded_at = time.time()
        if cfg.model_dump() == self.config.model_dump():
            return False
        self.config = cfg
        self.version += 1
        return True

    def check(self, now: float | None = None) -> bool:
        """Reload when a config layer changed (mtime/size, created or removed); cheap, rate-limited.

        True if the config was replaced.
        """
        t = time.monotonic() if now is None else now
        if self._checked and t - self._checked < self.check_ttl:
            return False
        self._checked = t
        if self._current_stamps() == self._stamps:
            return False
        return self.reload()

    @property
    def state_dir(self) -> Path:
        return self.root / ".aicdo"

    @property
    def jobs_db(self) -> Path:
        return self.state_dir / "jobs.db"

    @property
    def runs_dir(self) -> Path:
        return self.state_dir / "runs"
