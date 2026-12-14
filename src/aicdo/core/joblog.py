"""Informative job logs: header, inputs summary, result summary, redaction.

The log of a job is a plain list of lines (events of kind ``log`` and the run dir's ``job.log``).
Lines of the form ``== Title ==`` open a section (the web log view folds on them):

    == Header ==    who/what/where: job, op, stage, design, PDK, backend, routing, run dir
    == Inputs ==    what the request carries, derived from the request model (no per-op code)
    == Progress ==  timestamped steps, tool commands (written while the backend runs)
    == Result ==    status, duration, artifacts, layout, metrics, messages, failure tail
    == Warnings ==  every warning collected, at the end

Everything written here is redacted (`redact`) and long values are truncated (`short`).
"""

from __future__ import annotations

import contextlib
import re
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.cellspec import Constraints
from aicdo.ir.layoutref import LayoutRef

SECTION_RE = re.compile(r"^== (.+?) ==$")
_SECRET_KEY = re.compile(
    r"(token|secret|passw(or)?d|passwd|api[_-]?key|authorization|credential|bearer)", re.I
)
_INLINE = (
    re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{6,}"),
    re.compile(
        r"(?i)\b((?:[\w-]*(?:token|secret|passw(?:or)?d|api[_-]?key|authorization|credential)"
        r"[\w-]*))(\s*[=:]\s*)(?!<redacted>)(\"[^\"]*\"|'[^']*'|[^\s,;&]+)"
    ),
    re.compile(
        r"(?i)(--?[\w-]*(?:token|secret|password|passwd|api-key|authorization)[\w-]*\s+)"
        r"(?!<redacted>)(\S+)"
    ),
)
REDACTED = "<redacted>"


def secret_values(settings: Mapping[str, Any] | None) -> list[str]:
    """String values of settings whose key looks like a secret (to blank out wherever they show)."""
    out: list[str] = []

    def walk(node: Any, secret: bool) -> None:
        if isinstance(node, Mapping):
            for k, v in node.items():
                walk(v, secret or bool(_SECRET_KEY.search(str(k))))
        elif isinstance(node, str) and secret and len(node) >= 4:
            out.append(node)

    walk(settings or {}, False)
    return out


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """`text` with bearer tokens, ``token=...`` style assignments, ``--password X`` arguments and
    the exact `secrets` replaced by ``<redacted>``."""
    for s in secrets:
        if s:
            text = text.replace(s, REDACTED)
    text = _INLINE[0].sub(lambda m: f"{m.group(1)} {REDACTED}", text)
    text = _INLINE[1].sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
    return _INLINE[2].sub(lambda m: f"{m.group(1)}{REDACTED}", text)


def short(value: object, n: int = 160) -> str:
    """One-line text of `value`, cut to `n` characters (a path keeps its tail)."""
    s = " ".join(str(value).split())
    if len(s) <= n:
        return s
    if "/" in s and " " not in s:
        return "..." + s[-(n - 3) :]
    return s[: n - 3] + "..."


def section(title: str) -> str:
    return f"== {title} =="


def fmt_value(value: Any, key: str = "") -> str:
    """Compact text of any request/result field value."""
    if key and _SECRET_KEY.search(key):
        return REDACTED
    if isinstance(value, BaseModel):
        return short(value.model_dump_json(exclude_defaults=True, exclude_none=True))
    if isinstance(value, Mapping):
        if not value:
            return "{}"
        return short(", ".join(f"{k}={fmt_value(v, str(k))}" for k, v in value.items()))
    if isinstance(value, list | tuple):
        if all(isinstance(v, str | int | float | bool) for v in value) and len(value) <= 6:
            return short(", ".join(str(v) for v in value)) or "[]"
        return f"{len(value)} item(s)"
    return short(value)


def _duration(seconds: float) -> str:
    return f"{seconds:.1f}s" if seconds < 120 else f"{int(seconds // 60)}m{seconds % 60:04.1f}s"


# ------------------------------------------------------------------------------ inputs


def constraints_count(cons: Constraints | None) -> int:
    """Number of constraints a `Constraints` carries (list entries plus set scalars/boundary)."""
    if cons is None:
        return 0
    d = cons.model_dump(exclude_defaults=True)
    return sum(len(v) if isinstance(v, list) else 1 for v in d.values())


def layout_lines(ref: LayoutRef, origin: str | None = None) -> str:
    where = {
        "gds": ref.path,
        "session": f"canvas {ref.canvas}",
    }.get(ref.kind, ref.run_dir)
    parts = [f"kind={ref.kind}", f"{short(where)}"]
    if ref.cell:
        parts.append(f"cell={ref.cell}")
    if ref.backend:
        parts.append(f"backend={ref.backend}")
    if origin:
        parts.append(f"from job {origin}")
    return ", ".join(parts)


def abstract_line(b: AbstractBlock, origin: Callable[[str], str | None]) -> str:
    parts = [f"cell {b.cell}"]
    if b.subckt:
        parts.append(f"subckt {b.subckt}")
    if b.from_design:
        parts.append(f"design {b.from_design}")
    if b.gds_path:
        job = origin(b.gds_path)
        parts.append(f"gds {short(b.gds_path)}" + (f" (job {job})" if job else ""))
    if b.netlist_path:
        parts.append(f"netlist {short(b.netlist_path)}")
    if b.ports:
        parts.append(f"{len(b.ports)} port rename(s)")
    return "  - " + ", ".join(parts)


