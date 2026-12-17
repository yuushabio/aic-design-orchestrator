"""AICL backend: drives the AICL web layout editor through its HTTP command API.

Never imports analace_kernel; see docs/backends/aicl-copilot-studio.md.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aicdo.backends.aicl import algorithms as algos
from aicdo.backends.aicl import commands, markers, parsers, results, shared, simulate, splitpins
from aicdo.backends.aicl import placement as aicl_placement
from aicdo.backends.aicl.client import (
    DEFAULT_TIMEOUT,
    DEFAULT_URL,
    AbstractError,
    AiclError,
    CommandClient,
    CommandReply,
    FilePayload,
)
from aicdo.backends.base import (
    AlgorithmInfo,
    Backend,
    BackendContext,
    CapabilityInfo,
    ProbeResult,
    UnsupportedOperation,
    unavailable,
)
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.devicelib import DeviceLibrary, LibraryError
from aicdo.ir.flatten import FlattenError, flatten, library, top_subckt
from aicdo.ir.handoff import (
    HandoffError,
    box_overlaps,
    group_positions,
    library_fits,
    members_of,
)
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import parse_spice, write_spice
from aicdo.ir.physical import Placement
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcRequest,
    DrcResult,
    ExportLayoutRequest,
    GenerateRequest,
    ImportGdsRequest,
    ImportGdsResult,
    LayoutRefResult,
    ListTemplatesRequest,
    ListTemplatesResult,
    LvsRequest,
    LvsResult,
    PlaceRequest,
    ReleaseRequest,
    RouteRequest,
    SimRequest,
    SimResult,
)
from aicdo.pdks.names import IHP, SKY130

__all__ = ["AiclBackend"]

_SUPPORTED = [
    "generator.generate",
    "generator.list_templates",
    "layout.export_gds",
    "layout.import_gds",
    "layout.create_from_netlist",
    "layout.place",
    "layout.route",
    "layout.release",
    "verify.drc",
    "verify.lvs",
    "sim.run",
]

#: Editor design name of an abstract: designs are shared across processes in one account.
DEFAULT_ABSTRACT_NAME = "{cell}__{process}"
LVS_MODES = ("hier", "flat", "auto")
PIN_JOIN_MODES = ("must_join", "relabel", "off")

_ALGO_TTL = 60.0  # seconds a fetched `options schema` is reused


@dataclass
class AbstractPrep:
    """What preparing abstract cells did: replies (for the log) and messages (warnings, notes)."""

    replies: list[CommandReply] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    #: Pins ``--must-join`` joined inside the cell, and could not (design -> pin -> why).
    joined: dict[str, list[str]] = field(default_factory=dict)
    unjoined: dict[str, dict[str, str]] = field(default_factory=dict)


@dataclass
class Prepared:
    """Abstract designs ready in the editor: the blocks to build with and what was done."""

    blocks: list[AbstractBlock]
    split: splitpins.SplitOutcome
    prep: AbstractPrep

    @property
    def messages(self) -> list[str]:
        return [*self.split.messages, *self.prep.messages]


def _plain_warnings(reply: CommandReply) -> list[str]:
    """Warnings of ``reply`` except the ``--must-join`` ones (reported once by the prepare step)."""
    skip = parsers.parse_join_report(reply).matched
    return [w for w in reply.warnings if w not in skip]


class _NoMustJoin(AbstractError):
    """The editor does not know ``--must-join`` (an editor older than aicl 71f91651)."""


#: The GDS export a job saves of its canvas: outline and port labels, so DRC/LVS can use it.
SAVED_GDS_EXPORT = "export gds boundary=on labels=ports"


class AiclBackend(Backend):
    name = "aicl-copilot-studio"
    aliases = ("aicl",)
    title = "AICL Co-Pilot Studio"
    pdks = {IHP: None, SKY130: None}

    def capabilities(self) -> dict[str, CapabilityInfo]:
        caps = {op: CapabilityInfo(features={"remote": True}) for op in _SUPPORTED}
        # `abstracts`: the ops that take the design's abstract blocks (others ignore them)
        session = {"remote": True, "session": True, "abstracts": True}
        caps["layout.create_from_netlist"] = CapabilityInfo(
            features={
                **session,
                # "Create with all backends": build onto the backend's own canvas and export it
                "render_options": [
                    {
                        "options": {"export_gds": True},
                        "design_options": {"canvas": "aicdo_{design}_cells"},
                    }
                ],
                # the gallery shows the exported canvas as it is and checks its device count
                "gallery": {"devices_hint": True},
            },
            note="build --no-place onto canvas aicdo_<name> (options.canvas); the canvas stays "
            "open (release it with layout.release; the account holds only a few)",
        )
        caps["layout.place"] = CapabilityInfo(
            features={**session, "exports_placement": True, "consumes_device_library": True},
            note="a session ref from aicl: groups, place [--placer], legalize; then `export "
            "placement` -> placement.json (kind placement). A layout with a device library "
            "(any backend's) is imported as abstract cells and built first, then placed",
        )
        caps["layout.route"] = CapabilityInfo(
            features={
                **session,
                "export_gds": True,
                "placement_from": True,
                "handoff_fallback": "on a fresh AICL canvas with its own devices",
                "handoff_library": "on the {producer} device cells (abstracts from the "
                "device library) in AICL",
            },
            note="needs a session ref from aicl (not a GDS): route [--router]; "
            "options.export_gds=true also downloads the GDS. With placement_path (stage param "
            "placement_from) it builds a fresh canvas, `place --from` the other backend's "
            "placement, then routes",
        )
        caps["sim.run"] = CapabilityInfo(
            features={
                "remote": True, "post_layout": True, "runner": True,
                # request options per extraction mode of the Simulation stage's layout source
                "post_layout_options": {
                    "devices": {"layout_only": True, "parasitics": "off"},
                    "parasitics": {"layout_only": True, "parasitics": "on"},
                },
                "options_schema": {
                    "type": "object",
                    "properties": {
                        "canvas": {
                            "type": "string", "title": "Canvas",
                            "description": "Open editor canvas. Defaults to the design’s "
                            "canvas when it belongs to this backend.",
                        },
                        "testbench": {
                            "type": "string", "title": "AICL testbench",
                            "description": "Use a named editor testbench, or leave empty for "
                            "the canvas default. Probe AICL to list installed testbenches.",
                        },
                        "post": {
                            "type": "boolean", "title": "Post-layout with LVS",
                            "description": "Run LVS and extract parasitics from the canvas.",
                        },
                        "layout_only": {
                            "type": "boolean", "title": "Simulate extracted layout only",
                            "description": "Use the extracted layout instead of the schematic.",
                        },
                        "parasitics": {
                            "type": "string", "title": "Parasitics",
                            "enum": ["on", "off", "r", "c"], "default": "on",
                            "description": "Applies to post-layout or layout-only simulation.",
                        },
                    },
                },
            },
            note="sim on an AICL canvas (options.canvas, or netlist_path 'session:<canvas>') or an "
            "editor sample (options.sample); options testbench, role, bias, param.<name>, post, "
            "layout_only, parasitics=on|off|r|c (post/layout_only only), on=runner|server; "
            "the testbench list is in the probe details",
        )
        caps["layout.release"] = CapabilityInfo(
            features=session, note="closes the session canvas (idempotent)"
        )
        return caps

    def __init__(self) -> None:
        self._schema: tuple[float, str, dict[str, Any] | None] | None = None
        #: Why `algorithms()` last came back empty (an editor without `options schema`).
        self.algorithms_reason = ""

    # ------------------------------------------------------------ algorithms

    async def _options_schema(self, c: CommandClient) -> dict[str, Any] | None:
        now = time.monotonic()
        if self._schema and self._schema[1] == c.url and now - self._schema[0] < _ALGO_TTL:
            return self._schema[2]
        data: dict[str, Any] | None = None
        try:
            data = algos.parse_schema((await c.run("options schema"))[0])
        except AiclError as exc:
            self.algorithms_reason = str(exc)
            return None
        self.algorithms_reason = "" if data else "the editor has no `options schema` command"
        self._schema = (now, c.url, data)
        return data

    async def algorithms(self, kind: str, ctx: BackendContext) -> list[AlgorithmInfo]:
        if kind == "cell":
            from aicdo.backends.algorithms import algorithm, prop
            from aicdo.ir.constraint_schema import constraint_fields

            return [
                algorithm(
                    "build",
                    "The AICL editor's `build`: creates the cell on the editor's canvas for a "
                    "process; per-device cell settings come from the editor's `options schema`.",
                    {
                        "process": prop("string", "Process name (default: the editor's)"),
                        "arrange": {
                            "type": "string",
                            "enum": list(aicl_placement.ARRANGE_CHOICES),
                            "default": "side by side",
                            "title": "Arrange cells",
                            "description": "side by side: the new cells are put in a wrapped, "
                            "roughly square row in netlist order with a 2 um gap (`place "
                            "--from`; no placer, no legalize). as built: AICL's own pile in "
                            "the middle of the canvas. Placing re-places everything either way.",
                        },
                        # each group becomes a `group ... --as <style>` command after the build
                        **constraint_fields(["matching_groups"], styles=commands.GROUP_STYLES),
                    },
                    label="AICL build",
                    default=True,
                )
            ]
        if kind not in ("placer", "router"):
            return []
        async with self.client(ctx) as c:
            data = await self._options_schema(c)
        return algos.algorithms_from_schema(data, kind) if data else []

    async def _catalogue(
        self, c: CommandClient, options: dict[str, Any]
    ) -> dict[str, list[AlgorithmInfo]] | None:
        """The placer/router catalogue, fetched only when algorithm options need validating."""
        if not any(k.startswith(("placer.", "router.")) for k in options):
            return None
        data = await self._options_schema(c)
        if not data:
            return None
        return {k: algos.algorithms_from_schema(data, k) for k in ("placer", "router")}

    # ------------------------------------------------------------ helpers

    @staticmethod
    def client(ctx: BackendContext) -> CommandClient:
        s = ctx.settings
        return CommandClient(
            url=str(s.get("url") or os.environ.get("AICDO_AICL_URL") or DEFAULT_URL),
            token=s.get("token") or os.environ.get("AICDO_AICL_TOKEN"),
            timeout=float(s.get("timeout", DEFAULT_TIMEOUT)),
        )

    @staticmethod
    def _save_files(replies: list[CommandReply], out_dir: Path) -> list[Artifact]:
        arts: list[Artifact] = []
        out_dir.mkdir(parents=True, exist_ok=True)
        for r in replies:
            for f in r.files:
                name = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(f.name).name) or "layout.gds"
                path = out_dir / name
                path.write_bytes(f.data)
                kind = ArtifactKind.GDS if name.lower().endswith(".gds") else ArtifactKind.OTHER
                arts.append(Artifact(kind=kind, path=str(path), metadata={"bytes": len(f.data)}))
        return arts

    @staticmethod
    def _transcript(replies: list[CommandReply], path: Path) -> Artifact:
        path.parent.mkdir(parents=True, exist_ok=True)
        text = "\n".join(f"> {r.command}\n{r.text}" for r in replies)
        path.write_text(text + "\n")
        return Artifact(kind=ArtifactKind.LOG, path=str(path))

    @staticmethod
    def _failure(replies: list[CommandReply]) -> str | None:
        for r in replies:
            if not r.ok:
                text = "; ".join(r.errors) or r.text or "failed"
                if "terminals their cells do not have" in text:
                    text += (
                        " (the abstract cells did not bind: GDS pin labels must match the "
                        "subcircuit ports; map them with the block's `ports`)"
                    )
                if "is an abstract cell of" in text:
                    text += (
                        " (the editor shares one design namespace per account across processes: "
                        "give the abstract another design name per process; the default "
                        "`abstract_name` setting is '{cell}__{process}', or set the block's "
                        "`design`)"
                    )
                return f"{r.command!r}: {text}"
        return None

    @staticmethod
    def _named(
        blocks: list[AbstractBlock], process: str, ctx: BackendContext
    ) -> list[AbstractBlock]:
        """``blocks`` with their editor design names set (``abstract_name`` pattern)."""
        pattern = str(ctx.settings.get("abstract_name") or DEFAULT_ABSTRACT_NAME)
        out: list[AbstractBlock] = []
        for b in blocks:
            if b.design:
                out.append(b)
                continue
            try:
                name = pattern.format(cell=b.cell, subckt=b.subckt_name, process=process)
            except (KeyError, IndexError, ValueError) as exc:
                raise AbstractError(
                    f"setting abstract_name={pattern!r} is not a name pattern "
                    "(use {cell}, {subckt} and {process})"
                ) from exc
            out.append(b.model_copy(update={"design": name}))
        return out

    @staticmethod
    def _pin_join_mode(ctx: BackendContext, options: Mapping[str, Any]) -> str:
        """``pin_join``: ``must_join`` (default), ``relabel`` or ``off``.

        The request option beats the backend setting; ``split_label_pins = false`` is the old
        spelling of ``off`` (``true`` leaves the default). Raises ``AbstractError`` for a value
        that is none of the three.
        """
        for source in (options, ctx.settings):
            raw = source.get("pin_join")
            if raw not in (None, ""):
                mode = str(raw).strip().lower().replace("-", "_")
                if mode not in PIN_JOIN_MODES:
                    raise AbstractError(
                        f"pin_join={raw!r} is not one of {', '.join(PIN_JOIN_MODES)}"
                    )
                return mode
            if "split_label_pins" in source and not commands.truthy(source["split_label_pins"]):
                return "off"
        return "must_join"

    @staticmethod
    def _tech(ctx: BackendContext, pdk: str | None) -> tuple[str, Any] | str:
        """``(klayout binary, tech)`` for the pin analysis, or why it cannot run."""
        return shared.tech_for(ctx, pdk)

    async def _split_pins(
        self,
        blocks: list[AbstractBlock],
        ctx: BackendContext,
        pdk: str | None,
        work: Path,
        only: Mapping[str, list[str]] | None = None,
    ) -> splitpins.SplitOutcome:
        """Relabel same-named pins on disconnected metal (see ``splitpins``); never raises.

        ``only`` ({design: pins}) restricts it to those pins (the ones ``--must-join`` could not
        join).
        """
        out = splitpins.SplitOutcome(blocks=list(blocks))
        if not blocks:
            return out
        tech = self._tech(ctx, pdk)
        if isinstance(tech, str):
            out.messages.append(f"note: {tech}")
            return out
        try:
            return await splitpins.split_blocks(blocks, tech[1], work / "split_pins", tech[0], only)
        except (splitpins.SplitError, FileNotFoundError, ValueError, OSError) as exc:
            out.messages.append(f"warning: pin labels not split: {exc}")
            return out

    async def _join_candidates(
        self, blocks: list[AbstractBlock], ctx: BackendContext, pdk: str | None, work: Path
    ) -> tuple[dict[str, list[str]], list[str]]:
        """Per design, the pins for ``--must-join`` (KLayout analysis), and notes."""
        return await shared.join_candidates(blocks, ctx, pdk, work)

    @staticmethod
    async def _has_must_join(c: CommandClient) -> bool:
        """Whether the editor knows ``abstract import --must-join`` (its ``help abstract``)."""
        try:
            reply = (await c.run("help abstract"))[0]
        except AiclError:
            return True  # cannot tell: try it; an unknown option is caught on the import
        return "--must-join" in reply.text or not reply.ok

    @staticmethod
    def _flatten_flag(ctx: BackendContext, options: Mapping[str, Any]) -> bool:
        """``flatten_abstract_netlists`` (request option, else backend setting; default false)."""
        return commands.truthy(
            options.get("flatten_abstract_netlists", ctx.settings.get("flatten_abstract_netlists"))
        )

    async def _prepare_designs(
        self,
        c: CommandClient,
        blocks: list[AbstractBlock],
        ctx: BackendContext,
        pdk: str | None,
        work: Path,
        options: Mapping[str, Any],
        process: str,
    ) -> Prepared:
        """Make the abstract cells' designs in the editor, with their same-named pins joined.

        ``pin_join`` picks how (see ``_pin_join_mode``). ``must_join`` imports the cells as they
        are with ``--must-join``; a pin the editor cannot join, or an editor without the option,
        falls back to ``relabel`` for those pins (the GDS copy, the ports and the top netlist, see
        ``splitpins``). ``flatten_abstract_netlists`` (default false) is a fallback for editors
        older than aicl 7acff64b, whose abstract reference was only the named ``.subckt`` block;
        remove it once those are gone.
        """
        mode = self._pin_join_mode(ctx, options)
        split = splitpins.SplitOutcome(blocks=list(blocks))
        notes: list[str] = []
        joins: dict[str, list[str]] | None = None
        if mode == "must_join" and blocks:
            found, why = await self._join_candidates(blocks, ctx, pdk, work)
            notes.extend(why)
            if found and not await self._has_must_join(c):
                notes.append(
                    "note: the editor has no `abstract ... --must-join`; relabelling the split "
                    "pins instead (pin_join = relabel)"
                )
                mode = "relabel"
            elif not why:
                joins = found
        if mode == "relabel":
            split = await self._split_pins(blocks, ctx, pdk, work)
        if self._flatten_flag(ctx, options) and split.blocks:
            split.blocks, msgs = splitpins.flatten_nested(split.blocks, work / "flat_abstracts")
            split.messages.extend(msgs)
        try:
            prep = await self._prepare_abstracts(c, split.blocks, process, joins)
        except _NoMustJoin:
            notes.append(
                "note: the editor refused `--must-join` (unknown option); relabelling the split "
                "pins instead (pin_join = relabel)"
            )
            split = await self._split_pins(blocks, ctx, pdk, work)
            joins = None
            prep = await self._prepare_abstracts(c, split.blocks, process, None)
        split.messages[:0] = notes
        if prep.unjoined:
            await self._relabel_unjoined(
                c, blocks, split, prep, joins or {}, ctx, pdk, work, process
            )
        return Prepared(split.blocks, split, prep)

    async def _relabel_unjoined(
        self,
        c: CommandClient,
        originals: list[AbstractBlock],
        split: splitpins.SplitOutcome,
        prep: AbstractPrep,
        joins: dict[str, list[str]],
        ctx: BackendContext,
        pdk: str | None,
        work: Path,
        process: str,
    ) -> None:
        """Pins ``--must-join`` could not join: relabel those pins and import the cells again."""
        bad = {d: sorted(p) for d, p in prep.unjoined.items()}
        todo = [b for b in originals if b.design_name in bad]
        fb = await self._split_pins(todo, ctx, pdk, work, bad)
        if not fb.active:
            prep.messages.append(
                "warning: pins that could not be joined inside the cell stay apart: "
                + "; ".join(f"{d}: {', '.join(p)}" for d, p in bad.items())
                + " (relabelling them failed too, see above)"
            )
            prep.messages.extend(fb.messages)
            return
        again = [b.model_copy(update={"replace": True}) for b in fb.blocks]
        rest = {d: [p for p in joins.get(d, []) if p not in bad[d]] for d in bad}
        redo = await self._prepare_abstracts(c, again, process, rest)
        prep.replies.extend(redo.replies)
        prep.messages.extend(fb.messages)
        prep.messages.extend(redo.messages)
        prep.messages.append(
            "note: falling back to pin_join = relabel for "
            + "; ".join(f"{d} ({', '.join(p)})" for d, p in bad.items())
        )
        prep.unjoined = redo.unjoined
        split.splits.update(fb.splits)
        by_design = {b.design_name: b for b in fb.blocks}
        split.blocks = [by_design.get(b.design_name, b) for b in split.blocks]

    @staticmethod
    def _top_with_split(plan: Any, outcome: splitpins.SplitOutcome) -> list[str]:
        """Connect the added pins in the top netlist the plan sends; returns messages."""
        if not outcome.active:
            return []
        if plan.netlist is None:
            return [
                "warning: the top netlist is not a local file, so the split pins "
                "(NAME__k) are not connected in it"
            ]
        text, n = splitpins.rewrite_top(plan.netlist.text, outcome)
        plan.netlist = commands.NetlistFile(plan.netlist.path, text)
        return [f"connected the split pins on {n} instance(s) in the top netlist"]

    # ------------------------------------------------------------ interface

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        details: dict[str, Any] = {}
        async with self.client(ctx) as c:
            details["url"] = c.url
            try:
                health = await c.health()
            except AiclError as exc:
                return unavailable(
                    f"cannot reach the AICL editor at {c.url} "
                    f"([backends.aicl-copilot-studio] url or $AICDO_AICL_URL): {exc}",
                    **details,
                )
            details.update({k: health.get(k) for k in ("auth", "edition")})
            details["token"] = bool(c.token)
            if c.token:
                try:
                    reply = (await c.run("help"))[0]
                    details["token_ok"] = reply.ok
                    details["commands_catalogue"] = "help"  # no catalogue endpoint exists
                except AiclError as exc:
                    details["token_ok"] = False
                    details["token_error"] = str(exc)
                else:
                    details["runners"] = await self._runner_details(c)
                    details.update(await self._testbench_details(c))
        version = health.get("edition")
        ok = bool(health.get("ok"))
        return ProbeResult(
            available=ok,
            version=str(version) if version else None,
            details=details,
            reason="" if ok else f"AICL editor at {c.url} answered /health with ok=false",
        )

    @staticmethod
    async def _runner_details(c: CommandClient) -> dict[str, Any]:
        """`GET /api/runners/status`: paired/online runners and where verify/simulate run."""
        try:
            st = await c.runners_status()
        except AiclError as exc:
            return {"available": False, "error": str(exc)}
        if st is None:  # older editors lack the endpoint
            return {"available": False, "reason": "editor has no /api/runners/status"}
        runners = [
            {
                "id": r.get("id"),
                "name": r.get("name"),
                "online": bool(r.get("online")),
                "busy": bool(r.get("busy")),
                "version": r.get("version"),
                "platform": r.get("platform"),
                "last_seen": r.get("last_seen"),
            }
            for r in st.get("runners", [])
            if isinstance(r, dict)
        ]
        return {
            "available": True,
            "paired": st.get("paired"),
            "online": st.get("online"),
            "checks": st.get("checks", {}),
            "can": st.get("can", {}),
            "runners": runners,
        }

    @staticmethod
    async def _testbench_details(c: CommandClient) -> dict[str, Any]:
        try:
            reply = (await c.run("sim list"))[0]
        except AiclError:
            return {}
        names = [
            ln.text.split()[0]
            for ln in reply.lines
            if ln.kind != "in" and ln.text.split() and ln.text.split()[0] != "testbench"
        ]
        return {"testbenches": names} if reply.ok and names else {}

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op not in _SUPPORTED:
            raise UnsupportedOperation(self.name, op)
        run_dir = Path(ctx.run_dir)
        result: OpResult
        try:
            ctx.progress(0.0, f"aicl {op}")
            async with self.client(ctx) as c:
                if op == "sim.run" and isinstance(request, SimRequest):
                    result = await self._sim(c, request, run_dir, ctx.pdk)
                elif op == "generator.generate" and isinstance(request, GenerateRequest):
                    result = await self._generate(c, request, ctx, run_dir)
                elif op == "generator.list_templates" and isinstance(request, ListTemplatesRequest):
                    result = await self._list_templates(c, request)
                elif op == "verify.drc" and isinstance(request, DrcRequest):
                    result = await self._drc(c, request, run_dir)
                elif op == "verify.lvs" and isinstance(request, LvsRequest):
                    result = await self._lvs(c, request, run_dir, ctx.pdk)
                elif op == "layout.export_gds" and isinstance(request, ExportLayoutRequest):
                    result = await self._export_gds(c, request, run_dir)
                elif op == "layout.import_gds" and isinstance(request, ImportGdsRequest):
                    result = await self._import(c, request, ctx, run_dir)
                elif op == "layout.create_from_netlist" and isinstance(
                    request, CreateFromNetlistRequest
                ):
                    result = await self._create(c, request, ctx, run_dir)
                    await self._attach_preview(c, result, run_dir)
                elif op == "layout.place" and isinstance(request, PlaceRequest):
                    result = await self._place(c, request, run_dir, ctx)
                    await self._attach_preview(c, result, run_dir)
                elif op == "layout.route" and isinstance(request, RouteRequest):
                    result = await self._route(c, request, run_dir, ctx)
                    await self._attach_preview(c, result, run_dir)
                elif op == "layout.release" and isinstance(request, ReleaseRequest):
                    result = await self._release(c, request)
                else:
                    raise UnsupportedOperation(self.name, op, "unexpected request type")
        except AiclError as exc:
            return OpResult(ok=False, messages=[f"aicl {op} failed: {exc}"])
        ctx.progress(1.0, "done")
        return result

    # ------------------------------------------------------------ ops

    async def _generate(
        self, c: CommandClient, req: GenerateRequest, ctx: BackendContext, run_dir: Path
    ) -> OpResult:
        process = str(req.options.get("process") or commands.map_process(req.spec.pdk))
        out_dir = Path(req.out_dir) if req.out_dir else run_dir
        mode = self._lvs_mode(req)
        pre: Prepared | None = None
        if req.abstracts:
            req = req.model_copy(update={"abstracts": self._named(req.abstracts, process, ctx)})
            pre = await self._prepare_designs(
                c, req.abstracts, ctx, req.spec.pdk, out_dir, req.options, process
            )
            req = req.model_copy(update={"abstracts": pre.blocks})
        plan = commands.generate_plan(req, await self._catalogue(c, req.options))
        replies: list[CommandReply] = []
        prep_msgs: list[str] = []
        if pre is not None:
            replies.extend(pre.prep.replies)
            prep_msgs = [*pre.messages, *self._top_with_split(plan, pre.split)]
            if plan.want_lvs and mode == "auto" and any(b.taps is False for b in req.abstracts):
                mode = "flat"
                prep_msgs.append(
                    "LVS mode flat: an abstract has transistors but no substrate/well taps, "
                    "so the hierarchical LVS cannot match"
                )
        if plan.want_lvs and mode == "flat":
            plan.steps = [st for st in plan.steps if st.split()[0] != "lvs"]
        total = len(plan.steps)
        closed_note = ""
        try:
            for i, step in enumerate(plan.steps):
                ctx.progress(i / total, step.split()[0])
                replies.extend(await c.run(step, files=plan.files if i == 0 else None))
                if not replies[-1].ok:
                    break
        finally:
            # The account holds only a few canvases: close this one unless asked to keep it.
            if plan.close_canvas and replies:
                try:
                    closing = await c.run(commands.close_command(plan.canvas))
                    if closing and not closing[-1].ok:
                        closed_note = f"could not close canvas {plan.canvas}: {closing[-1].text}"
                except Exception as exc:  # noqa: BLE001 - closing is best effort
                    closed_note = f"could not close canvas {plan.canvas}: {exc}"
        log = self._transcript(replies, out_dir / "aicl.log")
        msgs = [*prep_msgs, *[f"note: {n}" for n in plan.notes]]
        if closed_note:
            msgs.append(f"warning: {closed_note}")
        elif not plan.close_canvas:
            msgs.append(f"canvas {plan.canvas} kept open")
        fail = self._failure(replies)
        if fail:
            return OpResult(ok=False, messages=[*msgs, f"aicl generate failed: {fail}"],
                            artifacts=[log])  # fmt: skip
        arts = self._save_files(replies, out_dir)
        for r in replies:
            msgs.extend(_plain_warnings(r))
        ok = True
        by_cmd = {r.command.split()[0]: r for r in replies}
        meta: dict[str, Any] = {}
        if plan.want_drc and (drc := parsers.parse_drc(by_cmd["drc"])):
            meta["drc_violations"] = drc.violations
            msgs.append("DRC clean" if drc.clean else f"DRC: {drc.violations} violation(s)")
        if not any(a.kind == ArtifactKind.GDS for a in arts):
            return OpResult(ok=False, messages=[*msgs, "editor returned no GDS file"],
                            artifacts=[log])  # fmt: skip
        if plan.want_lvs:
            hier = parsers.parse_lvs(by_cmd["lvs"]) if "lvs" in by_cmd else None
            used = "hier" if hier is not None else mode
            match: bool | None = hier.match if hier else None
            verdict = hier.verdict if hier else ""
            if hier is None or (not hier.match and mode == "auto" and req.abstracts):
                gds_art = next(a for a in arts if a.kind == ArtifactKind.GDS)
                flat = await self._flat_lvs(c, req, plan, gds_art.path, process, out_dir)
                if hier is not None:
                    msgs.append(f"hierarchical LVS {hier.verdict}; retrying flat")
                if flat.ok and flat.match is not None:
                    used, match = "flat", flat.match
                    verdict = flat.messages[0].removeprefix("LVS ")
                    msgs.extend(flat.messages[1:])
                    arts.extend(a for a in flat.artifacts if a.kind == ArtifactKind.LVS_REPORT)
                else:
                    msgs.extend(flat.messages)
            meta.update(lvs_match=match, lvs_mode=used)
            msgs.append("LVS match" if match else f"LVS {verdict or 'failed'}")
            if req.abstracts:
                msgs.append(f"LVS mode: {used}")
        for a in arts:
            a.metadata.update(meta)
        return OpResult(ok=ok, messages=msgs or ["generated"], artifacts=[*arts, log])

    @staticmethod
    def _lvs_mode(req: GenerateRequest) -> str:
        mode = str(req.options.get("lvs_mode") or "auto").strip().lower()
        if mode not in LVS_MODES:
            raise UnsupportedOperation(
                "aicl-copilot-studio",
                "generator.generate",
                f"lvs_mode {mode!r} (use {', '.join(LVS_MODES)})",
            )
        return mode

    async def _flat_lvs(
        self,
        c: CommandClient,
        req: GenerateRequest,
        plan: commands.GeneratePlan,
        gds_path: str,
        process: str,
        out_dir: Path,
    ) -> LvsResult:
        """``verify lvs --gds <exported> --netlist <flattened top>`` (needs no open canvas).

        The first message is the verdict ("LVS match" / "LVS mismatch ..."), the rest notes.
        """
        try:
            text = self._flat_netlist(req, plan)
        except (FlattenError, AbstractError, OSError) as exc:
            return LvsResult(ok=False, messages=[f"flat LVS not possible: {exc}"])
        path = out_dir / "flat_lvs.spice"
        path.write_text(text)
        lreq = LvsRequest(
            layout_path=gds_path,
            netlist_path=str(path),
            cell=plan.canvas,
            pdk=req.spec.pdk,
            out_dir=str(out_dir / "flat_lvs"),
            options={"on": str(req.options["on"])} if req.options.get("on") else {},
        )
        (out_dir / "flat_lvs").mkdir(parents=True, exist_ok=True)
        res = await self._lvs(c, lreq, out_dir / "flat_lvs")
        if not isinstance(res, LvsResult):
            return LvsResult(ok=False, messages=["flat LVS failed"])
        return res

    @staticmethod
    def _flat_netlist(req: GenerateRequest, plan: commands.GeneratePlan) -> str:
        """The top netlist with every subcircuit expanded to transistors, named like the canvas."""
        if plan.netlist is None:
            raise AbstractError("the top netlist is not a local file or inline netlist")
        texts = [plan.netlist.text]
        for b in req.abstracts:
            if not b.netlist_path:
                raise AbstractError(f"abstract {b.cell!r} has no netlist")
            texts.append(Path(b.netlist_path).expanduser().read_text(errors="replace"))
        subs = library(*texts)
        top = req.spec.top or top_subckt(plan.netlist.text)
        if top is None:
            raise AbstractError("no top subcircuit in the netlist")
        flat = flatten(subs, top)
        flat.name = plan.canvas
        out = write_spice(flat)
        return out + ".end\n"

    async def _list_templates(self, c: CommandClient, req: ListTemplatesRequest) -> OpResult:
        reply = (await c.run(commands.list_templates_steps(req.pdk)[0]))[0]
        if not reply.ok:
            return OpResult(ok=False, messages=[reply.text])
        templates = parsers.parse_samples(reply)
        if req.pdk:
            want = commands.map_process(req.pdk)
            templates = [t for t in templates if want in t.pdks]
        return ListTemplatesResult(templates=templates, messages=[f"{len(templates)} samples"])

    async def _canvas_gone_for_check(
        self, c: CommandClient, layout_path: str | None, what: str, fallback_gds: str | None = None
    ) -> tuple[str | None, str | None]:
        """``(failure, note)`` for an editor check (DRC / LVS) whose canvas may be gone.

        Canvas there: ``(None, None)``. Gone with a saved GDS: ``(None, warning)``, and the check
        runs on that GDS. Gone without one: ``(failure, None)``.
        """
        canvas = (layout_path or "").strip()
        if not canvas or canvas in commands.CURRENT_CANVAS or canvas.lower().endswith(".gds"):
            return None, None
        gone = await self._missing_canvas(
            c, LayoutRef(kind="session", backend=commands.BACKEND, canvas=canvas)
        )
        if gone is None:
            return None, None
        saved = Path(fallback_gds) if fallback_gds else None
        if saved is not None and saved.is_file():
            return None, (
                f"warning: canvas {canvas} is not open in the AICL editor; checked the GDS saved "
                f"after job {saved.parent.name}"
            )
        return (
            f"{gone}, and no GDS was saved for it. AICL {what} checks an open canvas: run "
            f"Routing (or Placing) with AICL again to rebuild the canvas, or run {what} with "
            "another backend"
        ), None

    async def _drc(self, c: CommandClient, req: DrcRequest, run_dir: Path) -> OpResult:
        why, note = await self._canvas_gone_for_check(c, req.layout_path, "DRC", req.fallback_gds)
        if why:
            return DrcResult(ok=False, messages=[why])
        if note:
            req = req.model_copy(update={"layout_path": str(req.fallback_gds)})
        plan = commands.drc_plan(req)
        replies = await c.run("\n".join(plan.steps), files=plan.files or None)
        out_dir = Path(req.out_dir) if req.out_dir else run_dir
        log = self._transcript(replies, out_dir / "aicl_drc.log")
        fail = self._failure(replies)
        outcome = parsers.parse_drc(replies[-1])
        if fail or outcome is None:
            return DrcResult(ok=False, messages=[fail or "no DRC result in reply"], artifacts=[log])
        report = out_dir / "drc.rpt"
        report.write_text(replies[-1].text + "\n")
        msgs = ["DRC clean"] if outcome.clean else [f"DRC: {outcome.violations} violation(s)"]
        head_msgs = [note] if note else []
        meta: dict[str, Any] = {"violations": outcome.violations, "categories": outcome.by_rule}
        arts = [log]
        chk = outcome.check
        if chk is not None:
            if prov := results.where(chk):
                msgs[0] += f" ({prov})"
            meta.update(on=chk.on, runtime_s=chk.runtime_s, backend=chk.backend)
            if chk.markers or chk.counts_by_rule:
                mpath = markers.write_markers(chk, out_dir)
                meta["markers_file"] = mpath.name
                arts.append(Artifact(kind=ArtifactKind.OTHER, path=str(mpath),
                                     metadata={"markers": len(chk.markers)}))  # fmt: skip
                if chk.markers_truncated:
                    msgs.append("markers truncated by the editor (2000 at most)")
        msgs += [f"{n} x {rule}" for rule, n in outcome.by_rule.items()]
        return DrcResult(
            violations=outcome.violations, messages=[*head_msgs, *msgs],
            artifacts=[Artifact(kind=ArtifactKind.DRC_REPORT, path=str(report), metadata=meta),
                       *arts],
        )  # fmt: skip

    @staticmethod
    def _netlist_for_canvas(
        req: LvsRequest, canvas: str, run_dir: Path, pdk: str | None = None
    ) -> tuple[str | None, str | None]:
        """The schematic for LVS of a canvas's saved GDS and why not (see `shared`)."""
        return shared.netlist_for_canvas_why(req, canvas, run_dir, pdk)

    async def _lvs(
        self, c: CommandClient, req: LvsRequest, run_dir: Path, ctx_pdk: str | None = None
    ) -> OpResult:
        why, note = await self._canvas_gone_for_check(c, req.layout_path, "LVS", req.fallback_gds)
        if why:
            return LvsResult(ok=False, messages=[why])
        if note:
            canvas = req.layout_path.strip()
            req = req.model_copy(update={"layout_path": str(req.fallback_gds)})
            # the saved GDS's top cell is the canvas: the schematic must define that name
            renamed, why_not = self._netlist_for_canvas(req, canvas, run_dir, ctx_pdk)
            if renamed is not None:
                req = req.model_copy(update={"netlist_path": renamed, "cell": req.cell or canvas})
            else:
                note = (
                    f"{note}; warning: the netlist could not be flattened ({why_not}); the "
                    "unflattened reference is compared (hierarchy, `m` on calls and a top name "
                    "other than the canvas are then left to the editor): check the verdict"
                )
        plan = commands.lvs_plan(req)
        replies = await c.run("\n".join(plan.steps), files=plan.files or None)
        out_dir = Path(req.out_dir) if req.out_dir else run_dir
        log = self._transcript(replies, out_dir / "aicl_lvs.log")
        fail = self._failure(replies)
        outcome = parsers.parse_lvs(replies[-1])
        if fail or outcome is None:
            return LvsResult(ok=False, messages=[fail or "no LVS result in reply"], artifacts=[log])
        report = out_dir / "lvs.rpt"
        report.write_text(replies[-1].text + "\n")
        head = (
            "LVS match" if outcome.match
            else "LVS: no verdict" if outcome.match is None
            else f"LVS {outcome.verdict}"
        )  # fmt: skip
        meta: dict[str, Any] = {"match": outcome.match}
        if outcome.match is None:
            reasons = [f"editor verdict {outcome.verdict!r}", outcome.provenance]
            head += f" ({'; '.join(r for r in reasons if r)})"
            msgs = [head]
        else:
            msgs = [head + (f" ({outcome.provenance})" if outcome.provenance else "")]
        if (chk := outcome.check) is not None:
            meta.update(on=chk.on, runtime_s=chk.runtime_s, backend=chk.backend,
                        verdict=chk.verdict, open_nets=len(chk.open_nets),
                        schematic_source=chk.schematic_source)  # fmt: skip
            msgs += outcome.mismatches
        return LvsResult(
            match=outcome.match,
            messages=[*([note] if note else []), *msgs],
            artifacts=[Artifact(kind=ArtifactKind.LVS_REPORT, path=str(report), metadata=meta),
                       log],
        )  # fmt: skip

    async def _sim(
        self, c: CommandClient, req: SimRequest, run_dir: Path, ctx_pdk: str | None = None
    ) -> SimResult:
        out_dir = Path(req.out_dir) if req.out_dir else run_dir
        steps, canvas, close = simulate.sim_plan(req, ctx_pdk)
        replies: list[CommandReply] = []
        try:
            for step in steps:
                replies.extend(await c.run(step))
                if not replies[-1].ok:
                    break
        finally:
            if close and replies:
                with contextlib.suppress(AiclError):
                    await c.run(commands.close_command(canvas))
        log = self._transcript(replies, out_dir / "aicl_sim.log")
        fail = self._failure(replies)
        if fail:
            if canvas and not close and canvas not in await self._canvases(c):
                fail = (
                    f"canvas {canvas} is not open in the AICL editor (editor restarted, or the "
                    "canvas was closed); the sim setup lives in the canvas: run Routing (or "
                    "Placing) with AICL again to rebuild it, then set up the sim"
                )
                if canvas == req.netlist_path.strip() and not req.options.get("canvas"):
                    # no AICL canvas at all: the netlist path stood in for its name
                    fail = (
                        "AICL simulation needs an AICL canvas: run Cell creation/Placing with "
                        "aicl first"
                    )
            return SimResult(ok=False, messages=[f"aicl sim failed: {fail}"], artifacts=[log])
        chk = replies[-1].result("sim")
        if not isinstance(chk, results.SimCheck):
            return SimResult(
                ok=False,
                messages=[
                    "no structured sim result in the reply: editor too old for `sim`, or the "
                    "canvas has no sim setup (give options.testbench, role and param.* or "
                    "options.sample, built in the same script)"
                ],
                artifacts=[log],
            )
        return simulate.sim_result(chk, out_dir, log_path=log)

    async def _attach_preview(self, c: CommandClient, result: OpResult, run_dir: Path) -> None:
        """Keep a GDS of the session canvas a job leaves, as the layout's ``preview_path``.

        The editor loses its canvases when it restarts; the saved GDS still serves exports
        (DRC/LVS, preview, other backends) of the last state. A GDS the job already exported
        (``options.export_gds``, the route handoff) is reused, else the canvas is exported now.
        """
        if not isinstance(result, LayoutRefResult) or not result.ok or result.layout is None:
            return
        ref = result.layout
        if ref.kind != "session" or ref.backend != commands.BACKEND:
            return
        # the incoming ref's preview_path shows the state before this job: replace it
        result.layout = ref = ref.model_copy(update={"preview_path": None})
        have = next(
            (
                a.path
                for a in result.artifacts
                if a.kind == ArtifactKind.GDS and Path(a.path).is_file()
            ),
            None,
        )
        if have is None:
            # the sign-off export (outline + port labels) so the saved GDS also serves DRC/LVS;
            # an editor without those options gets the plain export
            files: list[Any] = []
            err = ""
            for cmd in (SAVED_GDS_EXPORT, "export gds"):
                try:
                    reps = await c.run(f"open {commands.q(str(ref.canvas))}\n{cmd}")
                except AiclError as exc:
                    err = f": {exc}"
                    continue
                files = [f for r in reps for f in r.files if f.name.lower().endswith(".gds")]
                if not self._failure(reps) and files:
                    break
                files = []
            if not files:
                result.messages.append(f"note: could not save a GDS of the canvas{err}")
                return
            run_dir.mkdir(parents=True, exist_ok=True)
            dest = run_dir / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', str(ref.canvas))}_canvas.gds"
            dest.write_bytes(files[0].data)
            have = str(dest)
        result.layout = ref.model_copy(update={"preview_path": have})

    async def _export_gds(
        self, c: CommandClient, req: ExportLayoutRequest, run_dir: Path
    ) -> OpResult:
        canvas = req.layout_path.strip()
        gone = (
            await self._missing_canvas(
                c, LayoutRef(kind="session", backend=commands.BACKEND, canvas=canvas)
            )
            if canvas not in commands.CURRENT_CANVAS and not canvas.lower().endswith(".gds")
            else None
        )
        if gone:
            saved = Path(req.fallback_gds) if req.fallback_gds else None
            if saved is None or not saved.is_file():
                return OpResult(
                    ok=False,
                    messages=[
                        f"{gone}, and no GDS was saved for it; run Placing or Routing with AICL "
                        "again to rebuild the canvas"
                    ],
                )
            out = Path(req.out_path) if req.out_path else run_dir / saved.name
            out.parent.mkdir(parents=True, exist_ok=True)
            if out.resolve() != saved.resolve():
                shutil.copyfile(saved, out)
            return OpResult(
                messages=[
                    f"canvas {canvas} is not open in the AICL editor; exported the GDS saved "
                    f"after job {saved.parent.name}"
                ],
                artifacts=[Artifact(kind=ArtifactKind.GDS, path=str(out))],
            )
        replies = await c.run("\n".join(commands.export_gds_steps(req)))
        fail = self._failure(replies)
        if fail:
            return OpResult(ok=False, messages=[fail])
        files = [f for r in replies for f in r.files]
        if not files:
            return OpResult(ok=False, messages=["editor returned no GDS file"])
        if req.out_path:
            out = Path(req.out_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(files[0].data)
            arts = [Artifact(kind=ArtifactKind.GDS, path=str(out))]
        else:
            arts = self._save_files(replies, run_dir)
        return OpResult(messages=[f"wrote {Path(arts[0].path).name}"], artifacts=arts)

    async def _import(
        self, c: CommandClient, req: ImportGdsRequest, ctx: BackendContext, run_dir: Path
    ) -> OpResult:
        """A library record (``.json``) as before; a GDS file as abstract cells (scan + import)."""
        if commands.is_gds_path(req.gds_path):
            process = commands.map_process(ctx.pdk or "ihp-sg13g2")
            blocks = [
                b.model_copy(
                    update={
                        "gds_path": b.gds_path or req.gds_path,
                        "netlist_path": b.netlist_path or req.netlist_path,
                    }
                )
                for b in req.abstracts
            ]
            if not blocks and req.top_cell:
                blocks = [
                    AbstractBlock(
                        cell=req.top_cell, gds_path=req.gds_path, netlist_path=req.netlist_path
                    )
                ]
            if blocks:
                blocks = self._named(blocks, process, ctx)
                pre = await self._prepare_designs(
                    c, blocks, ctx, ctx.pdk, run_dir, getattr(req, "options", {}), process
                )
                blocks = pre.blocks
                log = self._transcript(pre.prep.replies, run_dir / "aicl_import.log")
                return ImportGdsResult(
                    messages=pre.messages,
                    cells=commands.abstract_names(blocks),
                    top_cell=blocks[0].cell,
                    artifacts=[log],
                )
            return await self._scan_gds(c, req, process, run_dir)
        replies = await c.run("\n".join(commands.import_steps(req)))
        fail = self._failure(replies)
        if fail:
            return ImportGdsResult(ok=False, messages=[fail])
        return ImportGdsResult(
            messages=[ln.text for r in replies for ln in r.lines if ln.kind != "in"],
            top_cell=req.top_cell,
            artifacts=[self._transcript(replies, run_dir / "aicl_import.log")],
        )

    async def _scan_gds(
        self, c: CommandClient, req: ImportGdsRequest, process: str, out_dir: Path
    ) -> OpResult:
        """No cells named: list the GDS top cells and which have a matching ``.subckt``."""
        (group,) = commands.group_abstracts(
            [AbstractBlock(cell="-", gds_path=req.gds_path, netlist_path=req.netlist_path)]
        )
        scan = (await c.run(group.scan(process), files=group.files))[0]
        log = self._transcript([scan], out_dir / "aicl_import.log")
        if not scan.ok:
            return ImportGdsResult(
                ok=False, messages=[self._failure([scan]) or "scan failed"], artifacts=[log]
            )
        rows = parsers.parse_abstract_scan(scan)
        msgs = [f"{len(rows)} top cell(s) in {Path(req.gds_path).name}"]
        if req.netlist_path:
            missing = [r.cell for r in rows if not r.has_subckt]
            if missing:
                msgs.append(
                    f"warning: no matching .subckt for {len(missing)} cell(s): "
                    + ", ".join(missing[:20])
                    + (" ..." if len(missing) > 20 else "")
                )
        return ImportGdsResult(messages=msgs, cells=[r.cell for r in rows], artifacts=[log])

    # ------------------------------------------------------------ abstract cells

    @staticmethod
    async def _run_ok(
        c: CommandClient, stmt: str, files: dict[str, FilePayload] | None = None
    ) -> CommandReply:
        reply = (await c.run(stmt, files=files))[0]
        if not reply.ok:
            what = "; ".join(reply.errors) or reply.text or "failed"
            raise AbstractError(f"{stmt.split(' --')[0]!r} failed: {what}")
        return reply

    @staticmethod
    def _note_joins(prep: AbstractPrep, reply: CommandReply) -> None:
        """Collect the per-pin ``--must-join`` lines of ``reply`` into ``prep``."""
        rep = parsers.parse_join_report(reply)
        for design, pins in rep.joined.items():
            have = prep.joined.setdefault(design, [])
            have.extend(p for p in pins if p not in have)
        for design, bad in rep.failed.items():
            prep.unjoined.setdefault(design, {}).update(bad)

    @staticmethod
    def _join_messages(prep: AbstractPrep) -> None:
        for design, pins in prep.joined.items():
            ok = [p for p in pins if p not in prep.unjoined.get(design, {})]
            if ok:
                prep.messages.append(
                    f"abstract {design}: pin(s) {', '.join(ok)} joined inside the cell (must-join)"
                )
        for design, bad in prep.unjoined.items():
            for pin, why in bad.items():
                prep.messages.append(f"warning: abstract {design}: pin {pin}: {why}")

    @staticmethod
    async def _has_substrate(c: CommandClient) -> bool:
        """Whether the editor has `--substrate` on `abstract import` and `abstract bind` (its
        `help abstract`). Opt-in: when it cannot be told, it is not used."""
        try:
            reply = (await c.run("help abstract"))[0]
        except AiclError:
            return False
        return reply.ok and "--substrate" in reply.text

    async def _prepare_abstracts(
        self,
        c: CommandClient,
        blocks: list[AbstractBlock],
        process: str,
        joins: Mapping[str, list[str]] | None = None,
    ) -> AbstractPrep:
        """scan, import (replacing when asked) and bind the blocks; check their pins.

        ``joins`` ({design: pins}, None for no ``--must-join`` at all) are the pins the editor
        joins inside the cell: passed on ``abstract import``, and with ``abstract bind
        NAME --must-join`` for a reused design whose joined pins differ (``ls designs``
        ``join_pins``; unknown there means bind). The editor's per-pin answers land in
        ``AbstractPrep.joined`` / ``unjoined``.

        Raises ``AbstractError`` for a cell missing in the GDS, a subcircuit missing in the
        netlist, or pins that do not match the subcircuit's ports (and no ``ports`` map for them).
        """
        prep = AbstractPrep()
        wanted_sub = [b for b in blocks if b.substrate_nodes]
        use_sub = bool(wanted_sub) and await self._has_substrate(c)
        if wanted_sub and not use_sub:
            prep.messages.append(
                "warning: this AICL editor has no `abstract ... --substrate`: the body node(s) "
                + "; ".join(f"{b.design_name}: {', '.join(b.substrate_nodes)}" for b in wanted_sub)
                + " cannot be bound to the substrate, so LVS may mismatch on them"
            )
        for g in commands.group_abstracts(blocks):
            gds_name = Path(g.gds).name
            text = g.files.get(g.netlist or "")
            subckts = (
                {sc.name: sc.ports for sc in parse_spice(text).subckts}
                if isinstance(text, str)
                else {}
            )
            scan = await self._run_ok(c, g.scan(process), g.files)
            prep.replies.append(scan)
            rows = {r.cell: r for r in parsers.parse_abstract_scan(scan)}
            for b in g.blocks:
                if b.design_name not in rows:
                    shown = ", ".join(sorted(rows)[:12]) + (" ..." if len(rows) > 12 else "")
                    raise AbstractError(
                        f"abstract {b.cell!r}: not a top cell of {gds_name} (cells: {shown})"
                    )
                if subckts and b.subckt_name not in subckts:
                    raise AbstractError(
                        f"abstract {b.cell!r}: no .subckt {b.subckt_name!r} in the netlist "
                        f"(subcircuits: {', '.join(sorted(subckts)[:12])}); "
                        "set `subckt` to the subcircuit it stands for"
                    )
                if not subckts:
                    prep.messages.append(
                        f"warning: abstract {b.cell}: no netlist given, so no check that "
                        "its subcircuit exists"
                    )
            designs = parsers.parse_designs(await self._run_ok(c, "ls designs"))
            todo: list[AbstractBlock] = []
            rebind: list[str] = []
            resub: list[AbstractBlock] = []
            for b in g.blocks:
                have = designs.get(b.design_name)
                if have is not None and have.kind != "abstract":
                    raise AbstractError(
                        f"abstract {b.cell!r}: a {have.kind} design named {b.design_name!r} "
                        "exists in the account; set another `design` name"
                    )
                if have is not None and b.replace:
                    delete = f"design delete {commands.q(b.design_name)}"
                    prep.replies.append(await self._run_ok(c, delete))
                    have = None
                if have is None:
                    todo.append(b)
                else:
                    prep.messages.append(
                        f"abstract {b.cell}: reusing the existing abstract design "
                        f"{b.design_name} (set replace to import it again)"
                    )
                    if joins is not None and self._join_differs(
                        have.join_pins, joins.get(b.design_name, [])
                    ):
                        rebind.append(b.design_name)
                    if use_sub and self._join_differs(have.substrate, b.substrate_nodes):
                        resub.append(b)
            by_join: dict[tuple[tuple[str, ...], tuple[str, ...]], list[AbstractBlock]] = {}
            for b in todo:
                key = (
                    tuple((joins or {}).get(b.design_name, [])),
                    tuple(b.substrate_nodes) if use_sub else (),
                )
                by_join.setdefault(key, []).append(b)
            for (join, sub), part in by_join.items():
                imp = await self._import_group(c, g, part, process, join, sub)
                prep.replies.append(imp)
                self._note_joins(prep, imp)
                prep.messages.extend(f"warning: {w}" for w in _plain_warnings(imp))
                prep.messages.append(
                    f"imported abstract cell(s) {', '.join(b.cell for b in part)} from {gds_name}"
                    + (
                        f" as {', '.join(b.design_name for b in part)}"
                        if any(b.design_name != b.cell for b in part)
                        else ""
                    )
                )
            for b in g.blocks:
                want = None if joins is None else joins.get(b.design_name, [])
                if b.ports:
                    cmd = commands.bind_command(b)
                    if want is not None:
                        cmd += commands.must_join_flag(want) or " --must-join none"
                    reply = await self._run_ok(c, cmd)
                elif b.design_name in rebind and want is not None:
                    reply = await self._run_ok(c, commands.bind_join_command(b.design_name, want))
                else:
                    continue
                prep.replies.append(reply)
                self._note_joins(prep, reply)
                prep.messages.extend(f"warning: {w}" for w in _plain_warnings(reply))
            for b in resub:  # a reused cell whose substrate nodes differ
                cmd = commands.bind_substrate_command(b.design_name, b.substrate_nodes)
                prep.replies.append(await self._run_ok(c, cmd))
            designs = parsers.parse_designs(await self._run_ok(c, "ls designs"))
            for b in g.blocks:
                self._check_pins(b, subckts.get(b.subckt_name), designs, prep)
        self._join_messages(prep)
        return prep

    @staticmethod
    def _join_differs(have: list[str] | None, want: list[str]) -> bool:
        """Whether a reused design's joined pins (None: not listed) need a ``bind``."""
        if have is None:
            return bool(want)  # unknown: bind when pins are wanted, else leave it
        return sorted(have) != sorted(want)

    async def _import_group(
        self,
        c: CommandClient,
        g: commands.AbstractGroup,
        part: list[AbstractBlock],
        process: str,
        join: tuple[str, ...],
        substrate: tuple[str, ...] = (),
    ) -> CommandReply:
        """``abstract import`` for ``part`` (all with the same ``--must-join`` and
        ``--substrate``: the editor applies both per command).

        Newer editors answer ``ok: false`` with ``N cell(s) not imported: X, Y`` as the last line
        (cells that did import stay imported; a skipped cell is only a warning); older ones
        answer ok with an error line (``imported nothing``). Both are raised, naming the cells.
        Raises ``_NoMustJoin`` when the option is unknown.
        """
        stmt = g.import_(part, process, join, substrate)
        reply = (await c.run(stmt, files=g.files))[0]
        text = "; ".join(reply.errors) or reply.text
        if not reply.ok or reply.errors:
            if join and "unknown option" in text and "must-join" in text:
                raise _NoMustJoin(text)
            failed = parsers.parse_import_failures(reply)
            if failed and not reply.errors:
                text = reply.text.strip().splitlines()[-1]
            if failed:
                done = [b.cell for b in part if {b.design_name, b.cell}.isdisjoint(failed)]
                text = f"{text} (not imported: {', '.join(failed)}" + (
                    f"; imported: {', '.join(done)})" if done else ")"
                )
            raise AbstractError(f"{stmt.split(' --')[0]!r} failed: {text or 'failed'}")
        return reply

    @staticmethod
    def _check_pins(
        b: AbstractBlock,
        ports: list[str] | None,
        designs: dict[str, parsers.DesignRow],
        prep: AbstractPrep,
    ) -> None:
        row = designs.get(b.design_name)
        if row is None or ports is None:
            return
        pins = set(row.terminals)
        wanted = {p: b.ports.get(p, p) for p in ports}
        missing = {p: pin for p, pin in wanted.items() if pin not in pins}
        if missing and all(pin.rsplit("__", 1)[0] in pins for pin in missing.values()):
            raise AbstractError(
                f"abstract {b.cell!r}: the existing abstract design {b.design_name!r} was "
                f"imported without the split pins ({', '.join(missing.values())}); set replace "
                "to import it again, or set pin_join = must_join or off"
            )
        if missing:
            raise AbstractError(
                f"abstract {b.cell!r}: subcircuit ports without a GDS pin label "
                f"({', '.join(f'{p} -> {pin}' for p, pin in missing.items())}); the GDS pins are "
                f"{', '.join(row.terminals)}. Map them with `ports` (subcircuit port -> GDS pin)"
            )
        extra = sorted(pins - set(wanted.values()))
        if extra:
            prep.messages.append(
                f"warning: abstract {b.cell}: GDS pin(s) {', '.join(extra)} have no subcircuit port"
            )

    # ------------------------------------------------------------ stage ops

    @staticmethod
    async def _canvases(c: CommandClient) -> list[str]:
        return parsers.parse_canvases((await c.run("ls canvases"))[0])

    async def _missing_canvas(self, c: CommandClient, layout: LayoutRef) -> str | None:
        """A message when ``layout`` is an AICL canvas the editor no longer has, else None."""
        if layout.kind != "session" or layout.backend != commands.BACKEND or not layout.canvas:
            return None
        if layout.canvas in await self._canvases(c):
            return None
        return (
            f"canvas {layout.canvas} is not open in the AICL editor "
            "(editor restarted, or the canvas was closed)"
        )

    async def _create(
        self, c: CommandClient, req: CreateFromNetlistRequest, ctx: BackendContext, run_dir: Path
    ) -> OpResult:
        out_dir = Path(req.out_dir) if req.out_dir else run_dir
        local: str | None = None
        if req.netlist_text is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            safe = re.sub(r"[^\w.\-]+", "_", req.name).strip("_") or "netlist"
            path = out_dir / f"{safe}.spice"
            path.write_text(req.netlist_text)
            local = str(path)
        pdk = ctx.pdk or "ihp-sg13g2"
        process = str(req.options.get("process") or commands.map_process(pdk))
        pre: Prepared | None = None
        if req.abstracts:
            req = req.model_copy(update={"abstracts": self._named(req.abstracts, process, ctx)})
            pre = await self._prepare_designs(
                c, req.abstracts, ctx, pdk, out_dir, req.options, process
            )
            req = req.model_copy(update={"abstracts": pre.blocks})
        plan = commands.create_plan(req, pdk, local)
        replies: list[CommandReply] = []
        msgs: list[str] = []
        if pre is not None:
            replies.extend(pre.prep.replies)
            msgs.extend([*pre.messages, *self._top_with_split(plan, pre.split)])
        # A canvas of that name (an earlier run of this design) is replaced.
        if plan.canvas in await self._canvases(c):
            closing = await c.run(commands.close_command(plan.canvas))
            replies.extend(closing)
            msgs.append(f"closed existing canvas {plan.canvas}")
        replies.extend(await c.run(plan.steps[0], files=plan.files or None))
        log = self._transcript(replies, out_dir / "aicl_create.log")
        fail = self._failure(replies)
        if fail:
            return LayoutRefResult(
                ok=False, messages=[*msgs, f"aicl create failed: {fail}"], artifacts=[log]
            )
        msgs.extend(w[0] for r in replies if (w := _plain_warnings(r)))
        msgs.append(f"built canvas {plan.canvas} (not placed)")
        try:
            mode = aicl_placement.arrange_mode(req.options.get("arrange"))
        except aicl_placement.AiclPlacementError as exc:
            return LayoutRefResult(
                ok=False, messages=[*msgs, f"aicl create failed: {exc}"], artifacts=[log]
            )
        if mode == "side by side":
            msgs.append(await self._arrange_side_by_side(c, plan.canvas, out_dir))
        arts = [log]
        if commands.truthy(req.options.get("export_gds", False)):  # for the cell gallery
            export = await c.run(f"open {commands.q(plan.canvas)}\nexport gds")
            gds = [x for x in self._save_files(export, out_dir) if x.kind == ArtifactKind.GDS]
            if self._failure(export) or not gds:
                msgs.append("GDS export of the new canvas failed; no gallery")
            else:
                arts = [*gds, log]
        ref = LayoutRef(kind="session", backend=commands.BACKEND, canvas=plan.canvas)
        return LayoutRefResult(messages=msgs, artifacts=arts, layout=ref)

    async def _arrange_side_by_side(self, c: CommandClient, canvas: str, out_dir: Path) -> str:
        """Put the canvas cells in a wrapped row with `place --from` (no placer, no legalize)."""
        try:
            rep = (await c.run(f"open {commands.q(canvas)}\nls cells"))[-1]
            rows = aicl_placement.arrange_rows(aicl_placement.parse_cells(rep.text))
            if not rows:
                return "arrange: no cells listed; left as built"
            body = aicl_placement.place_from_json(rows, 1000)
            (out_dir / "aicl_arrange.json").write_text(body)
            fname = "aicdo_arrange.json"
            replies = await c.run(
                f"open {commands.q(canvas)}\nplace --from {fname}", files={fname: body}
            )
        except AiclError as exc:
            return f"arrange failed ({exc}); cells left as built"
        fail = self._failure(replies)
        if fail:
            return f"arrange failed ({fail}); cells left as built"
        return f"arranged {len(rows)} cell(s) side by side (option arrange)"

    async def _import_library(
        self,
        c: CommandClient,
        device_lib: str | DeviceLibrary | None,
        name: str | None,
        out_dir: Path,
        ctx: BackendContext,
        options: Mapping[str, Any],
        verb: str,
        canvas: str | None = None,
    ) -> OpResult | tuple[DeviceLibrary, LayoutRefResult, Path, list[str]]:
        """Import a device library as abstract cells and build a (not placed) canvas of it.

        Each distinct device (a GDS cell of ``devices.gds``) is imported as an abstract with a
        one-device subcircuit (terminals = the cell's pin labels); the top netlist calls those
        subcircuits with the library's instance names and nets. Returns ``(library, create
        result, top netlist path, messages)``, or a failed `OpResult`.
        """
        try:
            lib = (
                device_lib
                if isinstance(device_lib, DeviceLibrary)
                else DeviceLibrary.load(str(device_lib))
            )
            lib.check()
        except LibraryError as exc:
            return LayoutRefResult(ok=False, messages=[f"aicl {verb} failed: {exc}"])
        blocks, _sub, top = shared.library_blocks(lib, out_dir)
        keep = ("canvas", "process", "pin_join", "split_label_pins", "abstract_name")
        opts = {k: v for k, v in options.items() if k in keep}
        opts["arrange"] = "as built"  # a placement (own placer or place --from) follows
        if canvas:
            opts["canvas"] = canvas
        made = await self._create(
            c,
            CreateFromNetlistRequest(
                netlist_path=str(top), name=name or lib.cell, top=lib.cell,
                out_dir=str(out_dir), abstracts=blocks, options=opts,
            ),
            ctx, out_dir,
        )  # fmt: skip
        if not isinstance(made, LayoutRefResult):
            return made
        pre = [
            f"{'placing' if verb == 'place' else 'routing'} the {lib.producer} device library: "
            f"{len(blocks)} device cell(s) imported "
            f"as abstract cells, {lib.instance_count} instance(s)",
            *made.messages,
        ]
        if not made.ok or made.layout is None:
            return LayoutRefResult(
                ok=False,
                messages=[*pre, f"aicl {verb} failed: could not build the library"],
                artifacts=made.artifacts,
            )
        return lib, made, top, pre

    async def _place_library(
        self, c: CommandClient, req: PlaceRequest, run_dir: Path, ctx: BackendContext
    ) -> OpResult:
        """Place a device library: its device cells become abstract cells of a new canvas.

        Each distinct device (a GDS cell of ``devices.gds``) is imported as an abstract with a
        one-device subcircuit (terminals = the cell's pin labels); the top netlist calls those
        subcircuits with the library's instance names and nets; AICL builds, places and later
        routes them with its own algorithms.
        """
        out_dir = Path(req.out_dir) if req.out_dir else run_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        imp = await self._import_library(
            c, req.layout.device_lib, req.name, out_dir, ctx, req.options, "place"
        )
        if isinstance(imp, OpResult):
            return imp
        lib, made, top, pre = imp
        placed = await self._place(
            c,
            req.model_copy(
                update={"layout": made.layout, "netlist_path": str(top), "out_dir": str(out_dir)}
            ),
            run_dir, ctx,
        )  # fmt: skip
        placed.messages = [*pre, *placed.messages]
        placed.messages += self._library_origin_export(lib, placed)
        placed.messages += shared.library_metrics(lib, placed)
        placed.artifacts = [*placed.artifacts, *made.artifacts]
        if isinstance(placed, LayoutRefResult) and placed.layout is not None:
            placed.layout = placed.layout.model_copy(update={"device_lib": req.layout.device_lib})
        return placed

    @staticmethod
    def _library_origin_export(lib: DeviceLibrary, placed: OpResult) -> list[str]:
        """Rewrite the exported placement.json in the producer's convention."""
        return shared.library_origin_export(lib, placed)

    async def _place(
        self, c: CommandClient, req: PlaceRequest, run_dir: Path, ctx: BackendContext
    ) -> OpResult:
        if req.layout.kind != "session" and req.layout.device_lib:
            return await self._place_library(c, req, run_dir, ctx)
        if (
            req.layout.kind == "session"
            and req.layout.backend != commands.BACKEND
            and req.layout.device_lib
        ):
            return await self._place_library(c, req, run_dir, ctx)
        out_dir = Path(req.out_dir) if req.out_dir else run_dir
        pre: list[str] = []
        arts: list[Artifact] = []
        gone = await self._missing_canvas(c, req.layout)
        if gone:
            # The editor lost the canvas (restarted, or closed by hand): rebuild it instead of
            # failing on `open`.
            if req.layout.device_lib:
                res = await self._place_library(c, req, run_dir, ctx)
                note = f"warning: {gone}; rebuilt it from the device library"
                res.messages = [note, *res.messages]
                return res
            if not req.netlist_path or not Path(req.netlist_path).is_file():
                return LayoutRefResult(
                    ok=False, messages=[f"aicl place failed: {gone}; run Cell creation again"]
                )
            opts = {k: v for k, v in req.options.items() if k in ("process", "pin_join")}
            made = await self._create(
                c,
                CreateFromNetlistRequest(
                    netlist_path=req.netlist_path, name=req.name or str(req.layout.canvas),
                    out_dir=str(out_dir), options={**opts, "canvas": str(req.layout.canvas)},
                ),
                ctx, out_dir,
            )  # fmt: skip
            if not made.ok:
                return LayoutRefResult(
                    ok=False, messages=[f"{gone}; recreating it failed", *made.messages],
                    artifacts=made.artifacts,
                )  # fmt: skip
            pre = [f"warning: {gone}; recreated it from the netlist", *made.messages]
            arts = list(made.artifacts)
        steps, notes = commands.place_steps(req, await self._catalogue(c, req.options))
        replies = await c.run("\n".join(steps))
        log = self._transcript(replies, out_dir / "aicl_place.log")
        msgs = [*pre, *(f"note: {n}" for n in notes)]
        fail = self._failure(replies)
        if fail:
            return LayoutRefResult(
                ok=False, messages=[*msgs, f"aicl place failed: {fail}"], artifacts=[log, *arts]
            )
        msgs.extend(w for r in replies for w in _plain_warnings(r))
        msgs.append(f"placed canvas {req.layout.canvas}")
        arts = [log, *arts]
        canvas = commands.session_canvas(req.layout, "layout.place")
        exported, exp_msgs = await self._export_placement(
            c, canvas, req.netlist_path, out_dir, ctx.pdk
        )
        msgs += exp_msgs
        if exported is not None:
            arts.insert(0, exported)
        return LayoutRefResult(messages=msgs, artifacts=arts, layout=req.layout)

    # ------------------------------------------------------------ placement handoff

    async def _split_groups(
        self, c: CommandClient, canvas: str, groups: list[str]
    ) -> dict[str, list[aicl_placement.CellRow]]:
        """Per-device boxes of group cells: ``split`` them on a scratch copy of the canvas."""
        if not groups:
            return {}
        tmp = f"{canvas}_split"
        found: dict[str, list[str]] = {}
        rows: dict[str, list[aicl_placement.CellRow]] = {}
        try:
            await c.run(commands.close_command(tmp), stop_on_error=False)
            dup = await c.run(f"duplicate {commands.q(canvas)} {commands.q(tmp)}")
            if not dup or not dup[-1].ok:
                return {}
            for g in groups:
                rep = (await c.run(f"split {commands.q(g)}"))[-1]
                members = aicl_placement.split_members(rep.text) if rep.ok else []
                if members:
                    found[g] = members
            cells = aicl_placement.parse_cells((await c.run("ls cells"))[0].text)
            by_name = {r.name: r for r in cells}
            for g, members in found.items():
                if all(m in by_name for m in members):
                    rows[g] = [by_name[m] for m in members]
        except AiclError:
            return rows
        finally:
            with contextlib.suppress(AiclError):
                await c.run(commands.close_command(tmp), stop_on_error=False)
                await c.run(f"open {commands.q(canvas)}")
        return rows

    async def _export_placement(
        self, c: CommandClient, canvas: str, netlist_path: str | None, out_dir: Path,
        pdk: str | None,
    ) -> tuple[Artifact | None, list[str]]:  # fmt: skip
        """``export placement`` of the canvas as ``placement.json`` (kind placement)."""
        try:
            reps = await c.run(f"open {commands.q(canvas)}\nexport placement")
        except AiclError as exc:
            return None, [f"placement export failed: {exc}"]
        file = next((f for r in reps for f in r.files if f.name.endswith(".json")), None)
        if file is None or not reps[-1].ok:
            return None, [
                "placement export unavailable (the editor has no `export placement`): "
                + (self._failure(reps) or "no file in the reply")
            ]
        try:
            data = json.loads(file.data)
            devices: list[str] | None = None
            if netlist_path and Path(netlist_path).is_file():
                devices = aicl_placement.netlist_devices(Path(netlist_path).read_text())
            names = [str(i["name"]) for i in data.get("instances", [])]
            if devices:
                cand = [n for n in names if len(members_of(n, set(devices)) or []) > 1]
            else:
                cand = [n for n in names if "_" in n]
            split = await self._split_groups(c, canvas, cand)
            placement = aicl_placement.from_export(data, devices, split, pdk)
        except (ValueError, KeyError, aicl_placement.AiclPlacementError) as exc:
            return None, [f"placement export unreadable: {exc}"]
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / "placement.json"
        path.write_text(json.dumps(placement.model_dump(mode="json"), indent=1))
        src = placement.source
        msgs = [
            f"exported the placement: {len(placement.placements)} entr(ies) for "
            f"{len(src.devices) if src else 0} device(s)"
        ]
        for g in src.groups if src else []:
            msgs.append(
                f"group {g.name} = {'+'.join(g.devices)}: "
                + ("per-device positions derived by split" if g.resolved else "kept as one cell")
            )
        art = Artifact(
            kind=ArtifactKind.PLACEMENT, path=str(path),
            metadata={"format": "json", "what": "placement", "backend": commands.BACKEND},
        )  # fmt: skip
        return art, msgs

    @staticmethod
    def _library_rows(
        lib: DeviceLibrary,
        foreign: Placement,
        pos: list[Any],
        cells: Mapping[str, aicl_placement.CellRow],
        msgs: list[str],
    ) -> list[tuple[str, int, int, str]]:
        """``place --from`` rows for a library placement (see `shared.library_rows`)."""
        return shared.library_rows(lib, foreign, pos, cells, msgs)

    async def _route_handoff(
        self, c: CommandClient, req: RouteRequest, run_dir: Path, ctx: BackendContext
    ) -> OpResult:
        """Route a placement made elsewhere: fresh canvas, ``place --from``, ``route``."""
        out_dir = Path(req.out_dir) if req.out_dir else run_dir
        raw = Path(str(req.placement_path)).expanduser()
        if not raw.is_file():
            return LayoutRefResult(ok=False, messages=[f"placement_path not found: {raw}"])
        if not req.netlist_path or not Path(req.netlist_path).is_file():
            return LayoutRefResult(
                ok=False,
                messages=["routing a foreign placement needs the design's netlist (netlist_path)"],
            )
        foreign = Placement.model_validate_json(raw.read_text())
        opts = dict(req.options)
        devices = aicl_placement.netlist_devices(Path(req.netlist_path).read_text(), req.top)
        canvas = str(opts.get("canvas") or f"aicdo_{req.name or 'handoff'}_ho")
        src_name = foreign.source.backend if foreign.source else "another backend"
        lib_file = str(req.layout.device_lib) if req.layout.device_lib else ""
        lib: DeviceLibrary | None = None
        no_lib_why = f"{src_name} left no device library"
        lib_probe: DeviceLibrary | None = None
        if lib_file:
            try:
                # the library as the placement used it (a variant of a cell the producer drew)
                lib_probe = DeviceLibrary.load(lib_file).for_placement(foreign)
                lib_probe.check()
                bad = library_fits(lib_probe.load_problem(), foreign)
            except (LibraryError, OSError, ValueError) as exc:
                bad = f"cannot read the device library: {exc}"
            if bad:
                no_lib_why = f"the {src_name} placement does not fit the device library ({bad})"
                lib_probe = None
        made: OpResult
        if lib_probe is not None:
            imp = await self._import_library(
                c, lib_probe, req.name or "handoff", out_dir, ctx, opts, "route", canvas
            )
            if isinstance(imp, OpResult):
                return imp
            lib, made, _top, pre = imp
            msgs = [
                f"routes the {src_name} placement on the {lib.producer} device cells "
                f"(abstracts from the device library) in AICL canvas {canvas}",
                *pre,
            ]
        if lib is None:
            made = await self._create(
                c,
                CreateFromNetlistRequest(
                    netlist_path=req.netlist_path, name=req.name or "handoff", top=req.top,
                    out_dir=str(out_dir),
                    options={"canvas": canvas, **{k: v for k, v in opts.items() if k == "process"}},
                ),
                ctx, out_dir,
            )  # fmt: skip
            if not made.ok:
                return made
            own = src_name == commands.BACKEND  # AICL's own placement: same cells, no caveat
            msgs = [
                *(
                    []
                    if own
                    else [
                        f"warning: {no_lib_why}: AICL rebuilds the cells with its own devices and "
                        f"copies the {src_name} positions; the routed cells are not {src_name}'s"
                    ]
                ),
                f"routes the {src_name} placement on a fresh AICL canvas {canvas}",
                *made.messages,
            ]
        arts = list(made.artifacts)
        failed_note = ""
        metrics: dict[str, float | int | str] = {}

        async def cells() -> list[aicl_placement.CellRow]:
            rep = (await c.run(f"open {commands.q(canvas)}\nls cells"))[-1]
            return aicl_placement.parse_cells(rep.text)

        try:
            rows = await cells()
            if commands.truthy(opts.get("split_groups", False)):
                for r in [r for r in rows if len(members_of(r.name, set(devices)) or []) > 1]:
                    await c.run(f"split {commands.q(r.name)}")
                rows = await cells()
                msgs.append("groups split into one cell per device (option split_groups)")
            cellmap: dict[str, list[str]] = {}
            unmapped = []
            # a library canvas has one cell per library instance (a primitive of several devices
            # included); otherwise a cell stands for the netlist devices its name decomposes into
            insts = {i.lower(): i for d in lib.devices for i in d.instances} if lib else {}
            for r in rows:
                if lib is not None:
                    low = r.name.lower()
                    key = low if low in insts else low.removeprefix("x")
                    m = [insts[key]] if key in insts else None
                else:
                    m = members_of(r.name, set(devices))
                if m is None:
                    unmapped.append(r.name)
                else:
                    cellmap[r.name] = m
            if unmapped:
                raise HandoffError(
                    f"AICL cell(s) {', '.join(unmapped)} do not map to "
                    + ("library instances" if lib else "netlist devices")
                )
            pos, problems = group_positions(foreign, cellmap, float(opts.get("adjacency_um", 0.5)))  # type: ignore[arg-type]
            if problems:
                raise HandoffError(
                    "cannot map the placement onto the AICL cells: "
                    + "; ".join(problems)
                    + ". Set split_groups=true to place the grouped devices as separate cells."
                )
            dbu = foreign.source.dbu_per_um if foreign.source else 1000
            if lib is not None:
                # one cell per device: the foreign positions apply as they are (no shift, so the
                # exported GDS lines up with the producer's placed GDS)
                if any(len(p.devices) != 1 for p in pos):
                    raise HandoffError("a device library cell maps to more than one device")
                rows_out = self._library_rows(lib, foreign, pos, {r.name: r for r in rows}, msgs)
            else:
                ox, oy = min(p.x for p in pos), min(p.y for p in pos)
                rows_out = [(p.cell, p.x - ox, p.y - oy, p.orient) for p in pos]
            body = aicl_placement.place_from_json(rows_out, dbu)
            (out_dir / "aicl_place_from.json").write_text(body)
            msgs += [p.note for p in pos if p.note]
            fname = "aicdo_placement.json"
            replies = await c.run(
                f"open {commands.q(canvas)}\nplace --from {fname}", files={fname: body}
            )
            fail = self._failure(replies)
            if fail:
                raise HandoffError(f"place --from failed: {fail}")
            msgs += [w for r in replies for w in r.warnings]
            after = await cells()
            ov = box_overlaps({r.name: (r.x, r.y, r.w, r.h) for r in after})
            if ov:
                msgs.append(
                    f"WARNING: {len(ov)} overlapping AICL cell pair(s) after applying the "
                    f"{src_name} positions (device sizes differ): "
                    + ", ".join(f"{a}/{b}" for a, b in ov)
                    + (
                        ""
                        if commands.truthy(opts.get("legalize", False))
                        else "; option legalize=true pushes them apart"
                    )
                )
            else:
                msgs.append("no overlapping cells after applying the placement")
            if commands.truthy(opts.get("legalize", False)):
                leg = await c.run("legalize")
                if fail := self._failure(leg):
                    raise HandoffError(f"legalize failed: {fail}")
                left = box_overlaps({r.name: (r.x, r.y, r.w, r.h) for r in await cells()})
                msgs.append(
                    "legalized: " + (f"{len(left)} overlap(s) left" if left else "no overlaps left")
                )
            metrics["handoff_overlaps"] = len(ov)
            steps = commands.route_steps(
                req.model_copy(update={"layout": aicl_placement.session_ref(canvas)}),
                await self._catalogue(c, req.options),
            )
            checks = [s for s in ("drc", "lvs") if commands.truthy(opts.get(s, False))]
            steps = [*steps[:2], *checks, *steps[2:]]
            replies = await c.run("\n".join(steps))
            arts.append(self._transcript(replies, out_dir / "aicl_route.log"))
            fail = self._failure(replies)
            if fail:
                raise HandoffError(f"aicl route failed: {fail}")
            msgs += [w for r in replies for w in r.warnings]
            open_nets = parsers.unrouted_nets(replies)
            if open_nets:
                msgs.insert(0, self._unrouted_message(open_nets))
            metrics["unrouted"] = len(open_nets)
            by_cmd = {r.command: r for r in replies}
            if "drc" in by_cmd and (d := parsers.parse_drc(by_cmd["drc"])):
                msgs.append("DRC clean" if d.clean else f"DRC: {d.violations} violation(s)")
            if "lvs" in by_cmd and (v := parsers.parse_lvs(by_cmd["lvs"])):
                msgs.append("LVS match" if v.match else f"LVS {v.verdict}")
            arts = [*self._save_files(replies, out_dir), *arts]
        except HandoffError as exc:
            failed_note = str(exc)
        if failed_note:
            with contextlib.suppress(AiclError):
                await c.run(commands.close_command(canvas), stop_on_error=False)
            return LayoutRefResult(ok=False, messages=[*msgs, failed_note], artifacts=arts)
        msgs.append(f"routed canvas {canvas}")
        return LayoutRefResult(
            ok=not metrics.get("unrouted"), messages=msgs, artifacts=arts,
            layout=aicl_placement.session_ref(canvas), metrics=metrics,
        )  # fmt: skip

    async def _route(
        self, c: CommandClient, req: RouteRequest, run_dir: Path, ctx: BackendContext
    ) -> OpResult:
        if req.placement_path:
            return await self._route_handoff(c, req, run_dir, ctx)
        gone = await self._missing_canvas(c, req.layout)
        if gone:
            return await self._route_rebuilt(c, req, run_dir, ctx, gone)
        steps = commands.route_steps(req, await self._catalogue(c, req.options))
        out_dir = Path(req.out_dir) if req.out_dir else run_dir
        replies = await c.run("\n".join(steps))
        log = self._transcript(replies, out_dir / "aicl_route.log")
        fail = self._failure(replies)
        if fail:
            return LayoutRefResult(
                ok=False, messages=[f"aicl route failed: {fail}"], artifacts=[log]
            )
        msgs = [w for r in replies for w in r.warnings]
        open_nets = parsers.unrouted_nets(replies)
        if open_nets:
            msgs.insert(0, self._unrouted_message(open_nets))
        msgs.append(f"routed canvas {req.layout.canvas}")
        arts = [log]
        if any(s.startswith("export gds") for s in steps):
            gds = self._save_files(replies, out_dir)
            if not any(a.kind == ArtifactKind.GDS for a in gds):
                return LayoutRefResult(
                    ok=False, messages=[*msgs, "editor returned no GDS file"], artifacts=[log]
                )
            arts = [*gds, log]
        return LayoutRefResult(
            ok=not open_nets, messages=msgs, artifacts=arts, layout=req.layout,
            metrics={"unrouted": len(open_nets)},
        )  # fmt: skip

    @staticmethod
    def _unrouted_message(nets: list[str]) -> str:
        return (
            f"aicl route failed: {len(nets)} net(s) not routed: {', '.join(nets)} "
            "(the canvas and the GDS are kept; the nets are open, LVS will mismatch)"
        )

    async def _route_rebuilt(
        self, c: CommandClient, req: RouteRequest, run_dir: Path, ctx: BackendContext, gone: str
    ) -> OpResult:
        """Route a lost canvas: rebuild it from the flow's placement, then the handoff route."""
        saved = Path(req.fallback_placement).expanduser() if req.fallback_placement else None
        if saved is None or not saved.is_file():
            return LayoutRefResult(
                ok=False,
                messages=[
                    f"aicl route failed: {gone}, and the flow has no placement to rebuild it "
                    "from; run Placing again"
                ],
            )
        canvas = str(req.layout.canvas)
        opts = {**req.options, "canvas": canvas}
        res = await self._route_handoff(
            c, req.model_copy(update={"placement_path": str(saved), "options": opts}),
            run_dir, ctx,
        )  # fmt: skip
        job = saved.parent.parent if saved.parent.name == "render" else saved.parent
        res.messages = [
            f"warning: canvas {canvas} was gone; rebuilt it from the placement of job "
            f"{job.name} (positions as placed; AICL re-imports the cells)",
            *res.messages,
        ]
        return res

    async def _release(self, c: CommandClient, req: ReleaseRequest) -> OpResult:
        canvas = commands.session_canvas(req.layout, "layout.release")
        if canvas not in await self._canvases(c):
            return OpResult(messages=[f"canvas {canvas} is not open"])
        reply = (await c.run(commands.close_command(canvas)))[0]
        if not reply.ok:
            return OpResult(ok=False, messages=[f"could not close canvas {canvas}: {reply.text}"])
        return OpResult(messages=[f"closed canvas {canvas}"])
