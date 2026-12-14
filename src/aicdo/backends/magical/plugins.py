"""`magical.ideaplace` (placer) and `magical.anaroute` (router) plugins.

They translate nothing themselves: the neutral IR goes as JSON to `plugin_host.py`, a small
standalone host in MAGICAL's python3.8 (the step-1 host needs py>=3.11 and aicdo), which builds
IdeaPlaceEx / Anaroute inputs from it. Registered as entry points of `aicdo.placers` and
`aicdo.routers`; when MAGICAL is not installed the plugin fails to load and is listed with that
error.

MAGICAL home: `settings["magical_home"]` of the plugin context, `[backends.magical] magical_home`
of the project config, `AICDO_MAGICAL_HOME`, else `~/Workspace/tools/magical`. The availability
check (plugin construction) resolves it the same way.
"""

from __future__ import annotations

import dataclasses
import json
import os
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from aicdo.backends.magical import hier, profiles
from aicdo.ir.cellspec import Constraints
from aicdo.ir.modelmap import mock_message
from aicdo.ir.physical import (
    Block,
    InstanceDef,
    LayerRect,
    Net,
    Pin,
    PinRef,
    PlacedInstance,
    Placement,
    PlacementProblem,
    PlacementSymmetry,
    Rect,
    Routing,
    RoutingLayer,
    RoutingProblem,
    Tech,
    ViaDef,
)
from aicdo.plugins.base import Placer, PluginContext, Router, active_provider_settings
from aicdo.plugins.metrics import placement_metrics, routing_metrics
from aicdo.plugins.worker import PluginWorkerError, WorkerClient

DEFAULT_HOME = Path.home() / "Workspace" / "tools" / "magical"
HOST = Path(__file__).with_name("plugin_host.py")
#: Measured on the installed IdeaPlaceEx: 100 cells place, 101 or more abort (Eigen assertion /
#: heap corruption in the global placer), with any cell size, net set or symmetry.
IDEAPLACE_MAX_CELLS = 100
MOCK_NOTE = mock_message("magical-mock") or "mock PDK, not manufacturable"


class MagicalMissing(RuntimeError):
    pass


def magical_home(ctx: PluginContext | None = None) -> Path:
    raw = (
        (ctx.settings.get("magical_home") if ctx else None)
        or (ctx.provider_settings.get("magical_home") if ctx else None)
        or active_provider_settings("magical").get("magical_home")
        or os.environ.get("AICDO_MAGICAL_HOME")
    )
    return Path(str(raw)).expanduser() if raw else DEFAULT_HOME


def check_installed(home: Path) -> Path:
    wrapper = home / "run_magical.sh"
    if not wrapper.is_file() or not (home / "venv" / "bin" / "python").is_file():
        raise MagicalMissing(
            f"MAGICAL is not installed at {home} (need run_magical.sh and venv/bin/python)"
        )
    return wrapper


class _MagicalPlugin:
    host_name = ""
    _client: WorkerClient | None = None
    _home: Path | None = None

    def _ensure(self, ctx: PluginContext) -> WorkerClient:
        home = magical_home(ctx)
        if self._client is None or self._home != home:
            if self._client is not None:
                self._client.close()
            wrapper = check_installed(home)
            self._client = WorkerClient(
                python=str(home / "venv" / "bin" / "python"),
                name=self.host_name,
                command=[str(wrapper), str(HOST), "--name", self.host_name],
            )
            self._home = home
        return self._client

    def _call(self, request: BaseModel, options: dict[str, Any], ctx: PluginContext) -> Any:
        client = self._ensure(ctx)
        ctx.settings.setdefault("magical_home", str(self._home))
        return client.call(
            "run",
            {
                "request": request.model_dump(mode="json"),
                "options": options,
                "ctx": ctx.to_wire(),
            },
            ctx,
        )

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None


class IdeaPlaceOptions(BaseModel):
    grid_step_nm: int | None = Field(
        None, ge=1, description="Placement grid in nm (default: 200, MAGICAL's mock grid)"
    )
    halo_um: float = Field(
        0.0, ge=0, description="Every cell shape grown by this many um on all four sides (0: off)"
    )
    threads: int = Field(1, ge=1)
    simple_tech_file: str | None = Field(None, description="MAGICAL techfile.simple override")


