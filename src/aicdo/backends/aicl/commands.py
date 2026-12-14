"""Pure translation from aicdo ops to AICL editor command text (no I/O)."""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from aicdo.backends.aicl.algorithms import AlgorithmOptionError, algorithm_args
from aicdo.backends.aicl.client import AbstractError, FilePayload, binary_file
from aicdo.backends.aicl.gdsrename import rename_cells
from aicdo.backends.base import AlgorithmInfo, UnsupportedOperation
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.cellspec import CellSpec, Constraints, PlacementStyle, matching_group_notes
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    ExportLayoutRequest,
    GenerateRequest,
    ImportGdsRequest,
    LvsRequest,
    OptionValue,
    PlaceRequest,
    RouteRequest,
)

BACKEND = "aicl-copilot-studio"

PROCESS_MAP: dict[str, str] = {
    "ihp-sg13g2": "ihpSG13G2",
    "sg13g2": "ihpSG13G2",
    "sky130a": "sky130A",
    "sky130": "sky130A",
}

#: Layout names meaning "the canvas that is already open".
CURRENT_CANVAS = frozenset({"", ".", "current", "canvas", "@current"})

_STYLE_WORD = {
    PlacementStyle.INTERDIGITATED: "interdigitated",
    PlacementStyle.COMMON_CENTROID: "common-centroid",
}
#: composer styles a matching group can be built with (`group ... --as <word>`)
GROUP_STYLES = tuple(_STYLE_WORD)
_CELL_NAME = re.compile(r"^[\w.\-\[\]]+$")


def map_process(pdk: str) -> str:
    """aicdo PDK name to the editor's process id (unknown names pass through)."""
    return PROCESS_MAP.get(pdk.lower(), pdk)


def q(word: str) -> str:
    """Quote one word for the command language (POSIX shell quoting)."""
    return shlex.quote(word)


def truthy(v: object) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in {"1", "true", "yes", "on"}
    return bool(v)


_truthy = truthy


@dataclass(frozen=True)
class NetlistFile:
    """A netlist sent with the ``build`` request (``files`` of ``POST /api/cmd``)."""

    path: str
    text: str


@dataclass
class GeneratePlan:
    steps: list[str]
    notes: list[str] = field(default_factory=list)
    want_drc: bool = False
    want_lvs: bool = False
    netlist: NetlistFile | None = None
    #: The canvas the plan builds onto (``build --into new --name``).
    canvas: str = ""
    #: Close that canvas once the plan has run (also after a failure).
    close_canvas: bool = True
    #: Design names of the abstract cells the build uses (prepared with ``abstract import``).
    abstracts: list[str] = field(default_factory=list)

    @property
    def script(self) -> str:
        return "\n".join(self.steps)

    @property
    def files(self) -> dict[str, FilePayload]:
        """The ``files`` to attach to the ``build`` step."""
        return {self.netlist.path: self.netlist.text} if self.netlist else {}


_FILE_CHARS = re.compile(r"[^A-Za-z0-9_.\-]")


def _attached_path(name: str) -> str:
    stem = _FILE_CHARS.sub("_", Path(name).stem)[:100] or "netlist"
    return f"{stem if stem.startswith('aicdo_') else 'aicdo_' + stem}.spice"


def netlist_file(req: GenerateRequest) -> NetlistFile | None:
    """The netlist text to send with ``build``, or None (a sample or a ``library:`` file).

    The editor reads ``build FILE`` from the request's attached ``files`` first, so a local netlist
    never has to be put in the account's library.
    """
    if req.template:
        return None
    if req.spec.netlist is not None:
        return NetlistFile(_attached_path(req.spec.name), req.spec.netlist.to_spice())
    npath = req.spec.netlist_path or ""
    if not npath or npath.startswith("library:"):
        return None
    local = Path(npath)
    if not local.is_file():
        raise UnsupportedOperation(
            BACKEND,
            "generator.generate",
            f"netlist file {npath!r} not found (use 'library:<path>' "
            "for a file already in the editor library)",
        )
    return NetlistFile(_attached_path(req.spec.name or local.name), local.read_text())


