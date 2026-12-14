"""The operation catalogue."""

from __future__ import annotations

from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, Field, model_validator

from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.cellspec import CellSpec, Constraints
from aicdo.ir.geometry import Instance, Shape
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import Diagnostic, Netlist
from aicdo.ops.base import OpRequest, OpResult, OpSpec

#: One request option: a scalar or a list of scalars (e.g. ``router.layers``, ``symmetric_nets``).
OptionScalar = str | int | float | bool
OptionValue = OptionScalar | list[OptionScalar]

# ---------------------------------------------------------------- layout


#: `x-path` markers: the web shows a file picker (browse the allowed roots, upload) for them.
PATH_GDS: dict[str, Any] = {
    "x-path": {"kind": "file", "accept": [".gds", ".gds2", ".gdsii", ".oas"]}
}
PATH_NETLIST: dict[str, Any] = {
    "x-path": {"kind": "file", "accept": [".sp", ".spice", ".cir", ".cdl", ".net", ".txt"]}
}
PATH_SCHEMATIC: dict[str, Any] = {
    "x-path": {"kind": "file", "accept": [".sch", ".mag", ".gds", ".oas"]}
}
#: A generator template given as a file (BAG: a specs YAML); names and classes are accepted too.
PATH_TEMPLATE: dict[str, Any] = {"x-path": {"kind": "file", "accept": [".yaml", ".yml"]}}
#: `x-filled-by`: the stage runner fills the field (from the design, or the engine); a stage
#: form does not ask for it. `x-feature: <name>` (on a field): only backends whose capability
#: of the op declares that feature take the field; the form shows it for those only.
FILLED_BY_DESIGN: dict[str, Any] = {"x-filled-by": "design"}
TEMPLATE_HELP = (
    "A template of the backend: one of its listed templates (GET /backends/{name}/templates), "
    "a template file (BAG: a specs .yaml, by path), or a generator class path "
    "(BAG: a lay_class, or a sch_class for a netlist only)"
)


class ImportGdsRequest(OpRequest):
    gds_path: str = Field(description="GDS or OASIS file to import", json_schema_extra=PATH_GDS)
    top_cell: str | None = None
    layout_path: str | None = Field(None, description="Working layout to import into")
    netlist_path: str | None = Field(
        None,
        description="AICL: netlist with the subcircuits of the abstract cells",
        json_schema_extra=PATH_NETLIST,
    )
    abstracts: list[AbstractBlock] = Field(
        default_factory=list,
        description="AICL: GDS cells to import as abstract blocks (none: scan the GDS)",
    )


class ImportGdsResult(OpResult):
    cells: list[str] = Field(default_factory=list)
    top_cell: str | None = None
    dbu_um: float | None = None


class ExportLayoutRequest(OpRequest):
    layout_path: str
    cell: str | None = None
    out_path: str | None = None
    fallback_gds: str | None = Field(
        None, description="A GDS saved earlier, used when a session canvas is gone"
    )


class CreateCellRequest(OpRequest):
    layout_path: str
    cell: str
    dbu_per_um: int = 1000


class CreateCellResult(OpResult):
    cell: str | None = None


class AddShapesRequest(OpRequest):
    layout_path: str
    cell: str
    shapes: list[Shape]


class AddShapesResult(OpResult):
    added: int = 0


class PlaceInstanceRequest(OpRequest):
    layout_path: str
    cell: str
    instance: Instance


class ScreenshotRequest(OpRequest):
    layout_path: str
    cell: str | None = None
    width: int = 1024
    height: int = 768
    out_path: str | None = None


class LayoutRefResult(OpResult):
    """Result of an op that produces or updates the design's layout."""

    layout: LayoutRef | None = None
    metrics: dict[str, float | int | str] = Field(
        default_factory=dict, description="Quality metrics (placement/routing), flat scalars"
    )


class CreateFromNetlistRequest(OpRequest):
    netlist_path: str | None = None
    netlist_text: str | None = Field(None, description="SPICE text, instead of netlist_path")
    name: str = Field(description="Name of the new layout/cell (a canvas name for AICL)")
    top: str | None = Field(None, description="Top subcircuit when the netlist has several")
    constraints: Constraints | None = Field(
        None,
        description="Layout constraints (default for a stage run: the design's)",
        json_schema_extra=FILLED_BY_DESIGN,
    )
    out_dir: str | None = None
    abstracts: list[AbstractBlock] = Field(
        default_factory=list,
        description="Layouts made elsewhere used as abstract blocks",
        json_schema_extra={"x-feature": "abstracts"},
    )
    options: dict[str, OptionValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.netlist_path is None) == (self.netlist_text is None):
            raise ValueError("give exactly one of netlist_path and netlist_text")
        return self


