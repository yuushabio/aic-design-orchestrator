"""gLayout "devices" mode: one gLayout transistor cell per distinct device, for other backends to
place and route.

gLayout draws DRC-clean transistors (`nmos` / `pmos` of its MappedPDK: fingers, width, length,
tie ring, dummies, guard ring). In devices mode the design's netlist is read (any netlist, through
the generic converter), each *distinct* transistor (model, total width, length, fingers) becomes one
single-transistor cell, and the cells are written as a device library (`ir/devicelib_builder.py`)
that native, MAGICAL and AICL place and route.

This module holds the parts that need no gLayout run (so they are unit-tested): the plan (grouping,
unit conversion, refusals), the worker requests, the geometry read back from the worker's result
and cell files (flat cell, box, pins, obstructions, abutment margins from gLayout's own spacing
rules) and the library writer. The reading and writing is the generic `ir/devicecell.py`.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aicdo.ir import gdsread
from aicdo.ir.devicecell import (
    CellExtent,
    CellGeometry,
    LibraryCell,
    cell_extent,
    derive_margins,
    lvs_devices,
    read_cell,
    write_device_library,
)
from aicdo.ir.devicelib import DeviceLibrary
from aicdo.ir.devicelib_builder import LibraryBuildError
from aicdo.ir.netlist import Device, Netlist, parse_spice, write_spice
from aicdo.ir.netlist_convert import ConvertError, standardize
from aicdo.ir.physical import Tech
from aicdo.pdks.model import DeviceCardSpec, PdkDescriptor, load_pdk
from aicdo.pdks.names import SKY130

#: aicdo PDK -> the key of gLayout's MappedPDK (`from glayout import sky130`).
GLAYOUT_PDKS = {SKY130: "sky130"}
PIN_ORDER = ["D", "G", "S", "B"]
#: `taps=tie`: gLayout's tie ring around the transistor, the bulk pin `B` (an NMOS' p-tap in the
#: substrate, a PMOS' n-tap in its N-well); `none`: no ring, `B` is not laid.
TAPS_MODES = ("tie", "none")
DEFAULT_TAPS = "tie"
DEFAULT_PIN_LAYER = "met2"  # the gate buses
DEFAULT_SD_LAYER = "met3"  # source / drain: wide enough apart for the native maze router
PIN_LAYERS = ("met2", "met3", "met4")
#: A drawn size within this many um of the requested one is the requested one.
SIZE_TOL_UM = 0.0005
#: gLayout draws the width per finger on its 10 nm grid.
NM = 1e-3


class DevicesError(Exception):
    """The netlist cannot be drawn in devices mode (a message for the user)."""


@dataclass
class PlannedDevice:
    """One transistor of the design netlist."""

    name: str
    nets: dict[str, str]  # D, G, S, B -> net


@dataclass
class DeviceGroup:
    """Identical transistors: one gLayout cell, drawn once."""

    block: str  # the cell name (also the library block key)
    kind: str  # "nmos" | "pmos"
    model: str
    w_um: float  # total width
    l_um: float
    nf: int  # fingers
    instances: list[PlannedDevice] = field(default_factory=list)
    #: sizes gLayout drew (total width, length; um) when they differ from the requested ones
    drawn_w_um: float | None = None
    drawn_l_um: float | None = None

    @property
    def width_per_finger(self) -> float:
        return self.w_um / self.nf

    def request(self, opts: DrawOptions) -> dict[str, Any]:
        """The worker's request entry of this cell."""
        return {
            "block": self.block, "kind": self.kind, "model": self.model,
            "width": round(self.width_per_finger, 6), "length": self.l_um, "fingers": self.nf,
            "multipliers": 1, "tie": opts.taps == "tie", "dummy": opts.dummy,
            "substrate_tap": opts.guard_ring, "dnwell": opts.dnwell,
            "sd_top": opts.sd_layer, "gate_top": opts.gate_layer,
        }  # fmt: skip