def netlist_source(req: GenerateRequest) -> str:
    """The ``build`` source arguments: ``--sample ID``, the attached file or a library path."""
    if req.template:
        return f"--sample {q(req.template)}"
    if (nf := netlist_file(req)) is not None:
        return q(nf.path)
    npath = req.spec.netlist_path or ""
    if npath.startswith("library:"):
        return q(npath.removeprefix("library:"))
    raise UnsupportedOperation(
        BACKEND,
        "generator.generate",
        "give a sample id as `template`, an inline `spec.netlist`, a local `spec.netlist_path` "
        "(sent with the request), or `spec.netlist_path='library:<path>'` for a file already "
        "in the editor library",
    )


def group_steps(req: GenerateRequest) -> tuple[list[str], list[str]]:
    """``group`` commands for the matching groups, plus notes for constraints not mapped."""
    return constraint_steps(req.spec.constraints)


def constraint_steps(cons: Constraints) -> tuple[list[str], list[str]]:
    """``group`` commands for ``cons``' matching groups, plus notes for constraints not mapped."""
    steps: list[str] = []
    notes: list[str] = [
        n.removeprefix("warning: ")
        for n in matching_group_notes(
            cons,
            styles=(PlacementStyle.NONE, *_STYLE_WORD),
            path=False,
        )
    ]
    for g in cons.matching_groups:
        word = _STYLE_WORD.get(g.style)
        if word is None or len(g.devices) < 2:
            continue
        cmd = f"group {','.join(q(d) for d in g.devices)} --as {word}"
        if g.name and _CELL_NAME.match(g.name):
            cmd += f" --name {q(g.name)}"
        steps.append(cmd)
    if cons.symmetry_pairs:
        notes.append("symmetry_pairs not mapped (route symmetry is set with route options)")
    if cons.aspect_ratio is not None:
        notes.append("aspect_ratio not mapped")
    return steps, notes


def export_gds_command(req: GenerateRequest | RouteRequest) -> str:
    cmd = "export gds"
    for key in ("boundary", "labels"):
        if key in req.options:
            cmd += f" {key}={q(str(req.options[key]))}"
    return cmd


def canvas_name(req: GenerateRequest) -> str:
    """The canvas a generate builds onto: ``options.canvas``, else ``aicdo_<cell name>``."""
    given = str(req.options.get("canvas") or "").strip()
    if given:
        return given
    base = re.sub(r"[^\w.\-]+", "_", req.spec.name or req.template or "cell").strip("_") or "cell"
    return f"aicdo_{base}"


def close_command(canvas: str) -> str:
    return f"close {q(canvas)}"


def _algo(
    catalogue: dict[str, list[AlgorithmInfo]] | None,
    kind: str,
    name: object,
    options: dict[str, OptionValue],
    op: str,
) -> str:
    """`` key=value`` words of ``options['<kind>.<key>']``; refused with a clear error."""
    try:
        return algorithm_args(
            (catalogue or {}).get(kind), kind, str(name) if name else None, options
        )
    except AlgorithmOptionError as exc:
        raise UnsupportedOperation(BACKEND, op, str(exc)) from None


