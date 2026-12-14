"""Split pin labels that name one net but sit on separate pieces of metal.

BAG cells tie same-named supply pins by label only: the VDD rail and the VDD tap wires carry the
label ``VDD`` and nothing joins their metal inside the cell. ``abstract import`` makes one terminal
per label name, so the router takes that terminal as connected, lands on one piece and leaves the
others open. The editor can join such pieces itself (``--must-join``, ``pin_join = must_join``);
``join_candidates`` finds the names for it. The workaround here is the fallback (``pin_join =
relabel``, a pin the editor cannot join, an editor without the option); it works on aicdo's
copies, the source files are never touched:

1. KLayout (the batch script ``layout.pin_pieces``) finds the connectivity of each cell on the
   PDK's routing layers and vias and lists the label names that sit on more than one piece.
2. The labels of every piece but the primary one (the piece with a label on the topmost metal)
   become ``NAME__1``, ``NAME__2``, ... in a copy of the GDS.
3. The cell's subcircuit gains the ports ``NAME__k``. A hierarchical subcircuit is flattened to
   leaf devices first with parameters evaluated, whatever ``flatten_abstract_netlists`` says:
   the bulk terminals to be moved sit inside the child subcircuits (live check with aicl
   f60715b1: unflattened, the split cell's hierarchical LVS mismatches). The bulk (4th)
   terminal of a MOS device on ``NAME`` moves to ``NAME__1``: the tap wires are what contact
   the well or substrate.
4. Every instance of the cell in the top netlist gets ``NAME__k`` connected to the same net as
   ``NAME``, so the router sees several pins on that net and joins them.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from aicdo.backends.klayout.scripts import PIN_PIECES_OP, build_script, script_params
from aicdo.core.runner import run_tool
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.flatten import FlattenError, flatten, library
from aicdo.ir.netlist import Netlist, parse_spice, write_spice
from aicdo.ir.physical import Tech

SUFFIX = "__"


class SplitError(Exception):
    """The analysis could not run (the abstracts are then used as they are)."""


@dataclass
class PinSplit:
    """One label name with its pieces: ``labels[0]`` is the primary piece (keeps the name)."""

    name: str
    labels: list[str]
    #: Where the labels sit, per piece: ``[{"layer", "x", "y"}, ...]`` (um).
    where: list[list[dict[str, object]]] = field(default_factory=list)

    @property
    def message(self) -> str:
        return f"split {self.name} into {len(self.labels)} pins ({', '.join(self.labels)})"


@dataclass
class BlockSplit:
    """What was split for one abstract block (keyed by its subcircuit)."""

    subckt: str
    pins: list[PinSplit]
    #: The subcircuit's ports before and after, and per original port the added ports.
    ports: list[str] = field(default_factory=list)
    extra: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class SplitOutcome:
    """The blocks to use (copies pointing at the split files), notes, and what was split."""

    blocks: list[AbstractBlock]
    messages: list[str] = field(default_factory=list)
    splits: dict[str, BlockSplit] = field(default_factory=dict)  # by design name

    @property
    def active(self) -> bool:
        return bool(self.splits)


# ------------------------------------------------------------------ KLayout analysis


def connectivity(tech: Tech) -> tuple[list[list[object]], list[list[object]]]:
    """``(layers, vias)`` in the form the batch script reads from the tech."""
    layers: list[list[object]] = [
        [lay.name, lay.gds_layer, lay.gds_datatype] for lay in tech.layers
    ]
    vias: list[list[object]] = [[v.lower, v.upper, v.gds_layer, v.gds_datatype] for v in tech.vias]
    return layers, vias


async def find_pieces(
    gds: Path,
    cells: list[str],
    tech: Tech,
    work: Path,
    binary: str,
    rename: Mapping[str, list[str]] | None = None,
    out_gds: Path | None = None,
) -> dict[str, list[PinSplit] | None]:
    """Label names with several pieces per cell (``None`` for a cell missing in the GDS).

    With ``rename`` ({cell: label names}) and ``out_gds``, the labels of the extra pieces of those
    names are renamed in a copy written to ``out_gds`` (the cells are flattened there).
    """
    work.mkdir(parents=True, exist_ok=True)
    layers, vias = connectivity(tech)
    key = hashlib.sha1(f"{gds}:{out_gds}".encode()).hexdigest()[:8]
    script, pfile, rfile = work / f"pieces_{key}.py", work / f"p_{key}.json", work / f"r_{key}.json"
    script.write_text(build_script(PIN_PIECES_OP))
    pfile.write_text(
        json.dumps(
            script_params(
                PIN_PIECES_OP,
                gds_path=str(gds),
                cells=cells,
                layers=layers,
                vias=vias,
                out_path=str(out_gds) if out_gds and rename else None,
                rename=dict(rename) if rename else None,
            )
        )
    )
    rfile.unlink(missing_ok=True)
    argv = [binary, "-b", "-nc", "-zz", "-r", str(script)]
    argv += ["-rd", f"params={pfile}", "-rd", f"result={rfile}"]
    res = await run_tool(argv, cwd=work, timeout=300, log_path=work / f"pieces_{key}.log")
    data: dict[str, object] = {}
    if rfile.is_file():
        try:
            data = json.loads(rfile.read_text())
        except ValueError:
            data = {}
    if not (res.ok and data.get("ok")):
        why = data.get("error") or res.error or f"exit code {res.returncode}"
        raise SplitError(f"KLayout pin analysis failed: {why}")
    out: dict[str, list[PinSplit] | None] = {}
    raw = data.get("cells") or {}
    assert isinstance(raw, dict)
    for cell, pins in raw.items():
        if pins is None:
            out[cell] = None
            continue
        out[cell] = [
            PinSplit(
                name=name,
                labels=[p["label"] for p in pieces],
                where=[p["labels"] for p in pieces],
            )
            for name, pieces in pins.items()
        ]
    return out


# ------------------------------------------------------------------ netlist rewrite


def _subckt_span(lines: list[str], name: str) -> tuple[int, int] | None:
    """Line range ``[start, end)`` of ``.subckt NAME`` .. its ``.ends`` (continuations included)."""
    head = re.compile(rf"^\s*\.subckt\s+{re.escape(name)}(\s|$)", re.I)
    for i, ln in enumerate(lines):
        if head.match(ln):
            depth = 0
            for j in range(i, len(lines)):
                low = lines[j].strip().lower()
                if low.startswith(".subckt"):
                    depth += 1
                elif low.startswith(".ends"):
                    depth -= 1
                    if depth == 0:
                        return i, j + 1
            return i, len(lines)
    return None


def port_names(text: str, subckt: str) -> list[str] | None:
    """Ports of ``subckt`` in ``text`` (None when it is not there)."""
    sub = library(text).get(subckt.lower())
    return list(sub.ports) if sub is not None else None


def rewrite_subckt(
    text: str,
    subckt: str,
    extra: Mapping[str, list[str]],
    bulk: bool = True,
) -> str | None:
    """``text`` with ``subckt`` given the ports in ``extra`` ({port: [added ports]}).

    A subcircuit that instances other subcircuits is flattened to leaf devices (parameters
    evaluated) and replaces the original. With ``bulk``, the bulk terminal of each MOS device that
    sits on a split port moves to its first added port. Returns None when ``subckt`` is missing or
    cannot be flattened.
    """
    lines = text.split("\n")
    span = _subckt_span(lines, subckt)
    subs = library(text)
    sub = subs.get(subckt.lower())
    if span is None or sub is None:
        return None
    if any(d.model and d.model.lower() in subs for d in sub.devices):
        try:
            sub = flatten(subs, sub.name)
        except FlattenError:
            return None
    else:
        sub = sub.model_copy(deep=True)
    have = set(sub.ports)
    added = [p for port in sub.ports if port in extra for p in extra[port] if p not in have]
    sub.ports = [*sub.ports, *added]
    if bulk:
        for d in sub.devices:
            if d.kind == "M" and len(d.terminals) >= 4 and d.terminals[3] in extra:
                d.terminals[3] = extra[d.terminals[3]][0]
    block = write_spice(sub).rstrip("\n").split("\n")
    return "\n".join([*lines[: span[0]], *block, *lines[span[1] :]])


_TOK = re.compile(r"(?:[^\s'{]|'[^']*'|\{[^}]*\})+")


def _logical(text: str) -> list[str]:
    out: list[str] = []
    for raw in text.split("\n"):
        if raw.lstrip().startswith("+") and out:
            out[-1] += " " + raw.lstrip()[1:].strip()
        else:
            out.append(raw)
    return out


def rewrite_instances(
    text: str, subckt: str, ports: list[str], extra: Mapping[str, list[str]]
) -> tuple[str, int]:
    """Connect the added ports of ``subckt`` instances in ``text`` to the net of their base port.

    ``ports`` are the subcircuit's original ports and ``extra`` {port: [added ports]}, in the order
    the ports were added. Returns the new text and the number of instances rewritten.
    """
    added = [p for port in ports if port in extra for p in extra[port]]
    base = {p: port for port in ports for p in extra.get(port, [])}
    out: list[str] = []
    n = 0
    for ln in _logical(text):
        s = ln.strip()
        if not s or s[0] not in "xX":
            out.append(ln)
            continue
        toks = _TOK.findall(s)
        idx = max((i for i, t in enumerate(toks) if i > 0 and "=" not in t), default=0)
        if idx < 2 or toks[idx].lower() != subckt.lower():
            out.append(ln)
            continue
        slash = idx - 1 if toks[idx - 1] == "/" else idx
        nodes = toks[1:slash]
        if len(nodes) != len(ports):
            out.append(ln)  # not this subcircuit's shape: leave it
            continue
        net = dict(zip(ports, nodes, strict=True))
        toks[slash:slash] = [net[base[p]] for p in added]
        out.append(" ".join(toks))
        n += 1
    return "\n".join(out), n


# ------------------------------------------------------------------ orchestration


def _port_of(b: AbstractBlock, pin: str) -> str:
    """The subcircuit port for the GDS pin ``pin`` (``ports`` maps port -> pin)."""
    for port, p in b.ports.items():
        if p == pin:
            return port
    return pin


def _pin_of(b: AbstractBlock, port: str) -> str:
    return b.ports.get(port, port)


def _fname(path: Path, tag: str) -> str:
    h = hashlib.sha1(str(path.resolve()).encode()).hexdigest()[:6]
    return f"{path.stem}_{h}_{tag}{path.suffix}"


async def join_candidates(
    blocks: list[AbstractBlock], tech: Tech, work: Path, binary: str
) -> dict[str, list[str]]:
    """Per design name, the pin labels that sit on several pieces of metal (``--must-join``).

    Only the analysis: nothing is renamed or rewritten. Raises ``SplitError`` when KLayout cannot
    analyse a file.
    """
    out: dict[str, list[str]] = {}
    by_gds: dict[Path, list[AbstractBlock]] = {}
    for b in blocks:
        if b.gds_path is not None:
            by_gds.setdefault(Path(b.gds_path).expanduser(), []).append(b)
    for gds, group in by_gds.items():
        if not gds.is_file() or gds.suffix.lower() not in (".gds", ".gdsii"):
            continue
        pieces = await find_pieces(gds, sorted({b.cell for b in group}), tech, work, binary)
        for b in group:
            if pins := pieces.get(b.cell):
                out[b.design_name] = [p.name for p in pins]
    return out


async def split_blocks(
    blocks: list[AbstractBlock],
    tech: Tech,
    work: Path,
    binary: str,
    only: Mapping[str, list[str]] | None = None,
) -> SplitOutcome:
    """Analyse ``blocks`` and write the split GDS / netlist copies under ``work``.

    With ``only`` ({design name: pin labels}) just those blocks and pins are split.

    The returned blocks point at the copies for the files that changed; blocks without a split
    are returned as they were. Raises ``SplitError`` when KLayout cannot analyse a file.
    """
    out = SplitOutcome(blocks=list(blocks))
    by_gds: dict[Path, list[AbstractBlock]] = {}
    for b in blocks:
        if b.gds_path is not None:
            by_gds.setdefault(Path(b.gds_path).expanduser(), []).append(b)
    new_gds: dict[Path, Path] = {}
    texts: dict[Path, str] = {}  # netlist path -> rewritten text
    found: dict[str, tuple[AbstractBlock, list[PinSplit]]] = {}
    for gds, group in by_gds.items():
        if not gds.is_file() or gds.suffix.lower() not in (".gds", ".gdsii"):
            continue
        cells = sorted({b.cell for b in group})
        pieces = await find_pieces(gds, cells, tech, work, binary)
        todo: dict[str, list[str]] = {}
        for b in group:
            pins = pieces.get(b.cell)
            if not pins:
                continue
            if only is not None:
                pins = [p for p in pins if p.name in only.get(b.design_name, [])]
            keep = _usable_pins(b, pins, out.messages) if pins else []
            if keep:
                found[b.design_name] = (b, keep)
                todo[b.cell] = [p.name for p in keep]
        if todo:
            dest = work / _fname(gds, "split")
            await find_pieces(gds, sorted(todo), tech, work, binary, rename=todo, out_gds=dest)
            new_gds[gds] = dest
    for design, (b, pins) in found.items():
        split = _rewrite_netlist(b, pins, texts, out.messages)
        if split is None:
            new_gds.pop(Path(b.gds_path or "").expanduser(), None)
            continue
        out.splits[design] = split
        for p in pins:
            out.messages.append(f"abstract {b.cell}: {p.message}")
    if not out.splits:
        return out
    new_nl: dict[Path, Path] = {}
    for nl, text in texts.items():
        dest = work / _fname(nl, "split")
        dest.write_text(text)
        new_nl[nl] = dest
    result: list[AbstractBlock] = []
    for b in blocks:
        upd: dict[str, object] = {}
        gp = Path(b.gds_path).expanduser() if b.gds_path else None
        npth = Path(b.netlist_path).expanduser() if b.netlist_path else None
        if gp in new_gds and any(s.subckt == b.subckt_name for s in out.splits.values()):
            upd["gds_path"] = str(new_gds[gp])
        elif gp in new_gds:
            upd["gds_path"] = str(new_gds[gp])  # same GDS file: one group, one scan/import
        if npth in new_nl:
            upd["netlist_path"] = str(new_nl[npth])
        sp = out.splits.get(b.design_name)
        if sp is not None:
            ports = dict(b.ports)
            for port, adds in sp.extra.items():
                pin = _pin_of(b, port)
                for k, added in enumerate(adds, 1):
                    if added != f"{pin}{SUFFIX}{k}":
                        ports[added] = f"{pin}{SUFFIX}{k}"
            if ports != b.ports:
                upd["ports"] = ports
        result.append(b.model_copy(update=upd) if upd else b)
    out.blocks = result
    return out


def _usable_pins(b: AbstractBlock, pins: list[PinSplit], messages: list[str]) -> list[PinSplit]:
    """The split pins that are ports of the block's subcircuit (the rest are only noted)."""
    if not b.netlist_path:
        messages.append(
            f"warning: abstract {b.cell}: pins {', '.join(p.name for p in pins)} sit on several "
            "pieces but no netlist was given, so they are not split"
        )
        return []
    try:
        text = Path(b.netlist_path).expanduser().read_text(errors="replace")
    except OSError:
        return []
    ports = port_names(text, b.subckt_name)
    if ports is None:
        return []
    keep = [p for p in pins if _port_of(b, p.name) in ports]
    for p in pins:
        if p not in keep:
            messages.append(
                f"warning: abstract {b.cell}: pin {p.name} sits on {len(p.labels)} pieces but is "
                "no port of the subcircuit, so it is not split"
            )
    return keep


