"""BAG3 generator backend: parameterized layout/schematic generation via gen_cell.py."""

from __future__ import annotations

import copy
import dataclasses
import json
import re
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import yaml

from aicdo.backends.bag import devices as devmode
from aicdo.backends.bag import rows as rowmode
from aicdo.backends.bag import runenv, template_docs
from aicdo.backends.bag.dialect import BAG_DIALECT
from aicdo.backends.base import (
    AlgorithmInfo,
    Backend,
    BackendContext,
    CapabilityInfo,
    ProbeResult,
    UnsupportedOperation,
)
from aicdo.backends.core.standard import write_standard
from aicdo.core.binaries import expand_path
from aicdo.core.runner import run_tool
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.devicelib_builder import LibraryBuildError
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist_convert import ConvertError
from aicdo.ir.physical import Tech, TechError, tech_from_pdk
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    GenerateRequest,
    LayoutRefResult,
    ListTemplatesRequest,
    ListTemplatesResult,
    NetlistFromTemplateRequest,
    ParamDoc,
    TemplateInfo,
)
from aicdo.pdks.model import load_pdk
from aicdo.pdks.names import IHP, SKY130
from aicdo.templates import (
    TemplateError,
    TemplateExists,
    TemplateReadOnly,
    TemplatesUnsupported,
    UnknownTemplate,
    validate_name,
)
from aicdo.templates.user import contained

DEFAULT_BAG_HOME = str(Path.home() / "Workspace" / "tools" / "bag")
_DEFAULT_TIMEOUT = 1200.0
#: PDK name -> BAG tech plugin key. The plugin and workspace are chosen per call from the design
#: PDK (see `select_tech`); the setting `bag_tech` ("sky130" or "ihp") overrides the PDK.
PDK_TECH = {"sky130A": "sky130", "ihp-sg13g2": "ihp"}
PDKS = list(PDK_TECH)
PDK_NAMES = {tech: pdk for pdk, tech in PDK_TECH.items()}
#: tech key -> (workspace directory under bag_home, PDK name)
TECHS = {"sky130": ("ws", "sky130A"), "ihp": ("ws_ihp", "ihp-sg13g2")}
DEFAULT_TECH = "sky130"
LAYERMAP_WARNING = (
    "BAG sky130 layermap was hand-written from public layer numbers; GDS layers are approximate"
)
IHP_LAYERMAP_NOTE = (
    "BAG IHP SG13G2 plugin: MOS rows only, gate length 0.13 um (lch 26) only; pin shapes and "
    "labels are on datatype 25; aicdo_bag_analog cells join their taps to the supply rails with "
    "metal (strict LVS matches); bag3_digital's own cells do not (they need implicit_nets)"
)
SKY130_NAMES_NOTE = (
    "device names in the netlist are BAG sky130 primitives (nmos4_standard, pmos4_standard, ...), "
    "not sky130_fd_pr__* cells; the primitive subckts in the file map them to s8 model names"
)
IHP_NAMES_NOTE = (
    "device names in the netlist are BAG primitives (nmos4_standard, pmos4_standard, ...) whose "
    "subckts instantiate the IHP models sg13_lv_nmos / sg13_lv_pmos (w = nf * w, ng = nf)"
)
UNSUPPORTED_NOTES = {
    "sim.run": "BAG has no simulator of its own and Spectre is not installed",
    "verify.drc/lvs": "Calibre is not installed (BAG's own checker); use the klayout backend",
    "layout.place/route": (
        "BAG draws layouts from parameterized templates (xbase); it has no netlist-driven "
        "placer or router"
    ),
}
SCHEMATIC_ONLY_TAG = "[schematic-only]"
#: `options.mode` value of Cell creation that draws one cell per device (see `backends/bag/devices`)
DEVICES_MODE = "devices"
DEVICES_ALGORITHM = "devices"
#: `options.mode` value that draws one cell per device row of a template (`backends/bag/rows`)
ROWS_MODE = rowmode.ROWS_MODE
ROWS_ALGORITHM = rowmode.ROWS_ALGORITHM
_SUPPORTED = [
    "generator.generate",
    "generator.list_templates",
    "netlist.from_template",
    "layout.create_from_netlist",
]
_OUTPUT_EXT = {"gds": ".gds", "spice": ".cdl"}


class BagError(Exception):
    pass


def select_tech(pdk: str | None, override: object = None) -> str:
    """BAG tech plugin key (`TECHS`) for a design PDK.

    `override` is the `bag_tech` setting: "sky130" or "ihp" force that plugin whatever the PDK;
    empty or "auto" selects by PDK. A call without a PDK uses the default (sky130).
    """
    ov = str(override or "auto").strip().lower()
    if ov not in ("auto", ""):
        key = {"ihp-sg13g2": "ihp", "sky130a": "sky130"}.get(ov, ov)
        if key not in TECHS:
            raise BagError(f"bag_tech must be 'auto', 'sky130' or 'ihp', not {override!r}")
        return key
    if not pdk:
        return DEFAULT_TECH
    tech = PDK_TECH.get(pdk)
    if tech is None:
        raise BagError(f"bag supports only {PDKS}, not {pdk!r}")
    return tech


def ws_dir(bag_home: Path, tech: str = DEFAULT_TECH) -> Path:
    """Workspace directory of a tech plugin (`ws` for sky130, `ws_ihp` for IHP)."""
    return bag_home / TECHS[tech][0]


class _Loader(yaml.SafeLoader):
    """SafeLoader that accepts the `!!python/tuple` tags used by BAG specs (tuples only)."""


_Loader.add_constructor(
    "tag:yaml.org,2002:python/tuple",
    lambda loader, node: tuple(loader.construct_sequence(node, deep=True)),  # type: ignore[arg-type]
)


class _Dumper(yaml.SafeDumper):
    pass


_Dumper.add_representer(
    tuple, lambda d, data: d.represent_sequence("tag:yaml.org,2002:python/tuple", list(data))
)
_Dumper.ignore_aliases = lambda self, data: True  # type: ignore[method-assign]


def load_specs(path: Path) -> dict[str, Any]:
    data = yaml.load(path.read_text(), Loader=_Loader)  # noqa: S506
    if not isinstance(data, dict):
        raise BagError(f"specs file is not a mapping: {path}")
    return data


def dump_specs(specs: dict[str, Any]) -> str:
    return yaml.dump(specs, Dumper=_Dumper, sort_keys=False, default_flow_style=False)


def _json_keys(over: Any, base: Any = None) -> Any:
    """Restore the YAML key types JSON lost: params from the GUI/CLI come as JSON, whose object
    keys are always strings, while BAG specs key tables by integers (layer numbers, e.g.
    ``tr_widths: {sig: {1: 1}}``). A key that names an existing base key as text takes that key;
    a table whose keys are all integer text becomes integer-keyed. Recursive; lists too."""
    if isinstance(over, list):
        return [_json_keys(v) for v in over]
    if not isinstance(over, dict):
        return over
    by_text = {str(k): k for k in base} if isinstance(base, dict) else {}
    ints = bool(over) and all(isinstance(k, str) and re.fullmatch(r"-?\d+", k) for k in over)
    out: dict[Any, Any] = {}
    for key, val in over.items():
        k = by_text.get(str(key), int(key) if ints else key)
        out[k] = _json_keys(val, base.get(k) if isinstance(base, dict) else None)
    return out


def deep_merge(base: dict[Any, Any], over: dict[Any, Any]) -> dict[Any, Any]:
    """Recursively merge `over` into a copy of `base` (non-dict values replace). Keys of `over`
    are matched to `base`'s by text, so JSON string keys merge into YAML integer keys."""
    out = copy.deepcopy(base)
    for key, val in _json_keys(over, base).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], val)
        else:
            out[key] = copy.deepcopy(val)
    return out


def default_cell_name(template: str) -> str:
    stem = Path(template).stem if template.endswith((".yaml", ".yml")) else template
    return re.sub(r"\W", "_", stem.rsplit(".", 1)[-1]) or "bag_cell"


def default_impl_lib(name: str) -> str:
    return "AICDO_" + re.sub(r"\W", "_", name).upper()


