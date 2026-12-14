"""Staged MAGICAL flow: devices, constraint analysis, placement, replayed routing and checks.

Each op runs `driver.py` (under MAGICAL's python3.8) in a persistent run directory. The run
directory is the layout: a `magical_run` ref after `layout.create_from_netlist` and
`layout.place` (with `preview_path` = the placed GDS), a `gds` ref after `layout.route`.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aicdo.backends.base import BackendContext
from aicdo.backends.magical import ihp_flow, spectre
from aicdo.backends.magical.placement import placement_from_nodes, write_placement
from aicdo.core.runner import run_tool
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.cellspec import Constraints, SymmetryPair
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.modelmap import IHP, MAGICAL_MOCK, map_netlist, mock_message
from aicdo.ir.netlist import Netlist
from aicdo.ops.base import OpResult
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    LayoutCheckRequest,
    LayoutCheckResult,
    LayoutRefResult,
    NetlistAnalyzeRequest,
    NetlistAnalyzeResult,
    PlaceRequest,
    RouteRequest,
)

if TYPE_CHECKING:
    from aicdo.backends.magical import MagicalBackend

RUN_META = "aicdo_magical_run.json"
DRIVER = Path(__file__).with_name("driver.py")
MOCK_DIALECT = MAGICAL_MOCK.name
MOCK_NOTE = mock_message(MOCK_DIALECT) or "mock PDK, not manufacturable"
_TOPCKT_RE = re.compile(r"^\s*topckt\s+(\S+)", re.M)


class StagedError(Exception):
    pass


# ---------------------------------------------------------------- constraint files


def parse_sym(text: str, cell: str) -> Constraints:
    """Parse a MAGICAL `.sym` file: a line with two instances is a symmetric pair.

    MAGICAL prefixes instance names with the cell name (`ota5_M1`); the prefix is removed.
    Single-name lines are self-symmetric devices and carry no pair.
    """

    def bare(name: str) -> str:
        return name[len(cell) + 1 :] if name.startswith(cell + "_") else name

    pairs: list[SymmetryPair] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2:
            pairs.append(SymmetryPair(a=bare(parts[0]), b=bare(parts[1])))
    return Constraints(symmetry_pairs=pairs)


def parse_symnet(text: str) -> list[tuple[str, str]]:
    return [(p[0], p[1]) for p in (ln.split() for ln in text.splitlines()) if len(p) == 2]


# ---------------------------------------------------------------- run directory


def load_meta(run_dir: Path) -> dict[str, Any]:
    f = run_dir / RUN_META
    if not f.is_file():
        raise StagedError(f"MAGICAL run dir {run_dir} has no {RUN_META}; run create_from_netlist")
    data: dict[str, Any] = json.loads(f.read_text())
    return data


def run_dir_of(ref: LayoutRef, op: str) -> Path:
    """The MAGICAL run dir of a `magical_run` ref (or of a routed gds in a run dir)."""
    if ref.kind == "magical_run" and ref.run_dir:
        return Path(ref.run_dir)
    if ref.kind == "gds" and ref.path and (Path(ref.path).parent / RUN_META).is_file():
        return Path(ref.path).parent
    raise StagedError(
        f"{op} needs a magical_run layout ref from layout.create_from_netlist (magical), "
        f"got kind={ref.kind!r}"
    )


def _model_map(
    backend: MagicalBackend, ctx: BackendContext, opts: Mapping[str, Any]
) -> dict[str, str]:
    from aicdo.backends.magical import _parse_map

    return {**_parse_map(ctx.settings.get("model_map")), **_parse_map(opts.get("model_map"))}


def stage_netlist(
    backend: MagicalBackend,
    ctx: BackendContext,
    run_dir: Path,
    name: str,
    text: str,
    top: str | None,
    opts: Mapping[str, Any],
    constraints: Constraints | None,
) -> dict[str, Any]:
    """Write netlist, flow.json and (given constraints) .sym/.symnet. Returns the run meta."""
    from aicdo.backends.magical import _names

    run_dir.mkdir(parents=True, exist_ok=True)
    model_map = _model_map(backend, ctx, opts)
    msgs: list[str] = []
    if _TOPCKT_RE.search(text):  # already a MAGICAL spectre netlist: used verbatim
        m = _TOPCKT_RE.search(text)
        top_name = top or (m.group(1) if m else name)
        (run_dir / f"{name}.sp").write_text(text)
        top_nl = next((s for s in spectre.read_spectre(text).subckts if s.name == top_name), None)
    else:
        nl = Netlist.from_spice(text)
        # IHP device names -> MAGICAL's mock dialect (nch/pch, ng -> nf); other names pass
        nl = map_netlist(nl, IHP, MAGICAL_MOCK)
        if not nl.name and nl.devices:
            nl = Netlist(name=name, ports=nl.ports, devices=nl.devices, subckts=nl.subckts)
        sp_text, top_name = spectre.write_spectre(nl, None if nl.name else top, model_map)
        (run_dir / f"{name}.sp").write_text(sp_text)
        top_nl = nl if nl.name else (nl.find_subckt(top_name) or nl)
    flow_netlist = f"{name}.sp"
    write_constraints(run_dir, top_name, top_nl, constraints, opts)
    flow = backend.build_flow(
        flow_netlist,
        backend.tech_files(ctx, opts),
        vdd=_names(opts.get("vdd_nets")),
        vss=_names(opts.get("vss_nets")),
    )
    (run_dir / "flow.json").write_text(json.dumps(flow, indent=2) + "\n")
    meta = {"top": top_name, "name": name, "netlist": flow_netlist, "flow": "flow.json"}
    meta["messages"] = msgs
    (run_dir / RUN_META).write_text(json.dumps(meta, indent=2) + "\n")
    return meta


def write_constraints(
    run_dir: Path,
    top: str,
    top_nl: Netlist | None,
    constraints: Constraints | None,
    opts: Mapping[str, Any],
) -> bool:
    """Write `<top>.sym`/`.symnet` from constraints. False when there is nothing to write."""
    from aicdo.backends.magical import _names, _parse_pairs

    dev_pairs = [(p.a, p.b) for p in constraints.symmetry_pairs] if constraints else []
    net_pairs = _parse_pairs(opts.get("symmetric_nets"))
    if top_nl is None or not (dev_pairs or net_pairs):
        return False
    names = {d.name for d in top_nl.devices}
    for a, b in dev_pairs:
        if a not in names or b not in names:
            raise StagedError(f"symmetry pair ({a}, {b}) names a device not in {top}")
    net_pairs = net_pairs + [
        p for p in spectre.derive_net_pairs(top_nl, dev_pairs) if p not in net_pairs
    ]
    supplies = (
        tuple(_names(opts.get("vdd_nets")) or [])
        + tuple(_names(opts.get("vss_nets")) or [])
        + ("vdd", "vss", "gnd", "0")
    )
    sym, symnet = spectre.write_sym(top_nl, top, dev_pairs, net_pairs, supplies)
    (run_dir / f"{top}.sym").write_text(sym)
    (run_dir / f"{top}.symnet").write_text(symnet)
    return True


# ---------------------------------------------------------------- driver


async def run_driver(
    backend: MagicalBackend,
    ctx: BackendContext,
    mode: str,
    run_dir: Path,
    extra: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], Artifact]:
    """Run `driver.py MODE` in `run_dir`; returns (result, log artifact). Raises on failure."""
    wrapper = backend.wrapper(ctx)
    if not wrapper.is_file():
        raise StagedError(f"MAGICAL wrapper not found: {wrapper} (set settings.magical_home)")
    meta = load_meta(run_dir) if (run_dir / RUN_META).is_file() else {}
    request = {
        "mode": mode,
        "run_dir": str(run_dir.resolve()),
        "flow": str((run_dir / meta.get("flow", "flow.json")).resolve()),
        **(extra or {}),
    }
    req_path = run_dir / f"driver_{mode}.request.json"
    res_path = run_dir / f"driver_{mode}.result.json"
    log_path = run_dir / f"magical_{mode}.log"
    req_path.write_text(json.dumps(request, indent=2))
    res_path.unlink(missing_ok=True)
    res = await run_tool(
        [str(wrapper), str(DRIVER), mode, str(req_path), str(res_path)],
        cwd=run_dir,
        timeout=float(ctx.settings.get("timeout", 1800.0)),
        log_path=log_path,
        cancel_event=ctx.cancel_event,
    )
    log = Artifact(kind=ArtifactKind.LOG, path=str(log_path))
    if res.cancelled:
        raise StagedError(f"MAGICAL {mode} cancelled")
    if res.timed_out:
        raise StagedError(f"MAGICAL {mode} timed out")
    if res.error:
        raise StagedError(f"MAGICAL failed to start: {res.error}")
    if not res_path.is_file():
        raise StagedError(f"MAGICAL {mode} exited with {res.returncode}: {tail(log_path)}")
    data: dict[str, Any] = json.loads(res_path.read_text())
    if not data.get("ok"):
        raise StagedError(f"MAGICAL {mode} failed: {data.get('error')} ({tail(log_path)})")
    return data, log


def tail(path: Path, n: int = 5) -> str:
    if not path.is_file():
        return ""
    return " | ".join(path.read_text(errors="replace").strip().splitlines()[-n:])


def _flat_metrics(metrics: Mapping[str, Any]) -> dict[str, float | int | str]:
    return {k: v for k, v in metrics.items() if isinstance(v, int | float | str)}


# ---------------------------------------------------------------- ops


def _source_text(req: CreateFromNetlistRequest | NetlistAnalyzeRequest) -> str:
    if req.netlist_text is not None:
        return req.netlist_text
    p = Path(str(req.netlist_path))
    if not p.is_file():
        raise StagedError(f"netlist_path not found: {p}")
    return p.read_text(errors="replace")


def _run_base(ctx: BackendContext, name: str, out_dir: str | None, leaf: str) -> Path:
    if out_dir:
        return Path(out_dir)
    design_dir = Path(ctx.project_root) / ".aicdo" / "designs" / name
    return (design_dir if design_dir.is_dir() else Path(ctx.run_dir)) / leaf


async def analyze(
    backend: MagicalBackend, req: NetlistAnalyzeRequest, ctx: BackendContext
) -> OpResult:
    name = req.name or req.top or "design"
    base = _run_base(ctx, name, req.out_dir, "magical_analyze")
    shutil.rmtree(base, ignore_errors=True)
    meta = stage_netlist(backend, ctx, base, name, _source_text(req), req.top, req.options, None)
    data, log = await run_driver(backend, ctx, "analyze", base)
    top = str(meta["top"])
    sym = base / f"{top}.sym"
    if not sym.is_file():
        raise StagedError(f"MAGICAL wrote no {top}.sym")
    constraints = parse_sym(sym.read_text(), top)
    arts = [log]
    for f in (sym, base / f"{top}.symnet"):
        if f.is_file():
            arts.append(
                Artifact(kind=ArtifactKind.OTHER, path=str(f), metadata={"format": "magical_sym"})
            )
    msgs = [f"MAGICAL constraint analysis: {len(constraints.symmetry_pairs)} symmetric pair(s)"]
    return NetlistAnalyzeResult(ok=True, messages=msgs, artifacts=arts, constraints=constraints)


async def create(
    backend: MagicalBackend, req: CreateFromNetlistRequest, ctx: BackendContext
) -> OpResult:
    base = _run_base(ctx, req.name, req.out_dir, "magical")
    if ihp_flow.wants_ihp(ctx, req.options):  # IHP: native devices instead of the mock generator
        return await ihp_flow.create(backend, req, ctx, base)
    shutil.rmtree(base, ignore_errors=True)
    meta = stage_netlist(
        backend, ctx, base, req.name, _source_text(req), req.top, req.options, req.constraints
    )
    ctx.progress(0.1, "generating MAGICAL devices")
    want_abstract = bool(req.options.get("abstract"))
    data, log = await run_driver(backend, ctx, "devices", base, {"abstract": want_abstract})
    top = str(data.get("top") or meta["top"])
    arts = [log]
    if data.get("abstract"):  # device abstracts + connectivity, for problem_from_abstract()
        f = base / "abstract.json"
        f.write_text(json.dumps(data["abstract"], indent=1))
        arts.append(
            Artifact(kind=ArtifactKind.OTHER, path=str(f), metadata={"format": "magical_abstract"})
        )
    for dev in data.get("devices", []):
        arts.append(
            Artifact(
                kind=ArtifactKind.GDS,
                path=dev["gds"],
                metadata={"cell": dev["name"], "role": "device"},
            )
        )
    ref = LayoutRef(kind="magical_run", backend="magical", run_dir=str(base), cell=top)
    msgs = [
        f"MAGICAL generated {len(data.get('devices', []))} device(s); run dir {base}",
        MOCK_NOTE,
    ]
    return LayoutRefResult(ok=True, messages=msgs, artifacts=arts, layout=ref)


async def place(backend: MagicalBackend, req: PlaceRequest, ctx: BackendContext) -> OpResult:
    if ihp_flow.is_ihp_ref(req.layout) or (
        req.layout.device_lib and ihp_flow.wants_ihp(ctx, req.options)
    ):
        return await ihp_flow.place(backend, req, ctx)
    base = run_dir_of(req.layout, "layout.place")
    meta = load_meta(base)
    msgs: list[str] = []
    if req.placer not in (None, "", "ideaplace", "magical.ideaplace"):
        msgs.append(f"placer {req.placer!r} ignored: MAGICAL always uses IdeaPlaceEx")
    if req.constraints is not None and not req.constraints.is_empty():
        text = (base / meta["netlist"]).read_text()
        top = str(meta["top"])
        top_nl = next((s for s in spectre.read_spectre(text).subckts if s.name == top), None)
        write_constraints(base, top, top_nl, req.constraints, req.options)
    ctx.progress(0.1, "running IdeaPlaceEx")
    data, log = await run_driver(backend, ctx, "place", base)
    place_gds = str(data["place_gds"])
    metrics = _flat_metrics(data.get("metrics", {}))
    arts = [
        Artifact(
            kind=ArtifactKind.GDS, path=place_gds, metadata={"cell": data["top"], "stage": "place"}
        ),
        Artifact(
            kind=ArtifactKind.OTHER,
            path=str(data["state"]),
            metadata={"format": "magical_route_state"},
        ),
        log,
    ]
    nodes = data.get("nodes") or []
    if nodes:  # the placement handoff: placement.json (kind placement), as native / AICL / ALIGN
        placement = placement_from_nodes(nodes, ctx.pdk, str(data["top"]), metrics)
        arts.insert(1, write_placement(base, placement))
    else:
        msgs.append("no per-device positions from MAGICAL: placement.json not written")
    msgs += list(data.get("messages", [])) + [
        f"MAGICAL placement: hpwl {metrics.get('hpwl_um', 0):.1f} um, "
        f"area {metrics.get('area_um2', 0):.1f} um2",
        MOCK_NOTE,
    ]
    ref = LayoutRef(
        kind="magical_run",
        backend="magical",
        run_dir=str(base),
        cell=str(data["top"]),
        preview_path=place_gds,
    )
    return LayoutRefResult(ok=True, messages=msgs, artifacts=arts, layout=ref, metrics=metrics)


async def route(backend: MagicalBackend, req: RouteRequest, ctx: BackendContext) -> OpResult:
    if ihp_flow.is_ihp_ref(req.layout):
        return await ihp_flow.route(backend, req, ctx)
    base = run_dir_of(req.layout, "layout.route")
    if not (base / "route_state.json").is_file():
        raise StagedError(f"{base} has no placement; run layout.place first")
    msgs: list[str] = []
    if req.nets:
        msgs.append("nets ignored: MAGICAL routes all nets")
    if req.router not in (None, "", "anaroute", "magical.anaroute"):
        msgs.append(f"router {req.router!r} ignored: MAGICAL always uses Anaroute")
    ctx.progress(0.1, "replaying Anaroute")
    data, log = await run_driver(backend, ctx, "route", base)
    route_gds = Path(str(data["route_gds"]))
    metrics = _flat_metrics(data.get("metrics", {}))
    arts = [
        Artifact(
            kind=ArtifactKind.GDS,
            path=str(route_gds),
            metadata={"cell": data["top"], "stage": "route", "main": True},
        ),
        Artifact(
            kind=ArtifactKind.OTHER,
            path=str(base / "route_metrics.json"),
            metadata={"format": "json"},
        ),
        log,
    ]
    if req.out_dir:
        out = Path(req.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(route_gds, out / route_gds.name)
    ref = LayoutRef(kind="gds", path=str(route_gds), cell=str(data["top"]), backend="magical")
    msgs += [
        f"MAGICAL routing: wirelength {metrics.get('wire_length_um', 0):.1f} um, "
        f"{metrics.get('via_count', 0)} vias",
        MOCK_NOTE,
    ]
    return LayoutRefResult(ok=True, messages=msgs, artifacts=arts, layout=ref, metrics=metrics)


async def check(backend: MagicalBackend, req: LayoutCheckRequest, ctx: BackendContext) -> OpResult:
    if req.layout is None:
        raise StagedError("layout.check needs a MAGICAL layout ref")
    if ihp_flow.is_ihp_ref(req.layout):
        return await ihp_flow.check(backend, req, ctx)
    base = run_dir_of(req.layout, "layout.check")
    data, log = await run_driver(backend, ctx, "check", base)
    m = data.get("metrics", {})
    msgs = [
        "MAGICAL router evaluation: "
        + ", ".join(
            f"{k}={m[k]:.4g}" if isinstance(m[k], float) else f"{k}={m[k]}" for k in sorted(m)
        ),
        MOCK_NOTE,
    ]
    arts = [
        log,
        Artifact(
            kind=ArtifactKind.OTHER,
            path=str(data.get("metrics_file", "")),
            metadata={"format": "json"},
        ),
    ]
    return LayoutCheckResult(ok=True, messages=msgs, artifacts=arts, violations=None)
