"""Simulation of a layout: IHP inverter, VTC and switching transient, netlist vs routed layout.

The native backend creates, places and routes the cell, KLayout extracts the netlist (the
layout-source chain of the Simulation stage), and ngspice runs the same generated testbench on
both netlists.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.registry import BackendRegistry
from aicdo.core.engine import Engine
from aicdo.core.jobs import Job, JobState
from aicdo.core.project import Project
from aicdo.core.simlayout import SimLayoutBody, run_layout_sim
from aicdo.sim import testbench as tb

PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"
NGSPICE = Path.home() / "Workspace" / "tools" / "ngspice" / "bin" / "ngspice"

pytestmark = [
    pytest.mark.requires_klayout,
    pytest.mark.requires_ngspice,
    pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed"),
    pytest.mark.skipif(
        shutil.which("ngspice") is None and not NGSPICE.is_file(), reason="ngspice not installed"
    ),
    pytest.mark.skipif(
        not (PDK_ROOT / "libs.tech/klayout/python/sg13g2_pycell_lib").is_dir()
        or not (PDK_ROOT / "libs.tech/ngspice/osdi/psp103.osdi").is_file(),
        reason="IHP PDK (KLayout PCells and ngspice models) not available",
    ),
]

NETLIST = """* inverter, IHP SG13G2
.subckt inv in out vdd vss
XMn out in vss vss sg13_lv_nmos w=1u l=0.13u ng=1 m=1
XMp out in vdd vdd sg13_lv_pmos w=2u l=0.13u ng=1 m=1
.ends inv
"""
ROLES = {"in": "input", "out": "output", "vdd": "supply", "vss": "ground"}


async def done(eng: Engine, job: Job) -> Job:
    finished = await eng.jobs.wait(job.id)
    assert finished.state == JobState.SUCCEEDED, (finished.error, finished.result)
    assert (finished.result or {}).get("ok", True), finished.result
    return finished


async def sim(
    eng: Engine, kind: str, params: dict[str, Any], layout_job: str | None
) -> dict[str, Any]:
    """Run testbench `kind` on the netlist (`layout_job` None) or on the extracted layout."""
    request = tb.generate(kind, ROLES, params).request
    if layout_job is None:
        job = await eng.flow.run_stage(
            "inv", "simulation", backend="ngspice", params={**request, "top": "inv"}
        )
    else:
        job = await run_layout_sim(
            eng,
            "inv",
            SimLayoutBody(
                job=layout_job,
                extract_backend="klayout",
                backend="ngspice",
                params={**request, "top": "inv"},
            ),
        )
    finished = await done(eng, job)
    if layout_job is not None:
        child = (finished.result or {})["stages"][0]["job"]
        finished = await done(eng, eng.jobs.get(child))
        assert "extracted" in finished.request["netlist_path"]
    return dict(finished.result["measures"])  # type: ignore[index]


async def test_inverter_netlist_versus_extracted_layout(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    toml = f'pdk = "ihp-sg13g2"\n[pdk_roots]\nihp-sg13g2 = "{PDK_ROOT}"\n'
    (root / "aicdo.toml").write_text(toml)
    eng = Engine(Project.load(root), BackendRegistry())
    eng.designs.create("inv", pdk="ihp-sg13g2", top="inv", netlist_text=NETLIST)

    route_job = None
    for stage, backend in (("cell", "native"), ("placing", "native"), ("routing", "native")):
        job = await done(eng, await eng.flow.run_stage("inv", stage, backend=backend))
        route_job = job.id if stage == "routing" else route_job
    assert route_job is not None

    schematic = await sim(eng, "inv_vtc", {}, None)
    layout = await sim(eng, "inv_vtc", {}, route_job)
    print(f"VTC schematic {schematic} layout {layout}")  # noqa: T201
    assert 0.3 < float(schematic["vsw"]) < 0.9
    # extraction adds no parasitics (devices only): the switching point must agree closely
    assert abs(float(layout["vsw"]) - float(schematic["vsw"])) < 0.02
    assert float(layout["voh"]) > 1.1 and float(layout["vol"]) < 0.1

    s_tran = await sim(eng, "inv_tran", {"cload": "10f"}, None)
    l_tran = await sim(eng, "inv_tran", {"cload": "10f"}, route_job)
    print(f"tran schematic {s_tran} layout {l_tran}")  # noqa: T201
    for name in ("tpd_hl", "tpd_lh"):
        s, ly = float(s_tran[name]), float(l_tran[name])
        assert s > 0 and ly > 0
        assert abs(ly - s) < 0.15 * s, (name, s, ly)
