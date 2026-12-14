"""PDK names: canonical spelling and detection from netlist device models."""

from __future__ import annotations

import re

IHP = "ihp-sg13g2"
SKY130 = "sky130A"

_ALIASES: dict[str, str] = {
    "ihp": IHP,
    "ihp-sg13g2": IHP,
    "ihp_sg13g2": IHP,
    "sg13g2": IHP,
    "ihpsg13g2": IHP,
    "sky130": SKY130,
    "sky130a": SKY130,
}

#: Device model name patterns that identify a PDK.
_MODEL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (IHP, re.compile(r"\bsg13(?:g2)?_[a-z0-9_]+", re.IGNORECASE)),
    (SKY130, re.compile(r"\bsky130_fd_(?:pr|sc_[a-z]+)__[a-z0-9_]+", re.IGNORECASE)),
)


def canonical_pdk(name: str | None) -> str:
    """The canonical PDK name for a known alias (`ihp` -> `ihp-sg13g2`); other names unchanged."""
    if not name:
        return ""
    return _ALIASES.get(name.strip().lower(), name.strip())


def same_pdk(a: str | None, b: str | None) -> bool:
    return canonical_pdk(a).lower() == canonical_pdk(b).lower()


def detect_pdk(netlist_text: str | None) -> str | None:
    """The PDK whose device models the netlist uses (`sg13_lv_nmos` -> ihp-sg13g2,
    `sky130_fd_pr__nfet_01v8` -> sky130A), or None when there are none or the PDKs are mixed.
    """
    if not netlist_text:
        return None
    body = "\n".join(
        line for line in netlist_text.splitlines() if not line.lstrip().startswith(("*", "$"))
    )
    found = {pdk for pdk, pat in _MODEL_PATTERNS if pat.search(body)}
    return next(iter(found)) if len(found) == 1 else None
