"""The ``align.topology`` constraint finder: ALIGN's topology identification as a plugin."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from aicdo.backends.align import (
    AlignBackend,
    AlignError,
    mapping,
    refuse_multiplied_calls,
    topology,
)
from aicdo.backends.base import BackendContext
from aicdo.ir.cellspec import Constraints
from aicdo.ir.netlist import Netlist, write_spice
from aicdo.plugins import ConstraintFinder, PluginContext


class TopologyOptions(BaseModel):
    pdk_dir: str | None = Field(None, description="ALIGN PDK directory (default: by design PDK)")
    timeout: float = Field(600.0, gt=0, description="Seconds before ALIGN is stopped")


class AlignTopology(ConstraintFinder):
    """Runs ``schematic2layout.py --flow_stop 1_topology`` and reads ``<subckt>.const.json``.

    Finds symmetric blocks and nets, matched groups and the other constraints ALIGN derives
    from the netlist structure. IHP transistor names are mapped to the mock PDK's models.
    """

    name = "align.topology"
    title = "ALIGN topology identification"
    group = "ALIGN"
    provider = "align"
    version = "0.1.0"
    description = "ALIGN topology identification (symmetry, matching groups, symmetric nets)"
    Options = TopologyOptions

    def find(self, netlist: Netlist, ctx: PluginContext) -> Constraints:
        opts = ctx.options if isinstance(ctx.options, TopologyOptions) else TopologyOptions()
        bctx = BackendContext(
            project_root=ctx.project_root or Path.cwd(),
            run_dir=ctx.work_dir(),
            pdk=ctx.pdk,
            pdk_root=ctx.pdk_root,
            settings=dict(ctx.settings),
        )
        binary = AlignBackend.binary(bctx)
        if not binary:
            raise AlignError("schematic2layout.py not found (set settings.binary)")
        raw: dict[str, Any] = {"pdk_dir": opts.pdk_dir} if opts.pdk_dir else {}
        pdk_dir, notes = AlignBackend.pdk_for_analysis(bctx, ctx.pdk, raw)
        top = topology.pick_top(netlist, None)
        refuse_multiplied_calls(write_spice(netlist), top, pdk_dir)
        text, mapped = mapping.map_to_pdk(write_spice(netlist), pdk_dir)
        notes += mapped
        for note in notes:
            ctx.log(note)
        with tempfile.TemporaryDirectory(prefix="align_topology_", dir=ctx.work_dir()) as tmp:
            base = Path(tmp) / "align"
            netlist_dir, work = topology.stage_inputs(base, text, top)
            argv = topology.topology_argv(binary, netlist_dir, pdk_dir, top, work)
            ctx.progress(0.1, "running ALIGN topology identification")
            res = subprocess.run(
                argv, cwd=work, capture_output=True, text=True, timeout=opts.timeout
            )
            if res.returncode != 0:
                tail = " | ".join((res.stdout + res.stderr).strip().splitlines()[-4:])
                raise AlignError(f"ALIGN topology exited with {res.returncode}: {tail}")
            found, _ = topology.read_topology(work, top, write_spice(netlist))
        ctx.progress(1.0, "done")
        return found
