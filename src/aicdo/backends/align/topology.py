"""ALIGN's ``1_topology`` stage as a constraint finder (shared by the op and the plugin)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from aicdo.backends.align import constraints as cmap
from aicdo.ir.cellspec import Constraints
from aicdo.ir.netlist import Netlist, header_ports, parse_spice


class TopologyError(Exception):
    pass


def wrap_flat(text: str, top: str) -> tuple[str, str | None]:
    """A flat netlist (devices at the file root, e.g. xschem's commented ``**.subckt``) as a real
    ``.subckt top ...``: ALIGN only lays out a subcircuit. Returns (text, note); a netlist that
    already defines ``top``, or has no root devices, is returned unchanged with note None.

    Ports: the commented ``**.subckt`` line, else the ``*.ipin/*.opin/*.iopin`` comments, else every
    net of the root devices. `.subckt` blocks and control lines stay outside, `.end` stays last."""
    try:
        parsed = parse_spice(text)
    except Exception:
        return text, None
    if parsed.find_subckt(top) is not None or not parsed.devices:
        return text, None
    _, ports = header_ports(text)
    if not ports:
        seen: dict[str, None] = {}
        for d in parsed.devices:
            for t in d.terminals:
                seen.setdefault(t, None)
        ports = list(seen)
    inside: list[str] = []
    outside: list[str] = []
    has_end = False
    depth = 0
    last = ""
    for raw in text.splitlines():
        s = raw.strip()
        low = s.lower()
        if low.startswith(".subckt"):
            depth += 1
            outside.append(raw)
            continue
        if depth:
            outside.append(raw)
            if low.startswith(".ends"):
                depth -= 1
            continue
        if not s or s.startswith("*"):
            outside.append(raw)
            last = ""
        elif s.startswith("+"):
            (inside if last == "in" else outside).append(raw)
        elif s.startswith("."):
            if low == ".end" or low.startswith(".end "):
                has_end = True
                continue
            outside.append(raw)
            last = "out"
        else:
            inside.append(raw)
            last = "in"
    body = [*outside, f".subckt {top} {' '.join(ports)}", *inside, f".ends {top}"]
    if has_end:
        body.append(".end")
    note = f"flat netlist (no .subckt): wrapped as .subckt {top} {' '.join(ports)} for ALIGN"
    return "\n".join(body) + "\n", note


def pick_top(nl: Netlist, top: str | None, name: str | None = None) -> str:
    """The subckt to analyse: ``top``, else ``name``, else the only subckt (or the root)."""
    if top:
        return top
    if nl.name:
        return nl.name
    if name and nl.find_subckt(name) is not None:
        return name
    if len(nl.subckts) == 1:
        return nl.subckts[0].name
    raise TopologyError("cannot tell which subckt to analyse; give `top`")


def top_netlist(text: str, top: str) -> Netlist | None:
    try:
        parsed = parse_spice(text)
    except Exception:
        return None
    return parsed if parsed.name.lower() == top.lower() else parsed.find_subckt(top)


def stage_inputs(
    base: Path,
    text: str,
    top: str,
    opts: dict[str, object] | None = None,
    constraints: Constraints | None = None,
    aliases: dict[str, str] | None = None,
) -> tuple[Path, Path]:
    """Write ``base/netlist/<top>.sp`` and its const.json; return (netlist_dir, work).

    The const.json holds the supply ports plus the given `constraints` (symmetry pairs, matching
    groups, ...; device names are upper-cased as in ALIGN's netlist reader)."""
    opts = opts or {}
    netlist_dir, work = base / "netlist", base / "work"
    shutil.rmtree(base, ignore_errors=True)
    for d in (netlist_dir, work):
        d.mkdir(parents=True, exist_ok=True)
    (netlist_dir / f"{top}.sp").write_text(text)
    consts = cmap.translate(
        constraints or Constraints(),
        top_netlist(text, top),
        opts.get("power_ports"),
        opts.get("ground_ports"),
        aliases,
    )
    for stem in {top, top.lower()}:
        (netlist_dir / f"{stem}.const.json").write_text(json.dumps(consts, indent=2))
    return netlist_dir, work


def topology_argv(binary: str, netlist_dir: Path, pdk_dir: Path, top: str, work: Path) -> list[str]:
    return [
        binary, str(netlist_dir), "-p", str(pdk_dir), "-s", top, "-w", str(work),
        "-f", str(netlist_dir / f"{top}.sp"), "--flow_stop", "1_topology",
    ]  # fmt: skip


def read_topology(work: Path, top: str, text: str) -> tuple[Constraints, Path | None]:
    """Parse ``work/1_topology/<top>.const.json`` into aicdo constraints."""
    path = cmap.find_const_json(work / "1_topology", top)
    if path is None:
        return Constraints(), None
    return cmap.read_const_json(path, top_netlist(text, top)), path
