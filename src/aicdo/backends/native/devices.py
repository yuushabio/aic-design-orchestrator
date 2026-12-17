"""Netlist -> device specs (IHP PCell parameters) -> `PlacementProblem` from a device library."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from aicdo.ir.cellspec import Constraints, PlacementStyle, SymmetryPair, matching_group_notes
from aicdo.ir.devicelib_builder import net_kind
from aicdo.ir.netlist import Device, Netlist, header_ports, write_spice
from aicdo.ir.physical import (
    Block,
    InstanceDef,
    LayerRect,
    Net,
    Pin,
    PinRef,
    PlacementProblem,
    Rect,
    Tech,
)
from aicdo.pdks.model import load_pdk

IHP_PDK = "ihp-sg13g2"
SKY130_PDK = "sky130A"
NMOS_MODELS = {"sg13_lv_nmos", "sg13_hv_nmos"}
PMOS_MODELS = {"sg13_lv_pmos", "sg13_hv_pmos"}
#: thick-gate-oxide (high-voltage) transistor models: the `*HV` PCells
HV_MODELS = {"sg13_hv_nmos", "sg13_hv_pmos"}
RES_MODELS = {"rsil": "rsil", "rppd": "rppd", "res_rsil": "rsil", "res_rppd": "rppd"}
CAP_MODELS = {"cap_cmim": "cmim"}


@dataclass(frozen=True)
class DeviceLib:
    """The devices the native engine can generate on one PDK, and how its netlists spell them."""

    pdk: str
    nmos: frozenset[str]
    pmos: frozenset[str]
    res: dict[str, str]
    fingers: str  # netlist parameter holding the finger count
    mult: tuple[str, ...]  # multiplier parameters (m, mult): drawn as extra fingers
    #: True when plain numbers in w / l are micrometres (sky130 style), not metres
    um_numbers: bool
    supported: str
    #: high-voltage (thick gate oxide) transistor models, a subset of `nmos | pmos`
    hv: frozenset[str] = frozenset()
    #: capacitor model -> PCell name (a PDK without a capacitor generator leaves it empty)
    cap: dict[str, str] = field(default_factory=dict)

    def models(self) -> frozenset[str]:
        """Every model name the engine draws on this PDK."""
        return self.nmos | self.pmos | frozenset(self.res) | frozenset(self.cap)


LIBS: dict[str, DeviceLib] = {
    IHP_PDK: DeviceLib(
        IHP_PDK,
        frozenset(NMOS_MODELS),
        frozenset(PMOS_MODELS),
        RES_MODELS,
        "ng",
        ("m",),
        False,
        "sg13_lv_nmos, sg13_lv_pmos, sg13_hv_nmos, sg13_hv_pmos, rsil, rppd, cap_cmim",
        frozenset(HV_MODELS),
        CAP_MODELS,
    ),
    SKY130_PDK: DeviceLib(
        SKY130_PDK,
        frozenset({"sky130_fd_pr__nfet_01v8"}),
        frozenset({"sky130_fd_pr__pfet_01v8"}),
        {},
        "nf",
        ("m", "mult"),
        True,
        "sky130_fd_pr__nfet_01v8, sky130_fd_pr__pfet_01v8",
    ),
}


def device_lib(pdk: str | None) -> DeviceLib:
    """The device library of a PDK (the IHP one when the PDK is unknown or None)."""
    if pdk and pdk.lower() in {"sky130a", "sky130", "sky130b"}:
        return LIBS[SKY130_PDK]
    return LIBS[IHP_PDK]


class DeviceError(ValueError):
    """The netlist has a device the native engine cannot generate."""


@dataclass
class DeviceSpec:
    """One netlist device: what to generate (`script_spec`) and how it connects (`nets`)."""

    name: str
    block: str
    kind: str  # "mos" | "res" | "cap" | "abstract"
    params: dict[str, Any]
    nets: dict[str, str] = field(default_factory=dict)  # pin name -> net name
    #: terminals of the device card the layout cell has no pin for (a resistor's body): pin -> net
    body: dict[str, str] = field(default_factory=dict)

    def script_spec(self) -> dict[str, Any]:
        return {"block": self.block, "kind": self.kind, **self.params}


def _num(d: Device, key: str, default: float | None = None) -> float:
    v = d.params.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise DeviceError(f"{d.name}: parameter {key}={v!r} is not a number")
    return float(v)


def _nm(v: float) -> int:
    return round(v * 1e9)


def _len_nm(v: float, lib: DeviceLib) -> int:
    """A w / l value in nm. sky130 netlists give plain micrometres (`w=4`); values below 1e-3
    are metres (`w=4u` parses to 4e-6)."""
    if lib.um_numbers and abs(v) >= 1e-3:
        return round(v * 1e3)
    return round(v * 1e9)


def resistor_nets(d: Device, model: str, pdk: str) -> tuple[dict[str, str], dict[str, str]]:
    """Pin -> net of a resistor card, read with the PDK's device card (`device_cards`: IHP
    `X.. p n b rppd`), as `(laid-out pins 1 / 2 / B, unlaid pins)`. The cell draws a substrate
    tap for the body (`B`), so every terminal of the card is a pin and nothing is unlaid. Raises
    `DeviceError` for a card with too few nodes or a model the PDK has no card for."""
    card = load_pdk(pdk).device_card(model)
    if card is None:
        raise DeviceError(f"{d.name}: the PDK {pdk} declares no device card for {model!r}")
    by_role = dict(zip(card.terminals, d.terminals, strict=False))
    if "p" not in by_role or "n" not in by_role:
        raise DeviceError(
            f"{d.name}: a {model} resistor needs {len(card.terminals)} terminals "
            f"({' '.join(card.terminals)}), got {len(d.terminals)}"
        )
    pins = {"1": by_role["p"], "2": by_role["n"]}
    if "b" in by_role:
        pins["B"] = by_role["b"]
    return pins, {}


def capacitor_nets(d: Device, model: str, pdk: str) -> dict[str, str]:
    """Pin -> net of a capacitor card, read with the PDK's device card (IHP `X.. p n cap_cmim`;
    `p` is the top plate, the PCell's `PLUS`, `n` the bottom plate, `MINUS`). Raises
    `DeviceError` for a card with too few nodes or a model the PDK has no card for."""
    card = load_pdk(pdk).device_card(model)
    if card is None:
        raise DeviceError(f"{d.name}: the PDK {pdk} declares no device card for {model!r}")
    by_role = dict(zip(card.terminals, d.terminals, strict=False))
    if "p" not in by_role or "n" not in by_role:
        raise DeviceError(
            f"{d.name}: a {model} capacitor needs {len(card.terminals)} terminals "
            f"({' '.join(card.terminals)}), got {len(d.terminals)}"
        )
    return {"PLUS": by_role["p"], "MINUS": by_role["n"]}


def multiplier(d: Device, lib: DeviceLib) -> int:
    """The multiplier of a device (`m`, and `mult` on sky130, multiplied), a positive integer."""
    total = 1
    for key in lib.mult if lib.mult else ("m",):
        pkey = next((k for k in d.params if k.lower() == key), key)  # names are case-insensitive
        v = _num(d, pkey, 1)
        if v < 1 or abs(v - round(v)) > 1e-9:
            raise DeviceError(f"{d.name}: multiplier {key}={v:g} is not a positive integer")
        total *= round(v)
    return total


def expand_multipliers(circuit: Netlist, pdk: str | None = None) -> tuple[Netlist, list[str]]:
    """Resistors and capacitors with `m > 1` become `m` parallel devices `<name>_m<k>` (`m=1`):
    their PCells have no finger count to draw the multiplier with (transistors do, see
    `specs_from_netlist`). Returns the circuit and the names of the devices that were expanded."""
    lib = device_lib(pdk)
    devices: list[Device] = []
    expanded: list[str] = []
    for d in circuit.devices:
        model = (d.model or "").lower()
        m = multiplier(d, lib) if model in lib.res or model in lib.cap else 1
        if m == 1:
            devices.append(d)
            continue
        expanded.append(d.name)
        params = {k: v for k, v in d.params.items() if k.lower() not in lib.mult}
        for k in range(m):
            devices.append(d.model_copy(update={"name": f"{d.name}_m{k}", "params": params}))
    if not expanded:
        return circuit, []
    return circuit.model_copy(update={"devices": devices}), expanded


def remap_constraints(
    constraints: Constraints | None, instances: list[str]
) -> tuple[Constraints | None, list[str]]:
    """Constraints with the devices `expand_multipliers` split into `<dev>_m<k>` copies mapped
    onto the copies, plus warnings. A name that is an instance is kept; a name with copies means
    all of them. Symmetry pair (A, B): pairs (A_mk, B_mk) per copy (unequal counts: the first
    min(nA, nB) copies are paired and the rest left out, with a warning; (A, A): each copy
    self-symmetric). Matching groups, alignment and ordering list every copy; a fixed position
    cannot hold for several copies and is dropped with a warning. Unknown names stay as written."""
    if constraints is None:
        return None, []
    out, warns = _remap_copies(constraints, instances)
    return out, [*matching_group_notes(constraints, styles=set(PlacementStyle), path=False), *warns]


def _remap_copies(
    constraints: Constraints, instances: list[str]
) -> tuple[Constraints | None, list[str]]:
    have = set(instances)
    copies: dict[str, list[str]] = {}
    for n in instances:
        m = re.fullmatch(r"(.+)_m(\d+)", n)
        if m and m.group(1) not in have:
            copies.setdefault(m.group(1), []).append(n)
    for v in copies.values():
        v.sort(key=lambda n: int(n.rsplit("_m", 1)[1]))
    if not copies:
        return constraints, []
    warns: list[str] = []

    def of(name: str) -> list[str]:
        return copies.get(name, [name])

    def many(names: list[str]) -> list[str]:
        return [c for n in names for c in of(n)]

    out = constraints.model_copy(deep=True)
    pairs: list[SymmetryPair] = []
    for p in out.symmetry_pairs:
        if (p.a not in copies and p.b not in copies) or not (
            (p.a in have or p.a in copies) and (p.b in have or p.b in copies)
        ):
            pairs.append(p)  # no copies involved, or an unknown name: the consumer reports it
            continue
        ca, cb = of(p.a), of(p.b)
        if p.a == p.b:
            warns.append(
                f"warning: symmetry (self) of {p.a}, split into {len(ca)} parallel copies: "
                "each copy is made self-symmetric"
            )
            pairs += [p.model_copy(update={"a": c, "b": c}) for c in ca]
            continue
        if len(ca) != len(cb):
            k = min(len(ca), len(cb))
            warns.append(
                f"warning: symmetry pair ({p.a}, {p.b}): {p.a} has {len(ca)} copy(ies), {p.b} "
                f"has {len(cb)} (m differs); only the first {k} copies are paired, the rest "
                "are left without a symmetry partner"
            )
            ca, cb = ca[:k], cb[:k]
        else:
            warns.append(
                f"symmetry pair ({p.a}, {p.b}) mapped onto {len(ca)} copy pair(s) "
                f"({p.a}_m<k>, {p.b}_m<k>)"
            )
        pairs += [p.model_copy(update={"a": x, "b": y}) for x, y in zip(ca, cb, strict=True)]
    out.symmetry_pairs = pairs
    out.self_symmetric = many(out.self_symmetric)
    for grp in out.symmetry_groups:
        gp: list[SymmetryPair] = []
        for p in grp.pairs:
            if p.a != p.b and p.a not in copies and p.b not in copies:
                gp.append(p)
            elif p.a == p.b:
                gp += [p.model_copy(update={"a": c, "b": c}) for c in of(p.a)]
            else:  # as the flat pairs: copy k with copy k, the unequal rest left out
                gp += [
                    p.model_copy(update={"a": x, "b": y})
                    for x, y in zip(of(p.a), of(p.b), strict=False)
                ]
        grp.pairs = gp
        grp.self_symmetric = many(grp.self_symmetric)
    for g in out.matching_groups:
        g.devices = many(g.devices)
    for al in out.alignment:
        al.devices = many(al.devices)
    for o in out.ordering:
        o.devices = many(o.devices)
    kept = []
    for f in out.fixed:
        if f.device in copies:
            warns.append(
                f"warning: fixed position of {f.device} dropped: it is split into "
                f"{len(copies[f.device])} parallel copies that cannot share one position"
            )
        else:
            kept.append(f)
    out.fixed = kept
    return out, warns


def specs_from_netlist(nl: Netlist, pdk: str | None = None) -> list[DeviceSpec]:
    """Device specs of a flat (sub)circuit. Raises `DeviceError` for unsupported devices."""
    lib = device_lib(pdk)
    out: list[DeviceSpec] = []
    for d in nl.devices:
        model = (d.model or "").lower()
        if model in lib.nmos | lib.pmos:
            if len(d.terminals) < 4:
                raise DeviceError(f"{d.name}: a transistor needs 4 terminals")
            pol = "n" if model in lib.nmos else "p"
            w, length = _num(d, "w"), _num(d, "l")
            ng = int(_num(d, lib.fingers, 1))
            mult = multiplier(d, lib)
            dn, gn, sn, bn = d.terminals[:4]
            tied = bn == sn
            w_nm, l_nm = _len_nm(w, lib), _len_nm(length, lib)
            # m parallel transistors are drawn as one device with ng * m fingers of the same
            # width and length (shared diffusion strips, one gate bar): the drawn total W is
            # w * m, which is what the LVS reader makes of a card with m (W * M)
            ng_tot = ng * mult
            hv = model in lib.hv
            block = f"{'nmos' if pol == 'n' else 'pmos'}{'hv' if hv else ''}"
            block += f"_w{w_nm * mult}_l{l_nm}_ng{ng_tot}"
            block += "_t" if tied else "_b"
            nets = {"D": dn, "G": gn, "S": sn}
            if not tied:
                nets["B"] = bn
            params: dict[str, Any] = {
                "polarity": pol,
                "w": w * mult,
                "l": length,
                "ng": ng_tot,
                "tied": tied,
                "hv": hv,
            }
            if mult != 1:
                params["m"] = mult
            if lib.pdk == SKY130_PDK:
                params.update(w_nm=w_nm * mult, l_nm=l_nm)
            out.append(DeviceSpec(d.name, block, "mos", params, nets))
        elif model in lib.res:
            pcell = lib.res[model]
            if multiplier(d, lib) != 1:
                raise DeviceError(
                    f"{d.name}: m != 1 reaches the device list of a {model} resistor; "
                    "expand_multipliers writes it as m parallel devices first"
                )
            nets, body = resistor_nets(d, pcell, lib.pdk)
            w, length = _num(d, "w"), _num(d, "l")
            block = f"{pcell}_w{_nm(w)}_l{_nm(length)}"
            out.append(
                DeviceSpec(
                    d.name,
                    block,
                    "res",
                    {"pcell": pcell, "w": w, "l": length, "tap": "B" in nets},
                    nets,
                    body,
                )
            )
        elif model in lib.cap:
            pcell = lib.cap[model]
            if multiplier(d, lib) != 1:
                raise DeviceError(
                    f"{d.name}: m != 1 reaches the device list of a {model} capacitor; "
                    "expand_multipliers writes it as m parallel devices first"
                )
            w, length = _num(d, "w"), _num(d, "l")
            if max(w, length) >= 1e-3:
                raise DeviceError(
                    f"{d.name}: {model} w={w:g} l={length:g} are metres; write units (w=15u)"
                )
            cap_nets = capacitor_nets(d, model, lib.pdk)
            block = f"{pcell}_w{_nm(w)}_l{_nm(length)}"
            out.append(
                DeviceSpec(d.name, block, "cap", {"pcell": pcell, "w": w, "l": length}, cap_nets)
            )
        else:
            raise DeviceError(
                f"{d.name}: model {d.model!r} is not supported by the native engine on "
                f"{lib.pdk} (supported: {lib.supported})"
            )
    if not out:
        raise DeviceError("the circuit has no devices")
    return out


# ---------------------------------------------------------------------------------------------
# option `sizing`: the cell structure (fingers / segments / capacitor matrix) fixed per device
# ---------------------------------------------------------------------------------------------

SIZING_SCHEMA = "aicdo.sizing/1"
SIZING_KINDS = ("mos", "res", "cap")
#: transistor finger width: `abs(fingers * finger_width - W)` may be this much per finger
SIZING_W_TOL_NM = 10
#: resistor PCell grid for lengths, and the "exact up to" length of the PCells that round long
#: bodies (kept equal to RES_GRID_NM / RES_EXACT_L_NM of the KLayout script, see the unit tests)
RES_GRID_NM = 10
#: grid of the sized resistor segments: the 5 nm manufacturing grid; the IHP rppd/rsil/rhigh PCells
#: draw any 5 nm length below 90 um exactly (probed in KLayout 0.30)
RES_SIZED_GRID_NM = 5
RES_EXACT_L_NM = {"rppd": 90000, "rhigh": 90000}
CAP_GRID_NM = 10
CAP_UNIT_GRID_NM = 5  # explicit unit sizes (the manufacturing grid)
CAP_AREA_TOL = 0.005  # relative plate area difference a capacitor matrix may have


@dataclass(frozen=True)
class Sizing:
    """A parsed sizing sidecar: the cell structure per (flat, lower-cased) device name."""

    path: str
    sha256: str
    source: dict[str, Any]
    devices: dict[str, dict[str, Any]]  # lower-case name -> entry (with "name" as written)

    def entry(self, name: str) -> dict[str, Any] | None:
        return self.devices.get(name.lower())


def _pos_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 1


def load_sizing(path: str | Path) -> Sizing:
    """Read and validate a sizing sidecar (`aicdo.sizing/1`). Raises `DeviceError`."""
    p = Path(path).expanduser()
    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise DeviceError(f"sizing: cannot read {p}: {exc}") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise DeviceError(f"sizing: {p} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != SIZING_SCHEMA:
        raise DeviceError(f"sizing: {p} must be a JSON object with schema {SIZING_SCHEMA!r}")
    devs = data.get("devices")
    if not isinstance(devs, dict) or not devs:
        raise DeviceError(f"sizing: {p} has no 'devices' object")
    out: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    for name, e in devs.items():
        key = str(name).lower()
        if key in out:
            errors.append(f"{name}: listed twice (names match case-insensitively)")
            continue
        kind = e.get("kind") if isinstance(e, dict) else None
        if kind not in SIZING_KINDS:
            errors.append(f"{name}: kind must be one of {', '.join(SIZING_KINDS)}, got {kind!r}")
            continue
        if kind == "mos":
            fw = e.get("finger_width_um")
            if not _pos_int(e.get("fingers")):
                errors.append(f"{name}: 'fingers' must be a positive integer")
            elif isinstance(fw, bool) or not isinstance(fw, int | float) or fw <= 0:
                errors.append(f"{name}: 'finger_width_um' must be a positive number")
        elif kind == "res":
            if not _pos_int(e.get("segments")):
                errors.append(f"{name}: 'segments' must be a positive integer")
        else:
            m = e.get("matrix")
            if not (isinstance(m, list) and len(m) == 2 and all(_pos_int(v) for v in m)):
                errors.append(f"{name}: 'matrix' must be [rows, cols], two positive integers")
            units = [e.get("unit_w_um"), e.get("unit_l_um")]
            if any(u is not None for u in units) and not all(
                isinstance(u, int | float) and not isinstance(u, bool) and u > 0 for u in units
            ):
                errors.append(f"{name}: 'unit_w_um' and 'unit_l_um' go together, positive numbers")
        out[key] = {**e, "name": str(name)}
    if errors:
        raise DeviceError("sizing: " + "; ".join(errors))
    source = data.get("source")
    return Sizing(
        str(p), hashlib.sha256(raw).hexdigest(), source if isinstance(source, dict) else {}, out
    )


def pdk_tech_nm(pdk_python: Path, key: str) -> int | None:
    """A length tech parameter of the IHP PCell library (`rppd_maxL`, `cmim_minLW`, ...) in nm."""
    try:
        params = json.loads((pdk_python / "sg13g2_pycell_lib" / "sg13g2_tech.json").read_text())[
            "techParams"
        ]
        v = str(params[key]).strip()
        return round(float(v[:-1]) * {"u": 1e3, "m": 1e6, "n": 1.0}[v[-1]])
    except (OSError, ValueError, KeyError, IndexError):
        return None


def res_sized_segments(
    l_nm: int, n: int, lmax_nm: int | None, exact_nm: int | None, name: str = ""
) -> list[int]:
    """Drawn segment lengths (nm) of a resistor body of length `l_nm` in `n` series segments.

    Near-equal segments that sum exactly to `l_nm`, the longer ones first. A length on the 10 nm
    grid keeps the 10 nm split (q or q + 10 nm) the campaign was drawn with; a length on the 5 nm
    grid only is split on 5 nm (q or q + 5 nm), the grid the IHP PCells draw exactly. Both are
    near-equal within 10 nm. A PCell that rounds long bodies (`exact_nm`: rppd from 90 um) draws
    a segment at or above that length only in whole um: a split with such a segment off the
    whole um raises `DeviceError` (no near-equal drawing within 10 nm exists), as does a
    segment above the PCell maximum `lmax_nm`."""
    who = f"{name}: " if name else ""
    if l_nm % RES_GRID_NM == 0:
        g = RES_GRID_NM
    elif l_nm % RES_SIZED_GRID_NM == 0:
        g = RES_SIZED_GRID_NM
    else:
        raise DeviceError(f"{who}l = {l_nm} nm is not on the {RES_SIZED_GRID_NM} nm grid")
    q, r = divmod(l_nm // g, n)
    segs = [(q + 1) * g] * r + [q * g] * (n - r)
    if exact_nm and any(s >= exact_nm and s % 1000 for s in segs):
        # Near-equal segments within 10 nm. The PCell draws a segment of
        # `exact_nm` or more only in whole um, so no such drawing exists: an error, never a
        # silently different split
        raise DeviceError(
            f"{who}l = {l_nm * 1e-3:g} um in {n} segments has no drawing of near-equal segments "
            f"within {RES_GRID_NM} nm: segments of {max(segs) * 1e-3:g} um are at or above "
            f"{exact_nm * 1e-3:g} um, which the PCell draws in whole um only; choose another "
            "segment count"
        )
    if sum(segs) != l_nm:
        raise DeviceError(f"{who}the {n} segments sum to {sum(segs)} nm, not l = {l_nm} nm")
    if lmax_nm and max(segs) > lmax_nm:
        raise DeviceError(
            f"{who}a segment of {max(segs) * 1e-3:g} um is above the PCell maximum body length "
            f"{lmax_nm * 1e-3:g} um; use more than {n} segments"
        )
    return segs


def cap_unit_dims(
    w_nm: int,
    l_nm: int,
    rows: int,
    cols: int,
    min_nm: int | None,
    name: str = "",
    unit_nm: tuple[int, int] | None = None,
) -> tuple[int, int, float, float]:
    """`(unit w, unit l, drawn area um^2, relative area difference)` of a `rows x cols` capacitor
    matrix. `unit_nm` (the sizing's explicit `unit_w_um` / `unit_l_um`, on the 5 nm manufacturing
    grid) gives the unit as it is, also for a 1 x 1 matrix (a reshaped single plate); otherwise
    unit w = w / cols and unit l = l / rows on the 10 nm grid, and a 1 x 1 matrix keeps the
    netlist's w and l. Raises `DeviceError` for a unit off the grid or below the PCell minimum,
    or a total plate area more than 0.5 % off."""
    who = f"{name}: " if name else ""
    if unit_nm is not None:
        wu, lu = unit_nm
        if wu % CAP_UNIT_GRID_NM or lu % CAP_UNIT_GRID_NM:
            raise DeviceError(
                f"{who}unit {wu * 1e-3:g} x {lu * 1e-3:g} um is off the {CAP_UNIT_GRID_NM} nm grid"
            )
    elif rows * cols == 1:
        wu, lu = w_nm, l_nm
    else:
        wu = int(round(w_nm / cols / CAP_GRID_NM)) * CAP_GRID_NM
        lu = int(round(l_nm / rows / CAP_GRID_NM)) * CAP_GRID_NM
    if min_nm and (wu < min_nm or lu < min_nm):
        raise DeviceError(
            f"{who}matrix {rows}x{cols}: unit {wu * 1e-3:g} x {lu * 1e-3:g} um is below the PCell "
            f"minimum {min_nm * 1e-3:g} um"
        )
    want = w_nm * l_nm * 1e-6
    drawn = rows * cols * wu * lu * 1e-6
    rel = abs(drawn - want) / want if want else 0.0
    if rel > CAP_AREA_TOL:
        raise DeviceError(
            f"{who}matrix {rows}x{cols}: the plate area {drawn:g} um2 differs from the netlist's "
            f"{want:g} um2 by {rel * 100:.3g} % (limit {CAP_AREA_TOL * 100:g} %)"
        )
    return wu, lu, drawn, rel


def _sizing_name_errors(
    specs: list[DeviceSpec], sizing: Sizing, expanded: list[str], partial: bool
) -> list[str]:
    have = {s.name.lower(): s for s in specs}
    mult_names = {e.lower() for e in expanded}
    errors: list[str] = []
    for key, e in sizing.devices.items():
        spec = have.get(key)
        mm = re.fullmatch(r"(.+)_m\d+", key)
        if key in mult_names or (mm and mm.group(1) in mult_names):
            errors.append(
                f"{e['name']}: the sizing cannot apply to m > 1 devices (a resistor / capacitor "
                "with m > 1 is written as m parallel devices)"
            )
        elif spec is None:
            errors.append(f"{e['name']}: not a device of the circuit (or not a mos / res / cap)")
        elif spec.kind != e["kind"]:
            errors.append(
                f"{e['name']}: the sizing says kind {e['kind']!r}, the circuit has a "
                f"{spec.kind!r} device"
            )
        elif spec.kind == "mos" and int(spec.params.get("m", 1)) != 1:
            errors.append(
                f"{e['name']}: the sizing cannot apply to m > 1 devices (m={spec.params['m']})"
            )
    if not partial:
        lacking = [
            s.name for s in specs if s.kind in SIZING_KINDS and s.name.lower() not in sizing.devices
        ]
        if lacking:
            errors.append(
                f"{', '.join(lacking)}: device(s) without a sizing entry (sizing_partial=true "
                "leaves them as the netlist says)"
            )
    return errors


def apply_sizing(
    specs: list[DeviceSpec],
    sizing: Sizing,
    expanded: list[str],
    tech_nm: Callable[[str], int | None],
    partial: bool = False,
) -> list[DeviceSpec]:
    """The specs with the structure of `sizing` applied (W, L, resistor w / l and capacitor plate
    area never change). `expanded`: devices `expand_multipliers` split. `tech_nm(key)`: PCell tech
    parameter in nm (`rppd_maxL`, `cmim_minLW`). Raises `DeviceError` naming the devices."""
    errors = _sizing_name_errors(specs, sizing, expanded, partial)
    if errors:
        raise DeviceError("sizing: " + "; ".join(errors))
    out: list[DeviceSpec] = []
    for s in specs:
        e = sizing.entry(s.name)
        if e is None:
            out.append(s)
            continue
        try:
            out.append(_sized_spec(s, e, tech_nm))
        except DeviceError as exc:
            errors.append(str(exc))
            out.append(s)
    if errors:
        raise DeviceError("sizing: " + "; ".join(errors))
    return out


def _sized_spec(
    s: DeviceSpec, e: dict[str, Any], tech_nm: Callable[[str], int | None]
) -> DeviceSpec:
    if s.kind == "mos":
        ng, fw = int(e["fingers"]), float(e["finger_width_um"])
        w = float(s.params["w"])
        if abs(ng * fw * 1e-6 - w) > SIZING_W_TOL_NM * 1e-9 * ng:
            raise DeviceError(
                f"{s.name}: fingers {ng} x finger_width {fw:g}u = {ng * fw:g}u differs from "
                f"W = {w * 1e6:g}u by more than {SIZING_W_TOL_NM} nm per finger"
            )
        block = re.sub(r"_ng\d+(?=_[tb]$)", f"_ng{ng}", s.block)
        return replace(s, block=block, params={**s.params, "ng": ng, "sized": True})
    if s.kind == "res":
        n = int(e["segments"])
        pcell = str(s.params["pcell"])
        segs = res_sized_segments(
            _nm(float(s.params["l"])), n, tech_nm(pcell + "_maxL"), RES_EXACT_L_NM.get(pcell),
            s.name,
        )  # fmt: skip
        return replace(
            s, block=f"{s.block}_s{n}",
            params={**s.params, "segments": n, "segments_nm": segs, "sized": True},
        )  # fmt: skip
    rows, cols = (int(v) for v in e["matrix"])
    explicit = e.get("unit_w_um") is not None
    unit = None
    if explicit:
        unit = (_nm(float(e["unit_w_um"]) * 1e-6), _nm(float(e["unit_l_um"]) * 1e-6))
    w_nm, l_nm = _nm(float(s.params["w"])), _nm(float(s.params["l"]))
    wu, lu, _, _ = cap_unit_dims(w_nm, l_nm, rows, cols, tech_nm("cmim_minLW"), s.name, unit)
    block = s.block if rows * cols == 1 else f"{s.block}_a{rows}x{cols}"
    if explicit and (rows * cols != 1 or (wu, lu) != (w_nm, l_nm)):
        block += f"_u{wu}x{lu}"
    return replace(
        s, block=block,
        params={**s.params, "matrix": [rows, cols], "w_u_nm": wu, "l_u_nm": lu, "sized": True},
    )  # fmt: skip


def sizing_record(specs: list[DeviceSpec], sizing: Sizing, drawn: dict[str, Any]) -> dict[str, Any]:
    """`sizing_applied.json`: per sized device what was requested and what the KLayout script
    drew (`drawn`: block -> its report), with the sidecar's sha256 and `source`. Raises
    `DeviceError` when the drawing differs from the sizing (fingers, segment sum, plate area)."""
    devices: dict[str, Any] = {}
    errors: list[str] = []
    for s in specs:
        if not s.params.get("sized"):
            continue
        info = drawn.get(s.block)
        if info is None:
            errors.append(f"{s.name}: the device script reported nothing for cell {s.block}")
            continue
        if s.kind == "mos":
            want, got = int(s.params["ng"]), int(info["drawn_fingers"])
            if want != got:
                errors.append(f"{s.name}: sized to {want} fingers, {got} drawn")
            devices[s.name] = {
                "kind": "mos", "block": s.block, "requested_fingers": want,
                "drawn_fingers": got,
                "finger_width_um": float((sizing.entry(s.name) or {})["finger_width_um"]),
                "w_um": round(float(s.params["w"]) * 1e6, 6),
                "drawn_w_um": info["drawn_w_nm"] * 1e-3,
                "pcell_instances": [
                    {"fingers": i["fingers"], "finger_width_um": i["finger_width_nm"] * 1e-3}
                    for i in info["pcell_instances"]
                ],
            }  # fmt: skip
        elif s.kind == "res":
            l_nm = _nm(float(s.params["l"]))
            segs = [int(v) for v in info["segments_nm"]]
            if abs(sum(segs) - l_nm) > RES_GRID_NM:
                errors.append(f"{s.name}: the segments draw {sum(segs)} nm, not l = {l_nm} nm")
            devices[s.name] = {
                "kind": "res", "block": s.block, "segments": int(s.params["segments"]),
                "planned_segments_nm": list(s.params["segments_nm"]),
                "segments_nm": segs, "sum_nm": sum(segs), "l_nm": l_nm,
                "w_um": round(float(s.params["w"]) * 1e6, 6),
            }  # fmt: skip
        else:
            want_a = round(float(s.params["w"]) * float(s.params["l"]) * 1e12, 6)
            got_a = float(info["area_drawn_nm2"]) * 1e-6
            rel = abs(got_a - want_a) / want_a if want_a else 0.0
            if rel > CAP_AREA_TOL:
                errors.append(
                    f"{s.name}: drawn plate area {got_a:g} um2 differs from {want_a:g} um2 by "
                    f"{rel * 100:.3g} %"
                )
            devices[s.name] = {
                "kind": "cap", "block": s.block, "matrix": list(s.params["matrix"]),
                "unit_w_um": info["unit_w_nm"] * 1e-3, "unit_l_um": info["unit_l_nm"] * 1e-3,
                "area_requested_um2": want_a, "area_drawn_um2": got_a, "area_rel_diff": rel,
            }  # fmt: skip
    if errors:
        raise DeviceError("sizing: " + "; ".join(errors))
    return {
        "schema": "aicdo.sizing_applied/1",
        "sizing": {"path": sizing.path, "sha256": sizing.sha256, "source": sizing.source},
        "devices": devices,
    }


def sizing_lvs_circuit(circuit: Netlist, specs: list[DeviceSpec]) -> Netlist:
    """The circuit with the drawn structure of the sized devices: netlist_lvs.sp carries it like
    it does for `raise_ng_to_fit`; the input netlist is not touched.

    Transistors get the drawn `ng`. A capacitor matrix is `rows * cols` unit capacitors: the
    KLayout deck merges parallel MIMs into one device `w=<unit w> l=<unit l> m=<count>`, so the
    reference holds the unit size and `m`. Resistor segments need nothing: the deck merges series
    bodies into one resistor of the summed length, which is the netlist's `l`."""
    changes: dict[str, dict[str, Any]] = {}
    for s in specs:
        if not s.params.get("sized"):
            continue
        if s.kind == "mos":
            changes[s.name] = {"ng": int(s.params["ng"])}
        elif s.kind == "cap":
            r, c = s.params["matrix"]
            changes[s.name] = {
                "w": int(s.params["w_u_nm"]) * 1e-9, "l": int(s.params["l_u_nm"]) * 1e-9,
                "m": int(r) * int(c),
            }  # fmt: skip
    if not changes:
        return circuit
    devices = [
        d.model_copy(update={"params": {**d.params, **changes[d.name]}}) if d.name in changes else d
        for d in circuit.devices
    ]
    return circuit.model_copy(update={"devices": devices})


