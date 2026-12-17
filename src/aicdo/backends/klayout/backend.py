"""KLayout backend: every op runs a short generated pya script (or a PDK deck) in batch mode."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from aicdo.backends.base import (
    Backend,
    BackendContext,
    CapabilityInfo,
    ProbeResult,
    UnsupportedOperation,
)
from aicdo.backends.klayout.parsers import parse_lvs_log, parse_lvsdb, parse_lyrdb, tail
from aicdo.backends.klayout.scripts import SCRIPT_OPS, build_script
from aicdo.core import runner
from aicdo.core.binaries import Located, expand_path, locate_binary, probe_tool
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.flatten import FlattenError
from aicdo.ir.netlist import parse_spice
from aicdo.ir.netlist_convert import apply_call_multipliers, to_lvs_cards
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import (
    AddShapesRequest,
    AddShapesResult,
    CreateCellRequest,
    CreateCellResult,
    DrcRequest,
    DrcResult,
    ExportLayoutRequest,
    ImportGdsRequest,
    ImportGdsResult,
    LvsRequest,
    LvsResult,
    PlaceInstanceRequest,
    ScreenshotRequest,
)
from aicdo.pdks.model import PdkDescriptor, load_pdk
from aicdo.pdks.names import IHP, SKY130

_VERIFY_OPS = ("verify.drc", "verify.lvs")
_OPS = (*SCRIPT_OPS, *_VERIFY_OPS)

# Defaults for DRC deck variables; override with settings["drc_vars"]. Density rules are
# chip-level checks and meaningless on an isolated cell, so they are off by default.
DEFAULT_DRC_VARS: dict[str, str] = {"run_mode": "deep", "density": "false"}
DEFAULT_LVS_VARS: dict[str, str] = {"run_mode": "flat"}


def build_script_argv(binary: str, script: Path, variables: dict[str, str]) -> list[str]:
    """argv for `klayout -b -nc -zz -r script -rd k=v ...`."""
    argv = [binary, "-b", "-nc", "-zz", "-r", str(script)]
    for k, v in variables.items():
        argv += ["-rd", f"{k}={v}"]
    return argv


def build_deck_argv(binary: str, deck: Path, variables: dict[str, str]) -> list[str]:
    """argv running a PDK rule deck (same switches as script runs)."""
    return build_script_argv(binary, deck, variables)


#: Options of `verify.lvs` this backend understands, as a capability feature (`options_schema`).
LVS_OPTIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "strict": {
            "type": "boolean",
            "title": "Strict LVS",
            "default": False,
            "description": "No implicit net joins (same-named nets stay apart) and missing or "
            "mislabeled top-level ports are errors",
        }
    },
}


class KLayoutBackend(Backend):
    name = "klayout"
    title = "KLayout"
    pdks = {IHP: None, SKY130: None}

    def capabilities(self) -> dict[str, CapabilityInfo]:
        caps = {op: CapabilityInfo(features={"mechanism": "klayout -b"}) for op in _OPS}
        # the web offers these as form fields next to the op's own parameters
        caps["verify.lvs"].features["options_schema"] = LVS_OPTIONS_SCHEMA
        # the run writes `<layout>_extracted.cir`: the Simulation stage simulates a layout with it
        caps["verify.lvs"].features["extracts_netlist"] = True
        return caps

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _binary(ctx: BackendContext) -> str:
        return expand_path(ctx.settings.get("binary") or "klayout")

    @staticmethod
    def _located(ctx: BackendContext) -> Located:
        return locate_binary(
            ctx.settings.get("binary"), "klayout", label="[backends.klayout] binary"
        )

    @staticmethod
    def _timeout(ctx: BackendContext) -> float | None:
        t = ctx.settings.get("timeout")
        return float(t) if t else None

    @staticmethod
    def _path(ctx: BackendContext, p: str) -> str:
        path = Path(p)
        return str(path if path.is_absolute() else ctx.project_root / path)

    def _pdk(self, ctx: BackendContext, name: str | None) -> PdkDescriptor | None:
        name = name or ctx.pdk
        if not name:
            return None
        return load_pdk(name, ctx.pdk_root, ctx.pdk_roots)

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        loc = self._located(ctx)
        version, reason = await probe_tool(
            loc, ["-b", "-v"], r"KLayout\s+(\d+(?:\.\d+)+)", label="[backends.klayout] binary"
        )
        return ProbeResult(
            available=version is not None,
            version=version,
            details={"binary": loc.path},
            reason=reason,
        )

    async def _run_script(
        self, op: str, params: dict[str, Any], ctx: BackendContext
    ) -> tuple[bool, dict[str, Any], str]:
        """Run the generated script; returns (ok, result dict, message-on-failure)."""
        ctx.run_dir.mkdir(parents=True, exist_ok=True)
        stem = op.replace(".", "_")
        script = ctx.run_dir / f"{stem}.py"
        params_file = ctx.run_dir / f"{stem}.params.json"
        result_file = ctx.run_dir / f"{stem}.result.json"
        log_file = ctx.run_dir / f"{stem}.log"
        script.write_text(build_script(op))
        params_file.write_text(json.dumps(params))
        result_file.unlink(missing_ok=True)
        argv = build_script_argv(
            self._binary(ctx), script, {"params": str(params_file), "result": str(result_file)}
        )
        res = await runner.run_tool(
            argv,
            cwd=ctx.run_dir,
            timeout=self._timeout(ctx),
            log_path=log_file,
            cancel_event=ctx.cancel_event,
        )
        data: dict[str, Any] = {}
        if result_file.is_file():
            try:
                data = json.loads(result_file.read_text())
            except ValueError:
                data = {}
        if res.ok and data.get("ok"):
            return True, data, ""
        msg = data.get("error") or res.error or _failure_text(res, log_file)
        return False, data, msg

    # ------------------------------------------------------------------ dispatch

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op not in _OPS:
            raise UnsupportedOperation(self.name, op, "not implemented by the KLayout backend")
        if op == "verify.drc":
            assert isinstance(request, DrcRequest)
            return await self._drc(request, ctx)
        if op == "verify.lvs":
            assert isinstance(request, LvsRequest)
            return await self._lvs(request, ctx)
        ctx.progress(0.0, op)
        result = await self._layout_op(op, request, ctx)
        ctx.progress(1.0, "done")
        return result

    async def _layout_op(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        p = self._path
        if op == "layout.import_gds":
            assert isinstance(request, ImportGdsRequest)
            params: dict[str, Any] = {
                "gds_path": p(ctx, request.gds_path),
                "top_cell": request.top_cell,
                "layout_path": p(ctx, request.layout_path) if request.layout_path else None,
            }
        elif op in ("layout.export_gds", "layout.export_oasis"):
            assert isinstance(request, ExportLayoutRequest)
            ext = "gds" if op.endswith("gds") else "oas"
            out = request.out_path
            out_path = (
                p(ctx, out) if out else str(ctx.run_dir / f"{Path(request.layout_path).stem}.{ext}")
            )
            params = {
                "layout_path": p(ctx, request.layout_path),
                "cell": request.cell,
                "out_path": out_path,
            }
        elif op == "layout.create_cell":
            assert isinstance(request, CreateCellRequest)
            params = {
                "layout_path": p(ctx, request.layout_path),
                "cell": request.cell,
                "dbu_per_um": request.dbu_per_um,
            }
        elif op == "layout.add_shapes":
            assert isinstance(request, AddShapesRequest)
            params = {
                "layout_path": p(ctx, request.layout_path),
                "cell": request.cell,
                "shapes": [s.model_dump(mode="json") for s in request.shapes],
            }
        elif op == "layout.place_instance":
            assert isinstance(request, PlaceInstanceRequest)
            params = {
                "layout_path": p(ctx, request.layout_path),
                "cell": request.cell,
                "instance": request.instance.model_dump(mode="json"),
            }
        else:
            assert isinstance(request, ScreenshotRequest)
            params = {
                "layout_path": p(ctx, request.layout_path),
                "cell": request.cell,
                "width": request.width,
                "height": request.height,
                "out_path": p(ctx, request.out_path)
                if request.out_path
                else str(ctx.run_dir / f"{Path(request.layout_path).stem}.png"),
                "layer_properties": self._lyp(ctx),
            }
        params = {k: v for k, v in params.items() if v is not None}
        ok, data, msg = await self._run_script(op, params, ctx)
        if not ok:
            return _failed(op, msg)
        return _layout_result(op, params, data)

    def _lyp(self, ctx: BackendContext) -> str | None:
        if not ctx.pdk:
            return None
        try:
            desc = self._pdk(ctx, None)
            lyp = desc.resolve(desc.layer_properties) if desc else None
        except (FileNotFoundError, ValueError):
            return None
        return str(lyp) if lyp and lyp.is_file() else None

    # ------------------------------------------------------------------ verify

    @staticmethod
    def _variant(request: DrcRequest | LvsRequest, ctx: BackendContext) -> str | None:
        """Requested DRC deck variant: `options.deck_variant`, else the backend setting."""
        v = request.options.get("deck_variant") or ctx.settings.get("deck_variant")
        return str(v).lower() if v else None

    def _deck(
        self, kind: str, request: DrcRequest | LvsRequest, ctx: BackendContext
    ) -> tuple[Path | None, str]:
        if request.deck:
            return Path(self._path(ctx, request.deck)), ""
        try:
            desc = self._pdk(ctx, request.pdk)
        except (FileNotFoundError, ValueError) as exc:
            return None, str(exc)
        if desc is None:
            return None, f"no PDK given and no explicit {kind} deck; set `pdk` or `deck`"
        if kind == "drc":
            variant = self._variant(request, ctx)
            rel = desc.klayout_drc_deck(variant)
            if rel is None:
                return None, (
                    f"PDK {desc.name} has no DRC deck variant {variant!r}; "
                    f"available: {', '.join(desc.drc_deck_variants()) or 'none'}"
                )
        else:
            rel = desc.lvs.get("klayout")
        if not rel:
            return None, f"PDK {desc.name} has no klayout {kind} deck"
        try:
            deck = desc.resolve(rel)
        except ValueError as exc:
            return None, str(exc)
        assert deck is not None
        return deck, ""

    def _out_dir(self, request: DrcRequest | LvsRequest, ctx: BackendContext) -> Path:
        out = Path(self._path(ctx, request.out_dir)) if request.out_dir else ctx.run_dir
        out.mkdir(parents=True, exist_ok=True)
        return out

    async def _run_deck(
        self, deck: Path, variables: dict[str, str], log_file: Path, ctx: BackendContext
    ) -> runner.ToolResult:
        argv = build_deck_argv(self._binary(ctx), deck, variables)
        return await runner.run_tool(
            argv,
            cwd=log_file.parent,
            timeout=self._timeout(ctx),
            log_path=log_file,
            cancel_event=ctx.cancel_event,
        )

    async def _drc(self, request: DrcRequest, ctx: BackendContext) -> DrcResult:
        deck, err = self._deck("drc", request, ctx)
        if deck is None or not deck.is_file():
            return DrcResult(ok=False, messages=[err or f"DRC deck not found: {deck}"])
        out = self._out_dir(request, ctx)
        layout = self._path(ctx, request.layout_path)
        stem = Path(layout).stem
        report, log = out / f"{stem}.lyrdb", out / f"{stem}_drc.log"
        report.unlink(missing_ok=True)
        variables = drc_variables(
            deck,
            layout,
            request.cell,
            report,
            log,
            ctx.settings.get("threads"),
            {**self._deck_vars("drc", request, ctx), **(ctx.settings.get("drc_vars") or {})},
        )
        ctx.progress(0.0, "drc")
        res = await self._run_deck(deck, variables, log, ctx)
        arts = [Artifact(kind=ArtifactKind.LOG, path=str(log))]
        variant = self._variant(request, ctx) or "default"
        if request.deck:
            variant = "custom"
        if not res.ok or not report.is_file():
            return DrcResult(
                ok=False,
                messages=[_failure_text(res, log)],
                artifacts=arts,
                deck=str(deck),
                deck_variant=variant,
            )
        counts = parse_lyrdb(report)
        total = sum(counts.values())
        arts.insert(
            0,
            Artifact(
                kind=ArtifactKind.DRC_REPORT,
                path=str(report),
                metadata={"violations": total, "categories": counts},
            ),
        )
        msgs = [
            f"DRC ({deck.name}, deck variant {variant}): {total} violation(s) in "
            f"{len(counts)} categor(ies)"
        ]
        msgs += [f"{c}: {n}" for c, n in sorted(counts.items())]
        ctx.progress(1.0, "done")
        # the run completed: violations are the verdict, not a failure of the job
        return DrcResult(
            violations=total,
            categories=counts,
            messages=msgs,
            artifacts=arts,
            deck=str(deck),
            deck_variant=variant,
        )

    def _deck_vars(
        self, kind: str, request: DrcRequest | LvsRequest, ctx: BackendContext
    ) -> dict[str, str]:
        """The descriptor's own deck variables (e.g. the sky130 DRC rule-group switches)."""
        try:
            desc = self._pdk(ctx, request.pdk)
        except (FileNotFoundError, ValueError):
            return {}
        if desc is None:
            return {}
        return dict(desc.drc_vars if kind == "drc" else desc.lvs_vars)

    def _wants_substrate_name(self, request: LvsRequest, ctx: BackendContext) -> bool:
        """The sky130 LVS deck names the substrate net itself (default `sky130_gnd`), so the
        netlist's ground net has to be passed as `lvs_sub`."""
        try:
            desc = self._pdk(ctx, request.pdk)
        except (FileNotFoundError, ValueError):
            return False
        return desc is not None and desc.name.lower().startswith("sky130")

    async def _layout_tops(self, layout: str, ctx: BackendContext) -> list[str]:
        """Top cells of a layout file (empty when it cannot be read)."""
        ok, data, _ = await self._run_script("layout.import_gds", {"gds_path": layout}, ctx)
        return [str(t) for t in data.get("top_cells", [])] if ok else []

    def _lvs_cards(
        self, netlist: Path, out: Path, stem: str, request: LvsRequest, ctx: BackendContext
    ) -> tuple[Path, str] | None:
        """A copy of the netlist with the PDK's devices written as the card letter KLayout's
        reader needs (`DeviceCardSpec.lvs_card`: M transistors, R resistors, C capacitors), when it
        has X-call ones."""
        try:
            desc = self._pdk(ctx, request.pdk)
        except (FileNotFoundError, ValueError):
            return None
        if desc is None or not any(c.lvs_card for c in desc.device_cards):
            return None
        text, count = to_lvs_cards(netlist.read_text(errors="replace"), desc.device_cards)
        if not count:
            return None
        copy = out / f"{stem}_lvs_cards{netlist.suffix or '.sp'}"
        copy.write_text(text)
        letters = "/".join(sorted({c.lvs_card.upper() for c in desc.device_cards if c.lvs_card}))
        return (
            copy,
            f"LVS: {count} {desc.name} device(s) written as {letters} cards for KLayout's reader",
        )

    def _lvs_multiplier(
        self, netlist: Path, out: Path, stem: str, top: str | None, request: LvsRequest,
        ctx: BackendContext,
    ) -> tuple[Path, str] | None:  # fmt: skip
        """A copy of the reference with the `m` of its subcircuit calls applied to the devices,
        when a call reachable from `top` has an effective `m` above 1 (KLayout's reader ignores
        `m` on an X call). None: no such call, the reference is used as it is.
        Raises `FlattenError` when `m` cannot be applied."""
        text = netlist.read_text(errors="replace")
        if top is None or top.lower() not in {n.lower() for n in _SUBCKT.findall(text)}:
            return None
        try:
            desc = self._pdk(ctx, request.pdk)
        except (FileNotFoundError, ValueError):
            desc = None
        cards = desc.device_cards if desc is not None else []
        models = [d.model for d in desc.devices] if desc is not None else []
        new, calls = apply_call_multipliers(text, top, cards, models)
        if not calls:
            return None
        copy = out / f"{stem}_m_applied{netlist.suffix or '.sp'}"
        copy.write_text(new)
        shown = ", ".join(f"{c.path} ({c.block}) m={c.m}" for c in calls)
        return (
            copy,
            f"LVS: m of {len(calls)} subcircuit call(s) applied to the devices of the reference "
            f"(KLayout's reader ignores it), hierarchy flattened: {shown}",
        )

    async def _lvs(self, request: LvsRequest, ctx: BackendContext) -> LvsResult:
        deck, err = self._deck("lvs", request, ctx)
        if deck is None or not deck.is_file():
            return LvsResult(ok=False, messages=[err or f"LVS deck not found: {deck}"])
        netlist = Path(self._path(ctx, request.netlist_path))
        if not netlist.is_file():
            return LvsResult(ok=False, messages=[f"netlist not found: {netlist}"])
        out = self._out_dir(request, ctx)
        layout = self._path(ctx, request.layout_path)
        stem = Path(layout).stem
        report, log, extracted = (
            out / f"{stem}.lvsdb",
            out / f"{stem}_lvs.log",
            out / f"{stem}_extracted.cir",
        )
        report.unlink(missing_ok=True)
        notes: list[str] = []
        cell = request.cell
        layout_top = str(request.options.get("layout_top") or "") or cell
        if not layout_top:
            tops = await self._layout_tops(layout, ctx)
            layout_top = tops[0] if len(tops) == 1 else None
        text = netlist.read_text(errors="replace")
        wanted = str(request.options.get("schematic_top") or "") or request.top
        target = resolve_schematic_top(text, layout_top, wanted)
        if layout_top and target and target.lower() != layout_top.lower():
            copy = out / f"{stem}_schematic{netlist.suffix or '.sp'}"
            copy.write_text(rename_subckt(text, target, layout_top))
            netlist = copy
            notes.append(f"LVS: layout top {layout_top} compared as schematic top {target}")
        cell = layout_top or cell
        try:
            m_note = self._lvs_multiplier(
                netlist,
                out,
                stem,
                resolve_schematic_top(netlist.read_text(errors="replace"), cell, wanted),
                request,
                ctx,
            )
        except FlattenError as exc:
            return LvsResult(
                ok=False,
                messages=[*notes, f"LVS: cannot apply the multiplier m of the reference: {exc}"],
            )
        if m_note is not None:
            netlist, m_msg = m_note
            notes.append(m_msg)
        card_note = self._lvs_cards(netlist, out, stem, request, ctx)
        if card_note is not None:
            netlist, card_msg = card_note
            notes.append(card_msg)
        extra: dict[str, Any] = {
            **self._deck_vars("lvs", request, ctx),
            **(ctx.settings.get("lvs_vars") or {}),
        }
        if request.options.get("strict"):
            extra.update(implicit_nets="", ignore_top_ports_mismatch="false")
            notes.append("LVS: strict (no implicit nets, top-level ports checked)")
        sub = request.options.get("lvs_sub")
        if sub:
            extra["lvs_sub"] = sub
        elif "lvs_sub" not in extra and self._wants_substrate_name(request, ctx):
            ground = ground_net(netlist.read_text(errors="replace"), cell)
            if ground:
                extra["lvs_sub"] = ground
        variables = lvs_variables(layout, cell, str(netlist), report, log, extracted, extra)
        ctx.progress(0.0, "lvs")
        res = await self._run_deck(deck, variables, log, ctx)
        arts = [Artifact(kind=ArtifactKind.LOG, path=str(log))]
        # the sky130 deck exits with code 1 after "ERROR : Netlists don't match": a mismatch the
        # log states with the report written is a mismatch, not a failed run (a failed run is
        # never reported as a match)
        stated = parse_lvs_log(log.read_text(errors="replace")) if log.is_file() else None
        if not report.is_file() or (not res.ok and stated is not False):
            return LvsResult(ok=False, messages=[*notes, _failure_text(res, log)], artifacts=arts)
        match = parse_lvs_log(log.read_text(errors="replace"))
        if match is None:
            match = parse_lvsdb(report)
        arts.insert(
            0, Artifact(kind=ArtifactKind.LVS_REPORT, path=str(report), metadata={"match": match})
        )
        if extracted.is_file():
            arts.append(Artifact(kind=ArtifactKind.SPICE, path=str(extracted)))
        if match is None:
            return LvsResult(
                match=None,
                messages=[*notes, "LVS: no verdict (not found in the log or the report)"],
                artifacts=arts,
            )
        ctx.progress(1.0, "done")
        # the run completed: a mismatch is the verdict, not a failure of the job
        return LvsResult(
            match=match,
            messages=[
                *notes,
                "LVS: netlists match" if match else "LVS: netlists do not match",
            ],
            artifacts=arts,
        )