def generate_plan(
    req: GenerateRequest, catalogue: dict[str, list[AlgorithmInfo]] | None = None
) -> GeneratePlan:
    """build -> (group, place) -> legalize -> route -> (drc, lvs) -> export gds."""
    bad = [o for o in req.outputs if o != "gds"]
    if bad:
        raise UnsupportedOperation(BACKEND, "generator.generate", f"outputs {bad} (only gds)")
    groups, notes = group_steps(req)
    process = req.options.get("process") or map_process(req.spec.pdk)
    canvas = canvas_name(req)
    names = abstract_names(req.abstracts)
    build = f"build {netlist_source(req)} --process {q(str(process))} --into new --name {q(canvas)}"
    build += abstract_flag(names)
    if groups:
        build += " --no-place"
    steps = [build, *groups]
    placer = req.options.get("placer")
    p_args = _algo(catalogue, "placer", placer, req.options, "generator.generate")
    if groups or placer or p_args:
        steps.append((f"place --placer {q(str(placer))}" if placer else "place") + p_args)
    steps.append("legalize")
    router = req.options.get("router")
    r_args = _algo(catalogue, "router", router, req.options, "generator.generate")
    steps.append((f"route --router {q(str(router))}" if router else "route") + r_args)
    want_drc = truthy(req.options.get("drc", False))
    want_lvs = truthy(req.options.get("lvs", False))
    on = _on(req.options)
    if want_drc:
        steps.append("drc" + on)
    if want_lvs:
        steps.append("lvs" + on)
    steps.append(export_gds_command(req))
    return GeneratePlan(
        steps,
        notes,
        want_drc,
        want_lvs,
        netlist_file(req),
        canvas=canvas,
        close_canvas=not truthy(req.options.get("keep_canvas", False)),
        abstracts=names,
    )


def _open_canvas(layout_path: str) -> list[str]:
    if layout_path.strip() in CURRENT_CANVAS:
        return []
    if layout_path.lower().endswith((".gds", ".gdsii", ".gds2", ".oas")):
        raise UnsupportedOperation(
            BACKEND,
            "layout",
            "the editor cannot load a local GDS through the token API; "
            "pass a canvas name (or 'current') instead",
        )
    return [f"open {q(layout_path)}"]


GDS_SUFFIXES = (".gds", ".gdsii", ".gds2", ".oas")


def is_gds_file(layout_path: str) -> bool:
    """A local GDS file (as opposed to a canvas name): attached to ``verify --gds``."""
    return layout_path.lower().endswith(GDS_SUFFIXES) and Path(layout_path).is_file()


def attached_name(path: str, prefix: str = "aicdo_") -> str:
    stem = _FILE_CHARS.sub("_", Path(path).stem)[:100] or "layout"
    return f"{prefix}{stem}{Path(path).suffix.lower()}"


@dataclass
class VerifyPlan:
    steps: list[str]
    #: Attached files (text, or base64 dicts for binary) for the ``verify`` request.
    files: dict[str, str | dict[str, str]] = field(default_factory=dict)


def _on(options: Mapping[str, object]) -> str:
    on = str(options.get("on") or "").strip().lower()
    if on and on not in {"server", "runner"}:
        raise UnsupportedOperation(BACKEND, "verify", f"option on={on!r}: use server or runner")
    return f" --on {on}" if on else ""


def _gds_attachment(path: str) -> tuple[str, dict[str, str]]:
    name = attached_name(path)
    return name, binary_file(Path(path).read_bytes())


def drc_plan(req: DrcRequest) -> VerifyPlan:
    """``drc`` on a canvas, or ``verify drc --gds F`` for a local GDS (attached as base64)."""
    on = _on(req.options)
    if is_gds_file(req.layout_path):
        name, blob = _gds_attachment(req.layout_path)
        cmd = f"verify drc --gds {q(name)}"
        if req.cell:
            cmd += f" --top {q(req.cell)}"
        if req.pdk:
            cmd += f" --process {q(map_process(req.pdk))}"
        return VerifyPlan([cmd + on], {name: blob})
    return VerifyPlan([*_open_canvas(req.layout_path), "drc" + on])


