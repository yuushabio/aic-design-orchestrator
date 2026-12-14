"""Wire models shared by the API, the Python client and the CLI."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from aicdo.core.cleanup import CleanupReport, JobFilter
from aicdo.core.design import Design
from aicdo.core.jobs import Job, JobState
from aicdo.ir.backendname import BackendName
from aicdo.ir.netlist import DeviceRow, Diagnostic
from aicdo.ops.base import OpSpec
from aicdo.plugins.registry import PluginInfo
from aicdo.sim.testbench import ExtraPort, TestbenchKind
from aicdo.templates import TemplatePort


class PdkInfo(BaseModel):
    name: str
    description: str = ""
    root: str | None = None
    installed: bool = Field(False, description="The PDK files were found under `root`")
    default: bool = Field(False, description="The project's default PDK")
    drc_variants: list[str] = Field(default_factory=list, description="KLayout DRC deck variants")


class Health(BaseModel):
    status: str = "ok"
    version: str
    project: str
    pdk: str | None = None


class ConfigLayerInfo(BaseModel):
    path: str
    exists: bool
    active: bool = Field(
        description="The file is read (it exists, or it is the explicit AICDO_CONFIG)"
    )
    mtime: float | None = Field(None, description="Last modification, epoch seconds")


class ConfigStatus(BaseModel):
    """The live project config: its files, when it was read, and whether the last reload failed."""

    layers: list[ConfigLayerInfo]
    version: int = Field(description="Counts the times the config changed since the server started")
    loaded_at: float = Field(description="Epoch seconds of the last successful read of the files")
    error: str | None = Field(
        None,
        description="Why the last reload failed (file, line, column); the old config stays active",
    )
    error_at: float | None = None
    reloaded: bool = Field(False, description="This request reloaded the config")
    restart_required: list[str] = Field(
        default_factory=list, description="Changed settings that only apply after a restart"
    )


class OpInfo(BaseModel):
    name: str
    domain: str
    summary: str
    request: dict[str, Any] = Field(description="JSON schema of the request")
    result: dict[str, Any] = Field(description="JSON schema of the result")

    @classmethod
    def from_spec(cls, spec: OpSpec) -> OpInfo:
        return cls.model_validate(spec.json_schema())


class CancelResponse(BaseModel):
    cancelled: bool
    job: Job


class ArtifactFile(BaseModel):
    name: str
    size: int


class DesignCreate(BaseModel):
    name: str
    pdk: str | None = None
    top: str | None = None
    netlist: str | None = Field(None, description="Initial SPICE text")
    netlist_name: str | None = Field(
        None, description="Original file name of the netlist when it came from a file"
    )
    template: str | None = Field(
        None,
        description="Start from this netlist template (GET /netlist-templates), rendered for the "
        "design's PDK; not together with `netlist`",
    )
    netlist_file: str | None = Field(
        None,
        description="With `template`: the file name of the design's netlist in files/ "
        "(default <template id>.sp). 409 when another file of the design has that name",
    )


class DesignPatch(BaseModel):
    """Fields of a design the user can change after creation (omitted: unchanged; empty `top`:
    cleared, detected again from the netlist)."""

    top: str | None = None
    pdk: str | None = None


class NetlistBody(BaseModel):
    text: str


class FromTemplateBody(BaseModel):
    template: str = Field(description="Netlist template id (GET /netlist-templates)")
    pdk: str | None = Field(None, description="Used when the design has no PDK yet")
    netlist_file: str | None = Field(
        None,
        description="File name of the design's netlist in files/ (default <template id>.sp); "
        "409 when another file of the design has that name",
    )


class SaveTemplateBody(BaseModel):
    """Save a user generator template (POST: a copy; PUT: overwrite)."""

    template: str = Field(
        description="The listed template (its `name`): the one copied (POST) or overwritten (PUT)"
    )
    name: str | None = Field(
        None,
        description="POST: the new template's name (letters, digits, `_`, `-`; starts with a "
        "letter); a name already used by any template is 409",
    )
    params: dict[str, Any] | None = Field(
        None,
        description="Parameters merged into the template's own as its new defaults; omitted: "
        "an unchanged copy",
    )
    pdk: str | None = Field(None, description="The design's PDK (selects the tech plugin)")


class SplitSubcktBody(BaseModel):
    subckt: str = Field(description="Subcircuit of the design's netlist to split off")
    name: str | None = Field(None, description="Name of the new design (default <design>_<subckt>)")


class SplitSubcktResult(BaseModel):
    design: Design = Field(description="The design, now with the abstract block")
    sub: Design = Field(description="The new design holding the subcircuit")


class NetlistTemplateInfo(BaseModel):
    """A catalogue entry (`aicdo.templates.NetlistTemplate`) for one PDK."""

    id: str
    name: str
    description: str = ""
    category: str
    top: str
    ports: list[TemplatePort]
    pdks: list[str]
    testbench: str = ""
    testbench_roles: dict[str, str] = Field(default_factory=dict)
    testbench_bias: dict[str, str] = Field(default_factory=dict)
    testbench_params: dict[str, str] = Field(default_factory=dict)
    testbench_note: str = ""
    uses: list[str] = Field(default_factory=list)
    supported: bool | None = Field(
        None, description="Whether the template supports the requested PDK (None: no PDK asked)"
    )


class NetlistTemplateDetail(NetlistTemplateInfo):
    pdk: str | None = Field(None, description="The PDK `text` is rendered for")
    text: str | None = Field(None, description="Netlist for `pdk` (None: PDK not supported)")
    subckts: list[str] = Field(default_factory=list, description="Subcircuits of `text`, top last")
    vdd: float | None = Field(None, description="Nominal supply of the PDK's core devices")
    message: str | None = Field(None, description="Why there is no `text` (an unsupported PDK)")


class TestbenchBody(BaseModel):
    __test__ = False

    kind: str
    roles: dict[str, str] = Field(default_factory=dict, description="port -> role")
    params: dict[str, Any] = Field(default_factory=dict)
    bias: dict[str, Any] = Field(default_factory=dict, description="port -> bias value")
    extra: list[ExtraPort] = Field(
        default_factory=list, description="Sources and loads on ports or internal nets"
    )
    nets: list[str] | None = Field(
        None, description="Internal nets of the netlist the extra ports may use (see sim/ports)"
    )


class SimTestbenches(BaseModel):
    kinds: list[TestbenchKind]
    roles: list[str]


class SimCheck(BaseModel):
    ok: bool
    label: str = Field(description="What was checked, e.g. 'Simulator'")
    detail: str = Field("", description="What was found, or why it is missing")


class SimReadiness(BaseModel):
    """Whether a simulation of the design can run: simulator, device models of the PDK, and
    (for a layout source) a backend that extracts it."""

    simulator: SimCheck
    models: SimCheck
    extraction: SimCheck
    pdk: str | None = None
    corners: list[str] = Field(default_factory=list, description="Corners of the PDK's models")
    default_corner: str | None = None


class RolesBody(BaseModel):
    ports: list[str]


class SimPorts(BaseModel):
    subckts: list[str]
    top: str | None = None
    ports: list[str] = Field(default_factory=list)
    nets: list[str] = Field(
        default_factory=list, description="Internal nets of the top subcircuit (not ports)"
    )


class NetlistState(BaseModel):
    """The design's netlist text with parse diagnostics and the device table."""

    text: str = ""
    name: str | None = Field(
        None, description="File name to show: the uploaded file's own name, else the stored one"
    )
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    devices: list[DeviceRow] = Field(default_factory=list)
    detected_pdk: str | None = Field(
        None, description="PDK the device models identify (sg13_* -> ihp-sg13g2), if any"
    )
    subckts: list[str] = Field(
        default_factory=list, description="Cells that can be the design's top cell"
    )