def pick_circuit(nl: Netlist, top: str | None, text: str | None = None) -> Netlist:
    """The circuit to lay out: subckt `top`, else the only/first subckt, else the netlist.

    `top` may also name a subckt-less netlist's commented ``**.subckt`` header (given as `text`)."""
    if top:
        sub = nl.find_subckt(top)
        if sub is None and nl.name.lower() == top.lower():
            return nl
        if (
            sub is None
            and nl.devices
            and not nl.subckts
            and text is not None
            and (header_ports(text)[0] or "").lower() == top.lower()
        ):
            return nl
        if sub is None:
            raise DeviceError(f"subcircuit {top!r} not found")
        return sub
    if nl.devices:
        return nl
    if nl.subckts:
        return nl.subckts[0]
    raise DeviceError("the netlist has no circuit")


def drawn_widths(specs: list[DeviceSpec], w_eff_nm: dict[str, Any]) -> dict[str, float]:
    """Device name -> drawn W in metres (of one of its `m` transistors, as the card's `w` reads),
    for the MOS whose drawn W differs from the netlist's."""
    out: dict[str, float] = {}
    for s in specs:
        nm = w_eff_nm.get(s.block)
        if nm and s.kind == "mos" and abs(float(s.params["w"]) - nm * 1e-9) > 1e-10:
            out[s.name] = nm * 1e-9 / int(s.params.get("m", 1))  # per transistor of the m
    return out


