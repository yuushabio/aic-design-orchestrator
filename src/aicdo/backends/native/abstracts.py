"""Abstract blocks for the native engine: layouts made elsewhere, placed and routed as one cell.

An `AbstractBlock` is a GDS cell with pin labels plus the netlist of the subcircuit it stands for.
The native engine reads it like any other generator's cell (compare `backends/bag/devices.py`):

- the cell is flattened (tool-free, `ir.gdsread`) and re-written with its lower-left corner (plus
  a halo, so abutting blocks keep the spacing rules) at the origin, as one cell of ``devices.gds``;
- its pins are the labelled shapes on the tech's routing layers (label datatype, as every aicdo
  producer writes them); a subcircuit port whose name differs from its GDS label goes through
  `AbstractBlock.ports`;
- every other shape on a routing layer is an obstruction;
- the box is the bounding box of the drawn shapes (the cell boundary layer included).

Every problem is an `AbstractError` that names the abstract: no GDS cell or pin, a GDS in another
database unit than the tech, a netlist that does not define the subcircuit, a port count that does
not match the instance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aicdo.backends.native.devices import DeviceError
from aicdo.ir import gdsread
from aicdo.ir.abstract import AbstractBlock
from aicdo.ir.flatten import library
from aicdo.ir.gdslib import GdsLibError
from aicdo.ir.netlist import Device, Netlist
from aicdo.ir.physical import Tech

#: Prefix of the block key / GDS cell name an abstract gets in ``devices.gds``.
BLOCK_PREFIX = "abs_"


class AbstractError(DeviceError):
    """An abstract block cannot be used (a message for the user)."""


@dataclass
class LoadedAbstract:
    """One abstract block ready for the placement problem."""

    block: AbstractBlock
    key: str  # block key and GDS cell name in devices.gds
    subckt: Netlist
    netlist_text: str  # the text that defines the subcircuit (for the LVS netlist)
    #: subcircuit port -> GDS pin label (the pin name of the block)
    pin_of_port: dict[str, str]
    #: dict for `devices.build_problem` (width, height, cell, pins, obstructions)
    geometry: dict[str, Any]
    gds_file: Path
    messages: list[str] = field(default_factory=list)


def _rect(e: gdsread.Element) -> tuple[int, int, int, int]:
    return e.bbox()


def _read_text(path: str | None, what: str, name: str) -> str | None:
    if not path:
        return None
    f = Path(path).expanduser()
    if not f.is_file():
        raise AbstractError(f"abstract {name!r}: {what} file {str(f)!r} not found")
    return f.read_text(errors="replace")


def find_subckt(block: AbstractBlock, text: str | None, top_text: str) -> tuple[Netlist, str]:
    """The subcircuit of `block` and the text that defines it: its own netlist file first, else
    the top netlist (a subcircuit defined next to the top)."""
    name = block.subckt_name
    for src in (text, top_text):
        if not src:
            continue
        sub = library(src).get(name.lower())
        if sub is not None:
            return sub, src
    where = "its netlist file" if text else "no netlist file was given and the top netlist"
    raise AbstractError(
        f"abstract {block.cell!r}: subcircuit {name!r} is not defined in {where} "
        "(give netlist_path, or subckt when the subcircuit is named differently)"
    )


def halo_for(tech: Tech, override_um: float | None = None) -> tuple[int, str | None]:
    """`(halo in dbu, warning)`: the free space added around the shapes of an abstract.

    Half the PDK's well spacing (`Tech.well_spacing`), so two abutting blocks keep the whole rule.
    `override_um` (option `abstract_halo`) wins. A PDK that gives no well spacing falls back to
    half of the largest spacing of its routing layers, with a warning; a tech with neither is an
    error (nothing is guessed)."""
    if override_um is not None:
        return round(override_um * tech.dbu_per_um), None
    if tech.well_spacing:
        return round(tech.well_spacing / 2), None
    spacings = [lay.spacing for lay in tech.layers if lay.spacing]
    if not spacings:
        raise AbstractError(
            f"the PDK {tech.name} has no well spacing and no layer spacing: give "
            "option abstract_halo (um)"
        )
    halo = round(max(spacings) / 2)
    return halo, (
        f"warning: the PDK {tech.name} gives no well spacing: abstract blocks get a halo of "
        f"{halo / tech.dbu_per_um:g} um (half the largest routing-layer spacing); set option "
        "abstract_halo (um) for the real well and implant rules"
    )


def load_abstract(
    block: AbstractBlock, tech: Tech, top_text: str, out_dir: Path, halo: int
) -> LoadedAbstract:
    """Read `block`'s GDS and netlist; write its normalised flat cell into `out_dir`."""
    name = block.cell
    if block.gds_path is None:
        raise AbstractError(
            f"abstract {name!r}: design {block.from_design!r} was not resolved to a GDS "
            "(give gds_path, or run it through a stage)"
        )
    gds_file = Path(block.gds_path).expanduser()
    if not gds_file.is_file():
        raise AbstractError(f"abstract {name!r}: GDS file {str(gds_file)!r} not found")
    sub, sub_text = find_subckt(block, _read_text(block.netlist_path, "netlist", name), top_text)
    msgs: list[str] = []
    if block.substrate_nodes:
        msgs.append(
            f"warning: abstract {name}: substrate_nodes {block.substrate_nodes} is ignored by "
            "the native engine (LVS is flat, the substrate is not bound by name)"
        )
    try:
        gds = gdsread.read_gds(gds_file)
    except GdsLibError as exc:
        raise AbstractError(f"abstract {name!r}: cannot read {gds_file.name}: {exc}") from exc
    if name not in gds.cells:
        raise AbstractError(
            f"abstract {name!r}: {gds_file.name} has no cell {name!r} "
            f"(cells: {', '.join(gds.cells) or 'none'})"
        )
    dbu = gds.dbu_per_um()
    if abs(dbu - tech.dbu_per_um) > 1e-6 * tech.dbu_per_um:
        raise AbstractError(
            f"abstract {name!r}: {gds_file.name} is in {dbu:g} dbu/um but the PDK "
            f"{tech.name} uses {tech.dbu_per_um}: it comes from another PDK or process"
        )
    flat = gdsread.flatten(gds, name)
    label_dt = tech.label_datatype
    purposes = {(lay.gds_layer, label_dt) for lay in tech.layers}
    shapes = [
        e for e in flat
        if e.kind in ("boundary", "path") and (e.layer, e.datatype) not in purposes
    ]  # fmt: skip
    if not shapes:
        raise AbstractError(f"abstract {name!r}: cell {name!r} draws nothing")
    boxes = [_rect(e) for e in shapes]
    x1, y1 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x2, y2 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    dx, dy = halo - x1, halo - y1
    width, height = x2 - x1 + 2 * halo, y2 - y1 + 2 * halo

    pins = _read_pins(name, flat, tech, sub.ports, block.ports, (dx, dy))
    pin_of_port = {p: lbl for p, lbl, _ in pins}
    pin_rects = [(lname, r) for _, _, rows in pins for lname, r in rows]
    obstructions: list[dict[str, Any]] = []
    by_gds = {(lay.gds_layer, lay.gds_datatype): lay.name for lay in tech.layers}
    for e in shapes:
        lname = by_gds.get((e.layer, e.datatype))
        if lname is None:
            continue
        ex1, ey1, ex2, ey2 = _rect(e)
        r = (ex1 + dx, ey1 + dy, ex2 + dx, ey2 + dy)
        if any(
            ln == lname and q[0] <= r[0] and q[1] <= r[1] and r[2] <= q[2] and r[3] <= q[3]
            for ln, q in pin_rects
        ):
            continue  # a piece inside a pin shape is the pin
        obstructions.append({"layer": lname, "x1": r[0], "y1": r[1], "x2": r[2], "y2": r[3]})

    key = BLOCK_PREFIX + block.subckt_name
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{key}.gds"
    try:
        gdsread.write_cell(
            gds.units, gdsread.shifted(flat, dx, dy), out, key, keep_texts=False, drop=purposes
        )
    except (GdsLibError, OSError) as exc:
        raise AbstractError(f"abstract {name!r}: cannot write {out}: {exc}") from exc
    geometry = {
        "width": width, "height": height, "cell": key, "obstructions": obstructions,
        "pins": [
            {
                "name": lbl,
                "shapes": [
                    {"layer": ln, "x1": r[0], "y1": r[1], "x2": r[2], "y2": r[3]}
                    for ln, r in rows
                ],
            }
            for _, lbl, rows in pins
        ],
    }  # fmt: skip
    extra = sorted(
        {t.text for t in flat if t.kind == "text" and (t.layer, t.datatype) in purposes}
        - set(pin_of_port.values())
    )
    if extra:
        msgs.append(
            f"warning: abstract {name}: GDS label(s) {', '.join(extra)} are not ports of "
            f"subcircuit {sub.name}: ignored (their metal is an obstruction)"
        )
    return LoadedAbstract(
        block=block, key=key, subckt=sub, netlist_text=sub_text, pin_of_port=pin_of_port,
        geometry=geometry, gds_file=out, messages=msgs,
    )  # fmt: skip