def lvs_plan(req: LvsRequest) -> VerifyPlan:
    """``lvs`` on a canvas, or ``verify lvs --gds F --netlist N`` for a local GDS and netlist."""
    on = _on(req.options)
    if is_gds_file(req.layout_path):
        name, blob = _gds_attachment(req.layout_path)
        nl = Path(req.netlist_path)
        if not nl.is_file():
            raise UnsupportedOperation(
                BACKEND, "verify.lvs", f"netlist file {req.netlist_path!r} not found"
            )
        nname = attached_name(req.netlist_path, "aicdo_")
        nname = nname if nname.endswith((".spice", ".sp", ".cir")) else nname + ".spice"
        cmd = f"verify lvs --gds {q(name)} --netlist {q(nname)}"
        if req.cell:
            cmd += f" --top {q(req.cell)}"
        if req.pdk:
            cmd += f" --process {q(map_process(req.pdk))}"
        return VerifyPlan([cmd + on], {name: blob, nname: nl.read_text()})
    return VerifyPlan([*_open_canvas(req.layout_path), "lvs" + on])


def drc_steps(req: DrcRequest) -> list[str]:
    return drc_plan(req).steps


def lvs_steps(req: LvsRequest) -> list[str]:
    return lvs_plan(req).steps


def export_gds_steps(req: ExportLayoutRequest) -> list[str]:
    steps = _open_canvas(req.layout_path)
    steps.append(f"export gds --cell {q(req.cell)}" if req.cell else "export gds")
    return steps


def import_steps(req: ImportGdsRequest) -> list[str]:
    """``import`` reads a stored cell/params record (.json) from the editor library.

    A GDS file is not a canvas: it is imported as abstract cells (handled by the backend with
    ``abstract scan`` / ``abstract import``, see ``is_gds_path``).
    """
    if is_gds_path(req.gds_path):
        raise UnsupportedOperation(
            BACKEND,
            "layout.import_gds",
            "a GDS file is imported as abstract cells, not as a canvas "
            "(internal: use abstract_import_blocks)",
        )
    cmd = f"import {q(req.gds_path)}"
    if req.top_cell:
        cmd += f" --name {q(req.top_cell)}"
    return [cmd]


def list_templates_steps(pdk: str | None = None) -> list[str]:  # noqa: ARG001
    return ["ls samples"]


# ---------------------------------------------------------------- stage ops


def session_canvas(layout: LayoutRef, op: str) -> str:
    """The canvas of an AICL session ref; anything else cannot be loaded by the editor."""
    if layout.kind != "session" or layout.backend != BACKEND or not layout.canvas:
        raise UnsupportedOperation(
            BACKEND,
            op,
            f"needs a session layout from aicl (got kind={layout.kind!r}"
            f"{', backend=' + repr(layout.backend) if layout.backend else ''}); the editor cannot "
            "load a local GDS - run layout.create_from_netlist with aicl first",
        )
    return layout.canvas


@dataclass
class CreatePlan:
    steps: list[str]
    canvas: str
    netlist: NetlistFile | None = None
    abstracts: list[str] = field(default_factory=list)

    @property
    def files(self) -> dict[str, FilePayload]:
        """The ``files`` to attach to the ``build`` step."""
        return {self.netlist.path: self.netlist.text} if self.netlist else {}


def create_generate_request(
    req: CreateFromNetlistRequest, pdk: str, local_file: str | None = None
) -> GenerateRequest:
    """A GenerateRequest stand-in so the netlist/canvas helpers are shared with ``generate``.

    ``local_file`` is the local file holding ``req.netlist_text`` (written by the caller).
    ``options.template`` builds an editor sample instead of a netlist.
    """
    spec = CellSpec(
        name=req.name, pdk=pdk, netlist_path=req.netlist_path or local_file, top=req.top
    )
    template = str(req.options["template"]) if "template" in req.options else None
    return GenerateRequest(
        spec=spec, template=template, options=dict(req.options), abstracts=req.abstracts
    )