_SUBCKT = re.compile(r"^\s*\.subckt\s+(\S+)", re.IGNORECASE | re.MULTILINE)


def resolve_schematic_top(spice: str, layout_top: str | None, wanted: str | None) -> str | None:
    """The subcircuit of `spice` to compare against the layout top cell.

    A subcircuit named like the layout top needs no mapping (returned as is). Otherwise the
    requested top, else the only `.subckt`, else the last one. None when the netlist has no
    subcircuit (a flat netlist) or the requested top is not in it.
    """
    names: list[str] = _SUBCKT.findall(spice)
    if not names:
        return None
    by_lower: dict[str, str] = {n.lower(): n for n in names}
    if layout_top and layout_top.lower() in by_lower:
        return by_lower[layout_top.lower()]
    if wanted:
        return by_lower.get(wanted.lower())
    return names[-1]


def rename_subckt(spice: str, old: str, new: str) -> str:
    """Copy of `spice` with the definition of subcircuit `old` renamed to `new`."""
    pat = re.compile(
        rf"^(\s*\.(?:subckt|ends)\s+){re.escape(old)}(?=\s|$)", re.IGNORECASE | re.MULTILINE
    )
    return pat.sub(lambda m: m.group(1) + new, spice)


_GROUND = re.compile(r"^(vss|gnd|agnd|dgnd|vssa|vssd|0)$", re.IGNORECASE)