def drawn_lengths(specs: list[DeviceSpec], l_eff_nm: dict[str, Any]) -> dict[str, float]:
    """Device name -> drawn gate length in metres, for the MOS whose drawn L differs from the
    netlist's (the PCell clamps it to its minimum or snaps it to its grid)."""
    out: dict[str, float] = {}
    for s in specs:
        nm = l_eff_nm.get(s.block)
        if nm and s.kind == "mos" and abs(float(s.params["l"]) - nm * 1e-9) > 1e-10:
            out[s.name] = nm * 1e-9
    return out


def drawn_fingers(specs: list[DeviceSpec], ng_eff: dict[str, Any]) -> dict[str, tuple[int, int]]:
    """Device name -> (requested, drawn) finger count (over the `m` transistors) for the MOS whose
    PCell drew another count than the netlist's (it caps ng at its maximum)."""
    out: dict[str, tuple[int, int]] = {}
    for s in specs:
        n = ng_eff.get(s.block)
        if n and s.kind == "mos" and int(s.params["ng"]) != int(n):
            out[s.name] = (int(s.params["ng"]), int(n))
    return out


def wrap_toplevel(circuit: Netlist, text: str, cell: str) -> Netlist:
    """A circuit that is the file root (devices, no `.subckt`) as a subcircuit named `cell`.

    Ports: the commented ``**.subckt`` line, else the ``*.iopin/*.ipin/*.opin`` comments, else
    every net (each is then labelled as a pin in the layout). Named circuits pass unchanged."""
    if circuit.name:
        return circuit
    _, ports = header_ports(text)
    if not ports:
        seen: dict[str, None] = {}
        for d in circuit.devices:
            for t in d.terminals:
                seen.setdefault(t, None)
        ports = list(seen)
    return circuit.model_copy(update={"name": cell, "ports": ports})


