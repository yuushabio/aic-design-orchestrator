"""BAG "devices" mode: one BAG cell per distinct device, for other backends to place and route.

BAG draws a connected cell from a template. In devices mode it is used the other way round: the
design's netlist is read (any netlist, BAG CDL or standard SPICE, through the generic converter),
each *distinct* transistor (model, finger width, length, fingers) becomes one single-transistor,
tapped BAG cell with its own pins `D`, `G`, `S` and `B`
(`aicdo_bag_analog.layout.mos_device`), and the cells are written as a device library
(`ir/devicelib_builder.py`) that native, MAGICAL and AICL place and route.

This module holds the parts that need no BAG run (so they are unit-tested): the plan (grouping,
unit conversion, refusals), the specs of the BAG runs, the geometry read back from a cell's GDS
(box, pins, obstructions; the GDS is flattened) and the library writer.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aicdo.ir import gdsread
from aicdo.ir.devicecell import (
    MARGIN_GRID_NM,
    CellExtent,
    CellGeometry,
    LibraryCell,
    lvs_devices,
    write_device_library,
)
from aicdo.ir.devicecell import cell_extent as _cell_extent
from aicdo.ir.devicecell import derive_margins as _derive_margins
from aicdo.ir.devicecell import read_cell as _read_cell
from aicdo.ir.devicelib import DeviceLibrary
from aicdo.ir.netlist import Device, Netlist, parse_spice, write_spice
from aicdo.ir.netlist_convert import ConvertError, standardize, to_lvs_cards
from aicdo.ir.physical import Tech
from aicdo.pdks.model import load_pdk
from aicdo.pdks.names import IHP

# the shared cell types stay importable from here (`devices.CellGeometry`, ...)
__all__ = ["MARGIN_GRID_NM", "CellExtent", "CellGeometry"]

#: BAG's resolution unit on the IHP plugin (`lch: 26` is 0.13 um, `width: 80` is 0.40 um).
RES_NM = 5
#: The only gate length the IHP plugin draws, in resolution units (0.13 um).
DRAWN_LCH = 26
#: Transistor models the IHP plugin draws, with their polarity.
MOS_MODELS = {"sg13_lv_nmos": "nmos", "sg13_lv_pmos": "pmos"}
#: Layout classes of the single-device cell, per polarity.
CORE_CLASSES = {
    "nmos": "aicdo_bag_analog.layout.mos_device.NMOSDeviceCore",
    "pmos": "aicdo_bag_analog.layout.mos_device.PMOSDeviceCore",
}
WRAPPER_CLASS = "aicdo_bag_analog.layout.mos_device.MOSDeviceWrapper"
#: A width within this many nm of the grid is on the grid.
_TOL_NM = 0.05
PIN_ORDER = ["D", "G", "S", "B"]
#: The pins of a cell whose source is tied to the bulk (S and B on one net, taps drawn): the
#: source pin is the tap rail, there is no `B` pin (the library reads B as S, `LibraryDevice`).
TIED_PIN_ORDER = ["D", "G", "S"]
#: Tap columns of a cell: on both sides of the device, on one side only, or none.
TAPS_MODES = ("both", "one", "none")
#: Suffix of the block name of a cell with the source tied to the bulk.
TIED_SUFFIX = "_sb"
#: The default: one tap column. It halves the tap area and keeps the bulk tied; `both` only pays
#: off for devices wide enough that the far finger is out of reach of one tap.
DEFAULT_TAPS = "one"
#: The side of the tap column of a one-sided cell (the `tap_side` of the templates, minus `both`).
TAP_SIDES = ("left", "right")
DEFAULT_TAP_SIDE = "right"
#: The values of the `tap_side` option / template parameter.
TAP_SIDE_VALUES = ("both", *TAP_SIDES)
#: With `one`, a device whose fingers span more than this (nm) gets taps on both sides (BAG's own
#: "far" tap distance for IHP, `max_distance_from_tap__far`).
ONE_TAP_MAX_SPAN_NM = 3000
#: Contacted poly pitch (nm): the width of a finger column.
FINGER_PITCH_NM = 510
#: Spacings (nm) that two shapes of different cells must keep, by GDS layer pair (IHP SG13G2
#: rules): Activ 0.21 (Act.b), GatPoly 0.18 (Gat.b), Cont 0.18 (Cnt.b), Metal1 0.18, Metal2 /
#: Metal3 0.21, Via1 / Via2 0.22, pSD 0.31 (pSD.b), NWell 0.62 (NW.b), NWell to Activ 0.31 (NW.d,
#: the larger of its tie and N+ values), pSD to Activ 0.30 (pSD.j). Every pair is read both ways.
ABUT_RULES: dict[str, dict[tuple[int, int], int]] = {
    IHP: {
        (1, 1): 210, (5, 5): 180, (6, 6): 180, (8, 8): 180, (10, 10): 210, (30, 30): 210,
        (19, 19): 220, (29, 29): 220, (14, 14): 310, (31, 31): 620, (31, 1): 310, (14, 1): 300,
    }
}  # fmt: skip


def _drawing(e: gdsread.Element) -> int | None:
    """BAG draws on datatype 0; the other datatypes are pins and labels."""
    return e.layer if e.datatype == 0 else None


def cell_extent(src: Path, top: str, box_file: Path, tech: Tech) -> CellExtent:
    """Read BAG's GDS of `top` and its box: the distance of the shapes of every layer to the box."""
    return _cell_extent(src, top, box_file, tech, _drawing)