def ground_net(spice: str, cell: str | None) -> str | None:
    """Name of the ground net of a netlist: the ground-like port of `cell` (else the top)."""
    try:
        nl = parse_spice(spice)
        circuit = nl.find_subckt(cell) if cell else None
        circuit = circuit or (nl.subckts[0] if nl.subckts else nl)
    except Exception:
        return None
    for port in circuit.ports:
        if _GROUND.match(port):
            return str(port)
    return None


def drc_variables(
    deck: Path,
    layout: str,
    cell: str | None,
    report: Path,
    log: Path,
    threads: Any = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, str]:
    """`-rd` variables for a DRC deck run."""
    v: dict[str, str] = {"input": layout, "report": str(report), "log": str(log)}
    if cell:
        v["topcell"] = cell
        v["top_cell"] = cell  # the sky130 decks read $top_cell
    if threads:
        v["threads"] = str(threads)
        v["thr"] = str(threads)  # ... and $thr
    v.update(DEFAULT_DRC_VARS)
    # IHP decks default to PDK-tree paths that may not exist; pin the rule value files if present.
    for cand in (deck.parent / "rule_decks", deck.parent):
        default_json = cand / "sg13g2_tech_default.json"
        if default_json.is_file():
            v["drc_json_default"] = str(default_json)
            v["drc_json"] = str(default_json)
            break
    v.update({k: str(x) for k, x in (extra or {}).items()})
    return v


