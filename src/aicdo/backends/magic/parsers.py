"""Parsers for Magic marker lines and Netgen comp.out."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from aicdo.backends.magic import scripts

_RULE_ID = re.compile(r"\(([^()]+)\)\s*$")


def marker_lines(log: str, marker: str) -> list[str]:
    """Payload of every line that starts with `marker`."""
    out = []
    for line in log.splitlines():
        head, _, rest = line.partition(" ")
        if head == marker:
            out.append(rest.strip())
    return out


def script_error(log: str) -> str | None:
    errs = marker_lines(log, scripts.ERROR)
    return errs[0] if errs else None


def script_finished(log: str) -> bool:
    return any(line.strip() == scripts.DONE for line in log.splitlines())


def parse_names(log: str, marker: str) -> list[str]:
    rows = marker_lines(log, marker)
    return rows[-1].split() if rows else []


def parse_top(log: str) -> str | None:
    rows = marker_lines(log, scripts.TOP)
    return rows[-1].strip() or None if rows else None


@dataclass
class DrcCategory:
    rule: str
    description: str
    count: int


@dataclass
class DrcSummary:
    categories: list[DrcCategory] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(c.count for c in self.categories)

    def as_dict(self) -> dict[str, int]:
        return {c.rule: c.count for c in self.categories}


def parse_drc(log: str) -> DrcSummary:
    """Parse `AICDO_DRC<TAB>count<TAB>why` rows, merging rows with the same rule id."""
    merged: dict[str, DrcCategory] = {}
    for line in log.splitlines():
        if not line.startswith(scripts.DRC_ROW + "\t"):
            continue
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        try:
            count = int(parts[1])
        except ValueError:
            continue
        why = parts[2].strip()
        m = _RULE_ID.search(why)
        rule = m.group(1) if m else why
        if rule in merged:
            merged[rule].count += count
        else:
            merged[rule] = DrcCategory(rule=rule, description=why, count=count)
    return DrcSummary(sorted(merged.values(), key=lambda c: (-c.count, c.rule)))


def format_drc_report(cell: str, summary: DrcSummary) -> str:
    lines = [f"DRC report (magic) for cell {cell}", f"Total violations: {summary.total}"]
    if not summary.categories:
        lines.append("No violations.")
    for c in summary.categories:
        lines.append(f"{c.count:6d}  {c.description}")
    return "\n".join(lines) + "\n"


@dataclass
class LvsOutcome:
    match: bool
    final: str
    property_errors: bool = False


_FINAL = re.compile(r"^Final result:\s*(.*)$", re.M)
_MATCH = re.compile(r"\b(?:Circuits|Netlists) match (?:uniquely|correctly)", re.I)


def parse_comp_out(text: str) -> LvsOutcome:
    """Decide LVS result from the Netgen comp.out (last 'Final result' wins)."""
    finals = _FINAL.findall(text)
    final = finals[-1].strip() if finals else ""
    subject = final or text
    prop_err = bool(re.search(r"property errors?", subject, re.I))
    ok = (
        bool(_MATCH.search(subject))
        and not re.search(r"do(es)? not match|mismatch|failed", subject, re.I)
        and not prop_err
    )
    return LvsOutcome(match=ok, final=final or "no result found", property_errors=prop_err)