def derive_margins(
    extents: dict[str, CellExtent], pdk: str
) -> dict[str, tuple[int, int]]:
    """The margin (x, y; nm) around BAG's box of every cell so that any two cells of the library
    abut at their boxes without breaking an `ABUT_RULES` spacing (`ir/devicecell.derive_margins`).

    A PMOS cell, whose N-well runs to the box edge, gets half the N-well space and an NMOS cell,
    whose shapes are far inside, gets a negative margin (the box is trimmed to the shapes plus
    half the pSD space).
    """
    return _derive_margins(extents, ABUT_RULES[pdk], MARGIN_GRID_NM)


def resolve_taps(taps: str | None, tap_side: str | None) -> tuple[str, str, bool]:
    """The tap columns and the side of a one-sided column from the `taps` and `tap_side` options
    (the latter is also the template's `tap_side` parameter, so a template set to tap on the left
    taps on the left). `tap_side` both asks for two columns, left / right for one on that side
    unless `taps` says otherwise; unset keeps the default one column on the right. The third
    value is whether a wide device may get both columns instead of one (`cell_taps`): not when a
    side was asked for."""
    side = str(tap_side or "").lower() or None
    if side is not None and side not in TAP_SIDE_VALUES:
        raise DevicesError(f"tap_side={tap_side!r}: one of {', '.join(TAP_SIDE_VALUES)}")
    mode = str(taps or "").lower() or None
    if mode is None:
        mode = "both" if side == "both" else DEFAULT_TAPS
    elif mode == "one" and side == "both":
        mode = "both"
    return mode, side if side in TAP_SIDES else DEFAULT_TAP_SIDE, side not in TAP_SIDES


def cell_taps(taps: str, ng: int) -> str:
    """The tap mode a cell of `ng` fingers is drawn with for the requested `taps`."""
    if taps == "one" and ng * FINGER_PITCH_NM > ONE_TAP_MAX_SPAN_NM:
        return "both"
    return taps




class DevicesError(Exception):
    """The netlist cannot be drawn in devices mode (a message for the user)."""


@dataclass
class PlannedDevice:
    """One transistor of the design netlist."""

    name: str
    nets: dict[str, str]  # D, G, S, B -> net


@dataclass
class DeviceGroup:
    """Identical transistors: one BAG cell, drawn once."""

    block: str  # the cell name (also the library block key)
    polarity: str  # "nmos" | "pmos"
    model: str
    ng: int  # fingers
    w_units: int  # width per finger, BAG resolution units
    l_units: int
    taps: str = "both"  # "both" | "one" | "none": the tap columns of the cell
    tap_side: str = DEFAULT_TAP_SIDE  # the side of the column with taps "one"
    #: the source is tied to the taps with metal inside the cell: one pin `S` for source and bulk
    tied: bool = False
    instances: list[PlannedDevice] = field(default_factory=list)

    @property
    def pins(self) -> list[str]:
        """The pins the cell draws (a `none` cell has no bulk pin, a tied one no `B` either)."""
        if self.tied:
            return list(TIED_PIN_ORDER)
        return [p for p in PIN_ORDER if p != "B" or self.taps != "none"]

    @property
    def w_total_nm(self) -> int:
        return self.w_units * RES_NM * self.ng

    @property
    def l_nm(self) -> int:
        return self.l_units * RES_NM


