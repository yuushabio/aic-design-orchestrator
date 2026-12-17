"""ALIGN backend: netlist + constraints -> analog layout (GDS/LEF) via schematic2layout.py.

ALIGN ships only mock PDKs (FinFET14nm, Bulk45nm, Bulk65nm, Nonuniform); open PDKs are NOT
supported out of the box, except the two in-repo forks (`pdks/IHP_SG13G2/`, `pdks/SKY130A/`,
see `ihp.py`). Otherwise a netlist must use the device model names of the selected ALIGN PDK
(see that PDK's models.sp, e.g. nmos_rvt/pmos_rvt or n/p).
"""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from aicdo.backends.align import constraints as cmap
from aicdo.backends.align import ihp, library, mapping, postprocess, requantize, tooling, topology
from aicdo.backends.align import placement as align_placement
from aicdo.backends.base import (
    AlgorithmInfo,
    Backend,
    BackendContext,
    CapabilityInfo,
    ProbeResult,
    UnsupportedOperation,
)
from aicdo.core.binaries import Located, expand_path, locate_binary
from aicdo.core.runner import probe_version_detail, run_tool
from aicdo.ir import modelmap
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.cellspec import (
    CellSpec,
    Constraints,
    PlacementStyle,
    matching_group_notes,
)
from aicdo.ir.flatten import FlattenError, multiplied_calls
from aicdo.ir.flatten import library as subckt_library
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import Netlist, parse_spice, write_spice
from aicdo.ir.physical import TechError, tech_from_pdk
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    GenerateRequest,
    ImportGdsRequest,
    ImportGdsResult,
    LayoutCheckRequest,
    LayoutCheckResult,
    LayoutRefResult,
    ListTemplatesRequest,
    ListTemplatesResult,
    NetlistAnalyzeRequest,
    NetlistAnalyzeResult,
    PlaceRequest,
    RouteRequest,
    TemplateInfo,
)
from aicdo.pdks.model import load_pdk
from aicdo.pdks.names import IHP, SKY130

_SUPPORTED = [
    "generator.generate",
    "generator.list_templates",
    "layout.create_from_netlist",
    "layout.place",
    "layout.route",
    "layout.check",
    "layout.import_gds",
    "netlist.analyze",
]
#: matching-group styles ALIGN takes (GroupBlocks, with the cc / id generator pattern)
_GROUP_STYLES = (
    PlacementStyle.NONE,
    PlacementStyle.COMMON_CENTROID,
    PlacementStyle.INTERDIGITATED,
)
_RUN_META = "aicdo_align_run.json"  # top/pdk/options of a staged run, next to netlist/ and work/
_DEFAULT_TIMEOUT = 1800.0
_FALLBACK_PDK = "Bulk65nm_Mock_PDK"  # for runs that only need generic models
_TOOLS = Path.home() / "Workspace" / "tools" / "align"


def _interpreter_hint(script: str, output: str) -> str:
    """Explain a `ModuleNotFoundError` from the script: its shebang interpreter lacks `align`."""
    m = re.search(r"ModuleNotFoundError: (.+)", output)
    m = m or re.search(r"(No module named .+)", output)
    if not m:
        return ""
    shebang = ""
    try:
        with open(script, "rb") as f:
            first = f.readline(512).decode(errors="replace").strip()
        if first.startswith("#!"):
            shebang = first[2:].strip()
    except OSError:
        pass
    where = f"its interpreter {shebang!r}" if shebang else "its interpreter"
    return (
        f"{script} exists but {where} cannot import ALIGN (ModuleNotFoundError: "
        f"{m.group(1).strip()}). Install ALIGN into that environment (pip install -e <ALIGN>), or "
        "set [backends.align] binary to the schematic2layout.py of the venv with ALIGN."
    )


_FALLBACK_BINARIES = [
    str(_TOOLS / "venv" / "bin" / "schematic2layout.py"),
    str(tooling.TOOLS_HOME / "general" / "bin" / "schematic2layout.py"),
]

# Option/param key -> (CLI flag, kind). kind "flag" = boolean switch, else a value.
_FLAGS: dict[str, tuple[str, str]] = {
    "variants": ("-n", "value"),
    "effort": ("-e", "value"),
    "flatten": ("-flat", "value"),
    "seed": ("--seed", "value"),
    "ilp_solver": ("--ilp_solver", "value"),
    "placer": ("--placer", "value"),
    "router": ("--router", "value"),
    "router_mode": ("--router_mode", "value"),
    "nroutings": ("--nroutings", "value"),
    "scale": ("--scale", "value"),
    "placer_sa_iterations": ("--placer_sa_iterations", "value"),
    "placer_ilp_runtime": ("--placer_ilp_runtime", "value"),
    "lambda_coeff": ("--lambda_coeff", "value"),
    "skip_gds": ("--skipGDS", "flag"),
    "place_using_ilp": ("--place_using_ilp", "flag"),
    "select_in_ilp": ("--select_in_ILP", "flag"),
    "use_analytical_placer": ("--use_analytical_placer", "flag"),
    "pdn": ("-pdn", "flag"),
    "extract": ("-x", "flag"),
    "blackbox_dir": ("--blackbox_dir", "value"),
}
_CONTROL_KEYS = {"pdk_dir", "power_ports", "ground_ports", "timeout"}
_OUTPUT_EXT = {"gds": ("gds", ArtifactKind.GDS), "lef": ("lef", ArtifactKind.LEF)}
_PDK_ALIASES = {
    "finfet": "FinFET14nm_Mock_PDK",
    "finfet14": "FinFET14nm_Mock_PDK",
    "finfet14nm": "FinFET14nm_Mock_PDK",
    "bulk45": "Bulk45nm_Mock_PDK",
    "bulk45nm": "Bulk45nm_Mock_PDK",
    "bulk65": "Bulk65nm_Mock_PDK",
    "bulk65nm": "Bulk65nm_Mock_PDK",
    "nonuniform": "Nonuniform_mock_pdk",
}


class AlignError(Exception):
    pass


def _device_models(pdk_dir: Path) -> Callable[[str], bool]:
    """Says whether an X call's model is a device (its `m` is the device's own multiplier): a
    model of the ALIGN PDK, of the IHP / sky130 device cards or of the mock-PDK mapping."""
    known = set(mapping.pdk_models(pdk_dir))
    pats: list[re.Pattern[str]] = [ihp._MODEL_RE]
    if (rules := ihp.rules_for_dir(pdk_dir)) is not None:
        pats.append(rules.model_re)
    for name in ("ihp-sg13g2", "sky130A"):
        try:
            desc = load_pdk(name)
        except (FileNotFoundError, ValueError):
            continue
        pats += [re.compile(c.models, re.IGNORECASE) for c in desc.device_cards]
        known |= {d.model.lower() for d in desc.devices}
    for d in modelmap.DIALECTS.values():
        known |= {d.nmos.lower(), d.pmos.lower(), *map(str.lower, d.nmos_aliases + d.pmos_aliases)}
    return lambda model: model.lower() in known or any(p.fullmatch(model) for p in pats)