def build_problem(
    name: str,
    tech: Tech,
    specs: list[DeviceSpec],
    blocks: dict[str, dict[str, Any]],
    constraints: Constraints | None = None,
) -> PlacementProblem:
    """`PlacementProblem` from device specs and the abstracts the device script returned.
    Constraints naming a device split into `<dev>_m<k>` copies are mapped onto the copies."""
    constraints, _ = remap_constraints(constraints, [s.name for s in specs])
    blk: dict[str, Block] = {}
    for key, b in blocks.items():
        blk[key] = Block(
            name=key,
            width=b["width"],
            height=b["height"],
            gds_path=None,
            cell=b.get("cell"),
            pins=[
                Pin(
                    name=p["name"],
                    shapes=[
                        LayerRect(
                            layer=s["layer"],
                            rect=Rect(x1=s["x1"], y1=s["y1"], x2=s["x2"], y2=s["y2"]),
                        )
                        for s in p["shapes"]
                    ],
                )
                for p in b["pins"]
            ],
            obstructions=[
                LayerRect(
                    layer=o["layer"], rect=Rect(x1=o["x1"], y1=o["y1"], x2=o["x2"], y2=o["y2"])
                )
                for o in b.get("obstructions", [])
            ],
        )
    instances = [
        InstanceDef(
            name=s.name,
            block=s.block,
            params={
                k: (v if isinstance(v, int | float | str) and not isinstance(v, bool) else str(v))
                for k, v in s.params.items()
            },
        )
        for s in specs
    ]
    net_pins: dict[str, list[PinRef]] = {}
    for s in specs:
        for pin, net in s.nets.items():
            net_pins.setdefault(net, []).append(PinRef(instance=s.name, pin=pin))
    nets = [Net(name=n, pins=p, kind=net_kind(n)) for n, p in net_pins.items()]
    return PlacementProblem(
        name=name,
        tech=tech,
        blocks=blk,
        instances=instances,
        nets=nets,
        constraints=constraints or Constraints(),
        spacing=0,
    )