@dataclass
class DevicePlan:
    cell: str
    ports: list[str]
    groups: dict[str, DeviceGroup]
    #: the netlist the cells implement, standard SPICE, devices on the drawn sizes
    circuit: Netlist
    warnings: list[str]
    #: the converted (standard SPICE) design netlist, sizes as requested
    source_text: str

    def lvs_text(self, cards: list[Any]) -> str:
        """The LVS netlist: the converted circuit with M cards (the form the PDK's LVS reads)."""
        return to_lvs_cards(write_spice(self.circuit), cards)[0]


def _number(dev: Device, key: str, default: float | None = None) -> float:
    v = dev.params.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise DevicesError(f"{dev.name}: parameter {key}={v!r} is not a number")
    return float(v)


def _um(metres: float) -> str:
    return f"{metres * 1e6:.6g}u"


def unsupported_message(bad: list[str]) -> str:
    return (
        "bag devices mode draws only the transistors of BAG's IHP SG13G2 plugin "
        "(sg13_lv_nmos, sg13_lv_pmos; the plugin has MOS rows only: no resistors, capacitors, "
        f"diodes, HV devices or sub-circuits). Cannot draw: {', '.join(bad)}. Use a backend that "
        "draws them (the native engine draws rsil and rppd resistors) or remove them from the "
        "netlist"
    )


def convert_circuit(text: str, pdk: str, top: str | None) -> tuple[Any, Netlist]:
    """Convert a netlist (BAG CDL or standard SPICE) to standard SPICE and return the conversion
    result and the circuit (the top subcircuit). Raises `DevicesError`."""
    if pdk != IHP:
        raise DevicesError(
            f"bag devices mode needs the IHP SG13G2 plugin (BAG's sky130 plugin is not used for "
            f"it), not {pdk!r}"
        )
    try:
        res = standardize(text, pdk=pdk, top=top, source="design netlist")
    except ConvertError as exc:
        raise DevicesError(f"cannot convert the netlist to standard SPICE: {exc}") from exc
    nl = parse_spice(res.text)
    circuit = nl.find_subckt(res.top) or (nl if nl.devices else None)
    if circuit is None:
        raise DevicesError(f"the converted netlist has no subcircuit {res.top!r}")
    return res, circuit


@dataclass
class DrawnMos:
    """A transistor on BAG's units: the device with the drawn sizes, polarity, fingers, width per
    finger and length in resolution units."""

    device: Device
    polarity: str
    ng: int
    w_units: int
    l_units: int


def draw_mos(d: Device, pol: str, snap_l: bool, warnings: list[str]) -> DrawnMos:
    """One transistor to BAG's units: `w` total -> width per finger (`w / ng`) on the 5 nm grid (a
    width that is not on it is snapped, with a `warning:`), `l` must be the one drawn gate length
    unless `snap_l`, which draws that length and warns. Raises `DevicesError`."""
    if len(d.terminals) < 4:
        raise DevicesError(f"{d.name}: a transistor needs 4 terminals")
    if _number(d, "m", 1) != 1:
        raise DevicesError(
            f"{d.name}: multiplier m={d.params['m']} is not supported; use ng (fingers)"
        )
    ng = int(_number(d, "ng", 1))
    w_total, length = _number(d, "w"), _number(d, "l")
    if ng < 1:
        raise DevicesError(f"{d.name}: ng={ng} fingers")
    l_nm = length * 1e9
    l_units = round(l_nm / RES_NM)
    update: dict[str, float] = {}
    if l_units != DRAWN_LCH or abs(l_nm - l_units * RES_NM) > _TOL_NM:
        drawn = DRAWN_LCH * RES_NM * 1e-9
        if not snap_l:
            raise DevicesError(
                f"{d.name}: l={_um(length)} cannot be drawn: BAG's IHP plugin draws only "
                f"lch {DRAWN_LCH} ({_um(drawn)}); set the option snap_l to draw "
                f"{_um(drawn)} instead (the layout then does not implement l={_um(length)})"
            )
        warnings.append(
            f"warning: {d.name}: l={_um(length)} snapped to the drawn {_um(drawn)} (BAG's "
            "IHP plugin draws only that gate length; the layout does not implement the "
            "requested length; the LVS netlist uses the drawn l)"
        )
        update["l"] = drawn
        l_units = DRAWN_LCH
    w_nm = w_total / ng * 1e9
    w_units = round(w_nm / RES_NM)
    if w_units < 1:
        raise DevicesError(f"{d.name}: w={_um(w_total)} with ng={ng} is below BAG's grid")
    if abs(w_nm - w_units * RES_NM) > _TOL_NM:
        drawn_total = w_units * RES_NM * 1e-9 * ng
        warnings.append(
            f"warning: {d.name}: w={_um(w_total)} (ng={ng}, {w_nm:.4g} nm per finger) "
            f"snapped to {_um(drawn_total)} ({w_units * RES_NM} nm per finger on BAG's "
            f"{RES_NM} nm grid); the LVS netlist uses the drawn width"
        )
        update["w"] = drawn_total
    if update:
        d = d.model_copy(update={"params": {**d.params, **update}})
    return DrawnMos(d, pol, ng, w_units, l_units)