def _read_pins(
    name: str,
    flat: list[gdsread.Element],
    tech: Tech,
    ports: list[str],
    port_map: dict[str, str],
    shift: tuple[int, int],
) -> list[tuple[str, str, list[tuple[str, tuple[int, int, int, int]]]]]:
    """`(port, GDS label, [(layer name, rect)])` for every subcircuit port, rects shifted.

    A label's shapes: the shapes of its layer on the pin purpose (label datatype, or the layer's
    `pin_datatype`) that hold the label point, else the drawing shapes that hold it."""
    dx, dy = shift
    wanted = {lay.gds_layer: lay for lay in tech.layers}
    texts: dict[str, list[tuple[Any, gdsread.Element]]] = {}
    for t in flat:
        lay = wanted.get(t.layer)
        if (
            t.kind == "text"
            and lay is not None
            and t.datatype in (tech.label_datatype, lay.pin_datatype)
        ):
            texts.setdefault(t.text, []).append((lay, t))
    folded = {k.lower(): k for k in texts}
    extra_ports = [p for p in port_map if p not in ports]
    if extra_ports:
        raise AbstractError(
            f"abstract {name!r}: ports maps {', '.join(extra_ports)}, which are not ports of "
            f"the subcircuit ({', '.join(ports)})"
        )
    out: list[tuple[str, str, list[tuple[str, tuple[int, int, int, int]]]]] = []
    missing: list[str] = []
    unshaped: list[str] = []
    for port in ports:
        label = port_map.get(port, port)
        if label not in texts and label.lower() in folded and label not in port_map.values():
            label = folded[label.lower()]
        if label not in texts:
            missing.append(port if label == port else f"{port} (label {label})")
            continue
        rows: list[tuple[str, tuple[int, int, int, int]]] = []
        for lay, t in texts[label]:
            tx, ty = t.xy[0]
            same = [e for e in flat if e.kind in ("boundary", "path") and e.layer == t.layer]

            def holds(e: gdsread.Element, tx: int = tx, ty: int = ty) -> bool:
                b = _rect(e)
                return b[0] <= tx <= b[2] and b[1] <= ty <= b[3]

            pin_dts = {tech.label_datatype, lay.pin_datatype}
            hit = [e for e in same if e.datatype in pin_dts and holds(e)] or [
                e for e in same if e.datatype == lay.gds_datatype and holds(e)
            ]
            for e in hit:
                b = _rect(e)
                row = (lay.name, (b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy))
                if row not in rows:
                    rows.append(row)
        if not rows:
            unshaped.append(label)
            continue
        out.append((port, label, rows))
    if missing:
        raise AbstractError(
            f"abstract {name!r}: no pin label in the GDS for port(s) {', '.join(missing)} "
            f"(labels on routing layers, datatype {tech.label_datatype}: "
            f"{', '.join(sorted(texts)) or 'none'}); map differing names with `ports`"
        )
    if unshaped:
        raise AbstractError(
            f"abstract {name!r}: pin label(s) {', '.join(unshaped)} sit on no shape of their layer"
        )
    return out


