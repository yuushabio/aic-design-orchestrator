"""xschem backend: schematic netlisting, creation from the IR, and image export."""

from __future__ import annotations

import os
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
from aicdo.backends.xschem.cli import export_argv, netlist_argv
from aicdo.backends.xschem.connectivity import compare
from aicdo.backends.xschem.sch import UnmappedDevice, pick_top, render_project
from aicdo.core.binaries import Located, expand_path, locate_binary, probe_tool
from aicdo.core.runner import ToolResult, run_tool
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.netlist import Netlist, header_ports
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import (
    NetlistExportRequest,
    NetlistImportRequest,
    NetlistImportResult,
    SchematicCreateRequest,
    SchematicExportRequest,
)
from aicdo.pdks import load_pdk

__all__ = ["XschemBackend", "compare", "summarize_netlist"]

_OPS = ("netlist.export", "netlist.import", "schematic.create", "schematic.export")
_TIMEOUT = 300.0
_TOOLS = Path.home() / "Workspace" / "tools"
_ENV_BIN = "AICDO_XSCHEM_BIN"


def summarize_netlist(nl: Netlist, name: str = "", text: str | None = None) -> dict[str, Any]:
    """Top, ports and devices of `nl`. A top-level netlist (xschem without ``.subckt``) names its
    top and ports in header comments (``**.subckt NAME ...``, ``*.ipin``): `text` supplies them."""
    top = pick_top(nl, name)
    top_name, ports = top.name, list(top.ports)
    if text is not None and not top_name:
        header_name, header_pins = header_ports(text)
        top_name = header_name or ""
        ports = ports or header_pins
    return {
        "top": top_name or name,
        "ports": ports,
        "device_count": len(top.devices),
        "subckts": [s.name for s in nl.subckts],
        "devices": [d.name for d in top.devices],
    }


