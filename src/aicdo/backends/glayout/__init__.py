"""gLayout backend: OpenFASOC's gdsfactory-based analog layout generator as a device-cell producer.

`layout.create_from_netlist` (`options.mode=devices`, the default and only mode) draws one
gLayout transistor per distinct device of the netlist and writes a device library that the native
engine, MAGICAL and AICL place and route (`devices.py`). `generator.list_templates` /
`generator.generate` draw gLayout's own cells whole (current mirror, diff pair, FVF, opamp).

gLayout runs in its own venv (`scripts/glayout/install.sh`), one worker process per call
(`runner.py`, `worker.py`).
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Any

from aicdo.backends.base import (
    AlgorithmInfo,
    Backend,
    BackendContext,
    CapabilityInfo,
    ProbeResult,
    UnsupportedOperation,
    unavailable,
)
from aicdo.backends.glayout import devices as dm
from aicdo.backends.glayout import templates as tpl
from aicdo.backends.glayout.runner import GLayoutError, WorkerRunner, run_worker
from aicdo.core.binaries import expand_path, locate_binary
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.devicelib_builder import LibraryBuildError
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.physical import Tech, TechError, tech_from_pdk
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    GenerateRequest,
    LayoutRefResult,
    ListTemplatesRequest,
    ListTemplatesResult,
)
from aicdo.pdks.model import load_pdk, resolve_pdk_root
from aicdo.pdks.names import SKY130, canonical_pdk

DEFAULT_GLAYOUT_HOME = str(Path.home() / "Workspace" / "tools" / "glayout")
DEVICES_MODE = "devices"
DEVICES_ALGORITHM = "devices"
_SUPPORTED = ["generator.generate", "generator.list_templates", "layout.create_from_netlist"]
INSTALL_HINT = "install it with: bash scripts/glayout/install.sh (from the aicdo repo root)"

#: The options of devices mode, as a JSON Schema for the cell-generator picker.
OPTIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "taps": {
            "type": "string",
            "enum": list(dm.TAPS_MODES),
            "default": dm.DEFAULT_TAPS,
            "title": "Bulk taps",
            "description": "tie: gLayout's tie ring around every transistor, the bulk pin B "
            "(the default). none: no ring and no pin B, the bulk must come from neighbouring "
            "cells (warning).",
        },
        "dummy": {
            "type": "boolean",
            "default": False,
            "title": "Dummy gates",
            "description": "Dummy gates on both sides of the fingers (wider cells; the dummies "
            "are tied to the source by gLayout).",
        },
        "guard_ring": {
            "type": "boolean",
            "default": False,
            "title": "Guard ring",
            "description": "A second tap ring on the substrate around the tie ring.",
        },
        "sd_layer": {
            "type": "string",
            "enum": list(dm.PIN_LAYERS),
            "default": dm.DEFAULT_SD_LAYER,
            "title": "Source / drain pin metal",
            "description": "gLayout's generic metal the source and drain buses are routed up to, "
            "where the pins D and S sit (SKY130: met2 is metal 1, met3 is metal 2). met3 keeps "
            "the two buses 0.28 um apart, which the native maze router needs; on met2 they are "
            "0.14 um apart and the router cannot reach the source.",
        },
        "gate_layer": {
            "type": "string",
            "enum": list(dm.PIN_LAYERS),
            "default": dm.DEFAULT_PIN_LAYER,
            "title": "Gate pin metal",
            "description": "gLayout's generic metal the gate bus is routed up to (pin G).",
        },
        "tap_layer": {
            "type": "boolean",
            "default": True,
            "title": "Tie rings on the tap layer",
            "description": "gLayout draws its tie rings on the diffusion layer; the SKY130 LVS "
            "decks only see a well or substrate contact on the tap layer, so the rings are "
            "mapped to it (on). Off: gLayout's own mapping (the rings then tie nothing in "
            "KLayout's extraction).",
        },
        "dnwell": {
            "type": "boolean",
            "default": False,
            "title": "Deep N-well",
            "description": "Isolate the cell in a deep N-well (warning: the bulk is then not "
            "the substrate).",
        },
    },
    "x-request": {"mode": DEVICES_MODE},
}


class GLayoutBackend(Backend):
    name = "glayout"
    title = "gLayout"
    pdks = {SKY130: None}

    def __init__(self, runner: WorkerRunner | None = None) -> None:
        #: how a worker call is made; the unit tests pass a fake one
        self.runner: WorkerRunner = runner or run_worker

    def capabilities(self) -> dict[str, CapabilityInfo]:
        return {
            "generator.generate": CapabilityInfo(
                features={
                    "outputs": ["gds"],
                    "lef": False,
                    "template_driven": True,
                    "pdks": [SKY130],
                },
                note="gLayout's own cells drawn whole (options: template + params); GDS only, "
                "no LEF or netlist",
            ),
            "generator.list_templates": CapabilityInfo(
                note="gLayout primitives and blocks: nmos, pmos, current_mirror, diff_pair, "
                "flipped_voltage_follower, opamp"
            ),
            "layout.create_from_netlist": CapabilityInfo(
                features={
                    "ref": "gds",
                    "pdks": [SKY130],
                    "produces_device_library": {"option": "mode", "value": DEVICES_MODE},
                    "produces_device_library_pdks": [SKY130],
                    "produces_device_library_modes": [{"option": "mode", "value": DEVICES_MODE}],
                    "devices": ["sky130_fd_pr__nfet_01v8", "sky130_fd_pr__pfet_01v8"],
                },
                note="options.mode=devices (the default): one gLayout nmos / pmos cell per "
                "distinct transistor of the netlist, written as a device library that native, "
                "MAGICAL and AICL place and route (SKY130A; MOS only, multiplier 1)",
            ),
        }

    # ------------------------------------------------------------ helpers

    @staticmethod
    def home(ctx: BackendContext) -> Path:
        return Path(expand_path(ctx.settings.get("glayout_home", DEFAULT_GLAYOUT_HOME)))

    def python(self, ctx: BackendContext) -> tuple[str | None, str]:
        """(gLayout's Python, why not): the `python` setting, else the default install's venv."""
        setting = ctx.settings.get("python")
        default = self.home(ctx) / "venv" / "bin" / "python"
        found = locate_binary(
            setting or (str(default) if default.is_file() else None),
            "python",
            label="[backends.glayout] python",
            extra_dirs=[] if setting else [self.home(ctx) / "venv" / "bin"],
        )
        if found.path is None or (not setting and found.path != str(default)):
            return None, (
                f"gLayout is not installed: no venv Python under {self.home(ctx)}/venv; "
                f"{INSTALL_HINT}, or set [backends.glayout] python to its venv's Python"
                if not setting
                else found.reason
            )
        return found.path, ""

    @staticmethod
    def _timeout(ctx: BackendContext) -> float:
        return float(ctx.settings.get("timeout", 900.0))

    async def _call(
        self, ctx: BackendContext, command: str, request: dict[str, Any], work: Path
    ) -> dict[str, Any]:
        python, why = self.python(ctx)
        if python is None:
            raise GLayoutError(why)
        return await self.runner(
            python, command, request, work, timeout=self._timeout(ctx),
            cancel_event=ctx.cancel_event,
        )  # fmt: skip

    @staticmethod
    def _pdk_root(ctx: BackendContext, pdk: str) -> str | None:
        return resolve_pdk_root(load_pdk(pdk), ctx.pdk_root, ctx.pdk_roots)

    def _tech(self, ctx: BackendContext, pdk: str) -> Tech:
        root = self._pdk_root(ctx, pdk)
        if not root:
            raise GLayoutError(f"glayout needs the root of the PDK {pdk} (pdk_root in the config)")
        try:
            return tech_from_pdk(load_pdk(pdk, root, ctx.pdk_roots), Path(root).expanduser())
        except (TechError, FileNotFoundError, ValueError) as exc:
            raise GLayoutError(f"cannot build the tech of {pdk}: {exc}") from exc

    def _pdk(self, ctx: BackendContext, name: str | None) -> str:
        pdk = canonical_pdk(name or ctx.pdk or SKY130)
        if pdk not in dm.GLAYOUT_PDKS:
            raise GLayoutError(
                f"glayout supports {', '.join(dm.GLAYOUT_PDKS)} in aicdo, not {pdk!r} "
                "(gLayout also ships gf180 and IHP rules; aicdo has no flow for them yet)"
            )
        return pdk

    # ------------------------------------------------------------ probe

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        home = self.home(ctx)
        python, why = self.python(ctx)
        details: dict[str, Any] = {"glayout_home": str(home), "python": python or ""}
        if python is None:
            return unavailable(why, **details)
        made_tmp = not Path(ctx.run_dir).is_dir()
        work = Path(tempfile.mkdtemp(prefix="aicdo-glayout-")) if made_tmp else Path(ctx.run_dir)
        try:
            info = await self.runner(
                python, "info", {}, work / "probe", timeout=120.0, cancel_event=None
            )
        except GLayoutError as exc:
            return unavailable(
                f"gLayout is installed at {python} but does not run: {exc}; "
                f"reinstall with bash scripts/glayout/install.sh --force",
                **details,
            )
        finally:
            if made_tmp:
                shutil.rmtree(work, ignore_errors=True)
        pdks = info.get("pdks", {})
        details.update(
            gdsfactory=info.get("gdsfactory"),
            python_version=info.get("python"),
            pdks=sorted(pdks),
            aicdo_pdks=[p for p, g in dm.GLAYOUT_PDKS.items() if g in pdks],
            models={k: v.get("models", {}) for k, v in pdks.items()},
        )
        missing = [g for g in dm.GLAYOUT_PDKS.values() if g not in pdks]
        if missing:
            return unavailable(
                f"gLayout {info.get('glayout')} ships no MappedPDK for {', '.join(missing)}",
                version=info.get("glayout"),
                **details,
            )
        for pdk in dm.GLAYOUT_PDKS:
            root = self._pdk_root(ctx, pdk) if ctx.pdk_root or ctx.pdk_roots else None
            details.setdefault("pdk_roots", {})[pdk] = root or ""
            details.setdefault("pdk_installed", {})[pdk] = bool(root and Path(root).is_dir())
        return ProbeResult(available=True, version=info.get("glayout"), details=details)

    # ------------------------------------------------------------ catalogue

    async def algorithms(self, kind: str, ctx: BackendContext) -> list[AlgorithmInfo]:
        """The cell generator: "devices" (one cell per transistor, for other backends)."""
        if kind != "cell":
            return []
        python, why = self.python(ctx)
        pdk = canonical_pdk(ctx.pdk or SKY130)
        reason = why if python is None else ""
        if not reason and pdk not in dm.GLAYOUT_PDKS:
            reason = (
                f"gLayout is wired for {', '.join(dm.GLAYOUT_PDKS)} (the design's process is {pdk})"
            )
        return [
            AlgorithmInfo(
                name=DEVICES_ALGORITHM,
                label="gLayout devices (one cell per device, for other backends to place/route)",
                description="gLayout draws a DRC-clean transistor cell for each distinct device "
                "of the netlist (SKY130A nmos / pmos: fingers, width, length, tie ring). Each "
                "cell has pins D, G, S and B (the tie ring) on a routing metal. The cells are not "
                "connected: place and route the library with native, MAGICAL or AICL. "
                "Transistors only.",
                options_schema=OPTIONS_SCHEMA,
                default=True,
                available=not reason,
                reason=reason,
            )
        ]

    def file_roots(self, ctx: BackendContext) -> list[tuple[str, Path]]:
        return []

    # ------------------------------------------------------------ ops

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op not in _SUPPORTED:
            raise UnsupportedOperation(self.name, op)
        try:
            if op == "generator.list_templates" and isinstance(request, ListTemplatesRequest):
                return self._list(request)
            if op == "generator.generate" and isinstance(request, GenerateRequest):
                return await self._generate(request, ctx)
            if op == "layout.create_from_netlist" and isinstance(request, CreateFromNetlistRequest):
                return await self._create_layout(request, ctx)
        except (GLayoutError, OSError, dm.DevicesError, LibraryBuildError) as exc:
            return OpResult(ok=False, messages=[f"glayout {op} failed: {exc}"])
        raise UnsupportedOperation(self.name, op, "unexpected request type")

    def _list(self, req: ListTemplatesRequest) -> ListTemplatesResult:
        pdk = canonical_pdk(req.pdk) if req.pdk else SKY130
        if pdk not in dm.GLAYOUT_PDKS:
            return ListTemplatesResult(
                ok=False,
                messages=[f"glayout supports {', '.join(dm.GLAYOUT_PDKS)}, not {pdk!r}"],
                template_driven=True,
            )
        infos = tpl.template_infos()
        return ListTemplatesResult(
            ok=True,
            messages=[f"{len(infos)} gLayout cells ({pdk})"],
            templates=infos,
            template_driven=True,
        )

    async def _generate(self, req: GenerateRequest, ctx: BackendContext) -> OpResult:
        pdk = self._pdk(ctx, req.spec.pdk)
        name = req.template or ""
        if name not in tpl.TEMPLATES:
            raise GLayoutError(
                f"unknown gLayout cell {name!r}; the cells are {', '.join(tpl.TEMPLATES)}"
            )
        params = {**tpl.TEMPLATES[name].params, **req.params}
        run = Path(req.out_dir) if req.out_dir else Path(ctx.run_dir) / "glayout_out"
        run = run.resolve()
        shutil.rmtree(run, ignore_errors=True)
        run.mkdir(parents=True, exist_ok=True)
        cell = req.spec.name
        ctx.progress(0.05, f"gLayout {name}")
        msgs: list[str] = []
        if "gds" not in req.outputs or len(req.outputs) > 1:
            msgs.append("only the gds output is produced")
        res = await self._call(
            ctx, "generate",
            {"pdk": dm.GLAYOUT_PDKS[pdk], "pdk_root": self._pdk_root(ctx, pdk), "func": name,
             "params": {k: v for k, v in params.items() if v is not None}, "cell": cell,
             "out_gds": str(run / f"{cell}.gds"),
             "tap_layer": dm.truthy(req.options.get("tap_layer", True))},
            run,
        )  # fmt: skip
        gds = Path(res["gds"])
        ports = res.get("ports", [])
        msgs.insert(
            0,
            f"generated {cell} with gLayout {name} ({res['box'][0]:g} x {res['box'][1]:g} um, "
            f"{len(ports)} ports)",
        )
        arts = [
            Artifact(kind=ArtifactKind.GDS, path=str(gds), metadata={"cell": cell}),
            Artifact(kind=ArtifactKind.LOG, path=str(run / "glayout_generate.log")),
        ]
        ctx.progress(1.0, "done")
        return OpResult(ok=True, messages=msgs, artifacts=arts)

    async def _create_layout(
        self, req: CreateFromNetlistRequest, ctx: BackendContext
    ) -> LayoutRefResult:
        opts: dict[str, Any] = dict(req.options)
        mode = str(opts.get("mode") or DEVICES_MODE)
        if mode != DEVICES_MODE:
            raise GLayoutError(f"unknown options.mode {mode!r} (the only mode is {DEVICES_MODE!r})")
        pdk = self._pdk(ctx, str(opts["pdk"]) if opts.get("pdk") else None)
        python, why = self.python(ctx)
        if python is None:
            raise GLayoutError(why)
        if req.netlist_text is not None:
            text = req.netlist_text
        else:
            path = Path(str(req.netlist_path))
            if not path.is_file():
                raise GLayoutError(f"netlist_path not found: {path}")
            text = path.read_text(errors="replace")
        draw = dm.draw_options(opts)
        plan = dm.plan_devices(text, pdk, top=req.top, opts=draw)
        tech = self._tech(ctx, pdk)
        run = Path(req.out_dir) if req.out_dir else Path(ctx.run_dir) / "devices"
        run = run.resolve()
        shutil.rmtree(run, ignore_errors=True)
        work = run / "glayout"
        work.mkdir(parents=True, exist_ok=True)
        ctx.progress(0.05, f"gLayout: {len(plan.groups)} cell(s)")
        res = await self._call(
            ctx, "devices",
            {"pdk": dm.GLAYOUT_PDKS[pdk], "pdk_root": self._pdk_root(ctx, pdk),
             "out_dir": str(work / "out"), "tap_layer": draw.tap_layer,
             "devices": [g.request(draw) for g in plan.groups.values()]},
            work,
        )  # fmt: skip
        cells: dict[str, Any] = res["cells"]
        failed = [
            f"{g.block} ({', '.join(i.name for i in g.instances)}): "
            f"{cells.get(g.block, {}).get('error', 'not drawn')}"
            for g in plan.groups.values()
            if not cells.get(g.block, {}).get("ok")
        ]
        if failed:
            raise dm.DevicesError("gLayout could not draw " + "; ".join(failed))
        for c in cells.values():
            dm.write_box(Path(c["gds"]).with_suffix(".box.json"), c["box"], tech)
        drawn = {b: c.get("drawn", {}) for b, c in cells.items()}
        warnings = [
            *plan.warnings,
            *[f"note: {n}" for n in res.get("notes", [])],
            *dm.apply_drawn(plan, drawn, pdk),
        ]
        extents = dm.cell_extents(cells, tech)
        margins = dm.margins(extents, res.get("rules", []), tech)
        geo = dm.read_cells(plan, cells, margins, run, tech, draw)
        lvs_text = dm.lvs_spice(plan.circuit, pdk)
        lib, lib_msgs = dm.write_library(
            plan, geo, run, pdk=pdk, tech=tech, lvs_text=lvs_text, opts=draw
        )
        total = lib.instance_count
        pin_layers = ", ".join(
            sorted({s.layer for c in geo.values() for p in c.pins for s in p.shapes})
        )
        msgs = [
            f"glayout devices: {total} separate instances using {len(plan.groups)} gLayout cell "
            f"masters; run dir {run}",
            *warnings,
            *[
                f"cell {g.block}: {g.model} w={g.drawn_w_um or g.w_um:g} um ({g.nf} x "
                f"{(g.drawn_w_um or g.w_um) / g.nf:g} um) l={g.drawn_l_um or g.l_um:g} um, "
                f"{len(g.instances)} instance(s): " + ", ".join(i.name for i in g.instances)
                for g in plan.groups.values()
            ],
            *[
                f"cell {g.block}: box {geo[g.block].width / 1000:g} x "
                f"{geo[g.block].height / 1000:g} um (gLayout's {extents[g.block].width / 1000:g} x "
                f"{extents[g.block].height / 1000:g} um plus a margin of {margins[g.block][0]} / "
                f"{margins[g.block][1]} nm in x / y per side), taps {draw.taps}"
                for g in plan.groups.values()
            ],
            *lib_msgs,
            f"device library: {total} instance(s) of {len(lib.devices)} device cell(s), producer "
            "glayout. The cells are standalone transistors with pins D, G, S"
            + (" and B" if draw.taps == "tie" else "")
            + f" on {pin_layers}. Place and route them with another backend; the cell preview "
            "alone does not match the circuit netlist in LVS.",
        ]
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
            Artifact(kind=ArtifactKind.OTHER, path=str(run / "device_lib.json"),
                     metadata={"format": "json", "what": "device_library"}),
            Artifact(kind=ArtifactKind.OTHER, path=str(run / "problem.json"),
                     metadata={"format": "json"}),
            Artifact(kind=ArtifactKind.SPICE, path=str(run / "netlist_lvs.sp"),
                     metadata={"what": "lvs netlist"}),
            Artifact(kind=ArtifactKind.GDS, path=str(run / "devices.gds"),
                     metadata={"cell": "devices"}),
            Artifact(kind=ArtifactKind.LOG, path=str(work / "glayout_devices.log")),
        ]  # fmt: skip
        if ref.path == str(preview):
            arts.append(
                Artifact(kind=ArtifactKind.GDS, path=str(preview),
                         metadata={"cell": f"{plan.cell}_devices"})
            )  # fmt: skip
        ctx.progress(1.0, "done")
        return LayoutRefResult(ok=True, messages=msgs, artifacts=arts, layout=ref)

