"""``sim.run`` on the editor: request to ``sim`` statements, structured result to a `SimResult`.

Request mapping (all through `SimRequest.options`):

* target: ``canvas`` (an open AICL canvas; else ``netlist_path`` as ``session:<canvas>`` or a bare
  canvas name) or ``sample`` (an editor sample, built, routed and simulated in one script because
  a sample's sim setup lives in its build). ``process`` picks the sample's process.
* ``testbench`` (a class from ``sim list``), ``role`` (``PORT=ROLE, ...``), ``bias``
  (``PORT=VALUE, ...``), ``param.<name>`` (testbench parameters, ``cload=100f``).
* ``post`` (LVS + KPEX + join), ``layout_only``, ``parasitics`` (``on`` | ``off`` | ``r`` | ``c``,
  with post/layout_only only), ``on`` (``runner`` | ``server``), and
  ``SimRequest.corner``.
"""

from __future__ import annotations

import cmath
import math
import re
from pathlib import Path
from typing import Any

from aicdo.backends.base import UnsupportedOperation
from aicdo.ops.catalogue import SimRequest, SimResult
from aicdo.sim.data import Dataset
from aicdo.sim.result import build_result

from .commands import BACKEND, CURRENT_CANVAS, _truthy, map_process, q
from .results import SimCheck, SimStage, where

_PARASITICS = ("on", "off", "r", "c")
_NAME = re.compile(r"^[\w.\-\[\]]+$")


def _pairs(text: object) -> list[str]:
    return [p.strip() for p in re.split(r"[,;]", str(text)) if p.strip()]


def target_canvas(req: SimRequest) -> str:
    given = str(req.options.get("canvas") or "").strip()
    if given:
        return given
    path = req.netlist_path.strip()
    if path.startswith("session:"):
        path = path[len("session:") :]
    return "" if path in CURRENT_CANVAS else path


def sim_statement(req: SimRequest) -> str:
    """The ``sim`` statement with all flags (no canvas handling)."""
    o = req.options
    parts = ["sim"]
    if o.get("testbench"):
        parts.append(q(str(o["testbench"])))
    if _truthy(o.get("post", False)):
        parts.append("--post")
    if _truthy(o.get("layout_only", False)):
        parts.append("--layout-only")
    if req.corner:
        parts += ["--corner", q(req.corner)]
    para = str(o.get("parasitics") or "").strip().lower()
    if para:
        if para not in _PARASITICS:
            raise UnsupportedOperation(
                BACKEND, "sim.run", f"options.parasitics must be on|off|r|c, not {para!r}"
            )
        if para != "on":
            if not (_truthy(o.get("post", False)) or _truthy(o.get("layout_only", False))):
                raise UnsupportedOperation(
                    BACKEND, "sim.run", "options.parasitics needs options.post or layout_only"
                )
            parts.append(f"parasitics={para}")
    side = str(o.get("on") or "").strip().lower()
    if side:
        if side not in ("runner", "server"):
            raise UnsupportedOperation(
                BACKEND, "sim.run", f"options.on must be runner|server, not {side!r}"
            )
        parts += ["--on", side]
    for key, flag in (("role", "--role"), ("bias", "--bias")):
        for item in _pairs(o.get(key, "")):
            if "=" not in item:
                raise UnsupportedOperation(
                    BACKEND, "sim.run", f"options.{key}: {item!r} is not PORT=VALUE"
                )
            parts += [flag, q(item)]
    for key, val in o.items():
        if key.startswith("param."):
            name = key[len("param.") :]
            if name.lower() == "parasitics":
                raise UnsupportedOperation(
                    BACKEND, "sim.run", "use options.parasitics, not param.parasitics"
                )
            if not _NAME.match(name):
                raise UnsupportedOperation(BACKEND, "sim.run", f"bad parameter name {name!r}")
            parts.append(f"{name}={q(str(val))}")
    return " ".join(parts)


def sim_plan(req: SimRequest, pdk: str | None = None) -> tuple[list[str], str, bool]:
    """(statements, canvas, close_after): open the canvas, or build the sample first."""
    sim = sim_statement(req)
    sample = str(req.options.get("sample") or "").strip()
    if sample:
        process = str(req.options.get("process") or map_process(pdk or "ihp-sg13g2"))
        canvas = str(
            req.options.get("canvas") or f"aicdo_sim_{re.sub(r'[^A-Za-z0-9_]', '_', sample)}"
        )
        steps = [
            f"build --sample {q(sample)} --process {q(process)} --into new --name {q(canvas)}",
            "route",
            sim,
        ]
        return steps, canvas, not _truthy(req.options.get("keep_canvas", False))
    canvas = target_canvas(req)
    return ([f"open {q(canvas)}"] if canvas else []) + [sim], canvas, False