class XschemBackend(Backend):
    name = "xschem"
    title = "xschem"

    def capabilities(self) -> dict[str, CapabilityInfo]:
        return {
            "netlist.export": CapabilityInfo(
                features={"formats": ["spice"], "lvs_mode": True, "accepts": [".sch"]},
                note="cdl not supported",
            ),
            "netlist.import": CapabilityInfo(features={"produces": "schematic"}),
            "schematic.create": CapabilityInfo(features={"placement": "grid", "wiring": "labels"}),
            "schematic.export": CapabilityInfo(features={"formats": ["spice", "svg", "png"]}),
        }

    # ------------------------------------------------------------ helpers

    @staticmethod
    def _binary(ctx: BackendContext) -> str:
        """Setting, then $AICDO_XSCHEM_BIN, PATH, then the local conda-prefix install."""
        loc = XschemBackend._located(ctx)
        return loc.path or expand_path(ctx.settings.get("binary") or "xschem")

    @staticmethod
    def _located(ctx: BackendContext) -> Located:
        from_env = not ctx.settings.get("binary") and bool(os.environ.get(_ENV_BIN))
        return locate_binary(
            ctx.settings.get("binary") or os.environ.get(_ENV_BIN),
            "xschem",
            [str(_TOOLS / "xschem" / "env" / "bin" / "xschem")],
            label=f"${_ENV_BIN}" if from_env else "[backends.xschem] binary",
        )

    @staticmethod
    def _rcfile(ctx: BackendContext) -> Path | None:
        if not ctx.pdk:
            return None
        desc = load_pdk(ctx.pdk, ctx.pdk_root, ctx.pdk_roots)
        if not desc.xschem_rc:
            return None
        return desc.resolve(desc.xschem_rc)

    @staticmethod
    def _env(ctx: BackendContext) -> dict[str, str]:
        env = {"PWD": str(ctx.run_dir)}
        # xschem writes ~/.xschem (rc, geometry, recent files) at start-up; keep that inside the
        # job's run dir unless the user opts out with `sandbox_home = false`.
        if ctx.settings.get("sandbox_home", True):
            home = Path(ctx.run_dir) / ".xschem-home"
            home.mkdir(parents=True, exist_ok=True)
            env["HOME"] = str(home)
        if ctx.pdk_root:
            root = Path(ctx.pdk_root)
            env["PDK_ROOT"] = str(root.parent)
            env["PDK"] = root.name
        return env

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        loc = self._located(ctx)
        version, reason = await probe_tool(
            loc, ["--version"], r"[Vv]?(\d+\.\d+(?:\.\d+)*)"
        )
        details: dict[str, Any] = {"binary": loc.path}
        if loc.path is None:
            details["error"] = "not found"
        return ProbeResult(
            available=version is not None, version=version, details=details, reason=reason
        )

    async def _run(self, argv: list[str], ctx: BackendContext, log: Path) -> ToolResult:
        ctx.log("xschem: " + " ".join(argv))
        env = self._env(ctx)
        # xschem aborts if $HOME itself is missing
        Path(env.get("HOME") or os.environ.get("HOME", "~")).expanduser().mkdir(
            parents=True, exist_ok=True
        )
        return await run_tool(
            argv,
            cwd=ctx.run_dir,
            env=env,
            timeout=_TIMEOUT,
            log_path=log,
            cancel_event=ctx.cancel_event,
        )

    @staticmethod
    def _failure(what: str, res: ToolResult) -> OpResult:
        msg = res.error or (
            "timed out"
            if res.timed_out
            else "cancelled"
            if res.cancelled
            else f"exit code {res.returncode}"
        )
        arts = [Artifact(kind=ArtifactKind.LOG, path=res.log_path)] if res.log_path else []
        return OpResult(ok=False, messages=[f"xschem {what} failed: {msg}"], artifacts=arts)

    # ------------------------------------------------------------ ops

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op not in _OPS:
            raise UnsupportedOperation(self.name, op)
        ctx.run_dir.mkdir(parents=True, exist_ok=True)
        if op == "netlist.export":
            assert isinstance(request, NetlistExportRequest)
            return await self._netlist_export(request, ctx)
        if op == "schematic.create":
            assert isinstance(request, SchematicCreateRequest)
            return self._schematic_create(request, ctx)
        if op == "netlist.import":
            assert isinstance(request, NetlistImportRequest)
            return self._netlist_import(request, ctx)
        assert isinstance(request, SchematicExportRequest)
        return await self._schematic_export(request, ctx)

    async def netlist(
        self,
        sch: Path,
        ctx: BackendContext,
        *,
        lvs: bool = False,
        top_is_subckt: bool = False,
        out_path: str | None = None,
    ) -> tuple[Path | None, ToolResult]:
        """Netlist `sch` with xschem; returns the produced SPICE path (None on failure)."""
        ndir = ctx.run_dir / f"xschem_{sch.stem}"
        ndir.mkdir(parents=True, exist_ok=True)
        argv = netlist_argv(
            self._binary(ctx), sch, ndir, self._rcfile(ctx), lvs=lvs, top_is_subckt=top_is_subckt
        )
        res = await self._run(argv, ctx, ctx.run_dir / f"xschem_{sch.stem}.log")
        if not res.ok:
            return None, res
        found = ndir / f"{sch.stem}.spice"
        if not found.is_file():
            cands = sorted([*ndir.glob("*.spice"), *ndir.glob("*.cir")])
            if not cands:
                res = res.model_copy(update={"error": f"no netlist produced in {ndir}"})
                return None, res
            found = cands[0]
        if out_path:
            dest = Path(out_path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(found, dest)
            found = dest
        return found, res

    async def _netlist_export(self, req: NetlistExportRequest, ctx: BackendContext) -> OpResult:
        if req.format != "spice":
            raise UnsupportedOperation(self.name, "netlist.export", f"format {req.format!r}")
        src = Path(req.source_path)
        if src.suffix != ".sch":
            raise UnsupportedOperation(
                self.name, "netlist.export", "only .sch sources are supported"
            )
        ctx.progress(0.1, "netlisting")
        path, res = await self.netlist(src, ctx, lvs=req.lvs_mode, out_path=req.out_path)
        if path is None:
            return self._failure("netlist", res)
        text = path.read_text()
        nl = Netlist.from_spice(text)
        summary = summarize_netlist(nl, src.stem, text)
        summary.update(lvs_mode=req.lvs_mode, duration=res.duration)
        ctx.progress(1.0, "done")
        msgs = [
            f"netlisted {src.name}: top {summary['top']}, {summary['device_count']} devices, "
            f"ports {summary['ports']}"
        ]
        return OpResult(
            messages=msgs,
            artifacts=[Artifact(kind=ArtifactKind.SPICE, path=str(path), metadata=summary)],
        )

    def _create(
        self, nl: Netlist, name: str, out_path: str | None, ctx: BackendContext
    ) -> OpResult:
        try:
            top, files = render_project(nl, name, ctx.pdk)
        except UnmappedDevice as exc:
            return OpResult(ok=False, messages=[str(exc)])
        if out_path:
            sch_path = Path(out_path)
            files[sch_path.name] = files.pop(f"{name}.sch")
        else:
            sch_path = ctx.run_dir / f"{name}.sch"
        sch_path.parent.mkdir(parents=True, exist_ok=True)
        arts: list[Artifact] = []
        for fname, text in files.items():
            p = sch_path.parent / fname
            p.write_text(text)
            if p == sch_path:
                meta = summarize_netlist(nl, name)
                arts.insert(0, Artifact(kind=ArtifactKind.XSCHEM_SCH, path=str(p), metadata=meta))
            elif p.suffix == ".sch":
                arts.append(Artifact(kind=ArtifactKind.XSCHEM_SCH, path=str(p)))
            else:
                arts.append(Artifact(kind=ArtifactKind.OTHER, path=str(p), metadata={"sym": True}))
        return OpResult(
            messages=[f"wrote schematic {sch_path} ({len(top.devices)} devices)"], artifacts=arts
        )

    def _schematic_create(self, req: SchematicCreateRequest, ctx: BackendContext) -> OpResult:
        if req.netlist is not None:
            nl = req.netlist
        elif req.netlist_path:
            nl = Netlist.from_spice(Path(req.netlist_path).read_text())
        else:
            raise ValueError("schematic.create needs netlist or netlist_path")
        return self._create(nl, req.name, req.out_path, ctx)

    def _netlist_import(
        self, req: NetlistImportRequest, ctx: BackendContext
    ) -> NetlistImportResult:
        path = Path(req.path)
        nl = Netlist.from_spice(path.read_text())
        res = self._create(nl, path.stem, None, ctx)
        return NetlistImportResult(
            ok=res.ok, messages=res.messages, artifacts=res.artifacts, netlist=nl
        )

    async def _schematic_export(self, req: SchematicExportRequest, ctx: BackendContext) -> OpResult:
        src = Path(req.schematic_path)
        if req.format == "spice":
            path, res = await self.netlist(src, ctx, out_path=req.out_path)
            if path is None:
                return self._failure("netlist", res)
            return OpResult(artifacts=[Artifact(kind=ArtifactKind.SPICE, path=str(path))])
        if req.format not in {"svg", "png"}:
            raise UnsupportedOperation(self.name, "schematic.export", f"format {req.format!r}")
        if req.format == "png" and not os.environ.get("DISPLAY"):
            return OpResult(
                ok=False,
                messages=["xschem png export needs an X display ($DISPLAY); use svg when headless"],
            )
        out = Path(req.out_path) if req.out_path else ctx.run_dir / f"{src.stem}.{req.format}"
        out.parent.mkdir(parents=True, exist_ok=True)
        ndir = ctx.run_dir / f"xschem_{src.stem}"
        ndir.mkdir(parents=True, exist_ok=True)
        argv = export_argv(self._binary(ctx), src, req.format, out, ndir, self._rcfile(ctx))
        res = await self._run(argv, ctx, ctx.run_dir / f"xschem_{src.stem}_{req.format}.log")
        if not res.ok or not out.is_file():
            return self._failure(f"{req.format} export", res)
        kind = ArtifactKind.PNG if req.format == "png" else ArtifactKind.OTHER
        return OpResult(
            artifacts=[Artifact(kind=kind, path=str(out), metadata={"format": req.format})]
        )