def refuse_multiplied_calls(text: str, top: str, pdk_dir: Path) -> None:
    """Raise `AlignError` when a call reachable from `top` has an effective `m` above 1.

    ALIGN reads `m` on a device, but on a subcircuit call it drops it without a warning and lays
    out one copy. The one form it does apply is a block that declares `m` and passes it on bare
    (`m=m` on every line, also through nested blocks: ALIGN builds a primitive per value of `m`).
    A call of an abstract block (no definition in the netlist) is refused too. Nothing is
    rewritten: the netlist needs `m` separate calls on the same nets.
    """
    try:
        subs = subckt_library(text)
        if top.lower() not in subs:
            return
        calls = multiplied_calls(subs, top, _device_models(pdk_dir))
    except FlattenError as exc:
        raise AlignError(f"cannot read the multiplier m of a subcircuit call: {exc}") from None
    except Exception:  # an unparsable netlist is ALIGN's to report
        return
    bad = [c for c in calls if not (c.defined and c.forwarded)]
    if not bad:
        return
    parts = [
        f"{c.path}: m={c.m} on the call of {'abstract block ' if not c.defined else ''}{c.block}"
        for c in bad
    ]
    raise AlignError(
        "; ".join(parts) + ". ALIGN does not apply the multiplier of a subcircuit call (it lays "
        "out one copy of the block): write that many separate calls of the block on the same "
        "nets instead (m on a device, or a block that passes its own m on with m=m, is fine)"
    )


def _norm(name: str) -> str:
    return name.lower().replace("_mock_pdk", "").replace("-", "").replace("_", "")