class PlaceRequest(OpRequest):
    layout: LayoutRef
    name: str | None = Field(None, description="Design name (run directory of a device library)")
    netlist_path: str | None = Field(None, description="Netlist, for backends that need it")
    placer: str | None = Field(None, description="Backend-specific placer name")
    constraints: Constraints | None = Field(
        None,
        description="Layout constraints (default for a stage run: the design's)",
        json_schema_extra=FILLED_BY_DESIGN,
    )
    dump_problem: bool = Field(
        False,
        description="Write the problem JSON and stop",
        json_schema_extra={"x-feature": "dump_problem"},
    )
    load_solution: str | None = Field(
        None,
        description="Use this solution JSON",
        json_schema_extra={"x-feature": "load_solution"},
    )
    out_dir: str | None = None
    options: dict[str, OptionValue] = Field(default_factory=dict)


class RouteRequest(OpRequest):
    layout: LayoutRef
    netlist_path: str | None = None
    name: str | None = Field(None, description="Design name (placement handoff builds a layout)")
    top: str | None = Field(None, description="Top subcircuit (placement handoff)")
    router: str | None = Field(None, description="Backend-specific router name")
    nets: list[str] | None = Field(None, description="Only these nets (default: all)")
    placement_path: str | None = Field(
        None,
        description="Placement JSON (kind placement) from another backend to route instead of "
        "this backend's own placement (placement handoff; stage param placement_from)",
    )
    constraints: Constraints | None = Field(
        None,
        description="Layout constraints (default for a stage run: the design's)",
        json_schema_extra=FILLED_BY_DESIGN,
    )
    abstracts: list[AbstractBlock] = Field(
        default_factory=list,
        description="Layouts made elsewhere used as abstract blocks (placement handoff builds "
        "the native layout from the netlist with them)",
        json_schema_extra=FILLED_BY_DESIGN,
    )
    dump_problem: bool = Field(
        False,
        description="Write the problem JSON and stop",
        json_schema_extra={"x-feature": "dump_problem"},
    )
    load_solution: str | None = Field(
        None,
        description="Use this solution JSON",
        json_schema_extra={"x-feature": "load_solution"},
    )
    out_dir: str | None = None
    options: dict[str, OptionValue] = Field(default_factory=dict)
    fallback_placement: str | None = Field(
        None,
        description="The placement to rebuild a lost layout session from",
        json_schema_extra={"x-filled-by": "engine"},
    )


class LayoutCheckRequest(OpRequest):
    layout: LayoutRef | None = None
    layout_path: str | None = Field(None, description="GDS path, when there is no layout ref")
    cell: str | None = None
    pdk: str | None = None
    out_dir: str | None = None


class LayoutCheckResult(OpResult):
    """A tool's own internal layout checks (shorts, opens, rule errors), not signoff DRC."""

    violations: int | None = None
    categories: dict[str, int] = Field(default_factory=dict)


class ReleaseRequest(OpRequest):
    layout: LayoutRef = Field(description="Session layout whose backend resources are freed")


# ---------------------------------------------------------------- schematic / netlist


class SchematicCreateRequest(OpRequest):
    name: str
    netlist: Netlist | None = None
    netlist_path: str | None = None
    out_path: str | None = None


class SchematicExportRequest(OpRequest):
    schematic_path: str
    format: Literal["spice", "cdl", "png", "svg"] = "spice"
    out_path: str | None = None


class NetlistExportRequest(OpRequest):
    source_path: str = Field(
        description="Schematic or layout the netlist is extracted from",
        json_schema_extra=PATH_SCHEMATIC,
    )
    format: Literal["spice", "cdl"] = "spice"
    out_path: str | None = None
    lvs_mode: bool = False
    top: str | None = None


class NetlistImportRequest(OpRequest):
    path: str = Field(description="Netlist file to import", json_schema_extra=PATH_NETLIST)
    format: Literal["spice", "cdl"] = "spice"


class NetlistImportResult(OpResult):
    netlist: Netlist | None = None


class NetlistConvertRequest(OpRequest):
    path: str = Field(description="Netlist file to convert", json_schema_extra=PATH_NETLIST)
    to: Literal["cdl", "spice"] = "cdl"
    out_path: str | None = None