def dump(model: BaseModel) -> dict[str, Any]:
    return model.model_dump(mode="json", exclude_none=True)


def lvs_spice(
    circuit: Netlist,
    pdk: str | None = None,
    widths: dict[str, float] | None = None,
    lengths: dict[str, float] | None = None,
) -> str:
    """SPICE for LVS: `X<name>` transistor instances (xschem style) become `M` cards.

    sky130 keeps the `X` subcircuit calls (the sky130 KLayout deck converts them with
    `convert_subckts`, and Netgen needs them to name the device pins like the extracted layout)
    and only rewrites w / l to metres, which both tools read as micrometres after scaling.

    `widths` (device name -> drawn W in metres) replaces the W of devices whose PCell snapped the
    finger width to its grid (the layout cannot draw the schematic W; LVS compares W exactly);
    `lengths` (device name -> drawn L in metres) does the same for a clamped / snapped L."""
    lib = device_lib(pdk)
    devices: list[Device] = []
    for d in circuit.devices:
        if widths and d.name in widths:
            d = d.model_copy(update={"params": {**d.params, "w": widths[d.name]}})
        if lengths and d.name in lengths:
            d = d.model_copy(update={"params": {**d.params, "l": lengths[d.name]}})
        model = (d.model or "").lower()
        if d.name[:1].upper() == "X" and model in lib.nmos | lib.pmos and not lib.um_numbers:
            nm = d.name[1:] if d.name[1:2].upper() == "M" else "M" + d.name[1:]
            d = d.model_copy(update={"name": nm})
        if lib.um_numbers and model in lib.nmos | lib.pmos:
            # KLayout's SPICE reader takes w / l in metres; sky130 netlists use plain micrometres
            params = dict(d.params)
            for key in ("w", "l"):
                v = params.get(key)
                if isinstance(v, int | float) and not isinstance(v, bool) and abs(v) >= 1e-3:
                    params[key] = v * 1e-6
            # the sky130 deck's reader ignores m / mult ("TODO ... consider the multiplier"): the
            # layout draws m * nf fingers, so the card carries the total width and no multiplier
            mult = multiplier(d, lib)
            if mult != 1 and isinstance(params.get("w"), int | float):
                params["w"] = params["w"] * mult
            params = {k: v for k, v in params.items() if k.lower() not in lib.mult}
            d = d.model_copy(update={"params": params})
        devices.append(d)
    return write_spice(circuit.model_copy(update={"devices": devices}))


