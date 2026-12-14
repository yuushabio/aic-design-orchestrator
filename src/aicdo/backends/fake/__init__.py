"""Fake backend: writes dummy artifacts. Used by tests and as a reference implementation."""

from __future__ import annotations

import asyncio
from pathlib import Path

from aicdo.backends.base import (
    Backend,
    BackendContext,
    CapabilityInfo,
    ProbeResult,
    UnsupportedOperation,
)
from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import Netlist
from aicdo.ops.base import OpRequest, OpResult
from aicdo.ops.catalogue import (
    CreateFromNetlistRequest,
    DrcResult,
    ExportLayoutRequest,
    GenerateRequest,
    LayoutRefResult,
    ListTemplatesResult,
    LvsRequest,
    LvsResult,
    NetlistImportRequest,
    NetlistImportResult,
    PlaceRequest,
    RouteRequest,
    SimRequest,
    SimResult,
    TemplateInfo,
    Trace,
)

_OPS = {
    "layout.export_gds": ArtifactKind.GDS,
    "layout.export_oasis": ArtifactKind.OASIS,
    "generator.generate": ArtifactKind.GDS,
}
_SUPPORTED = [
    *_OPS,
    "generator.list_templates",
    "netlist.import",
    "verify.drc",
    "verify.lvs",
    "layout.create_from_netlist",
    "layout.place",
    "layout.route",
    "sim.run",
]


class FakeBackend(Backend):
    name = "fake"
    title = "Fake (tests)"

    def capabilities(self) -> dict[str, CapabilityInfo]:
        caps = {op: CapabilityInfo(features={"dummy": True}) for op in _SUPPORTED}
        caps["verify.lvs"].features["extracts_netlist"] = True
        return caps

    async def probe(self, ctx: BackendContext) -> ProbeResult:
        return ProbeResult(available=True, version="0.1", details={"fake": True})

    async def _write(self, ctx: BackendContext, name: str, kind: ArtifactKind) -> Artifact:
        ctx.run_dir.mkdir(parents=True, exist_ok=True)
        path = Path(ctx.run_dir) / name
        path.write_text(f"fake {kind.value}\n")
        return Artifact(kind=kind, path=str(path), metadata={"fake": True})

    async def handle(self, op: str, request: OpRequest, ctx: BackendContext) -> OpResult:
        if op not in _SUPPORTED:
            raise UnsupportedOperation(self.name, op)
        ctx.log(f"fake: handling {op}")
        ctx.progress(0.0, "start")
        if isinstance(request, GenerateRequest):
            delay = request.options.get("delay", 0)
            if isinstance(delay, int | float) and delay > 0:
                await asyncio.sleep(float(delay))
        if op in _OPS:
            stem = request.out_path if isinstance(request, ExportLayoutRequest) else None
            name = Path(stem).name if stem else f"out.{_OPS[op].value}"
            art = await self._write(ctx, name, _OPS[op])
            ctx.progress(1.0, "done")
            return OpResult(messages=[f"fake {op}"], artifacts=[art])
        if op == "generator.list_templates":
            return ListTemplatesResult(
                templates=[TemplateInfo(name="fake_ota", description="dummy", pdks=["any"])]
            )
        if op == "netlist.import":
            assert isinstance(request, NetlistImportRequest)
            text = Path(request.path).read_text()
            return NetlistImportResult(netlist=Netlist.from_spice(text))
        if op in ("layout.create_from_netlist", "layout.place", "layout.route"):
            assert isinstance(request, CreateFromNetlistRequest | PlaceRequest | RouteRequest)
            art = await self._write(ctx, f"{op.split('.')[1]}.gds", ArtifactKind.GDS)
            cell: str | None
            if isinstance(request, CreateFromNetlistRequest):
                cell = request.top or request.name
            else:
                cell = request.layout.cell
            ref = LayoutRef(kind="gds", path=art.path, cell=cell, backend=self.name)
            ctx.progress(1.0, "done")
            return LayoutRefResult(messages=[f"fake {op}"], artifacts=[art], layout=ref)
        if op == "sim.run":
            assert isinstance(request, SimRequest)
            art = await self._write(ctx, "waveforms.csv", ArtifactKind.WAVEFORM)
            xs = [float(i) for i in range(5)]
            return SimResult(
                measures={m.name: 1.0 for m in request.measures},
                vectors=[Trace(name="v(out)", analysis="tran", x_label="time", x=xs, y=xs)],
                n_points=len(xs),
                artifacts=[art],
                messages=["fake sim"],
            )
        if op == "verify.lvs":
            art = await self._write(ctx, "lvs.rpt", ArtifactKind.LVS_REPORT)
            ext = await self._write(ctx, "layout_extracted.cir", ArtifactKind.SPICE)
            assert isinstance(request, LvsRequest)
            Path(ext.path).write_text(
                f".subckt {request.cell or request.top or 'top'} in out vdd vss\n.ends\n"
            )
            return LvsResult(match=True, messages=["match"], artifacts=[art, ext])
        art = await self._write(ctx, "drc.rpt", ArtifactKind.DRC_REPORT)
        return DrcResult(violations=0, messages=["clean"], artifacts=[art])
