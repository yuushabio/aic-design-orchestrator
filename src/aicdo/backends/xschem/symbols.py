"""Model-name to xschem symbol mapping tables (per PDK) and symbol pin geometry."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SymbolSpec:
    """An xschem symbol: library-relative path, pin offsets (in IR terminal order), defaults."""

    symbol: str
    pins: tuple[tuple[float, float], ...]
    defaults: dict[str, str] = field(default_factory=dict)
    # IR param names copied to symbol attributes (others are copied verbatim too, except these)
    skip_params: frozenset[str] = frozenset()


_MOS_N = ((20, -30), (-20, 0), (20, 30), (20, 0))  # D G S B
_MOS_P = ((20, 30), (-20, 0), (20, -30), (20, 0))  # D G S B
_TWO_VERT = ((0, -30), (0, 30))

_PREFIX = {"spiceprefix": "X", "mm_ok": "1"}

IHP_SG13G2: dict[str, SymbolSpec] = {
    "sg13_lv_nmos": SymbolSpec(
        "sg13g2_pr/sg13_lv_nmos.sym", _MOS_N, {"ng": "1", "m": "1", **_PREFIX}
    ),
    "sg13_hv_nmos": SymbolSpec(
        "sg13g2_pr/sg13_hv_nmos.sym", _MOS_N, {"ng": "1", "m": "1", **_PREFIX}
    ),
    "sg13_lv_pmos": SymbolSpec(
        "sg13g2_pr/sg13_lv_pmos.sym", _MOS_P, {"ng": "1", "m": "1", **_PREFIX}
    ),
    "sg13_hv_pmos": SymbolSpec(
        "sg13g2_pr/sg13_hv_pmos.sym", _MOS_P, {"ng": "1", "m": "1", **_PREFIX}
    ),
    "rsil": SymbolSpec(
        "sg13g2_pr/rsil.sym",
        _TWO_VERT,
        {"body": "sub!", "m": "1", **_PREFIX},
        frozenset({"value"}),
    ),
    "rppd": SymbolSpec(
        "sg13g2_pr/rppd.sym",
        _TWO_VERT,
        {"body": "sub!", "b": "0", "m": "1", **_PREFIX},
        frozenset({"value"}),
    ),
    "rhigh": SymbolSpec(
        "sg13g2_pr/rhigh.sym",
        _TWO_VERT,
        {"body": "sub!", "b": "0", "m": "1", **_PREFIX},
        frozenset({"value"}),
    ),
    "cap_cmim": SymbolSpec(
        "sg13g2_pr/cap_cmim.sym", _TWO_VERT, {"m": "1", **_PREFIX}, frozenset({"value"})
    ),
}

# xschem built-in generic devices (models absent), keyed by SPICE kind letter.
GENERIC: dict[str, SymbolSpec] = {
    "R": SymbolSpec("devices/res.sym", _TWO_VERT, {"m": "1"}),
    "C": SymbolSpec("devices/capa.sym", _TWO_VERT, {"m": "1"}),
}

PDK_TABLES: dict[str, dict[str, SymbolSpec]] = {"ihp-sg13g2": IHP_SG13G2}

# Pin symbols: all have their pin at the origin.
PIN_SYMBOLS = {"in": "devices/ipin.sym", "out": "devices/opin.sym", "inout": "devices/iopin.sym"}
LABEL_SYMBOL = "devices/lab_pin.sym"


def table_for(pdk: str | None) -> dict[str, SymbolSpec]:
    return PDK_TABLES.get(pdk or "", {})