def lvs_variables(
    layout: str,
    cell: str | None,
    schematic: str,
    report: Path,
    log: Path,
    extracted: Path,
    extra: dict[str, Any] | None = None,
) -> dict[str, str]:
    """`-rd` variables for an LVS deck run."""
    v: dict[str, str] = {
        "input": layout,
        "schematic": schematic,
        "report": str(report),
        "log": str(log),
        "target_netlist": str(extracted),
    }
    if cell:
        v["topcell"] = cell
        v["top_cell"] = cell  # the sky130 LVS deck reads $top_cell
    v.update(DEFAULT_LVS_VARS)
    v.update({k: str(x) for k, x in (extra or {}).items()})
    return v


def _failure_text(res: runner.ToolResult, log: Path) -> str:
    if res.error:
        return res.error
    why = (
        "timed out"
        if res.timed_out
        else "cancelled"
        if res.cancelled
        else f"exit code {res.returncode}"
    )
    t = tail(log)
    return f"klayout failed ({why})" + (f":\n{t}" if t else "")


def _failed(op: str, msg: str) -> OpResult:
    kinds: dict[str, type[OpResult]] = {
        "layout.import_gds": ImportGdsResult,
        "layout.create_cell": CreateCellResult,
        "layout.add_shapes": AddShapesResult,
    }
    return kinds.get(op, OpResult)(ok=False, messages=[f"{op} failed: {msg}"])