def abstract_instance_pins(inst: Device, loaded: LoadedAbstract) -> dict[str, str]:
    """Block pin -> net of one instance (terminals are in the subcircuit's port order)."""
    ports = loaded.subckt.ports
    terms = [t for t in inst.terminals if t != "/"]
    if len(terms) != len(ports):
        raise AbstractError(
            f"{inst.name}: {len(terms)} node(s) for abstract {loaded.block.cell!r} "
            f"(subcircuit {loaded.subckt.name} has {len(ports)} port(s): {' '.join(ports)})"
        )
    return {loaded.pin_of_port[p]: n for p, n in zip(ports, terms, strict=True)}


def split_devices(circuit: Netlist, names: set[str]) -> tuple[list[Device], list[Device]]:
    """`(abstract instances, other devices)` of a circuit, each in netlist order; `names` are
    the lower-case subcircuit names of the abstract blocks."""
    abs_devs: list[Device] = []
    rest: list[Device] = []
    for d in circuit.devices:
        if d.kind == "X" and d.model and d.model.lower() in names:
            abs_devs.append(d)
        else:
            rest.append(d)
    return abs_devs, rest


def check_abstract_multipliers(abs_devs: list[Device], loaded: dict[str, LoadedAbstract]) -> None:
    """An abstract block is placed as one GDS cell per instance, so ``m > 1`` (written on the
    call, or inherited from an enclosing call by `expand_subckts`) cannot be drawn: error."""
    from aicdo.ir.flatten import eval_param

    for d in abs_devs:
        key = next((k for k in d.params if k.lower() == "m"), None)
        if key is None:
            continue
        v = eval_param(d.params[key], {})
        if isinstance(v, int | float) and not isinstance(v, bool) and v == 1:
            continue
        cell = loaded[(d.model or "").lower()].block.cell
        raise AbstractError(
            f"{d.name}: m={d.params[key]!r} on the abstract block {cell!r} "
            f"(subcircuit {d.model}): an abstract block is placed as one cell per instance; "
            "write one call per copy on the same nets instead of m"
        )


