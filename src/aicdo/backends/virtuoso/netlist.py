"""si (Cadence batch netlister) and strmout/strmin command construction."""

from __future__ import annotations

from pathlib import Path

from aicdo.backends.virtuoso.common import CellView

SIMULATORS = {"cdl": "auCdl", "spectre": "spectre"}


def si_env(
    cv: CellView, simulator: str, run_dir: Path, netlist_name: str, hierarchical: bool = True
) -> str:
    """Contents of si.env for netlisting `cv`."""
    stop = "auCdl" if simulator == "auCdl" else "spectre"
    lines = [
        f'simLibName = "{cv.lib}"',
        f'simCellName = "{cv.cell}"',
        f'simViewName = "{cv.view}"',
        f'simSimulator = "{simulator}"',
        f'simRunDir = "{run_dir}"',
        f'hnlNetlistFileName = "{netlist_name}"',
        f'simViewList = \'("{stop}" "schematic")',
        f'simStopList = \'("{stop}" "symbol")',
        "simNetlistHier = " + ("t" if hierarchical else "nil"),
        "simReNetlistAll = t",
        'simNetlistMode = "Analog"',
    ]
    return "\n".join(lines) + "\n"


def si_argv(binary: str, cds_lib: Path, run_dir: Path) -> list[str]:
    return [binary, "-batch", "-command", "nl", "-cdslib", str(cds_lib), "-rundir", str(run_dir)]


def strmout_argv(
    binary: str, cv: CellView, out: Path, layer_map: str | None = None, log: Path | None = None
) -> list[str]:
    argv = [
        binary, "-library", cv.lib, "-topCell", cv.cell, "-view", cv.view,
        "-strmFile", str(out),
    ]  # fmt: skip
    if layer_map:
        argv += ["-layerMap", layer_map]
    if log:
        argv += ["-logFile", str(log)]
    return argv


def strmin_argv(
    binary: str,
    gds: Path,
    lib: str,
    top: str | None,
    tech_lib: str | None,
    layer_map: str | None,
    log: Path | None,
) -> list[str]:
    argv = [binary, "-library", lib, "-strmFile", str(gds)]
    if top:
        argv += ["-topCell", top]
    if tech_lib:
        argv += ["-attachTechFileOfLib", tech_lib]
    if layer_map:
        argv += ["-layerMap", layer_map]
    if log:
        argv += ["-logFile", str(log)]
    return argv