class NetlistToStandardRequest(OpRequest):
    path: str = Field(description="Netlist file to convert", json_schema_extra=PATH_NETLIST)
    to: Literal["spice"] = Field(
        "spice", description="Target dialect: standard SPICE (PDK primitives only, no wrappers)"
    )
    top: str | None = Field(None, description="Top subcircuit (default: the one nothing calls)")
    keep: list[str] = Field(
        default_factory=list, description="Subcircuits that stay as hierarchy (default: none)"
    )
    pdk: str | None = Field(
        None,
        description="PDK whose device cards the primitives are written in (default: found "
        "from the device models)",
    )
    dialect: str | None = Field(
        None,
        description="Source netlist dialect registered by a backend (default: recognised from "
        "the text; `none`: a plain netlist)",
    )
    name: str | None = Field(None, description="Output file stem")
    out_path: str | None = None


class NetlistToStandardResult(OpResult):
    top: str | None = None
    pdk: str | None = None
    dialect: str | None = None
    warnings: list[str] = Field(default_factory=list)
    original_path: str | None = Field(None, description="Copy of the netlist that was converted")


class NetlistAnalyzeRequest(OpRequest):
    netlist_path: str | None = None
    netlist_text: str | None = Field(None, description="SPICE text, instead of netlist_path")
    top: str | None = None
    name: str | None = None
    pdk: str | None = None
    finder: str | None = Field(
        None, description="Constraint-finder plugin name (default: backend's)"
    )
    out_dir: str | None = None
    options: dict[str, OptionValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.netlist_path is None) == (self.netlist_text is None):
            raise ValueError("give exactly one of netlist_path and netlist_text")
        return self


class NetlistAnalyzeResult(OpResult):
    constraints: Constraints | None = None


class NetlistFromTemplateRequest(OpRequest):
    template: str = Field(description=TEMPLATE_HELP, json_schema_extra=PATH_TEMPLATE)
    params: dict[str, Any] = Field(
        default_factory=dict,
        description="Template parameters, merged into the template's own (BAG: the `params` "
        "mapping of the specs)",
    )
    name: str | None = None
    netlist_file: str | None = Field(
        None,
        description="File name the design's netlist is stored under (default: the template's "
        "name plus .sp). Used by the stage runner, not by the backend",
    )
    pdk: str | None = None
    format: Literal["spice", "cdl"] = "spice"
    out_dir: str | None = None
    standard_spice: bool = Field(
        True,
        description="Backends that write a netlist dialect of their own (feature "
        "`netlist_dialect`: BAG's CDL with primitive wrappers) also write standard SPICE with "
        "the PDK's primitives only, which becomes the design netlist; the original is kept next "
        "to it. False: the backend's own netlist only. Ignored by the other backends",
        json_schema_extra={"x-feature": "netlist_dialect"},
    )
    options: dict[str, OptionValue] = Field(default_factory=dict)


class NetlistCheckRequest(OpRequest):
    path: str | None = None
    text: str | None = Field(None, description="Netlist text, instead of path")

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.path is None) == (self.text is None):
            raise ValueError("give exactly one of path and text")
        return self


class NetlistCheckResult(OpResult):
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    errors: int = 0
    warnings: int = 0
    devices: int = 0


# ---------------------------------------------------------------- simulation


class OpAnalysis(BaseModel):
    type: Literal["op"] = "op"


class DcAnalysis(BaseModel):
    type: Literal["dc"] = "dc"
    source: str = Field(description="Swept source name, e.g. vin")
    start: float | str
    stop: float | str
    step: float | str


class AcAnalysis(BaseModel):
    type: Literal["ac"] = "ac"
    sweep: Literal["dec", "oct", "lin"] = "dec"
    points: int = 10
    fstart: float | str
    fstop: float | str


class TranAnalysis(BaseModel):
    type: Literal["tran"] = "tran"
    tstep: float | str
    tstop: float | str
    tstart: float | str = 0
    uic: bool = False


Analysis = Annotated[
    OpAnalysis | DcAnalysis | AcAnalysis | TranAnalysis, Field(discriminator="type")
]


class SimSource(BaseModel):
    """A source added to the deck: `V<name> <node> <ref> ...`, or `I<name> ...` for `kind="i"`
    (current flows from `node` through the source to `ref`)."""

    name: str
    kind: Literal["v", "i"] = "v"
    node: str
    ref: str = "0"
    dc: float | str | None = None
    ac: float | str | None = Field(None, description="AC magnitude")
    wave: str | None = Field(None, description="Raw waveform, e.g. 'pulse(0 1.2 0 1n 1n 5n 10n)'")