class DevicePatch(BaseModel):
    """Changes to one device line. ``params`` values of null remove the parameter."""

    name: str | None = None
    model: str | None = None
    terminals: list[str] | None = None
    params: dict[str, float | str | None] | None = None

    def changes(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class UploadResult(BaseModel):
    name: str = Field(description="File name under the design's files/")
    role: str
    size: int
    design: Design
    netlist: NetlistState | None = None


class UploadedFile(BaseModel):
    name: str = Field(description="Stored file name (sanitised)")
    path: str = Field(description="Absolute path, to put in a path field")
    size: int


class UploadBatch(BaseModel):
    """Several files uploaded together (a schematic with its symbols) into uploads/<batch>/."""

    batch: str
    dir: str = Field(description="Absolute directory holding the batch")
    files: list[UploadedFile]


class StageRunBody(BaseModel):
    action: str | None = None
    backend: BackendName | None = None
    params: dict[str, Any] = Field(default_factory=dict)


class FlowBody(BaseModel):
    stages: list[str] | None = Field(
        None, description='"stage" or "stage:action"; default cell, placing, routing'
    )
    backends: dict[str, BackendName] = Field(default_factory=dict)
    params: dict[str, dict[str, Any]] = Field(default_factory=dict)


class DeleteResponse(BaseModel):
    deleted: str
    freed: int | None = Field(None, description="Run directory bytes freed (job deletes)")
    jobs: CleanupReport | None = Field(
        None, description="The design's jobs deleted with it (`DELETE /designs/{name}?jobs=true`)"
    )


class JobActivity(BaseModel):
    """One job as a slim row for change detection (`GET /jobs/activity`)."""

    id: str
    op: str
    backend: str
    state: JobState
    design: str | None = None
    stage: str | None = None
    action: str | None = None
    created_at: str
    finished_at: str | None = None


class ClearJobsBody(JobFilter):
    """`POST /jobs/clear`: the filter plus `dry_run` (report only, delete nothing)."""

    dry_run: bool = False


__all__ = ["PluginInfo"]


class AbstractScanBody(BaseModel):
    gds_path: str = Field(description="GDS file whose top cells to list")
    netlist_path: str | None = Field(None, description="Netlist whose .subckt blocks to match")
    backend: BackendName | None = Field(None, description="Backend that scans (default: aicl)")


class AbstractScanCell(BaseModel):
    cell: str
    has_subckt: bool | None = Field(
        None, description="Netlist has a .subckt of that name (None: no netlist)"
    )
    ports: list[str] = Field(default_factory=list, description="Ports of the matching .subckt")


class AbstractScan(BaseModel):
    cells: list[AbstractScanCell]
    subckts: list[str] = Field(default_factory=list, description="All .subckt names of the netlist")
    messages: list[str] = Field(default_factory=list)
    job: str | None = None
