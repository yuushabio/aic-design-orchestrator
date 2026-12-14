"""The MAGICAL backend's IHP SG13G2 path: native devices, IdeaPlaceEx, Anaroute.

MAGICAL's own device generator is hard-wired to a mock TSMC40-like PDK, so on IHP the staged ops
delegate to the native layout engine (real IHP PCell devices and abstracts, KLayout assembly) with
the MAGICAL placer and router as its plugins:

- `layout.create_from_netlist`: native devices (`problem.json`, `devices.gds`);
- `layout.place`: the `magical.ideaplace` plugin on the native `PlacementProblem`;
- `layout.route`: the `magical.anaroute` plugin on the native `RoutingProblem`, the routed IHP GDS
  (pin labels included) is written by the native assembler, so KLayout DRC/LVS can check it.

The path is chosen by the backend option `pdk=ihp-sg13g2`, or automatically when the design's PDK
is IHP; `pdk=mock` keeps the mock flow. Refs of the path stay `native`/`gds` refs of a native run
directory, owned by the `magical` backend.

The devices come from the native IHP PCells (option `devices=native`) or from MAGICAL's own
device generator, forked for IHP SG13G2 (`devices=magical`, `devgen/`: MOS lv/hv, rsil / rppd /
rhigh, cap_cmim; other devices are reported as unsupported, never drawn by the other source).
`DeviceLibrary.generator` records which one made the library, so placing and routing say so.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aicdo.backends.base import BackendContext
from aicdo.backends.magical.devgen import generator_for
from aicdo.backends.magical.ihp_devices import (
    DEVICES_CHOICES,
    DEVICES_MAGICAL,
    MagicalDevicesBackend,
    MagicalNativeDevicesBackend,
)
from aicdo.backends.magical.placement import relabel_native
from aicdo.backends.magical.profiles import IHP, profile_for
from aicdo.ir.artifact import ArtifactKind
from aicdo.ir.devicelib import DeviceLibrary
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.base import OpResult
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    LayoutCheckRequest,
    LayoutCheckResult,
    LayoutRefResult,
    PlaceRequest,
    RouteRequest,
)

if TYPE_CHECKING:
    from aicdo.backends.magical import MagicalBackend

PLACER = "magical.ideaplace"
ROUTER = "magical.anaroute"
_PATH_NOTE = (
    "MAGICAL on {label}: native devices, IdeaPlaceEx placement, Anaroute routing "
    "(real PDK geometry; the mock-PDK flow was not used)"
)
_PATH_NOTE_MAGICAL_DEVICES = (
    "MAGICAL on {label}: MAGICAL's own devices (its generator ported to {label} rules), "
    "IdeaPlaceEx placement, Anaroute routing (real PDK geometry; the mock-PDK flow was not used)"
)
#: the notes for the IHP profile (the default when the PDK is not known)
PATH_NOTE = _PATH_NOTE.format(label=IHP.label)
PATH_NOTE_MAGICAL_DEVICES = _PATH_NOTE_MAGICAL_DEVICES.format(label=IHP.label)
#: the device source of a run when `options.devices` is not given.
DEFAULT_DEVICES = "native"


def devices_option(options: Mapping[str, Any]) -> str:
    """`options.devices`: `native` (IHP PCells) or `magical` (the MAGICAL generator port)."""
    val = str(options.get("devices") or DEFAULT_DEVICES).lower()
    if val not in DEVICES_CHOICES:
        raise ValueError(f"option devices must be one of {', '.join(DEVICES_CHOICES)}, not {val!r}")
    return val


def pdk_label(*names: str | None) -> str:
    """Display name of the first PDK among `names` that has a MAGICAL profile (IHP SG13G2 when
    none does), so a note names the PDK the run used."""
    for n in names:
        if n and (prof := profile_for(n)) is not None:
            return prof.label
    return IHP.label


def path_note(lib_file: str | None, pdk: str | None = None) -> str:
    """The path note for a run whose device library is `lib_file`, naming the PDK of the library
    (else `pdk`, else the default profile); the PCell note if the library is unknown."""
    lib_pdk: str | None = None
    own = False
    if lib_file:
        try:
            lib = DeviceLibrary.load(lib_file)
            lib_pdk, own = lib.pdk, lib.generator == DEVICES_MAGICAL
        except Exception:  # an unreadable library is reported by the op itself
            pass
    label = pdk_label(lib_pdk, pdk)
    return (_PATH_NOTE_MAGICAL_DEVICES if own else _PATH_NOTE).format(label=label)


def wants_ihp(ctx: BackendContext, options: Mapping[str, Any]) -> bool:
    """`options.pdk` wins (`ihp-sg13g2` or anything else = mock); else the design's PDK."""
    return profile_for(str(options.get("pdk") or ctx.pdk or "")) is not None