class SimElement(BaseModel):
    """An element added to the deck: `C|R|L<name> <node> <ref> <value>` (loads, DC feedback), or
    a voltage-controlled voltage source `E<name> <node> <ref> <ctrl+> <ctrl-> <gain>` (kind `e`,
    `value` = "ctrl+ ctrl- gain": the difference of two nodes as one measurable node)."""

    kind: Literal["c", "r", "l", "e"]
    name: str
    node: str
    ref: str = "0"
    value: float | str


class SimMeasure(BaseModel):
    """A measurement: becomes `.meas <analysis> <name> <expr>` on backends that run measures
    natively. `variant` names a `SimVariant` whose run the measurement reads (default: the base
    run); a `PARAM='...'` expression may use the values of any other measure, whatever its
    variant, so a result can combine several runs (CMRR = gain - common-mode gain)."""

    name: str
    analysis: Literal["dc", "ac", "tran"] | None = None
    expr: str
    variant: str | None = None


class SourceOverride(BaseModel):
    """A change of an independent source of the request for one variant. Fields left out keep
    the base value of the source (`SimSource.dc` / `.ac`)."""

    source: str = Field(description="Name of a source of the request (as in `SimSource.name`)")
    dc: float | str | None = None
    ac: float | str | None = Field(None, description="AC magnitude")


class SimVariant(BaseModel):
    """A run of the same circuit with some sources changed, simulator-neutral: the base run's
    sources, elements, options and corner with `overrides` applied, then `analyses`. Overrides
    are relative to the base request, never to another variant. Its datasets are labelled with
    `name`, and `SimMeasure.variant` measures on them. Replaces simulator control programs
    (alter / run / let) for runs such as CMRR and PSRR."""

    name: str
    description: str = ""
    overrides: list[SourceOverride] = Field(default_factory=list)
    analyses: list[Analysis] = Field(default_factory=lambda: [OpAnalysis()])  # type: ignore[arg-type]


class SimRequest(OpRequest):
    netlist_path: str
    top: str | None = None
    analyses: list[Analysis] = Field(default_factory=lambda: [OpAnalysis()])  # type: ignore[arg-type]
    sources: list[SimSource] = Field(default_factory=list)
    elements: list[SimElement] = Field(default_factory=list)
    corner: str | None = Field(None, description="PDK corner name, e.g. tt, ss, ff")
    temperature: float | None = None
    measures: list[SimMeasure] = Field(default_factory=list)
    variants: list[SimVariant] = Field(
        default_factory=list,
        description="Extra runs with source overrides (CMRR, PSRR), after the base analyses; "
        "backends without the `variants` feature reject them",
    )
    save: list[str] = Field(default_factory=list, description="Vectors to record (default: all)")
    control: str | None = Field(None, description="Raw simulator control text appended verbatim")
    out_dir: str | None = None
    options: dict[str, OptionValue] = Field(default_factory=dict)
    expose: list[str] = Field(
        default_factory=list,
        description="Internal nets of `top` that sources or elements of the request attach to: "
        "the engine adds them as ports of `top` in a copy of the netlist before the run",
    )
    testbench: dict[str, Any] | None = Field(
        None,
        description="The testbench class the request was generated from (kind, label, group), "
        "its extra ports (`extra`) and the targets the results are checked against; "
        "informational, no backend reads it",
    )


class Trace(BaseModel):
    """A downsampled vector for plotting; `x` is the sweep variable of `analysis`."""

    name: str
    analysis: str = ""
    x_label: str = ""
    x: list[float] = Field(default_factory=list)
    y: list[float] = Field(default_factory=list)


class SimResult(OpResult):
    measures: dict[str, float | str] = Field(default_factory=dict)
    vectors: list[Trace] = Field(default_factory=list, description="Small preview traces")
    n_points: int = 0


# ---------------------------------------------------------------- generator


class GenerateRequest(OpRequest):
    spec: CellSpec
    template: str | None = Field(
        None,
        description=TEMPLATE_HELP + " (AICL: a sample name); netlist-driven generators (ALIGN, "
        "MAGICAL) use spec.netlist instead",
        json_schema_extra=PATH_TEMPLATE,
    )
    params: dict[str, Any] = Field(
        default_factory=dict, description="Nested generator parameters for `template`"
    )
    out_dir: str | None = None
    outputs: list[Literal["gds", "oasis", "lef", "spice", "def"]] = ["gds"]
    abstracts: list[AbstractBlock] = Field(
        default_factory=list,
        description="Layouts made elsewhere used as abstract cells",
        json_schema_extra={"x-feature": "abstracts"},
    )
    options: dict[str, OptionValue] = Field(default_factory=dict)


