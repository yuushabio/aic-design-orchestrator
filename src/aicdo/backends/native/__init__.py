"""Native layout engine (KLayout): device cells, abstracts, GDS assembly, and the host that runs
any registered placer / router / finder plugin on the problems it builds.

It owns no placement or routing algorithm: `rows`, `anneal`, `maze`, `pairs` are reference
plugins in `aicdo.plugins.reference`, resolved by name like every other plugin.

- `layout.create_from_netlist` generates every device with the IHP KLayout PCells (a KLayout
  batch script), adds gate/source/drain straps and a bulk tap, extracts the abstracts (bbox, pins,
  obstructions) and writes `<run>/problem.json` plus the device library `devices.gds`.
- `layout.place` / `layout.route` run a placer / router *plugin* on the neutral physical IR
  (`aicdo.ir.physical`), then write the result into a GDS (`placed.gds`, `routed.gds`).
- `netlist.analyze` runs a constraint-finder plugin.

The run directory is `<project>/.aicdo/designs/<name>/native/` when the design exists, else the
job run directory. State files: `problem.json`, `placement.json`, `routing.json`.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import time
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel

from aicdo.backends.base import (
    AlgorithmInfo,
    Backend,
    BackendContext,
    CapabilityInfo,
    ProbeResult,
    UnsupportedOperation,
)
from aicdo.backends.native import abstracts as absmod
from aicdo.backends.native import devices as dev
from aicdo.backends.native import geometry as geo
from aicdo.backends.native.library import adopt_library
from aicdo.backends.native.scripts import build_script
from aicdo.core import runner
from aicdo.core.binaries import Located, expand_path, locate_binary, probe_tool
from aicdo.ir import gdsbbox
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.cellspec import Constraints
from aicdo.ir.devicelib import DeviceLibrary, LibraryError
from aicdo.ir.devicelib_builder import CellEntry, DeviceLibraryBuilder, InstanceEntry
from aicdo.ir.gdslib import merge_gds
from aicdo.ir.handoff import HandoffError, apply_to_problem, library_fits, source_for_problem
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import header_ports, parse_spice
from aicdo.ir.physical import (
    Placement,
    PlacementProblem,
    Rect,
    Routing,
    Tech,
    TechError,
    build_routing_problem,
    tech_from_pdk,
)
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    LayoutRefResult,
    NetlistAnalyzeRequest,
    NetlistAnalyzeResult,
    PlaceRequest,
    RouteRequest,
)
from aicdo.pdks.model import load_pdk
from aicdo.pdks.names import IHP, SKY130
from aicdo.plugins import PluginContext, PluginError, get_plugin_registry
from aicdo.plugins.metrics import placement_metrics, routing_metrics

_OPS = ["layout.create_from_netlist", "layout.place", "layout.route", "netlist.analyze"]
_CONTROL = {
    "placer", "router", "finder", "dump_problem", "load_solution", "timeout", "pdk", "group_policy",
    "devices",
}  # fmt: skip
DEFAULT_PDK = "ihp-sg13g2"
#: Free tracks around the placed devices that the router may use (dbu).
ROUTE_MARGIN = 4400


class NativeError(Exception):
    pass


def _truthy(v: Any) -> bool:
    return v is True or str(v).lower() in {"1", "true", "yes", "on"}


def log_error_lines(log: Path, limit: int = 4) -> list[str]:
    """The distinct `ERROR` lines of a KLayout log (e.g. a PyCell's TclError)."""
    try:
        text = log.read_text(errors="replace")
    except OSError:
        return []
    out: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if "ERROR" in line and line not in out:
            out.append(line)
    return out[:limit]


def with_log_errors(msg: str, log: Path) -> str:
    """`msg` plus the log's ERROR lines and its path (the KLayout log has the real cause)."""
    lines = log_error_lines(log)
    extra = f" | KLayout log {log}" + (": " + "; ".join(lines) if lines else "")
    return msg + extra


def pycell_submodule_warning(ihp_root: str | Path) -> str | None:
    """Warning when IHP-Open-PDK's pycell4klayout-api submodule is out of sync (read-only git)."""
    import subprocess

    root = Path(ihp_root)
    try:
        res = subprocess.run(
            ["git", "-C", str(root), "submodule", "status", "--", _PYCELL_API],
            capture_output=True, text=True, timeout=5, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode == 0 and res.stdout[:1] in ("+", "-"):
        return (
            "pycell4klayout-api submodule out of sync with IHP-Open-PDK; "
            "run git submodule update --init --recursive"
        )
    return None


_PYCELL_API = "libs.tech/klayout/python/pycell4klayout-api"


def grid_instances(problem: PlacementProblem, gap_um: float = 2.0) -> list[dict[str, Any]]:
    """Row-wrapped (about square) positions for every instance; dicts for the assemble script."""
    gap = int(gap_um * problem.tech.dbu_per_um)
    items = [(i.name, problem.blocks[i.block]) for i in problem.instances]
    total = sum((b.width + gap) * (b.height + gap) for _, b in items) or 1
    row_w = max(int(total**0.5), max((b.width for _, b in items), default=0))
    out: list[dict[str, Any]] = []
    x = y = row_h = 0
    for name, b in items:
        if x and x + b.width > row_w:
            x, y, row_h = 0, y + row_h + gap, 0
        out.append(
            {
                "name": name, "cell": b.cell or b.name, "x": x, "y": y, "orient": "R0",
                "w": b.width, "h": b.height,
            }
        )  # fmt: skip
        x += b.width + gap
        row_h = max(row_h, b.height)
    return out


class NativeBackend(Backend):
    name = "native"
    title = "Native layout engine (KLayout)"

    #: Plugin used when a request and `[backends.native]` name none (config: `placer`, `router`,
    #: `finder`). Any registered plugin can be chosen; these are only the defaults.
    default_plugins: ClassVar[dict[str, str]] = {
        "placer": "rows",
        "router": "maze",
        "finder": "pairs",
    }

    #: who the device library names as its producer / device generator (a subclass that swaps the
    #: device source sets them; the library builder writes them)
    library_producer = "native"
    library_generator: str | None = None

    def __init__(self, consumer: str = "native") -> None:
        #: Whose run directory a foreign device library is copied into (MAGICAL's IHP path
        #: runs this engine as "magical").
        self.consumer = consumer

    pdks = {IHP: None, SKY130: None}

    def capabilities(self) -> dict[str, CapabilityInfo]:
        return {
            "layout.create_from_netlist": CapabilityInfo(
                features={
                    "ref": "native",
                    "ref_label": "native engine",
                    # gallery: one item per netlist device, from the run's problem.json
                    "gallery": {"items": "problem"},
                    # a subcircuit instance whose subckt is an abstract block is placed and
                    # routed as one fixed cell of the block's GDS (an `abstract` library entry)
                    "abstracts": True,
                    "devices": ["sg13_lv_nmos", "sg13_lv_pmos", "rsil", "rppd"],
                    "devices_sky130A": [
                        "sky130_fd_pr__nfet_01v8",
                        "sky130_fd_pr__pfet_01v8",
                    ],
                },
                note="IHP PCells via KLayout (sky130A: built-in MOS generator); writes "
                "problem.json and devices.gds",
            ),
            "layout.place": CapabilityInfo(
                features={
                    "plugins": "placer",
                    "dump_problem": True,
                    "load_solution": True,
                    "consumes_device_library": True,
                },
                note="options.placer=<plugin> (any registered placer; default from config) "
                "+ plugin options; writes placed.gds; places any backend's device library "
                "(copied into the native run directory)",
            ),
            "layout.route": CapabilityInfo(
                features={
                    "plugins": "router",
                    "dump_problem": True,
                    "load_solution": True,
                    "placement_from": True,
                    "handoff_fallback": "on native IHP devices rebuilt from the netlist",
                    "handoff_library": "on the {producer} device library's own cells (copied "
                    "into native's run directory, one position per library instance)",
                    # native devices exist only for IHP (substring of the PDK name)
                    "handoff_only_pdk": "ihp",
                    "handoff_only_pdk_label": "IHP",
                },
                note="options.router=<plugin> (any registered router; default from config); "
                "writes routed.gds + routing.json; placement_path routes a placement of another "
                "backend on native devices",
            ),
            "netlist.analyze": CapabilityInfo(
                features={"plugins": "constraint_finder"},
                note="finder=<plugin> (any registered finder; default from config)",
            ),
        }

    # ------------------------------------------------------------ helpers

    @staticmethod
    def _klayout(ctx: BackendContext) -> str:
        found = ctx.settings.get("klayout") or ctx.settings.get("binary")
        return expand_path(found) if found else shutil.which("klayout") or "klayout"

    @staticmethod
    def _located(ctx: BackendContext) -> Located:
        key = "klayout" if ctx.settings.get("klayout") else "binary"
        return locate_binary(
            ctx.settings.get("klayout") or ctx.settings.get("binary"),
            "klayout",
            label=f"[backends.native] {key}",
        )

    @staticmethod
    def _pdk_name(ctx: BackendContext, pdk: str | None = None) -> str:
        return pdk or ctx.pdk or DEFAULT_PDK

    @staticmethod
    def _pdk_root(ctx: BackendContext, pdk: str | None = None) -> Path:
        """Root of the (design's) PDK: its own entry of `ctx.pdk_roots`, else `ctx.pdk_root`."""
        root = ctx.pdk_roots.get(pdk or "") if pdk else None
        root = root or ctx.pdk_root
        if not root:
            raise NativeError("the native engine needs the PDK root (pdk_root in the config)")
        return Path(root).expanduser()

    def _tech(self, ctx: BackendContext, pdk: str | None) -> Tech:
        name = self._pdk_name(ctx, pdk)
        root = self._pdk_root(ctx, name)
        try:
            return tech_from_pdk(load_pdk(name, root, ctx.pdk_roots), root)
        except (TechError, FileNotFoundError, ValueError) as exc:
            raise NativeError(f"cannot build the tech: {exc}") from exc

    async def algorithms(self, kind: str, ctx: BackendContext) -> list[AlgorithmInfo]:
        """The placer / router plugins of the registry, options from each plugin's `Options`."""
        if kind == "cell":
            return [
                AlgorithmInfo(
                    name="ihp_pcells",
                    label="IHP PCells",
                    description="Every device from the IHP SG13G2 KLayout PCells (sg13_lv_nmos, "
                    "sg13_lv_pmos, rsil, rppd), run through KLayout; a poly bar, contacts and "
                    "Metal1 straps are added around the PCell.",
                    options_schema={
                        "type": "object",
                        "properties": {
                            "lvs_drawn_w": {
                                "type": "boolean",
                                "default": False,
                                "title": "LVS uses the drawn W",
                                "description": "When a PCell cannot draw the netlist's W (finger "
                                "width snapped to its grid), write the drawn W into "
                                "netlist_lvs.sp so LVS matches. Off: the netlist W is kept and "
                                "LVS reports the mismatch. Either way the result warns.",
                            },
                            "accept_w_mismatch": {
                                "type": "boolean",
                                "default": False,
                                "title": "Accept a materially different drawn W",
                                "description": "A device cell must draw the netlist's finger "
                                "width (within the PCell's grid snap: 10 nm per finger or 1% of "
                                "W) or the create fails naming the device (e.g. a finger wider "
                                "than the PCell's maximum 10 um). On: draw what the PCell draws "
                                "and warn instead (use with lvs_drawn_w to compare LVS).",
                            },
                            "raise_ng_to_fit": {
                                "type": "boolean",
                                "default": False,
                                "title": "Raise the finger count to fit the PCell's maximum "
                                "finger width",
                                "description": "A transistor whose finger width W/ng is above "
                                "the PCell's maximum (10 um) is drawn with the smallest larger "
                                "ng that fits (total W and L unchanged; ng * m within the "
                                "PCell's maximum 100). One warning per device; netlist_lvs.sp "
                                "uses the drawn ng and finger_changes.json lists the changes. "
                                "Off: such a device fails the create.",
                            },
                            "lvs_drawn_l": {
                                "type": "boolean",
                                "default": False,
                                "title": "LVS uses the drawn L",
                                "description": "When a PCell cannot draw the netlist's L (clamped "
                                "to its minimum or snapped to its grid), write the drawn L into "
                                "netlist_lvs.sp so LVS matches. Off: the netlist L is kept and "
                                "LVS reports the mismatch. Either way the result warns.",
                            },
                            "sizing": {
                                "type": "string",
                                "title": "Sizing sidecar (JSON)",
                                "description": "Path to an aicdo.sizing/1 JSON file that fixes "
                                "the cell structure per device: transistor fingers, resistor "
                                "segments, capacitor matrix. W, L, resistor w / l and capacitor "
                                "plate area never change and the netlist is not rewritten. "
                                "Writes sizing_applied.json. Unset: unchanged behaviour.",
                            },
                            "sizing_partial": {
                                "type": "boolean",
                                "default": False,
                                "title": "Sizing may leave devices out",
                                "description": "Off: every transistor, resistor and capacitor "
                                "must have an entry in the sizing file. On: the others are "
                                "drawn as without sizing.",
                            },
                            "abstract_halo": {
                                "type": "number",
                                "title": "Abstract block halo (um)",
                                "description": "Free space added around each abstract block's "
                                "shapes. Default: half the PDK's well spacing (ihp-sg13g2 "
                                "0.31, sky130A 0.635), so abutting blocks keep it.",
                            },
                        },
                    },
                    default=True,
                )
            ]
        if kind not in ("placer", "router"):
            return []
        from aicdo.backends.algorithms import flat_schema

        default = self._default_plugin(kind, ctx)
        out = []
        for info in get_plugin_registry(ctx.project_root).list_plugins(kind):
            out.append(
                AlgorithmInfo(
                    name=info.name,
                    label=f"{info.name}: {info.title}" if info.title != info.name else info.name,
                    group=info.group,
                    provider=info.provider,
                    description=info.description,
                    options_schema=flat_schema(info.options_schema),
                    default=info.name == default,
                    available=info.error is None,
                    reason=info.error or "",
                )
            )
        return out

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        loc = self._located(ctx)
        version, reason = await probe_tool(
            loc, ["-b", "-v"], r"KLayout\s+(\d+(?:\.\d+)+)", label="[backends.native] binary"
        )
        details: dict[str, Any] = {"klayout": loc.path}
        ihp_root = ctx.pdk_roots.get("ihp-sg13g2") or ctx.pdk_root
        if ihp_root:
            lib = Path(ihp_root) / "libs.tech/klayout/python/sg13g2_pycell_lib"
            details["pycell_lib"] = str(lib) if lib.is_dir() else None
            warn = pycell_submodule_warning(ihp_root)
            if warn:
                details["warning"] = warn
        return ProbeResult(
            available=version is not None, version=version, details=details, reason=reason
        )

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op not in _OPS:
            raise UnsupportedOperation(self.name, op)
        try:
            if op == "layout.create_from_netlist" and isinstance(request, CreateFromNetlistRequest):
                return await self._create(request, ctx)
            if op == "layout.place" and isinstance(request, PlaceRequest):
                return await self._place(request, ctx)
            if op == "layout.route" and isinstance(request, RouteRequest):
                return await self._route(request, ctx)
            if op == "netlist.analyze" and isinstance(request, NetlistAnalyzeRequest):
                return await self._analyze(request, ctx)
        except (NativeError, dev.DeviceError, geo.PlacementError, PluginError, HandoffError) as exc:
            return OpResult(ok=False, messages=[f"native {op} failed: {exc}"])
        except (OSError, ValueError) as exc:
            return OpResult(ok=False, messages=[f"native {op} failed: {type(exc).__name__}: {exc}"])
        raise UnsupportedOperation(self.name, op, "unexpected request type")

    async def _run_script(
        self,
        name: str,
        params: dict[str, Any],
        ctx: BackendContext,
        work: Path,
        pdk: str | None = None,
    ) -> dict[str, Any]:
        """Run a native pya script in `work`; returns its result JSON or raises NativeError."""
        work.mkdir(parents=True, exist_ok=True)
        pdk = self._pdk_name(ctx, pdk)
        script = work / f"{name}.py"
        script.write_text(build_script(name, pdk))
        pfile, rfile, log = (
            work / f"{name}.params.json",
            work / f"{name}.result.json",
            work / f"{name}.log",
        )
        pfile.write_text(json.dumps(params))
        rfile.unlink(missing_ok=True)
        argv = [self._klayout(ctx), "-b", "-nc", "-zz", "-r", str(script)]
        argv += ["-rd", f"params={pfile}", "-rd", f"result={rfile}"]
        # IHP: the PCell library and technology come from the PDK's KLayout directory. sky130
        # needs neither (its PCells need gdsfactory and are not used).
        env = (
            {}
            if pdk.lower().startswith("sky130")
            else {"KLAYOUT_PATH": str(self._pdk_root(ctx, pdk) / "libs.tech" / "klayout")}
        )
        res = await runner.run_tool(
            argv, cwd=work, env=env, timeout=float(ctx.settings.get("timeout", 600)),
            log_path=log, cancel_event=ctx.cancel_event,
        )  # fmt: skip
        data: dict[str, Any] = {}
        if rfile.is_file():
            try:
                data = json.loads(rfile.read_text())
            except ValueError:
                data = {}
        if res.ok and data.get("ok"):
            return data
        msg = str(data.get("error") or res.error or f"klayout {name} failed")
        raise NativeError(with_log_errors(msg, log))

    # ------------------------------------------------------------ run dir state

    @staticmethod
    def _run_dir_of(layout: LayoutRef) -> Path:
        """The native run directory of a native ref, or of a GDS written by one."""
        if layout.kind == "native" and layout.run_dir:
            return Path(layout.run_dir)
        if layout.kind == "gds" and layout.path:
            cand = Path(layout.path).resolve().parent
            if (cand / "problem.json").is_file():
                return cand
        raise NativeError(
            f"needs a native layout (from layout.create_from_netlist on the native backend), "
            f"got kind={layout.kind!r}"
        )

    @staticmethod
    def _load_problem(run: Path) -> tuple[PlacementProblem, dict[str, Any]]:
        f = run / "problem.json"
        if not f.is_file():
            raise NativeError(f"{run} has no problem.json; run layout.create_from_netlist")
        data = json.loads(f.read_text())
        return PlacementProblem.model_validate(data["problem"]), data

    @staticmethod
    def _artifact(path: Path, kind: ArtifactKind = ArtifactKind.OTHER, **meta: Any) -> Artifact:
        return Artifact(kind=kind, path=str(path), metadata=meta)

    def _default_plugin(self, kind: str, ctx: BackendContext) -> str:
        """The plugin a stage runs when none is named: `[backends.<name>] <kind> = "..."`, else
        the class default."""
        return str(ctx.settings.get(kind) or self.default_plugins[kind])

    @staticmethod
    def _plugin_options(opts: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in opts.items() if k not in _CONTROL}

    # ------------------------------------------------------------ create

    async def _create(self, req: CreateFromNetlistRequest, ctx: BackendContext) -> OpResult:
        opts: dict[str, Any] = dict(req.options)
        if req.netlist_text is not None:
            text = req.netlist_text
        else:
            path = Path(str(req.netlist_path))
            if not path.is_file():
                raise NativeError(f"netlist_path not found: {path}")
            text = path.read_text(errors="replace")
        nl = parse_spice(text)
        circuit = dev.pick_circuit(nl, req.top, text)
        pdk = self._pdk_name(ctx, str(opts["pdk"]) if "pdk" in opts else None)
        # A netlist without `.subckt` (xschem top-level devices) is wrapped as a subckt named
        # after the layout's top cell: the commented `**.subckt` name, else the design name.
        cell = req.top or circuit.name or header_ports(text)[0] or req.name
        circuit = dev.wrap_toplevel(circuit, text, cell)
        # Subcircuit instances whose subckt is an abstract block are placed as that block's GDS
        # cell; every other instance must be a device of the engine (its own error otherwise).
        abs_names = {b.subckt_name.lower() for b in req.abstracts}
        known = self._device_models(pdk)
        # Subcircuits the netlist defines (and that are no abstract block) are expanded here,
        # once, into path-named devices: everything after (specs, LVS, problem) is flat.
        circuit, expanded = absmod.expand_subckts(circuit, text, frozenset(abs_names | known))
        if expanded:
            text = circuit.to_spice()
        # resistors / capacitors with m > 1 become m parallel devices (transistors get fingers)
        circuit, mult_expanded = dev.expand_multipliers(circuit, pdk)
        if mult_expanded:
            text = circuit.to_spice()
        finger_changes: list[dict[str, Any]] = []
        if opts.get("raise_ng_to_fit", False) and dev.device_lib(pdk).pdk != dev.SKY130_PDK:
            py = self._pdk_root(ctx, pdk) / "libs.tech/klayout/python"
            circuit, finger_changes = dev.raise_fingers_to_fit(
                circuit, pdk, lambda pc: dev.pcell_limits(py, pc)
            )
            if finger_changes:
                text = circuit.to_spice()
        abs_devs, rest = absmod.split_devices(circuit, abs_names)
        specs_rest: list[dev.DeviceSpec] = []
        if rest:
            only_rest = circuit.model_copy(update={"devices": rest})
            specs_rest = self._device_specs(only_rest, pdk, opts)
        sizing: dev.Sizing | None = None
        if opts.get("sizing"):
            if dev.device_lib(pdk).pdk != dev.IHP_PDK:
                raise dev.DeviceError(f"option sizing is supported on {dev.IHP_PDK} only")
            sizing_path = Path(expand_path(str(opts["sizing"])))
            if not sizing_path.is_absolute() and not sizing_path.is_file():
                sizing_path = Path(ctx.project_root) / sizing_path
            sizing = dev.load_sizing(sizing_path)
            py = self._pdk_root(ctx, pdk) / "libs.tech/klayout/python"
            specs_rest = dev.apply_sizing(
                specs_rest, sizing, mult_expanded, lambda key: dev.pdk_tech_nm(py, key),
                _truthy(opts.get("sizing_partial", False)),
            )  # fmt: skip
        tech = self._tech(ctx, pdk)

        if req.out_dir:
            run = Path(req.out_dir)
        else:
            design_dir = Path(ctx.project_root) / ".aicdo" / "designs" / req.name
            run = (design_dir if design_dir.is_dir() else Path(ctx.run_dir)) / "native"
        shutil.rmtree(run, ignore_errors=True)
        run.mkdir(parents=True, exist_ok=True)
        (run / "netlist.sp").write_text(text)

        loaded, abs_msgs = self._load_abstracts(req.abstracts, abs_devs, tech, text, run, opts)
        abs_specs = []
        for d in abs_devs:
            blk = loaded[(d.model or "").lower()]
            abs_specs.append(
                dev.DeviceSpec(
                    d.name, blk.key, "abstract", {}, absmod.abstract_instance_pins(d, blk)
                )
            )
        absmod.check_abstract_multipliers(abs_devs, loaded)
        order = {d.name: i for i, d in enumerate(circuit.devices)}
        specs = sorted([*specs_rest, *abs_specs], key=lambda sp: order[sp.name])
        if not specs:
            raise dev.DeviceError("the circuit has no devices")

        unique = {s.block: s.script_spec() for s in specs_rest}
        sky130 = dev.device_lib(pdk).pdk == dev.SKY130_PDK
        ctx.progress(
            0.1,
            f"generating {len(unique)} device cell(s) "
            + ("with the sky130 MOS generator" if sky130 else "with the IHP PCells")
            + (f", {len(loaded)} abstract block(s)" if loaded else ""),
        )
        root = self._pdk_root(ctx, pdk)
        data: dict[str, Any] = {"blocks": {}, "w_eff": {}}
        if unique:
            data = await self._generate_devices(list(unique.values()), root, run, ctx, pdk, opts)
        if loaded:
            self._merge_abstract_cells(run, loaded, tech)
            data["blocks"] = {**data["blocks"], **{a.key: a.geometry for a in loaded.values()}}
        widths = dev.drawn_widths(specs_rest, data.get("w_eff", {}))
        use_drawn = bool(opts.get("lvs_drawn_w", False))
        # a cell that draws a materially different W is an error, not a warning (opt-in below)
        bad_w = dev.width_mismatches(specs_rest, data.get("w_eff", {}), data.get("w_max", {}))
        if bad_w and not opts.get("accept_w_mismatch", False):
            raise dev.DeviceError(
                "; ".join(bad_w) + " (option accept_w_mismatch accepts the drawn W)"
            )
        # LVS is flat: a circuit with abstract blocks is compared against its expansion
        lvs_circuit = absmod.flat_lvs_netlist(circuit, text, loaded) if loaded else circuit
        sizing_rec: dict[str, Any] | None = None
        if sizing is not None:
            sizing_rec = dev.sizing_record(specs_rest, sizing, data.get("sized", {}))
            lvs_circuit = dev.sizing_lvs_circuit(lvs_circuit, specs_rest)
        lengths = dev.drawn_lengths(specs_rest, data.get("l_eff", {}))
        use_drawn_l = bool(opts.get("lvs_drawn_l", False))
        lvs_text = self._lvs_spice(
            lvs_circuit,
            pdk,
            widths if use_drawn else None,
            lengths if use_drawn_l else None,
        )
        (run / "netlist_lvs.sp").write_text(lvs_text)
        problem = dev.build_problem(cell, tech, specs, data["blocks"], req.constraints)
        _, cons_msgs = dev.remap_constraints(req.constraints, [s.name for s in specs])
        for b in problem.blocks.values():
            b.gds_path = "devices.gds"
        # abstract blocks are fixed entries of the library beside the devices
        library, lib_msgs = self._write_library(
            run, pdk, cell, specs, circuit, text, lvs_text, problem, tech, loaded
        )
        lib_msgs = [*abs_msgs, *lib_msgs]
        pin_msgs: list[str] = [
            f"warning: {n}: the PCell draws W={w * 1e6:g}u (finger width on its grid), not the "
            + (
                "netlist's; netlist_lvs.sp uses the drawn W (lvs_drawn_w)"
                if use_drawn
                else "netlist's; LVS will report the W mismatch (set lvs_drawn_w to compare "
                "against the drawn W)"
            )
            for n, w in widths.items()
        ]
        nl_l = {s.name: float(s.params["l"]) for s in specs_rest}
        for n, length in lengths.items():
            pin_msgs.append(
                f"warning: {n}: netlist L={nl_l[n] * 1e9:g} nm, the PCell draws "
                f"L={length * 1e9:g} nm (clamped to its minimum or snapped to its grid); "
                + (
                    "netlist_lvs.sp uses the drawn L (lvs_drawn_l)"
                    if use_drawn_l
                    else "LVS will report the L mismatch unless lvs_drawn_l is set"
                )
            )
        pin_msgs += [f"warning: {m} (accepted by accept_w_mismatch)" for m in bad_w]
        pin_msgs += [dev.finger_change_message(c) for c in finger_changes]
        pin_msgs += dev.spacing_messages(data.get("drc", {}), specs_rest)
        for n, (want, got) in dev.drawn_fingers(specs_rest, data.get("ng_eff", {})).items():
            pin_msgs.append(
                f"warning: {n}: the netlist asks for {want} fingers, the PCell draws {got} (it "
                "caps the finger count) at the same total W; LVS (flat W) is unaffected"
            )
        if mult_expanded:
            pin_msgs.append(
                f"{', '.join(mult_expanded)}: m > 1 on a resistor / capacitor: m parallel "
                "devices <name>_m<k>; netlist.sp and netlist_lvs.sp carry them as written out"
            )
        pin_msgs += cons_msgs
        pin_msgs += lib_msgs
        ref = LayoutRef(
            kind="native", backend="native", run_dir=str(run), cell=cell,
            device_lib=str(run / "device_lib.json") if library else None,
        )  # fmt: skip
        arts = [
            self._artifact(run / "problem.json", format="json"),
            self._artifact(run / "netlist_lvs.sp", ArtifactKind.SPICE, what="lvs netlist"),
            self._artifact(run / "devices.gds", ArtifactKind.GDS, cell="devices"),
        ]
        if finger_changes:
            (run / "finger_changes.json").write_text(json.dumps(finger_changes, indent=2))
            arts.append(
                self._artifact(
                    run / "finger_changes.json", format="json", what="finger_changes",
                    finger_changes=finger_changes,
                )  # fmt: skip
            )
        if library:
            arts.insert(
                0, self._artifact(run / "device_lib.json", format="json", what="device_library")
            )
        msgs = [
            f"native: {len(specs)} device(s), {len(unique)} distinct cell(s)"
            + (f", {len(loaded)} abstract block(s)" if loaded else "")
            + f"; run dir {run}",
            *pin_msgs,
        ]
        if sizing is not None and sizing_rec is not None:
            (run / "sizing_applied.json").write_text(json.dumps(sizing_rec, indent=2))
            arts.append(
                self._artifact(
                    run / "sizing_applied.json",
                    format="json",
                    what="sizing_applied",
                    sizing=sizing_rec["sizing"],
                )  # fmt: skip
            )
            msgs.append(
                f"sizing: {len(sizing_rec['devices'])} device(s) sized from {sizing.path} "
                f"(sha256 {sizing.sha256[:12]})"
            )
        if library:
            msgs.append(
                f"device library: {library.instance_count} instance(s) of {len(library.devices)} "
                f"device cell(s), producer {self.library_producer}"
            )
        preview = run / "devices_preview.gds"
        try:
            await self._devices_preview(ctx, run, problem, cell, preview, pdk)
        except NativeError as exc:  # the preview is a convenience; the devices are the result
            msgs.append(f"no device preview: {exc}")
        else:
            ref = ref.model_copy(
                update={"preview_path": str(preview), "preview_cell": f"{cell}_devices"}
            )
            if library:
                library.preview = "devices_preview.gds"
                library.save(run)
            arts.append(self._artifact(preview, ArtifactKind.GDS, cell=f"{cell}_devices"))
        return LayoutRefResult(ok=True, messages=msgs, artifacts=arts, layout=ref)

    @staticmethod
    def _load_abstracts(
        blocks: list[AbstractBlock],
        instances: list[Any],
        tech: Tech,
        top_text: str,
        run: Path,
        opts: dict[str, Any],
    ) -> tuple[dict[str, absmod.LoadedAbstract], list[str]]:
        """The abstract blocks the circuit instantiates, by lower-case subcircuit name, with a
        message per abstract that is declared but not used."""
        by_name: dict[str, AbstractBlock] = {}
        for b in blocks:
            key = b.subckt_name.lower()
            if key in by_name:
                raise absmod.AbstractError(
                    f"abstract subcircuit {b.subckt_name!r} is declared twice "
                    f"(cells {by_name[key].cell!r} and {b.cell!r})"
                )
            by_name[key] = b
        used = {(d.model or "").lower() for d in instances}
        override: float | None = None
        if opts.get("abstract_halo") is not None:
            try:
                override = float(opts["abstract_halo"])
            except (TypeError, ValueError):
                raise absmod.AbstractError(
                    f"option abstract_halo={opts['abstract_halo']!r} is not a number (um)"
                ) from None
        halo, halo_warning = absmod.halo_for(tech, override)
        loaded = {
            k: absmod.load_abstract(b, tech, top_text, run / "abstracts", halo)
            for k, b in by_name.items()
            if k in used
        }
        msgs = [halo_warning] if halo_warning and loaded else []
        msgs += [m for a in loaded.values() for m in a.messages]
        msgs += [
            f"warning: abstract block {b.cell!r} (subcircuit {b.subckt_name}) is declared but "
            "the circuit has no instance of it: not used"
            for k, b in by_name.items()
            if k not in used
        ]
        for a in loaded.values():
            g = a.geometry
            msgs.append(
                f"abstract {a.block.cell}: {g['width'] / tech.dbu_per_um:g} x "
                f"{g['height'] / tech.dbu_per_um:g} um, {len(g['pins'])} pin(s), "
                f"{len(g['obstructions'])} obstruction(s)"
            )
        return loaded, msgs

    @staticmethod
    def _merge_abstract_cells(
        run: Path, loaded: dict[str, absmod.LoadedAbstract], tech: Tech
    ) -> None:
        """Add the abstracts' cells to `<run>/devices.gds` (the library GDS of the run)."""
        lib = run / "devices.gds"
        sources = ([lib] if lib.is_file() else []) + [a.gds_file for a in loaded.values()]
        tmp = run / "devices.tmp.gds"
        try:
            merge_gds(sources, tmp, tech.dbu_per_um)
        except (OSError, ValueError) as exc:
            raise NativeError(f"cannot add the abstract cells to devices.gds: {exc}") from exc
        tmp.replace(lib)

    def _lvs_spice(
        self,
        circuit: Any,
        pdk: str,
        widths: dict[str, float] | None,
        lengths: dict[str, float] | None = None,
    ) -> str:
        """The LVS netlist text (a subclass that draws other devices may spell them differently)."""
        return dev.lvs_spice(circuit, pdk, widths, lengths)

    def _device_models(self, pdk: str) -> frozenset[str]:
        """Lower-case model names this engine draws as devices (a subclass with another device
        source names its own); any other `X` instance is a subcircuit."""
        return dev.device_lib(pdk).models()

    def _device_specs(self, circuit: Any, pdk: str, opts: dict[str, Any]) -> list[dev.DeviceSpec]:
        """The device specs of the circuit (a subclass may restrict or adapt them)."""
        del opts
        return dev.specs_from_netlist(circuit, pdk)

    async def _generate_devices(
        self,
        unique: list[dict[str, Any]],
        root: Path,
        run: Path,
        ctx: BackendContext,
        pdk: str,
        opts: dict[str, Any],
    ) -> dict[str, Any]:
        """Write `<run>/devices.gds`; returns `{"blocks": abstracts, "w_eff": drawn widths,
        "l_eff": drawn gate lengths}`.
        Here: the PDK's KLayout PCells (a subclass may generate the devices itself)."""
        del opts
        tech = self._tech(ctx, pdk)
        return await self._run_script(
            "devices",
            {
                "pdk_python": str(root / "libs.tech/klayout/python"),
                "tech": "sg13g2",
                "out_gds": str(run / "devices.gds"),
                "devices": unique,
                # routing layers' minimum spacing (dbu): each cell is checked at creation
                "spacing": {
                    f"{lay.gds_layer}:{lay.gds_datatype}": lay.spacing for lay in tech.layers
                },
            },
            ctx,
            run,
            pdk,
        )

    def _write_library(
        self,
        run: Path,
        pdk: str,
        cell: str,
        specs: list[dev.DeviceSpec],
        circuit: Any,
        source_text: str,
        lvs_text: str,
        problem: PlacementProblem,
        tech: Tech,
        abstracts: dict[str, absmod.LoadedAbstract] | None = None,
    ) -> tuple[DeviceLibrary, list[str]]:
        """`device_lib.json` and its files, through the generic `DeviceLibraryBuilder`: native
        only says which cells it made (one device each) and where the instances connect.
        An instance of an abstract block is an entry of kind `abstract`: the abstract's own GDS
        cell, its pins and box, no model or parameters (LVS stays the flat expansion)."""
        lvs = parse_spice(lvs_text)
        lvs_devs = (lvs.subckts[0] if lvs.subckts else lvs).devices
        if abstracts:
            # the LVS netlist is the flat expansion (the abstracts' bodies sit in it): the card
            # of an own device is found by name (`dev.lvs_spice` renames `X<n>` to `M<n>`)
            by_name = {d.name: d for d in lvs_devs}

            def _card(name: str) -> Any:
                alt = name[1:] if name[1:2].upper() == "M" else "M" + name[1:]
                return by_name.get(name) or by_name.get(alt)

            lvs_devs = [None if sp.kind == "abstract" else _card(sp.name) for sp in specs]  # type: ignore[misc]
        lb = DeviceLibraryBuilder(
            producer=self.library_producer, pdk=pdk, cell=cell, tech=tech,
            ports=list(circuit.ports), dbu_per_um=tech.dbu_per_um,
            generator=self.library_generator,
        )  # fmt: skip
        seen: set[str] = set()
        src_of = {d.name: d for d in circuit.devices}
        devs = (
            [(sp, src_of[sp.name], lv) for sp, lv in zip(specs, lvs_devs, strict=True)]
            if abstracts
            else list(zip(specs, circuit.devices, lvs_devs, strict=False))
        )
        for spec, src, lv in devs:
            blk = problem.blocks[spec.block]
            if spec.kind == "abstract":
                if spec.block not in seen:
                    seen.add(spec.block)
                    lb.add_cell(
                        CellEntry(
                            block=spec.block, cell=blk.cell or blk.name, width=blk.width,
                            height=blk.height, pins=blk.pins, obstructions=blk.obstructions,
                            pin_order=list(spec.nets), kind="abstract",
                        )
                    )  # fmt: skip
                lb.add_instance(InstanceEntry(name=spec.name, block=spec.block, nets=spec.nets))
                continue
            if spec.block not in seen:
                seen.add(spec.block)
                lb.add_cell(
                    CellEntry(
                        block=spec.block, cell=blk.cell or blk.name, width=blk.width,
                        height=blk.height, pins=blk.pins, obstructions=blk.obstructions,
                        pin_order=[*spec.nets, *spec.body], model=(lv or src).model,
                        params=dict((lv or src).params), unlaid=list(spec.body),
                    )
                )  # fmt: skip
            lb.add_instance(
                InstanceEntry(name=spec.name, block=spec.block, nets={**spec.nets, **spec.body})
            )
        return lb.write(run, netlist=source_text, netlist_lvs=lvs_text, problem=problem)

    async def _devices_preview(
        self,
        ctx: BackendContext,
        run: Path,
        problem: PlacementProblem,
        cell: str,
        out: Path,
        pdk: str,
    ) -> None:
        """`<cell>_devices`: every device instance in a wrapped row, for viewing before placing."""
        await self._run_script(
            "assemble",
            {
                "lib_gds": str(run / "devices.gds"),
                "top": f"{cell}_devices",
                "instances": grid_instances(problem),
                "out_gds": str(out),
            },
            ctx,
            run,
            pdk,
        )

    # ------------------------------------------------------------ assemble

    async def _assemble(
        self,
        ctx: BackendContext,
        run: Path,
        data: dict[str, Any],
        problem: PlacementProblem,
        placement: Placement,
        out_gds: Path,
        boxes: list[dict[str, Any]] | None = None,
        texts: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        placed = placement.by_name()
        insts = []
        for inst in problem.instances:
            blk = problem.blocks[inst.block]
            pl = placed[inst.name]
            insts.append(
                {
                    "name": inst.name, "cell": blk.cell or blk.name, "x": pl.x, "y": pl.y,
                    "orient": pl.orient, "w": blk.width, "h": blk.height,
                }
            )  # fmt: skip
        return await self._run_script(
            "assemble",
            {
                "lib_gds": str(run / data["library"]["gds"]),
                "top": data["cell"],
                "instances": insts,
                "boxes": boxes or [],
                "close": geo.close_spacing(problem.tech) if boxes else {},
                "texts": texts or [],
                "out_gds": str(out_gds),
            },
            ctx,
            run,
        )

    # ------------------------------------------------------------ place

    async def _place(self, req: PlaceRequest, ctx: BackendContext) -> OpResult:
        adopted = adopt_library(req.layout, self.consumer, ctx, req.name)
        if adopted is not None:
            req = req.model_copy(update={"layout": adopted})
        run = self._run_dir_of(req.layout)
        problem, data = self._load_problem(run)
        opts: dict[str, Any] = dict(req.options)
        if req.constraints is not None:
            remapped, cmsgs = dev.remap_constraints(
                req.constraints, [i.name for i in problem.instances]
            )
            problem.constraints = remapped or req.constraints
            for m in cmsgs:
                ctx.log(m)
        name = str(req.placer or opts.get("placer") or self._default_plugin("placer", ctx))
        popts = self._plugin_options(opts)

        if req.dump_problem or _truthy(opts.get("dump_problem")):
            f = run / "placement_problem.json"
            f.write_text(json.dumps(problem.model_dump(mode="json"), indent=1))
            return LayoutRefResult(
                ok=True,
                messages=[f"wrote placement problem {f}; stopped (dump_problem)"],
                artifacts=[self._artifact(f, format="json", what="placement_problem")],
                layout=req.layout,
            )

        t0 = time.monotonic()
        solution = req.load_solution or opts.get("load_solution")
        if solution:
            raw = Path(str(solution)).expanduser()
            if not raw.is_file():
                raise NativeError(f"load_solution not found: {raw}")
            placement = Placement.model_validate_json(raw.read_text())
            name = f"file:{raw.name}"
        else:
            ctx.progress(0.1, f"placer {name}")
            reg = get_plugin_registry(ctx.project_root)
            pctx = _thread_safe(PluginContext.from_backend(ctx))
            pctx.run_dir = run / "placer"
            placement = await asyncio.to_thread(reg.place, name, problem, popts, pctx)
        placement, moved = geo.legalize(problem, placement)
        ctx.log(f"legalisation: {len(moved)} instance move(s) to clear overlaps")
        metrics: dict[str, float | int | str] = dict(placement_metrics(problem, placement).flat())
        metrics["placer_runtime_s"] = round(time.monotonic() - t0, 3)
        placement.metrics = metrics
        placement.source = source_for_problem(problem, placement, "native", ctx.pdk)
        (run / "placement.json").write_text(json.dumps(placement.model_dump(mode="json"), indent=1))
        (run / "routing.json").unlink(missing_ok=True)

        ctx.progress(0.7, "assembling placed GDS")
        out = run / "placed.gds"
        await self._assemble(ctx, run, data, problem, placement, out)
        ref = LayoutRef(
            kind="native",
            backend="native",
            run_dir=str(run),
            cell=data["cell"],
            preview_path=str(out),
            device_lib=req.layout.device_lib,
        )
        msgs = [
            f"placer {name}: {len(placement.placements)} instance(s) placed",
            *placement.messages,
        ]
        arts = [
            self._artifact(out, ArtifactKind.GDS, cell=data["cell"]),
            self._artifact(
                run / "placement.json", ArtifactKind.PLACEMENT, format="json", what="placement"
            ),
        ]
        return LayoutRefResult(ok=True, messages=msgs, artifacts=arts, layout=ref, metrics=metrics)

    # ------------------------------------------------------------ route

    async def _adopt_placement(
        self, req: RouteRequest, ctx: BackendContext
    ) -> tuple[Path, PlacementProblem, dict[str, Any], Placement, list[str], list[Artifact]]:
        """Placement handoff: build this engine's own devices for the netlist (unless the layout
        is already a native run), then apply a placement made by another backend to them."""
        raw = Path(str(req.placement_path)).expanduser()
        if not raw.is_file():
            raise NativeError(f"placement_path not found: {raw}")
        foreign = Placement.model_validate_json(raw.read_text())
        opts: dict[str, Any] = dict(req.options)
        msgs: list[str] = []
        arts: list[Artifact] = []
        why_not = ""
        run: Path | None
        try:
            run = self._run_dir_of(req.layout)
        except NativeError:
            run, why_not = self._library_run(req, foreign, ctx)
            if run is not None:
                who = foreign.source.backend if foreign.source else "another backend"
                msgs.append(
                    f"routes the {who} placement on the device library's own cells "
                    "(one position per library instance)"
                )
        if run is None:
            if not req.netlist_path:
                raise NativeError(
                    "routing a placement of another backend needs the design's netlist "
                    "(netlist_path) to build the native devices"
                ) from None
            made = await self._create(
                CreateFromNetlistRequest(
                    netlist_path=req.netlist_path,
                    name=req.name or "handoff",
                    top=req.top,
                    constraints=req.constraints,
                    abstracts=req.abstracts,
                    out_dir=str(Path(ctx.run_dir) / "native"),
                ),
                ctx,
            )
            ref = made.layout if isinstance(made, LayoutRefResult) else None
            run = Path(str(ref.run_dir)) if ref and ref.run_dir else Path(ctx.run_dir) / "native"
            arts += [a for a in made.artifacts if a.kind == ArtifactKind.SPICE]
            who = foreign.source.backend if foreign.source else "another backend"
            why = (
                f"the {who} cells are in a device library the placement does not fit ({why_not})"
                if req.layout.device_lib and why_not
                else f"the {who} cells are in a device library native does not route"
                if req.layout.device_lib
                else f"{who} left no device library"
            )
            msgs.append(
                f"warning: {why}: native rebuilds the cells with its own devices and copies the "
                f"{who} positions; the routed cells are not {who}'s"
            )
            msgs += made.messages
        problem, data = self._load_problem(run)
        applied = apply_to_problem(
            problem,
            foreign,
            str(opts.get("group_policy", "refuse")),
            self._shape_boxes(run, problem) if foreign.source and foreign.source.shapes_checked
            else None,
        )  # fmt: skip
        msgs += applied.messages
        if applied.overlaps:
            pairs = ", ".join(f"{a}/{b}" for a, b in applied.overlaps)
            msgs.append(
                f"WARNING: {len(applied.overlaps)} overlapping device pair(s) after applying the "
                f"{foreign.source.backend if foreign.source else 'foreign'} placement to the "
                f"native devices (sizes differ): {pairs}"
            )
        moved: list[str]
        if applied.shape_checked and not applied.overlaps:
            placement, moved = applied.placement, []
            msgs.append("no device shapes overlap: the placement is kept as it is")
        else:
            placement, moved = geo.legalize(problem, applied.placement)
        if moved:
            msgs.append(f"legalised: {len(moved)} instance move(s) to clear the overlaps")
        placement.metrics = dict(placement_metrics(problem, placement).flat())
        placement.metrics["handoff_overlaps"] = len(applied.overlaps)
        placement.metrics["handoff_moves"] = len(moved)
        placement.source = source_for_problem(problem, placement, "native", ctx.pdk)
        placement.source.notes.append(
            f"imported from {foreign.source.backend if foreign.source else 'a foreign placement'}"
        )
        pf = run / "placement.json"
        pf.write_text(json.dumps(placement.model_dump(mode="json"), indent=1))
        arts.append(self._artifact(pf, ArtifactKind.PLACEMENT, format="json", what="placement"))
        return run, problem, data, placement, msgs, arts

    def _library_run(
        self, req: RouteRequest, foreign: Placement, ctx: BackendContext
    ) -> tuple[Path | None, str]:
        """The run directory of the layout's device library when `foreign` was made on its
        cells (one entry per library instance: a device, or a row of devices), else
        ``(None, why not)``. The library is copied into native's own run directory."""
        if not req.layout.device_lib:
            return None, ""
        try:
            lib = DeviceLibrary.load(req.layout.device_lib).for_placement(foreign)
            lib.check()
            bad = library_fits(lib.load_problem(), foreign)
            if bad:
                return None, bad
            adopted = adopt_library(req.layout, self.consumer, ctx, req.name)
        except (LibraryError, OSError, ValueError) as exc:
            return None, str(exc)
        if adopted is None or not adopted.run_dir:
            return None, "the library has no run data"
        run = Path(adopted.run_dir)
        if lib.devices != DeviceLibrary.load(req.layout.device_lib).devices:
            # the placement used other drawn variants of some cells: the run follows them
            problem = json.loads((run / "problem.json").read_text())
            block_of = {i: d.block for d in lib.devices for i in d.instances}
            for inst in problem["problem"]["instances"]:
                inst["block"] = block_of.get(inst["name"], inst["block"])
            (run / "problem.json").write_text(json.dumps(problem, indent=1))
            lib.save(run)
        return run, ""

    @staticmethod
    def _shape_boxes(run: Path, problem: PlacementProblem) -> dict[str, Rect] | None:
        """Instance -> box of its drawn shapes (block coordinates, problem dbu) from the run's
        device library, or None when there is none."""
        lf = run / "device_lib.json"
        if not lf.is_file():
            return None
        try:
            lib = DeviceLibrary.load(lf)
            boxes = gdsbbox.cell_bboxes(lib.gds_path)
        except (LibraryError, OSError, ValueError):
            return None
        k = problem.tech.dbu_per_um / lib.dbu_per_um
        out: dict[str, Rect] = {}
        for d in lib.devices:
            b = boxes.get(d.cell)
            if b is None:
                continue
            for inst in d.instances:
                out[inst] = Rect(
                    x1=round(b[0] * k), y1=round(b[1] * k), x2=round(b[2] * k), y2=round(b[3] * k)
                )
        return out

    async def _route(self, req: RouteRequest, ctx: BackendContext) -> OpResult:
        pre_msgs: list[str] = []
        pre_arts: list[Artifact] = []
        if req.placement_path:
            run, problem, data, placement, pre_msgs, pre_arts = await self._adopt_placement(
                req, ctx
            )
        else:
            run = self._run_dir_of(req.layout)
            problem, data = self._load_problem(run)
            pf = run / "placement.json"
            if not pf.is_file():
                raise NativeError(f"{run} has no placement; run layout.place first")
            placement = Placement.model_validate_json(pf.read_text())
        opts: dict[str, Any] = dict(req.options)
        name = str(req.router or opts.get("router") or self._default_plugin("router", ctx))
        ropts = self._plugin_options(opts)
        # constraints of the request (the design's) win over those saved with the problem
        cons = req.constraints if req.constraints is not None else problem.constraints
        cons = dev.remap_constraints(cons, [i.name for i in problem.instances])[0] or cons
        rproblem = build_routing_problem(problem, placement, margin=ROUTE_MARGIN, constraints=cons)
        layers = rproblem.tech.layers
        if not (any(lay.min_area for lay in layers) and any(lay.spacing_table for lay in layers)):
            # Libraries saved before LEF area / spacing-table rules were retained can still be
            # rerouted.
            pdk = rproblem.tech.name
            if ctx.pdk_roots.get(pdk) or ctx.pdk_root:
                try:
                    tech = self._tech(ctx, pdk)
                except NativeError:
                    tech = None
                if tech and tech.dbu_per_um == rproblem.tech.dbu_per_um:
                    fresh = {layer.name: layer for layer in tech.layers}
                    rproblem.tech = rproblem.tech.model_copy(
                        update={
                            "layers": [
                                layer.model_copy(
                                    update={
                                        k: getattr(fresh[layer.name], k)
                                        for k in (
                                            "min_area",
                                            "spacing_table",
                                            "max_width",
                                            "min_cut_width",
                                        )
                                    }
                                    if layer.name in fresh
                                    else {}
                                )
                                for layer in rproblem.tech.layers
                            ],
                        }
                    )
        if req.nets:
            keep = set(req.nets)
            rproblem.nets = [n for n in rproblem.nets if n.name in keep]

        if req.dump_problem or _truthy(opts.get("dump_problem")):
            f = run / "routing_problem.json"
            f.write_text(json.dumps(rproblem.model_dump(mode="json"), indent=1))
            return LayoutRefResult(
                ok=True,
                messages=[f"wrote routing problem {f}; stopped (dump_problem)"],
                artifacts=[self._artifact(f, format="json", what="routing_problem")],
                layout=req.layout,
            )

        t0 = time.monotonic()
        solution = req.load_solution or opts.get("load_solution")
        if solution:
            raw = Path(str(solution)).expanduser()
            if not raw.is_file():
                raise NativeError(f"load_solution not found: {raw}")
            routing = Routing.model_validate_json(raw.read_text())
            name = f"file:{raw.name}"
        else:
            ctx.progress(0.1, f"router {name}")
            reg = get_plugin_registry(ctx.project_root)
            pctx = _thread_safe(PluginContext.from_backend(ctx))
            pctx.run_dir = run / "router"
            routing = await asyncio.to_thread(reg.route, name, rproblem, ropts, pctx)
        errs = geo.validate_routing(rproblem, routing)
        if errs:
            raise NativeError("invalid routing: " + "; ".join(errs[:5]))
        metrics: dict[str, float | int | str] = dict(
            routing_metrics(rproblem, routing).flat(problem.tech.dbu_per_um)
        )
        metrics.update({k: v for k, v in routing.metrics.items() if k not in metrics})
        metrics["router_runtime_s"] = round(time.monotonic() - t0, 3)
        for k, v in placement.metrics.items():
            metrics.setdefault(k, v)
        routing.metrics = metrics
        (run / "routing.json").write_text(json.dumps(routing.model_dump(mode="json"), indent=1))

        ctx.progress(0.7, "writing routed GDS")
        shape_warnings: list[str] = []
        boxes, texts = geo.routing_shapes(rproblem, routing, data.get("ports"), shape_warnings)
        out = run / "routed.gds"
        await self._assemble(ctx, run, data, problem, placement, out, boxes, texts)
        ref = LayoutRef(
            kind="gds", backend="native", path=str(out), cell=data["cell"],
            device_lib=req.layout.device_lib,
        )  # fmt: skip
        msgs = [
            *pre_msgs,
            f"router {name}: {len(routing.wires)} wire(s), {len(routing.vias)} via(s), "
            f"{len(routing.unrouted)} unrouted net(s)",
            *(f"note: {n}" for n in rproblem.notes),
            *routing.messages,
            *shape_warnings,
        ]
        arts = [
            self._artifact(out, ArtifactKind.GDS, cell=data["cell"]),
            self._artifact(run / "routing.json", format="json", what="routing"),
            *pre_arts,
        ]
        if routing.unrouted:  # the stage succeeds (the GDS exists); the metrics say what is open
            msgs.insert(0, f"WARNING: unrouted nets: {', '.join(routing.unrouted)}")
            theirs = self._foreign_producer(req.layout)
            if theirs:
                msgs.insert(
                    1,
                    f"warning: the cells are {theirs}'s device library, not native devices: "
                    "native's router reaches only pins it has access points for; the unrouted "
                    f"nets are cells it cannot route (route them with {theirs}'s own router, or "
                    "rebuild the cell with native)",
                )
        return LayoutRefResult(ok=True, messages=msgs, artifacts=arts, layout=ref, metrics=metrics)

    def _foreign_producer(self, layout: LayoutRef) -> str | None:
        """The producer of the layout's device library when another backend made it."""
        if not layout.device_lib:
            return None
        try:
            producer = DeviceLibrary.load(layout.device_lib).producer
        except LibraryError:
            return None
        return producer if producer != self.consumer else None

    # ------------------------------------------------------------ analyze

    async def _analyze(self, req: NetlistAnalyzeRequest, ctx: BackendContext) -> OpResult:
        if req.netlist_text is not None:
            text = req.netlist_text
        else:
            path = Path(str(req.netlist_path))
            if not path.is_file():
                raise NativeError(f"netlist_path not found: {path}")
            text = path.read_text(errors="replace")
        circuit = dev.pick_circuit(parse_spice(text), req.top)
        opts: dict[str, Any] = dict(req.options)
        name = str(req.finder or opts.get("finder") or self._default_plugin("finder", ctx))
        reg = get_plugin_registry(ctx.project_root)
        pctx = _thread_safe(PluginContext.from_backend(ctx))
        found: BaseModel = await asyncio.to_thread(
            reg.find, name, circuit, self._plugin_options(opts) or None, pctx
        )
        constraints = Constraints.model_validate(found.model_dump())
        msgs = [
            f"finder {name}: {len(constraints.symmetry_pairs)} symmetry pair(s), "
            f"{len(constraints.matching_groups)} matching group(s)"
        ]
        return NetlistAnalyzeResult(ok=True, messages=msgs, constraints=constraints)


def _thread_safe(pctx: PluginContext) -> PluginContext:
    """Plugins run in a worker thread; hand their log/progress calls to the event loop."""
    loop = asyncio.get_running_loop()
    log, progress = pctx.on_log, pctx.on_progress

    def on_log(line: str) -> None:
        if log is not None:
            loop.call_soon_threadsafe(log, line)

    def on_progress(fraction: float, message: str = "") -> None:
        if progress is not None:
            loop.call_soon_threadsafe(progress, fraction, message)

    pctx.on_log, pctx.on_progress = on_log, on_progress
    return pctx
