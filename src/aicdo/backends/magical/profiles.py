"""Per-PDK profiles for MAGICAL's placer and router adapters (IHP SG13G2 and SKY130A).

MAGICAL's own device generator is hard-wired to a mock TSMC40-like PDK, but IdeaPlaceEx and
Anaroute only see geometry: abstracts (placer) and a LEF plus a techfile (router). On a real PDK
the devices are the native engine's, the routing stack comes from the tech LEF (`Tech`), and the
`PdkProfile` holds what the LEF does not say: the GDS numbers of the layers Anaroute needs besides
routing and cut layers, the grid step and the deck values of the cut/enclosure rules.

A profile is data; `anaroute_tech`, `router_options` and `simple_tech_text` work for any profile.
`ihp.py` keeps the old IHP-only names as thin wrappers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from aicdo.backends.native.geometry import (
    DEFAULT_ENDCAP,
    VIA1_M1_SIDE,
    pad_enclosure,
    via_geometry,
)
from aicdo.ir.physical import IHP_SG13G2_EXTRA_LAYERS, Tech, ViaDef


@dataclass(frozen=True)
class PdkProfile:
    pdk: str
    label: str
    #: routing layers Anaroute may use, bottom to top (the first one carries the pins)
    routing: tuple[str, ...]
    #: front-end layers (name -> GDS layer) for IdeaPlaceEx's techfile; the OD one is `od`
    layers: dict[str, int]
    od: str
    masterslice: str
    base_cut: str
    grid_step_nm: int
    via_endcap: int
    #: minimum area per routing layer in um2 when the tech LEF does not carry it
    min_area_um2: dict[str, float] = field(default_factory=dict)
    #: True when the first layer's enclosure of the first cut needs the Via1/Metal1 side rule
    metal1_pins: bool = True
    #: Anaroute compares via-rule overhangs per axis and the layers alternate direction, so the
    #: enclosure must be the same along and across (sky130: end 0.06 vs side 0.03 break it)
    symmetric_vias: bool = False

    @property
    def od_layer(self) -> int:
        return self.layers[self.od]


IHP = PdkProfile(
    pdk="ihp-sg13g2",
    label="IHP SG13G2",
    routing=("Metal1", "Metal2", "Metal3", "Metal4", "Metal5"),
    layers={n: g for n, (g, _d) in IHP_SG13G2_EXTRA_LAYERS.items()},
    od="Activ",
    masterslice="GatPoly",
    base_cut="Cont",
    grid_step_nm=100,
    via_endcap=DEFAULT_ENDCAP,
    # IHP deck: M1.d 0.09, Metal2..5 0.144
    min_area_um2={
        "Metal1": 0.09,
        "Metal2": 0.144,
        "Metal3": 0.144,
        "Metal4": 0.144,
        "Metal5": 0.144,
    },
)

SKY130A = PdkProfile(
    pdk="sky130A",
    label="SKY130A",
    routing=("li1", "met1", "met2", "met3", "met4"),
    layers={
        "nwell": 64,
        "diff": 65,
        "tap": 65,
        "poly": 66,
        "licon1": 66,
        "nsdm": 93,
        "psdm": 94,
        "npc": 95,
    },  # fmt: skip
    od="diff",
    masterslice="poly",
    base_cut="licon1",
    grid_step_nm=170,
    via_endcap=65,
    metal1_pins=False,
    symmetric_vias=True,
)

PROFILES: dict[str, PdkProfile] = {p.pdk: p for p in (IHP, SKY130A)}
ANAROUTE_LAYERS = 5


def profile_for(pdk: str | None) -> PdkProfile | None:
    """The profile of a PDK name (spellings of sky130A included); None for mock techs."""
    if not pdk:
        return None
    low = pdk.lower()
    if low in {"sky130a", "sky130", "sky130b"}:
        return SKY130A
    return PROFILES.get(pdk)


def profile_of_tech(tech: Tech | dict[str, Any]) -> PdkProfile | None:
    name = tech.get("name") if isinstance(tech, dict) else tech.name
    return profile_for(str(name))


def anaroute_tech(tech: Tech, profile: PdkProfile, layers: int = ANAROUTE_LAYERS) -> Tech:
    """The profile's routing stack as Anaroute sees it, with deck-complete vias.

    Cut widths and enclosures the tech LEF lacks (IHP: Via1's width, one-sided enclosures) are
    completed from the deck defaults of the native via writer (`geometry.via_geometry`); on a
    tech with end-of-line data (sky130) the LEF values are used as they are.
    """
    order = {n: i for i, n in enumerate(profile.routing)}
    keep = sorted((lay for lay in tech.layers if lay.name in order), key=lambda x: order[x.name])
    keep = keep[:layers]
    names = {lay.name for lay in keep}
    vias: list[ViaDef] = []
    for v in tech.vias:
        if v.lower in names and v.upper in names:
            cut, _endcap, side = via_geometry(tech, v)
            lo, up = pad_enclosure(v, False), pad_enclosure(v, True)
            if lo is not None and up is not None:
                enc_l, enc_u = lo[0], up[0]
            else:
                first = profile.metal1_pins and v.lower == profile.routing[0]
                enc_l = max(v.enclosure_lower or 0, side, VIA1_M1_SIDE if first else 0)
                enc_u = max(v.enclosure_upper or 0, side)
            # Anaroute asserts that the lower layer's enclosure across the track is not smaller
            # than the upper layer's (sky130: li1 0 vs met1 0.03 around mcon)
            enc_l = max(enc_l, enc_u)
            if profile.symmetric_vias:
                enc_l = enc_u = max(enc_l, enc_u, profile.via_endcap)
            vias.append(
                v.model_copy(
                    update={"cut_width": cut, "enclosure_lower": enc_l, "enclosure_upper": enc_u}
                )
            )
    return tech.model_copy(update={"layers": keep, "vias": vias})


def router_options(tech: Tech, profile: PdkProfile) -> dict[str, Any]:
    """Anaroute adapter options: base layers, OD number, via endcap, minimum areas."""
    areas = {n: round(a * tech.dbu_per_um**2) for n, a in profile.min_area_um2.items()}
    for lay in tech.layers:  # the tech LEF's own AREA wins when it carries one
        if lay.min_area and lay.name in profile.routing:
            areas[lay.name] = lay.min_area
    return {
        "od_layer": profile.od_layer,
        "base_layers": [
            {
                "name": profile.masterslice,
                "type": "MASTERSLICE",
                "gds_layer": profile.layers[profile.masterslice],
            },
            {
                "name": profile.base_cut,
                "type": "CUT",
                "gds_layer": profile.layers[profile.base_cut],
            },
        ],
        "via_endcap": profile.via_endcap,
        "min_area": areas,
    }


def simple_tech_text(tech: Tech, profile: PdkProfile) -> str:
    """IdeaPlaceEx `techfile.simple` (layer name and GDS number per line)."""
    rows: list[tuple[str, int]] = list(profile.layers.items())
    rows += [(lay.name, lay.gds_layer) for lay in tech.layers]
    rows += [(v.name, v.gds_layer) for v in tech.vias]
    return "".join(f"{n:<16}{g}\n" for n, g in rows)
