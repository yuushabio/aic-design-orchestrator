"""Typed models of the ``results`` array that newer editors add to every ``/api/cmd`` reply.

One entry per check a statement ran (``drc``, ``lvs``, ``verify``, ``sim``). Unknown keys are
kept (``extra=allow``) and every field is optional, so a changing editor does not break parsing.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class _Model(BaseModel):
    model_config = ConfigDict(extra="allow")


class CheckResult(_Model):
    command: str = ""
    check: str = ""
    on: str = ""  # server | runner
    cell: str = ""
    status: str = ""
    passed: bool | None = None
    message: str = ""
    runtime_s: float | None = None
    backend: str = ""


class DrcMarker(_Model):
    rule: str = ""
    description: str = ""
    cell: str = ""
    boxes: list[list[float]] = Field(default_factory=list, description="x0,y0,x1,y1 in dbu")


class DrcCheck(CheckResult):
    clean: bool | None = None
    total_violations: int | None = None
    counts_by_rule: dict[str, int] = Field(default_factory=dict)
    dbu_um: float = 0.001
    markers: list[DrcMarker] = Field(default_factory=list)
    markers_truncated: bool = False


class LvsCheck(CheckResult):
    verdict: str = ""
    matched: bool | None = None
    mismatches: list[Any] = Field(default_factory=list)
    layout_device_counts: dict[str, int] = Field(default_factory=dict)
    schematic_source: str = ""
    open_nets: list[Any] = Field(default_factory=list)


class SimStage(_Model):
    status: str = ""
    metrics: dict[str, float | None] = Field(default_factory=dict)
    failed: list[Any] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    message: str = ""
    runtime_s: float | None = None


class SimCheck(CheckResult):
    dut: str = ""
    process: str = ""
    kind: str = ""
    corner: str = ""
    pre_layout: bool = False
    post_layout: bool = False
    pre: SimStage | None = None
    post: SimStage | None = None
    lvs: dict[str, Any] | None = None
    pex: dict[str, Any] | None = None
    parasitics: dict[str, Any] | None = None  # mode + what a non-default mode left out
    deltas: dict[str, list[float | None]] = Field(default_factory=dict)
    waves: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)


_MODELS: dict[str, type[CheckResult]] = {"drc": DrcCheck, "lvs": LvsCheck, "sim": SimCheck}


def parse_results(raw: Any) -> list[CheckResult]:
    """Typed results from a reply's ``results`` (empty for an old editor, junk skipped)."""
    out: list[CheckResult] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        model = _MODELS.get(str(item.get("check")), CheckResult)
        try:
            out.append(model.model_validate(item))
        except ValidationError:
            continue
    return out


def where(res: CheckResult) -> str:
    """``klayout on runner, 5.5 s`` style provenance for messages."""
    bits = [b for b in (res.backend, f"on {res.on}" if res.on else "") if b]
    text = " ".join(bits)
    if res.runtime_s is not None:
        text += f"{', ' if text else ''}{res.runtime_s:.1f} s"
    return text