@dataclass(frozen=True)
class DrawOptions:
    """The options of devices mode (see `OPTIONS_SCHEMA` in the backend)."""

    taps: str = DEFAULT_TAPS
    dummy: bool = False
    guard_ring: bool = False
    dnwell: bool = False
    #: gLayout generic metal the source / drain and the gate buses are routed up to: the pin layer
    #: (`met2` is the first metal over the local interconnect, SKY130 met1)
    sd_layer: str = DEFAULT_SD_LAYER
    gate_layer: str = DEFAULT_PIN_LAYER
    #: map gLayout's tie rings from the diffusion to the `tap` layer (see `worker.use_tap_layer`)
    tap_layer: bool = True


@dataclass
class DevicePlan:
    cell: str
    ports: list[str]
    groups: dict[str, DeviceGroup]
    circuit: Netlist  # the circuit the cells implement, devices on the requested sizes
    warnings: list[str]
    source_text: str  # the converted (standard SPICE) design netlist


def truthy(v: object) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _layer(opts: Mapping[str, Any], key: str, default: str) -> str:
    v = str(opts.get(key) or default).lower()
    if v not in PIN_LAYERS:
        raise DevicesError(f"{key}={v!r}: one of {', '.join(PIN_LAYERS)} (gLayout metals)")
    return v


def draw_options(opts: Mapping[str, Any]) -> DrawOptions:
    taps = str(opts.get("taps") or DEFAULT_TAPS).lower()
    if taps not in TAPS_MODES:
        raise DevicesError(f"taps={taps!r}: one of {', '.join(TAPS_MODES)}")
    return DrawOptions(
        taps=taps,
        dummy=truthy(opts.get("dummy", False)),
        guard_ring=truthy(opts.get("guard_ring", False)),
        dnwell=truthy(opts.get("dnwell", False)),
        sd_layer=_layer(opts, "sd_layer", DEFAULT_SD_LAYER),
        gate_layer=_layer(opts, "gate_layer", DEFAULT_PIN_LAYER),
        tap_layer=truthy(opts.get("tap_layer", True)),
    )


def _number(dev: Device, key: str, default: float | None = None) -> float:
    v = dev.params.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise DevicesError(f"{dev.name}: parameter {key}={v!r} is not a number")
    return float(v)


def to_um(v: float, card: DeviceCardSpec) -> float:
    """A `w` / `l` value of a netlist card in micrometres: plain numbers >= 1e-3 are in the card's
    plain unit (sky130: micrometres), the others are SI (metres)."""
    return v * card.plain_length_unit * 1e6 if abs(v) >= 1e-3 else v * 1e6


def from_um(um: float, original: float, card: DeviceCardSpec) -> float:
    """`um` written the way `original` was (plain number or metres)."""
    return um * 1e-6 / card.plain_length_unit if abs(original) >= 1e-3 else um * 1e-6


def polarity(desc: PdkDescriptor, card: DeviceCardSpec, model: str) -> str | None:
    """`nmos` / `pmos` of a model, from the PDK descriptor: the primitive list (`devices`), else
    the card's `substrate_models` (the NMOS models of a p-substrate process)."""
    for dv in desc.devices:
        if dv.model.lower() == model.lower() and dv.kind in ("nmos", "pmos"):
            return dv.kind
    if card.substrate_models:
        return "nmos" if re.fullmatch(card.substrate_models, model, re.IGNORECASE) else "pmos"
    return None


def unsupported_message(bad: list[str], pdk: str) -> str:
    return (
        "glayout devices mode draws only transistors (gLayout's nmos and pmos on "
        f"{GLAYOUT_PDKS[pdk]}; no resistors, capacitors, diodes or sub-circuits). Cannot draw: "
        f"{', '.join(bad)}. Use a backend that draws them (the native engine draws the PDK's "
        "resistors) or remove them from the netlist"
    )


