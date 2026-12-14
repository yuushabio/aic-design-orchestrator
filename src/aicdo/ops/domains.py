"""Op -> domain mapping, the one place backend domains and default keys derive from.

A backend's domains are not declared; they follow from its capabilities. Every op belongs to the
domain of its name prefix (``layout.route`` -> ``layout``) and, where the stage vocabulary is
finer than the prefix, to one more (``layout.place`` -> ``placing``, ``layout.route`` ->
``routing``). The existing domain names stay (config keys such as ``[defaults] layout``).
"""

from __future__ import annotations

from collections.abc import Iterable

#: ops that also belong to a finer domain than their prefix
EXTRA_DOMAIN: dict[str, str] = {
    "layout.place": "placing",
    "layout.route": "routing",
}


def op_domains(op: str) -> frozenset[str]:
    """Every domain `op` belongs to: its prefix domain plus any finer one."""
    out = {op.split(".", 1)[0]}
    if op in EXTRA_DOMAIN:
        out.add(EXTRA_DOMAIN[op])
    return frozenset(out)


def domains_of(ops: Iterable[str]) -> frozenset[str]:
    out: set[str] = set()
    for op in ops:
        out |= op_domains(op)
    return frozenset(out)


def default_keys(op: str) -> list[str]:
    """`[defaults]` keys that apply to `op`, most specific first
    (``layout.route``: ``routing``, then ``layout``)."""
    prefix = op.split(".", 1)[0]
    keys = [EXTRA_DOMAIN[op]] if op in EXTRA_DOMAIN else []
    return [*keys, prefix]