class AlignBackend(Backend):
    name = "align"
    title = "ALIGN"
    # forked IHP / sky130A PDKs in the repo, plus ALIGN's own mock tech
    pdks = {IHP: None, SKY130: None, "align-mock": None}

    def capabilities(self) -> dict[str, CapabilityInfo]:
        return {
            "generator.generate": CapabilityInfo(
                features={"netlist_driven": True, "outputs": ["gds", "lef"], "templates": True},
                note="mock PDKs (FinFET14nm/Bulk45nm/Bulk65nm), IHP SG13G2 and SKY130A (in-repo)",
            ),
            "generator.list_templates": CapabilityInfo(note="ALIGN examples"),
            "layout.create_from_netlist": CapabilityInfo(
                features={
                    "stops_after": "2_primitives",
                    "ref": "align_run",
                    "ref_label": "ALIGN",
                    "ref_no_gds": "layout is an ALIGN placement run: only align can continue it "
                    "(route first)",
                    # the mock PDKs are not real ones; on IHP the widths are quantized
                    "render_badges": [{"label": "mock PDK", "unless_pdk": "ihp"}],
                    "render_options": [{"options": {"quantize": True}, "pdk": "ihp"}],
                    "rebuild_hint": "Snap devices to the grid",
                    # gallery: the 2_primitives GDS files (json2gds output)
                    "gallery": {"meta": {"stage": "primitive"}},
                },
                note="runs ALIGN topology + primitive generation (--flow_stop 2_primitives) in a "
                "persistent run dir; returns an align_run ref",
            ),
            "layout.place": CapabilityInfo(
                features={"requires_ref": "align_run", "placements": True},
                note="ALIGN 3_pnr:prep..gui (writes __placer_dump__.json); needs the align_run "
                "ref from create_from_netlist; constraints are fixed at create time",
            ),
            "layout.route": CapabilityInfo(
                features={"requires_ref": "align_run", "outputs": ["gds", "lef"], "nroutings": 1},
                note="ALIGN 3_pnr:route in the same run dir (nroutings is always 1); returns a "
                "gds ref whose cell is the ALIGN top variant <TOP>_0. Adds the -x RC-extracted "
                "netlist and the .errors summary (SHORT/OPEN/DRC counts) as artifacts/metrics",
            ),
            "layout.check": CapabilityInfo(
                features={
                    "source": ".errors",
                    "categories": ["short", "open", "drc"],
                    # the check reads what routing wrote: unavailable on a placement-only run
                    "requires_run_file": {
                        "ref_kind": "align_run",
                        "glob": "work/3_pnr/*.errors",
                        "reason": "no ALIGN .errors file found; run layout.route first",
                    },
                },
                note="ALIGN's own routing checks: parses <variant>.errors of a routed run (not "
                "signoff DRC)",
            ),
            "layout.import_gds": CapabilityInfo(
                features={"black_box": True},
                note="stores a GDS as a black-box leaf (<cell>.gds) for --blackbox_dir; the "
                "netlist marks the subckt with '* @: Generator(name='black_box')'",
            ),
            "netlist.analyze": CapabilityInfo(
                features={"stops_after": "1_topology", "finder": "align.topology"},
                note="ALIGN topology identification (--flow_stop 1_topology): symmetric blocks "
                "and nets, matched groups -> Constraints (the align.topology plugin)",
            ),
        }

    # ------------------------------------------------------------ discovery

    @staticmethod
    def _script_dirs(ctx: BackendContext) -> list[str]:
        """Where `schematic2layout.py` is looked for when `align_home` is set and `binary` is not:
        `<home>/bin`, `<home>/venv*/bin`, `<home>/.venv/bin`, next to `sys.executable`
        (PATH and the fallback locations follow in `locate_binary`)."""
        home_setting = ctx.settings.get("align_home")
        if not home_setting or ctx.settings.get("binary"):
            return []
        home = Path(expand_path(home_setting))
        dirs = [home / "bin", *sorted(home.glob("venv*/bin")), home / ".venv" / "bin"]
        dirs.append(Path(sys.executable).parent)
        return [str(d) for d in dirs]

    @classmethod
    def located(cls, ctx: BackendContext) -> Located:
        return locate_binary(
            ctx.settings.get("binary"),
            "schematic2layout.py",
            _FALLBACK_BINARIES,
            label="[backends.align] binary",
            extra_dirs=cls._script_dirs(ctx),
        )

    @classmethod
    def binary(cls, ctx: BackendContext) -> str | None:
        return cls.located(ctx).path

    @classmethod
    def align_home(cls, ctx: BackendContext) -> Path:
        if ctx.settings.get("align_home"):
            return Path(expand_path(ctx.settings["align_home"]))
        return tooling.find_home(cls.binary(ctx))

    @classmethod
    def available_pdks(cls, ctx: BackendContext) -> dict[str, Path]:
        root = cls.align_home(ctx) / "pdks"
        if not root.is_dir():
            return {}
        return {p.name: p for p in sorted(root.iterdir()) if (p / "layers.json").is_file()}

    @classmethod
    def resolve_pdk_dir(
        cls, ctx: BackendContext, spec_pdk: str | None, opts: dict[str, Any]
    ) -> Path:
        explicit = opts.get("pdk_dir") or ctx.settings.get("pdk_dir")
        if explicit:
            path = Path(str(explicit)).expanduser()
            if not path.is_dir():
                raise AlignError(f"ALIGN pdk_dir does not exist: {path}")
            return path
        name = spec_pdk or ctx.pdk or ""
        rules = ihp.rules_for_name(name)
        if rules is not None:
            return ihp.resolve_pdk_dir(ctx.settings, rules)
        pdks = cls.available_pdks(ctx)
        key = _norm(name)
        for pname, path in pdks.items():
            if name == pname or key == _norm(pname) or _PDK_ALIASES.get(key) == pname:
                return path
        raise AlignError(
            f"PDK {name!r} is not available in ALIGN. ALIGN only ships mock PDKs "
            f"({', '.join(pdks) or 'none found'}); other open PDKs are not "
            "supported out of the box (IHP sg13g2 and sky130A are). Set options.pdk_dir / "
            "settings.pdk_dir to a custom ALIGN PDK directory."
        )

    # ------------------------------------------------------------ interface

    async def algorithms(self, kind: str, ctx: BackendContext) -> list[AlgorithmInfo]:  # noqa: ARG002
        """ALIGN's PnR as one placer and one router; the knobs aicdo passes to schematic2layout."""
        from aicdo.backends.algorithms import algorithm, prop
        from aicdo.ir.constraint_schema import constraint_fields

        if kind == "cell":
            return [
                algorithm(
                    "primitives",
                    "ALIGN builds the primitives (transistor and passive cells) of the netlist "
                    "on the chosen PDK (the IHP fork, or the mock PDK when none is set), then "
                    "stages a place-and-route run; the layout appears after placing.",
                    {
                        "quantize": prop(
                            "boolean",
                            "Snap device sizes to the ALIGN PDK grid (IHP SG13G2 and sky130A; "
                            "the mock PDKs have no size rules): each device with an invalid w (not "
                            "a whole number of fins, or too many) or an odd / missing nf is "
                            "rewritten with a valid w, an even nf and an m that keep the "
                            "total width w*nf*m as close as possible; every change is a warning. "
                            "Off: such a netlist is refused with the list of problems.",
                            False,
                            title="Snap devices to the grid",
                        ),
                        "lvs_drawn_l": prop(
                            "boolean",
                            "ALIGN's IHP and sky130 PDKs always draw one gate length (130 nm / "
                            "150 nm) whatever the netlist's l says. On: netlist_lvs.sp gets the "
                            "drawn L, so LVS matches, and every changed device is a warning. "
                            "Off: the netlist's l is kept and LVS reports the L mismatch.",
                            False,
                            title="LVS uses the drawn L",
                        ),
                        "pdk_dir": prop("string", "PDK directory (default: the project PDK)"),
                        # ALIGN reads its constraints at create time (<top>.const.json)
                        **constraint_fields(
                            ["symmetry_pairs", "matching_groups", "symmetric_nets"],
                            styles=_GROUP_STYLES,
                        ),
                    },
                    label="ALIGN primitives",
                    default=True,
                )
            ]
        if kind == "placer":
            props = {
                "variants": prop("integer", "Number of layout variants (-n)", 1, minimum=1),
                "effort": prop("integer", "Placement effort (-e)", minimum=0),
                "seed": prop("integer", "Random seed (--seed)"),
                "place_using_ilp": prop("boolean", "Place with the ILP placer"),
                "use_analytical_placer": prop("boolean", "Use the analytical placer"),
                "placer_sa_iterations": prop("integer", "Annealing iterations", minimum=1),
                "placer_ilp_runtime": prop("integer", "ILP placer run time limit (s)", minimum=1),
                "flatten": prop("integer", "Flatten hierarchy (-flat)", minimum=0, maximum=1),
            }
            return [algorithm("align", "ALIGN placer (3_pnr:place)", props, default=True)]
        if kind == "router":
            props = {
                "extract": prop("boolean", "Write the RC-extracted netlist (-x)", True),
                "pdn": prop("boolean", "Generate the power delivery network (-pdn)"),
                "router_mode": prop("string", "Router mode (--router_mode)"),
                "scale": prop("number", "Layout scale factor (--scale)"),
            }
            return [algorithm("align", "ALIGN router (3_pnr:route, nroutings 1)", props,
                              default=True)]  # fmt: skip
        return []

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        loc = self.located(ctx)
        binary = loc.path
        home = self.align_home(ctx)
        details: dict[str, Any] = {
            "binary": binary,
            "align_home": str(home),
            "pdks": list(self.available_pdks(ctx)),
            "note": "ALIGN ships mock PDKs only; the IHP SG13G2 and SKY130A forks are in-repo",
        }
        if binary is None:
            return ProbeResult(available=False, details=details, reason=self._not_found(ctx, loc))
        res = await probe_version_detail(
            binary, ["--version"], r"schematic2layout\.py (\d+(?:\.\d+)+)", timeout=60.0
        )
        reason = res.reason
        if res.version is None:
            hint = _interpreter_hint(binary, res.output)
            if hint:
                reason = f"{hint}\n{reason}"
        return ProbeResult(
            available=res.version is not None, version=res.version, details=details, reason=reason
        )

    def _not_found(self, ctx: BackendContext, loc: Located) -> str:
        reason = loc.reason
        setting = ctx.settings.get("align_home")
        if setting:
            home = Path(expand_path(setting))
            if not home.is_dir():
                reason += (
                    f" [backends.align] align_home is set to {str(setting)!r}, but "
                    f"{str(home)!r} is not a directory."
                )
            else:
                reason += (
                    f" align_home {str(home)!r} has no schematic2layout.py in bin/, venv*/bin "
                    "or .venv/bin; set [backends.align] binary to the script."
                )
        else:
            reason += " (or set [backends.align] align_home to the ALIGN checkout)."
        return reason

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op not in _SUPPORTED:
            raise UnsupportedOperation(self.name, op)
        try:
            if op == "generator.list_templates" and isinstance(request, ListTemplatesRequest):
                return self._list_templates(request, ctx)
            if op == "netlist.analyze" and isinstance(request, NetlistAnalyzeRequest):
                return await self._analyze(request, ctx)
            if op == "layout.check" and isinstance(request, LayoutCheckRequest):
                return self._check(request, ctx)
            if op == "layout.import_gds" and isinstance(request, ImportGdsRequest):
                return self._import_gds(request, ctx)
            if op == "layout.create_from_netlist" and isinstance(request, CreateFromNetlistRequest):
                return await self._create(request, ctx)
            if op == "layout.place" and isinstance(request, PlaceRequest):
                return await self._place(request, ctx)
            if op == "layout.route" and isinstance(request, RouteRequest):
                return await self._route(request, ctx)
            if op == "generator.generate" and isinstance(request, GenerateRequest):
                ctx.progress(0.0, "align generate")
                res = await self._generate(request, ctx)
                ctx.progress(1.0, "done")
                return res
        except (AlignError, OSError, ValueError) as exc:
            return OpResult(ok=False, messages=[f"align {op} failed: {exc}"])
        raise UnsupportedOperation(self.name, op, "unexpected request type")

    # ------------------------------------------------------------ templates

    def _examples_dir(self, ctx: BackendContext) -> Path:
        return self.align_home(ctx) / "examples"

    def _list_templates(self, req: ListTemplatesRequest, ctx: BackendContext) -> OpResult:
        pdks = self.available_pdks(ctx)
        pdk_models = {n: _pdk_models(p) for n, p in pdks.items()}
        templates: list[TemplateInfo] = []
        ex_root = self._examples_dir(ctx)
        for d in sorted(p for p in ex_root.iterdir() if p.is_dir()) if ex_root.is_dir() else []:
            sps = sorted(d.glob("*.sp"))
            if not sps:
                continue
            used, subckts = set(), []
            for sp in sps:
                try:
                    nl = parse_spice(sp.read_text(errors="replace"))
                except Exception:
                    continue
                subckts += [s.name for s in nl.subckts]
                used |= _models(nl)
            ok = [n for n, m in pdk_models.items() if used and used <= m]
            if req.pdk and not any(_norm(req.pdk) == _norm(n) for n in ok):
                continue
            templates.append(
                TemplateInfo(
                    name=d.name,
                    description=f"ALIGN example; subckts: {', '.join(subckts) or '?'}",
                    pdks=ok,
                )
            )
        return ListTemplatesResult(templates=templates, messages=[f"{len(templates)} examples"])

    # ------------------------------------------------------------ generate

    @staticmethod
    def _spec_netlist(spec: CellSpec, top: str) -> tuple[str, Netlist | None]:
        if spec.netlist is not None:
            nl = spec.netlist
            sub = nl.find_subckt(top)
            topnl = nl if nl.name.lower() == top.lower() else sub
            return write_spice(nl), topnl
        if spec.netlist_path:
            path = Path(spec.netlist_path)
            if not path.is_file():
                raise AlignError(f"netlist_path not found: {path}")
            text = path.read_text(errors="replace")
            try:
                parsed = parse_spice(text)
                topnl = parsed.find_subckt(top)
            except Exception:
                topnl = None
            return text, topnl
        raise AlignError("CellSpec needs a netlist or netlist_path")

    @staticmethod
    def build_argv(
        binary: str, netlist_dir: Path, pdk_dir: Path, top: str, workdir: Path,
        opts: dict[str, Any], netlist_file: str | None = None,
    ) -> tuple[list[str], list[str]]:  # fmt: skip
        argv = [binary, str(netlist_dir), "-p", str(pdk_dir), "-s", top, "-w", str(workdir)]
        if netlist_file:
            argv += ["-f", str(netlist_dir / netlist_file)]  # ALIGN resolves -f against the cwd
        ignored: list[str] = []
        for key, val in opts.items():
            if key in _CONTROL_KEYS:
                continue
            spec = _FLAGS.get(key)
            if spec is None:
                ignored.append(key)
                continue
            flag, kind = spec
            if kind == "flag":
                if val is True or str(val).lower() in {"1", "true", "yes"}:
                    argv.append(flag)
            else:
                argv += [flag, str(int(val)) if isinstance(val, bool) else str(val)]
        return argv, ignored

    async def _generate(self, req: GenerateRequest, ctx: BackendContext) -> OpResult:
        binary = self.binary(ctx)
        if not binary:
            raise AlignError("schematic2layout.py not found (set settings.binary)")
        spec = req.spec
        top = spec.top or spec.name
        opts: dict[str, Any] = {**req.params, **req.options}
        pdk_dir = self.resolve_pdk_dir(ctx, spec.pdk, opts)
        run_dir = Path(ctx.run_dir)
        netlist_dir, workdir = run_dir / "netlist", run_dir / "work"
        for d in (netlist_dir, workdir):
            shutil.rmtree(d, ignore_errors=True)
            d.mkdir(parents=True, exist_ok=True)

        netlist_file: str | None = None
        if req.template:
            ex = self._examples_dir(ctx) / req.template
            sps = sorted(ex.glob("*.sp")) if ex.is_dir() else []
            if not sps:
                raise AlignError(f"unknown ALIGN template {req.template!r} (see list_templates)")
            for f in [*sps, *ex.glob("*.const.json")]:
                shutil.copyfile(f, netlist_dir / f.name)
            netlist_file = sps[0].name if len(sps) == 1 else None
            msgs = [f"using ALIGN example {req.template!r} (spec constraints ignored)"]
        else:
            text, topnl = self._spec_netlist(spec, top)
            refuse_multiplied_calls(text, top, pdk_dir)
            msgs = []
            passives = ihp.PassiveMap()
            if (rules := ihp.rules_for_dir(pdk_dir)) is not None:
                text, msgs = ihp.prepare_netlist(
                    text,
                    rules=rules,
                    allowed_params=mapping.model_params(pdk_dir),
                    two_pin=mapping.two_pin_models(pdk_dir),
                    prefixes=mapping.model_prefixes(pdk_dir),
                    info=passives,
                )
            (netlist_dir / f"{top}.sp").write_text(text)
            passives.save(run_dir)
            consts = cmap.translate(
                spec.constraints,
                topnl,
                opts.get("power_ports"),
                opts.get("ground_ports"),
                passives.aliases(),
            )
            msgs.extend(
                matching_group_notes(spec.constraints, styles=_GROUP_STYLES, path=False)
            )
            for stem in {top, top.lower()}:
                (netlist_dir / f"{stem}.const.json").write_text(json.dumps(consts, indent=2))
            netlist_file = f"{top}.sp"

        argv, ignored = self.build_argv(binary, netlist_dir, pdk_dir, top, workdir, opts,
                                        netlist_file)  # fmt: skip
        if ignored:
            msgs.append(f"ignored unknown options: {', '.join(sorted(ignored))}")
        log_path = run_dir / "align.log"
        ctx.progress(0.1, "running ALIGN")
        res = await run_tool(
            argv, cwd=workdir,
            timeout=float(opts.get("timeout", ctx.settings.get("timeout", _DEFAULT_TIMEOUT))),
            log_path=log_path, cancel_event=ctx.cancel_event,
        )  # fmt: skip
        log = log_path.read_text(errors="replace") if log_path.exists() else ""
        artifacts = [Artifact(kind=ArtifactKind.LOG, path=str(log_path))]
        if res.cancelled:
            return OpResult(ok=False, messages=["align cancelled"], artifacts=artifacts)
        if res.timed_out:
            return OpResult(ok=False, messages=["align timed out"], artifacts=artifacts)
        if res.error:
            return OpResult(ok=False, messages=[res.error], artifacts=artifacts)

        out_dir = Path(req.out_dir) if req.out_dir else None
        if out_dir:
            out_dir.mkdir(parents=True, exist_ok=True)
        found = self._collect(workdir, top, req.outputs, out_dir)
        artifacts = found + artifacts
        want_gds = "gds" in req.outputs and not opts.get("skip_gds")
        has_gds = any(a.kind == ArtifactKind.GDS for a in found)
        ok = res.returncode == 0 and (has_gds or not want_gds)
        if not ok:
            msgs.append(
                f"align exited with {res.returncode}"
                + ("" if has_gds or not want_gds else " and produced no GDS")
                + f": {_tail(log)}"
            )
        else:
            msgs.append(f"align produced {len(found)} files in {res.duration:.0f}s")
        missing = [o for o in req.outputs if o not in _OUTPUT_EXT]
        if missing:
            msgs.append(f"outputs not produced by ALIGN: {', '.join(missing)}")
        return OpResult(ok=ok, messages=msgs, artifacts=artifacts)

    # ------------------------------------------------------------ staged flow

    @staticmethod
    def _flow_argv(argv: list[str], start: str | None, stop: str | None) -> list[str]:
        out = list(argv)
        if start:
            out += ["--flow_start", start]
        if stop:
            out += ["--flow_stop", stop]
        return out

    async def _run_stage(
        self,
        ctx: BackendContext,
        label: str,
        argv: list[str],
        workdir: Path,
        opts: dict[str, Any],
    ) -> tuple[Any, list[Artifact], str]:
        """Run one ALIGN invocation; return (ToolResult, [log artifact], log text)."""
        log_path = Path(ctx.run_dir) / f"align_{label}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        res = await run_tool(
            argv, cwd=workdir,
            timeout=float(opts.get("timeout", ctx.settings.get("timeout", _DEFAULT_TIMEOUT))),
            log_path=log_path, cancel_event=ctx.cancel_event,
        )  # fmt: skip
        log = log_path.read_text(errors="replace") if log_path.exists() else ""
        return res, [Artifact(kind=ArtifactKind.LOG, path=str(log_path))], log

    @staticmethod
    def _stage_failure(
        res: Any, label: str, log: str, arts: list[Artifact]
    ) -> LayoutRefResult | None:
        if res.cancelled:
            return LayoutRefResult(ok=False, messages=["align cancelled"], artifacts=arts)
        if res.timed_out:
            return LayoutRefResult(ok=False, messages=["align timed out"], artifacts=arts)
        if res.error:
            return LayoutRefResult(ok=False, messages=[res.error], artifacts=arts)
        if res.returncode != 0:
            msg = f"align {label} exited with {res.returncode}: {_tail(log)}"
            return LayoutRefResult(ok=False, messages=[msg], artifacts=arts)
        return None

    @staticmethod
    def _load_run(ref: LayoutRef, op: str, netlist_path: str | None) -> tuple[Path, dict[str, Any]]:
        if ref.kind != "align_run":
            hint = " (a netlist alone is not enough)" if netlist_path else ""
            raise AlignError(
                f"{op} needs an align_run layout ref from layout.create_from_netlist (align), "
                f"got kind={ref.kind!r}{hint}"
            )
        base = Path(str(ref.run_dir))
        meta_file = base / _RUN_META
        if not meta_file.is_file():
            raise AlignError(f"ALIGN run dir {base} has no {_RUN_META}; run create_from_netlist")
        meta = json.loads(meta_file.read_text())
        if not (base / "work").is_dir():
            raise AlignError(f"ALIGN run dir {base} has no work/ directory")
        return base, meta

    @staticmethod
    def _stage_opts(meta: dict[str, Any], req_opts: dict[str, Any], **extra: Any) -> dict[str, Any]:
        opts = {**meta.get("opts", {}), **req_opts}
        for key, val in extra.items():
            if val is not None:
                opts[key] = val
        return opts

    def _staged_argv(
        self, binary: str, base: Path, meta: dict[str, Any], opts: dict[str, Any],
        start: str | None, stop: str | None,
    ) -> tuple[list[str], list[str]]:  # fmt: skip
        argv, ignored = self.build_argv(
            binary, base / "netlist", Path(meta["pdk_dir"]), meta["top"], base / "work", opts,
            meta["netlist_file"],
        )  # fmt: skip
        return self._flow_argv(argv, start, stop), ignored

    def _blackbox_default(self, ctx: BackendContext) -> Path:
        return Path(ctx.project_root) / ".aicdo" / "align" / "blackbox"

    @classmethod
    def pdk_for_analysis(
        cls, ctx: BackendContext, spec_pdk: str | None, opts: dict[str, Any]
    ) -> tuple[Path, list[str]]:
        """PDK dir for a topology run; any mock PDK will do when the design's is unavailable."""
        try:
            return cls.resolve_pdk_dir(ctx, spec_pdk, opts), []
        except AlignError:
            fallback = cls.available_pdks(ctx).get(_FALLBACK_PDK)
            if fallback is None:
                raise
            name = spec_pdk or ctx.pdk
            return fallback, [f"ALIGN has no PDK {name!r}; topology run on {fallback.name}"]

    async def _analyze(self, req: NetlistAnalyzeRequest, ctx: BackendContext) -> OpResult:
        if req.finder not in (None, "align.topology"):
            raise AlignError(
                f"the align backend runs only the 'align.topology' finder, not {req.finder!r}"
            )
        binary = self.binary(ctx)
        if not binary:
            raise AlignError("schematic2layout.py not found (set settings.binary)")
        if req.netlist_text is not None:
            text = req.netlist_text
        else:
            path = Path(str(req.netlist_path))
            if not path.is_file():
                raise AlignError(f"netlist_path not found: {path}")
            text = path.read_text(errors="replace")
        opts: dict[str, Any] = dict(req.options)
        try:
            parsed = parse_spice(text)
        except Exception as exc:
            raise AlignError(f"cannot parse the netlist: {exc}") from exc
        try:
            top = topology.pick_top(parsed, req.top, req.name)
        except topology.TopologyError as exc:
            raise AlignError(str(exc)) from exc
        pdk_dir, msgs = self.pdk_for_analysis(ctx, req.pdk, opts)
        text, wrapped = topology.wrap_flat(text, top)
        refuse_multiplied_calls(text, top, pdk_dir)
        msgs += [wrapped] if wrapped else []
        if (rules := ihp.rules_for_dir(pdk_dir)) is not None:
            # topology only: rename ng -> nf (IHP) / metres (sky130), skip the width/fin checks
            mapped = ihp.rename_ng(text) if rules.rename_ng else ihp.to_si(text)
            mapped, notes = ihp.drop_unsupported_params(
                mapped, mapping.model_params(pdk_dir), rules
            )
            mapped, named = ihp.prefix_names(mapped, mapping.model_prefixes(pdk_dir))
            notes = [*notes, *named]
        else:
            mapped, notes = mapping.map_to_pdk(text, pdk_dir)
        msgs += notes
        base = Path(req.out_dir) if req.out_dir else Path(ctx.run_dir) / "align_analyze"
        netlist_dir, work = topology.stage_inputs(base, mapped, top, opts)
        argv = topology.topology_argv(binary, netlist_dir, pdk_dir, top, work)
        ctx.progress(0.1, "running ALIGN topology identification")
        res, arts, log = await self._run_stage(ctx, "analyze", argv, work, opts)
        failed = self._stage_failure(res, "analyze", log, arts)
        if failed:
            return NetlistAnalyzeResult(
                ok=False, messages=[*msgs, *failed.messages], artifacts=arts
            )
        found, const_path = topology.read_topology(work, top, text)
        if const_path is None:
            return NetlistAnalyzeResult(
                ok=False,
                messages=[*msgs, f"ALIGN wrote no {top}.const.json: {_tail(log)}"],
                artifacts=arts,
            )
        arts.insert(
            0,
            Artifact(
                kind=ArtifactKind.OTHER,
                path=str(const_path),
                metadata={"format": "json", "role": "align_constraints", "subckt": top},
            ),
        )
        parts = [
            f"{len(found.symmetry_pairs)} symmetry pair(s)",
            f"{len(found.symmetric_nets)} symmetric net pair(s)",
            f"{len(found.matching_groups)} matching group(s)",
        ]
        msgs.append(f"ALIGN topology of {top} in {res.duration:.0f}s: {', '.join(parts)}")
        return NetlistAnalyzeResult(ok=True, messages=msgs, artifacts=arts, constraints=found)

    @staticmethod
    def _errors_file(req: LayoutCheckRequest) -> Path | None:
        """Locate the ``.errors`` file of the layout to check."""
        cell = req.cell
        if req.layout is not None and req.layout.kind == "align_run":
            work = Path(str(req.layout.run_dir)) / "work"
            cell = cell or req.layout.cell
            return postprocess.top_variant_errors(work, f"{cell}_0" if cell else None)
        gds = req.layout_path or (req.layout.gds_path() if req.layout is not None else None)
        if gds:
            p = Path(gds)
            cell = cell or (req.layout.cell if req.layout is not None else None) or p.stem
            return postprocess.top_variant_errors(p.parent, cell.split(".")[0])
        return None

    @staticmethod
    def _run_pdk_name(req: LayoutCheckRequest) -> str | None:
        if req.layout is not None and req.layout.kind == "align_run":
            meta_file = Path(str(req.layout.run_dir)) / _RUN_META
            if meta_file.is_file():
                try:
                    return Path(json.loads(meta_file.read_text())["pdk_dir"]).name
                except (ValueError, KeyError, OSError):
                    return None
        return req.pdk

    def _check(self, req: LayoutCheckRequest, ctx: BackendContext) -> OpResult:
        if req.layout is None and req.layout_path is None:
            raise AlignError("layout.check needs a layout ref or layout_path")
        errors = self._errors_file(req)
        if errors is None:
            return LayoutCheckResult(
                ok=False,
                messages=["no ALIGN .errors file found; run layout.route on the run first"],
            )
        summary = postprocess.read_errors(errors)
        arts = [
            Artifact(
                kind=ArtifactKind.OTHER,
                path=str(errors),
                metadata={"format": "errors", "cell": errors.stem},
            )
        ]
        msgs = [f"ALIGN check of {errors.stem}: {summary.text()}"]
        msgs += summary.lines[:10]
        if len(summary.lines) > 10:
            msgs.append(f"... and {len(summary.lines) - 10} more in {errors}")
        note = modelmap.mock_message(self._run_pdk_name(req))
        if note:
            msgs.append(note)
        return LayoutCheckResult(
            violations=summary.total,
            categories=dict(summary.categories),
            messages=msgs,
            artifacts=arts,
        )

    def _import_gds(self, req: ImportGdsRequest, ctx: BackendContext) -> OpResult:
        src = Path(req.gds_path)
        if not src.is_file():
            raise AlignError(f"GDS not found: {src}")
        cells = postprocess.gds_cells(src)
        if not cells:
            raise AlignError(f"{src} has no cells (not a GDSII stream?)")
        top = req.top_cell or (cells[-1] if len(cells) > 1 else cells[0])
        if top not in cells:
            raise AlignError(f"cell {top!r} not in {src.name}: {', '.join(cells)}")
        dest_dir = Path(req.layout_path) if req.layout_path else self._blackbox_default(ctx)
        dest_dir.mkdir(parents=True, exist_ok=True)
        # ALIGN finds a black box by file name = the netlist subckt name
        dest = dest_dir / f"{req.top_cell or src.stem}.gds"
        if src.resolve() != dest.resolve():
            shutil.copyfile(src, dest)
        arts = [
            Artifact(
                kind=ArtifactKind.GDS, path=str(dest), metadata={"cell": top, "role": "black_box"}
            )
        ]
        msgs = [
            f"stored cell {top} as ALIGN black box {dest}; mark its subckt with "
            "'* @: Generator(name=\"black_box\")' and pass "
            f"options.blackbox_dir={dest_dir} to layout.create_from_netlist (netlist ports "
            "must match the GDS pin labels)"
        ]
        return ImportGdsResult(
            ok=True,
            messages=msgs,
            artifacts=arts,
            cells=cells,
            top_cell=top,
            dbu_um=postprocess.gds_dbu_um(src),
        )

    async def _create(self, req: CreateFromNetlistRequest, ctx: BackendContext) -> OpResult:
        binary = self.binary(ctx)
        if not binary:
            raise AlignError("schematic2layout.py not found (set settings.binary)")
        top = req.top or req.name
        opts: dict[str, Any] = dict(req.options)
        pdk_dir = self.resolve_pdk_dir(ctx, str(opts["pdk"]) if "pdk" in opts else None, opts)
        opts.pop("pdk", None)
        quantize = str(opts.pop("quantize", False)).strip().lower() in {"1", "true", "yes", "on"}
        drawn_l = str(opts.pop("lvs_drawn_l", False)).strip().lower() in {"1", "true", "yes", "on"}
        if req.out_dir:
            base = Path(req.out_dir)
        else:
            design_dir = Path(ctx.project_root) / ".aicdo" / "designs" / req.name
            base = (design_dir if design_dir.is_dir() else Path(ctx.run_dir)) / "align"
        msgs: list[str] = []
        if req.netlist_text is not None:
            text = req.netlist_text
        else:
            path = Path(str(req.netlist_path))
            if not path.is_file():
                raise AlignError(f"netlist_path not found: {path}")
            text = path.read_text(errors="replace")
        text, wrapped = topology.wrap_flat(text, top)
        refuse_multiplied_calls(text, top, pdk_dir)
        if wrapped:
            msgs.append(wrapped)
        source_text = text
        passives = ihp.PassiveMap()
        if (rules := ihp.rules_for_dir(pdk_dir)) is not None:
            text, notes = ihp.prepare_netlist(
                text,
                quantize=quantize,
                rules=rules,
                allowed_params=mapping.model_params(pdk_dir),
                two_pin=mapping.two_pin_models(pdk_dir),
                prefixes=mapping.model_prefixes(pdk_dir),
                info=passives,
            )
        else:
            text, notes = mapping.map_to_pdk(text, pdk_dir)
        msgs += notes
        msgs += matching_group_notes(req.constraints, styles=_GROUP_STYLES, path=False)
        default_bb = self._blackbox_default(ctx)
        if "blackbox_dir" not in opts and "black_box" in text and any(default_bb.glob("*.gds")):
            opts["blackbox_dir"] = str(default_bb)
            msgs.append(f"using imported black boxes from {default_bb}")
        _netlist_dir, workdir = topology.stage_inputs(
            base, text, top, opts, req.constraints, passives.aliases()
        )
        passives.save(base)
        meta = {
            "top": top,
            "pdk_dir": str(pdk_dir),
            "netlist_file": f"{top}.sp",
            "opts": {k: v for k, v in opts.items() if k != "timeout"},
        }
        (base / _RUN_META).write_text(json.dumps(meta, indent=2))

        argv, ignored = self._staged_argv(binary, base, meta, opts, None, "2_primitives")
        if ignored:
            msgs.append(f"ignored unknown options: {', '.join(sorted(ignored))}")
        if quantize and rules is not None:
            # a primitive group whose devices got different fin counts fails ALIGN's generator
            # (upstream asserts equal W); re-quantise such groups after ALIGN's own grouping
            ctx.progress(0.05, "running ALIGN topology")
            topo_argv, _ = self._staged_argv(binary, base, meta, opts, None, "1_topology")
            res, arts, log = await self._run_stage(ctx, "create", topo_argv, workdir, opts)
            failed = self._stage_failure(res, "create", log, arts)
            if failed:
                failed.messages = [*msgs, *failed.messages]
                return failed
            fixed, requant = requantize.requantize_groups(text, workdir, top, rules)
            if requant:
                text = fixed
                msgs += requant
                (base / "netlist" / f"{top}.sp").write_text(text)
                shutil.rmtree(workdir, ignore_errors=True)
                workdir.mkdir(parents=True)
        ctx.progress(0.1, "running ALIGN topology + primitives")
        res, arts, log = await self._run_stage(ctx, "create", argv, workdir, opts)
        failed = self._stage_failure(res, "create", log, arts)
        if failed:
            failed.messages = [*msgs, *failed.messages]
            return failed
        ctx.progress(0.8, "converting primitives to GDS")
        prims = await postprocess.primitive_gds(
            tooling.align_python(binary),
            workdir,
            base / "primitives_gds",
            base / "primitives_gds.log",
            cancel=ctx.cancel_event,
        )
        extra: list[Artifact] = []
        const_file = cmap.find_const_json(workdir / "1_topology", top)
        if const_file is not None:
            extra.append(
                Artifact(
                    kind=ArtifactKind.OTHER,
                    path=str(const_file),
                    metadata={"format": "json", "role": "align_constraints"},
                )
            )
        ref = LayoutRef(kind="align_run", backend="align", run_dir=str(base), cell=top)
        # a preview of the unplaced primitives in a row (like native's `<cell>_devices`)
        preview_json = base / "primitives_preview.gds.json"
        preview = base / "primitives_preview.gds"
        python = tooling.align_python(binary)
        if python and postprocess.primitives_preview_json(workdir, top, preview_json):
            await postprocess.convert_gds_json(
                python, [(preview_json, preview)], base / "primitives_gds.log",
                cancel=ctx.cancel_event,
            )  # fmt: skip
            if preview.is_file():
                ref = ref.model_copy(
                    update={"preview_path": str(preview), "preview_cell": f"{top}_primitives"}
                )
                extra.append(
                    Artifact(
                        kind=ArtifactKind.GDS,
                        path=str(preview),
                        metadata={"cell": f"{top}_primitives", "stage": "preview"},
                    )
                )
        msgs.append(
            f"ALIGN topology + primitives done in {res.duration:.0f}s; {len(prims)} primitive "
            f"GDS file(s); run dir {base}"
        )
        lib_msgs, lib_arts = self._device_library(
            ctx, base, workdir, top, source_text, text, rules, pdk_dir, drawn_l
        )
        msgs += lib_msgs
        if any(a.metadata.get("what") == "device_library" for a in lib_arts):
            ref = ref.model_copy(update={"device_lib": str(base / "device_lib.json")})
            extra += lib_arts
        return LayoutRefResult(
            ok=True,
            messages=msgs,
            artifacts=[*extra, *prims, *arts],
            layout=ref,
            metrics={"primitives": len(prims)},
        )

    def _device_library(
        self,
        ctx: BackendContext,
        base: Path,
        workdir: Path,
        top: str,
        source_text: str,
        built_text: str,
        rules: ihp.AlignRules | None,
        pdk_dir: Path,
        drawn_l: bool = False,
    ) -> tuple[list[str], list[Artifact]]:
        """Describe the primitives as the design's device library (generic builder,
        `align/library.py`). Real PDKs only; the mock PDKs get none, and the message says so."""
        if rules is None:
            return [
                f"no device library: {pdk_dir.name} is a mock PDK (other backends cannot use "
                "its cells; they rebuild the cell from the netlist)"
            ], []
        try:
            name = rules.key
            root = ctx.pdk_roots.get(name) or ctx.pdk_root
            tech = tech_from_pdk(load_pdk(name, root, ctx.pdk_roots), root)
        except (TechError, FileNotFoundError, ValueError, TypeError) as exc:
            return [f"no device library: cannot build the {rules.key} tech ({exc})"], []
        scale = 1
        layers = pdk_dir / "layers.json"
        if layers.is_file():
            scale = int(json.loads(layers.read_text()).get("ScaleFactor", 1))
        lib, msgs = library.build_library(
            base=base, workdir=workdir, top=top, source_text=source_text, built_text=built_text,
            rules=rules, pdk=name, pdk_dir=pdk_dir, tech=tech, scale=scale, drawn_l=drawn_l,
            bodies=ihp.two_pin_bodies(source_text, mapping.two_pin_models(pdk_dir)),
            passives=ihp.PassiveMap.load(base),
        )  # fmt: skip
        if lib is None:
            if (base / "netlist_lvs.sp").is_file():  # hierarchical: no library, an LVS netlist
                return msgs, [
                    Artifact(
                        kind=ArtifactKind.SPICE, path=str(base / "netlist_lvs.sp"),
                        metadata={"what": "lvs netlist"},
                    )
                ]  # fmt: skip
            return msgs, []
        return [
            *msgs,
            f"device library: {lib.instance_count} primitive instance(s) of {len(lib.devices)} "
            "cell(s), producer align (other backends place and route ALIGN's own cells)",
        ], [
            Artifact(
                kind=ArtifactKind.OTHER, path=str(base / "device_lib.json"),
                metadata={"format": "json", "what": "device_library"},
            ),
            Artifact(
                kind=ArtifactKind.SPICE, path=str(base / "netlist_lvs.sp"),
                metadata={"what": "lvs netlist"},
            ),
        ]  # fmt: skip

    async def _place(self, req: PlaceRequest, ctx: BackendContext) -> OpResult:
        binary = self.binary(ctx)
        if not binary:
            raise AlignError("schematic2layout.py not found (set settings.binary)")
        base, meta = self._load_run(req.layout, "layout.place", req.netlist_path)
        opts = self._stage_opts(meta, dict(req.options), placer=req.placer)
        msgs: list[str] = []
        if req.constraints is not None and req.constraints != Constraints():
            msgs.append("constraints ignored: ALIGN reads them at create time")
        # 3_pnr:gui (without --gui) writes __placements_to_run__.json that routing reloads
        argv, ignored = self._staged_argv(binary, base, meta, opts, "3_pnr:prep", "3_pnr:gui")
        if ignored:
            msgs.append(f"ignored unknown options: {', '.join(sorted(ignored))}")
        ctx.progress(0.1, "running ALIGN placement")
        res, arts, log = await self._run_stage(ctx, "place", argv, base / "work", opts)
        failed = self._stage_failure(res, "place", log, arts)
        if failed:
            failed.messages = [*msgs, *failed.messages]
            return failed
        dump = base / "work" / "3_pnr" / "__placer_dump__.json"
        if not dump.is_file():
            return LayoutRefResult(
                ok=False,
                messages=[*msgs, "ALIGN placement wrote no __placer_dump__.json"],
                artifacts=arts,
            )
        arts.insert(
            0, Artifact(kind=ArtifactKind.OTHER, path=str(dump), metadata={"format": "json"})
        )
        msgs.append(_placement_summary(dump, res.duration))
        ctx.progress(0.8, "building placement GDS")
        bb = opts.get("blackbox_dir")
        gds, note = await postprocess.placement_gds(
            tooling.align_python(binary),
            self.align_home(ctx),
            base,
            dump,
            Path(str(bb)) if bb else None,
            cancel=ctx.cancel_event,
        )
        msgs.append(note)
        update: dict[str, Any] = {"backend": "align"}
        if gds is not None:
            update["preview_path"] = str(gds)
            update["preview_cell"] = gds.name.split(".")[0]  # the variant cell, e.g. OTA_0
            arts.insert(
                0,
                Artifact(
                    kind=ArtifactKind.GDS,
                    path=str(gds),
                    metadata={"cell": gds.name.split(".")[0], "stage": "placement"},
                ),
            )
        exp_art, exp_msg = self._export_placement(base, meta, dump, ctx.pdk)
        if exp_art is not None:
            arts.insert(0, exp_art)
        msgs.append(exp_msg)
        note_mock = modelmap.mock_message(Path(meta["pdk_dir"]).name)
        if note_mock:
            msgs.append(note_mock)
        ref = req.layout.model_copy(update=update)
        return LayoutRefResult(
            ok=True, messages=msgs, artifacts=arts, layout=ref, metrics=_placement_metrics(dump)
        )

    @staticmethod
    def _export_placement(
        base: Path, meta: dict[str, Any], dump: Path, pdk: str | None
    ) -> tuple[Artifact | None, str]:
        """``placement.json``: the best placement as the neutral `Placement` (kind placement)."""
        try:
            devices: list[str] | None = None
            nl = base / "netlist" / str(meta.get("netlist_file", ""))
            if nl.is_file():
                nlobj = parse_spice(nl.read_text(errors="replace"))
                sub = nlobj.find_subckt(str(meta.get("top", "")))
                devices = [d.name for d in (sub or nlobj).devices]
            scale = 1
            layers = Path(meta["pdk_dir"]) / "layers.json"
            if layers.is_file():
                scale = int(json.loads(layers.read_text()).get("ScaleFactor", 1))
            placement, variant = align_placement.from_dump(
                json.loads(dump.read_text()), devices, scale, pdk
            )
            passives = ihp.PassiveMap.load(base)
            if passives.names():  # resistors / capacitors ALIGN got under another name
                align_placement.restore_names(placement, passives.original)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return None, f"placement export failed: {exc}"
        out = base / "placement.json"
        out.write_text(json.dumps(placement.model_dump(mode="json"), indent=1))
        n_groups = len(placement.source.groups) if placement.source else 0
        art = Artifact(
            kind=ArtifactKind.PLACEMENT,
            path=str(out),
            metadata={"format": "json", "what": "placement", "backend": "align", "cell": variant},
        )
        return art, (
            f"exported the placement of {variant}: {len(placement.placements)} primitive(s), "
            f"{n_groups} multi-device group(s) without per-device positions"
        )

    async def _route(self, req: RouteRequest, ctx: BackendContext) -> OpResult:
        binary = self.binary(ctx)
        if not binary:
            raise AlignError("schematic2layout.py not found (set settings.binary)")
        base, meta = self._load_run(req.layout, "layout.route", req.netlist_path)
        opts = self._stage_opts(meta, dict(req.options), router=req.router)
        msgs: list[str] = []
        if str(opts.get("nroutings", 1)) != "1":
            msgs.append("nroutings forced to 1 (ALIGN supports only one routing)")
        opts["nroutings"] = 1
        opts.setdefault("extract", True)  # -x: RC-extracted netlist
        if req.nets:
            msgs.append("nets ignored: ALIGN routes all nets")
        if not (base / "work" / "3_pnr" / "__placements_to_run__.json").is_file():
            raise AlignError(f"{base} has no placement; run layout.place first")
        argv, ignored = self._staged_argv(binary, base, meta, opts, "3_pnr:route", None)
        if ignored:
            msgs.append(f"ignored unknown options: {', '.join(sorted(ignored))}")
        ctx.progress(0.1, "running ALIGN routing")
        res, arts, log = await self._run_stage(ctx, "route", argv, base / "work", opts)
        failed = self._stage_failure(res, "route", log, arts)
        if failed:
            failed.messages = [*msgs, *failed.messages]
            return failed
        out_dir = Path(req.out_dir) if req.out_dir else None
        if out_dir:
            out_dir.mkdir(parents=True, exist_ok=True)
        found = self._collect(base / "work", meta["top"], ["gds", "lef"], out_dir)
        gds = next((a for a in found if a.kind == ArtifactKind.GDS), None)
        arts = found + arts
        if gds is None:
            msgs.append(f"ALIGN routing produced no GDS: {_tail(log)}")
            return LayoutRefResult(ok=False, messages=msgs, artifacts=arts)
        cell = str(gds.metadata.get("cell") or meta["top"])
        # run_dir: the align/ dir that holds netlist_lvs.sp, so LVS compares the netlist ALIGN
        # laid out (hierarchical runs, a device library or not), not the design's original
        ref = LayoutRef(
            kind="gds", path=str(gds.path), cell=cell, backend="align", run_dir=str(base)
        )
        metrics: dict[str, float | int | str] = {}
        pnr = base / "work" / "3_pnr"
        cir = pnr / f"{cell}.cir"
        if cir.is_file():
            arts.append(
                Artifact(
                    kind=ArtifactKind.SPICE,
                    path=str(cir),
                    metadata={"format": "spice", "role": "rc_extracted", "cell": cell},
                )
            )
            msgs.append(f"RC-extracted netlist: {cir}")
        elif opts.get("extract"):
            msgs.append("ALIGN wrote no RC-extracted netlist (.cir)")
        err_file = pnr / f"{cell}.errors"
        if err_file.is_file():
            summary = postprocess.read_errors(err_file)
            metrics.update(summary.metrics())
            arts.append(
                Artifact(
                    kind=ArtifactKind.OTHER,
                    path=str(err_file),
                    metadata={"format": "errors", "cell": cell},
                )
            )
            msgs.append(f"ALIGN routing check of {cell}: {summary.text()}")
        msgs.append(f"ALIGN routing produced {len(found)} files in {res.duration:.0f}s")
        note_mock = modelmap.mock_message(Path(meta["pdk_dir"]).name)
        if note_mock:
            msgs.append(note_mock)
        return LayoutRefResult(ok=True, messages=msgs, artifacts=arts, layout=ref, metrics=metrics)

    @staticmethod
    def _collect(
        workdir: Path, top: str, outputs: Sequence[str], out_dir: Path | None
    ) -> list[Artifact]:
        arts: list[Artifact] = []
        T = top.upper()
        items: list[tuple[Path, ArtifactKind, dict[str, Any]]] = []
        for out in outputs:
            if out in _OUTPUT_EXT:
                ext, kind = _OUTPUT_EXT[out]
                for p in sorted(workdir.glob(f"{T}_*.{ext}")):
                    items.append((p, kind, {"cell": p.stem, "format": ext}))
        for p in sorted((workdir / "3_pnr").glob(f"{T}_*.json")):
            items.append((p, ArtifactKind.OTHER, {"format": "json", "cell": p.stem}))
        for p, kind, meta in items:
            if out_dir:
                dest = out_dir / p.name
                shutil.copyfile(p, dest)
                p = dest
            arts.append(Artifact(kind=kind, path=str(p), metadata=meta))
        return arts


