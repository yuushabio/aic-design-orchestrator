"""Device model and parameter mapping between IHP SG13G2 and mock PDKs.

Mock-PDK tools (ALIGN's Bulk65nm mock, MAGICAL's TSMC40-like tech) know generic transistor
models, not `sg13_lv_nmos`. This maps a netlist both ways so the same design runs on IHP and on
a mock tech. Parameter values in the IR are floats in SI units (metres); a dialect says how
the mock tool wants them (`length_unit` is one of its units in metres).

Results computed on a mock tech are not manufacturable: use `mock_message()` to say so.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from aicdo.ir.netlist import Device, Netlist, ParamValue


@dataclass(frozen=True)
class Dialect:
    """How a tool spells transistors."""

    name: str
    nmos: str
    pmos: str
    fingers: str = "nf"  # parameter holding the finger count (IHP: ng)
    width: str = "w"
    length: str = "l"
    length_unit: float = 1.0  # metres per unit of w/l values
    mock: bool = True
    #: further model names that mean n/p in this dialect
    nmos_aliases: tuple[str, ...] = ()
    pmos_aliases: tuple[str, ...] = ()
    drop: tuple[str, ...] = field(default=())  # params the dialect cannot express


IHP = Dialect(
    "ihp-sg13g2",
    nmos="sg13_lv_nmos",
    pmos="sg13_lv_pmos",
    fingers="ng",
    mock=False,
    nmos_aliases=("sg13_hv_nmos",),
    pmos_aliases=("sg13_hv_pmos",),
)
ALIGN_MOCK = Dialect("align-mock", nmos="n", pmos="p", fingers="nf")
MAGICAL_MOCK = Dialect("magical-mock", nmos="nch", pmos="pch", fingers="nf")

DIALECTS: dict[str, Dialect] = {d.name: d for d in (IHP, ALIGN_MOCK, MAGICAL_MOCK)}


class ModelMapError(ValueError):
    pass


def _polarity(model: str | None, d: Dialect) -> str | None:
    if model is None:
        return None
    low = model.lower()
    if low == d.nmos.lower() or low in {a.lower() for a in d.nmos_aliases}:
        return "n"
    if low == d.pmos.lower() or low in {a.lower() for a in d.pmos_aliases}:
        return "p"
    return None


def convert_params(
    params: dict[str, ParamValue], src: Dialect, dst: Dialect
) -> dict[str, ParamValue]:
    """Rename `ng`<->`nf`/`w`/`l` and rescale lengths between dialects (other params pass)."""
    out: dict[str, ParamValue] = {}
    scale = src.length_unit / dst.length_unit
    renames = {src.fingers: dst.fingers, src.width: dst.width, src.length: dst.length}
    for k, v in params.items():
        if k in src.drop or k in dst.drop:
            continue
        new = renames.get(k, k)
        if k in (src.width, src.length) and isinstance(v, int | float):
            out[new] = v * scale
        else:
            out[new] = v
    return out


def map_device(dev: Device, src: Dialect, dst: Dialect) -> Device:
    """Map one device; devices that are not transistors of `src` are returned unchanged."""
    pol = _polarity(dev.model, src)
    if pol is None:
        return dev
    model = dst.nmos if pol == "n" else dst.pmos
    return dev.model_copy(update={"model": model, "params": convert_params(dev.params, src, dst)})


def map_netlist(nl: Netlist, src: Dialect | str, dst: Dialect | str) -> Netlist:
    """A copy of the netlist with transistor models and parameters mapped src -> dst."""
    s = DIALECTS[src] if isinstance(src, str) else src
    t = DIALECTS[dst] if isinstance(dst, str) else dst
    return nl.model_copy(
        update={
            "devices": [map_device(d, s, t) for d in nl.devices],
            "subckts": [map_netlist(sub, s, t) for sub in nl.subckts],
        }
    )


def to_mock(nl: Netlist, mock: Dialect | str = ALIGN_MOCK) -> Netlist:
    return map_netlist(nl, IHP, mock)


def to_ihp(nl: Netlist, mock: Dialect | str = ALIGN_MOCK) -> Netlist:
    return map_netlist(nl, mock, IHP)


MOCK_PDK_NOTE = "mock PDK, not manufacturable"


def is_mock_pdk(name: str | None) -> bool:
    """True for the mock technologies (dialect names, or any name containing 'mock')."""
    if not name:
        return False
    return name in DIALECTS and DIALECTS[name].mock or "mock" in name.lower()


def mock_message(pdk: str | None) -> str | None:
    """The message results on a mock tech must carry (None for a real PDK)."""
    if not is_mock_pdk(pdk):
        return None
    return f"{pdk}: {MOCK_PDK_NOTE}"