def create_plan(
    req: CreateFromNetlistRequest, pdk: str, local_file: str | None = None
) -> CreatePlan:
    """``build NETLIST --process P --no-place --into new --name CANVAS`` (no place yet)."""
    greq = create_generate_request(req, pdk, local_file)
    process = req.options.get("process") or map_process(pdk)
    canvas = canvas_name(greq)
    build = (
        f"build {netlist_source(greq)} --process {q(str(process))} --no-place "
        f"--into new --name {q(canvas)}"
    )
    names = abstract_names(req.abstracts)
    build += abstract_flag(names)
    return CreatePlan([build], canvas, netlist_file(greq), abstracts=names)


def place_steps(
    req: PlaceRequest, catalogue: dict[str, list[AlgorithmInfo]] | None = None
) -> tuple[list[str], list[str]]:
    """open CANVAS, group..., place [--placer X], legalize. Returns (steps, notes)."""
    canvas = session_canvas(req.layout, "layout.place")
    groups, notes = constraint_steps(req.constraints) if req.constraints else ([], [])
    placer = req.placer or req.options.get("placer")
    place = f"place --placer {q(str(placer))}" if placer else "place"
    place += _algo(catalogue, "placer", placer, req.options, "layout.place")
    return [f"open {q(canvas)}", *groups, place, "legalize"], notes


def route_steps(
    req: RouteRequest, catalogue: dict[str, list[AlgorithmInfo]] | None = None
) -> list[str]:
    """open CANVAS, route [NETS] [--router X] [--reroute], and ``export gds`` on request."""
    canvas = session_canvas(req.layout, "layout.route")
    cmd = "route"
    if req.nets:
        cmd += " " + ",".join(q(n) for n in req.nets)
    router = req.router or req.options.get("router")
    if router:
        cmd += f" --router {q(str(router))}"
    if truthy(req.options.get("reroute", False)):
        cmd += " --reroute"
    cmd += _algo(catalogue, "router", router, req.options, "layout.route")
    steps = [f"open {q(canvas)}", cmd]
    if truthy(req.options.get("export_gds", False)):
        steps.append(export_gds_command(req))
    return steps


# ---------------------------------------------------------------- abstract cells


def is_gds_path(path: str) -> bool:
    """A GDS/OASIS file name (whether or not the file exists)."""
    return path.lower().endswith(GDS_SUFFIXES)


def abstract_names(blocks: list[AbstractBlock]) -> list[str]:
    """Design names of ``blocks``, in order, without repeats."""
    return list(dict.fromkeys(b.design_name for b in blocks))


def abstract_flag(names: list[str]) -> str:
    """``--abstract A,B`` for ``build``; empty when no abstract was asked for (auto-pick)."""
    return f" --abstract {','.join(q(n) for n in names)}" if names else ""


@dataclass
class AbstractGroup:
    """Abstract blocks that share one GDS and one netlist (one ``scan`` / ``import``)."""

    gds: str
    netlist: str | None
    files: dict[str, FilePayload]
    blocks: list[AbstractBlock] = field(default_factory=list)

    def source_args(self, process: str) -> str:
        args = f"--gds {q(self.gds)}"
        if self.netlist:
            args += f" --netlist {q(self.netlist)}"
        return f"{args} --process {q(process)}"

    def scan(self, process: str) -> str:
        return f"abstract scan {self.source_args(process)}"

    def import_(
        self,
        blocks: list[AbstractBlock],
        process: str,
        join: Sequence[str] = (),
        substrate: Sequence[str] = (),
    ) -> str:
        # Always CELL=SUBCKT: the design name differs from the subcircuit (process suffix).
        cells = " ".join(q(f"{b.design_name}={b.subckt_name}") for b in blocks)
        return (
            f"abstract import {cells} {self.source_args(process)}{must_join_flag(join)}"
            f"{substrate_flag(substrate)}"
        )


def must_join_flag(join: Sequence[str] | None) -> str:
    """`` --must-join A,B`` (empty for no pins; ``None`` is not a flag either)."""
    return f" --must-join {','.join(q(p) for p in join)}" if join else ""