def plan_devices(
    text: str,
    pdk: str,
    *,
    top: str | None = None,
    snap_l: bool = False,
    taps: str = DEFAULT_TAPS,
    tap_side: str = DEFAULT_TAP_SIDE,
    widen_taps: bool = True,
) -> DevicePlan:
    """Group the transistors of a netlist into BAG cells. Raises `DevicesError`.

    The netlist (BAG CDL or standard SPICE) is converted to standard SPICE first
    (`ir/netlist_convert.py`), so every device is a PDK primitive with the total `w` and `ng`.
    Per transistor: `w` total -> width per finger (`w / ng`) on BAG's 5 nm grid (a width that is
    not on it is snapped, with a `warning:` per device), `l` must be the one drawn gate length
    (0.13 um) unless `snap_l`, which draws that length and warns per device. Instances with the
    same model, finger width, length and fingers share one cell. `taps` (`TAPS_MODES`) is the
    tap columns of every cell; `one` becomes `both` for a device wider than `ONE_TAP_MAX_SPAN_NM`
    (with a note) and `none` is always a warning.
    """
    if taps not in TAPS_MODES:
        raise DevicesError(f"taps={taps!r}: one of {', '.join(TAPS_MODES)}")
    res, circuit = convert_circuit(text, pdk, top)
    warnings = list(res.warnings)
    groups: dict[str, DeviceGroup] = {}
    bad: list[str] = []
    devices: list[Device] = []
    for d in circuit.devices:
        model = (d.model or "").lower()
        pol = MOS_MODELS.get(model)
        if pol is None:
            bad.append(f"{d.name} ({d.model or 'no model'})")
            devices.append(d)
            continue
        m = draw_mos(d, pol, snap_l, warnings)
        d, ng, w_units, l_units = m.device, m.ng, m.w_units, m.l_units
        devices.append(d)
        dn, gn, sn, bn = d.terminals[:4]
        # source and bulk on one net: the cell ties them inside (needs a tap to tie to)
        tied = sn == bn and taps != "none"
        block = f"bag_{pol}_w{w_units * RES_NM * ng}_l{l_units * RES_NM}_ng{ng}"
        if tied:
            block += TIED_SUFFIX
        g = groups.get(block)
        if g is None:
            g = groups[block] = DeviceGroup(
                block, pol, model, ng, w_units, l_units,
                taps=cell_taps(taps, ng) if widen_taps else taps, tap_side=tap_side, tied=tied,
            )
        nets = {"D": dn, "G": gn, "S": sn, "B": bn}
        g.instances.append(
            PlannedDevice(d.name, {p: nets[p] for p in g.pins} if tied else nets)
        )
    if bad:
        raise DevicesError(unsupported_message(bad))
    if not groups:
        raise DevicesError("the circuit has no devices")
    for g in groups.values():
        if g.taps != taps:
            warnings.append(
                f"note: {g.block}: {g.ng} fingers are further than {ONE_TAP_MAX_SPAN_NM / 1000:g} "
                f"um from a one-sided tap: drawn with taps on both sides (taps={taps})"
            )
    if taps == "none":
        warnings.append(
            "warning: taps=none: the cells have no substrate / N-well tap or drawn bulk pin B; "
            "the bulk must be tied by the neighbouring cells' "
            "taps (or the design's own tap cells); otherwise an NMOS bulk and a PMOS N-well "
            "float and the latch-up rules are not met"
        )
    drawn_circuit = circuit.model_copy(update={"devices": devices})
    return DevicePlan(
        cell=circuit.name or res.top,
        ports=list(circuit.ports),
        groups=groups,
        circuit=drawn_circuit,
        warnings=warnings,
        source_text=res.text,
    )