def plan_devices(
    text: str, pdk: str, *, top: str | None = None, opts: DrawOptions | None = None
) -> DevicePlan:
    """Group the transistors of a netlist into gLayout cells. Raises `DevicesError`.

    The netlist is converted to standard SPICE first (`ir/netlist_convert.py`). Per transistor:
    the model's polarity comes from the PDK descriptor, `w` is the total width (as the native
    engine and the KLayout LVS deck read it), per finger `w / nf`; a multiplier other than 1 is
    refused (use fingers). Instances with the same model, width, length and fingers share one cell.
    """
    opts = opts or DrawOptions()
    if pdk not in GLAYOUT_PDKS:
        raise DevicesError(
            f"glayout devices mode supports {', '.join(GLAYOUT_PDKS)}, not {pdk!r} (gLayout also "
            "ships gf180 and IHP rules, aicdo has no flow for them yet)"
        )
    try:
        res = standardize(text, pdk=pdk, top=top, source="design netlist")
    except ConvertError as exc:
        raise DevicesError(f"cannot convert the netlist to standard SPICE: {exc}") from exc
    nl = parse_spice(res.text)
    circuit = nl.find_subckt(res.top) or (nl if nl.devices else None)
    if circuit is None:
        raise DevicesError(f"the converted netlist has no subcircuit {res.top!r}")
    desc = load_pdk(pdk)
    warnings = list(res.warnings)
    groups: dict[str, DeviceGroup] = {}
    bad: list[str] = []
    for d in circuit.devices:
        model = (d.model or "").lower()
        card = desc.device_card(model)
        if card is None or card.terminals != ["d", "g", "s", "b"] or len(d.terminals) < 4:
            bad.append(f"{d.name} ({d.model or 'no model'})")
            continue
        kind = polarity(desc, card, model)
        if kind is None:
            bad.append(f"{d.name} ({d.model}: not known as an NMOS or a PMOS)")
            continue
        for mkey in {card.multiplier or "m", "m", "mult"}:
            if _number(d, mkey, 1) != 1:
                raise DevicesError(
                    f"{d.name}: multiplier {mkey}={d.params[mkey]} is not supported; use "
                    f"{card.fingers or 'nf'} (fingers)"
                )
        nf = int(_number(d, card.fingers or "nf", 1))
        if nf < 1:
            raise DevicesError(f"{d.name}: {nf} fingers")
        w_um, l_um = to_um(_number(d, "w"), card), to_um(_number(d, "l"), card)
        block = f"glayout_{kind}_w{round(w_um * 1000)}_l{round(l_um * 1000)}_nf{nf}"
        g = groups.get(block)
        if g is None:
            g = groups[block] = DeviceGroup(block, kind, model, w_um, l_um, nf)
        dn, gn, sn, bn = d.terminals[:4]
        g.instances.append(PlannedDevice(d.name, {"D": dn, "G": gn, "S": sn, "B": bn}))
    if bad:
        raise DevicesError(unsupported_message(bad, pdk))
    if not groups:
        raise DevicesError("the circuit has no devices")
    if opts.taps == "none":
        warnings.append(
            "warning: taps=none: the cells have no tie ring and no drawn bulk pin B; the bulk "
            "must come from the design's own tap cells; otherwise an NMOS bulk and a PMOS N-well "
            "float and the latch-up rules are not met"
        )
    if opts.dnwell:
        warnings.append(
            "warning: dnwell: the NMOS cells sit in a deep N-well; the extracted bulk is an "
            "isolated P-well, not the substrate (the LVS deck may not match the netlist)"
        )
    return DevicePlan(
        cell=circuit.name or res.top,
        ports=list(circuit.ports),
        groups=groups,
        circuit=circuit,
        warnings=warnings,
        source_text=res.text,
    )


# ---------------------------------------------------------------------- drawn sizes, LVS netlist


