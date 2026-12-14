"""File browsing for the web's path fields (`GET /api/v1/files/roots`, `GET /api/v1/files`).

A request may look only inside a few roots: the project, the design's directory, the directories
backends offer (`Backend.file_roots`: a BAG workspace with its template specs), the PDK roots and
the directories of `[files] roots` in the config. Nothing escapes a root: not `..`, not an absolute
path, not a symlink that points outside. Secrets (`.aicdo/config.toml`, token and key files) are
never listed.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field


class UnsafeFsPath(Exception):
    """A path that is not inside its root (traversal, absolute path or symlink escape)."""


class FileRoot(BaseModel):
    id: str = Field(description="Root id to pass as `root` to GET /files")
    label: str
    path: str = Field(description="Absolute directory")
    kind: Literal["project", "design", "backend", "pdk", "config", "system"]


class FsEntry(BaseModel):
    name: str
    type: Literal["dir", "file"]
    size: int | None = None
    mtime: float | None = Field(None, description="Modification time, seconds since the epoch")


class FsListing(BaseModel):
    root: str
    path: str = Field(description="Directory relative to the root ('' = the root)")
    abs: str = Field(description="The directory's absolute path")
    parent: str | None = Field(None, description="Relative path of the parent (None at the root)")
    entries: list[FsEntry] = Field(default_factory=list, description="Directories first, by name")


#: Files whose names mean secrets; never listed (nor the config file of .aicdo/, see `is_hidden`).
_SECRET_RE = re.compile(
    r"(^|[._-])(token|tokens|secret|secrets|credential|credentials|password|passwd)([._-]|$)"
    r"|^\.env($|\.)|^\.netrc$|^\.npmrc$|^\.pypirc$|^\.git-credentials$|^id_(rsa|dsa|ecdsa|ed25519)"
    r"|\.(pem|key|p12|pfx|jks|keystore)$",
    re.IGNORECASE,
)


def is_hidden(path: Path) -> bool:
    """Secrets the browser never shows: `.aicdo/config.toml` and token / key / credential files."""
    name = path.name
    if name == "config.toml" and path.parent.name == ".aicdo":
        return True
    return bool(_SECRET_RE.search(name))


def file_roots(
    project_root: Path,
    pdk_roots: dict[str, str],
    config_roots: list[str],
    design: str | None = None,
    design_dir: Path | None = None,
    backend_roots: Sequence[tuple[str, str, Path]] = (),
    any_dir: bool = True,
) -> list[FileRoot]:
    """The browsable roots: project, design directory, each backend directory (`backend_roots`
    = (backend, label, path)), each PDK root, each `[files] roots` entry, and with `any_dir`
    (`[files] any_dir`, default true) the home directory and the file-system root, so a file can
    be picked from anywhere. Secrets stay hidden everywhere (`is_hidden`).

    Roots that are not directories are left out (a PDK that is not installed, a typo in the config).
    """
    out: list[FileRoot] = []
    seen: set[Path] = set()

    def add(
        id_: str,
        label: str,
        path: Path,
        kind: Literal["project", "design", "backend", "pdk", "config", "system"],
    ) -> None:
        p = Path(os.path.expanduser(str(path)))
        try:
            p = p.resolve()
        except OSError:
            return
        if not p.is_dir() or p in seen:
            return
        seen.add(p)
        out.append(FileRoot(id=id_, label=label, path=str(p), kind=kind))

    add("project", "Project", project_root, "project")
    if design and design_dir is not None:
        add("design", f"Design {design}", design_dir, "design")
    for i, (backend, label, path) in enumerate(backend_roots):
        add(f"backend:{backend}:{i}", label, path, "backend")
    for name, root in pdk_roots.items():
        add(f"pdk:{name}", f"PDK {name}", Path(root), "pdk")
    for i, root in enumerate(config_roots):
        add(f"config:{i}", Path(os.path.expanduser(root)).name or root, Path(root), "config")
    if any_dir:
        add("home", "Home", Path.home(), "system")
        add("system:/", "Computer (/)", Path(Path.home().anchor or "/"), "system")
    return out


def resolve_in_root(root: Path, rel: str) -> Path:
    """`rel` inside `root`, or raise `UnsafeFsPath`.

    Rejects absolute paths, `..` components and anything whose real location (symlinks followed)
    is not under the root's real location.
    """
    base = root.resolve()
    if rel in ("", "."):
        return base
    if rel.startswith(("/", "\\")) or os.path.isabs(rel):
        raise UnsafeFsPath(f"absolute path {rel!r} is not allowed")
    parts = Path(rel).parts
    if any(p in ("..", "") for p in parts) or any("\\" in p for p in parts):
        raise UnsafeFsPath(f"path {rel!r} leaves the root")
    target = (base / rel).resolve()
    if not target.is_relative_to(base):
        raise UnsafeFsPath(f"path {rel!r} leaves the root (symlink)")
    return target


def list_dir(root_id: str, root: Path, rel: str) -> FsListing:
    """Entries of `rel` under `root`, directories first, secrets left out; unsafe paths raise."""
    base = root.resolve()
    target = resolve_in_root(root, rel)
    if not target.is_dir():
        raise FileNotFoundError(f"not a directory: {rel or '.'}")
    rel_norm = target.relative_to(base).as_posix() if target != base else ""
    entries: list[FsEntry] = []
    with os.scandir(target) as it:
        for e in it:
            p = Path(e.path)
            if is_hidden(p):
                continue
            try:
                real = p.resolve()
                if not real.is_relative_to(base):
                    continue  # a symlink pointing outside the root is not shown
                st = e.stat(follow_symlinks=True)
                is_dir = e.is_dir(follow_symlinks=True)
            except OSError:
                continue
            entries.append(
                FsEntry(
                    name=e.name,
                    type="dir" if is_dir else "file",
                    size=None if is_dir else st.st_size,
                    mtime=st.st_mtime,
                )
            )
    entries.sort(key=lambda x: (x.type != "dir", x.name.lower()))
    parent = None if not rel_norm else (Path(rel_norm).parent.as_posix() if "/" in rel_norm else "")
    return FsListing(root=root_id, path=rel_norm, abs=str(target), parent=parent, entries=entries)


#: Upload file names: the basename, restricted to a safe character set (as `DesignStore` does).
_UPLOAD_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,127}$")


def safe_upload_name(filename: str | None, fallback: str = "upload") -> str:
    """The basename of an uploaded file, made safe; a name that cannot be made safe raises."""
    base = Path(filename or "").name.strip()
    if not base or base in (".", ".."):
        base = fallback
    base = base.replace(" ", "_")
    if not _UPLOAD_NAME_RE.match(base) or base.startswith("."):
        raise UnsafeFsPath(f"invalid file name {filename!r}")
    return base