def _placement_summary(dump: Path, seconds: float) -> str:
    """One line about the placements in ``__placer_dump__.json``."""
    try:
        data = json.loads(dump.read_text())
        alternatives = data[2]
        metrics = data[3]
    except (OSError, ValueError, IndexError, TypeError):
        return f"ALIGN placement done in {seconds:.0f}s"
    text = f"ALIGN placement: {len(alternatives)} placement(s) in {seconds:.0f}s"
    best = _best_metrics(metrics)
    if best:
        shown = ", ".join(
            f"{k}={_brief(best[k])}" for k in ("cost", "hpwl", "area_norm") if k in best
        )
        text += f"; best {best.get('concrete_name', '?')}: {shown}"
    return text


def _placement_metrics(dump: Path) -> dict[str, float | int | str]:
    """Flat scalar metrics of the best placement in ``__placer_dump__.json``."""
    try:
        data = json.loads(dump.read_text())
    except (OSError, ValueError):
        return {}
    out: dict[str, float | int | str] = {}
    with contextlib.suppress(IndexError, TypeError):
        out["placements"] = len(data[2])
    best = _best_metrics(data[3] if isinstance(data, list) and len(data) > 3 else None)
    for key, val in (best or {}).items():
        if isinstance(val, int | float) and not isinstance(val, bool):
            out[key] = val
    return out


def _best_metrics(metrics: Any) -> dict[str, Any] | None:
    """Metrics dict of the lowest-cost placement (``{name: {cost, hpwl, ...}}``)."""
    if not isinstance(metrics, dict):
        return None
    rows = [m for m in metrics.values() if isinstance(m, dict) and "cost" in m]
    return min(rows, key=lambda m: m["cost"], default=None)


def _brief(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.4g}"
    if isinstance(value, (dict, list)):
        return f"<{len(value)} items>"
    return str(value)


def _models(nl: Netlist) -> set[str]:
    found = {d.model.lower() for d in nl.devices if d.model}
    for s in nl.subckts:
        found |= _models(s)
    # models defined by subckt names (hierarchical instances use X devices)
    names = {s.name.lower() for s in nl.subckts}
    return found - names


def _pdk_models(pdk: Path) -> set[str]:
    f = pdk / "models.sp"
    out: set[str] = set()
    if f.is_file():
        for line in f.read_text(errors="replace").splitlines():
            t = line.split()
            if len(t) >= 2 and t[0].lower() == ".model":
                out.add(t[1].lower())
    return out


def _tail(text: str, n: int = 5) -> str:
    return " | ".join(text.strip().splitlines()[-n:])
