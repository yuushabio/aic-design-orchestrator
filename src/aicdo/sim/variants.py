"""`SimVariant` helpers shared by the simulator backends: validation, the source changes between
runs, and the file stem of a run.

A variant is the base request with some independent-source values replaced, run through its own
analyses (see `aicdo.ops.catalogue.SimVariant`). Each backend turns the plan into its own
mechanism: `alter` in a control program (ngspice), one deck per run (Xyce), `alter instance`
between analyses (VACASK).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from aicdo.ops.catalogue import SimRequest, SimVariant

__all__ = ["Change", "VariantPlan", "check_variants", "plan_variants", "run_stem", "source_value"]

_NAME = re.compile(r"^[A-Za-z][\w-]*$")


@dataclass(frozen=True)
class Change:
    """Set `field` (`dc` or `ac`) of the request source `source` to `value`."""

    source: str
    field: str
    value: float | str


@dataclass
class VariantPlan:
    variant: SimVariant
    #: changes from the state the previous run left to this variant's sources (minimal)
    changes: list[Change] = field(default_factory=list)
    #: the variant's full source values (`dc`/`ac` of every source it overrides)
    effective: dict[tuple[str, str], float | str] = field(default_factory=dict)


def source_value(request: SimRequest, source: str, fld: str) -> float | str:
    """The base value of `dc`/`ac` of a request source (a missing one is 0)."""
    for s in request.sources:
        if s.name.lower() == source.lower():
            v = getattr(s, fld)
            return 0 if v is None else v
    raise ValueError(f"source {source!r} is not a source of the request")


def check_variants(request: SimRequest) -> None:
    """Reject a request whose variants cannot be run (clear message, never a silent drop)."""
    names: set[str] = set()
    sources = {s.name.lower(): s for s in request.sources}
    for v in request.variants:
        if not _NAME.match(v.name):
            raise ValueError(
                f"variant name {v.name!r}: use letters, digits, '_' and '-', starting with a letter"
            )
        if v.name.lower() in names:
            raise ValueError(f"two variants are named {v.name!r}")
        names.add(v.name.lower())
        if not v.analyses:
            raise ValueError(f"variant {v.name!r} has no analysis")
        for o in v.overrides:
            src = sources.get(o.source.lower())
            if src is None:
                raise ValueError(
                    f"variant {v.name!r} overrides source {o.source!r}, which is not a source of "
                    f"the request (sources: {', '.join(sources) or 'none'})"
                )
            if o.dc is None and o.ac is None:
                raise ValueError(f"variant {v.name!r}: the override of {o.source!r} sets nothing")
            if o.dc is not None and src.wave:
                raise ValueError(
                    f"variant {v.name!r}: source {o.source!r} has a waveform, its dc value "
                    "cannot be overridden"
                )
    for m in request.measures:
        if m.variant is None:
            continue
        var = next((x for x in request.variants if x.name == m.variant), None)
        if var is None:
            raise ValueError(
                f"measure {m.name!r} reads variant {m.variant!r}, which is not defined"
            )
        kinds = {a.type for a in var.analyses}
        if m.analysis is not None and m.analysis not in kinds:
            raise ValueError(
                f"measure {m.name!r}: variant {m.variant!r} has no {m.analysis} analysis"
            )
        if m.analysis is None and not kinds - {"op"}:
            raise ValueError(
                f"measure {m.name!r}: variant {m.variant!r} has no dc/ac/tran analysis"
            )


def plan_variants(request: SimRequest) -> tuple[list[VariantPlan], list[Change]]:
    """The variants in order with the minimal source changes before each, and the changes that
    put the sources back to the base values afterwards. Overrides are relative to the base
    request: what an earlier variant changed is reset unless this one sets it too."""
    check_variants(request)
    touched: list[tuple[str, str]] = []
    for v in request.variants:
        for o in v.overrides:
            for fld in ("dc", "ac"):
                key = (o.source.lower(), fld)
                if getattr(o, fld) is not None and key not in touched:
                    touched.append(key)
    names = {s.name.lower(): s.name for s in request.sources}
    base = {k: source_value(request, k[0], k[1]) for k in touched}
    current = dict(base)
    plans: list[VariantPlan] = []
    for v in request.variants:
        target = dict(base)
        for o in v.overrides:
            for fld in ("dc", "ac"):
                val = getattr(o, fld)
                if val is not None:
                    target[(o.source.lower(), fld)] = val
        changes = [Change(names[k[0]], k[1], target[k]) for k in touched if target[k] != current[k]]
        plans.append(VariantPlan(v, changes, target))
        current = target
    restore = [Change(names[k[0]], k[1], base[k]) for k in touched if current[k] != base[k]]
    return plans, restore


def run_stem(variant: str, index: int, kind: str) -> str:
    """File stem of an analysis run: `<i>_<kind>` for the base run, `<variant>_<i>_<kind>`."""
    return f"{variant}_{index}_{kind}" if variant else f"{index}_{kind}"
