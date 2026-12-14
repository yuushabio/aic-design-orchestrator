"""Helpers shared by the reference placers."""

from __future__ import annotations

from aicdo.ir.physical import Orient, PlacementProblem


def allowed(problem: PlacementProblem, instance: str, orient: Orient) -> bool:
    return orient in problem.block_of(instance).orientations


def mirror_of(orient: Orient) -> Orient:
    """The orientation of the right-hand partner of a pair whose left member has `orient`."""
    return {"R0": "MY", "MY": "R0", "MX": "R180", "R180": "MX"}.get(orient, orient)  # type: ignore[return-value]


def symmetry_pairs(problem: PlacementProblem) -> list[tuple[str, str]]:
    """Valid symmetry pairs (both devices exist, each device used once)."""
    names = {i.name for i in problem.instances}
    used: set[str] = set()
    out: list[tuple[str, str]] = []
    for p in problem.constraints.symmetry_pairs:
        if p.a in names and p.b in names and p.a != p.b and not ({p.a, p.b} & used):
            out.append((p.a, p.b))
            used.update((p.a, p.b))
    return out


def shared_nets(problem: PlacementProblem) -> dict[str, set[str]]:
    """Instance name -> names of the (non-power) nets it touches."""
    out: dict[str, set[str]] = {i.name: set() for i in problem.instances}
    for net in problem.nets:
        if net.kind != "signal":
            continue
        for ref in net.pins:
            if ref.instance in out:
                out[ref.instance].add(net.name)
    return out
