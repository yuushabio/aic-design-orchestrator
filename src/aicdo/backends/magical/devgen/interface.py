"""The device-generator interface: one generator per PDK, found by PDK name.

A PDK is added to MAGICAL's own device generation as data plus hooks: a module with its rule set
(like `rules.py`) and a `DeviceGenerator` registered here. Nothing else (the backend glue, the
algorithm options, the stage labels) names a PDK.
"""

from __future__ import annotations

from typing import Any, Protocol


class DeviceGenerator(Protocol):
    """Draws the devices of one PDK from native-style device specs."""

    #: PDK name this generator is for (the `Tech` / profile name, e.g. `ihp-sg13g2`).
    pdk: str
    #: device kinds it can draw (`mos`, `res`, `cap`); anything else is reported, not drawn
    kinds: frozenset[str]

    #: netlist model names (lower case) it draws; a device of another model is reported
    models: frozenset[str]

    def device_spec(
        self, name: str, model: str, params: dict[str, Any], terminals: list[str]
    ) -> tuple[str, str, dict[str, Any], dict[str, str]]:
        """`(kind, block, params, nets)` of one netlist device (`ValueError`: not drawable)."""
        ...

    def lvs_params(self, model: str, params: dict[str, Any]) -> dict[str, float]:
        """Parameters of the drawn device the LVS netlist must carry besides the netlist's own."""
        ...

    def generate(self, specs: list[dict[str, Any]], out_gds: str) -> dict[str, Any]:
        """Write `out_gds`; return `{"blocks": {block: abstract}, "w_eff": {block: nm}}`."""
        ...


GENERATORS: dict[str, DeviceGenerator] = {}


def register(gen: DeviceGenerator) -> DeviceGenerator:
    GENERATORS[gen.pdk.lower()] = gen
    return gen


def generator_for(pdk: str | None) -> DeviceGenerator | None:
    return GENERATORS.get((pdk or "").lower())