def build_specs(
    template: str | None,
    params: dict[str, Any],
    cell: str,
    impl_lib: str,
    root_dir: Path,
    base: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble a gen_cell specs mapping from a template class or a base specs file."""
    if base is not None:
        specs = deep_merge(base, {"params": params} if params else {})
    else:
        if not template:
            raise BagError("generator.generate needs `template` (lay_class) or options.specs_file")
        # a schematic class (module path contains `.schematic.`) has no layout; BAG calls the
        # keys `sch_class` and `lay_class`
        key = "sch_class" if ".schematic." in template else "lay_class"
        specs = {key: template, "params": _json_keys(copy.deepcopy(params))}
    specs.pop(rowmode.ROWS_KEY, None)  # aicdo's row partition (rows mode), not a BAG key
    specs["impl_lib"] = impl_lib
    specs["impl_cell"] = cell
    specs["root_dir"] = str(root_dir)
    return specs


def is_schematic_only(specs: dict[str, Any]) -> bool:
    """A specs file with no layout class (`lay_class`) but a schematic one (`sch_class`)."""
    return not specs.get("lay_class") and bool(specs.get("sch_class"))


TEMPLATE_GLOB = "data/**/specs_gen/**/*.yaml"
#: A template may be given as a specs file by path (see `ListTemplatesResult.template_files`).
TEMPLATE_FILES = [".yaml", ".yml"]


def install_hint(home: Path, settings: dict[str, Any] | None = None) -> str:
    """Why BAG is not usable when `run_bag.sh` is missing under `home`, and what to do about it."""
    if settings and settings.get("bag_home"):
        return (
            f"BAG not found: no run_bag.sh under {home} ([backends.bag] bag_home); point bag_home "
            "at the BAG install, or build one there with scripts/bag/install.sh"
        )
    return (
        f"BAG is not configured: no run_bag.sh under the default {home}; set [backends.bag] "
        'bag_home = "/path/to/bag" in aicdo.toml, or install BAG there with scripts/bag/install.sh'
    )


def workspace_hint(home: Path, tech: str) -> str:
    """Why the workspace of a tech plugin is missing, and how to install it."""
    ws = ws_dir(home, tech)
    hint = "; run scripts/bag/install_ihp.sh" if tech == "ihp" else "; run scripts/bag/install.sh"
    return f"BAG workspace {ws.name}/ not found under {home}{hint}"


def template_names(rel: str) -> tuple[str, str]:
    """(package, label) of a template path `data/<package>/specs_gen/<dir>/<file>.yaml`.

    The label is the path under `specs_gen` without the extension; a `gen.yaml` is named after
    its directory (`inv`, not `inv/gen`), so a package's specs read inv, inv_sch, inv_tap.
    """
    parts = Path(rel).with_suffix("").parts
    package = parts[1] if len(parts) >= 2 and parts[0] == "data" else ""
    rest = list(parts[parts.index("specs_gen") + 1 :] if "specs_gen" in parts else parts[-1:])
    if len(rest) >= 2 and rest[-1] == "gen":
        rest = rest[:-1]
    return package, "/".join(rest) or Path(rel).stem


def dir_template_names(path: Path, root: Path) -> tuple[str, str]:
    """(package, label) of a specs file found by walking a `template_dirs` entry `root`.

    The package is the directory name (the parent's when `root` is a `specs_gen` directory, so the
    bundled specs read `aicdo_bag_analog`); the label is the path under `root` without the
    extension, a `gen.yaml` named after its directory (as in `template_names`).
    """
    package = root.parent.name if root.name == "specs_gen" else root.name
    rest = list(path.relative_to(root).with_suffix("").parts)
    if len(rest) >= 2 and rest[-1] == "gen":
        rest = rest[:-1]
    return package, "/".join(rest) or path.stem


#: Layout classes of BAG's own logic cells that draw no taps, or taps that are only labelled
#: (STDCellWrapper): the picker says so and points at aicdo's tapped version.
UNTAPPED_NOTES = {
    "bag3_digital.layout.stdcells.gates.InvCore": (
        "UNTAPPED: no substrate/well taps, the bulks float (LVS bulk mismatch, latch-up rule); "
        "use aicdo_bag_analog/inv_analog"
    ),
    "bag3_digital.layout.stdcells.util.STDCellWrapper": (
        "taps are drawn but not metal-connected to the supply rails (bulks float unless the LVS "
        "joins VDD/VSS by name); aicdo_bag_analog.layout.tapped.TapWrapper connects them"
    ),
}


def _template_info(
    path: Path,
    specs: dict[str, Any],
    name: str,
    package: str,
    label: str,
    pdk: str,
    bag_home: Path | None = None,
    source: Literal["bundled", "user"] = "bundled",
) -> TemplateInfo:
    inner = specs.get("params")
    aliases = specs.get("aliases")
    cls_name = inner.get("cls_name") if isinstance(inner, dict) else None
    sch_only = is_schematic_only(specs)
    desc = str(specs.get("lay_class") or specs.get("sch_class") or "")
    if cls_name:
        desc += f" ({cls_name})"
    note = UNTAPPED_NOTES.get(str(specs.get("lay_class") or ""))
    if note:
        desc = f"{note}. {desc}"
    if specs.get("description"):
        desc = f"{specs['description']} ({desc})"
    if sch_only:
        desc = f"{SCHEMATIC_ONLY_TAG} {desc}".strip()
    return TemplateInfo(
        name=name,
        description=desc,
        pdks=[pdk],
        schematic_only=sch_only,
        package=package,
        label=label,
        params=inner if isinstance(inner, dict) else None,
        path=str(path),
        default=specs.get("default") is True,
        aliases=[str(a) for a in aliases if isinstance(a, str)]
        if isinstance(aliases, list)
        else [],
        param_docs={
            k: ParamDoc(**v)
            for k, v in template_docs.param_docs(path, bag_home).items()
            if not sch_only
        },
        source=source,
        readonly=source != "user",
    )


#: Package (picker group) of the templates in the user templates directory.
USER_PACKAGE = "user"


def scan_templates(
    bag_home: Path,
    tech: str = DEFAULT_TECH,
    extra_dirs: Sequence[Path] = (),
    user_dir: Path | None = None,
) -> list[TemplateInfo]:
    """Templates of a tech plugin: the specs under its workspace (named by their path relative to
    the workspace), then those under `extra_dirs` (`runenv.template_dirs`; named by absolute path;
    only YAML mappings with a `lay_class` or `sch_class` count).

    Workspace specs and aicdo's bundled ones are `bundled` (read-only); everything else in
    `extra_dirs` is a `user` template (saved over or deleted), the `user_dir` ones in the package
    `user`. A user spec saved for another tech plugin (`aicdo_tech`) is not listed for this one.
    """
    ws = ws_dir(bag_home, tech)
    if not ws.is_dir():  # the plugin is not installed: no template of any directory can run
        return []
    pdk = TECHS[tech][1]
    out: list[TemplateInfo] = []
    seen: set[Path] = set()
    for path in sorted(ws.glob(TEMPLATE_GLOB)):
        try:
            specs = load_specs(path)
        except (yaml.YAMLError, BagError, OSError):
            continue
        rel = path.relative_to(ws).as_posix()
        package, label = template_names(rel)
        out.append(_template_info(path, specs, rel, package, label, pdk, bag_home))
        seen.add(path.resolve())
    for root in extra_dirs:
        for path in sorted(root.glob("**/*.y*ml")):
            if path.suffix not in TEMPLATE_FILES or path.resolve() in seen:
                continue
            try:
                specs = load_specs(path)
            except (yaml.YAMLError, BagError, OSError):
                continue
            if not (specs.get("lay_class") or specs.get("sch_class")):
                continue
            bundled = root == runenv.BUNDLED_SPECS
            if not bundled and specs.get("aicdo_tech") not in (None, tech):
                continue
            package, label = dir_template_names(path, root)
            if user_dir is not None and root == user_dir:
                package = USER_PACKAGE
            out.append(
                _template_info(
                    path, specs, str(path), package, label, pdk, bag_home,
                    "bundled" if bundled else "user",
                )
            )  # fmt: skip
            seen.add(path.resolve())
    return out


class BagBackend(Backend):
    name = "bag"
    title = "BAG3"
    pdks = {IHP: None, SKY130: None}

    def capabilities(self) -> dict[str, CapabilityInfo]:
        return {
            "generator.generate": CapabilityInfo(
                features={
                    "outputs": ["gds", "spice"],
                    "lef": False,
                    "template_driven": True,
                    "pdks": PDKS,
                    "unsupported": UNSUPPORTED_NOTES,
                },
                note="LEF unsupported (needs Cadence abstract); "
                + LAYERMAP_WARNING
                + "; "
                + IHP_LAYERMAP_NOTE,
            ),
            "generator.list_templates": CapabilityInfo(
                features={"schematic_only_flag": True},
                note="schematic-only generators are flagged (no layout can be drawn from them)",
            ),
            "netlist.from_template": CapabilityInfo(
                features={
                    "formats": ["spice", "cdl"],
                    "pdks": PDKS,
                    "layout": False,
                    "netlist_dialect": BAG_DIALECT.name,
                },
                note="gen_cell.py --no-layout -raw; the raw netlist is CDL, kept as <cell>.cdl; "
                "the design netlist is standard SPICE <cell>.sp (PDK primitives only, "
                "standard_spice=false: the CDL text as .sp); "
                + SKY130_NAMES_NOTE
                + " | IHP: "
                + IHP_NAMES_NOTE,
            ),
            "layout.create_from_netlist": CapabilityInfo(
                features={
                    "requires_option": "template",
                    "ref": "gds",
                    "pdks": PDKS,
                    "render_badges": [{"label": "template cell"}],
                    # options.mode=devices: no template; one BAG cell per distinct transistor of
                    # the netlist, written as a device library for other backends to place and
                    # route (IHP only)
                    "produces_device_library": {"option": "mode", "value": DEVICES_MODE},
                    "produces_device_library_pdks": [IHP],
                    # every mode that does: rows needs a template (its row partition)
                    "produces_device_library_modes": [
                        {"option": "mode", "value": DEVICES_MODE},
                        {"option": "mode", "value": ROWS_MODE, "needs_template": True},
                    ],
                },
                note="gen_cell.py -raw run from options.template (+ options.params as a JSON "
                "string); the schematic is generated too but only the GDS is returned; the "
                "netlist argument is not used. options.mode=devices instead reads the netlist "
                "and draws one tapped single-transistor cell per distinct device (IHP), "
                "written as a device library that native, MAGICAL and AICL place and route. "
                "options.mode=rows draws one cell per device row of options.specs_file (a "
                "template with a `rows` partition) instead, with the row's wiring inside and "
                "its outside nets as pins. "
                + LAYERMAP_WARNING + "; " + IHP_LAYERMAP_NOTE,
            ),
        }

    # ------------------------------------------------------------ helpers

    @staticmethod
    def bag_home(ctx: BackendContext) -> Path:
        return Path(expand_path(ctx.settings.get("bag_home", DEFAULT_BAG_HOME)))

    @staticmethod
    def tech(ctx: BackendContext, pdk: str | None = None) -> str:
        """Tech plugin for this call: `bag_tech` setting, else request PDK, else the context PDK."""
        return select_tech(pdk or ctx.pdk, ctx.settings.get("bag_tech"))

    @staticmethod
    def argv(
        home: Path, specs: Path, extra: tuple[str, ...] = ("-raw", "-mod"), tech: str = DEFAULT_TECH
    ) -> list[str]:
        # the sky130 launcher call stays byte-identical so an older run_bag.sh keeps working
        pre = [] if tech == DEFAULT_TECH else ["--tech", tech]
        return [
            str(home / "run_bag.sh"), *pre, "BAG_framework/run_scripts/gen_cell.py",
            str(specs), *extra,
        ]  # fmt: skip

    def scan(self, ctx: BackendContext, tech: str) -> list[TemplateInfo]:
        """Workspace templates plus those of the bundled and `template_dirs` directories."""
        base = self._base(ctx)
        dirs = runenv.template_dirs(ctx.settings, tech, base)
        return scan_templates(
            self.bag_home(ctx), tech, dirs, runenv.user_dir(ctx.settings, base)
        )

    def resolve_ref(self, ctx: BackendContext, tech: str, ref: str) -> str:
        """A template given by its picker label (`ota_5t`, `aicdo_bag_analog/ota_5t`) becomes the
        path of its specs file; a path, a `.yaml` name or a class name (has a dot) is unchanged."""
        if not ref or "." in ref:  # a path or file name with an extension, or a class name
            return ref
        templates = self.scan(ctx, tech)
        hits = [t for t in templates if ref in (t.label, f"{t.package}/{t.label}")]
        if not hits:  # a renamed template: its `aliases` (spec yaml) keep stored references working
            hits = [t for t in templates if any(ref in (a, f"{t.package}/{a}") for a in t.aliases)]
        if len(hits) > 1:
            names = ", ".join(f"{t.package}/{t.label}" for t in hits)
            raise BagError(f"template {ref!r} is ambiguous: {names}")
        return hits[0].path if hits and hits[0].path else ref

    def renamed_warning(self, ctx: BackendContext, tech: str, ref: str) -> str | None:
        """A `warning:` when `ref` is a former name (`aliases`) of a template, else None."""
        if not ref or "." in ref:
            return None
        templates = self.scan(ctx, tech)
        if any(ref in (t.label, f"{t.package}/{t.label}") for t in templates):
            return None
        for t in templates:
            if any(ref in (a, f"{t.package}/{a}") for a in t.aliases):
                return (
                    f"warning: template {ref!r} was renamed to {t.package}/{t.label}; "
                    f"resolved to it (update the stage parameters)"
                )
        return None

    @staticmethod
    def _base(ctx: BackendContext) -> Path | None:
        root = getattr(ctx, "project_root", None)
        return Path(str(root)) if root else None

    @staticmethod
    def env(ctx: BackendContext) -> dict[str, str]:
        """Extra environment of a BAG run: aicdo's generator package (and `python_path`) on
        PYTHONPATH, see `runenv`."""
        return runenv.run_env(ctx.settings, BagBackend._base(ctx))

    @staticmethod
    def check_tech_installed(home: Path, tech: str) -> None:
        if not ws_dir(home, tech).is_dir():
            raise BagError(workspace_hint(home, tech))

    def file_roots(self, ctx: BackendContext) -> list[tuple[str, Path]]:
        """Where template specs live, so a specs file can be browsed for: the installed BAG
        workspaces (`ws/`, `ws_ihp/`), aicdo's bundled specs and the `template_dirs` entries."""
        home = self.bag_home(ctx)
        roots = [
            (f"BAG {TECHS[k][0]} ({TECHS[k][1]})", ws_dir(home, k))
            for k in TECHS
            if ws_dir(home, k).is_dir()
        ]
        if (home / "run_bag.sh").is_file():
            if ctx.settings.get("bundled_templates", True) not in (False, "false"):
                roots.append(("BAG templates bundled with aicdo", runenv.BUNDLED_SPECS))
            roots += [
                (f"BAG templates ({d.name})", d)
                for d in runenv.user_template_dirs(ctx.settings, self._base(ctx))
            ]
        return [(label, p) for label, p in roots if p.is_dir()]

    def devices_algorithm(self, ctx: BackendContext, tech: str, reason: str = "") -> AlgorithmInfo:
        """The "devices" entry of the cell catalogue: one BAG cell per distinct transistor of the
        netlist, for other backends to place and route (`devices.py`). IHP only."""
        why = reason
        if not why and tech != "ihp":
            why = f"needs the IHP SG13G2 plugin (the design's process selects {TECHS[tech][1]})"
        return AlgorithmInfo(
            name=DEVICES_ALGORITHM,
            label="Split by Cells",
            description="BAG creates a separate layout instance for each transistor, sharing "
            "cell geometry between identical devices (IHP SG13G2; no template). Each instance "
            "has pins D, G and S, plus B when tapped. Place and route the library with a "
            "compatible router. "
            "The instances are unconnected. Supports transistors only (no resistors or "
            "capacitors), gate length 0.13 um.",
            options_schema={
                "type": "object",
                "properties": {
                    "snap_l": {
                        "type": "boolean",
                        "default": False,
                        "title": "Snap the gate length",
                        "description": "BAG's IHP plugin draws only l=0.13u. Off: a device with "
                        "another l is refused, naming it. On: it is drawn at 0.13u, the LVS "
                        "netlist uses the drawn l and every such device is a warning.",
                    },
                    "tap_side": {
                        "type": "string",
                        "enum": list(devmode.TAP_SIDE_VALUES),
                        "title": "Tap side",
                        "description": "Which side of the device the bulk tap is on: left or "
                        "right (one tap column), both (two). Unset: the template's tap_side "
                        "parameter when the template parameters set one, else one column on "
                        "the right.",
                    },
                    "taps": {
                        "type": "string",
                        "enum": list(devmode.TAPS_MODES),
                        "default": devmode.DEFAULT_TAPS,
                        "title": "Bulk taps",
                        "description": "one: one tap column per cell (the default: smallest "
                        "cell that still ties the bulk; wide devices get both). both: taps on "
                        "both sides. none: no tap, the bulk must come from neighbouring cells "
                        "(warning).",
                    },
                },
                "x-request": {"mode": DEVICES_MODE},
            },
            default=False,
            available=not why,
            reason=why,
        )

    def rows_algorithm(self, ctx: BackendContext, tech: str, reason: str = "") -> AlgorithmInfo:
        """The "rows" entry of the cell catalogue: one BAG cell per device row of a template, for
        other backends to place and route (`rows.py`). IHP only; the template picker stays
        visible next to the mode (`x-needs-template`)."""
        why = reason
        if not why and tech != "ihp":
            why = f"needs the IHP SG13G2 plugin (the design's process selects {TECHS[tech][1]})"
        props = self.devices_algorithm(ctx, tech).options_schema["properties"]
        taps, tap_side = props["taps"], props["tap_side"]
        return AlgorithmInfo(
            name=ROWS_ALGORITHM,
            label="Split by Device Rows",
            description="BAG draws every device row of the template as a cell of its own: the "
            "row's devices as the template places them, its taps and supply rail and the wiring "
            "of the nets that stay inside the row. The nets that connect outside the row are "
            "pins. The rows are not placed or connected to each other: place and route them "
            "with AICL, native or MAGICAL against the full netlist. The sizes come from the "
            "design's netlist (From template); the template must define its rows (`rows` in its "
            "specs file; the bundled aicdo_bag_analog templates do).",
            options_schema={
                "type": "object",
                "properties": {"tap_side": tap_side, "taps": taps},
                "x-request": {"mode": ROWS_MODE},
                "x-needs-template": True,
            },
            default=False,
            available=not why,
            reason=why,
        )

    async def algorithms(self, kind: str, ctx: BackendContext) -> list[AlgorithmInfo]:
        """Cell generators: every spec under the BAG workspace (layout-capable ones are usable)
        and the "devices" mode (one cell per device, for other backends)."""
        if kind != "cell":
            return []
        home = self.bag_home(ctx)
        if not (home / "run_bag.sh").is_file():
            hint = install_hint(home, ctx.settings)
            return [
                AlgorithmInfo(
                    name="template",
                    label="BAG template",
                    available=False,
                    reason=hint,
                    description="BAG creates cells from a template, not from the netlist.",
                ),
                self.devices_algorithm(ctx, DEFAULT_TECH, hint),
                self.rows_algorithm(ctx, DEFAULT_TECH, hint),
            ]
        out: list[AlgorithmInfo] = []
        try:
            tech = self.tech(ctx)
        except BagError:
            tech = DEFAULT_TECH
        ws = ws_dir(home, tech)
        for t in self.scan(ctx, tech):
            out.append(
                AlgorithmInfo(
                    name=t.name,
                    options_schema={
                        "type": "object",
                        "properties": {},
                        "x-request": {"specs_file": str(ws / t.name)},
                    },
                    label=f"{t.package}/{t.label}" if t.package else t.label,
                    description="BAG creates the cell from this template (a generator spec), "
                    "not from the design's netlist. " + t.description,
                    default=False,
                    available=not t.schematic_only,
                    reason="schematic-only generator: no layout class" if t.schematic_only else "",
                )
            )
        if not out:
            # never an empty template list: the picker then says why there is nothing to pick
            out = [
                AlgorithmInfo(
                    name="template",
                    label="BAG template",
                    available=False,
                    reason=f"no generator specs found under {ws / TEMPLATE_GLOB}"
                    + ("" if ws.is_dir() else f" (workspace {ws.name}/ is not installed)"),
                    description="BAG creates cells from a template, not from the netlist.",
                )
            ]
        pick = next((a for a in out if a.available and "inv" in a.name.lower()), None)
        pick = pick or next((a for a in out if a.available), None)
        if pick is not None:
            pick.default = True
        ws_why = "" if ws.is_dir() else workspace_hint(home, tech)
        return [
            *out,
            self.devices_algorithm(ctx, tech, ws_why),
            self.rows_algorithm(ctx, tech, ws_why),
        ]

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        home = self.bag_home(ctx)
        py = home / "env" / "bin" / "python"
        wrapper = home / "run_bag.sh"
        details: dict[str, Any] = {
            "bag_home": str(home),
            "python": str(py),
            "techs": [k for k in TECHS if ws_dir(home, k).is_dir()],
        }
        if not wrapper.is_file():
            details["reason"] = install_hint(home, ctx.settings)
            return ProbeResult(available=False, details=details, reason=details["reason"])
        if not py.is_file():
            details["reason"] = f"BAG env not built: no {py}; run scripts/bag/install.sh"
            return ProbeResult(available=False, details=details, reason=details["reason"])
        if not (home / "ws").is_dir():
            details["reason"] = workspace_hint(home, DEFAULT_TECH)
            return ProbeResult(available=False, details=details, reason=details["reason"])
        log = Path(ctx.run_dir) / "probe.log"
        res = await run_tool(
            [str(wrapper), "-c", "import bag; print('BAGOK', getattr(bag, '__version__', ''))"],
            cwd=ctx.run_dir if Path(ctx.run_dir).is_dir() else None,
            timeout=120.0,
            log_path=log,
        )
        text = log.read_text(errors="replace") if log.exists() else ""
        m = re.search(r"BAGOK\s*(\S*)", text)
        if res.ok and m:
            return ProbeResult(available=True, version=m.group(1) or None, details=details)
        details["error"] = res.error or text.strip()[-300:]
        return ProbeResult(available=False, details=details, reason=details["reason"])

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op not in _SUPPORTED:
            raise UnsupportedOperation(self.name, op)
        try:
            if op == "generator.list_templates" and isinstance(request, ListTemplatesRequest):
                return self._list(request, ctx)
            if op == "generator.generate" and isinstance(request, GenerateRequest):
                return await self._generate(request, ctx)
            if op == "netlist.from_template" and isinstance(request, NetlistFromTemplateRequest):
                return await self._netlist_from_template(request, ctx)
            if op == "layout.create_from_netlist" and isinstance(request, CreateFromNetlistRequest):
                return await self._create_layout(request, ctx)
        except (
            BagError, OSError, yaml.YAMLError, devmode.DevicesError, LibraryBuildError
        ) as exc:
            return OpResult(ok=False, messages=[f"bag {op} failed: {exc}", LAYERMAP_WARNING])
        raise UnsupportedOperation(self.name, op, "unexpected request type")

    def _list(self, req: ListTemplatesRequest, ctx: BackendContext) -> ListTemplatesResult:
        """The specs under the workspace of the PDK's plugin; with none, why (and how to fix it).

        Not ok when BAG or the workspace is not installed; ok with no templates when the
        workspace is there but holds no specs. Every answer says BAG is template-driven and that
        a specs file can be given by path.
        """
        home = self.bag_home(ctx)

        def answer(
            ok: bool, msg: str, templates: list[TemplateInfo] | None = None
        ) -> ListTemplatesResult:
            return ListTemplatesResult(
                ok=ok,
                messages=[msg],
                templates=templates or [],
                template_driven=True,
                template_files=list(TEMPLATE_FILES),
                user_template_dir=str(udir) if udir else "",
            )

        udir = runenv.user_dir(ctx.settings, self._base(ctx))

        try:
            tech = self.tech(ctx, req.pdk)
        except BagError as exc:
            return answer(False, str(exc))
        if not (home / "run_bag.sh").is_file():
            return answer(False, install_hint(home, ctx.settings))
        ws = ws_dir(home, tech)
        if not ws.is_dir():
            return answer(False, workspace_hint(home, tech))
        templates = self.scan(ctx, tech)
        if not templates:
            return answer(True, f"no generator specs found under {ws / TEMPLATE_GLOB}")
        msg = f"{len(templates)} templates ({TECHS[tech][1]}) under {ws}"
        labels = [t.label for t in templates]
        clashes = sorted({lb for lb in labels if labels.count(lb) > 1})
        if clashes:  # never silently shadowed: say it, and a bare label then refuses to resolve
            msg += (
                f"; WARNING: several templates share the name(s) {', '.join(clashes)} "
                "(use <package>/<name> or the file path; rename or delete the user copy)"
            )
        return answer(True, msg, templates)

    # ------------------------------------------------- user templates

    def _user_roots(self, ctx: BackendContext) -> tuple[Path, list[Path]]:
        """(the directory copies are saved to, every directory whose templates are the user's)."""
        base = self._base(ctx)
        udir = runenv.user_dir(ctx.settings, base)
        if udir is None:
            raise TemplatesUnsupported(
                "bag has no user templates directory (no user_template_dir in its settings)"
            )
        return udir, [udir, *runenv.user_template_dirs(ctx.settings, base)]

    def _tech(self, ctx: BackendContext) -> str:
        try:
            return self.tech(ctx)
        except BagError as exc:
            raise TemplateError(str(exc)) from None

    def _listed(self, ctx: BackendContext, tech: str, ref: str) -> TemplateInfo:
        for t in self.scan(ctx, tech):
            if ref in (t.name, t.path):
                return t
        raise UnknownTemplate(f"unknown bag template {ref!r} (not in the template list)")

    def save_template(
        self,
        ctx: BackendContext,
        source: str,
        name: str | None,
        params: dict[str, Any] | None,
    ) -> TemplateInfo:
        """Save a user template: a copy `<user dir>/<name>/gen.yaml` of the listed `source`
        (its whole directory when it is a `<dir>/gen.yaml` spec, so sibling files come along)
        with `params` merged into its `params` as the new defaults; or, with no `name`, `params`
        written into the user template `source` itself. A copy drops `default` and `aliases` (they
        belong to the original), says `copied_from` and the tech plugin it was saved for.
        Comments of the YAML are not kept."""
        udir, user_dirs = self._user_roots(ctx)
        tech = self._tech(ctx)
        src = self._listed(ctx, tech, source)
        src_path = Path(src.path)
        if name is None:
            if src.source != "user":
                raise TemplateReadOnly(
                    f"template {src.package}/{src.label} is bundled and read-only: "
                    "save it under a new name instead"
                )
            target = contained(src_path, user_dirs)
            specs = load_specs(target)
            self._merge_params(specs, params)
            self._write_specs(target, specs)
            return self._listed(ctx, tech, str(target))
        validate_name(name)
        for t in self.scan(ctx, tech):
            if name == t.label or name in t.aliases:
                raise TemplateExists(
                    f"a template named {name!r} already exists ({t.source}: "
                    f"{t.package}/{t.label}); pick another name"
                )
        target_dir = contained(udir / name, [udir])
        if target_dir.exists():
            raise TemplateExists(f"{target_dir} already exists; pick another name")
        specs = load_specs(src_path)
        roots = [r for r in runenv.template_dirs(ctx.settings, tech, self._base(ctx))]
        try:
            if src_path.name == "gen.yaml" and src_path.parent.resolve() not in roots:
                shutil.copytree(
                    src_path.parent, target_dir, ignore=shutil.ignore_patterns("__pycache__")
                )
            else:
                target_dir.mkdir(parents=True)
            for k in ("default", "aliases"):
                specs.pop(k, None)
            specs["copied_from"] = f"{src.package}/{src.label}" if src.package else src.label
            specs["aicdo_tech"] = tech
            self._merge_params(specs, params)
            self._write_specs(target_dir / "gen.yaml", specs)
        except BaseException:
            shutil.rmtree(target_dir, ignore_errors=True)  # no half-written template stays
            raise
        return self._listed(ctx, tech, str(target_dir / "gen.yaml"))

    @staticmethod
    def _merge_params(specs: dict[str, Any], params: dict[str, Any] | None) -> None:
        if params is None:
            return
        base = specs.get("params")
        specs["params"] = deep_merge(base if isinstance(base, dict) else {}, params)

    @staticmethod
    def _write_specs(path: Path, specs: dict[str, Any]) -> None:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(dump_specs(specs))
        tmp.replace(path)  # a crash leaves the old file, never a half-written one

    def delete_template(self, ctx: BackendContext, template: str) -> None:
        """Delete a user template: its directory when it is `<dir>/gen.yaml` in a subdirectory of
        a user templates directory, else just the spec file."""
        _, user_dirs = self._user_roots(ctx)
        t = self._listed(ctx, self._tech(ctx), template)
        if t.source != "user":
            raise TemplateReadOnly(f"template {t.package}/{t.label} is bundled and read-only")
        path = contained(Path(t.path), user_dirs)
        roots = [d.resolve() for d in user_dirs]
        if path.name == "gen.yaml" and path.parent not in roots:
            shutil.rmtree(path.parent)
        else:
            path.unlink()

    async def _generate(self, req: GenerateRequest, ctx: BackendContext) -> OpResult:
        home = self.bag_home(ctx)
        if not (home / "run_bag.sh").is_file():
            raise BagError(f"run_bag.sh not found under {home}")
        tech = self.tech(ctx, req.spec.pdk)
        self.check_tech_installed(home, tech)
        msgs = [LAYERMAP_WARNING if tech == "sky130" else IHP_LAYERMAP_NOTE]
        if "lef" in req.outputs:
            msgs.append("LEF output unsupported by the bag backend (needs Cadence abstract)")
        if "oasis" in req.outputs or "def" in req.outputs:
            msgs.append("only gds and spice (CDL) outputs are produced")
        base: dict[str, Any] | None = None
        template = req.template
        # `template` and `options.specs_file` both take what Cell creation takes: a specs file
        # (path), a picker label, a former name (alias) or a class name
        sf = req.options.get("specs_file") or None
        ref = str(sf or template or "")
        if ref:
            renamed = self.renamed_warning(ctx, tech, ref)
            if renamed:
                msgs.append(renamed)
            ref = self.resolve_ref(ctx, tech, ref)
            sf, template = (ref, None) if ref.endswith(tuple(TEMPLATE_FILES)) else (None, ref)
        if sf:
            p = Path(str(sf))
            if not p.is_absolute():
                p = ws_dir(home, tech) / p
            if not p.is_file():
                raise BagError(f"specs_file not found: {p}")
            base = load_specs(p)
        cell = req.spec.name
        run_dir = Path(ctx.run_dir).resolve()
        out_root = run_dir / "bag_out"
        # a fresh output dir: a failed run must not pick up the files of an earlier one
        shutil.rmtree(out_root, ignore_errors=True)
        out_root.mkdir(parents=True, exist_ok=True)
        lib = str(req.options.get("impl_lib") or default_impl_lib(cell))
        specs = build_specs(template, req.params, cell, lib, out_root, base)
        specs_path = run_dir / "bag_specs.yaml"
        specs_path.write_text(dump_specs(specs))
        log_path = run_dir / "bag_gen.log"
        ctx.progress(0.05, "bag gen_cell")
        res = await run_tool(
            self.argv(home, specs_path, tech=tech),
            cwd=run_dir,
            env=self.env(ctx),
            timeout=float(ctx.settings.get("timeout", _DEFAULT_TIMEOUT)),
            log_path=log_path,
            cancel_event=ctx.cancel_event,
        )
        log = log_path.read_text(errors="replace") if log_path.exists() else ""
        if res.cancelled:
            raise BagError("bag cancelled")
        if res.timed_out:
            raise BagError("bag timed out")
        if res.error:
            raise BagError(res.error)
        gds = out_root / f"{cell}.gds"
        cdl = out_root / f"{cell}.cdl"
        artifacts: list[Artifact] = []
        if gds.is_file():
            artifacts.append(
                Artifact(kind=ArtifactKind.GDS, path=str(gds), metadata={"cell": cell})
            )
        if cdl.is_file():
            artifacts.append(
                Artifact(kind=ArtifactKind.CDL, path=str(cdl), metadata={"cell": cell})
            )
        if specs_path.is_file():
            artifacts.append(Artifact(kind=ArtifactKind.OTHER, path=str(specs_path),
                                      metadata={"format": "yaml"}))  # fmt: skip
        artifacts.append(Artifact(kind=ArtifactKind.LOG, path=str(log_path)))
        ok = True
        if res.returncode != 0:
            ok = False
            tail = " | ".join(log.strip().splitlines()[-5:])
            msgs.insert(0, f"bag gen_cell exited with {res.returncode}: {tail}")
        elif not gds.is_file() and not cdl.is_file():
            ok = False
            msgs.insert(0, f"bag finished but wrote no GDS or CDL under {out_root}")
        elif not gds.is_file():
            msgs.append("no GDS written (schematic-only generator)")
        if ok:
            msgs.insert(
                0,
                f"generated {cell} ({', '.join(a.path.rsplit('.', 1)[-1] for a in artifacts[:2])})",
            )
        missing = [
            o
            for o in req.outputs
            if o in _OUTPUT_EXT and not (out_root / f"{cell}{_OUTPUT_EXT[o]}").is_file()
        ]
        if ok and missing:
            msgs.append(f"requested outputs not produced: {', '.join(missing)}")
        ctx.progress(1.0, "done")
        return OpResult(ok=ok, messages=msgs, artifacts=artifacts)

    # ------------------------------------------------------- template ops

    def _prepare(
        self,
        home: Path,
        template: str | None,
        params: dict[str, Any],
        cell: str,
        options: dict[str, Any],
        run_dir: Path,
        tech: str = DEFAULT_TECH,
    ) -> tuple[Path, Path]:
        """Write bag_specs.yaml for a template run; returns (specs path, output root)."""
        if not (home / "run_bag.sh").is_file():
            raise BagError(f"run_bag.sh not found under {home}")
        self.check_tech_installed(home, tech)
        base: dict[str, Any] | None = None
        sf = options.get("specs_file")
        if sf:
            p = Path(str(sf))
            if not p.is_absolute():
                p = ws_dir(home, tech) / p
            if not p.is_file():
                raise BagError(f"specs_file not found: {p}")
            base = load_specs(p)
        out_root = run_dir / "bag_out"
        # a fresh output dir: a failed run must not pick up the files of an earlier one
        shutil.rmtree(out_root, ignore_errors=True)
        out_root.mkdir(parents=True, exist_ok=True)
        lib = str(options.get("impl_lib") or default_impl_lib(cell))
        specs = build_specs(template, params, cell, lib, out_root, base)
        specs_path = run_dir / "bag_specs.yaml"
        specs_path.write_text(dump_specs(specs))
        return specs_path, out_root

    async def _gen_cell(
        self, home: Path, specs_path: Path, flags: tuple[str, ...], run_dir: Path,
        ctx: BackendContext, log_name: str, tech: str = DEFAULT_TECH,
    ) -> tuple[int, str, Path]:  # fmt: skip
        """Run gen_cell.py; returns (returncode, log text, log path). Raises on tool errors."""
        log_path = run_dir / log_name
        res = await run_tool(
            self.argv(home, specs_path, flags, tech),
            cwd=run_dir,
            env=self.env(ctx),
            timeout=float(ctx.settings.get("timeout", _DEFAULT_TIMEOUT)),
            log_path=log_path,
            cancel_event=ctx.cancel_event,
        )
        log = log_path.read_text(errors="replace") if log_path.exists() else ""
        if res.cancelled:
            raise BagError("bag cancelled")
        if res.timed_out:
            raise BagError("bag timed out")
        if res.error:
            raise BagError(res.error)
        return (res.returncode or 0), log, log_path

    @staticmethod
    def _tail(log: str) -> str:
        return " | ".join(log.strip().splitlines()[-5:])

    async def _netlist_from_template(
        self, req: NetlistFromTemplateRequest, ctx: BackendContext
    ) -> OpResult:
        tech = self.tech(ctx, req.pdk)
        home = self.bag_home(ctx)
        renamed = self.renamed_warning(ctx, tech, req.template)
        template = self.resolve_ref(ctx, tech, req.template)
        cell = req.name or default_cell_name(template)
        run_dir = Path(ctx.run_dir).resolve()
        is_file = template.endswith((".yaml", ".yml"))
        opts: dict[str, Any] = dict(req.options)
        if is_file:
            opts.setdefault("specs_file", template)
        specs_path, out_root = self._prepare(
            home, None if is_file else template, req.params, cell, opts, run_dir, tech
        )
        ctx.progress(0.05, "bag gen_cell --no-layout")
        rc, log, log_path = await self._gen_cell(
            home, specs_path, ("--no-layout", "-raw"), run_dir, ctx, "bag_netlist.log", tech
        )
        cdl = out_root / f"{cell}.cdl"
        if not cdl.is_file():
            why = f"exited with {rc}: {self._tail(log)}" if rc else f"wrote no netlist at {cdl}"
            return OpResult(
                ok=False,
                messages=[f"bag gen_cell {why}"],
                artifacts=[Artifact(kind=ArtifactKind.LOG, path=str(log_path))],
            )
        names_note = SKY130_NAMES_NOTE if tech == "sky130" else IHP_NAMES_NOTE
        msgs = [f"netlist for {cell} from template {req.template}", names_note]
        if renamed:
            msgs.append(renamed)
        if rc != 0:
            msgs.append(f"bag exited with {rc} after writing the netlist; kept it")
        arts: list[Artifact] = []
        if req.standard_spice:
            try:
                files = write_standard(
                    cdl,
                    out_root / f"{cell}.sp",
                    pdk=PDK_NAMES[tech],
                    dialect=BAG_DIALECT,
                    original_to=cdl,
                )
            except ConvertError as exc:
                return OpResult(
                    ok=False,
                    messages=[
                        *msgs,
                        f"error: standard SPICE conversion failed: {exc}; the BAG netlist is "
                        f"{cdl} (standard_spice=false keeps it as the design netlist)",
                    ],
                    artifacts=[
                        Artifact(kind=ArtifactKind.CDL, path=str(cdl), metadata={"cell": cell}),
                        Artifact(kind=ArtifactKind.LOG, path=str(log_path)),
                    ],
                )
            res = files.result
            msgs.append(
                f"standard SPICE: {res.primitives} primitive devices of {res.pdk}, "
                f"{res.inlined} BAG wrapper instances inlined; the BAG CDL is kept as {cdl.name}"
            )
            msgs.extend(res.warnings)
            arts.extend([files.converted, files.original])
        elif req.format == "cdl":
            arts.append(Artifact(kind=ArtifactKind.CDL, path=str(cdl), metadata={"cell": cell}))
        else:
            sp = out_root / f"{cell}.sp"
            sp.write_text(cdl.read_text())
            arts.append(Artifact(kind=ArtifactKind.SPICE, path=str(sp), metadata={"cell": cell}))
            msgs.append("BAG writes CDL; the .sp file carries the same text")
        arts.append(Artifact(kind=ArtifactKind.LOG, path=str(log_path)))
        ctx.progress(1.0, "done")
        return OpResult(ok=True, messages=msgs, artifacts=arts)

    @staticmethod
    def _options_params(opts: dict[str, Any]) -> dict[str, Any]:
        """`options.params` (a JSON object as text) as a dict; empty when unset."""
        raw = opts.get("params")
        if raw in (None, ""):
            return {}
        if isinstance(raw, dict):
            return dict(raw)
        try:
            loaded = json.loads(str(raw))
        except json.JSONDecodeError as exc:
            raise BagError(f"options.params is not valid JSON: {exc}") from exc
        if not isinstance(loaded, dict):
            raise BagError("options.params must be a JSON object")
        return loaded

    def no_template_message(self, ctx: BackendContext, opts: dict[str, Any]) -> str:
        """Why a layout request without a template fails, naming the layout templates there are."""
        msg = (
            "bag cannot lay out an arbitrary netlist (BAG ignores the netlist and draws a "
            "parameterized template): give options.specs_file (a template, see "
            "generator.list_templates) or options.template (a BAG layout class), and "
            "options.params as a JSON object; or options.mode=devices to draw one BAG cell per "
            "device of the netlist, for other backends to place and route"
        )
        try:
            tech = self.tech(ctx, str(opts["pdk"]) if opts.get("pdk") else None)
            names = [t.name for t in self.scan(ctx, tech) if not t.schematic_only]
        except (BagError, OSError):
            return msg
        if not names:
            return f"{msg}. No layout templates were found under {ws_dir(self.bag_home(ctx), tech)}"
        more = f" and {len(names) - 10} more" if len(names) > 10 else ""
        return f"{msg}. Layout templates: {', '.join(names[:10])}{more}"

    async def _create_layout(
        self, req: CreateFromNetlistRequest, ctx: BackendContext
    ) -> LayoutRefResult:
        tpl = req.options.get("template")
        opts: dict[str, Any] = dict(req.options)
        if str(opts.get("mode") or "") == DEVICES_MODE:
            return await self._create_devices(req, ctx, opts)
        if str(opts.get("mode") or "") == ROWS_MODE:
            return await self._create_rows(req, ctx, opts)
        if opts.get("mode"):
            raise BagError(
                f"unknown options.mode {opts['mode']!r} (the modes are {DEVICES_MODE!r} and "
                f"{ROWS_MODE!r})"
            )
        if not tpl and not opts.get("specs_file"):
            return LayoutRefResult(ok=False, messages=[self.no_template_message(ctx, opts)])
        params = self._options_params(opts)
        home = self.bag_home(ctx)
        tech = self.tech(ctx, str(opts["pdk"]) if opts.get("pdk") else None)
        cell = req.name
        run_dir = Path(ctx.run_dir).resolve()
        renamed = None
        if opts.get("specs_file"):
            renamed = self.renamed_warning(ctx, tech, str(opts["specs_file"]))
            opts["specs_file"] = self.resolve_ref(ctx, tech, str(opts["specs_file"]))
        specs_path, out_root = self._prepare(
            home, str(tpl) if tpl else None, params, cell, opts, run_dir, tech
        )
        ctx.progress(0.05, "bag gen_cell (layout)")
        rc, log, log_path = await self._gen_cell(
            home, specs_path, ("-raw",), run_dir, ctx, "bag_layout.log", tech
        )
        gds = out_root / f"{cell}.gds"
        arts = [Artifact(kind=ArtifactKind.LOG, path=str(log_path))]
        if not gds.is_file():
            why = f"exited with {rc}: {self._tail(log)}" if rc else f"wrote no GDS at {gds}"
            return LayoutRefResult(ok=False, messages=[f"bag gen_cell {why}"], artifacts=arts)
        arts.insert(0, Artifact(kind=ArtifactKind.GDS, path=str(gds), metadata={"cell": cell}))
        msgs = [
            f"laid out {cell} from template",
            LAYERMAP_WARNING if tech == "sky130" else IHP_LAYERMAP_NOTE,
        ]
        if renamed:
            msgs.append(renamed)
        if opts.get("netlist_origin") == "template-edited":
            msgs.append(
                "warning: the design netlist was edited after the Netlist stage made it from the "
                "template; this cell is drawn from the template, not from the edits (options.mode"
                f"={DEVICES_MODE} draws the current netlist)"
            )
        if rc != 0:
            msgs.append(f"bag exited with {rc} after writing the GDS; kept it")
        if req.netlist_path or req.netlist_text:
            msgs.append("the netlist argument is not used: the layout comes from the template")
        ref = LayoutRef(kind="gds", path=str(gds), cell=cell, backend=self.name)
        ctx.progress(1.0, "done")
        return LayoutRefResult(ok=True, messages=msgs, artifacts=arts, layout=ref)

    # ------------------------------------------------------- devices mode

    def _tech_model(self, ctx: BackendContext, pdk: str) -> Tech:
        """The tech (layers, GDS numbers) of the design PDK, for the library's problem."""
        root = ctx.pdk_roots.get(pdk) or ctx.pdk_root
        if not root:
            raise BagError(f"bag devices mode needs the root of the PDK {pdk} (pdk_root)")
        try:
            return tech_from_pdk(load_pdk(pdk, root, ctx.pdk_roots), Path(root).expanduser())
        except (TechError, FileNotFoundError, ValueError) as exc:
            raise BagError(f"cannot build the tech of {pdk}: {exc}") from exc

    async def _draw_cells(
        self,
        items: list[tuple[str, dict[str, Any], str]],
        run: Path,
        ctx: BackendContext,
        home: Path,
        tech_key: str,
        tech: Tech,
    ) -> dict[str, devmode.CellExtent]:
        """Run BAG once per cell (`(block, gen_cell specs, what it draws)`, the specs' root_dir
        is `run/bag/<block>/out`) and read back how far each cell's shapes stay from its box."""
        extents: dict[str, devmode.CellExtent] = {}
        n = len(items)
        for i, (block, specs, what) in enumerate(items):
            ctx.progress(0.05 + 0.85 * i / n, f"bag cell {block} ({i + 1}/{n})")
            work = run / "bag" / block
            (work / "out").mkdir(parents=True, exist_ok=True)
            specs_path = work / "bag_specs.yaml"
            specs_path.write_text(dump_specs(specs))
            rc, log, _ = await self._gen_cell(
                home, specs_path, ("-raw",), work, ctx, "bag_layout.log", tech_key
            )
            gds = work / "out" / f"{block}.gds"
            if not gds.is_file():
                why = f"exited with {rc}: {self._tail(log)}" if rc else f"wrote no GDS at {gds}"
                raise BagError(f"cell {block} for {what}: bag gen_cell {why}")
            box = work / "out" / f"{block}.box.json"
            extents[block] = devmode.cell_extent(gds, block, box, tech)
        return extents

    async def _create_devices(
        self, req: CreateFromNetlistRequest, ctx: BackendContext, opts: dict[str, Any]
    ) -> LayoutRefResult:
        """Devices mode: one BAG cell per distinct transistor of the netlist, written as a device
        library (`backends/bag/devices.py`); `LayoutRef.device_lib` names it, a preview shows the
        cells side by side."""
        tech_key = self.tech(ctx, str(opts["pdk"]) if opts.get("pdk") else None)
        pdk = PDK_NAMES[tech_key]
        home = self.bag_home(ctx)
        if not (home / "run_bag.sh").is_file():
            raise BagError(f"run_bag.sh not found under {home}")
        self.check_tech_installed(home, tech_key)
        if req.netlist_text is not None:
            text = req.netlist_text
        else:
            path = Path(str(req.netlist_path))
            if not path.is_file():
                raise BagError(f"netlist_path not found: {path}")
            text = path.read_text(errors="replace")
        snap_l = str(opts.get("snap_l", "")).lower() in ("1", "true", "yes", "on")
        taps, tap_side, widen = devmode.resolve_taps(
            opts.get("taps"), opts.get("tap_side") or self._options_params(opts).get("tap_side")
        )
        plan = devmode.plan_devices(
            text, pdk, top=req.top, snap_l=snap_l, taps=taps, tap_side=tap_side,
            widen_taps=widen,
        )  # fmt: skip
        tech = self._tech_model(ctx, pdk)
        run = Path(req.out_dir) if req.out_dir else Path(ctx.run_dir) / "devices"
        run = run.resolve()
        shutil.rmtree(run, ignore_errors=True)
        run.mkdir(parents=True, exist_ok=True)
        cells: dict[str, devmode.CellGeometry] = {}
        extents = await self._draw_cells(
            [
                (
                    g.block,
                    devmode.cell_specs(
                        g, run / "bag" / g.block / "out", devmode.impl_lib_for(g.block)
                    ),
                    f"{', '.join(inst.name for inst in g.instances)} ({g.model}, "
                    f"w={g.w_units * 5} nm x {g.ng} fingers, l={g.l_nm} nm)",
                )
                for g in plan.groups.values()
            ],
            run, ctx, home, tech_key, tech,
        )  # fmt: skip
        margins = devmode.derive_margins(extents, pdk)
        for g in plan.groups.values():
            work = run / "bag" / g.block
            mx, my = margins[g.block]
            cells[g.block] = devmode.read_cell(
                work / "out" / f"{g.block}.gds", g.block, tech, run / "cells" / f"{g.block}.gds",
                work / "out" / f"{g.block}.box.json",
                (tech.to_dbu(mx / 1000), tech.to_dbu(my / 1000)),
                pin_names=tuple(g.pins),
            )  # fmt: skip
        lvs_text = plan.lvs_text(devmode.device_cards(pdk))
        lib, lib_msgs = devmode.write_library(
            plan, cells, run, pdk=pdk, tech=tech, lvs_text=lvs_text
        )
        total = lib.instance_count
        msgs = [
            f"bag devices: {total} separate instances using {len(plan.groups)} BAG cell masters; "
            f"run dir {run}",
            *plan.warnings,
            *[
                f"cell {g.block}: {g.model} w={g.w_units * 5 * g.ng} nm ({g.ng} x {g.w_units * 5}"
                f" nm) l={g.l_nm} nm, {len(g.instances)} instance(s): "
                + ", ".join(inst.name for inst in g.instances)
                for g in plan.groups.values()
            ],
            *[
                f"cell {g.block}: box {cells[g.block].width / 1000:g} x "
                f"{cells[g.block].height / 1000:g} um (BAG's {extents[g.block].width / 1000:g} x "
                f"{extents[g.block].height / 1000:g} um plus a margin of {margins[g.block][0]} / "
                f"{margins[g.block][1]} nm in x / y per side), taps {g.taps}"
                for g in plan.groups.values()
            ],
            *lib_msgs,
            f"device library: {total} instance(s) of {len(lib.devices)} device cell(s), producer "
            "bag. The cells are standalone transistors with pins D, G and S, plus B when tapped. "
            "For the full circuit, place and route them with another backend that supports "
            "these pins. "
            "The cell preview alone does not match the circuit netlist in LVS.",
        ]
        if req.netlist_path and opts.get("template"):
            msgs.append("options.template is ignored in devices mode")
        preview = run / "devices_preview.gds"
        if lib.preview and preview.is_file():
            ref = LayoutRef(
                kind="gds", path=str(preview), cell=f"{plan.cell}_devices", backend=self.name,
                device_lib=str(run / "device_lib.json"),
            )  # fmt: skip
        else:
            ref = LayoutRef(
                kind="gds", path=str(run / "devices.gds"), backend=self.name,
                device_lib=str(run / "device_lib.json"),
            )  # fmt: skip
        arts = [
            Artifact(
                kind=ArtifactKind.OTHER, path=str(run / "device_lib.json"),
                metadata={"format": "json", "what": "device_library"},
            ),
            Artifact(kind=ArtifactKind.OTHER, path=str(run / "problem.json"),
                     metadata={"format": "json"}),  # fmt: skip
            Artifact(kind=ArtifactKind.SPICE, path=str(run / "netlist_lvs.sp"),
                     metadata={"what": "lvs netlist"}),  # fmt: skip
            Artifact(kind=ArtifactKind.GDS, path=str(run / "devices.gds"),
                     metadata={"cell": "devices"}),  # fmt: skip
        ]
        if ref.path == str(preview):
            arts.append(
                Artifact(kind=ArtifactKind.GDS, path=str(preview),
                         metadata={"cell": f"{plan.cell}_devices"})
            )  # fmt: skip
        ctx.progress(1.0, "done")
        return LayoutRefResult(ok=True, messages=msgs, artifacts=arts, layout=ref)

    async def _rows_template_netlist(
        self, ctx: BackendContext, req: CreateFromNetlistRequest, tech_key: str, ref: str,
        params: dict[str, Any], pdk: str, design_text: str | None, msgs: list[str],
    ) -> str:  # fmt: skip
        """The standard SPICE of the template run with `params` (BAG's netlist generation through
        the converter, as netlist.from_template), appended to `msgs` with the warnings for what
        differs from the design netlist `design_text` (when there is one).

        Rationale: the row cells are drawn from this netlist, so it is the one the library's LVS
        netlist describes; comparing the layout against the design netlist would fail by
        construction wherever the two differ, and silently using the design netlist for the sizes
        would ignore the parameters. The differences are warned, so a design netlist that is out
        of step with the parameters is visible, not hidden."""
        work = Path(ctx.run_dir).resolve() / "rows_template"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)
        sub = dataclasses.replace(ctx, run_dir=work)
        nreq = NetlistFromTemplateRequest(
            template=ref, params=params, name=req.name or None,
            pdk=str(req.options["pdk"]) if req.options.get("pdk") else None,
        )  # fmt: skip
        res = await self._netlist_from_template(nreq, sub)
        conv = next(
            (
                a for a in res.artifacts
                if a.kind == ArtifactKind.SPICE and (a.metadata or {}).get("role") == "standard"
            ),
            None,
        )  # fmt: skip
        if not res.ok or conv is None:
            raise BagError(
                "the template with options.params gave no netlist: " + "; ".join(res.messages)
            )
        text = Path(conv.path).read_text()
        msgs.append(
            f"template parameters {json.dumps(params, sort_keys=True)}: netlist regenerated from "
            "the template (BAG netlist generation, converted to standard SPICE); the row cells "
            "follow it"
        )
        if design_text is not None:
            _, mine = devmode.convert_circuit(design_text, pdk, req.top)
            _, theirs = devmode.convert_circuit(text, pdk, None)
            msgs.extend(rowmode.difference_warnings(rowmode.netlist_differences(mine, theirs)))
        else:
            msgs.append("no design netlist given: nothing to compare the regenerated one with")
        return text

    async def _create_rows(
        self, req: CreateFromNetlistRequest, ctx: BackendContext, opts: dict[str, Any]
    ) -> LayoutRefResult:
        """Rows mode: one BAG cell per device row of a template (`backends/bag/rows.py`), written
        as a device library with one multi-device entry per row. The sizes and nets come from the
        design's netlist (the Netlist stage), or, with `options.params`, from the template run with
        those parameters (differences from the design netlist are warned); the template's specs
        file gives the partition."""
        tech_key = self.tech(ctx, str(opts["pdk"]) if opts.get("pdk") else None)
        pdk = PDK_NAMES[tech_key]
        home = self.bag_home(ctx)
        if not (home / "run_bag.sh").is_file():
            raise BagError(f"run_bag.sh not found under {home}")
        self.check_tech_installed(home, tech_key)
        ref = str(opts.get("specs_file") or "")
        if not ref:
            names = [t.label for t in self.scan(ctx, tech_key) if not t.schematic_only]
            raise BagError(
                "options.mode=rows needs options.specs_file: the template whose rows are drawn "
                "(a template name or a specs file; it must have a `rows` section). "
                "The Netlist stage supplies it when the design netlist was made by From template; "
                "otherwise pick one"
                + (f". Templates: {', '.join(names[:12])}" if names else "")
            )
        renamed = self.renamed_warning(ctx, tech_key, ref)
        ref = self.resolve_ref(ctx, tech_key, ref)
        spec_path = Path(ref)
        if not spec_path.is_absolute():
            spec_path = ws_dir(home, tech_key) / spec_path
        if not spec_path.is_file():
            raise BagError(f"specs_file not found: {spec_path}")
        specs = load_specs(spec_path)
        named = spec_path.parent if spec_path.name == "gen.yaml" else spec_path
        origin = f"template {named.stem}"
        partition = rowmode.load_partition(specs, origin)
        params = self._options_params(opts)
        prov = str(opts.get("netlist_origin") or "")  # set by the stage planner (core)
        design_text: str | None = None
        if req.netlist_text is not None:
            design_text = req.netlist_text
        elif req.netlist_path:
            path = Path(str(req.netlist_path))
            if not path.is_file():
                raise BagError(f"netlist_path not found: {path}")
            design_text = path.read_text(errors="replace")
        elif not params:
            raise BagError(
                "options.mode=rows reads the template's netlist (run From template first)"
            )
        snap_l = str(opts.get("snap_l", "")).lower() in ("1", "true", "yes", "on")
        taps, tap_side, widen = devmode.resolve_taps(
            opts.get("taps"), opts.get("tap_side") or params.get("tap_side")
        )
        msgs_pre: list[str] = [renamed] if renamed else []
        if prov:
            msgs_pre.append(
                f"template {named.stem}"
                + (f" with {len(params)} parameter(s)" if params else "")
                + ", as the Netlist stage made the design netlist (From template)"
            )
            if prov == "template-edited":
                msgs_pre.append(
                    "warning: the design netlist was edited after the Netlist stage made it from "
                    "the template; the rows follow the current design netlist with the template's "
                    "row partition (every device of the partition must be in the netlist, and "
                    "every netlist device in a row)"
                )
        if params and not prov:
            # the sizes come from the template run with these parameters, through the same path as
            # netlist.from_template (BAG netlist, converted to standard SPICE)
            text = await self._rows_template_netlist(
                ctx, req, tech_key, ref, params, pdk, design_text, msgs_pre
            )
            plan_top = None
        else:
            assert design_text is not None
            text, plan_top = design_text, req.top
        plan = rowmode.plan_rows(
            text, pdk, partition, top=plan_top, snap_l=snap_l, taps=taps,
            tap_side=tap_side, widen_taps=widen, origin=origin, cell=req.name or None,
            row_specs=rowmode.template_row_specs(specs),
        )  # fmt: skip
        tech = self._tech_model(ctx, pdk)
        run = Path(req.out_dir) if req.out_dir else Path(ctx.run_dir) / "rows"
        run = run.resolve()
        shutil.rmtree(run, ignore_errors=True)
        run.mkdir(parents=True, exist_ok=True)
        extents = await self._draw_cells(
            [
                (
                    r.block,
                    rowmode.row_cell_specs(
                        r, run / "bag" / r.block / "out", devmode.impl_lib_for(r.block)
                    ),
                    f"row {r.name} ({', '.join(x.name for x in r.devices)}; {r.polarity})",
                )
                for r in plan.rows
            ],
            run, ctx, home, tech_key, tech,
        )  # fmt: skip
        margins = devmode.derive_margins(extents, pdk)
        cells: dict[str, devmode.CellGeometry] = {}
        for r in plan.rows:
            work = run / "bag" / r.block
            mx, my = margins[r.block]
            cells[r.block] = devmode.read_cell(
                work / "out" / f"{r.block}.gds", r.block, tech, run / "cells" / f"{r.block}.gds",
                work / "out" / f"{r.block}.box.json",
                (tech.to_dbu(mx / 1000), tech.to_dbu(my / 1000)), pin_names=r.pins,
            )  # fmt: skip
        lvs_text = plan.lvs_text(devmode.device_cards(pdk))
        lib, lib_msgs = rowmode.write_row_library(
            plan, cells, run, pdk=pdk, tech=tech, lvs_text=lvs_text
        )
        msgs = [
            f"bag rows: {sum(len(r.devices) for r in plan.rows)} device(s) of {origin} drawn as "
            f"{len(plan.rows)} row cell(s); run dir {run}",
            *msgs_pre,
            *plan.warnings,
            *[
                f"row {r.name} ({r.block}): {r.polarity}, {len(r.devices)} device(s) "
                f"{', '.join(x.name for x in r.devices)} ({r.fingers} fingers), taps {r.taps}; "
                f"box {cells[r.block].width / 1000:g} x {cells[r.block].height / 1000:g} um; "
                f"pins {', '.join(r.pins)}; wired inside: "
                f"{', '.join(r.internal) if r.internal else 'no net'}"
                for r in plan.rows
            ],
            *lib_msgs,
            f"device library: {lib.instance_count} instance(s) of {len(lib.devices)} row "
            "cell(s), producer bag. The row cells are not placed relative to each other or "
            "connected: place and route them with another backend (AICL, native, MAGICAL); "
            + (
                "the LVS netlist (netlist_lvs.sp) is the template regenerated with "
                "options.params, the netlist the row cells are drawn from"
                if params and not prov
                else "the LVS netlist (netlist_lvs.sp) is the design netlist"
            ),
        ]
        preview = run / "devices_preview.gds"
        if lib.preview and preview.is_file():
            ref_out = LayoutRef(
                kind="gds", path=str(preview), cell=f"{plan.cell}_devices", backend=self.name,
                device_lib=str(run / "device_lib.json"),
            )  # fmt: skip
        else:
            ref_out = LayoutRef(
                kind="gds", path=str(run / "devices.gds"), backend=self.name,
                device_lib=str(run / "device_lib.json"),
            )  # fmt: skip
        arts = [
            Artifact(
                kind=ArtifactKind.OTHER, path=str(run / "device_lib.json"),
                metadata={"format": "json", "what": "device_library"},
            ),
            Artifact(kind=ArtifactKind.OTHER, path=str(run / "problem.json"),
                     metadata={"format": "json"}),  # fmt: skip
            Artifact(kind=ArtifactKind.SPICE, path=str(run / "netlist_lvs.sp"),
                     metadata={"what": "lvs netlist"}),  # fmt: skip
            Artifact(kind=ArtifactKind.GDS, path=str(run / "devices.gds"),
                     metadata={"cell": "devices"}),  # fmt: skip
        ]
        if ref_out.path == str(preview):
            arts.append(
                Artifact(kind=ArtifactKind.GDS, path=str(preview),
                         metadata={"cell": f"{plan.cell}_devices"})
            )  # fmt: skip
        ctx.progress(1.0, "done")
        return LayoutRefResult(ok=True, messages=msgs, artifacts=arts, layout=ref_out)