def substrate_flag(nodes: Sequence[str] | None) -> str:
    """`` --substrate A,B``: the subcircuit nodes that are the substrate, for the cells of one
    ``abstract import`` (empty for none; provisional name,
    see ``AbstractBlock.substrate_nodes``)."""
    return f" --substrate {','.join(q(n) for n in nodes)}" if nodes else ""


def bind_substrate_command(name: str, nodes: Sequence[str]) -> str:
    """``abstract bind NAME --substrate A,B`` (``none`` clears): for a cell already imported."""
    return f"abstract bind {q(name)} --substrate {','.join(q(n) for n in nodes) or 'none'}"


def bind_command(b: AbstractBlock) -> str:
    """``abstract bind CELL SUBCKT PORT=PIN ...`` (subcircuit port to GDS pin label)."""
    pairs = " ".join(f"{q(port)}={q(pin)}" for port, pin in b.ports.items())
    return f"abstract bind {q(b.design_name)} {q(b.subckt_name)} {pairs}".rstrip()


def bind_join_command(name: str, join: Sequence[str]) -> str:
    """``abstract bind NAME --must-join A,B`` (``none`` clears): changes only the joined pins."""
    return f"abstract bind {q(name)} --must-join {','.join(q(p) for p in join) or 'none'}"


def _attach_name(path: Path, taken: dict[str, Path]) -> str:
    stem = _FILE_CHARS.sub("_", path.stem)[:80] or "file"
    suffix = _FILE_CHARS.sub("_", path.suffix) or ""
    name, n = f"{stem}{suffix}", 1
    while taken.get(name, path) != path:
        n += 1
        name = f"{stem}_{n}{suffix}"
    taken[name] = path
    return name


def group_abstracts(blocks: list[AbstractBlock]) -> list[AbstractGroup]:
    """Read the blocks' files and group them by (GDS, netlist); every file is attached once.

    A GDS goes as a base64 object (its cells renamed to the blocks' design names), a netlist as
    text. Raises ``AbstractError`` for a block
    that names a design it cannot resolve, a missing file, or one design declared twice
    differently.
    """
    taken: dict[str, Path] = {}
    groups: dict[tuple[Path, Path | None], AbstractGroup] = {}
    paths: dict[tuple[Path, Path | None], tuple[Path, Path | None]] = {}
    seen: dict[str, AbstractBlock] = {}
    for b in blocks:
        if b.gds_path is None:
            raise AbstractError(
                f"abstract {b.cell!r}: design {b.from_design!r} was not resolved to a GDS "
                "(give gds_path, or run it through a stage)"
            )
        if prev := seen.get(b.design_name):
            if prev != b:
                raise AbstractError(
                    f"abstract design {b.design_name!r} is declared twice differently"
                )
            continue
        seen[b.design_name] = b
        gds = Path(b.gds_path).expanduser()
        nl = Path(b.netlist_path).expanduser() if b.netlist_path else None
        for what, f in (("GDS", gds), ("netlist", nl)):
            if f is not None and not f.is_file():
                raise AbstractError(f"abstract {b.cell!r}: {what} file {str(f)!r} not found")
        key = (gds.resolve(), nl.resolve() if nl else None)
        if key not in groups:
            gname = _attach_name(gds, taken)
            nname = _attach_name(nl, taken) if nl is not None else None
            groups[key] = AbstractGroup(gname, nname, {})
            paths[key] = (gds, nl)
        groups[key].blocks.append(b)
    for key, g in groups.items():
        gds, nl = paths[key]
        rename = {b.cell: b.design_name for b in g.blocks if b.cell != b.design_name}
        g.files[g.gds] = binary_file(rename_cells(gds.read_bytes(), rename))
        if nl is not None and g.netlist:
            g.files[g.netlist] = nl.read_text(errors="replace")
    return list(groups.values())
