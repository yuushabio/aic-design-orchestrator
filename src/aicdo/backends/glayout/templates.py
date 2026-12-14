"""The gLayout cells `generator.generate` draws whole: name, parameters, defaults.

The defaults and meanings are those of gLayout 0.2.0's own signatures (`glayout.primitives.fet`,
`glayout.cells.elementary.*`, `glayout.cells.composite.opamp`); lists are passed as tuples by the
worker. Sizes are micrometres. A template's `func` is the name the worker looks up.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from aicdo.ops.catalogue import ParamDoc, TemplateInfo
from aicdo.pdks.names import SKY130

#: Spelling of "the PDK's default" in a template's parameters (gLayout's `None`).
SOURCE = "glayout 0.2.0"


@dataclass(frozen=True)
class GTemplate:
    name: str
    description: str
    params: dict[str, Any]
    docs: dict[str, str] = field(default_factory=dict)

    def info(self, pdks: list[str], default: bool = False) -> TemplateInfo:
        return TemplateInfo(
            name=self.name,
            label=self.name,
            package="glayout",
            description=self.description,
            pdks=pdks,
            params=dict(self.params),
            default=default,
            param_docs={
                k: ParamDoc(
                    description=self.docs.get(k, ""), default=v, source=SOURCE,
                )
                for k, v in self.params.items()
            },
        )


_FET_DOCS = {
    "width": "Width of one finger (um).",
    "length": "Gate length (um); null is the PDK's minimum.",
    "fingers": "Fingers per multiplier.",
    "multipliers": "Rows of fingers (each its own row; the rows are not joined).",
    "with_tie": "Tie ring around the transistor (the bulk contact).",
    "with_dummy": "Dummy gates on both sides (a bool, or a pair for left and right).",
    "with_dnwell": "Deep N-well (NMOS only).",
    "dnwell": "Deep N-well (PMOS).",
    "with_substrate_tap": "A second, outer tap ring on the substrate.",
}

TEMPLATES: dict[str, GTemplate] = {
    t.name: t
    for t in (
        GTemplate(
            "nmos",
            "One NMOS (gLayout `nmos`): fingers, width, length, tie ring, dummies.",
            {"width": 3.0, "length": None, "fingers": 1, "multipliers": 1, "with_tie": True,
             "with_dummy": True, "with_dnwell": True, "with_substrate_tap": True},
            _FET_DOCS,
        ),
        GTemplate(
            "pmos",
            "One PMOS (gLayout `pmos`): fingers, width, length, tie ring, dummies.",
            {"width": 3.0, "length": None, "fingers": 1, "multipliers": 1, "with_tie": True,
             "with_dummy": True, "dnwell": False, "with_substrate_tap": True},
            _FET_DOCS,
        ),
        GTemplate(
            "current_mirror",
            "Interdigitized two-transistor current mirror (reference and mirror fet, "
            "shorted source and gate).",
            {"numcols": 3, "device": "nfet", "with_dummy": True, "with_substrate_tap": False,
             "with_tie": True},
            {
                "numcols": "Columns of the interdigitized fets.",
                "device": "`nfet` or `pfet`.",
                "with_dummy": "Dummy fets on either side.",
                "with_substrate_tap": "Substrate tap ring.",
                "with_tie": "Tie ring.",
            },
        ),
        GTemplate(
            "diff_pair",
            "Common-centroid differential pair, two transistors in two rows, sources shorted.",
            {"width": 3.0, "fingers": 4, "length": None, "n_or_p_fet": True,
             "plus_minus_seperation": 0.0, "rmult": 1, "dummy": True, "substrate_tap": True},
            {
                "width": "Width of the transistors (um).",
                "fingers": "Fingers per transistor (2 or more).",
                "length": "Gate length (um); null is the PDK's minimum.",
                "n_or_p_fet": "True: NMOS pair, false: PMOS pair.",
                "plus_minus_seperation": "Extra space between the two transistors (um).",
                "rmult": "Routing width multiplier.",
                "dummy": "Dummy gates.",
                "substrate_tap": "Tap ring around the pair.",
            },
        ),
        GTemplate(
            "flipped_voltage_follower",
            "Flipped voltage follower (an input and a feedback transistor).",
            {"device_type": "nmos", "placement": "horizontal", "width": [6.6, 3.7],
             "length": [2.4, 2.0], "fingers": [1, 1], "multipliers": [2, 2]},
            {
                "device_type": "`nmos` or `pmos`.",
                "placement": "`horizontal` or `vertical`.",
                "width": "(input fet, feedback fet) in um.",
                "length": "(input fet, feedback fet) in um.",
                "fingers": "(input fet, feedback fet).",
                "multipliers": "(input fet, feedback fet).",
            },
        ),
        GTemplate(
            "opamp",
            "Two-stage opamp with MIM capacitor (a large cell: minutes, gigabytes).",
            {"half_diffpair_params": [6, 1, 4], "diffpair_bias": [6, 2, 4],
             "half_common_source_params": [7, 1, 10, 3], "half_common_source_bias": [6, 2, 8, 2],
             "output_stage_params": [5, 1, 16], "output_stage_bias": [6, 2, 4],
             "half_pload": [6, 1, 6], "mim_cap_size": [12, 12], "mim_cap_rows": 3, "rmult": 2,
             "with_antenna_diode_on_diffinputs": 5, "add_output_stage": False},
            {
                "half_diffpair_params": "(width, length, fingers) of half the input pair.",
                "diffpair_bias": "(width, length, fingers) of the input pair's bias mirror.",
                "half_common_source_params": "(width, length, fingers, multipliers) of the PMOS "
                "common-source amplifier.",
                "half_common_source_bias": "(width, length, fingers, multipliers) of the NMOS "
                "bias mirror.",
                "output_stage_params": "(width, length, fingers) of the output stage.",
                "output_stage_bias": "(width, length, fingers) of the output stage's mirror.",
                "half_pload": "(width, length, fingers) of the PMOS loads.",
                "mim_cap_size": "(width, length) of one MIM capacitor (um).",
                "mim_cap_rows": "Rows of the MIM capacitor array (two columns).",
                "rmult": "Routing width multiplier.",
                "with_antenna_diode_on_diffinputs": "Antenna diode size on the inputs "
                "(multiples of 1 um / 0.5 um).",
                "add_output_stage": "Add the output stage.",
            },
        ),
    )
}

PDKS = [SKY130]


def template_infos() -> list[TemplateInfo]:
    return [t.info(list(PDKS), default=t.name == "current_mirror") for t in TEMPLATES.values()]
