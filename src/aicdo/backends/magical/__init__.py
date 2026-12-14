"""MAGICAL backend: netlist-driven analog layout generation (placement + routing).

Limitation: MAGICAL's own flow uses only its mock 40nm-like PDK (mockPDK), so that GDS is not
manufacturable. On IHP SG13G2 (`pdk=ihp-sg13g2` option, or the design's PDK) the staged ops run
the native IHP devices with IdeaPlaceEx and Anaroute instead (`ihp_flow.py`).
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from aicdo.backends.base import (
    AlgorithmInfo,
    Backend,
    BackendContext,
    CapabilityInfo,
    ProbeResult,
    UnsupportedOperation,
)
from aicdo.backends.magical import spectre, staged
from aicdo.backends.magical.devgen import generator_for
from aicdo.core.binaries import expand_path
from aicdo.core.runner import probe_version, run_tool
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.modelmap import IHP, MAGICAL_MOCK, map_netlist
from aicdo.ir.netlist import Netlist
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    GenerateRequest,
    LayoutCheckRequest,
    ListTemplatesRequest,
    ListTemplatesResult,
    NetlistAnalyzeRequest,
    PlaceRequest,
    RouteRequest,
    TemplateInfo,
)
from aicdo.pdks.names import IHP as IHP_PDK
from aicdo.pdks.names import SKY130

DEFAULT_HOME = Path.home() / "Workspace" / "tools" / "magical"
DEFAULT_TECH_DIR = "src/examples/mockPDK"
_DEFAULT_TIMEOUT = 1800.0
MOCK_NOTE = (
    "MAGICAL only ships a mock 40nm-like PDK (mockPDK); real open PDKs (IHP SG13G2, sky130) "
    "are not supported, so the layout is not manufacturable"
)
EXAMPLES = {
    "ota1": "Two-stage Miller OTA with CMFB (mockPDK)",
    "ota2": "OTA example (mockPDK)",
    "ota3": "Three-stage telescopic OTA (mockPDK)",
    "comp": "Dynamic comparator pre-amp (mockPDK)",
    "adc1": "Hierarchical CT delta-sigma ADC (hspice netlist, with stdcells)",
    "adc2": "Hierarchical CT delta-sigma ADC core (hspice netlist, with stdcells)",
}
_TOPCKT_RE = re.compile(r"^\s*topckt\s+(\S+)", re.M)


class MagicalError(Exception):
    pass


def _parse_map(value: Any) -> dict[str, str]:
    if not value:
        return {}
    if isinstance(value, Mapping):
        return {str(k): str(v) for k, v in value.items()}
    out: dict[str, str] = {}
    for item in str(value).split(","):
        if "=" in item:
            k, v = item.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _parse_pairs(value: Any) -> list[tuple[str, str]]:
    out = []
    for item in str(value or "").split(","):
        if ":" in item:
            a, b = item.split(":", 1)
            out.append((a.strip(), b.strip()))
    return out


def _names(value: Any) -> list[str] | None:
    names = [n.strip() for n in str(value or "").split(",") if n.strip()]
    return names or None


class MagicalBackend(Backend):
    name = "magical"
    title = "MAGICAL"
    # IHP runs on the native devices; sky130A places only (Anaroute routes nothing there, see
    # docs/pdks.md "What is blocked"); the one-shot generator is the mock flow only.
    pdks = {
        IHP_PDK: frozenset(
            {"layout.create_from_netlist", "layout.place", "layout.route", "layout.check"}
        ),
        SKY130: frozenset({"layout.create_from_netlist", "layout.place"}),
        "magical-mock": None,
    }

    def capabilities(self) -> dict[str, CapabilityInfo]:
        return {
            "generator.generate": CapabilityInfo(
                features={"input": "netlist", "outputs": ["gds"], "pdk": "mockPDK"},
                note=MOCK_NOTE,
            ),
            "generator.list_templates": CapabilityInfo(note="MAGICAL example designs"),
            "netlist.analyze": CapabilityInfo(
                features={"constraints": ["symmetry_pairs"], "driver": "analyze"},
                note="MAGICAL's own symmetry detection (ConstGen / S3DET), parsed from .sym",
            ),
            "layout.create_from_netlist": CapabilityInfo(
                features={
                    "ref": "magical_run",
                    "ref_label": "MAGICAL",
                    "render_badges": [{"label": "mock PDK", "unless_pdk": ["ihp", "sky130"]}],
                    # a real-PDK run is a native run directory (one item per netlist device);
                    # the mock flow leaves device GDS files
                    "gallery": [{"items": "problem"}, {"meta": {"role": "device"}}],
                    "driver": "devices",
                    # MAGICAL's own generator runs on the mock PDK, and on IHP as a port
                    # when option devices=magical; by default real PDKs get native devices
                    "devices_from": {IHP_PDK: "native by default", SKY130: "native"},
                    "devices_note": {
                        IHP_PDK: "option devices=magical draws MAGICAL's own IHP devices "
                        "(MOS lv/hv, rsil / rppd / rhigh, cap_cmim); native is the default",
                        SKY130: "MAGICAL's own generator is not ported to sky130",
                    },
                    "options": {"devices": {"values": ["native", "magical"], "default": "native"}},
                },
                note="device generation (+ constraints) in a persistent run dir; pdk=ihp-sg13g2 "
                "uses the native IHP devices unless devices=magical (MAGICAL's own generator "
                "ported to IHP: MOS, poly resistors, MIM cap). " + MOCK_NOTE,
            ),
            "layout.place": CapabilityInfo(
                features={
                    "requires_ref": "magical_run",
                    "placer": "ideaplace",
                    "preview": True,
                    "consumes_device_library": True,
                },
                note="IdeaPlaceEx placement without routing; records the Anaroute calls "
                "(IHP: the magical.ideaplace plugin on the native problem; any backend's real-PDK "
                "device library; not the mock flow)",
            ),
            "layout.route": CapabilityInfo(
                features={
                    "requires_ref": "magical_run",
                    "router": "anaroute",
                    "outputs": ["gds"],
                    "route_hint": "MAGICAL routes only its own placement: place with MAGICAL "
                    "first, or route with native using the router magical.anaroute",
                },
                note="replays the recorded Anaroute calls; returns a gds ref",
            ),
            "layout.check": CapabilityInfo(
                features={"metrics": ["wire_length_um", "via_count", "degree_symmetry"]},
                note="router evaluate() metrics of the last route (no DRC)",
            ),
        }

    # ------------------------------------------------------------ helpers

    @staticmethod
    def home(ctx: BackendContext) -> Path:
        return Path(expand_path(ctx.settings.get("magical_home") or DEFAULT_HOME))

    @classmethod
    def wrapper(cls, ctx: BackendContext) -> Path:
        return cls.home(ctx) / "run_magical.sh"

    @classmethod
    def venv_python(cls, ctx: BackendContext) -> Path:
        return cls.home(ctx) / "venv" / "bin" / "python"

    @classmethod
    def tech_dir(cls, ctx: BackendContext) -> Path:
        p = Path(str(ctx.settings.get("tech_dir") or DEFAULT_TECH_DIR)).expanduser()
        return p if p.is_absolute() else cls.home(ctx) / p

    @classmethod
    def tech_files(cls, ctx: BackendContext, options: Mapping[str, Any]) -> dict[str, str]:
        tdir = cls.tech_dir(ctx)
        defaults = {
            "techfile": "mock.techfile",
            "simple_tech_file": "techfile.simple",
            "lef": "mock.lef",
        }
        out = {}
        for key, default in defaults.items():
            val = options.get(key)
            path = Path(str(val)).expanduser() if val else tdir / default
            if not path.is_absolute():
                path = Path.cwd() / path
            out[key] = str(path)
        return out

    @staticmethod
    def build_flow(
        netlist_name: str,
        tech: Mapping[str, str],
        hspice: bool = False,
        vdd: list[str] | None = None,
        vss: list[str] | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        flow: dict[str, Any] = dict(extra or {})
        flow["hspice_netlist" if hspice else "spectre_netlist"] = netlist_name
        flow["resultDir"] = "./"
        flow.update(tech)
        if vdd:
            flow["vddNetNames"] = vdd
        if vss:
            flow["vssNetNames"] = vss
        return flow

    # ------------------------------------------------------------ interface

    async def algorithms(self, kind: str, ctx: BackendContext) -> list[AlgorithmInfo]:
        """IdeaPlaceEx / Anaroute with the options of their plugin adapters."""
        from aicdo.backends.algorithms import algorithm, flat_schema, prop
        from aicdo.backends.magical.plugins import AnarouteOptions, IdeaPlaceOptions
        from aicdo.ir.constraint_schema import constraint_fields

        if kind == "cell":
            from aicdo.backends.magical.profiles import profile_for

            prof = profile_for(ctx.pdk)
            mock = algorithm(
                "device_generator",
                "MAGICAL Device_generator builds every device cell on the mock TSMC40-like "
                "PDK (not a real process); the placed layout appears after placing.",
                {"abstract": prop("boolean", "Also write device abstracts and connectivity")},
                label="Device_generator (mock PDK)",
                default=prof is None,
            )
            # selecting it forces the mock flow (staged.create -> ihp_flow.wants_ihp)
            mock.options_schema["x-request"] = {"pdk": "mock"}
            if prof is None:
                return [mock]
            native = algorithm(
                "native_pcell",
                f"Native PCell devices of {prof.label}: real PDK geometry, placed and routed "
                "with IdeaPlaceEx and Anaroute.",
                {},
                label=f"Native PCell devices ({prof.label})",
                default=True,
            )
            if generator_for(prof.pdk) is None:
                return [native, mock]
            devices = prop(
                "string",
                "Where the devices come from: the IHP PCells (native) or MAGICAL's own generator "
                "ported to IHP rules (magical: MOS lv/hv, rsil / rppd / rhigh, cap_cmim; other "
                "devices are reported as unsupported)",
                "native",
                enum=["native", "magical"],
            )
            native.options_schema["properties"]["devices"] = devices
            own = algorithm(
                "magical_devices",
                "MAGICAL's own device generator, ported to IHP SG13G2 design rules (MOS lv/hv, "
                "poly resistors, MIM cap): MAGICAL-style pins, placed and routed with "
                "IdeaPlaceEx and Anaroute. Other devices: use native.",
                {"devices": {**devices, "default": "magical"}},
                label=f"MAGICAL devices ({prof.label} port)",
            )
            own.options_schema["x-request"] = {"devices": "magical"}
            return [native, own, mock]
        if kind == "placer":
            return [
                algorithm(
                    "ideaplace",
                    "MAGICAL IdeaPlaceEx analog placer (mock TSMC40-like tech and IHP SG13G2)",
                    {
                        **flat_schema(IdeaPlaceOptions.model_json_schema())["properties"],
                        # written to <top>.sym before the placer runs
                        **constraint_fields(["symmetry_pairs"]),
                    },
                    default=True,
                )
            ]
        if kind == "router":
            return [
                algorithm(
                    "anaroute",
                    "MAGICAL Anaroute analog router (mock TSMC40-like tech and IHP SG13G2)",
                    flat_schema(AnarouteOptions.model_json_schema())["properties"],
                    default=True,
                )
            ]
        return []

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        wrapper, py = self.wrapper(ctx), self.venv_python(ctx)
        details: dict[str, Any] = {"home": str(self.home(ctx)), "wrapper": str(wrapper)}
        ok = wrapper.is_file() and py.is_file()
        if not ok:
            missing = [str(p) for p in (wrapper, py) if not p.is_file()]
            details["missing"] = missing
            setting = ctx.settings.get("magical_home")
            where = (
                f"[backends.magical] magical_home is {str(setting)!r} (-> {self.home(ctx)})"
                if setting
                else f"[backends.magical] magical_home is not set (default {self.home(ctx)})"
            )
            return ProbeResult(
                available=False,
                details=details,
                reason=f"MAGICAL install incomplete: missing {', '.join(missing)}. {where}. "
                "Set magical_home to the MAGICAL install that holds run_magical.sh and venv/.",
            )
        version = await probe_version(
            "git",
            ["-C", str(self.home(ctx) / "src"), "describe", "--always"],
            r"(?m)^([0-9A-Za-z][\w.\-]*)$",
        )
        details["pdk"] = "mockPDK"
        details["note"] = MOCK_NOTE
        return ProbeResult(available=True, version=version or "unknown", details=details)

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op == "generator.list_templates" and isinstance(request, ListTemplatesRequest):
            return self._list_templates(request, ctx)
        if op == "generator.generate" and isinstance(request, GenerateRequest):
            try:
                ctx.progress(0.0, "magical generate")
                result = await self._generate(request, ctx)
            except (MagicalError, spectre.SpectreError, OSError, ValueError) as exc:
                return OpResult(ok=False, messages=[f"magical generate failed: {exc}", MOCK_NOTE])
            ctx.progress(1.0, "done")
            return result
        staged_ops: dict[str, tuple[Any, type]] = {
            "netlist.analyze": (staged.analyze, NetlistAnalyzeRequest),
            "layout.create_from_netlist": (staged.create, CreateFromNetlistRequest),
            "layout.place": (staged.place, PlaceRequest),
            "layout.route": (staged.route, RouteRequest),
            "layout.check": (staged.check, LayoutCheckRequest),
        }
        if op in staged_ops and isinstance(request, staged_ops[op][1]):
            try:
                return await staged_ops[op][0](self, request, ctx)  # type: ignore[no-any-return]
            except (staged.StagedError, spectre.SpectreError, OSError, ValueError) as exc:
                return OpResult(ok=False, messages=[f"magical {op} failed: {exc}", MOCK_NOTE])
        raise UnsupportedOperation(self.name, op)

    # ------------------------------------------------------------ list_templates

    def _list_templates(self, req: ListTemplatesRequest, ctx: BackendContext) -> OpResult:
        base = self.home(ctx) / "src" / "examples"
        templates = [
            TemplateInfo(name=n, description=d, pdks=["mockPDK"])
            for n, d in EXAMPLES.items()
            if (base / n).is_dir()
        ]
        return ListTemplatesResult(templates=templates, messages=[MOCK_NOTE])

    # ------------------------------------------------------------ generate

    def _stage_example(self, name: str, ctx: BackendContext, run_dir: Path) -> tuple[Path, str]:
        """Copy an example into run_dir with absolute tech paths. Returns (flow.json, top)."""
        if name not in EXAMPLES:
            raise MagicalError(f"unknown MAGICAL example {name!r} (have: {', '.join(EXAMPLES)})")
        src = self.home(ctx) / "src" / "examples" / name
        if not src.is_dir():
            raise MagicalError(f"example directory not found: {src}")
        shutil.copytree(src, run_dir, dirs_exist_ok=True)
        jsons = sorted(run_dir.glob("*.json"))
        if not jsons:
            raise MagicalError(f"no flow json in example {name}")
        data = json.loads(jsons[0].read_text())
        for key in ("techfile", "simple_tech_file", "lef"):
            if key in data:
                data[key] = str((src / data[key]).resolve())
        data["resultDir"] = "./"
        flow = run_dir / "flow.json"
        flow.write_text(json.dumps(data, indent=2) + "\n")
        net = data.get("spectre_netlist") or data.get("hspice_netlist") or ""
        text = (run_dir / net).read_text(errors="replace") if net else ""
        m = _TOPCKT_RE.search(text)
        return flow, m.group(1) if m else ""

    def _stage_netlist(
        self, req: GenerateRequest, ctx: BackendContext, run_dir: Path
    ) -> tuple[Path, str]:
        spec = req.spec
        opts = req.options
        model_map = {
            **_parse_map(ctx.settings.get("model_map")),
            **_parse_map(opts.get("model_map")),
        }
        top_name = spec.top or None
        if spec.netlist is not None:
            nl = spec.netlist
        elif spec.netlist_path:
            p = Path(spec.netlist_path)
            if not p.is_file():
                raise MagicalError(f"netlist_path not found: {p}")
            text = p.read_text(errors="replace")
            if _TOPCKT_RE.search(text) or re.search(r"^\s*subckt\s", text, re.M):
                nl = None  # already spectre: copy verbatim
                (run_dir / f"{spec.name}.sp").write_text(text)
                m = _TOPCKT_RE.search(text)
                top = top_name or (m.group(1) if m else spec.name)
                return self._write_flow(req, ctx, run_dir, f"{spec.name}.sp", top, None)
            nl = Netlist.from_spice(text)
        else:
            raise MagicalError("spec has neither netlist nor netlist_path (and no known template)")
        assert nl is not None
        # IHP device names -> MAGICAL's mock dialect (nch/pch, ng -> nf), as the staged path does
        nl = map_netlist(nl, IHP, MAGICAL_MOCK)
        if not nl.name and nl.devices:
            nl = Netlist(name=spec.name, ports=nl.ports, devices=nl.devices, subckts=nl.subckts)
        text, top = spectre.write_spectre(nl, None if nl.name else top_name, model_map)
        sp = f"{spec.name}.sp"
        (run_dir / sp).write_text(text)
        top_nl = nl if nl.name else (nl.find_subckt(top) or nl)
        return self._write_flow(req, ctx, run_dir, sp, top, top_nl)

    def _write_flow(
        self,
        req: GenerateRequest,
        ctx: BackendContext,
        run_dir: Path,
        netlist: str,
        top: str,
        top_nl: Netlist | None,
    ) -> tuple[Path, str]:
        opts = req.options
        # symmetry constraints
        dev_pairs = [(p.a, p.b) for p in req.spec.constraints.symmetry_pairs]
        net_pairs = _parse_pairs(opts.get("symmetric_nets"))
        if top_nl is not None and (dev_pairs or net_pairs):
            names = {d.name for d in top_nl.devices}
            for a, b in dev_pairs:
                if a not in names or b not in names:
                    raise MagicalError(f"symmetry pair ({a}, {b}) names a device not in {top}")
            net_pairs = net_pairs + [
                p for p in spectre.derive_net_pairs(top_nl, dev_pairs) if p not in net_pairs
            ]
            sym, symnet = spectre.write_sym(
                top_nl,
                top,
                dev_pairs,
                net_pairs,
                tuple(_names(opts.get("vdd_nets")) or [])
                + tuple(_names(opts.get("vss_nets")) or [])
                + ("vdd", "vss", "gnd", "0"),
            )
            (run_dir / f"{top}.sym").write_text(sym)
            (run_dir / f"{top}.symnet").write_text(symnet)
        flow = self.build_flow(
            netlist,
            self.tech_files(ctx, opts),
            vdd=_names(opts.get("vdd_nets")),
            vss=_names(opts.get("vss_nets")),
        )
        path = run_dir / "flow.json"
        path.write_text(json.dumps(flow, indent=2) + "\n")
        return path, top

    @staticmethod
    def collect(run_dir: Path, top: str) -> tuple[Path | None, Path | None]:
        """Return (route.gds, place.gds) for the top cell (or newest route.gds if unknown)."""
        route = run_dir / f"{top}.route.gds" if top else None
        if route is None or not route.is_file():
            hits = sorted(run_dir.glob("*.route.gds"), key=lambda p: p.stat().st_mtime)
            route = hits[-1] if hits else None
        if route is None:
            return None, None
        place = run_dir / route.name.replace(".route.gds", ".place.gds")
        return route, place if place.is_file() else None

    async def _generate(self, req: GenerateRequest, ctx: BackendContext) -> OpResult:
        wrapper = self.wrapper(ctx)
        if not wrapper.is_file():
            raise MagicalError(f"MAGICAL wrapper not found: {wrapper} (set settings.magical_home)")
        run_dir = Path(ctx.run_dir).resolve()
        run_dir.mkdir(parents=True, exist_ok=True)
        msgs = [MOCK_NOTE]
        spec = req.spec
        has_netlist = spec.netlist is not None or spec.netlist_path is not None
        if req.template and not has_netlist:
            flow, top = self._stage_example(req.template, ctx, run_dir)
        else:
            if req.template:
                msgs.append(f"template {req.template!r} ignored: spec netlist given")
            flow, top = self._stage_netlist(req, ctx, run_dir)
        unsupported = [o for o in req.outputs if o != "gds"]
        if unsupported:
            msgs.append(f"outputs {unsupported} not produced by MAGICAL (gds only)")
        ctx.progress(0.1, "running MAGICAL")
        log_path = run_dir / "magical.log"
        res = await run_tool(
            [str(wrapper), str(flow)],
            cwd=run_dir,
            timeout=float(ctx.settings.get("timeout", _DEFAULT_TIMEOUT)),
            log_path=log_path,
            cancel_event=ctx.cancel_event,
        )
        artifacts = [Artifact(kind=ArtifactKind.LOG, path=str(log_path))]
        route, place = self.collect(run_dir, top)
        if res.cancelled:
            msgs.append("MAGICAL cancelled")
        elif res.timed_out:
            msgs.append("MAGICAL timed out")
        elif res.error:
            msgs.append(f"MAGICAL failed to start: {res.error}")
        elif res.returncode != 0:
            msgs.append(f"MAGICAL exited with {res.returncode}: {_tail(log_path)}")
        elif route is None:
            msgs.append(f"MAGICAL finished but wrote no route.gds: {_tail(log_path)}")
        ok = res.ok and route is not None
        if route is not None:
            cell = route.name.removesuffix(".route.gds")
            main_meta = {"cell": cell, "stage": "route", "main": True}
            artifacts.insert(
                0, Artifact(kind=ArtifactKind.GDS, path=str(route), metadata=main_meta)
            )
            if place is not None:
                place_meta = {"cell": cell, "stage": "place"}
                artifacts.append(
                    Artifact(kind=ArtifactKind.GDS, path=str(place), metadata=place_meta)
                )
            if ok:
                msgs.insert(0, f"generated {route.name}")
        artifacts.append(Artifact(kind=ArtifactKind.OTHER, path=str(flow),
                                  metadata={"format": "magical_flow_json"}))  # fmt: skip
        if req.out_dir and ok and route is not None:
            out = Path(req.out_dir)
            out.mkdir(parents=True, exist_ok=True)
            for a in artifacts:
                if a.kind == ArtifactKind.GDS:
                    shutil.copyfile(a.path, out / Path(a.path).name)
        return OpResult(ok=ok, messages=msgs, artifacts=artifacts)


def _tail(path: Path, n: int = 5) -> str:
    if not path.is_file():
        return ""
    return " | ".join(path.read_text(errors="replace").strip().splitlines()[-n:])
