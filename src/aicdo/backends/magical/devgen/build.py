# ruff: noqa: UP031, E501, SIM115
"""The IHP device generator's two entry points: netlist device -> device spec, specs -> GDS.

`device_spec` reads one netlist device (model, parameters in SI units, terminals) the way the
native engine does for its own devices; `generate` runs the generators of the specs and writes
`devices.gds` plus the block abstracts.
"""

from __future__ import annotations

from typing import Any

from . import rules as R
from .capacitor import CapError, MimCapacitor
from .device import Device
from .geom import write_gds
from .mosfet import MosError, Mosfet
from .resistor import ResError, Resistor

#: netlist model (lower case) -> (kind, device type). One place that names the IHP models.
MODELS: dict[str, tuple[str, str]] = {
    "sg13_lv_nmos": ("mos", "nmos"),
    "sg13_lv_pmos": ("mos", "pmos"),
    "sg13_hv_nmos": ("mos", "nmoshv"),
    "sg13_hv_pmos": ("mos", "pmoshv"),
    "rsil": ("res", "rsil"),
    "res_rsil": ("res", "rsil"),
    "rppd": ("res", "rppd"),
    "res_rppd": ("res", "rppd"),
    "rhigh": ("res", "rhigh"),
    "res_rhigh": ("res", "rhigh"),
    "cap_cmim": ("cap", "cmim"),
    "cmim": ("cap", "cmim"),
}
#: terminal names of the pins, in netlist terminal order
PINS = {"mos": ("D", "G", "S", "B"), "res": ("1", "2"), "cap": ("PLUS", "MINUS")}


def _nm(v_m: float) -> int:
    return int(round(v_m * 1e9))


def _num(name: str, params: dict[str, Any], key: str, default: float | None = None) -> float:
    v = params.get(key, default)
    if v is None:
        raise ValueError("%s: parameter %s is missing" % (name, key))
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise ValueError("%s: parameter %s=%r is not a number" % (name, key, v))
    return float(v)


def device_spec(
    name: str, model: str, params: dict[str, Any], terminals: list[str]
) -> tuple[str, str, dict[str, Any], dict[str, str]]:
    """`(kind, block, params, nets)` of a netlist device of the IHP models in `MODELS`.

    `params` are the netlist's (w, l in metres, ng, b, m); `nets` maps pin name -> net. Raises
    `ValueError` for a device outside what the generators draw (`m` != 1, too few terminals).
    """
    key = model.lower()
    if key not in MODELS:
        raise ValueError(
            "%s: model %r is not an IHP device the MAGICAL generator draws" % (name, model)
        )
    kind, typ = MODELS[key]
    if int(_num(name, params, "m", 1)) != 1:
        raise ValueError(
            "%s: multiplier m != 1 is not supported (%s); use the device's own parameters"
            % (name, "ng" if kind == "mos" else "a bigger device or several instances")
        )
    pins = PINS[kind]
    need = len(pins) if kind == "mos" else 2
    if len(terminals) < need:
        raise ValueError("%s: %s needs %d terminals, got %d" % (name, model, need, len(terminals)))
    w, length = _num(name, params, "w"), _num(name, params, "l")
    w_nm, l_nm = _nm(w), _nm(length)
    if kind == "mos":
        ng = int(_num(name, params, "ng", 1))
        tied = terminals[3] == terminals[2]
        block = "%s_w%d_l%d_ng%d%s" % (typ, w_nm, l_nm, ng, "_t" if tied else "_b")
        nets = {"D": terminals[0], "G": terminals[1], "S": terminals[2]}
        if not tied:
            nets["B"] = terminals[3]
        p = {
            "polarity": typ[0],
            "hv": typ.endswith("hv"),
            "w": w,
            "l": length,
            "ng": ng,
            "tied": tied,
        }
        return kind, block, p, nets
    if kind == "res":
        b = int(_num(name, params, "b", 0))
        block = "%s_w%d_l%d_b%d" % (typ, w_nm, l_nm, b)
        p = {"pcell": typ, "w": w, "l": length, "b": b}
        return kind, block, p, {"1": terminals[0], "2": terminals[1]}
    block = "%s_w%d_l%d" % (typ, w_nm, l_nm)
    return (
        kind,
        block,
        {"pcell": typ, "w": w, "l": length},
        {"PLUS": terminals[0], "MINUS": terminals[1]},
    )


def lvs_params(model: str, params: dict[str, Any]) -> dict[str, float]:
    """Parameters the drawn device has that the netlist leaves out and the LVS deck compares: the
    poly space `ps` of a meander (the deck extracts 0.18 um and compares it; xschem's netlist
    has no `ps`)."""
    kind, _ = MODELS.get(model.lower(), ("", ""))
    if kind == "res" and int(params.get("b", 0) or 0) >= 1 and "ps" not in params:
        return {"ps": R.RES_PS * 1e-9}
    return {}


def generate(specs: list[dict[str, Any]], out_gds: str) -> dict[str, Any]:
    """`specs`: device specs (`block`, `kind`, `w`, `l` in metres and the kind's parameters).

    Returns `{"blocks": {block: abstract}, "w_eff": {block: drawn total W in nm}}` and writes
    the cells to `out_gds`. MOS `w` is the total width: the finger width is `w / ng` (snapped to
    the 5 nm grid; `w_eff` reports the drawn total when it differs from the netlist's).
    """
    cells, blocks, w_eff = [], {}, {}
    for spec in specs:
        kind, block = spec.get("kind", "mos"), spec["block"]
        dev: Device
        if kind == "mos":
            nf = int(spec["ng"])
            w_total = _nm(float(spec["w"]))
            finger = R.snap(w_total / float(nf))
            dev = Mosfet(
                spec["polarity"] == "n", block, finger, _nm(float(spec["l"])), nf,
                hv=bool(spec.get("hv", False)),
            )  # fmt: skip
            if finger * nf != w_total:
                w_eff[block] = finger * nf
        elif kind == "res":
            dev = Resistor(
                spec["pcell"],
                block,
                _nm(float(spec["w"])),
                _nm(float(spec["l"])),
                int(spec.get("b", 0)),
            )
        elif kind == "cap":
            dev = MimCapacitor(block, _nm(float(spec["w"])), _nm(float(spec["l"])))
        else:
            raise ValueError(
                "MAGICAL IHP device generation does not draw %r devices: %s" % (kind, block)
            )
        cells.append(dev.cell)
        blocks[block] = dev.abstract(block)
    write_gds(out_gds, cells)
    return {"blocks": blocks, "w_eff": w_eff}


__all__ = ["CapError", "MODELS", "MosError", "ResError", "device_spec", "generate", "lvs_params"]