def _rewrite_netlist(
    b: AbstractBlock,
    pins: list[PinSplit],
    texts: dict[Path, str],
    messages: list[str],
) -> BlockSplit | None:
    assert b.netlist_path
    path = Path(b.netlist_path).expanduser()
    text = texts.get(path) or path.read_text(errors="replace")
    ports = port_names(text, b.subckt_name) or []
    extra = {
        _port_of(b, p.name): [f"{_port_of(b, p.name)}{lab[len(p.name) :]}" for lab in p.labels[1:]]
        for p in pins
    }
    new = rewrite_subckt(text, b.subckt_name, extra)
    if new is None:
        messages.append(
            f"warning: abstract {b.cell}: subcircuit {b.subckt_name} could not be rewritten "
            "for the split pins, so its pins are not split"
        )
        return None
    texts[path] = new
    return BlockSplit(subckt=b.subckt_name, pins=pins, ports=ports, extra=extra)


def rewrite_top(
    text: str, outcome: SplitOutcome, blocks: list[AbstractBlock] | None = None
) -> tuple[str, int]:
    """The top netlist with the added ports of every split cell connected (and the count)."""
    total = 0
    for sp in outcome.splits.values():
        text, n = rewrite_instances(text, sp.subckt, sp.ports, sp.extra)
        total += n
    return text, total


