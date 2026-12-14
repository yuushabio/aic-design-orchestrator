"""User generator templates: where they live and the rules every template-driven backend shares.

Generator templates are the starting points a backend lists (`generator.list_templates`; BAG specs
today). Those shipped with aicdo or with the tool are read-only ("bundled"). A user template is
a copy the user owns, kept in a *user templates directory* outside the package:

- default `<project>/.aicdo/templates/<backend>/` (project-local, next to the machine-local
  config; one directory per backend so two backends never see each other's files);
- `[templates] dir = "<path>"`: the root of those per-backend directories (relative paths are
  taken from the project, `~` is expanded), e.g. a shared directory outside the project;
- `[backends.<name>] user_template_dir = "<path>"`: the directory of one backend exactly.

The engine puts the resolved directory in the backend's settings as `user_template_dir`; a backend
without that setting has no user templates. A backend lists the bundled templates and those in
this directory (and in any extra scan directories it is configured with) with `source`
and `readonly` set, writes the copies in it (`Backend.save_template`) and removes them again
(`Backend.delete_template`); this module holds what is not backend-specific: the name rules, the
path-safety check and the errors the API maps to status codes.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from aicdo.templates.catalogue import TemplateError

#: Default sub-directory of a project for user templates (one directory per backend inside it).
DEFAULT_SUBDIR = Path(".aicdo") / "templates"
#: Letters, digits, `_` and `-`; starts with a letter; at most 64 characters. No dots (a dot would
#: make the name read as a file name or a class path) and no separators (no path traversal).
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")


class TemplateExists(TemplateError):
    """A template of that name is already there (bundled or user): never silently shadowed."""


class TemplateReadOnly(TemplateError):
    """The template is bundled (or not in a user templates directory): it cannot be changed."""


class TemplatesUnsupported(TemplateError):
    """The backend keeps no user templates (no user templates directory)."""


def validate_name(name: str) -> str:
    """`name` when it is a valid user template name, else a `TemplateError` saying the rule."""
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise TemplateError(
            f"invalid template name {name!r}: start with a letter, then letters, digits, '_' or "
            "'-' (at most 64 characters; no dots or slashes)"
        )
    return name


def _under(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def contained(path: Path, roots: Sequence[Path]) -> Path:
    """`path` resolved (symlinks too) when inside one of `roots`, else `TemplateReadOnly`."""
    real = path.resolve()
    for root in roots:
        if _under(real, root.resolve()):
            return real
    raise TemplateReadOnly(f"{path} is not inside a user templates directory: read-only")


def user_template_dir(
    project_root: Path,
    backend: str,
    settings: Mapping[str, Any],
    templates_cfg: Mapping[str, Any],
) -> Path:
    """The directory user templates of `backend` are saved to (see the module docstring)."""

    def absolute(value: Any) -> Path:
        p = Path(str(value)).expanduser()
        return (p if p.is_absolute() else project_root / p).resolve()

    own = settings.get("user_template_dir")
    if own:
        return absolute(own)
    root = templates_cfg.get("dir")
    if root:
        return absolute(root) / backend
    return (project_root / DEFAULT_SUBDIR / backend).resolve()
