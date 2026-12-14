"""Backend plugin interface."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import BaseModel, Field

from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.domains import domains_of
from aicdo.pdks.names import canonical_pdk
from aicdo.templates.user import TemplatesUnsupported

if TYPE_CHECKING:
    from aicdo.ops.catalogue import TemplateInfo

#: Ops whose result depends on the process; the others (netlist.*, ...) run on any PDK.
PDK_OPS = frozenset(
    {
        "layout.create_from_netlist",
        "layout.place",
        "layout.route",
        "layout.check",
        "verify.drc",
        "verify.lvs",
        "verify.pex",
        "sim.run",
        "generator.generate",
    }
)

#: PDK -> ops it works for (None = every PDK-dependent op).
PdkTable = dict[str, frozenset[str] | None]


class UnsupportedOperation(Exception):
    """Raised when a backend does not implement an operation (never silently dropped)."""

    def __init__(self, backend: str, op: str, reason: str = "") -> None:
        self.backend = backend
        self.op = op
        msg = f"backend {backend!r} does not support {op!r}"
        super().__init__(f"{msg}: {reason}" if reason else msg)


class CapabilityInfo(BaseModel):
    features: dict[str, Any] = Field(default_factory=dict)
    note: str = ""


class ProbeResult(BaseModel):
    available: bool
    version: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(
        default="",
        description="Why the backend is unavailable (actionable text); empty when available",
    )


def unavailable(reason: str, version: str | None = None, **details: Any) -> ProbeResult:
    """An unavailable probe result with its reason (also copied to `details["error"]`)."""
    return ProbeResult(
        available=False, version=version, details={**details, "error": reason}, reason=reason
    )


class AlgorithmInfo(BaseModel):
    """One placer or router a backend offers, with its options as a JSON Schema object."""

    name: str
    label: str = ""
    description: str = ""
    options_schema: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}},
        description="JSON Schema (object) of the algorithm's options: type, default, enum, "
        "minimum, maximum, description per property",
    )
    group: str = Field("", description="Picker group (the plugin's origin: Reference, MAGICAL...)")
    provider: str = Field("", description="Plugins: backend id or provider name offering it")
    default: bool = False
    available: bool = True
    reason: str = ""


@dataclass
class BackendContext:
    """Per-call context handed to a backend."""

    project_root: Path
    run_dir: Path
    job_id: str = ""
    pdk: str | None = None
    pdk_root: str | None = None
    pdk_roots: dict[str, str] = field(default_factory=dict)
    settings: dict[str, Any] = field(default_factory=dict)
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    on_progress: Callable[[float, str], None] | None = None
    on_log: Callable[[str], None] | None = None

    def progress(self, fraction: float, message: str = "") -> None:
        if self.on_progress:
            self.on_progress(fraction, message)

    def log(self, line: str) -> None:
        if self.on_log:
            self.on_log(line)

    def to_wire(self) -> dict[str, Any]:
        return {
            "project_root": str(self.project_root),
            "run_dir": str(self.run_dir),
            "job_id": self.job_id,
            "pdk": self.pdk,
            "pdk_root": self.pdk_root,
            "pdk_roots": self.pdk_roots,
            "settings": self.settings,
        }

    @classmethod
    def from_wire(cls, data: dict[str, Any]) -> BackendContext:
        return cls(
            project_root=Path(data["project_root"]),
            run_dir=Path(data["run_dir"]),
            job_id=data.get("job_id", ""),
            pdk=data.get("pdk"),
            pdk_root=data.get("pdk_root"),
            pdk_roots=data.get("pdk_roots", {}),
            settings=data.get("settings", {}),
        )


class Backend(ABC):
    name: str
    #: human-readable name for UIs and listings; the id (`name`) stays what configs use
    title: str = ""
    #: old ids of this backend after a rename: they still resolve (requests, stored designs,
    #: `[defaults]`, `[backends.<old>]` config), each use with a warning to update
    aliases: ClassVar[tuple[str, ...]] = ()
    #: PDKs this backend works on (canonical names, see `aicdo.pdks.names`), each with the ops
    #: it works for (None = all PDK-dependent ops). None (the default) = any or unknown PDK.
    pdks: ClassVar[PdkTable | None] = None

    @property
    def display_name(self) -> str:
        return self.title or self.name

    @property
    def domains(self) -> frozenset[str]:
        """Domains derived from the ops the backend implements (see `aicdo.ops.domains`)."""
        return domains_of(self.capabilities())

    def pdk_table(self) -> PdkTable | None:
        """`pdks`; backends whose support depends on installed PDK descriptors override this."""
        return self.pdks

    def pdk_support(self, op: str, pdk: str | None) -> str | None:
        """None when the backend can run `op` on `pdk`, else why not ("does not support <pdk>")."""
        table = self.pdk_table()
        if table is None or not pdk or op not in PDK_OPS:
            return None
        name = canonical_pdk(pdk)
        if "mock" in name.lower() and any("mock" in k.lower() for k in table):
            return None
        for k, ops in table.items():
            if canonical_pdk(k).lower() == name.lower():
                if ops is None or op in ops:
                    return None
                return f"does not support {name} for {op}"
        return f"does not support {name}"

    def consumes_device_library(self, op: str = "layout.place") -> bool:
        """Whether `op` can run on a device library (`ir.devicelib`) made by any backend.

        A backend declares it with the capability feature ``consumes_device_library``."""
        cap = self.capabilities().get(op)
        return bool(cap and cap.features.get("consumes_device_library"))

    @abstractmethod
    def capabilities(self) -> dict[str, CapabilityInfo]:
        """Ops this backend implements, keyed by op name."""

    @abstractmethod
    async def probe(self, ctx: BackendContext) -> ProbeResult:
        """Check whether the underlying tool is usable."""

    @abstractmethod
    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        """Execute an op. Raise UnsupportedOperation for ops not in capabilities()."""

    async def algorithms(self, kind: str, ctx: BackendContext) -> list[AlgorithmInfo]:  # noqa: ARG002
        """Placers or routers (`kind` = placer | router) this backend offers; [] by default."""
        return []

    def file_roots(self, ctx: BackendContext) -> list[tuple[str, Path]]:  # noqa: ARG002
        """Directories of the backend's own files the web's file browser may list, as
        (label, path): a template workspace, a sample library. Only existing directories;
        [] by default. Called without starting the tool (worker backends are not asked)."""
        return []

    def save_template(
        self,
        ctx: BackendContext,
        source: str,
        name: str | None,
        params: dict[str, Any] | None,
    ) -> TemplateInfo:
        """Write a user template (`ctx.settings["user_template_dir"]`) and return its listing.

        `name` set: a copy of the listed template `source` (any source) under that new name,
        `params` (when not None) as the new defaults; an existing name of any source is an
        error (`TemplateExists`), never shadowed. `name` None: overwrite the user template
        `source` with `params` (a bundled one raises `TemplateReadOnly`). Raise `TemplateError`
        subclasses, `UnknownTemplate` for a `source` that is not listed. Backends that list no
        user templates keep this default.
        """
        raise TemplatesUnsupported(f"{self.name} keeps no user templates")

    def delete_template(self, ctx: BackendContext, template: str) -> None:
        """Delete the user template `template` (a listed name); a bundled one raises
        `TemplateReadOnly`, an unlisted one `UnknownTemplate`."""
        raise TemplatesUnsupported(f"{self.name} keeps no user templates")

    async def ensure_ready(self) -> None:
        """Hook for backends that need async setup before capabilities() is valid."""
        return None

    async def aclose(self) -> None:
        """Release resources."""
        return None

    def supports(self, op: str) -> bool:
        return op in self.capabilities()
