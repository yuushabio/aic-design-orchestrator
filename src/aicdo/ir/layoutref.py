"""Typed reference to "the current layout" of a design, passed between stages and backends."""

from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

from aicdo.ir.backendname import BackendName


class LayoutRef(BaseModel):
    """Where a layout lives.

    - ``gds``: a GDS file (``path``, optional ``cell``); any backend can use it.
    - ``session``: an open canvas of ``backend`` (``canvas``); only that backend uses it
      directly, others get an exported GDS first.
    - ``align_run``: an ALIGN run directory (``run_dir``) after placement; only ALIGN can
      continue it (routing).
    - ``native``: a run of the native layout engine (``run_dir`` with ``problem.json`` and the
      device library, ``cell``); only the owning backend continues it.
    - ``magical_run``: a MAGICAL run directory (``run_dir``); only MAGICAL continues it.

    ``preview_path`` optionally points to a GDS that shows the run's current state; other
    backends (and the viewer) use it where a GDS is needed.
    """

    kind: Literal["gds", "session", "align_run", "native", "magical_run"]
    path: str | None = Field(None, description="GDS file path (kind=gds)")
    cell: str | None = None
    backend: BackendName | None = Field(None, description="Backend that owns the session or run")
    canvas: str | None = Field(None, description="Canvas name (kind=session)")
    run_dir: str | None = Field(
        None, description="Run directory (kind=align_run, native, magical_run)"
    )
    preview_path: str | None = Field(
        None, description="GDS showing the current state of a run-directory layout"
    )
    preview_cell: str | None = Field(
        None, description="Cell to show in preview_path when it differs from ``cell``"
    )

    device_lib: str | None = Field(
        None,
        description="Path of the design's device_lib.json (the backend-neutral cell, see "
        "aicdo.ir.devicelib); other backends place it instead of rebuilding the cell",
    )

    @model_validator(mode="after")
    def _check(self) -> Self:
        fields = {
            "gds": "path",
            "session": "canvas",
            "align_run": "run_dir",
            "native": "run_dir",
            "magical_run": "run_dir",
        }
        field = fields[self.kind]
        if not getattr(self, field):
            raise ValueError(f"layout ref of kind {self.kind!r} needs {field!r}")
        if self.kind == "session" and not self.backend:
            raise ValueError("a session layout ref needs 'backend'")
        return self

    def gds_path(self) -> str | None:
        """A GDS other backends can read: the file itself, or a run's preview, else None."""
        if self.kind == "gds":
            return self.path
        return self.preview_path
