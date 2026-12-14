"""How aicdo makes BAG find its own generator package and extra template directories.

BAG3 resolves generator classes (`lay_class`, `sch_class`, `cls_name`) with `importlib`, so a
package only has to be importable: it needs no entry in the workspace's `bag_libs.def` (checked:
`bag_libs.def` only feeds the OpenAccess/Skill schematic export, which raw mode never uses).
The launcher `run_bag.sh` appends the caller's `PYTHONPATH` to its own, so aicdo extends the
environment of each BAG run instead of editing the install or its workspaces.

Settings under `[backends.bag]`:

- `template_dirs`: list of directories scanned for specs files (`**/*.yaml` with a `lay_class` or
  `sch_class`); they are listed next to the workspace templates.
- `user_template_dir`: where the templates the user saves go (default
  `<project>/.aicdo/templates/bag/`, see `aicdo.templates.user`); the engine fills it in and it
  is scanned like a `template_dirs` entry. `template_dirs` entries are user templates too (they
  can be saved over and deleted), the bundled ones never.
- `bundled_templates`: `false` to hide the specs bundled with aicdo (default `true`).
- `python_path`: list of directories added to BAG's `PYTHONPATH`, for the generator packages of
  your own specs (`template_dirs` finds specs; `python_path` makes their classes importable).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

#: Parent directory of aicdo's generator packages (what goes on PYTHONPATH).
GENERATORS_DIR = Path(__file__).resolve().parent / "generators"
#: aicdo's own generator package and the specs it bundles.
BUNDLED_PACKAGE = "aicdo_bag_analog"
BUNDLED_SPECS = GENERATORS_DIR / BUNDLED_PACKAGE / "specs_gen"
#: Tech plugin key the bundled generators work on.
BUNDLED_TECH = "ihp"


def _paths(value: Any, base: Path | None) -> list[Path]:
    """A setting holding a path or a list of paths, expanded (`~`) and made absolute."""
    if not value:
        return []
    items = [value] if isinstance(value, (str, Path)) else list(value)
    out: list[Path] = []
    for item in items:
        p = Path(str(item)).expanduser()
        if not p.is_absolute() and base is not None:
            p = base / p
        out.append(p.resolve())
    return out


def user_template_dirs(settings: Mapping[str, Any], base: Path | None = None) -> list[Path]:
    """`[backends.bag] template_dirs`, absolute; relative entries are taken from `base`."""
    return _paths(settings.get("template_dirs"), base)


def user_dir(settings: Mapping[str, Any], base: Path | None = None) -> Path | None:
    """The directory saved user templates live in (`user_template_dir`), None when unset."""
    found = _paths(settings.get("user_template_dir"), base)
    return found[0] if found else None


def template_dirs(
    settings: Mapping[str, Any], tech: str, base: Path | None = None
) -> list[Path]:
    """Directories of specs files for a call on `tech`: aicdo's bundled specs (IHP only, unless
    `bundled_templates` is false), the user templates directory, then the `template_dirs` setting.
    Duplicates are dropped."""
    dirs: list[Path] = []
    if tech == BUNDLED_TECH and settings.get("bundled_templates", True) not in (False, "false"):
        dirs.append(BUNDLED_SPECS)
    own = user_dir(settings, base)
    for d in ([own] if own else []) + user_template_dirs(settings, base):
        if d not in dirs:
            dirs.append(d)
    return dirs


def python_paths(settings: Mapping[str, Any], base: Path | None = None) -> list[Path]:
    """Directories to put on BAG's PYTHONPATH: aicdo's generators, then `python_path`."""
    out = [GENERATORS_DIR]
    for p in _paths(settings.get("python_path"), base):
        if p not in out:
            out.append(p)
    return out


def run_env(
    settings: Mapping[str, Any],
    base: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Environment additions for a BAG run: `PYTHONPATH` extended with `python_paths`.

    `run_bag.sh` puts its own entries first and appends the inherited `PYTHONPATH`, so BAG, xbase
    and the tech plugin always win over these (an `aicdo_bag_analog` cannot shadow them).
    """
    env = os.environ if environ is None else environ
    parts = [str(p) for p in python_paths(settings, base)]
    if env.get("PYTHONPATH"):
        parts.append(env["PYTHONPATH"])
    return {"PYTHONPATH": os.pathsep.join(parts)}
