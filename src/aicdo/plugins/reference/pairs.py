"""Constraint finder `pairs`: structural symmetry (matched device pairs sharing nets).

Looks at the transistors of the (sub)circuit and reports

- **differential pairs**: same model and size, same source net (a tail), different gates and
  different drains;
- **current mirrors / matched loads**: same model and size, same gate net and same source net,
  with different drains (typically one of them diode-connected).

Pairs become `symmetry_pairs` (vertical axis) and two-device `matching_groups`. Devices are
used at most once, differential pairs first (they decide the axis of a stage).
"""

from __future__ import annotations

from itertools import combinations

from aicdo.ir.cellspec import Constraints, MatchingGroup, SymmetryPair
from aicdo.ir.netlist import Device, Netlist
from aicdo.plugins.base import ConstraintFinder, PluginContext, constraint_finder
from aicdo.plugins.reference import REFERENCE_GROUP, REFERENCE_PROVIDER


def _is_mos(d: Device) -> bool:
    return d.name[:1].upper() in "MX" and len(d.terminals) >= 4 and d.model is not None


def _same_size(a: Device, b: Device) -> bool:
    return a.model == b.model and a.params == b.params


def _top(netlist: Netlist) -> Netlist:
    """The circuit to analyse: the netlist itself when it has devices, else its first subckt."""
    if netlist.devices or not netlist.subckts:
        return netlist
    return netlist.subckts[0]


def find_pairs(netlist: Netlist) -> tuple[list[tuple[str, str, str]], list[str]]:
    """(a, b, kind) pairs and notes. `kind` is `diff_pair` or `mirror`."""
    devs = [d for d in _top(netlist).devices if _is_mos(d)]
    used: set[str] = set()
    pairs: list[tuple[str, str, str]] = []
    notes: list[str] = []

    def take(a: Device, b: Device, kind: str) -> None:
        used.update((a.name, b.name))
        pairs.append((a.name, b.name, kind))

    for a, b in combinations(devs, 2):  # differential pairs
        if a.name in used or b.name in used or not _same_size(a, b):
            continue
        da, ga, sa, ba = a.terminals[:4]
        db, gb, sb, bb = b.terminals[:4]
        if sa == sb and ba == bb and ga != gb and da != db and sa not in (da, db, ga, gb):
            take(a, b, "diff_pair")
    for a, b in combinations(devs, 2):  # mirrors and matched loads
        if a.name in used or b.name in used or not _same_size(a, b):
            continue
        da, ga, sa, ba = a.terminals[:4]
        db, gb, sb, bb = b.terminals[:4]
        if ga == gb and sa == sb and ba == bb and da != db:
            take(a, b, "mirror")
    if not pairs:
        notes.append("no matched pairs found")
    return pairs, notes


@constraint_finder("pairs")
class PairsFinder(ConstraintFinder):
    version = "0.1.0"
    title = "Structural symmetry finder"
    group = REFERENCE_GROUP
    provider = REFERENCE_PROVIDER
    description = (
        "Structural symmetry finder, a minimal reference: "
        "differential pairs and current mirrors"
    )

    def find(self, netlist: Netlist, ctx: PluginContext) -> Constraints:
        pairs, _ = find_pairs(netlist)
        out = Constraints()
        for a, b, kind in pairs:
            out.symmetry_pairs.append(SymmetryPair(a=a, b=b, axis="vertical"))
            out.matching_groups.append(MatchingGroup(name=f"{kind}_{a}_{b}", devices=[a, b]))
            ctx.log(f"{kind}: {a} / {b}")
        return out