# A drawn W that differs from the netlist's by at most this much per finger (the PCell's 10 nm
# grid snap) or by this fraction of the total W is a grid-snap difference (warned about, and
# written to netlist_lvs.sp with `lvs_drawn_w`); anything larger is a different device.
W_SNAP_NM = 10.0
W_SNAP_REL = 0.01


def width_mismatches(
    specs: list[DeviceSpec],
    w_eff_nm: dict[str, Any],
    w_max_nm: dict[str, Any] | None = None,
) -> list[str]:
    """Error texts, one per MOS whose drawn W differs materially from the netlist's (more than
    `W_SNAP_NM` per finger and more than `W_SNAP_REL` of the total): the PCell cannot draw that
    finger width. Each names the device, the netlist W and what the PCell can draw."""
    out: list[str] = []
    for s in specs:
        got = w_eff_nm.get(s.block)
        if not got or s.kind != "mos":
            continue
        want = float(s.params["w"]) * 1e9
        ng = max(int(s.params["ng"]), 1)
        diff = abs(want - got)
        if diff / ng <= W_SNAP_NM or diff <= W_SNAP_REL * want:
            continue
        m = int(s.params.get("m", 1))
        wmax = (w_max_nm or {}).get(s.block)
        finger = want / ng
        head = (
            f"{s.name}: netlist W={want / m * 1e-3:g}u"
            + (f" (m={m}, {want * 1e-3:g}u drawn as one cell)" if m != 1 else "")
            + f", ng={ng} ({finger * 1e-3:g}u per finger), but the PCell draws "
            f"W={got * 1e-3:g}u ({got / ng * 1e-3:g}u per finger)"
        )
        if wmax and finger > wmax:
            need = -(-int(round(want)) // int(wmax))
            out.append(
                f"{head}: its maximum finger width is {wmax * 1e-3:g}u (above it the PCell "
                f"falls back to its minimum width); it can draw up to {wmax * ng * 1e-3:g}u "
                f"with ng={ng}; raise ng to at least {need} (the total W per device cell) or "
                "set the option raise_ng_to_fit to draw it with the smallest fitting ng"
            )
        else:
            out.append(
                f"{head}: the finger width is outside what the PCell draws on its grid "
                "(below its minimum finger width); lower ng"
            )
    return out


def pcell_limits(pdk_python: Path, pcname: str) -> tuple[int | None, int | None]:
    """`(maximum finger width in nm, maximum finger count)` of an IHP PCell (`<pcell>_maxW` /
    `<pcell>_maxNG` of the PDK's `sg13g2_tech.json`); None for a value that cannot be read."""
    try:
        params = json.loads((pdk_python / "sg13g2_pycell_lib" / "sg13g2_tech.json").read_text())[
            "techParams"
        ]
    except (OSError, ValueError, KeyError):
        return None, None
    wmax: int | None = None
    try:
        v = str(params[pcname + "_maxW"]).strip()
        wmax = round(float(v[:-1]) * {"u": 1e3, "m": 1e6, "n": 1.0}[v[-1]])
    except (KeyError, ValueError):
        pass
    try:
        ngmax: int | None = int(str(params[pcname + "_maxNG"]).strip())
    except (KeyError, ValueError):
        ngmax = None
    return wmax, ngmax


def fit_finger_count(
    w_nm: int, ng: int, mult: int, w_max_nm: int, ng_max: int | None
) -> int | None:
    """The smallest finger count above `ng` whose finger width `w / ng'` is at most `w_max_nm`,
    with `ng' * mult` (fingers drawn over the m devices) within `ng_max`; None when none fits."""
    new = max(-(-w_nm // w_max_nm), ng + 1)
    if ng_max is not None and new * mult > ng_max:
        return None
    return new


def raise_fingers_to_fit(
    circuit: Netlist,
    pdk: str,
    limits: Callable[[str], tuple[int | None, int | None]],
) -> tuple[Netlist, list[dict[str, Any]]]:
    """Option `raise_ng_to_fit`: every MOS whose finger width `w / ng` is above the PCell's
    maximum gets the smallest larger `ng` that fits (total W and L unchanged). `limits(pcell)` is
    `(max finger width nm, max ng)`. Returns the circuit with the new `ng` and one record per
    changed device (`finger_changes`); raises `DeviceError` when no finger count fits."""
    lib = device_lib(pdk)
    out: list[Device] = []
    changes: list[dict[str, Any]] = []
    for d in circuit.devices:
        model = (d.model or "").lower()
        w = d.params.get("w")
        if (
            model not in lib.nmos | lib.pmos
            or isinstance(w, bool)
            or not isinstance(w, int | float)
        ):
            out.append(d)
            continue
        ng = max(int(_num(d, lib.fingers, 1)), 1)
        mult = multiplier(d, lib)
        pcname = ("nmos" if model in lib.nmos else "pmos") + ("HV" if model in lib.hv else "")
        wmax, ngmax = limits(pcname)
        w_nm = _len_nm(float(w), lib)
        if not wmax or w_nm / ng <= wmax:
            out.append(d)
            continue
        new = fit_finger_count(w_nm, ng, mult, wmax, ngmax)
        if new is None:
            raise DeviceError(
                f"{d.name}: W={w_nm * 1e-3:g}u needs more than {ngmax} fingers (ng * m) at the "
                f"PCell's maximum finger width {wmax * 1e-3:g}u; raise_ng_to_fit cannot fit it"
            )
        out.append(d.model_copy(update={"params": {**d.params, lib.fingers: new}}))
        changes.append(
            {
                "device": d.name,
                "netlist_ng": ng,
                "drawn_ng": new,
                "w_total_um": w_nm * mult * 1e-3,
                "w_finger_netlist_um": w_nm / ng * 1e-3,
                "w_finger_drawn_um": w_nm / new * 1e-3,
            }
        )
    return circuit.model_copy(update={"devices": out}), changes


def finger_change_message(c: dict[str, Any]) -> str:
    return (
        f"warning: {c['device']}: netlist ng={c['netlist_ng']} ({c['w_finger_netlist_um']:g}u per "
        f"finger) exceeds the PCell's maximum finger width; drawn with ng={c['drawn_ng']} "
        f"({c['w_finger_drawn_um']:g}u per finger), total W unchanged (raise_ng_to_fit)"
    )


def spacing_messages(drc: dict[str, Any], specs: list[DeviceSpec]) -> list[str]:
    """Warnings for the device cells with an internal spacing violation (checked at creation)."""
    names: dict[str, list[str]] = {}
    for s in specs:
        names.setdefault(s.block, []).append(s.name)
    out: list[str] = []
    for block, viol in drc.items():
        who = ", ".join(names.get(block, [])) or "?"
        for v in viol[:3]:
            x1, y1, x2, y2 = v["box"]
            out.append(
                f"warning: device cell {block} ({who}): {v['layer']} spacing violation inside the "
                f"cell, needs {v['min'] * 1e-3:g}u, at ({x1 * 1e-3:g}, {y1 * 1e-3:g})-"
                f"({x2 * 1e-3:g}, {y2 * 1e-3:g}) um (cell coordinates)"
            )
        if len(viol) > 3:
            out.append(f"warning: device cell {block}: {len(viol) - 3} more spacing violation(s)")
    return out