class AnarouteOptions(BaseModel):
    grid_step_nm: int | None = Field(None, ge=1)
    symmetry_axis_nm: int | None = Field(
        None, description="Vertical symmetry axis (nm); default: centre of the region"
    )
    io_nets: list[str] = Field(
        default_factory=list, description="Nets that are cell ports (Anaroute addIOPort)"
    )
    via_cuts: tuple[int, int] = Field(
        (1, 2),
        description="Cuts per via as (rows, columns). The wide pad of a multi-cut via does not "
        "fit gate pads or interleaved source/drain strips: a run with such pins uses single cuts",
    )
    draw: Literal["anaroute", "native"] = Field(
        "anaroute",
        description="anaroute: write Anaroute's own metal and cuts; native: redraw its wires and "
        "vias with the native engine's via pads",
    )
    max_layers: int | None = Field(
        None, ge=2, description="Routing layers Anaroute may use, from the bottom (IHP: 5)"
    )


class IdeaPlace(_MagicalPlugin, Placer):
    name = "magical.ideaplace"
    host_name = "magical.ideaplace"
    title = "IdeaPlaceEx analog placer"
    group = "MAGICAL"
    provider = "magical"
    version = "0.1.0"
    description = "MAGICAL IdeaPlaceEx analog placer (mock TSMC40-like tech and IHP SG13G2)"
    Options = IdeaPlaceOptions
    constraints = ("symmetry_pairs", "self_symmetric")

    def __init__(self) -> None:
        check_installed(magical_home())  # listed with an error when MAGICAL is absent

    def place(self, problem: PlacementProblem, options: Any, ctx: PluginContext) -> Placement:
        opts = self.parse_options(options)
        wire = opts.model_dump(mode="json")
        prof = profiles.profile_of_tech(problem.tech)
        if (
            prof is not None
        ):  # a real PDK: IdeaPlaceEx's layer table from the tech, not the mock one
            wire["simple_tech_text"] = profiles.simple_tech_text(problem.tech, prof)
        try:
            raw = self._call(problem, wire, ctx)
        except PluginWorkerError as exc:
            if "exited (code" not in str(exc):
                raise
            raise PluginWorkerError(abort_message(str(exc), len(problem.instances))) from exc
        placement = Placement.model_validate(raw)
        placement.metrics = {**placement_metrics(problem, placement).flat(), **placement.metrics}
        _note(placement.messages, problem.tech)
        return placement


class IdeaPlaceHierOptions(IdeaPlaceOptions):
    groups: dict[str, str] = Field(
        default_factory=dict,
        description="Instance -> group name; instances not listed are top-level leaves. A JSON "
        "object string or the path of a JSON file also works (plugin options of a stage request "
        "hold scalars only)",
    )

    group_subckt: dict[str, str] = Field(
        default_factory=dict,
        description="Group -> source subckt. Groups of the same subckt share the sub-placement of "
        "the first one (sorted group name). Dict, JSON string or JSON file path as `groups`",
    )

    @field_validator("groups", "group_subckt", mode="before")
    @classmethod
    def _load_groups(cls, v: Any) -> Any:
        if isinstance(v, str):
            text = v if v.lstrip().startswith("{") else Path(v).expanduser().read_text()
            return json.loads(text)
        return v