def input_lines(
    req: BaseModel,
    layout_origin: Callable[[LayoutRef], str | None] | None = None,
    path_origin: Callable[[str], str | None] | None = None,
) -> list[str]:
    """What the request carries, generically from its model: fields at their default are left out,
    except the abstract blocks and the constraints, which are always stated."""
    lo = layout_origin or (lambda _r: None)
    po = path_origin or (lambda _p: None)
    lines: list[str] = []
    for name, field in type(req).model_fields.items():
        val = getattr(req, name)
        if name == "abstracts":
            if not val:
                lines.append("abstract blocks: none")
            else:
                lines.append(f"abstract blocks: {len(val)}")
                lines.extend(abstract_line(b, po) for b in val)
        elif name == "constraints":
            n = constraints_count(val)
            lines.append(f"constraints: {n}" if n else "constraints: none")
        elif isinstance(val, LayoutRef):
            lines.append(f"layout source: {layout_lines(val, lo(val))}")
        elif name == "placement_path" and val:
            job = po(str(val))
            lines.append(
                f"placement source (placement_from): {short(val)}"
                + (f" (job {job})" if job else "")
            )
        elif name == "options":
            if val:
                lines.append(f"options (non-default): {fmt_value(val)}")
        elif name.endswith("_text") and val:
            text = str(val)
            lines.append(
                f"{name}: inline text, {len(text.splitlines())} line(s), {len(text)} chars"
            )
        elif (
            val is None
            or not field.is_required()
            and val == field.get_default(call_default_factory=True)
        ):
            continue
        elif isinstance(val, str) and name.endswith(("_path", "path")):
            job = po(val)
            lines.append(f"{name}: {short(val)}" + (f" (job {job})" if job else ""))
        else:
            lines.append(f"{name}: {fmt_value(val, name)}")
    return lines


# ------------------------------------------------------------------------------ result

_SKIP = {"ok", "messages", "artifacts", "layout", "vectors"}


def is_warning(line: str) -> bool:
    return bool(re.match(r"\s*(\[[^\]]*\]\s*)?warn(ing)?\b", line, re.I))


def collect_warnings(result: Mapping[str, Any] | None) -> list[str]:
    out: list[str] = []
    if not result:
        return out
    for m in result.get("messages") or []:
        if is_warning(str(m)) or re.search(r"\bwarning:", str(m), re.I):
            out.append(str(m))
    w = result.get("warnings")
    if isinstance(w, list):
        out.extend(str(x) for x in w)
    return out


def _tail_of_tool_log(run_dir: Path, result: Mapping[str, Any] | None, n: int = 15) -> list[str]:
    cands: list[Path] = []
    for a in (result or {}).get("artifacts") or []:
        if isinstance(a, Mapping) and a.get("kind") == "log" and a.get("path"):
            cands.append(Path(str(a["path"])))
    with contextlib.suppress(OSError):
        cands.extend(p for p in run_dir.rglob("*.log") if p.name != "job.log")
    cands = [p for p in cands if p.is_file()]
    if not cands:
        return []
    best = max(cands, key=lambda p: p.stat().st_mtime)
    try:
        rows = [r for r in best.read_text(errors="replace").splitlines() if r.strip()]
    except OSError:
        return []
    return [f"tool log tail ({short(best, 100)}):", *(f"    {short(r, 200)}" for r in rows[-n:])]


def result_lines(
    result: Mapping[str, Any] | None,
    *,
    seconds: float,
    run_dir: Path | None = None,
    error: str | None = None,
    cancelled: bool = False,
) -> list[str]:
    """The Result section: status, duration, layout, artifacts, metrics, messages, failure tail."""
    ok = bool(result.get("ok", True)) if result is not None else False
    state = "cancelled" if cancelled else ("ok" if ok and error is None else "FAILED")
    lines = [section("Result"), f"status: {state}", f"duration: {_duration(seconds)}"]
    if error:
        lines.append(f"error: {short(error, 400)}")
    if result:
        layout = result.get("layout")
        if isinstance(layout, Mapping):
            lines.append(f"layout ref: {layout_lines(LayoutRef.model_validate(layout))}")
        arts = [a for a in result.get("artifacts") or [] if isinstance(a, Mapping)]
        lines.append(f"artifacts: {len(arts)}" if arts else "artifacts: none")
        lines.extend(f"  - {a.get('kind')}: {short(a.get('path', ''))}" for a in arts)
        for key, val in result.items():
            if key in _SKIP or val in (None, "", [], {}):
                continue
            if isinstance(val, Mapping):
                lines.append(f"{key}:")
                lines.extend(f"    {k} = {fmt_value(v, str(k))}" for k, v in val.items())
            elif isinstance(val, list) and val and all(isinstance(v, Mapping) for v in val):
                lines.append(f"{key}: {len(val)}")
                lines.extend(f"  - {fmt_value(v)}" for v in val)
            else:
                lines.append(f"{key}: {fmt_value(val, key)}")
        msgs = [str(m) for m in result.get("messages") or []]
        if msgs:
            lines.append(f"messages: {len(msgs)}")
            lines.extend(f"  - {short(m, 400)}" for m in msgs)
    if state == "FAILED" and run_dir is not None:
        lines.extend(_tail_of_tool_log(run_dir, result))
    return lines


class StepClock:
    """Progress lines with wall time and elapsed time since the job started."""

    def __init__(self) -> None:
        self.t0 = time.monotonic()
        self._last = ""

    def elapsed(self) -> float:
        return time.monotonic() - self.t0

    def line(self, fraction: float, message: str) -> str | None:
        if not message:
            return None
        text = (
            f"[{time.strftime('%H:%M:%S')} +{self.elapsed():.1f}s] {fraction * 100:3.0f}% {message}"
        )
        key = f"{fraction:.2f}|{message}"
        if key == self._last:
            return None
        self._last = key
        return text
