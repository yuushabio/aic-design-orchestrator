"""Planning ``abstract.import`` calls for the headless worker (no I/O to the worker).

The worker names an abstract cell after the subcircuit of the same name: a netlist instance of
the subcircuit ``X`` becomes the abstract cell ``X``. An `AbstractBlock` whose GDS cell has
another name than its subcircuit gets a renamed copy of the GDS here. The worker has no replace
or remove op in older workers: importing a name twice is an error, so a plan skips the abstracts
the session already holds with the same content (`fingerprint`) and reports the ones it holds
with other content (the caller releases them, or restarts the worker when it cannot).

A block's `substrate_nodes` go to `abstract.import substrate_nodes` (the caller passes blocks
with them only when the worker's `describe` lists that argument).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aicdo.backends.aicl.client import AbstractError
from aicdo.backends.aicl.gdsrename import rename_cells
from aicdo.ir.abstract import AbstractBlock

__all__ = ["ImportCall", "ImportPlan", "fingerprint", "plan_imports"]


@dataclass
class ImportCall:
    """One ``abstract.import`` request and the abstracts (name -> fingerprint) it brings in."""

    args: dict[str, Any]
    fingerprints: dict[str, str] = field(default_factory=dict)


@dataclass
class ImportPlan:
    calls: list[ImportCall] = field(default_factory=list)
    #: abstracts the session already holds with the same content
    reused: list[str] = field(default_factory=list)
    #: abstracts the session holds with other content (name -> why)
    conflicts: dict[str, str] = field(default_factory=dict)

    @property
    def names(self) -> list[str]:
        return [*self.reused, *(n for c in self.calls for n in c.fingerprints)]


def fingerprint(block: AbstractBlock, join: list[str]) -> str:
    """A hash of everything that makes the abstract what it is."""
    h = hashlib.sha1(usedforsecurity=False)
    for path in (block.gds_path, block.netlist_path):
        h.update(Path(path).expanduser().read_bytes() if path else b"-")
    h.update(
        repr(
            (
                block.cell,
                block.subckt_name,
                sorted(block.ports.items()),
                sorted(join),
                sorted(block.substrate_nodes),
            )
        ).encode()
    )
    return h.hexdigest()[:16]


def _check(block: AbstractBlock) -> tuple[Path, Path]:
    if block.gds_path is None:
        raise AbstractError(
            f"abstract {block.cell!r}: design {block.from_design!r} was not resolved to a GDS "
            "(give gds_path, or run it through a stage)"
        )
    gds = Path(block.gds_path).expanduser()
    nl = Path(block.netlist_path).expanduser() if block.netlist_path else None
    for what, f in (("GDS", gds), ("netlist", nl)):
        if f is not None and not f.is_file():
            raise AbstractError(f"abstract {block.cell!r}: {what} file {str(f)!r} not found")
    if nl is None:
        raise AbstractError(
            f"abstract {block.cell!r}: the headless worker binds an abstract to the subcircuit "
            "of the same name and needs its netlist (netlist_path)"
        )
    return gds, nl


def plan_imports(
    blocks: list[AbstractBlock],
    joins: Mapping[str, list[str]],
    work: Path,
    held: Mapping[str, str] | None = None,
) -> ImportPlan:
    """The ``abstract.import`` calls for ``blocks``.

    ``joins`` maps an abstract name (its subcircuit name) to the pins to strap with
    ``join_pins``; ``held`` is what the session already has (name -> fingerprint).
    Raises `AbstractError` for an unresolved block, a missing file, or one name declared twice
    differently.
    """
    held = held or {}
    plan = ImportPlan()
    seen: dict[str, str] = {}
    groups: dict[tuple[Path, Path], list[tuple[AbstractBlock, str]]] = {}
    for b in blocks:
        gds, nl = _check(b)
        name = b.subckt_name
        fp = fingerprint(b, list(joins.get(name, [])))
        if name in seen:
            if seen[name] != fp:
                raise AbstractError(f"abstract {name!r} is declared twice differently")
            continue
        seen[name] = fp
        if name in held:
            if held[name] == fp:
                plan.reused.append(name)
            else:
                plan.conflicts[name] = (
                    "the session holds an abstract of that name with other content"
                )
            continue
        groups.setdefault((gds.resolve(), nl.resolve()), []).append((b, fp))
    renamed: dict[Path, Path] = {}
    for (gds, nl), items in groups.items():
        rename = {b.cell: b.subckt_name for b, _ in items if b.cell != b.subckt_name}
        use = gds
        if rename:
            safe = re.sub(r"[^A-Za-z0-9_.-]", "_", gds.stem)[:60]
            use = renamed.get(gds) or work / "abstract_gds" / f"{safe}_renamed.gds"
            use.parent.mkdir(parents=True, exist_ok=True)
            use.write_bytes(rename_cells(gds.read_bytes(), rename))
            renamed[gds] = use
        names = [b.subckt_name for b, _ in items]
        args: dict[str, Any] = {"gds": str(use), "cells": names, "netlist": str(nl)}
        pin_map = {b.subckt_name: dict(b.ports) for b, _ in items if b.ports}
        if pin_map:
            args["pin_map"] = pin_map
        join = {n: list(joins[n]) for n in names if joins.get(n)}
        if join:
            args["join_pins"] = join
        sub = {b.subckt_name: list(b.substrate_nodes) for b, _ in items if b.substrate_nodes}
        if sub:
            args["substrate_nodes"] = sub
        plan.calls.append(ImportCall(args, {b.subckt_name: fp for b, fp in items}))
    return plan
