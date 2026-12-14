"""Run IHP-named netlists on ALIGN's mock PDKs (model/parameter mapping + the mock notice)."""

from __future__ import annotations

import dataclasses
from pathlib import Path

from aicdo.ir import modelmap
from aicdo.ir.netlist import Netlist, parse_spice, write_spice


def pdk_models(pdk: Path) -> set[str]:
    """Lower-case ``.model`` names of an ALIGN PDK's ``models.sp``."""
    f = pdk / "models.sp"
    out: set[str] = set()
    if f.is_file():
        for line in f.read_text(errors="replace").splitlines():
            t = line.split()
            if len(t) >= 2 and t[0].lower() == ".model":
                out.add(t[1].lower())
    return out


#: ``.model`` types ALIGN instantiates with two pins (PLUS / MINUS).
TWO_PIN_TYPES = frozenset({"res", "cap", "ind"})


def two_pin_models(pdk: Path) -> set[str]:
    """Lower-case names of the ``.model`` lines of ``models.sp`` that are resistors, capacitors or
    inductors: ALIGN gives these two pins."""
    f = pdk / "models.sp"
    out: set[str] = set()
    if f.is_file():
        for line in f.read_text(errors="replace").splitlines():
            t = line.split()
            if len(t) >= 3 and t[0].lower() == ".model" and t[2].lower() in TWO_PIN_TYPES:
                out.add(t[1].lower())
    return out


#: ALIGN's built-in base models (`align/schema/library.py`, `Library.default_models`): the
#: parameters every model derived from one accepts (a ``.model`` line adds its own), and the
#: instance-name prefix ALIGN's `Instance` validator demands of the devices of a model derived
#: from it (`name_complies_with_model`: ``XR0`` of a resistor model is refused, ``R0`` passes).
BASE_PARAMS: dict[str, frozenset[str]] = {
    "nmos": frozenset({"w", "l", "nfin", "nf", "m", "parallel", "stack"}),
    "pmos": frozenset({"w", "l", "nfin", "nf", "m", "parallel", "stack"}),
    "cap": frozenset({"value", "parallel", "stack"}),
    "res": frozenset({"value", "parallel", "stack"}),
    "ind": frozenset({"value", "parallel", "stack"}),
}
BASE_PREFIX = {"cap": "C", "res": "R", "ind": "L"}


def _model_lines(pdk: Path) -> dict[str, tuple[str, set[str]]]:
    """``.model <name> <base> k=v ...`` of ``models.sp``: name -> (base, declared params)."""
    f = pdk / "models.sp"
    out: dict[str, tuple[str, set[str]]] = {}
    if f.is_file():
        for line in f.read_text(errors="replace").splitlines():
            t = line.split()
            if len(t) >= 3 and t[0].lower() == ".model":
                out[t[1].lower()] = (
                    t[2].lower(),
                    {x.split("=")[0].lower() for x in t[3:] if "=" in x},
                )
    return out


def _root(name: str, lines: dict[str, tuple[str, set[str]]]) -> tuple[str | None, set[str]]:
    """Built-in base a model derives from (None if unknown) and the parameters on the way."""
    declared: set[str] = set()
    seen: set[str] = set()
    while name in lines and name not in seen:
        seen.add(name)
        name, more = lines[name]
        declared |= more
    return (name if name in BASE_PARAMS else None), declared


def declared_params(pdk: Path) -> dict[str, set[str]]:
    """Parameter names each ``.model`` of ``models.sp`` declares itself (lower case)."""
    return {n: set(p) for n, (_b, p) in _model_lines(pdk).items()}


def model_params(pdk: Path) -> dict[str, set[str]]:
    """Instance parameters ALIGN accepts per model (lower case). ALIGN's parser allows the
    built-in base model's parameters (`BASE_PARAMS`) plus those the ``.model`` line declares, not
    the ``.model`` line alone (a resistor takes `value`, a transistor `nfin`)."""
    lines = _model_lines(pdk)
    out: dict[str, set[str]] = {}
    for name in lines:
        base, declared = _root(name, lines)
        out[name] = declared | set(BASE_PARAMS.get(base or "", ()))
    return out