def apply_drawn(plan: DevicePlan, drawn: Mapping[str, Mapping[str, Any]], pdk: str) -> list[str]:
    """Record the sizes gLayout drew when they are not the requested ones (it snaps the width per
    finger and the length to its grid): the groups get `drawn_*`, the circuit the drawn sizes (the
    LVS netlist compares them exactly), and a `warning:` per cell is returned."""
    desc = load_pdk(pdk)
    msgs: list[str] = []
    changed: dict[str, DeviceGroup] = {}
    for g in plan.groups.values():
        dr = drawn.get(g.block) or {}
        if "w" not in dr or "l" not in dr:
            continue
        w_tot, length = round(float(dr["w"]) * g.nf, 6), round(float(dr["l"]), 6)
        if abs(w_tot - g.w_um) > SIZE_TOL_UM * g.nf or abs(length - g.l_um) > SIZE_TOL_UM:
            g.drawn_w_um, g.drawn_l_um = w_tot, length
            changed[g.block] = g
            msgs.append(
                f"warning: {g.block} ({', '.join(i.name for i in g.instances)}): gLayout drew "
                f"w={w_tot:g} um (nf={g.nf}), l={length:g} um instead of the requested "
                f"w={g.w_um:g} um, l={g.l_um:g} um (it snaps to its grid); the LVS netlist uses "
                "the drawn sizes"
            )
    if not changed:
        return msgs
    by_name = {i.name: g for g in changed.values() for i in g.instances}
    devices: list[Device] = []
    for d in plan.circuit.devices:
        grp = by_name.get(d.name)
        card = desc.device_card(d.model)
        if grp is not None and card is not None and grp.drawn_w_um and grp.drawn_l_um:
            params = dict(d.params)
            params["w"] = from_um(grp.drawn_w_um, _number(d, "w"), card)
            params["l"] = from_um(grp.drawn_l_um, _number(d, "l"), card)
            d = d.model_copy(update={"params": params})
        devices.append(d)
    plan.circuit = plan.circuit.model_copy(update={"devices": devices})
    return msgs


def lvs_spice(circuit: Netlist, pdk: str) -> str:
    """SPICE for LVS: the transistors stay `X` subcircuit calls (the sky130 KLayout deck converts
    them with `convert_subckts`; Netgen needs them to name the device pins) and `w` / `l` are
    written in metres, which both tools read as micrometres after scaling."""
    desc = load_pdk(pdk)
    devices: list[Device] = []
    for d in circuit.devices:
        card = desc.device_card(d.model)
        if card is not None and card.plain_length_unit != 1.0:
            params = dict(d.params)
            for key in ("w", "l"):
                v = params.get(key)
                if isinstance(v, int | float) and not isinstance(v, bool) and abs(v) >= 1e-3:
                    params[key] = v * card.plain_length_unit
            d = d.model_copy(update={"params": params})
        devices.append(d)
    return write_spice(circuit.model_copy(update={"devices": devices}))


# ---------------------------------------------------------------------- geometry


def layer_names(tech: Tech) -> dict[tuple[int, int], str]:
    """(GDS layer, datatype) -> routing layer name of the tech."""
    return {(lay.gds_layer, lay.gds_datatype): lay.name for lay in tech.layers}


def spacing_rules(rules: list[list[Any]], tech: Tech) -> dict[tuple[Any, Any], int]:
    """gLayout's `min_separation` rules (`[[layer, datatype], [layer, datatype], um]`) as nm by
    pair of (layer, datatype); a pair listed twice keeps the larger value."""
    out: dict[tuple[Any, Any], int] = {}
    for a, b, um in rules:
        key = ((int(a[0]), int(a[1])), (int(b[0]), int(b[1])))
        nm = math.ceil(float(um) * 1000 - 1e-6)
        out[key] = max(out.get(key, 0), nm)
    return out


def margins(
    extents: Mapping[str, CellExtent], rules: list[list[Any]], tech: Tech
) -> dict[str, tuple[int, int]]:
    """Abutment margins (nm) per cell from gLayout's own spacing rules, so any two cells of the
    library abut at their boxes without breaking one (`ir/devicecell.derive_margins`)."""
    return derive_margins(extents, spacing_rules(rules, tech))


def box_dbu(box_um: list[float], tech: Tech) -> tuple[int, int]:
    """The cell box (um, from the worker) in dbu, rounded up."""
    return (
        math.ceil(box_um[0] * tech.dbu_per_um - 1e-6),
        math.ceil(box_um[1] * tech.dbu_per_um - 1e-6),
    )