def _dataset(wave: dict[str, Any], suffix: str) -> Dataset | None:
    kind = str(wave.get("kind"))
    if kind in ("op", "noise_total"):
        return None
    x = wave.get("x")
    if not isinstance(x, dict):
        return None
    xs = [float(v) for v in x.get("values", [])]
    ds = Dataset(analysis=kind, x_label=str(x.get("name", "")), x=xs)
    for sig in wave.get("signals", []):
        name = f"{sig.get('name')}{suffix}"
        y = sig.get("y")
        if isinstance(y, list) and len(y) == len(xs):
            ds.vectors[name] = [float(v) if v is not None else float("nan") for v in y]
            continue
        db, ph = sig.get("db"), sig.get("phase")  # a complex AC signal: magnitude (dB), degrees
        if isinstance(db, list) and isinstance(ph, list) and len(db) == len(ph) == len(xs):
            ds.vectors[name] = [
                cmath.rect(10 ** (float(m) / 20), math.radians(float(p)))
                for m, p in zip(db, ph, strict=True)
            ]
    return ds if ds.vectors else None


def _op_and_totals(
    waves: list[dict[str, Any]], suffix: str
) -> tuple[Dataset | None, dict[str, float]]:
    op: Dataset | None = None
    extra: dict[str, float] = {}
    for w in waves:
        table = w.get("table")
        if not isinstance(table, list):
            continue
        if w.get("kind") == "op":
            op = op or Dataset(analysis="op", x_label="", x=[0.0])
            for row in table:
                op.vectors[f"{row.get('name')}{suffix}"] = [float(row.get("value", 0.0))]
        elif w.get("kind") == "noise_total":
            for row in table:
                extra[f"{row.get('name')}{suffix}"] = float(row.get("value", 0.0))
    return op, extra


def _stage_metrics(stage: SimStage | None, prefix: str) -> dict[str, float | str]:
    out: dict[str, float | str] = {}
    for k, v in (stage.metrics if stage else {}).items():
        if v is not None:
            out[prefix + k] = float(v)
    return out


def sim_result(chk: SimCheck, run_dir: Any, log_path: Any = None) -> SimResult:
    """Metrics, deltas and waves of a structured ``sim`` result in aicdo's sim result IR.

    Pre-layout metrics keep their names (``gain_db``); post-layout ones get ``post_`` and the
    change ``delta_``. Waves are datasets (``op``, ``ac``, ...); post vectors end in ``@post``.
    """

    run = Path(run_dir)
    run.mkdir(parents=True, exist_ok=True)
    measures: dict[str, float | str] = {}
    measures.update(_stage_metrics(chk.pre, ""))
    measures.update(_stage_metrics(chk.post, "post_"))
    for name, trio in chk.deltas.items():
        if len(trio) >= 3 and trio[2] is not None:
            measures[f"delta_{name}"] = float(trio[2])
    datasets: list[Dataset] = []
    for side, suffix in (("pre", ""), ("post", "@post")):
        waves = chk.waves.get(side, [])
        op, totals = _op_and_totals(waves, suffix)
        measures.update(totals)
        datasets.extend(d for w in waves if (d := _dataset(w, suffix)) is not None)
        if op is not None:
            datasets.append(op)
    msgs = [f"sim {chk.kind or chk.dut} ({chk.corner or 'tt'}) {where(chk)}".strip()]
    ok = chk.status in ("", "completed") and chk.passed is not False
    for label, stage in (("pre", chk.pre), ("post", chk.post)):
        if stage is None:
            continue
        if stage.message:
            msgs.append(f"{label}: {stage.message}")
        msgs += [f"{label}: {e}" for e in stage.errors]
        if stage.failed:
            msgs.append(f"{label}: failed specs {', '.join(map(str, stage.failed))}")
            ok = False
        if stage.status not in ("", "completed"):
            ok = False
    if chk.parasitics:
        mode = str(chk.parasitics.get("mode", ""))
        left_out = ", ".join(f"{k}={v}" for k, v in chk.parasitics.items() if k != "mode")
        msgs.append(f"parasitics={mode}" + (f" (left out: {left_out})" if left_out else ""))
    if chk.message:
        msgs.append(chk.message)
    if not ok and not any("fail" in m for m in msgs[1:]):
        msgs.append(f"sim status {chk.status or 'failed'}")
    res = build_result(datasets, run, measures=measures, messages=msgs, ok=ok, log_path=log_path)
    res.ok = ok
    return res