def model_prefixes(pdk: Path) -> dict[str, str]:
    """Instance-name prefix (``R`` / ``C`` / ``L``) ALIGN demands per model derived from its
    resistor / capacitor / inductor base; models without one (transistors) take any name."""
    lines = _model_lines(pdk)
    out: dict[str, str] = {}
    for name in lines:
        base, _ = _root(name, lines)
        if base in BASE_PREFIX:
            out[name] = BASE_PREFIX[base]
    return out


#: metres of channel width per fin used to size ``nfin`` from an IHP ``w`` (mock FinFET only)
_W_PER_FIN = 67.5e-9
_NFIN_RANGE = (2, 12)  # the mock FinFET unit cell holds 2..12 fins


def _add_nfin(nl: Netlist, models: set[str]) -> Netlist:
    """Give mapped transistors the ``nfin`` that FinFET-style mock PDKs require."""
    devices = []
    for d in nl.devices:
        if d.model and d.model.lower() in models and "nfin" not in d.params:
            w = d.params.get("w")
            nfin = round(float(w) / _W_PER_FIN) if isinstance(w, int | float) else 4
            nfin = min(max(nfin, _NFIN_RANGE[0]), _NFIN_RANGE[1])
            d = d.model_copy(update={"params": {**d.params, "nfin": nfin}})
        devices.append(d)
    return nl.model_copy(
        update={"devices": devices, "subckts": [_add_nfin(s, models) for s in nl.subckts]}
    )


def _prune(nl: Netlist, allowed: dict[str, set[str]], dropped: set[str]) -> Netlist:
    """Drop device parameters the PDK's model does not declare (ALIGN rejects unknown ones)."""
    devices = []
    for d in nl.devices:
        ok = allowed.get(d.model.lower()) if d.model else None
        if ok:
            gone = {k for k in d.params if k.lower() not in ok}
            if gone:
                dropped |= {k.lower() for k in gone}
                kept = {k: v for k, v in d.params.items() if k not in gone}
                d = d.model_copy(update={"params": kept})
        devices.append(d)
    return nl.model_copy(
        update={"devices": devices, "subckts": [_prune(s, allowed, dropped) for s in nl.subckts]}
    )


def _transistor_models(nl: Netlist, src: modelmap.Dialect) -> set[str]:
    found = {d.model.lower() for d in nl.devices if d.model and modelmap._polarity(d.model, src)}
    for sub in nl.subckts:
        found |= _transistor_models(sub, src)
    return found


def map_to_pdk(text: str, pdk_dir: Path) -> tuple[str, list[str]]:
    """Return (netlist text for ``pdk_dir``, messages).

    IHP transistors (``sg13_lv_nmos`` ...) are mapped to the PDK's generic ``n``/``p`` models
    (``ng`` becomes ``nf``) when the PDK does not know the IHP names; a netlist that already
    uses the PDK's own names is returned unchanged. A mock PDK adds the "not manufacturable"
    notice.
    """
    msgs: list[str] = []
    out = text
    models = pdk_models(pdk_dir)
    try:
        nl = parse_spice(text)
    except Exception:
        nl = None
    if nl is not None:
        ihp = _transistor_models(nl, modelmap.IHP)
        if ihp and not ihp <= models:
            dialect = modelmap.ALIGN_MOCK
            if dialect.nmos.lower() not in models or dialect.pmos.lower() not in models:
                dialect = dataclasses.replace(dialect, nmos="nmos_rvt", pmos="pmos_rvt")
            mapped = modelmap.to_mock(nl, dialect)
            fin_models = {
                m for m in (dialect.nmos.lower(), dialect.pmos.lower())
                if "nfin" in declared_params(pdk_dir).get(m, set())
            }  # fmt: skip
            if fin_models:
                mapped = _add_nfin(mapped, fin_models)
                msgs.append("added nfin (from w) for the FinFET-style mock PDK")
            dropped: set[str] = set()
            mapped = _prune(mapped, model_params(pdk_dir), dropped)
            if dropped:
                msgs.append(
                    f"dropped parameters unknown to the mock models: {', '.join(sorted(dropped))}"
                )
            out = write_spice(mapped)
            msgs.append(
                f"mapped IHP models {', '.join(sorted(ihp))} to {dialect.nmos}/{dialect.pmos} "
                f"(ng -> {dialect.fingers}) for the {pdk_dir.name} mock PDK"
            )
    note = modelmap.mock_message(pdk_dir.name)
    if note:
        msgs.append(note)
    return out, msgs