class IdeaPlaceHier(IdeaPlace):
    """Hierarchical IdeaPlaceEx placement (sub-circuits first, then the system level, as
    MAGICAL's own flow places its ADC examples). Algorithm: `hier.py`, docs/backends/magical.md."""

    name = "magical.ideaplace_hier"
    title = "IdeaPlaceEx analog placer (hierarchical)"
    description = "IdeaPlaceEx per instance group, then the groups as blocks plus the top leaves"
    Options = IdeaPlaceHierOptions

    def place(self, problem: PlacementProblem, options: Any, ctx: PluginContext) -> Placement:
        opts = self.parse_options(options)
        assert isinstance(opts, IdeaPlaceHierOptions)
        passed = opts.model_dump(mode="json", exclude={"groups", "group_subckt"})
        groups = opts.groups
        members = hier.check_groups(problem, groups)
        rule = hier.top_rule(problem.constraints, groups)
        base = ctx.work_dir()

        def sub_ctx(tag: str) -> PluginContext:
            return dataclasses.replace(ctx, run_dir=base / tag)

        subs: dict[str, tuple[PlacementProblem, dict[str, PlacedInstance]]] = {}
        sizes: dict[str, int] = {}
        runtimes: dict[str, float] = {}
        reuse = hier.reuse_sources(members, opts.group_subckt)
        for g in [*(g for g in members if g not in reuse), *reuse]:  # placed groups first
            ms = members[g]
            sub = hier.sub_problem(problem, g, ms)
            sizes[g] = len(ms)
            t0 = time.monotonic()
            if g in reuse:
                src = reuse[g]
                placed = hier.reuse_placement(problem, src, members[src], subs[src][1], g, ms)
            elif len(ms) == 1:  # nothing to place
                placed = {ms[0]: PlacedInstance(name=ms[0], x=0, y=0)}
            else:
                got = super().place(sub, passed, sub_ctx(f"group_{g}"))
                placed = got.by_name()
            runtimes[g] = round(time.monotonic() - t0, 3)
            subs[g] = (sub, placed)
        subs = {g: subs[g] for g in members}
        top = hier.top_problem(problem, groups, members, subs, rule)
        if len(top.instances) > hier.MAX_CELLS:
            raise hier.HierError(
                f"top level has {len(top.instances)} cells: IdeaPlaceEx aborts above "
                f"{hier.MAX_CELLS} cells"
            )
        t0 = time.monotonic()
        tp = super().place(top, passed, sub_ctx("top"))
        top_s = round(time.monotonic() - t0, 3)
        by = tp.by_name()
        leaves = [by[i.name] for i in problem.instances if i.name not in groups]
        frames = hier.block_frames(members, subs, rule)
        flat = hier.flatten(members, subs, by, leaves, frames)
        own = {g: hier.group_bbox(*subs[g]) for g in members}
        grow = {g: frames[g][2] - (o[2] - o[0]) for g, o in own.items()}
        padded = {g: w for g, w in grow.items() if w}
        order = {i.name: k for k, i in enumerate(problem.instances)}
        flat.sort(key=lambda p: order[p.name])
        reused: dict[str, dict[str, Any]] = {}
        for g, src in reuse.items():
            reused.setdefault(opts.group_subckt[g], {"placed": src, "reused_by": []})[
                "reused_by"
            ].append(g)
        # cross-group flat pairs hold by construction when both blocks share one placement
        # (mirrored as blocks) and the two members are the same device of the subckt
        block_pairs = {frozenset(p) for p in rule.block_pairs}
        cross = [
            (p.a, p.b)
            for p in problem.constraints.symmetry_pairs
            if groups.get(p.a) and groups.get(p.b)
            and frozenset((groups[p.a], groups[p.b])) in block_pairs
            and reuse.get(groups[p.a], groups[p.a]) == reuse.get(groups[p.b], groups[p.b])
            and hier.member_key(p.a, groups[p.a]) == hier.member_key(p.b, groups[p.b])
        ]  # fmt: skip
        report = {
            "group_cells": sizes,
            "top_cells": len(top.instances),
            "block_pairs": [list(p) for p in rule.block_pairs],
            "cross_pair_counts": {"|".join(k): v for k, v in rule.cross_counts.items()},
            "dropped_cross_pairs": [list(p) for p in rule.dropped],
            "leaf_pairs": len(rule.leaf_pairs),
            "top_self": rule.top_self,
            "group_runtime_s": runtimes,
            "top_runtime_s": top_s,
            "block_width_padding_dbu": padded,
            "subckt_reuse": reused,
            "cross_pairs_by_construction": len(cross),
        }
        sym = tp.symmetry
        leaf_self = [n for n in rule.top_self if n not in members]
        placement = Placement(
            placements=flat,
            messages=[
                f"hierarchical IdeaPlaceEx: {len(members)} groups {sizes}, top "
                f"{len(top.instances)} "
                f"cells, block pairs {rule.block_pairs}, {len(rule.dropped)} leaf/group pair(s) "
                f"dropped at the top, top self {rule.top_self}, block-pair padding {padded} dbu; "
                f"sub-placement reuse {reused}, {len(cross)} cross-group pair(s) mirrored; "
                f"runtime {top_s} s top, {runtimes} s groups",
                *tp.messages,
            ],
            symmetry=PlacementSymmetry(
                axis_orientation="vertical",
                axis_um=sym.axis_um if sym else None,
                device_pairs=[*rule.leaf_pairs, *cross],
                self_devices=leaf_self,
                notes=[
                    "pairs/self hold by construction for top-level leaves and for cross-group "
                    "pairs of block-pair groups that share one sub-placement (mirrored as "
                    "blocks); pairs inside a group are symmetric about the group's own axis only"
                ],
            ),
        )
        placement.metrics = {
            **placement_metrics(problem, placement).flat(),
            "solver": "ideaplace_hier",
            "hier_report": json.dumps(report, sort_keys=True),
            "hier_groups": len(members),
            "hier_top_cells": len(top.instances),
            "hier_dropped_cross_pairs": len(rule.dropped),
            "runtime_s": round(sum(runtimes.values()) + top_s, 3),
        }
        return placement


