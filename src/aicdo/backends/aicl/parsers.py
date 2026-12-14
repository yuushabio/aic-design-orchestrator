"""Parse the editor's text replies (the command API has no structured ``--json`` output)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from aicdo.ops.catalogue import TemplateInfo

from .client import CommandReply
from .results import DrcCheck, LvsCheck, where

_DRC_VIOLATIONS = re.compile(r"DRC:\s*(\d+)\s+violation", re.I)
_LVS_MATCH = re.compile(r"LVS match", re.I)
_LVS_BAD = re.compile(r"LVS\s+(\S.*)", re.I)
_NOT_ROUTED = re.compile(r"\bnot routed\b\s*[:=-]?\s*(.*)$", re.I)


@dataclass
class DrcOutcome:
    clean: bool
    violations: int
    by_rule: dict[str, int]
    #: The structured result (newer editors), with markers and provenance; None from text lines.
    check: DrcCheck | None = None


@dataclass
class LvsOutcome:
    #: None: the editor gave no verdict (`unknown`), which is neither a match nor a mismatch.
    match: bool | None
    verdict: str
    check: LvsCheck | None = None
    mismatches: list[str] = field(default_factory=list)

    @property
    def provenance(self) -> str:
        return where(self.check) if self.check else ""


def parse_drc(reply: CommandReply) -> DrcOutcome | None:
    """``DRC clean (...)`` or ``DRC: N violation(s)`` followed by a rule/count table."""
    chk = reply.result("drc")
    if isinstance(chk, DrcCheck) and (chk.total_violations is not None or chk.clean is not None):
        n_viol = chk.total_violations or 0
        clean = chk.clean if chk.clean is not None else n_viol == 0
        return DrcOutcome(clean, 0 if clean else n_viol, dict(chk.counts_by_rule), chk)
    rules: dict[str, int] = {}
    total: int | None = None
    in_table = False
    for ln in reply.lines:
        if ln.kind == "in":
            continue
        if re.match(r"DRC clean", ln.text, re.I):
            return DrcOutcome(True, 0, {})
        m = _DRC_VIOLATIONS.search(ln.text)
        if m:
            total = int(m.group(1))
            continue
        parts = ln.text.split()
        if parts[:2] == ["rule", "count"]:
            in_table = True
        elif in_table and len(parts) >= 2 and parts[-1].isdigit():
            rules[" ".join(parts[:-1])] = int(parts[-1])
    if total is None:
        return None
    return DrcOutcome(False, total, rules)


def _mismatch(item: object) -> str:
    """One LVS mismatch entry (`{kind, circuit, schematic_name, layout_name, status}`) as text."""
    if not isinstance(item, dict):
        return str(item)
    name = item.get("schematic_name") or item.get("layout_name") or ""
    parts = [str(item.get("status") or "mismatch"), str(item.get("kind") or ""), str(name)]
    return " ".join(p for p in parts if p and p != "(none)")


def parse_lvs(reply: CommandReply) -> LvsOutcome | None:
    chk = reply.result("lvs")
    if isinstance(chk, LvsCheck) and (chk.matched is not None or chk.verdict):
        verdict = chk.verdict.strip().lower()
        match: bool | None
        if chk.matched is not None:
            match = chk.matched
        elif verdict == "match":
            match = True
        elif verdict in ("", "unknown", "none", "n/a"):
            match = None
        else:
            match = False
        mism = [_mismatch(m) for m in chk.mismatches[:10]]
        label = "match" if match else chk.verdict or ("unknown" if match is None else "mismatch")
        return LvsOutcome(match, label, chk, mism)
    for ln in reply.lines:
        if ln.kind == "in":
            continue
        if _LVS_MATCH.search(ln.text):
            return LvsOutcome(True, "match")
        m = _LVS_BAD.match(ln.text)
        if m:
            return LvsOutcome(False, m.group(1).split(":")[0].strip())
    return None


def unrouted_nets(replies: list[CommandReply]) -> list[str]:
    """Nets the editor says it left open after a ``route`` (any line ``not routed: VDD, N1``),
    in the order reported, without repeats. The router replies ok for these, so the caller turns
    them into a failure."""
    out: list[str] = []
    for r in replies:
        if r.command.split()[:1] != ["route"]:
            continue
        for ln in r.lines:
            if ln.kind == "in":
                continue
            m = _NOT_ROUTED.search(ln.text)
            if m:
                out += [n for n in re.split(r"[,\s]+", m.group(1).strip(" .;")) if n]
    return list(dict.fromkeys(out))


def parse_canvases(reply: CommandReply) -> list[str]:
    """Names in ``ls canvases`` (header ``canvas process cells``; ``no canvases`` when empty)."""
    names: list[str] = []
    for ln in reply.lines:
        if ln.kind == "in":
            continue
        parts = ln.text.split()
        if not parts or parts[0] == "canvas" or ln.text.strip().lower().startswith("no canvases"):
            continue
        names.append(parts[0])
    return names


def parse_samples(reply: CommandReply) -> list[TemplateInfo]:
    """Rows of ``ls samples``: ``sample devices process title`` (padded columns)."""
    out: list[TemplateInfo] = []
    for ln in reply.lines:
        if ln.kind == "in":
            continue
        parts = ln.text.split(None, 3)
        if len(parts) < 3 or parts[0] == "sample" or not parts[1].isdigit():
            continue
        title = parts[3] if len(parts) > 3 else ""
        out.append(TemplateInfo(name=parts[0], description=title, pdks=[parts[2]]))
    return out


@dataclass
class ScanRow:
    """One GDS top cell of ``abstract scan``."""

    cell: str
    has_subckt: bool
    design_exists: bool


@dataclass
class DesignRow:
    """One row of ``ls designs``."""

    name: str
    kind: str
    terminals: list[str]
    #: Pins joined inside the cell (``--must-join``); None when the listing has no such column.
    join_pins: list[str] | None = None
    #: Subcircuit nodes bound to the substrate (``--substrate``); None when the listing has no
    #: such column.
    substrate: list[str] | None = None


def _columns(header: str, names: list[str]) -> list[int] | None:
    starts = [header.find(n) for n in names]
    return None if any(i < 0 for i in starts) else starts


def parse_abstract_scan(reply: CommandReply) -> list[ScanRow]:
    """Rows under the ``cell  subckt  design exists`` header (columns by their header offsets)."""
    rows: list[ScanRow] = []
    cols: list[int] | None = None
    for ln in reply.lines:
        if ln.kind == "in":
            continue
        if cols is None:
            if ln.text.startswith("cell"):
                cols = _columns(ln.text, ["subckt", "design"])
            continue
        parts = ln.text.split()
        if not parts or ln.kind in ("error", "warn"):
            continue
        sub_i, des_i = cols
        rows.append(
            ScanRow(
                cell=parts[0],
                has_subckt=bool(ln.text[sub_i:des_i].strip()),
                design_exists=bool(ln.text[des_i:].strip()),
            )
        )
    return rows


def _design_row(text: str, cols: dict[str, int]) -> DesignRow:
    starts = sorted(cols.values())

    def cell(name: str) -> str:
        i = cols[name]
        nxt = [x for x in starts if x > i]
        return text[i : nxt[0] if nxt else len(text)].strip()

    def split(value: str) -> list[str]:
        return [t.strip() for t in value.split(",") if t.strip() and t.strip() != "-"]

    join = split(cell("join")) if "join" in cols else None
    sub = split(cell("substrate")) if "substrate" in cols else None
    return DesignRow(
        text[: cols["kind"]].strip(), cell("kind"), split(cell("terminals")), join, sub
    )


def parse_designs(reply: CommandReply) -> dict[str, DesignRow]:
    """``ls designs``: ``design  kind  terminals  [must-join]  cells`` (comma-separated lists).

    The ``must-join`` column (``join_pins`` on older editors) is read when the editor lists it (None
    otherwise: the pins joined inside an abstract cell are then unknown).
    """
    out: dict[str, DesignRow] = {}
    cols: dict[str, int] | None = None
    for ln in reply.lines:
        if ln.kind == "in":
            continue
        if cols is None:
            if ln.text.startswith("design"):
                found = {
                    "kind": ln.text.find("kind"),
                    "terminals": ln.text.find("terminals"),
                    # the editor's column is "must-join"; older ones list "join_pins"
                    "join": max(ln.text.find("must-join"), ln.text.find("join_pins")),
                    "substrate": ln.text.find("substrate"),
                    "cells": ln.text.find("cells"),
                }
                if found["kind"] >= 0 and found["terminals"] >= 0 and found["cells"] >= 0:
                    cols = {n: i for n, i in found.items() if i >= 0}
            continue
        if not ln.text.strip():
            continue
        row = _design_row(ln.text, cols)
        out[row.name] = row
    return out


_JOINED = re.compile(r"^(?P<name>\S+): (?P<pin>[^\s:]+): (?P<what>.*joined inside the cell.*)$")
_UNJOINED = re.compile(
    r"Abstract cell \((?P<name>[^)]+)\): join_pins (?P<pin>[^:]+): "
    r"(?P<what>.*could not be joined.*)"
)


@dataclass
class JoinReport:
    """Per abstract cell: pins joined inside the cell, and pins it could not join (with why)."""

    joined: dict[str, list[str]] = field(default_factory=dict)
    failed: dict[str, dict[str, str]] = field(default_factory=dict)
    matched: set[str] = field(default_factory=set)  # reply lines that were join reports


def parse_join_report(reply: CommandReply) -> JoinReport:
    """The per-pin lines ``abstract import`` / ``abstract bind --must-join`` answer."""
    rep = JoinReport()
    for ln in reply.lines:
        if ln.kind == "in":
            continue
        if m := _UNJOINED.search(ln.text):
            rep.failed.setdefault(m["name"], {})[m["pin"].strip()] = m["what"].strip()
            rep.matched.add(ln.text)
        elif m := _JOINED.match(ln.text):
            rep.joined.setdefault(m["name"], []).append(m["pin"])
            rep.matched.add(ln.text)
    return rep


_NOT_IMPORTED = re.compile(r"(?P<n>\d+) cell\(s\) not imported:\s*(?P<cells>.+)$")


def parse_import_failures(reply: CommandReply) -> list[str]:
    """Cells ``abstract import`` reports as not imported (``N cell(s) not imported: X, Y``).

    Skipped cells (the design exists) are warnings and not listed here.
    """
    for ln in reversed(reply.lines):
        if ln.kind != "in" and (m := _NOT_IMPORTED.search(ln.text.strip())):
            return [c.strip() for c in m["cells"].split(",") if c.strip()]
    return []
