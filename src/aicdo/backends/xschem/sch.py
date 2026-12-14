"""Writer producing xschem `.sch`/`.sym` files from the neutral Netlist IR.

Placement is a plain grid; every terminal gets a `lab_pin` label on the pin location, so
connectivity is by net name and no wires are drawn.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from aicdo.backends.xschem.symbols import (
    GENERIC,
    LABEL_SYMBOL,
    PIN_SYMBOLS,
    SymbolSpec,
    table_for,
)
from aicdo.ir.netlist import Device, Netlist, format_value

HEADER = "v {xschem version=3.4.7 file_version=1.2\n}\nG {}\nK {}\nV {}\nS {}\nE {}\n"
_COLS = 5
_X_PITCH = 240
_ROW_GAP = 100

_IN_RE = re.compile(r"^(in|vin|ip|inp|inn|clk|en|vb|vbias|ib|ibias|bias)", re.I)
_OUT_RE = re.compile(r"^(out|vout|o|op|outp|outn)", re.I)


class UnmappedDevice(ValueError):
    """A device whose model has no known xschem symbol."""


def port_direction(name: str) -> str:
    if re.match(r"^(vdd|vss|gnd|avdd|avss|dvdd|dvss|vcc|vee)", name, re.I):
        return "inout"
    if _OUT_RE.match(name):
        return "out"
    if _IN_RE.match(name):
        return "in"
    return "inout"


def _esc(value: str) -> str:
    out = value.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
    return f'"{out}"' if re.search(r"\s", out) else out


def props(attrs: dict[str, str]) -> str:
    return "{" + " ".join(f"{k}={_esc(v)}" for k, v in attrs.items()) + "}"


def _component(sym: str, x: float, y: float, rot: int, flip: int, attrs: dict[str, str]) -> str:
    return f"C {{{sym}}} {x:g} {y:g} {rot} {flip} {props(attrs)}\n"


@dataclass
class _Placed:
    sym: SymbolSpec
    device: Device
    attrs: dict[str, str]


def subckt_symbol(name: str, pin_names: list[str]) -> str:
    """A minimal `.sym` for a sub-circuit; pins on the left edge, 20 units apart."""
    n = max(len(pin_names), 1)
    bottom = 20 * (n - 1) + 10
    k_block = 'K {type=subcircuit\nformat="@name @pinlist @symname"\ntemplate="name=x1"\n}\n'
    lines = [
        HEADER.replace("K {}\n", k_block, 1),
        f"B 4 -20 -10 20 {bottom:g} {{}}\n",
        "T {@symname} 0 -25 0 0 0.2 0.2 {}\n",
        f"T {{@name}} 0 {bottom + 5:g} 0 0 0.2 0.2 {{}}\n",
    ]
    for i, p in enumerate(pin_names):
        y = 20 * i
        lines.append(f"B 5 -22.5 {y - 2.5:g} -17.5 {y + 2.5:g} {{name={p} dir=inout}}\n")
        lines.append(f"T {{{p}}} -15 {y - 4:g} 0 0 0.15 0.15 {{}}\n")
    return "".join(lines)


def _device_attrs(d: Device, spec: SymbolSpec) -> dict[str, str]:
    name = d.name
    if spec.defaults.get("spiceprefix") == "X" and name[:1].upper() == "X" and len(name) > 1:
        name = name[1:]  # xschem re-adds the prefix when netlisting
    attrs: dict[str, str] = {"name": name}
    if d.model and spec.symbol.startswith(("sg13g2_pr/", "sg13g2")):
        attrs["model"] = d.model
    attrs.update(spec.defaults)
    for k, v in d.params.items():
        if k in spec.skip_params:
            continue
        attrs[k] = format_value(v)
    if spec.symbol.startswith("devices/") and "value" in d.params:
        attrs["value"] = format_value(d.params["value"])
    return attrs


def _grid(
    placed: list[tuple[SymbolSpec, float]],
) -> list[tuple[float, float]]:
    """Origins for each symbol (with its height) on a row-wrapped grid."""
    pos: list[tuple[float, float]] = []
    y = 0.0
    row_h = 0.0
    for i, (_spec, h) in enumerate(placed):
        col = i % _COLS
        if i and col == 0:
            y += row_h + _ROW_GAP
            row_h = 0.0
        pos.append((col * _X_PITCH, y))
        row_h = max(row_h, h)
    return pos


def _spec_height(spec: SymbolSpec) -> float:
    ys = [p[1] for p in spec.pins]
    return (max(ys) - min(ys)) + 60 if ys else 60


def render_schematic(
    top: Netlist,
    pdk: str | None = None,
    sub_symbols: dict[str, list[str]] | None = None,
) -> str:
    """Render one schematic. `sub_symbols` maps sub-circuit model name -> pin names."""
    table = table_for(pdk)
    subs = {k.lower(): v for k, v in (sub_symbols or {}).items()}
    specs: list[tuple[Device, SymbolSpec, str]] = []
    for d in top.devices:
        model = (d.model or "").lower()
        if d.kind == "X" and model not in table:
            sym_file = f"{d.model}.sym"
            pins = subs.get(model) or [f"p{i + 1}" for i in range(len(d.terminals))]
            ys = tuple((-20.0, 20.0 * i) for i in range(len(pins)))
            specs.append((d, SymbolSpec(sym_file, ys), sym_file))
            continue
        spec = table.get(model) if model else None
        if spec is None and not model and d.kind in GENERIC:
            spec = GENERIC.get(d.kind)
        if spec is None:
            raise UnmappedDevice(
                f"no xschem symbol for device {d.name!r} (model {d.model!r}, pdk {pdk!r})"
            )
        specs.append((d, spec, spec.symbol))
    for d, spec, _ in specs:
        if len(d.terminals) != len(spec.pins):
            raise UnmappedDevice(
                f"device {d.name!r}: {len(d.terminals)} terminals but symbol "
                f"{spec.symbol} has {len(spec.pins)} pins"
            )

    out = [HEADER]
    # port column
    for i, port in enumerate(top.ports):
        sym = PIN_SYMBOLS[port_direction(port)]
        out.append(_component(sym, -400, 60 * i, 0, 0, {"name": f"p{i + 1}", "lab": port}))
    n = 0
    origins = _grid([(s, _spec_height(s)) for _, s, _ in specs])
    for (d, spec, sym_ref), (ox, oy) in zip(specs, origins, strict=True):
        # y offset so the symbol's topmost pin sits at oy
        miny = min((p[1] for p in spec.pins), default=0.0)
        px0, py0 = ox, oy - miny
        is_sub = sym_ref.endswith(".sym") and not sym_ref.startswith(("sg13g2_pr/", "devices/"))
        attrs = {"name": d.name} if is_sub else _device_attrs(d, spec)
        if is_sub:
            for k, v in d.params.items():
                attrs[k] = format_value(v)
        out.append(_component(sym_ref, px0, py0, 0, 0, attrs))
        for term, (dx, dy) in zip(d.terminals, spec.pins, strict=True):
            n += 1
            flip = 1 if dx < 0 else 0
            out.append(
                _component(
                    LABEL_SYMBOL, px0 + dx, py0 + dy, 0, flip, {"name": f"l{n}", "lab": term}
                )
            )
    return "".join(out)


def render_project(
    root: Netlist, name: str, pdk: str | None = None
) -> tuple[Netlist, dict[str, str]]:
    """Render the top plus every referenced sub-circuit.

    Returns (top netlist, {filename: text}); the top schematic is `<name>.sch`.
    """
    top = pick_top(root, name)
    defs: dict[str, Netlist] = {}

    def collect(nl: Netlist) -> None:
        for s in nl.subckts:
            defs[s.name.lower()] = s
            collect(s)

    collect(root)
    files: dict[str, str] = {}
    done: set[str] = set()
    sub_pins = {k: list(v.ports) for k, v in defs.items()}

    def emit(nl: Netlist, stem: str) -> None:
        files[f"{stem}.sch"] = render_schematic(nl, pdk, sub_pins)
        for d in nl.devices:
            if d.kind != "X" or not d.model or d.model.lower() in table_for(pdk):
                continue
            key = d.model.lower()
            if key in done:
                continue
            done.add(key)
            sub = defs.get(key)
            pins = sub.ports if sub else [f"p{i + 1}" for i in range(len(d.terminals))]
            files[f"{d.model}.sym"] = subckt_symbol(d.model, list(pins))
            if sub is not None and sub is not top:
                emit(sub, d.model)

    emit(top, name)
    return top, files


def pick_top(root: Netlist, name: str) -> Netlist:
    if root.name:
        return root
    for s in root.subckts:
        if s.name.lower() == name.lower():
            return s
    if root.subckts and not root.devices:
        return root.subckts[-1]
    return root