class ParamDoc(BaseModel):
    """Documentation of one template option (a key of `TemplateInfo.params`, by dotted path)."""

    description: str = ""
    default: Any = Field(None, description="The template's default, `<required>` when it has none")
    units: str = ""
    source: str = Field("", description="Where the option is defined (file names)")
    required: bool = False


class TemplateInfo(BaseModel):
    name: str
    description: str = ""
    pdks: list[str] = Field(default_factory=list)
    schematic_only: bool = Field(False, description="Generator has no layout class")
    package: str = Field("", description="Generator package the template belongs to (grouping)")
    label: str = Field("", description="Short display name (the name when empty)")
    params: dict[str, Any] | None = Field(
        None, description="The template's own parameters, to start an edit from"
    )
    path: str = Field("", description="Absolute path of the template file, when it is a file")
    default: bool = Field(
        False, description="The backend's preferred template: pickers offer it first"
    )
    aliases: list[str] = Field(
        default_factory=list,
        description="Former names that still resolve to this template (with a warning)",
    )
    param_docs: dict[str, ParamDoc] = Field(
        default_factory=dict,
        description="Per-option docs keyed by dotted path inside `params` "
        "(`draw_taps`, `params.seg_n`, `params.pinfo.row_specs[].width`)",
    )
    source: Literal["bundled", "user"] = Field(
        "bundled",
        description="`bundled`: shipped with aicdo or the tool, never changed; `user`: a copy "
        "the user saved (or dropped into a user templates directory)",
    )
    readonly: bool = Field(
        True, description="False only for user templates: they can be saved over and deleted"
    )


class ListTemplatesRequest(OpRequest):
    pdk: str | None = None


class ListTemplatesResult(OpResult):
    """The templates found, or (`templates` empty) why none: `messages` names what was looked
    for, where, and how to fix it (a missing tool, an uninstalled workspace, an empty one)."""

    templates: list[TemplateInfo] = Field(default_factory=list)
    template_driven: bool = Field(
        False,
        description="The backend works only from a template (BAG): a netlist or a cell cannot be "
        "made without one. False for backends whose templates are optional examples",
    )
    template_files: list[str] = Field(
        default_factory=list,
        description="Extensions a template file may have when a template can also be given as a "
        "file path (BAG: .yaml specs); empty when templates are names only",
    )
    user_template_dir: str = Field(
        "",
        description="Directory the user's templates are saved to; empty when the backend keeps "
        "no user templates (then no save, copy or delete is offered)",
    )


# ---------------------------------------------------------------- verify


class DrcRequest(OpRequest):
    layout_path: str
    cell: str | None = None
    pdk: str | None = None
    deck: str | None = None
    out_dir: str | None = None
    options: dict[str, str | int | float | bool] = Field(default_factory=dict)
    fallback_gds: str | None = Field(
        None, description="A GDS of the same layout, to check when the live session is gone"
    )


class DrcResult(OpResult):
    violations: int | None = None
    categories: dict[str, int] = Field(default_factory=dict, description="rule -> violations")
    engine: str | None = Field(
        None, description="Verification engine, when the backend has several"
    )
    deck: str | None = Field(None, description="The rule deck that was run")
    deck_variant: str | None = Field(
        None, description="Deck variant (`default`, `maximal`, ...) when the PDK has several"
    )
    runtime_s: float | None = None


class LvsRequest(OpRequest):
    layout_path: str
    netlist_path: str = Field(
        description="Netlist the layout is compared against", json_schema_extra=PATH_NETLIST
    )
    cell: str | None = None
    top: str | None = Field(
        None, description="Schematic top subcircuit when it differs from the layout top cell"
    )
    pdk: str | None = None
    deck: str | None = None
    out_dir: str | None = None
    options: dict[str, str | int | float | bool] = Field(default_factory=dict)
    fallback_gds: str | None = Field(
        None, description="A GDS of the same layout, to check when the live session is gone"
    )


class LvsResult(OpResult):
    match: bool | None = None
    mismatches: list[str] = Field(default_factory=list)
    engine: str | None = Field(
        None, description="Verification engine, when the backend has several"
    )
    runtime_s: float | None = None