class Anaroute(_MagicalPlugin, Router):
    name = "magical.anaroute"
    host_name = "magical.anaroute"
    title = "Anaroute analog router"
    group = "MAGICAL"
    provider = "magical"
    version = "0.1.0"
    description = "MAGICAL Anaroute analog router (mock TSMC40-like tech and IHP SG13G2)"
    Options = AnarouteOptions

    def __init__(self) -> None:
        check_installed(magical_home())

    def route(self, problem: RoutingProblem, options: Any, ctx: PluginContext) -> Routing:
        opts = AnarouteOptions.model_validate(self.parse_options(options).model_dump())
        wire = opts.model_dump(mode="json")
        sent = problem
        prof = profiles.profile_of_tech(problem.tech)
        if prof is not None:  # a real PDK: its metal stack with deck-complete vias and base layers
            sent = _pdk_problem(problem, prof, opts.max_layers or profiles.ANAROUTE_LAYERS)
            wire.update(profiles.router_options(problem.tech, prof))
            wire["grid_step_nm"] = opts.grid_step_nm or prof.grid_step_nm
        routing = Routing.model_validate(self._call(sent, wire, ctx))
        if opts.draw == "native":
            routing.shapes = []
        try:
            routing.metrics = {**routing_metrics(problem, routing).flat(), **routing.metrics}
        except Exception as exc:  # metrics are best effort on a router that drops net names
            routing.messages.append(f"metrics unavailable: {exc}")
        _note(routing.messages, problem.tech)
        return routing


def abort_message(error: str, cells: int, tail: int = 12) -> str:
    """A clear message for an IdeaPlaceEx abort (its worker died): the abort reason (the last
    assertion/error line) and the last IdeaPlace log lines, from the worker's stderr tail."""
    head, _, rest = error.partition("\n")
    lines = [ln.rstrip() for ln in rest.splitlines() if ln.strip()]
    reason = next(
        (ln for ln in reversed(lines) if "Assertion" in ln or "terminate" in ln or "free()" in ln),
        None,
    )
    out = [f"IdeaPlaceEx aborted while placing {cells} cells {head.split(' exited ')[-1]}"]
    if reason:
        out.append(f"reason: {reason[:400]}")
    if cells > IDEAPLACE_MAX_CELLS:
        out.append(
            f"note: IdeaPlaceEx aborts in its global placement for more than "
            f"{IDEAPLACE_MAX_CELLS} cells whatever their geometry (measured: 100 cells place, "
            f"101 abort); this problem has {cells}. Reduce the cell count (e.g. fewer m splits)"
        )
    out.append("last IdeaPlaceEx output:")
    out += [f"  {ln[:300]}" for ln in lines[-tail:]]
    return "\n".join(out)


def _note(messages: list[str], tech: Tech) -> None:
    """The mock-PDK warning for mock techs (the host adds the note of a real PDK itself)."""
    prof = profiles.profile_of_tech(tech)
    if prof is not None:
        if not any(prof.label.lower() in m.lower() for m in messages):
            messages.append(f"MAGICAL on {prof.label} (real PDK geometry)")
    elif MOCK_NOTE not in "".join(messages):
        messages.append(MOCK_NOTE)


