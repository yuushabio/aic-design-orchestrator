"""Schematic creation from an IR Netlist: grid placement, labelled wire stubs, pins."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from aicdo.backends.virtuoso.common import CellView, open_cv
from aicdo.backends.virtuoso.session import SkillError, SkillSession
from aicdo.ir.netlist import Device, Netlist

# model-less defaults by SPICE kind; override/extend with the `symbol_map` setting
DEFAULT_PINS = {"M": ["D", "G", "S", "B"], "R": ["PLUS", "MINUS"], "C": ["PLUS", "MINUS"]}
DEFAULT_SYMBOLS: dict[str, dict[str, Any]] = {
    "kind:R": {"lib": "analogLib", "cell": "res", "pins": ["PLUS", "MINUS"]},
    "kind:C": {"lib": "analogLib", "cell": "cap", "pins": ["PLUS", "MINUS"]},
}
PORT_SYMBOL = {"input": "ipin", "output": "opin", "inputOutput": "iopin"}


class UnmappedDevice(SkillError):
    pass


@dataclass
class Spec:
    lib: str
    cell: str
    view: str
    pins: list[str]
    offsets: dict[str, list[float]]


def pick_top(nl: Netlist, name: str) -> Netlist:
    if name and (sub := nl.find_subckt(name)) is not None:
        return sub
    if not nl.name and len(nl.subckts) == 1:
        return nl.subckts[0]
    return nl


def resolve_symbol(dev: Device, symbol_map: dict[str, Any]) -> Spec:
    entry = None
    for key in (dev.model or "", dev.name, f"kind:{dev.kind}"):
        if key and key in symbol_map:
            entry = symbol_map[key]
            break
    if entry is None:
        entry = DEFAULT_SYMBOLS.get(f"kind:{dev.kind}")
    if entry is None:
        raise UnmappedDevice(
            f"no symbol for device {dev.name} (model {dev.model!r}); add it to 'symbol_map'"
        )
    pins = list(entry.get("pins") or DEFAULT_PINS.get(dev.kind, []))
    if len(pins) != len(dev.terminals):
        raise UnmappedDevice(
            f"device {dev.name}: symbol has pins {pins}, device has {len(dev.terminals)} terminals"
        )
    return Spec(
        entry["lib"], entry["cell"], entry.get("view", "symbol"), pins, entry.get("pin_offsets", {})
    )


def check_mappable(top: Netlist, symbol_map: dict[str, Any]) -> list[Spec]:
    return [resolve_symbol(d, symbol_map) for d in top.devices]


def _pin_offset(session: SkillSession, spec: Spec, pin: str) -> list[float]:
    if pin in spec.offsets:
        return [float(v) for v in spec.offsets[pin]]
    # centre of the symbol pin's bounding box relative to the master origin (instance at R0)
    expr = (
        f'let((m t b) m=dbOpenCellViewByType("{spec.lib}" "{spec.cell}" "{spec.view}" nil "r") '
        f't=car(setof(x m~>terminals x~>name=="{pin}")) b=car(t~>pins)~>fig~>bBox '
        "list((xCoord(car(b))+xCoord(cadr(b)))/2.0 (yCoord(car(b))+yCoord(cadr(b)))/2.0))"
    )
    res = session.call("evalstring", expr)
    if not res:
        raise SkillError(f"cannot find pin {pin!r} on symbol")
    return [float(res[0]), float(res[1])]


def create_schematic(
    session: SkillSession,
    cv: CellView,
    top: Netlist,
    symbol_map: dict[str, Any],
    *,
    pitch: float = 5.0,
    columns: int = 4,
    stub: float = 0.5,
    port_directions: dict[str, str] | None = None,
) -> tuple[int, list[str]]:
    """Build the schematic; returns (check error count, messages)."""
    specs = check_mappable(top, symbol_map)
    handle = open_cv(session, cv, "w", "schematic")
    masters: dict[tuple[str, str, str], Any] = {}

    def stub_wire(point: list[float], net: str, outward: float) -> None:
        end = [point[0] + outward, point[1]]
        wire = session.call(
            "schCreateWire", handle, "route", "full", [point, end], 0.0625, 0.0625, 0.0
        )
        session.call(
            "schCreateWireLabel", handle, wire, end, net,
            "lowerCenter" if outward >= 0 else "lowerRight", "R0", "stick", 0.0625, None,
        )  # fmt: skip

    for i, (dev, spec) in enumerate(zip(top.devices, specs, strict=True)):
        key = (spec.lib, spec.cell, spec.view)
        if key not in masters:
            masters[key] = open_cv(session, CellView(*key), "r", None)
        origin = [(i % columns) * pitch, -(i // columns) * pitch]
        session.call("schCreateInst", handle, masters[key], dev.name, origin, "R0")
        for pin, net in zip(spec.pins, dev.terminals, strict=True):
            off = _pin_offset(session, spec, pin)
            point = [origin[0] + off[0], origin[1] + off[1]]
            stub_wire(point, net, stub if off[0] >= 0 else -stub)

    dirs = port_directions or {}
    pin_masters: dict[str, Any] = {}
    for j, port in enumerate(top.ports):
        direction = dirs.get(port, "inputOutput")
        sym = PORT_SYMBOL.get(direction)
        if sym is None:
            raise SkillError(f"port {port}: bad direction {direction!r}")
        if sym not in pin_masters:
            pin_masters[sym] = open_cv(session, CellView("basic", sym, "symbol"), "r", None)
        at = [-pitch, -j * 1.0]
        session.call("schCreatePin", handle, pin_masters[sym], port, direction, False, at, "R0")
        stub_wire(at, port, stub)

    check = session.call("schCheck", handle)
    errors = _check_errors(check)
    session.call("dbSave", handle)
    for m in [*masters.values(), *pin_masters.values()]:
        session.call("dbClose", m)
    session.call("dbClose", handle)
    msgs = [f"created {cv} with {len(top.devices)} instance(s), {len(top.ports)} pin(s)"]
    msgs.append(f"schCheck: {errors} error(s)")
    return errors, msgs


def _check_errors(check: Any) -> int:
    """schCheck returns (errors warnings) or a bare count."""
    if isinstance(check, (list, tuple)):
        return int(check[0]) if check else 0
    return int(check or 0)