def write_box(path: Path, box_um: list[float], tech: Tech) -> None:
    import json

    w, h = box_dbu(box_um, tech)
    path.write_text(json.dumps({"xl": 0, "yl": 0, "xh": w, "yh": h}))


def key_of(e: gdsread.Element) -> tuple[int, int]:
    return (e.layer, e.datatype)


def cell_extents(
    cells: Mapping[str, Mapping[str, Any]], tech: Tech
) -> dict[str, CellExtent]:
    """How far each drawn cell's shapes stay from its box."""
    out: dict[str, CellExtent] = {}
    for block, c in cells.items():
        gds = Path(c["gds"])
        out[block] = cell_extent(gds, block, gds.with_suffix(".box.json"), tech, key_of)
    return out


def pin_rects(
    pins: Mapping[str, list[list[float]]], tech: Tech, block: str
) -> dict[str, list[tuple[str, int, int, int, int]]]:
    """The worker's pin rectangles (`[layer, datatype, x1, y1, x2, y2]`, um) as
    `(tech layer, x1, y1, x2, y2)` in dbu."""
    names = layer_names(tech)
    out: dict[str, list[tuple[str, int, int, int, int]]] = {}
    for pin, rows in pins.items():
        for lay, dt, x1, y1, x2, y2 in rows:
            name = names.get((int(lay), int(dt)))
            if name is None:
                raise LibraryBuildError(
                    f"{block}: pin {pin} is on GDS layer {int(lay)}/{int(dt)}, which is not a "
                    f"routing layer of the {tech.name} tech"
                )
            out.setdefault(pin, []).append(
                (name, tech.to_dbu(x1), tech.to_dbu(y1), tech.to_dbu(x2), tech.to_dbu(y2))
            )
    return out


def read_cells(
    plan: DevicePlan,
    cells: Mapping[str, Mapping[str, Any]],
    margins: Mapping[str, tuple[int, int]],
    run: Path,
    tech: Tech,
    opts: DrawOptions,
) -> dict[str, CellGeometry]:
    """The flat cell, box, pins and obstructions of every drawn cell, with its abutment margin."""
    names = layer_names(tech)
    out: dict[str, CellGeometry] = {}
    pin_names = [p for p in PIN_ORDER if p != "B" or opts.taps == "tie"]
    for g in plan.groups.values():
        gds = Path(cells[g.block]["gds"])
        mx, my = margins[g.block]
        out[g.block] = read_cell(
            gds, g.block, tech, run / "cells" / f"{g.block}.gds", gds.with_suffix(".box.json"),
            (tech.to_dbu(mx / 1000), tech.to_dbu(my / 1000)), pin_names,
            layer_name=lambda e: names.get((e.layer, e.datatype)),
            pin_rects=pin_rects(cells[g.block]["pins"], tech, g.block),
        )  # fmt: skip
    return out


# ---------------------------------------------------------------------- library


def write_library(
    plan: DevicePlan,
    cells: Mapping[str, CellGeometry],
    run: Path,
    *,
    pdk: str,
    tech: Tech,
    lvs_text: str,
    opts: DrawOptions,
    generator: str | None = None,
) -> tuple[DeviceLibrary, list[str]]:
    """Write the device library (producer `glayout`) through `DeviceLibraryBuilder`."""
    lvs_devs = lvs_devices(lvs_text)
    entries: list[LibraryCell] = []
    for g in plan.groups.values():
        first = g.instances[0].name
        lv = lvs_devs.get(first.lower()) or lvs_devs.get(("m" + first[1:]).lower())
        entries.append(
            LibraryCell(
                block=g.block, geometry=cells[g.block], model=g.model,
                params=dict(lv.params) if lv else {},
                instances=[(i.name, dict(i.nets)) for i in g.instances],
                unlaid=["B"] if opts.taps == "none" else [],
            )
        )  # fmt: skip
    return write_device_library(
        entries, run, producer="glayout", pdk=pdk, cell=plan.cell, ports=plan.ports, tech=tech,
        source_text=plan.source_text, lvs_text=lvs_text, pin_order=PIN_ORDER, generator=generator,
    )  # fmt: skip
