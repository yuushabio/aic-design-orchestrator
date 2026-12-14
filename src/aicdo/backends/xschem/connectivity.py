"""Connectivity comparison between netlists (device/net incidence, names ignored)."""

from __future__ import annotations

from collections import Counter

from aicdo.backends.xschem.sch import pick_top
from aicdo.ir.netlist import Device, Netlist

_PASSIVE_MODELS = {"rsil", "rppd", "rhigh", "cap_cmim", "cap_cmomi"}
_IGNORED_NETS = {"sub!"}


def _sig(d: Device) -> tuple[str, tuple[str, ...]]:
    model = (d.model or "").lower()
    nets = [t.lower() for t in d.terminals if t.lower() not in _IGNORED_NETS]
    # Real kind: X-prefixed PDK devices carry the model; plain R/C have none.
    is_passive = d.kind in {"R", "C"} or model in _PASSIVE_MODELS
    if is_passive:
        nets.sort()
    return (model or f"<{d.kind.lower()}>", tuple(nets))


def signature(nl: Netlist, name: str = "") -> Counter[tuple[str, tuple[str, ...]]]:
    top = pick_top(nl, name)
    return Counter(_sig(d) for d in top.devices)


def compare(expected: Netlist, actual: Netlist, name: str = "") -> list[str]:
    """Return a list of differences (empty when connectivity matches)."""
    diffs: list[str] = []
    et, at = pick_top(expected, name), pick_top(actual, name)
    if et.name or at.name:
        ep = sorted(p.lower() for p in et.ports)
        ap = sorted(p.lower() for p in at.ports)
        if ep != ap:
            diffs.append(f"ports differ: expected {ep}, got {ap}")
    es, as_ = signature(expected, name), signature(actual, name)
    for item in (es - as_).elements():
        diffs.append(f"missing device {item}")
    for item in (as_ - es).elements():
        diffs.append(f"unexpected device {item}")
    return diffs
