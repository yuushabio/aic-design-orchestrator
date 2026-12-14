"""MAGICAL's device generator, forked for IHP SG13G2 (MOS, poly resistors, MIM cap). See NOTICE."""

from typing import Any

from . import rules
from .build import MODELS, device_spec, generate, lvs_params
from .capacitor import CapError, MimCapacitor
from .interface import GENERATORS, DeviceGenerator, generator_for, register
from .mosfet import MosError, Mosfet
from .resistor import ResError, Resistor


class IhpGenerator:
    """The IHP SG13G2 generator: MOS (lv, hv), poly resistors, MIM capacitor; rules `rules.py`."""

    pdk = rules.PDK
    kinds: frozenset[str] = frozenset({"mos", "res", "cap"})
    models: frozenset[str] = frozenset(MODELS)

    def device_spec(
        self, name: str, model: str, params: dict[str, Any], terminals: list[str]
    ) -> tuple[str, str, dict[str, Any], dict[str, str]]:
        return device_spec(name, model, params, terminals)

    def lvs_params(self, model: str, params: dict[str, Any]) -> dict[str, float]:
        return lvs_params(model, params)

    def generate(self, specs: list[dict[str, Any]], out_gds: str) -> dict[str, Any]:
        return generate(specs, out_gds)


register(IhpGenerator())

__all__ = [
    "GENERATORS", "CapError", "DeviceGenerator", "IhpGenerator", "MimCapacitor", "MosError",
    "Mosfet", "ResError", "Resistor", "generate", "generator_for", "register",
]  # fmt: skip