def _pdk_problem(problem: RoutingProblem, prof: profiles.PdkProfile, layers: int) -> RoutingProblem:
    """The problem as Anaroute gets it on a real PDK: the first N metals, other layers dropped."""
    tech = profiles.anaroute_tech(problem.tech, prof, layers)
    keep = {lay.name for lay in tech.layers}
    out = problem.model_copy(deep=True)
    out.tech = tech
    out.obstructions = [s for s in out.obstructions if s.layer in keep]
    for inst in out.instances:
        inst.obstructions = [s for s in inst.obstructions if s.layer in keep]
        for pin in inst.pins:
            pin.shapes = [s for s in pin.shapes if s.layer in keep]
    return out


def _ihp_problem(problem: RoutingProblem, layers: int) -> RoutingProblem:
    """The IHP view of `_pdk_problem` (kept for callers that name IHP)."""
    return _pdk_problem(problem, profiles.IHP, layers)


# ---------------------------------------------------------------- mock tech and abstracts


def mock_tech() -> Tech:
    """The routing stack of MAGICAL's mockPDK (TSMC40-like): M1..M7 with VIA1..VIA6.

    Mirrors `examples/mockPDK/mock.lef` (pitch 0.13 um, width/spacing 0.07 um) and the GDS
    numbers of `mock.techfile` (M1 = 31, VIA1 = 51). Results on it are not manufacturable.
    """
    layers = [
        RoutingLayer(
            name=f"M{i}",
            gds_layer=30 + i,
            direction="horizontal" if i % 2 else "vertical",
            pitch=130,
            track_pitch=130,
            width=70,
            spacing=70,
        )
        for i in range(1, 8)
    ]
    vias = [
        ViaDef(
            name=f"VIA{i}",
            lower=f"M{i}",
            upper=f"M{i + 1}",
            gds_layer=50 + i,
            cut_width=70,
            cut_spacing=70,
            enclosure_lower=30,
            enclosure_upper=30,
        )
        for i in range(1, 7)
    ]
    return Tech(
        name="magical-mock",
        dbu_per_um=1000,
        manufacturing_grid=1,
        layers=layers,
        vias=vias,
        mock=True,
    )


def problem_from_abstract(
    abstract: dict[str, Any], constraints: Constraints | None = None
) -> PlacementProblem:
    """A `PlacementProblem` from the `abstract` section of the driver's `devices` result.

    Device cells become blocks (pins translated to the block's lower-left corner, one per
    MAGICAL pin shape); instance names lose the `<top>_` prefix MAGICAL adds.
    """
    top = str(abstract["name"])
    tech = mock_tech()

    def bare(name: str) -> str:
        return name[len(top) + 1 :] if name.startswith(top + "_") else name

    blocks: dict[str, Block] = {}
    for name, b in abstract["blocks"].items():
        x0, y0, x1, y1 = b["bbox_nm"]
        pins = [
            Pin(
                name=p["name"],
                shapes=[
                    LayerRect(
                        layer=f"M{p['layer']}",
                        rect=Rect(
                            x1=p["rect"][0] - x0,
                            y1=p["rect"][1] - y0,
                            x2=p["rect"][2] - x0,
                            y2=p["rect"][3] - y0,
                        ),
                    )
                ],
            )
            for p in b["pins"]
            if 1 <= p["layer"] <= len(tech.layers)  # bulk pins carry no metal layer
        ]
        blocks[name] = Block(
            name=name, width=x1 - x0, height=y1 - y0, pins=pins, gds_path=b.get("gds"), cell=name
        )
    instances = [InstanceDef(name=bare(i["name"]), block=i["block"]) for i in abstract["instances"]]
    nets = [
        Net(
            name=n["name"],
            pins=[PinRef(instance=bare(r["instance"]), pin=r["pin"]) for r in n["pins"]],
            kind="power" if n.get("power") else "ground" if n.get("ground") else "signal",
        )
        for n in abstract["nets"]
    ]
    return PlacementProblem(
        name=top,
        tech=tech,
        blocks=blocks,
        instances=instances,
        nets=nets,
        constraints=constraints or Constraints(),
    )