def _layout_result(op: str, params: dict[str, Any], data: dict[str, Any]) -> OpResult:
    if op == "layout.import_gds":
        arts = []
        if data.get("written"):
            arts.append(Artifact(kind=_kind(data["written"]), path=data["written"]))
        return ImportGdsResult(
            cells=data.get("cells", []),
            top_cell=data.get("top_cell"),
            dbu_um=data.get("dbu_um"),
            messages=[
                f"imported {len(data.get('cells', []))} cell(s); top: {data.get('top_cells')}"
            ],
            artifacts=arts,
        )
    if op in ("layout.export_gds", "layout.export_oasis"):
        path = data["written"]
        return OpResult(
            messages=[f"wrote {path}; top cells: {data.get('top_cells')}"],
            artifacts=[
                Artifact(
                    kind=_kind(path), path=path, metadata={"top_cells": data.get("top_cells", [])}
                )
            ],
        )
    if op == "layout.screenshot":
        path = data["written"]
        return OpResult(
            messages=[f"wrote {path}"], artifacts=[Artifact(kind=ArtifactKind.PNG, path=path)]
        )
    path = data["written"]
    art = [Artifact(kind=_kind(path), path=path)]
    if op == "layout.create_cell":
        return CreateCellResult(
            cell=data.get("cell"), messages=[f"created cell {data.get('cell')}"], artifacts=art
        )
    if op == "layout.add_shapes":
        return AddShapesResult(
            added=data.get("added", 0),
            messages=[f"added {data.get('added', 0)} shape(s)"],
            artifacts=art,
        )
    return OpResult(messages=["placed instance"], artifacts=art)


def _kind(path: str) -> ArtifactKind:
    return ArtifactKind.OASIS if path.lower().endswith((".oas", ".oasis")) else ArtifactKind.GDS
