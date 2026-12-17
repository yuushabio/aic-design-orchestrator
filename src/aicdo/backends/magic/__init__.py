"""Magic (+Netgen) backend: GDS import/export, DRC, extraction, LVS (headless Tcl)."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from aicdo.backends.base import (
    Backend,
    BackendContext,
    CapabilityInfo,
    ProbeResult,
    UnsupportedOperation,
)
from aicdo.backends.magic import parsers, scripts
from aicdo.core.binaries import Located, locate_binary, probe_tool
from aicdo.core.runner import ToolResult, run_tool
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.netlist_convert import to_pdk_form
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import (
    DrcRequest,
    DrcResult,
    ExportLayoutRequest,
    ImportGdsRequest,
    ImportGdsResult,
    LvsRequest,
    LvsResult,
    NetlistExportRequest,
)
from aicdo.pdks.model import PdkDescriptor, load_pdk
from aicdo.pdks.names import IHP, SKY130

_SUPPORTED = [
    "layout.import_gds",
    "layout.export_gds",
    "netlist.export",
    "verify.drc",
    "verify.lvs",
]
_DEFAULT_TIMEOUT = 1800.0
_TOOLS = Path.home() / "Workspace" / "tools"


def find_binary(
    setting: str | None, name: str, fallback_globs: list[str], **kw: Any
) -> str | None:
    """Resolve a tool: explicit setting, then PATH, then known local install locations."""
    return locate_binary(setting, name, fallback_globs, **kw).path


class MagicError(Exception):
    pass


class MagicBackend(Backend):
    name = "magic"
    title = "Magic / Netgen"
    pdks = {IHP: None, SKY130: None}

    def capabilities(self) -> dict[str, CapabilityInfo]:
        caps = {op: CapabilityInfo(features={"headless": True}) for op in _SUPPORTED}
        caps["netlist.export"] = CapabilityInfo(
            features={"headless": True, "accepts": [".mag", ".gds", ".gdsii", ".gds2"]}
        )
        return caps

    # ------------------------------------------------------------ helpers

    @staticmethod
    def magic_located(ctx: BackendContext) -> Located:
        return locate_binary(
            ctx.settings.get("binary"),
            "magic",
            [str(_TOOLS / "magic" / "*" / "bin" / "magic")],
            label="[backends.magic] binary",
        )

    @staticmethod
    def netgen_located(ctx: BackendContext) -> Located:
        return locate_binary(
            ctx.settings.get("netgen_binary"),
            "netgen",
            [str(_TOOLS / "netgen" / "bin" / "netgen")],
            label="[backends.magic] netgen_binary",
        )

    @classmethod
    def magic_binary(cls, ctx: BackendContext) -> str | None:
        return cls.magic_located(ctx).path

    @classmethod
    def netgen_binary(cls, ctx: BackendContext) -> str | None:
        return cls.netgen_located(ctx).path

    @staticmethod
    def _pdk(ctx: BackendContext, request_pdk: str | None) -> PdkDescriptor:
        name = request_pdk or ctx.pdk
        if not name:
            raise MagicError("no PDK selected (set a project PDK or pass pdk)")
        return load_pdk(name, ctx.pdk_root, ctx.pdk_roots)

    @staticmethod
    def _rc(pdk: PdkDescriptor, deck: str | None = None) -> Path:
        rel = deck or pdk.magic_rc
        path = pdk.resolve(rel) if rel else None
        if path is None or not path.is_file():
            raise MagicError(f"magic rc file for PDK {pdk.name} not found: {path}")
        return path

    @staticmethod
    def magic_argv(binary: str, rc: Path, script: Path) -> list[str]:
        return [binary, "-dnull", "-noconsole", "-rcfile", str(rc), str(script)]

    @staticmethod
    def netgen_argv(
        binary: str,
        layout_spice: Path,
        layout_top: str,
        schematic: Path,
        top: str,
        setup: Path,
        out: Path,
    ) -> list[str]:
        return [
            binary, "-batch", "lvs",
            f"{layout_spice} {layout_top}", f"{schematic} {top}", str(setup), str(out),
        ]  # fmt: skip

    async def _run_magic(
        self,
        ctx: BackendContext,
        pdk: PdkDescriptor,
        tag: str,
        script: str,
        deck: str | None = None,
    ) -> tuple[str, Path]:
        """Write and run a Tcl script; returns (log text, log path). Raises MagicError."""
        binary = self.magic_binary(ctx)
        if not binary:
            raise MagicError("magic binary not found (set settings.binary or put magic on PATH)")
        rc = self._rc(pdk, deck)
        run_dir = Path(ctx.run_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        script_path = run_dir / f"{tag}.tcl"
        script_path.write_text(script)
        log_path = run_dir / f"{tag}.log"
        res = await run_tool(
            self.magic_argv(binary, rc, script_path),
            cwd=run_dir,
            env=pdk.tool_env() or None,
            timeout=float(ctx.settings.get("timeout", _DEFAULT_TIMEOUT)),
            log_path=log_path,
            cancel_event=ctx.cancel_event,
        )
        log = log_path.read_text(errors="replace") if log_path.exists() else ""
        self._check(res, log, "magic")
        return log, log_path

    @staticmethod
    def _check(res: ToolResult, log: str, tool: str) -> None:
        if res.cancelled:
            raise MagicError(f"{tool} cancelled")
        if res.timed_out:
            raise MagicError(f"{tool} timed out")
        if res.error:
            raise MagicError(res.error)
        if res.returncode != 0:
            raise MagicError(f"{tool} exited with {res.returncode}: {_tail(log)}")
        if tool == "magic":
            err = parsers.script_error(log)
            if err:
                raise MagicError(f"magic script error: {err}")
            if not parsers.script_finished(log):
                raise MagicError(f"magic script did not finish: {_tail(log)}")

    @staticmethod
    def _log_artifact(path: Path) -> Artifact:
        return Artifact(kind=ArtifactKind.LOG, path=str(path))

    # ------------------------------------------------------------ interface

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        mloc, nloc = self.magic_located(ctx), self.netgen_located(ctx)
        details: dict[str, Any] = {"binary": mloc.path, "netgen_binary": nloc.path}
        version, reason = await probe_tool(
            mloc, ["--version"], r"(\d+(?:\.\d+)+)", label="[backends.magic] binary"
        )
        if nloc.path:
            details["netgen_version"], nreason = await probe_tool(
                nloc, ["-batch", "quit"], r"Netgen (\d+(?:\.\d+)+)"
            )
            if nreason:
                details["netgen_reason"] = nreason
        else:
            details["netgen_reason"] = nloc.reason
        details["netgen"] = nloc.path is not None
        return ProbeResult(
            available=version is not None, version=version, details=details, reason=reason
        )

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op == "layout.screenshot":
            raise UnsupportedOperation(self.name, op, "Magic cannot render headless")
        if op not in _SUPPORTED:
            raise UnsupportedOperation(self.name, op)
        try:
            ctx.progress(0.0, f"magic {op}")
            if op == "layout.import_gds" and isinstance(request, ImportGdsRequest):
                result = await self._import_gds(request, ctx)
            elif op == "layout.export_gds" and isinstance(request, ExportLayoutRequest):
                result = await self._export_gds(request, ctx)
            elif op == "netlist.export" and isinstance(request, NetlistExportRequest):
                result = await self._netlist_export(request, ctx)
            elif op == "verify.drc" and isinstance(request, DrcRequest):
                result = await self._drc(request, ctx)
            elif op == "verify.lvs" and isinstance(request, LvsRequest):
                result = await self._lvs(request, ctx)
            else:
                raise UnsupportedOperation(self.name, op, "unexpected request type")
        except (MagicError, FileNotFoundError, ValueError) as exc:
            return OpResult(ok=False, messages=[f"magic {op} failed: {exc}"])
        ctx.progress(1.0, "done")
        return result

    # ------------------------------------------------------------ ops

    @staticmethod
    def _need_file(path: str, what: str) -> Path:
        p = Path(path)
        if not p.is_file():
            raise MagicError(f"{what} not found: {path}")
        return p.resolve()

    async def _import_gds(self, req: ImportGdsRequest, ctx: BackendContext) -> OpResult:
        gds = self._need_file(req.gds_path, "GDS")
        pdk = self._pdk(ctx, None)
        log, log_path = await self._run_magic(
            ctx, pdk, "import_gds", scripts.import_gds_script(gds, req.top_cell)
        )
        cells = parsers.parse_names(log, scripts.CELLS)
        top = parsers.parse_top(log)
        artifacts = [self._log_artifact(log_path)]
        if top:
            mag = Path(ctx.run_dir) / f"{top}.mag"
            if req.layout_path:
                dest = Path(req.layout_path)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(mag, dest)
                mag = dest
            artifacts.insert(0, Artifact(kind=ArtifactKind.OTHER, path=str(mag),
                                         metadata={"format": "mag", "cell": top}))  # fmt: skip
        return ImportGdsResult(
            messages=[f"imported {len(cells)} cells from {gds.name}"],
            artifacts=artifacts, cells=cells, top_cell=top,
        )  # fmt: skip

    async def _export_gds(self, req: ExportLayoutRequest, ctx: BackendContext) -> OpResult:
        src = self._need_file(req.layout_path, "layout")
        pdk = self._pdk(ctx, None)
        cell = req.cell or (None if scripts.is_gds(src) else src.stem)
        out = (
            Path(req.out_path).resolve()
            if req.out_path
            else Path(ctx.run_dir) / f"{cell or src.stem}.gds"
        )
        out.parent.mkdir(parents=True, exist_ok=True)
        log, log_path = await self._run_magic(
            ctx, pdk, "export_gds", scripts.export_gds_script(src, cell, out)
        )
        if not out.is_file():
            raise MagicError(f"magic did not write {out}")
        top = parsers.parse_top(log)
        return OpResult(
            messages=[f"wrote {out.name}"],
            artifacts=[Artifact(kind=ArtifactKind.GDS, path=str(out), metadata={"cell": top}),
                       self._log_artifact(log_path)],
        )  # fmt: skip

    async def _extract(
        self, ctx: BackendContext, pdk: PdkDescriptor, layout: Path, cell: str | None,
        out_spice: Path, lvs_mode: bool, tag: str,
    ) -> tuple[str | None, Path]:  # fmt: skip
        out_spice.parent.mkdir(parents=True, exist_ok=True)
        log, log_path = await self._run_magic(
            ctx,
            pdk,
            tag,
            scripts.extract_script(
                layout, cell, out_spice, lvs_mode, make_ports=pdk.magic_ports and lvs_mode
            ),
        )
        if not out_spice.is_file():
            raise MagicError(f"magic did not write {out_spice}")
        return parsers.parse_top(log), log_path

    async def _netlist_export(self, req: NetlistExportRequest, ctx: BackendContext) -> OpResult:
        src = self._need_file(req.source_path, "layout")
        if src.suffix.lower() not in {".gds", ".gdsii", ".gds2", ".mag"}:
            raise UnsupportedOperation(self.name, "netlist.export", "source must be .mag or GDS")
        if req.format != "spice":
            raise UnsupportedOperation(self.name, "netlist.export", "only spice output")
        pdk = self._pdk(ctx, None)
        cell = req.top or (None if scripts.is_gds(src) else src.stem)
        out = (
            Path(req.out_path).resolve()
            if req.out_path
            else Path(ctx.run_dir) / f"{cell or src.stem}.spice"
        )
        top, log_path = await self._extract(
            ctx, pdk, src, cell, out, req.lvs_mode, "netlist_export"
        )
        return OpResult(
            messages=[f"extracted {top} to {out.name}"],
            artifacts=[Artifact(kind=ArtifactKind.SPICE, path=str(out), metadata={"cell": top}),
                       self._log_artifact(log_path)],
        )  # fmt: skip

    async def _drc(self, req: DrcRequest, ctx: BackendContext) -> OpResult:
        src = self._need_file(req.layout_path, "layout")
        pdk = self._pdk(ctx, req.pdk)
        out_dir = Path(req.out_dir) if req.out_dir else Path(ctx.run_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        cell = req.cell or (None if scripts.is_gds(src) else src.stem)
        log, log_path = await self._run_magic(
            ctx, pdk, "drc", scripts.drc_script(src, cell), deck=req.deck
        )
        top = parsers.parse_top(log) or cell or src.stem
        summary = parsers.parse_drc(log)
        report = out_dir / f"{top}.drc.rpt"
        report.write_text(parsers.format_drc_report(top, summary))
        msgs = [f"{summary.total} DRC violations in {len(summary.categories)} rules ({top})"]
        msgs += [f"{c.count} x {c.rule}" for c in summary.categories]
        return DrcResult(
            ok=True, violations=summary.total, messages=msgs,
            artifacts=[Artifact(kind=ArtifactKind.DRC_REPORT, path=str(report),
                                metadata={"cell": top, "categories": summary.as_dict(),
                                          "violations": summary.total}),
                       self._log_artifact(log_path)],
        )  # fmt: skip

    async def _lvs(self, req: LvsRequest, ctx: BackendContext) -> OpResult:
        layout = self._need_file(req.layout_path, "layout")
        schematic = self._need_file(req.netlist_path, "netlist")
        pdk = self._pdk(ctx, req.pdk)
        netgen = self.netgen_binary(ctx)
        if not netgen:
            raise MagicError("netgen binary not found (set settings.netgen_binary)")
        setup_rel = req.deck or pdk.lvs.get("netgen")
        setup = pdk.resolve(setup_rel) if setup_rel else None
        if setup is None or not setup.is_file():
            raise MagicError(f"netgen setup for PDK {pdk.name} not found: {setup}")
        out_dir = Path(req.out_dir) if req.out_dir else Path(ctx.run_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        cell = req.cell or (None if scripts.is_gds(layout) else layout.stem)
        notes: list[str] = []
        form, count = to_pdk_form(schematic.read_text(errors="replace"), pdk.device_cards)
        if count:
            copy = out_dir / f"{schematic.stem}_pdk_form{schematic.suffix or '.sp'}"
            copy.write_text(form)
            schematic = copy
            notes.append(
                f"LVS: {count} {pdk.name} device(s) of the reference written in the PDK's own "
                "form (X calls, plain-micrometre lengths, multiplier as m) for Netgen"
            )
        ctx.progress(0.1, "extracting")
        spice = out_dir / "layout.spice"
        top, ext_log = await self._extract(ctx, pdk, layout, cell, spice, True, "lvs_extract")
        top = top or cell or layout.stem
        ctx.progress(0.6, "netgen")
        comp = out_dir / "comp.out"
        log_path = Path(ctx.run_dir) / "netgen.log"
        res = await run_tool(
            self.netgen_argv(netgen, spice, top, schematic, req.cell or top, setup, comp),
            cwd=ctx.run_dir,
            env=pdk.tool_env() or None,
            timeout=float(ctx.settings.get("timeout", _DEFAULT_TIMEOUT)),
            log_path=log_path,
            cancel_event=ctx.cancel_event,
        )
        self._check(res, "", "netgen")
        if not comp.is_file():
            raise MagicError(
                f"netgen did not write {comp}: {_tail(log_path.read_text(errors='replace'))}"
            )
        outcome = parsers.parse_comp_out(comp.read_text(errors="replace"))
        meta = {"cell": top, "match": outcome.match, "final": outcome.final,
                "property_errors": outcome.property_errors,
                "property_differences": outcome.differences}  # fmt: skip
        msg = f"LVS {'match' if outcome.match else 'MISMATCH'}: {outcome.final}"
        if outcome.property_errors:
            msg += f" (property errors: {outcome.summary()})"
        return LvsResult(
            ok=True, match=outcome.match,
            messages=[*notes, msg],
            artifacts=[Artifact(kind=ArtifactKind.SPICE, path=str(spice), metadata={"cell": top}),
                       Artifact(kind=ArtifactKind.LVS_REPORT, path=str(comp), metadata=meta),
                       self._log_artifact(log_path), self._log_artifact(ext_log)],
        )  # fmt: skip


def _tail(text: str, n: int = 5) -> str:
    return " | ".join(text.strip().splitlines()[-n:])