def is_ihp_ref(ref: LayoutRef | None) -> bool:
    """A native run directory (kind native, or the routed gds inside one)."""
    if ref is None:
        return False
    if ref.kind == "native":
        return True
    return ref.kind == "gds" and bool(
        ref.path and (Path(ref.path).resolve().parent / "problem.json").is_file()
    )


def _relabel(res: OpResult, notes: list[str]) -> OpResult:
    """Own the result's layout ref and say which path ran (failures keep their message)."""
    if isinstance(res, LayoutRefResult) and res.layout is not None:
        res.layout = res.layout.model_copy(update={"backend": "magical"})
    msgs = res.messages
    if "MAGICAL's own devices" in notes[0]:  # the shared engine says "native" about its devices
        msgs = [
            m.replace("(native devices)", "(MAGICAL devices)")
            .replace("producer native", "producer magical")
            .replace("native: ", "magical devices: ", 1)
            for m in msgs
        ]
    res.messages = [*notes, *msgs] if res.ok else [notes[0], *msgs]
    return res


def _native() -> Any:
    return MagicalNativeDevicesBackend()


async def create(
    backend: MagicalBackend, req: CreateFromNetlistRequest, ctx: BackendContext, run_base: Path
) -> OpResult:
    del backend
    prof = profile_for(str(req.options.get("pdk") or ctx.pdk or ""))
    try:
        devices = devices_option(req.options)
    except ValueError as exc:
        return OpResult(ok=False, messages=[str(exc)])
    own = devices == DEVICES_MAGICAL
    if own and prof is not None and generator_for(prof.pdk) is None:
        return OpResult(
            ok=False,
            messages=[
                f"MAGICAL has no device generator for {prof.pdk}; use the native devices "
                '(option devices="native"); no fallback is made'
            ],
        )
    opts = {**req.options, "pdk": prof.pdk if prof else IHP.pdk, "devices": devices}
    sub = req.model_copy(update={"out_dir": str(run_base), "options": opts})
    res = await (MagicalDevicesBackend() if own else _native()).handle(
        "layout.create_from_netlist", sub, ctx
    )
    note = (_PATH_NOTE_MAGICAL_DEVICES if own else _PATH_NOTE).format(
        label=pdk_label(prof.pdk if prof else None)
    )
    return _relabel(res, [note])


async def place(backend: MagicalBackend, req: PlaceRequest, ctx: BackendContext) -> OpResult:
    del backend
    notes = [path_note(req.layout.device_lib, ctx.pdk)]
    if req.placer not in (None, "", "ideaplace", PLACER):
        notes.append(f"placer {req.placer!r} ignored: the MAGICAL path always uses IdeaPlaceEx")
    sub = req.model_copy(update={"placer": PLACER})
    res = await _native().handle("layout.place", sub, ctx)
    if isinstance(res, LayoutRefResult) and res.ok and res.layout and res.layout.run_dir:
        # the native engine wrote placement.json for the magical.ideaplace plugin: it is a
        # MAGICAL placement, so the handoff names MAGICAL as its source
        art = relabel_native(Path(res.layout.run_dir))
        if art is not None:
            res.artifacts = [a for a in res.artifacts if a.kind != ArtifactKind.PLACEMENT] + [art]
    return _relabel(res, notes)


async def route(backend: MagicalBackend, req: RouteRequest, ctx: BackendContext) -> OpResult:
    del backend
    notes = [path_note(req.layout.device_lib, ctx.pdk)]
    if req.router not in (None, "", "anaroute", ROUTER):
        notes.append(f"router {req.router!r} ignored: the MAGICAL path always uses Anaroute")
    sub = req.model_copy(update={"router": ROUTER})
    res = await _native().handle("layout.route", sub, ctx)
    return _relabel(res, notes)


async def check(backend: MagicalBackend, req: LayoutCheckRequest, ctx: BackendContext) -> OpResult:
    """No DRC/LVS in MAGICAL: report the routing metrics and point at the KLayout checks."""
    del backend
    ref = req.layout
    if ref is None:
        return OpResult(ok=False, messages=["layout.check needs a layout ref"])
    run = Path(ref.run_dir) if ref.kind == "native" and ref.run_dir else Path(str(ref.path)).parent
    f = run / "routing.json"
    metrics: dict[str, Any] = {}
    if f.is_file():
        metrics = json.loads(f.read_text()).get("metrics", {})
    keys = ("wirelength_um", "vias", "unrouted", "shorts", "router_runtime_s")
    shown = ", ".join(f"{k}={metrics[k]}" for k in keys if k in metrics)
    msgs = [
        path_note(ref.device_lib, ctx.pdk),
        "routing metrics: " + (shown or "none (route first)"),
        "no DRC/LVS in MAGICAL: run verify.drc / verify.lvs (klayout) on routed.gds "
        f"with {run / 'netlist_lvs.sp'}",
    ]
    return LayoutCheckResult(ok=True, messages=msgs, violations=None)
