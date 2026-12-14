"""Cell galleries: every device a backend generated for a design, in one top cell.

A cell render used to show only the first GDS of the create job. `build_gallery` runs a KLayout
batch script (`layout.gallery`) over the GDS files the backend wrote and saves ``gallery.gds`` and
``gallery.json`` next to them in the render snapshot (``<job run dir>/render/``):

* what a backend shows comes from its ``gallery`` feature of `layout.create_from_netlist`: the
  cells of ``devices.gds`` with one instance per netlist device (matched devices share a cell, the
  instance label is the netlist name), or the GDS files whose metadata match (device files,
  ``2_primitives`` files);
* anything else: the exported GDS as it is (an exported canvas, a template cell).

The gallery cell instantiates copies of the raw cells, which stay in the file, so the viewer's cell
picker still reaches them.
"""

from __future__ import annotations

import contextlib
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aicdo.backends.klayout.scripts import build_script
from aicdo.core import runner
from aicdo.core.jobs import Job

if TYPE_CHECKING:
    from aicdo.core.engine import Engine

log = logging.getLogger(__name__)

RENDER_DIR = "render"
GALLERY_GDS = "gallery.gds"
GALLERY_META = "gallery.json"
GALLERY_CELL = "AICDO_GALLERY"
#: Create ops whose renders get a gallery.
GALLERY_OPS = ("layout.create_from_netlist",)


def _gds_artifacts(result: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    return [
        (str(a["path"]), a.get("metadata") or {})
        for a in result.get("artifacts") or []
        if a.get("kind") == "gds" and a.get("path")
    ]


def _native_items(result: dict[str, Any], dest: Path) -> list[dict[str, Any]]:
    """One item per netlist device, from the run's ``problem.json``."""
    layout = result.get("layout") or {}
    run = layout.get("run_dir")
    if not run or not (Path(run) / "problem.json").is_file():
        return []
    problem = json.loads((Path(run) / "problem.json").read_text())["problem"]
    blocks = problem.get("blocks", {})
    items: list[dict[str, Any]] = []
    for inst in problem.get("instances", []):
        blk = blocks.get(inst.get("block"), {})
        gds = dest / Path(str(blk.get("gds_path") or "devices.gds")).name
        if gds.is_file():
            items.append(
                {"gds": str(gds), "cell": blk.get("cell") or inst["block"], "label": inst["name"]}
            )
    return items


def _netlist_devices(job: Job) -> int | None:
    """Devices of the job's netlist top circuit (what a flat canvas export should contain)."""
    from aicdo.ir.netlist import parse_spice

    req = job.request
    try:
        if req.get("netlist_text") is not None:
            text = str(req["netlist_text"])
        elif req.get("netlist_path"):
            text = Path(str(req["netlist_path"])).read_text(errors="replace")
        else:
            return None
        nl = parse_spice(text)
    except Exception:  # noqa: BLE001
        return None
    top = req.get("top")
    sub = next((s for s in nl.subckts if s.name == top), None) or (
        nl.subckts[-1] if nl.subckts else None
    )
    count = len(sub.devices) if sub is not None else len(nl.devices)
    return count or None


def gallery_params(
    job: Job, result: dict[str, Any], dest: Path, features: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """KLayout script parameters for the job's create result, or None when there is nothing.

    `features` are the backend's `layout.create_from_netlist` features; its `gallery` feature
    says what to show: ``{"items": "problem"}`` (one item per device of the run's problem.json),
    ``{"meta": {key: value}}`` (the GDS artifacts whose metadata match), ``{"devices_hint": true}``
    (the exported GDS as it is, checked against the netlist's device count). The feature may be a
    list of such rules, tried in order (a backend whose runs differ in what they leave: a run
    directory with a problem.json, or device files). Without any of them the first GDS is shown
    as it is."""
    arts = [(dest / Path(p).name, meta) for p, meta in _gds_artifacts(result)]
    arts = [(p, meta) for p, meta in arts if p.is_file()]
    if not arts:
        return None
    out: dict[str, Any] = {"out_gds": str(dest / GALLERY_GDS), "cell_name": GALLERY_CELL}
    items: list[dict[str, Any]] = []
    mode = "grid"
    raw = (features or {}).get("gallery") or {}
    # one rule, or several tried in order (the first that yields items wins)
    rules: list[dict[str, Any]] = [raw] if isinstance(raw, dict) else list(raw)
    gal: dict[str, Any] = rules[0] if rules else {}
    for rule in rules:
        if rule.get("items") == "problem":
            items = _native_items(result, dest)
        elif want := rule.get("meta"):
            items = [
                {"gds": str(p), "cell": None, "label": str(meta.get("cell") or p.stem)}
                for p, meta in arts
                if all(meta.get(k) == v for k, v in want.items())
            ]
        if items:
            gal = rule
            break
    if not items:  # a canvas export, a template cell, other backends: show it as it is
        p, meta = arts[0]
        mode = "direct"
        items = [{"gds": str(p), "cell": meta.get("cell"), "label": p.stem}]
        out["devices_hint"] = _netlist_devices(job) if gal.get("devices_hint") else None
    return {**out, "mode": mode, "items": items}


async def build_gallery(eng: Engine, job: Job, result: dict[str, Any] | None) -> Path | None:
    """Write the gallery of a finished create job into its render snapshot; never raises."""
    if result is None or not result.get("ok", True) or job.op not in GALLERY_OPS:
        return None
    dest = Path(job.run_dir) / RENDER_DIR
    try:
        from aicdo.core.stages import op_features

        params = gallery_params(
            job, result, dest, await op_features(eng, job.backend, "layout.create_from_netlist")
        )
        if params is None:
            return None
        work = dest / "gallery_work"
        work.mkdir(parents=True, exist_ok=True)
        script, pfile, rfile = work / "gallery.py", work / "params.json", work / "result.json"
        script.write_text(build_script("layout.gallery"))
        pfile.write_text(json.dumps(params))
        rfile.unlink(missing_ok=True)
        binary = str(eng.project.config.backend_settings("klayout").get("binary") or "klayout")
        argv = [binary, "-b", "-nc", "-zz", "-r", str(script)]
        argv += ["-rd", f"params={pfile}", "-rd", f"result={rfile}"]
        res = await runner.run_tool(argv, cwd=work, timeout=300, log_path=work / "gallery.log")
        data: dict[str, Any] = {}
        if rfile.is_file():
            with contextlib.suppress(ValueError):
                data = json.loads(rfile.read_text())
        if not (res.ok and data.get("ok")) or not (dest / GALLERY_GDS).is_file():
            log.warning("gallery of job %s failed: %s", job.id, data.get("error") or res.error)
            return None
        keys = ("cell", "devices", "labels", "cell_bbox_um2", "device_area_um2")
        meta = {
            "gds": GALLERY_GDS,
            "mode": params["mode"],
            **{k: data[k] for k in keys if k in data},
        }
        (dest / GALLERY_META).write_text(json.dumps(meta, indent=1))
        return dest / GALLERY_GDS
    except Exception as exc:  # noqa: BLE001 - a missing KLayout must not fail the job
        log.warning("gallery of job %s failed: %s", job.id, exc)
        return None


def read_gallery(job: Job) -> dict[str, Any] | None:
    """The gallery metadata of a job's render snapshot, if it has a gallery."""
    f = Path(job.run_dir) / RENDER_DIR / GALLERY_META
    if not f.is_file() or not (Path(job.run_dir) / RENDER_DIR / GALLERY_GDS).is_file():
        return None
    try:
        data = json.loads(f.read_text())
    except ValueError:
        return None
    return data if isinstance(data, dict) else None
