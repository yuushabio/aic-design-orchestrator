"""BAG "rows" mode: one BAG cell per device row of a template, for other backends to place/route.

A BAG template (xbase) arranges its transistors in *rows* (`pinfo.row_specs`) and wires them. In
rows mode every row of a template becomes a cell of its own: the row's devices as the template
places them (segments, order), the row's taps and supply rail, and the wiring of the nets that stay
inside the row (the tail node of a differential pair, the gates of a mirror). Every net that
connects outside the row is a *pin* of the row cell. Rows are neither placed relative to each
other nor connected: another backend (AICL, native, MAGICAL) places the row cells and routes the
pins as the design's netlist says; the LVS netlist is the template's standard netlist.

Which devices form a row is data: the `rows` section of the template's specs file,

    rows:
      - {name: nrow, devices: [XT, XINP, XINN]}   # left to right, as the layout class places them
      - {name: prow, devices: [XLD, XLO]}         # one entry per `pinfo.row_specs` row, in order

with the device names of the template's netlist. A template with no `rows` is refused.

This module holds the parts that need no BAG run (so they are unit-tested): the partition and its
validation, the classification of nets (inside the row, or a pin), the plan with the specs of the
BAG runs, and the library writer. The geometry read-back is `devices.read_cell`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aicdo.backends.bag import devices as dm
from aicdo.backends.bag.devices import (
    FINGER_PITCH_NM,
    MOS_MODELS,
    ONE_TAP_MAX_SPAN_NM,
    TAPS_MODES,
    CellGeometry,
    DevicesError,
)
from aicdo.ir.devicelib import DeviceLibrary, LibraryMember
from aicdo.ir.devicelib_builder import CellEntry, DeviceLibraryBuilder, InstanceEntry
from aicdo.ir.gdslib import GdsLibError, add_row_top
from aicdo.ir.netlist import Device, Netlist, format_value, parse_spice, write_spice
from aicdo.ir.netlist_convert import to_lvs_cards
from aicdo.ir.physical import Tech

#: `options.mode` value of Cell creation that draws one cell per row of a template
ROWS_MODE = "rows"
ROWS_ALGORITHM = "rows"
#: The key of a specs file that holds the row partition.
ROWS_KEY = "rows"
ROW_CORE_CLASS = "aicdo_bag_analog.layout.row_cell.RowCore"
#: A net becomes a pin and a GDS label: word characters only (BAG treats `<`, `[` as buses).
_NET = re.compile(r"^[A-Za-z_]\w*$")
_NAME = re.compile(r"^\w+$")
_SAFE = re.compile(r"\W")


class RowsError(DevicesError):
    """The template or netlist cannot be drawn in rows mode (a message for the user)."""


@dataclass
class RowSpec:
    """One row of the partition: its name and its devices, left to right."""

    name: str
    devices: list[str]


def load_partition(specs: dict[str, Any], origin: str = "the template") -> list[RowSpec]:
    """The row partition of a template's specs (`rows`), checked for its shape. Raises
    `RowsError` for a template without one, or a malformed one."""
    raw = specs.get(ROWS_KEY)
    if raw is None:
        raise RowsError(
            f"{origin} has no `{ROWS_KEY}` section: bag rows mode needs the row partition as data "
            f"(`{ROWS_KEY}: [{{name: nrow, devices: [XT, XINP]}}, ...]`, the devices of every "
            "row left to right, names as in the template's netlist). Add it to the template's "
            "specs file, or use another template or the devices mode"
        )
    if not isinstance(raw, list) or not raw:
        raise RowsError(f"{origin}: `{ROWS_KEY}` must be a non-empty list of rows")
    rows: list[RowSpec] = []
    names: set[str] = set()
    for i, r in enumerate(raw):
        if not isinstance(r, dict) or set(r) - {"name", "devices"}:
            raise RowsError(
                f"{origin}: {ROWS_KEY}[{i}] must be {{name: ..., devices: [...]}}, not {r!r}"
            )
        name, devs = r.get("name"), r.get("devices")
        if not isinstance(name, str) or not _NAME.match(name):
            raise RowsError(f"{origin}: {ROWS_KEY}[{i}].name {name!r} is not a word")
        if name in names:
            raise RowsError(f"{origin}: row name {name!r} is used twice")
        names.add(name)
        if not isinstance(devs, list) or not devs or not all(isinstance(x, str) for x in devs):
            raise RowsError(f"{origin}: row {name}: `devices` must be a non-empty list of names")
        rows.append(RowSpec(name, list(devs)))
    return rows


def check_partition(rows: list[RowSpec], circuit: Netlist, origin: str = "the template") -> None:
    """Every device of the circuit is in exactly one row and every row device is in the circuit
    (names compared case-insensitively). Raises `RowsError` naming the devices."""
    known = {d.name.lower(): d.name for d in circuit.devices}
    seen: dict[str, str] = {}
    for r in rows:
        for dev in r.devices:
            key = dev.lower()
            if key not in known:
                raise RowsError(
                    f"{origin}: row {r.name} lists the device {dev}, which the netlist does not "
                    f"have (devices: {', '.join(sorted(known.values()))})"
                )
            if key in seen:
                where = "twice in" if seen[key] == r.name else f"in {seen[key]} and"
                raise RowsError(f"{origin}: the device {dev} is {where} row {r.name}")
            seen[key] = r.name
    missing = [n for k, n in known.items() if k not in seen]
    if missing:
        raise RowsError(
            f"{origin}: the devices {', '.join(sorted(missing))} are in no row (the partition "
            "must cover every device of the netlist)"
        )


def check_template_rows(
    plan_rows: list[RowCell], row_specs: list[Any] | None, origin: str = "the template"
) -> None:
    """The partition agrees with the template's own `pinfo.row_specs`: one partition row per
    layout row (in order) and the polarity of the row's devices is the row's `mos_type`."""
    if not row_specs:
        return
    if len(row_specs) != len(plan_rows):
        raise RowsError(
            f"{origin}: {len(plan_rows)} rows in `{ROWS_KEY}` but the layout has "
            f"{len(row_specs)} (`pinfo.row_specs`)"
        )
    want = {"nmos": "nch", "pmos": "pch"}
    for rc, spec in zip(plan_rows, row_specs, strict=True):
        mos = spec.get("mos_type") if isinstance(spec, dict) else None
        if mos != want[rc.polarity]:
            raise RowsError(
                f"{origin}: row {rc.name} holds {rc.polarity.upper()} devices but its layout row "
                f"is mos_type {mos}"
            )


def template_row_specs(specs: dict[str, Any]) -> list[Any] | None:
    """`params.params.pinfo.row_specs` of a template's specs (the layout rows), None when the
    template has none under that path."""
    node: Any = specs
    for key in ("params", "params", "pinfo", "row_specs"):
        node = node.get(key) if isinstance(node, dict) else None
    return node if isinstance(node, list) else None


# ---------------------------------------------------------------------- the plan


@dataclass
class RowDevice:
    """One transistor of a row, drawn."""

    name: str  # the netlist's device name
    card: str  # the LVS netlist's card name (M...)
    model: str
    ng: int
    w_units: int
    l_units: int
    nets: dict[str, str]  # D, G, S, B -> net
    params: dict[str, Any] = field(default_factory=dict)  # the LVS card's parameters


@dataclass
class RowCell:
    """One row: a BAG cell with its devices, nets and pins."""

    name: str  # the row's name (the library instance)
    block: str  # the cell name (the library block, the GDS cell)
    polarity: str  # "nmos" | "pmos"
    devices: list[RowDevice]
    bulk: str  # the bulk net: the tap rail and the rail pin
    pins: list[str]  # nets that connect outside the row (bulk net included), pin order
    internal: list[str]  # nets that stay inside the row (wired in the cell)
    gate_nets: list[str]  # nets with a gate in the row (one `sig` wire each)
    ds_nets: list[str]  # nets on a drain or source other than the rail (one `sig` wire each)
    rail_in_core: bool  # some source is on the bulk net: the core draws the rail
    taps: str  # "both" | "one" | "none": the tap columns drawn
    tap_side: str = dm.DEFAULT_TAP_SIDE  # the side of the column with taps "one"

    @property
    def fingers(self) -> int:
        return sum(d.ng for d in self.devices)

    @property
    def w_units(self) -> int:
        """The row's width per finger: the widest device's."""
        return max(d.w_units for d in self.devices)

    @property
    def l_units(self) -> int:
        return self.devices[0].l_units


@dataclass
class RowPlan:
    cell: str  # the template's top subcircuit
    ports: list[str]
    rows: list[RowCell]
    circuit: Netlist  # the template's netlist on the drawn sizes
    warnings: list[str]
    source_text: str  # the converted (standard SPICE) netlist, sizes as requested

    def lvs_text(self, cards: list[Any]) -> str:
        """The LVS netlist: the template's netlist with M cards (the form the PDK's LVS reads)."""
        return to_lvs_cards(write_spice(self.circuit), cards)[0]


def _wires(n: int) -> str:
    return "sig" if n == 1 else f"sig<0:{n - 1}>"


def row_cell_taps(taps: str, fingers: int) -> str:
    """The taps a row of `fingers` fingers is drawn with: `one` becomes `both` for a row whose
    fingers span more than `ONE_TAP_MAX_SPAN_NM` (the far device would be out of reach of the one
    tap column)."""
    if taps == "one" and fingers * FINGER_PITCH_NM > ONE_TAP_MAX_SPAN_NM:
        return "both"
    return taps


def block_name(cell: str, row: str) -> str:
    return _SAFE.sub("_", f"{cell}_{row}")


def classify_nets(rows: list[list[Device]], ports: list[str]) -> list[tuple[list[str], list[str]]]:
    """Per row (its devices): (nets inside the row, nets that connect outside it), each in order
    of first use (drain, gate, source of the devices left to right).

    A net connects outside the row when it is a port of the circuit or a terminal (the bulk too)
    of a device in another row. The bulk nets are in the second list as well when they are
    outside; `plan_rows` makes the bulk net a pin always."""
    users: dict[str, set[int]] = {}
    for i, devs in enumerate(rows):
        for d in devs:
            for net in d.terminals[:4]:
                users.setdefault(net, set()).add(i)
    port_set = set(ports)
    out: list[tuple[list[str], list[str]]] = []
    for i, devs in enumerate(rows):
        order: list[str] = []
        for d in devs:
            dn, gn, sn, bn = d.terminals[:4]
            for net in (dn, gn, sn, bn):
                if net not in order:
                    order.append(net)
        inside = [n for n in order if n not in port_set and users[n] == {i}]
        outside = [n for n in order if n not in inside]
        out.append((inside, outside))
    return out


def plan_rows(
    text: str,
    pdk: str,
    partition: list[RowSpec],
    *,
    top: str | None = None,
    snap_l: bool = False,
    taps: str = dm.DEFAULT_TAPS,
    tap_side: str = dm.DEFAULT_TAP_SIDE,
    widen_taps: bool = True,
    row_specs: list[Any] | None = None,
    origin: str = "the template",
    cell: str | None = None,
) -> RowPlan:
    """Plan the row cells of a netlist given its row partition. Raises `RowsError` / `DevicesError`.

    The netlist (BAG CDL or standard SPICE) is converted to standard SPICE like in devices mode
    (`devices.convert_circuit`, `devices.draw_mos`: `w` per finger on the 5 nm grid, `l` the one
    drawn gate length unless `snap_l`). Then per row: its devices in the partition's order, the
    polarity (a row is NMOS or PMOS devices), the bulk net (one per row; the tap rail), the nets
    inside the row (wired in the cell) and the pins (the other nets). A device whose gate or drain
    is on the bulk net, or whose drain (and not source) is on the bulk net, is refused: the
    cell's rail takes the sources.
    """
    if taps not in TAPS_MODES:
        raise RowsError(f"taps={taps!r}: one of {', '.join(TAPS_MODES)}")
    res, circuit = dm.convert_circuit(text, pdk, top)
    warnings = list(res.warnings)
    bad = [f"{d.name} ({d.model or 'no model'})" for d in circuit.devices
           if (d.model or "").lower() not in MOS_MODELS]  # fmt: skip
    if bad:
        raise DevicesError(dm.unsupported_message(bad))
    check_partition(partition, circuit, origin)
    drawn: dict[str, dm.DrawnMos] = {}
    for d in circuit.devices:
        pol = MOS_MODELS[(d.model or "").lower()]
        drawn[d.name.lower()] = dm.draw_mos(d, pol, snap_l, warnings)
    circuit = circuit.model_copy(
        update={"devices": [drawn[d.name.lower()].device for d in circuit.devices]}
    )
    row_devs = [[drawn[n.lower()].device for n in r.devices] for r in partition]
    nets = classify_nets(row_devs, list(circuit.ports))
    rows: list[RowCell] = []
    cell_name = cell or circuit.name or res.top
    for spec, devs, (inside, outside) in zip(partition, row_devs, nets, strict=True):
        pols = {drawn[d.name.lower()].polarity for d in devs}
        if len(pols) > 1:
            raise RowsError(
                f"{origin}: row {spec.name} mixes NMOS and PMOS devices; a row is one type"
            )
        pol = pols.pop()
        bulks = {d.terminals[3] for d in devs}
        if len(bulks) > 1:
            raise RowsError(
                f"{origin}: the devices of row {spec.name} have different bulk nets "
                f"({', '.join(sorted(bulks))}); a row cell has one tap rail"
            )
        bulk = bulks.pop()
        rdevs: list[RowDevice] = []
        gate_nets: list[str] = []
        ds_nets: list[str] = []
        rail_src = False
        for d in devs:
            dn, gn, sn, bn = d.terminals[:4]
            if gn == bulk or dn == bulk:
                raise RowsError(
                    f"{origin}: {d.name} in row {spec.name} has its "
                    f"{'gate' if gn == bulk else 'drain'} on the bulk net {bulk}; a row cell "
                    "draws the rail for the sources only "
                    "(swap drain and source of the device in the netlist if it is the drain)"
                )
            dm_ = drawn[d.name.lower()]
            rdevs.append(
                RowDevice(
                    d.name, "", (d.model or "").lower(), dm_.ng, dm_.w_units, dm_.l_units,
                    {"D": dn, "G": gn, "S": sn, "B": bn},
                )
            )  # fmt: skip
            if gn not in gate_nets:
                gate_nets.append(gn)
            for net in (dn,) if sn == bulk else (dn, sn):
                if net not in ds_nets:
                    ds_nets.append(net)
            rail_src = rail_src or sn == bulk
        lengths = {d.l_units for d in rdevs}
        if len(lengths) > 1:
            raise RowsError(f"{origin}: the devices of row {spec.name} have different lengths")
        pins = [n for n in outside if n != bulk]
        # the pins in the circuit's port order first: the cell's ports read like the design's
        port_order = {p: i for i, p in enumerate(circuit.ports)}
        first = {n: i for i, n in enumerate(pins)}
        pins.sort(key=lambda n: (port_order.get(n, len(port_order)), first[n]))
        pins.append(bulk)
        for n in pins:
            if not _NET.match(n):
                raise RowsError(
                    f"{origin}: the net {n!r} of row {spec.name} cannot be a BAG pin name "
                    "(letters, digits and underscore only)"
                )
        row = RowCell(
            name=spec.name, block=block_name(cell_name, spec.name), polarity=pol, devices=rdevs,
            bulk=bulk, pins=pins, internal=[n for n in inside if n != bulk],
            gate_nets=gate_nets, ds_nets=ds_nets, rail_in_core=rail_src,
            taps=taps, tap_side=tap_side,
        )  # fmt: skip
        row.taps = row_cell_taps(taps, row.fingers) if widen_taps else taps
        rows.append(row)
    check_template_rows(rows, row_specs, origin)
    for r in rows:
        if r.taps != taps:
            warnings.append(
                f"note: {r.block}: {r.fingers} fingers are further than "
                f"{ONE_TAP_MAX_SPAN_NM / 1000:g} um from a one-sided tap: drawn with taps on "
                f"both sides (taps={taps})"
            )
    if taps == "none":
        warnings.append(
            "warning: taps=none: the row cells have no substrate / N-well tap; the bulk is joined "
            "to nothing in the cell, so it must be tied by the neighbouring cells' taps (or the "
            "design's own tap cells); otherwise an NMOS bulk and a PMOS N-well float and the "
            "latch-up rules are not met"
        )
    names = {r.block for r in rows}
    if len(names) != len(rows):
        raise RowsError(f"{origin}: two rows give the same cell name")
    return RowPlan(
        cell=cell_name, ports=list(circuit.ports), rows=rows, circuit=circuit,
        warnings=warnings, source_text=res.text,
    )  # fmt: skip


# ---------------------------------------------------------------------- design vs template


#: Differences listed one by one in the warnings; the rest are counted.
MAX_LISTED_DIFFERENCES = 6


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= 1e-9 * max(abs(a), abs(b), 1e-30)
    return str(a).lower() == str(b).lower()


def _card(d: Device) -> str:
    return " ".join(f"{k}={format_value(v)}" for k, v in sorted(d.params.items()))


def netlist_differences(design: Netlist, template: Netlist) -> list[str]:
    """What differs between the design's netlist and the template's own (regenerated with the
    given parameters): devices on one side only, other models, sizes (every parameter) or
    connections (terminal nets by position). One message per device, in the design's order;
    empty when the two agree."""
    mine = {d.name.lower(): d for d in design.devices}
    theirs = {d.name.lower(): d for d in template.devices}
    out: list[str] = []
    for key, d in mine.items():
        t = theirs.get(key)
        if t is None:
            out.append(
                f"the design netlist has {d.name}, the template with these parameters has no "
                "such device"
            )
            continue
        parts: list[str] = []
        if (d.model or "").lower() != (t.model or "").lower():
            parts.append(
                f"the design netlist has {d.name} as {d.model}, the template with these "
                f"parameters gives {t.model}"
            )
        changed = [
            k for k in sorted({*d.params, *t.params}) if not _same(d.params.get(k), t.params.get(k))
        ]
        if changed:
            old = " ".join(
                f"{k}={format_value(d.params[k])}" if k in d.params else f"{k} unset"
                for k in changed
            )
            new = " ".join(
                f"{k}={format_value(t.params[k])}" if k in t.params else f"{k} unset"
                for k in changed
            )
            parts.append(
                f"the design netlist has {d.name} {old}, the template with these parameters "
                f"gives {new}"
            )
        if [n.lower() for n in d.terminals] != [n.lower() for n in t.terminals]:
            parts.append(
                f"the design netlist connects {d.name} to {' '.join(d.terminals)}, the template "
                f"with these parameters to {' '.join(t.terminals)}"
            )
        out.extend(parts)
    for key, t in theirs.items():
        if key not in mine:
            out.append(
                f"the template with these parameters has {t.name} ({_card(t)}), the design "
                "netlist has no such device"
            )
    return out


def difference_warnings(diffs: list[str], limit: int = MAX_LISTED_DIFFERENCES) -> list[str]:
    """The `warning:` lines for `diffs`: the first `limit` one by one, then a summary with the
    count and what follows (the row cells follow the template, LVS the regenerated netlist)."""
    if not diffs:
        return []
    out = [f"warning: {m}" for m in diffs[:limit]]
    if len(diffs) > limit:
        out.append(f"warning: and {len(diffs) - limit} more difference(s) not listed")
    out.append(
        f"warning: {len(diffs)} difference(s) between the design netlist and the template with "
        "these parameters: the row cells follow the template; the library's LVS netlist is the "
        "template's regenerated one, so LVS compares the layout against it, not against the "
        "design netlist (run the Netlist stage with the same parameters to make them agree)"
    )
    return out


# ---------------------------------------------------------------------- BAG specs


def row_cell_specs(row: RowCell, run_root: Path, impl_lib: str) -> dict[str, Any]:
    """The gen_cell specs of one row cell: `RowCore` in `MOSDeviceWrapper` (the taps joined to the
    rail, which the core draws from the sources on the bulk net)."""
    n = row.polarity == "nmos"
    sup = row.rail_in_core or row.taps != "none"
    g, d = len(row.gate_nets), len(row.ds_nets)
    spec: dict[str, Any] = {
        "mos_type": "nch" if n else "pch",
        "width": row.w_units,
        "threshold": "standard",
        "bot_wires": (["sup"] if n and sup else []) + [_wires(g)],
        "top_wires": [_wires(d)] + (["sup"] if not n and sup else []),
    }
    return {
        "lay_class": dm.WRAPPER_CLASS,
        "impl_lib": impl_lib,
        "impl_cell": row.block,
        "root_dir": str(run_root),
        "params": {
            "cls_name": ROW_CORE_CLASS,
            "draw_taps": True,
            "taps": row.taps,
            "tap_side": row.tap_side,
            "bulk": row.bulk,
            "rail_in_core": row.rail_in_core,
            "box_file": str(run_root / f"{row.block}.box.json"),
            "params": {
                "pinfo": {
                    "lch": row.l_units,
                    "top_layer": 3,
                    "tr_widths": {"sig": {1: 1, 2: 1, 3: 1}, "sup": {1: 1, 2: 1, 3: 1}},
                    "tr_spaces": {},
                    "row_specs": [spec],
                },
                "devices": [
                    {
                        "name": x.name, "seg": x.ng, "w": x.w_units,
                        "d": x.nets["D"], "g": x.nets["G"], "s": x.nets["S"],
                    }
                    for x in row.devices
                ],
                "rail": row.bulk,
                "pins": [p for p in row.pins if p != row.bulk],
            },
        },
    }  # fmt: skip


# ---------------------------------------------------------------------- library


def write_row_library(
    plan: RowPlan,
    cells: dict[str, CellGeometry],
    run: Path,
    *,
    pdk: str,
    tech: Tech,
    lvs_text: str,
    generator: str | None = None,
) -> tuple[DeviceLibrary, list[str]]:
    """Write the device library of the row cells (`dm.write_library`'s files) through
    `DeviceLibraryBuilder`: one entry per row cell with its devices as `members`, the row's
    external nets as pins, one instance per row (named after the row, its pins on the nets of
    the same name)."""
    lvs = parse_spice(lvs_text)
    lvs_devs = {d.name.lower(): d for d in (lvs.subckts[0] if lvs.subckts else lvs).devices}
    lb = DeviceLibraryBuilder(
        producer="bag", pdk=pdk, cell=plan.cell, tech=tech, ports=plan.ports,
        dbu_per_um=tech.dbu_per_um, generator=generator,
    )  # fmt: skip
    for r in plan.rows:
        geo = cells[r.block]
        members: list[LibraryMember] = []
        for x in r.devices:
            lv = lvs_devs.get(x.name.lower()) or lvs_devs.get(("m" + x.name[1:]).lower())
            if lv is None:
                raise RowsError(f"{x.name} is not in the LVS netlist")
            members.append(
                LibraryMember(
                    name=lv.name, model=x.model, nodes=[x.nets[t] for t in "DGSB"],
                    params=dict(lv.params),
                )
            )  # fmt: skip
        lb.add_cell(
            CellEntry(
                block=r.block, cell=r.block, width=geo.width, height=geo.height, pins=geo.pins,
                obstructions=geo.obstructions, pin_order=list(r.pins), members=members,
            )
        )  # fmt: skip
        lb.add_instance(InstanceEntry(name=r.name, block=r.block, nets={p: p for p in r.pins}))
    lib, msgs = lb.write(
        run, netlist=plan.source_text, netlist_lvs=lvs_text,
        gds_files=[c.gds for c in cells.values()],
    )  # fmt: skip
    try:
        add_row_top(
            run / (lib.pin_gds or "devices.gds"), run / "devices_preview.gds",
            f"{plan.cell}_devices",
            [(r.block, cells[r.block].width, cells[r.block].height) for r in plan.rows],
            tech.to_dbu(1.0),
        )  # fmt: skip
    except (OSError, GdsLibError) as exc:
        msgs.append(f"no device preview: {exc}")
    else:
        lib.preview = "devices_preview.gds"
        lib.save(run)
    return lib, msgs


def row_lvs_text(lib: DeviceLibrary, block: str) -> str:
    """The subcircuit of one row cell (LVS form: M cards), for checking the cell alone."""
    sub = next(
        (s for s in lib.device_subckts().subckts if s.name == block), None
    )  # fmt: skip
    if sub is None:
        raise RowsError(f"the library has no cell {block}")
    return write_spice(Netlist(subckts=[sub]))
