"""MAGICAL's own IHP SG13G2 devices: the forked device generator (`devgen/`) as the device source.

The native engine's cell creation (`NativeBackend._create`) does everything around the devices:
netlist, `problem.json`, the device library, pin labels, the preview. This subclass swaps its two
device steps: the specs (the generator's models: anything else is reported, not drawn by another
flow) and the generation (`devgen.generate`, no KLayout PCells, no external process).

Bulk: every MOS carries its guard ring as bulk pin `B` (MAGICAL's own style), also when the
netlist ties the bulk to the source.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from aicdo.backends.base import BackendContext
from aicdo.backends.magical.devgen import DeviceGenerator, generator_for
from aicdo.backends.native import NativeBackend, NativeError
from aicdo.backends.native import devices as dev

DEVICES_MAGICAL = "magical"
DEVICES_NATIVE = "native"
DEVICES_CHOICES = (DEVICES_NATIVE, DEVICES_MAGICAL)
_KIND_NAMES = {"mos": "MOS", "res": "resistor", "cap": "capacitor"}
UNSUPPORTED = (
    "MAGICAL device generation on {pdk} draws {kinds} devices only; {what}. "
    'Use the native devices (option devices="native") for the rest; '
    "no fallback to another device source is made."
)


def _unsupported(pdk: str, kinds: frozenset[str], what: str) -> dev.DeviceError:
    names = ", ".join(_KIND_NAMES.get(k, k) for k in sorted(kinds))
    return dev.DeviceError(UNSUPPORTED.format(pdk=pdk, kinds=names, what=what))


class MagicalNativeDevicesBackend(NativeBackend):
    """The native engine run for MAGICAL: native IHP PCell devices, library made by `magical`."""

    library_producer = "magical"

    def __init__(self) -> None:
        super().__init__(consumer="magical")


class MagicalDevicesBackend(MagicalNativeDevicesBackend):
    """`NativeBackend` (consumer `magical`) whose devices come from MAGICAL's own generator, the
    `DeviceGenerator` registered for the PDK (`devgen.interface`)."""

    library_generator = DEVICES_MAGICAL

    @staticmethod
    def _generator(pdk: str) -> DeviceGenerator:
        gen = generator_for(pdk)
        if gen is None:
            raise dev.DeviceError(
                f"MAGICAL has no device generator for {pdk}; "
                'use the native devices (option devices="native"); no fallback is made'
            )
        return gen

    def _device_models(self, pdk: str) -> frozenset[str]:
        return frozenset(m.lower() for m in self._generator(pdk).models)

    def _device_specs(self, circuit: Any, pdk: str, opts: dict[str, Any]) -> list[dev.DeviceSpec]:
        del opts
        gen = self._generator(pdk)
        specs: list[dev.DeviceSpec] = []
        for d in circuit.devices:
            model = (d.model or "").lower()
            if model not in gen.models:
                raise _unsupported(
                    pdk,
                    gen.kinds,
                    f"{d.name}: model {d.model!r} is not one of {sorted(gen.models)}",
                )
            try:
                kind, block, params, nets = gen.device_spec(d.name, model, d.params, d.terminals)
            except ValueError as exc:
                raise dev.DeviceError(str(exc)) from exc
            if kind not in gen.kinds:
                raise _unsupported(pdk, gen.kinds, f"{d.name} is a {kind} device")
            if kind == "mos" and nets.get("B") is None:
                # tied bulk: the guard ring is still a pin, on the source net
                nets["B"] = nets["S"]
                params["tied"] = False
                block = block.removesuffix("_t") + "_b"
            body: dict[str, str] = {}
            if kind == "res":  # the PDK card says which node is the body: `X.. p n b rppd`
                nets, body = dev.resistor_nets(d, str(params["pcell"]), pdk)
            specs.append(dev.DeviceSpec(d.name, block, kind, params, nets, body))
        if not specs:
            raise dev.DeviceError("the circuit has no devices")
        return specs

    def _lvs_spice(
        self,
        circuit: Any,
        pdk: str,
        widths: dict[str, float] | None,
        lengths: dict[str, float] | None = None,
    ) -> str:
        """The LVS netlist with every drawn device in the card letter of its kind (`M`, `R`, `C`:
        what the IHP LVS reader takes; xschem's `X` calls are subcircuit calls to it)."""
        gen = self._generator(pdk)
        letters = {"mos": "M", "res": "R", "cap": "C"}
        devices, renamed = [], {}
        for d in circuit.devices:
            model = (d.model or "").lower()
            if model in gen.models:
                kind = gen.device_spec(d.name, model, d.params, d.terminals)[0]
                letter = letters[kind]
                if d.name[:1].upper() != letter:
                    base = d.name[1:] if d.name[:1].upper() == "X" else d.name
                    new = base if base[:1].upper() == letter else letter + base
                    renamed[d.name] = new
                    d = d.model_copy(update={"name": new})
                extra = gen.lvs_params(model, d.params)
                if extra:
                    d = d.model_copy(update={"params": {**d.params, **extra}})
            devices.append(d)
        circuit = circuit.model_copy(update={"devices": devices})
        widths = {renamed.get(k, k): v for k, v in (widths or {}).items()} or None
        return dev.lvs_spice(circuit, pdk, widths, lengths)

    async def _generate_devices(
        self,
        unique: list[dict[str, Any]],
        root: Path,
        run: Path,
        ctx: BackendContext,
        pdk: str,
        opts: dict[str, Any],
    ) -> dict[str, Any]:
        del root, opts
        gen = self._generator(pdk)
        ctx.log(f"MAGICAL device generator ({gen.pdk}): {len(unique)} device cell(s)")
        try:
            return await asyncio.to_thread(gen.generate, unique, str(run / "devices.gds"))
        except (ValueError, KeyError) as exc:
            raise NativeError(f"MAGICAL device generator ({gen.pdk}): {exc}") from exc