def expand_subckts(circuit: Netlist, top_text: str, keep: frozenset[str]) -> tuple[Netlist, bool]:
    """`circuit` with every instance of a subcircuit the netlist defines expanded, recursively,
    as standard SPICE flattening does: the devices are named by their path (`XN1.XM1`), the
    nets run through the ports, the internal ones are `XN1.net`. Instances of the lower-case
    subcircuit/model names in `keep` (abstract blocks, devices of the engine) stay as they are.
    Returns the circuit and whether anything was expanded. The one place create, place and
    route get their flat device list from (place/route read the `problem.json` made from it)."""
    from aicdo.ir.flatten import FlattenError, flatten

    subs = {k: v for k, v in library(top_text).items() if k not in keep}
    if not any(d.kind == "X" and d.model and d.model.lower() in subs for d in circuit.devices):
        return circuit, False
    subs[circuit.name.lower()] = circuit
    try:
        return flatten(subs, circuit.name, keep, path_names=True), True
    except FlattenError as exc:
        raise AbstractError(f"cannot expand the subcircuits of {circuit.name!r}: {exc}") from exc


def flat_lvs_netlist(
    circuit: Netlist, top_text: str, abstracts: dict[str, LoadedAbstract]
) -> Netlist:
    """`circuit` with every abstract (and every subcircuit the netlist defines) expanded to
    devices: the schematic of the flat extraction. The abstracts' own netlists win over a
    same-named subcircuit of the top netlist."""
    from aicdo.ir.flatten import FlattenError, flatten

    subs = library(top_text, *(a.netlist_text for a in abstracts.values()))
    for a in abstracts.values():
        subs[a.subckt.name.lower()] = a.subckt
    subs[circuit.name.lower()] = circuit
    try:
        return flatten(subs, circuit.name)
    except FlattenError as exc:
        raise AbstractError(f"cannot flatten the netlist for LVS: {exc}") from exc


__all__ = [
    "BLOCK_PREFIX",
    "halo_for",
    "AbstractError",
    "LoadedAbstract",
    "abstract_instance_pins",
    "check_abstract_multipliers",
    "expand_subckts",
    "flat_lvs_netlist",
    "find_subckt",
    "load_abstract",
    "split_devices",
]
