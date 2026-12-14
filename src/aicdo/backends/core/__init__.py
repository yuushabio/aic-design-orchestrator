"""Built-in backend: netlist import/convert/check with no external tool."""

from __future__ import annotations

from pathlib import Path

from aicdo.backends.base import (
    Backend,
    BackendContext,
    CapabilityInfo,
    ProbeResult,
    UnsupportedOperation,
)
from aicdo.backends.core.convert import cdl_to_spice, spice_to_cdl
from aicdo.backends.core.standard import write_standard
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.netlist import Diagnostic, parse_spice
from aicdo.ir.netlist_convert import ConvertError, all_dialects
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import (
    NetlistCheckRequest,
    NetlistCheckResult,
    NetlistConvertRequest,
    NetlistImportRequest,
    NetlistImportResult,
    NetlistToStandardRequest,
    NetlistToStandardResult,
)

_OPS = ("netlist.import", "netlist.convert", "netlist.to_standard", "netlist.check")


class CoreBackend(Backend):
    name = "core"
    title = "aicdo core"

    def capabilities(self) -> dict[str, CapabilityInfo]:
        return {
            "netlist.import": CapabilityInfo(features={"formats": ["spice", "cdl"]}),
            "netlist.convert": CapabilityInfo(features={"to": ["cdl", "spice"]}),
            "netlist.to_standard": CapabilityInfo(
                features={"to": ["spice"], "dialects": [d.name for d in all_dialects()]},
                note="flattens wrapper subcircuits down to the PDK's primitive devices "
                "(ir/netlist_convert.py); dialects are registered by backends",
            ),
            "netlist.check": CapabilityInfo(features={"diagnostics": True}),
        }

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        return ProbeResult(available=True, version="builtin")

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if isinstance(request, NetlistImportRequest):
            text = Path(request.path).read_text()
            if request.format == "cdl":
                text = cdl_to_spice(text)
            return NetlistImportResult(netlist=parse_spice(text))
        if isinstance(request, NetlistCheckRequest):
            text = (
                request.text
                if request.text is not None
                else Path(request.path or "").read_text()
            )
            diags: list[Diagnostic] = []
            nl = parse_spice(text, diags)
            errors = sum(d.severity == "error" for d in diags)
            devs = len(nl.devices) + sum(len(s.devices) for s in nl.subckts)
            return NetlistCheckResult(
                ok=errors == 0,
                diagnostics=diags,
                errors=errors,
                warnings=len(diags) - errors,
                devices=devs,
                messages=[f"line {d.line}: {d.severity}: {d.message}" for d in diags]
                or ["netlist is clean"],
            )
        if isinstance(request, NetlistConvertRequest):
            src = Path(request.path)
            text = src.read_text()
            if request.to == "cdl":
                out, kind, suffix = spice_to_cdl(text), ArtifactKind.CDL, ".cdl"
            else:
                out, kind, suffix = cdl_to_spice(text), ArtifactKind.SPICE, ".sp"
            dest = Path(request.out_path) if request.out_path else ctx.run_dir / (src.stem + suffix)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(out)
            return OpResult(
                messages=[f"wrote {dest}"], artifacts=[Artifact(kind=kind, path=str(dest))]
            )
        if isinstance(request, NetlistToStandardRequest):
            src = Path(request.path)
            stem = request.name or src.stem
            dest = Path(request.out_path) if request.out_path else ctx.run_dir / f"{stem}.sp"
            try:
                files = write_standard(
                    src,
                    dest,
                    pdk=request.pdk,
                    dialect=request.dialect,
                    top=request.top,
                    keep=request.keep,
                )
            except ConvertError as exc:
                return NetlistToStandardResult(ok=False, messages=[f"error: {exc}"])
            res = files.result
            msgs = [
                f"standard SPICE for {res.top} ({res.pdk}"
                + (f", {res.dialect} dialect" if res.dialect else "")
                + f"): {res.primitives} primitive devices, {res.inlined} subcircuit instances "
                f"inlined; wrote {dest}",
                f"the original netlist is kept as {files.original.path}",
                *res.warnings,
            ]
            return NetlistToStandardResult(
                messages=msgs,
                artifacts=[files.converted, files.original],
                top=res.top,
                pdk=res.pdk,
                dialect=res.dialect,
                warnings=res.warnings,
                original_path=files.original.path,
            )
        raise UnsupportedOperation(self.name, op)