class PexRequest(OpRequest):
    layout_path: str
    cell: str | None = None
    pdk: str | None = None
    mode: Literal["r", "c", "rc", "rcc"] = "rc"
    out_dir: str | None = None


# ---------------------------------------------------------------- catalogue


def _op(name: str, summary: str, req: type[OpRequest], res: type[OpResult] = OpResult) -> OpSpec:
    return OpSpec(
        name=name, domain=name.split(".")[0], summary=summary, request_model=req, result_model=res
    )


_SPECS: list[OpSpec] = [
    _op(
        "layout.import_gds",
        "Import a GDS file into a working layout",
        ImportGdsRequest,
        ImportGdsResult,
    ),
    _op("layout.export_gds", "Export a layout (cell) to GDSII", ExportLayoutRequest),
    _op("layout.export_oasis", "Export a layout (cell) to OASIS", ExportLayoutRequest),
    _op(
        "layout.create_cell",
        "Create an empty cell in a layout",
        CreateCellRequest,
        CreateCellResult,
    ),
    _op(
        "layout.add_shapes",
        "Add boxes/polygons/paths/labels to a cell",
        AddShapesRequest,
        AddShapesResult,
    ),
    _op("layout.place_instance", "Place a cell instance into a cell", PlaceInstanceRequest),
    _op("layout.screenshot", "Render a layout to a PNG", ScreenshotRequest),
    _op("schematic.create", "Create a schematic from a netlist", SchematicCreateRequest),
    _op("schematic.export", "Export a schematic to spice/cdl/image", SchematicExportRequest),
    _op("netlist.export", "Export a netlist from a schematic or layout", NetlistExportRequest),
    _op(
        "netlist.import",
        "Read a netlist file into the neutral IR",
        NetlistImportRequest,
        NetlistImportResult,
    ),
    _op(
        "netlist.convert",
        "Convert a netlist between SPICE and CDL",
        NetlistConvertRequest,
    ),
    _op(
        "netlist.to_standard",
        "Convert a netlist to standard SPICE: wrappers inlined, PDK primitives only",
        NetlistToStandardRequest,
        NetlistToStandardResult,
    ),
    _op(
        "netlist.check",
        "Check a SPICE netlist and report diagnostics",
        NetlistCheckRequest,
        NetlistCheckResult,
    ),
    _op(
        "netlist.analyze",
        "Find layout constraints (symmetry, matching) in a netlist",
        NetlistAnalyzeRequest,
        NetlistAnalyzeResult,
    ),
    _op(
        "netlist.from_template",
        "Produce a netlist from a parameterised generator template",
        NetlistFromTemplateRequest,
    ),
    _op(
        "layout.check",
        "Run a tool's internal layout checks (shorts, opens, rule errors)",
        LayoutCheckRequest,
        LayoutCheckResult,
    ),
    _op(
        "layout.create_from_netlist",
        "Create a new layout from a netlist (no placement yet)",
        CreateFromNetlistRequest,
        LayoutRefResult,
    ),
    _op("layout.place", "Place the devices of a layout", PlaceRequest, LayoutRefResult),
    _op("layout.route", "Route the nets of a placed layout", RouteRequest, LayoutRefResult),
    _op("layout.release", "Release a session layout (close its canvas)", ReleaseRequest),
    _op("sim.run", "Run a circuit simulation", SimRequest, SimResult),
    _op("generator.generate", "Generate a layout from a CellSpec", GenerateRequest),
    _op(
        "generator.list_templates",
        "List generator templates",
        ListTemplatesRequest,
        ListTemplatesResult,
    ),
    _op("verify.drc", "Run design rule checks", DrcRequest, DrcResult),
    _op("verify.lvs", "Run layout-versus-schematic", LvsRequest, LvsResult),
    _op("verify.pex", "Run parasitic extraction", PexRequest),
]

OPS: dict[str, OpSpec] = {s.name: s for s in _SPECS}


class UnknownOperation(KeyError):
    pass


def get_op(name: str) -> OpSpec:
    try:
        return OPS[name]
    except KeyError:
        raise UnknownOperation(
            f"unknown operation {name!r}; known: {', '.join(sorted(OPS))}"
        ) from None


def list_ops(domain: str | None = None) -> list[OpSpec]:
    return [s for s in OPS.values() if domain is None or s.domain == domain]


def json_schema(name: str) -> dict[str, object]:
    return dict(get_op(name).json_schema())