def is_nested(text: str, subckt: str) -> bool:
    """Whether ``subckt`` in ``text`` instances other subcircuits of ``text``."""
    subs = library(text)
    sub = subs.get(subckt.lower())
    return sub is not None and any(d.model and d.model.lower() in subs for d in sub.devices)


def flatten_nested(
    blocks: list[AbstractBlock], work: Path
) -> tuple[list[AbstractBlock], list[str]]:
    """Blocks whose netlist subcircuit instances other subcircuits, pointing at flattened copies.

    Fallback for editors older than aicl 7acff64b, whose abstract reference was only the named
    ``.subckt`` block (the subcircuits it instances were not copied in, so the hierarchical LVS
    mismatched); aicl 7acff64b+ copies child subcircuits transitively.
    A flat subcircuit is left byte-identical (its block and file are returned as they were).
    The source files are never touched.
    """
    texts: dict[Path, str] = {}
    msgs: list[str] = []
    for b in blocks:
        if not b.netlist_path:
            continue
        path = Path(b.netlist_path).expanduser()
        try:
            text = texts.get(path) or path.read_text(errors="replace")
            if not is_nested(text, b.subckt_name):
                continue
        except (OSError, ValueError):
            continue
        new = rewrite_subckt(text, b.subckt_name, {})
        if new is None:
            msgs.append(
                f"warning: abstract {b.cell}: subcircuit {b.subckt_name} instances other "
                "subcircuits and could not be flattened (aicl workaround)"
            )
            continue
        texts[path] = new
        msgs.append(f"abstract {b.cell}: flattened nested subckts (aicl workaround)")
    if not texts:
        return blocks, msgs
    work.mkdir(parents=True, exist_ok=True)
    copies: dict[Path, str] = {}
    for path, text in texts.items():
        dest = work / _fname(path, "flat")
        dest.write_text(text)
        copies[path] = str(dest)
    out = [
        b.model_copy(update={"netlist_path": copies[Path(b.netlist_path).expanduser()]})
        if b.netlist_path and Path(b.netlist_path).expanduser() in copies
        else b
        for b in blocks
    ]
    return out, msgs


def klayout_binary(settings: Mapping[str, object]) -> str | None:
    """The KLayout executable (setting ``klayout`` of the AICL backend, else the PATH)."""
    name = str(settings.get("klayout") or "klayout")
    return shutil.which(name)


__all__ = [
    "BlockSplit",
    "Netlist",
    "PinSplit",
    "SplitError",
    "SplitOutcome",
    "connectivity",
    "join_candidates",
    "flatten_nested",
    "find_pieces",
    "is_nested",
    "klayout_binary",
    "parse_spice",
    "port_names",
    "rewrite_instances",
    "rewrite_subckt",
    "rewrite_top",
    "split_blocks",
]