# ---------------------------------------------------------------------- BAG specs


def cell_specs(group: DeviceGroup, run_root: Path, impl_lib: str) -> dict[str, Any]:
    """The gen_cell specs of one device cell: a single transistor in a `TapWrapper`, taps joined
    to the `B` pin (the substrate for an NMOS, the N-well for a PMOS)."""
    n = group.polarity == "nmos"
    # NMOS: bulk rail below the row, gate wire, then drain / source above; PMOS: gate below,
    # drain / source then the bulk rail above. The rail (`sup`) is drawn with any tap; with the
    # source tied it is the source's wire as well (the pin `S`), so only the drain keeps a wire.
    rail = group.taps != "none"
    ds = "sig" if group.tied else "sig<0:1>"
    row: dict[str, Any] = {
        "mos_type": "nch" if n else "pch",
        "width": group.w_units,
        "threshold": "standard",
        "bot_wires": ["sup", "sig"] if n and rail else ["sig"],
        "top_wires": [ds, "sup"] if not n and rail else [ds],
    }
    return {
        "lay_class": WRAPPER_CLASS,
        "impl_lib": impl_lib,
        "impl_cell": group.block,
        "root_dir": str(run_root),
        "params": {
            "cls_name": CORE_CLASSES[group.polarity],
            "draw_taps": True,
            "taps": group.taps,
            "tap_side": group.tap_side,
            "bulk": "S" if group.tied else "B",
            "rail_in_core": group.tied,
            "box_file": str(run_root / f"{group.block}.box.json"),
            "params": {
                "pinfo": {
                    "lch": group.l_units,
                    "top_layer": 2,
                    "tr_widths": {"sig": {1: 1, 2: 1, 3: 1}, "sup": {1: 1, 2: 1, 3: 1}},
                    "tr_spaces": {},
                    "row_specs": [row],
                },
                "seg": group.ng,
                "tie_source": group.tied,
            },
        },
    }


# ---------------------------------------------------------------------- geometry


def read_cell(
    src: Path,
    top: str,
    tech: Tech,
    out: Path,
    box_file: Path | None = None,
    margin: int | tuple[int, int] = 0,
    pin_names: Sequence[str] = PIN_ORDER,
) -> CellGeometry:
    """Flatten BAG's GDS of `top` into `out` (one cell) and read its box, pins and obstructions
    (`ir/devicecell.read_cell`). Pins are the labelled shapes on a routing layer's label datatype
    (BAG draws a polygon and a text label there); the box is `MOSDeviceWrapper`'s box file (BAG's
    GDS carries no boundary shape). A pin of `pin_names` with no labelled shape is an error."""
    return _read_cell(src, top, tech, out, box_file, margin, pin_names)


# ---------------------------------------------------------------------- library


def write_library(
    plan: DevicePlan,
    cells: dict[str, CellGeometry],
    run: Path,
    *,
    pdk: str,
    tech: Tech,
    lvs_text: str,
    generator: str | None = None,
) -> tuple[DeviceLibrary, list[str]]:
    """Write the device library (`devices.gds`, `devices_pins.gds`, `problem.json`, netlists,
    `devices_preview.gds`, `device_lib.json`) through `DeviceLibraryBuilder`. The preview puts
    every transistor instance side by side in the cell `<cell>_devices`."""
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
                unlaid=["B"] if g.taps == "none" else [],
                pin_order=g.pins if g.tied else None,
            )
        )  # fmt: skip
    return write_device_library(
        entries, run, producer="bag", pdk=pdk, cell=plan.cell, ports=plan.ports, tech=tech,
        source_text=plan.source_text, lvs_text=lvs_text, pin_order=PIN_ORDER, generator=generator,
    )  # fmt: skip


def device_cards(pdk: str) -> list[Any]:
    """The PDK's device cards (how its tools read the standard netlist)."""
    return list(load_pdk(pdk).device_cards)


_SAFE = re.compile(r"\W")


def impl_lib_for(cell: str) -> str:
    return "AICDO_" + _SAFE.sub("_", cell).upper()
