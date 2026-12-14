"""PDK descriptors: references to files in an installed PDK (never copied)."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator

_DATA = Path(__file__).parent / "data"


class SimLib(BaseModel):
    """One `.lib <file> <section>` include; the section depends on the corner."""

    file: str = Field(description="Path relative to pdk_root (or absolute)")
    sections: dict[str, str] = Field(default_factory=dict, description="corner -> lib section")
    section: str | None = Field(None, description="Section for corners not in `sections`")
    optional: bool = Field(False, description="Skip the library when the file is missing")

    def section_for(self, corner: str) -> str | None:
        return self.sections.get(corner, self.section)


class SimSetup(BaseModel):
    """How to set up one simulator (ngspice, xyce, spectre) for a PDK."""

    libs: list[SimLib] = Field(default_factory=list)
    includes: list[str] = Field(default_factory=list, description="Plain `.include` files")
    default_corner: str = "tt"
    osdi: list[str] = Field(default_factory=list, description="OSDI files to preload")
    plugins: list[str] = Field(
        default_factory=list, description="Simulator plugin libraries (Xyce `-plugin`)"
    )
    init: list[str] = Field(default_factory=list, description="Extra init lines")
    overlay: bool = Field(
        False,
        description="The paths of this setup hang off a converted-model overlay root that the "
        "simulator backend's config supplies (`[backends.<sim>] model_roots.<pdk>` or "
        "`model_root`, see `overlay_root`), not off the PDK root: the models were converted "
        "for this simulator outside the PDK checkout",
    )
    overlay_search: str | None = Field(
        None,
        description="Default place to look for the overlay root when the backend config sets "
        "none: a directory (`{pdk}` = PDK name, `~` expanded) whose subdirectories are converted "
        "revisions, each holding `<rev>/<pdk>/` with `libs.tech/<sim>/models` (see "
        "`resolve_overlay`)",
    )
    include_dirs: list[str] = Field(
        default_factory=list,
        description="Directories the simulator searches for relative include/lib files",
    )
    module_dirs: list[str] = Field(
        default_factory=list,
        description="Directories the simulator searches for compiled model modules",
    )

    def corners(self) -> list[str]:
        return sorted({c for lib in self.libs for c in lib.sections} | {self.default_corner})


class DeviceCardSpec(BaseModel):
    """How the PDK's tools read one family of primitive devices in a standard SPICE netlist (the
    xschem form for IHP: `XM1 d g s b sg13_lv_nmos w=1.2u l=0.13u ng=3 m=1`). Used by the
    netlist converter (`ir/netlist_convert.py`); the converter has no per-PDK code."""

    models: str = Field(description="Regex (full match, case-insensitive) of the device models")
    card: str = Field("X", description="Letter an emitted device name starts with")
    terminals: list[str] = Field(
        description="Terminal roles in card order (`d g s b` for a MOS, `p n b` for a resistor)"
    )
    spice_terminals: list[str] | None = Field(
        None,
        description="Terminal roles of the same device written as a plain M/R/C card, when that "
        "differs from `terminals` (default: the same)",
    )
    terminal_defaults: dict[str, str] = Field(
        default_factory=dict,
        description="Net a role gets when the source device lacks it (resistor body: sub!)",
    )
    params: dict[str, float | str | None] = Field(
        default_factory=dict,
        description="Parameters the card carries, in order, with their defaults (None: required)",
    )
    param_aliases: dict[str, str] = Field(
        default_factory=dict, description="Source parameter name -> card parameter name (nf: ng)"
    )
    fingers: str | None = Field(None, description="Card parameter holding the finger count")
    multiplier: str | None = Field("m", description="Card parameter holding the multiplier")
    w_total: bool = Field(
        True,
        description="`w` is the total width over the fingers (IHP; sky130: per finger)",
    )
    lvs_card: str | None = Field(
        None,
        description="Card letter an LVS reader wants for these devices (`M` transistors, `R` "
        "resistors, `C` capacitors: KLayout's reader takes primitives as plain cards, an X "
        "call is an unknown subcircuit to it); None: the card is read as it is",
    )
    substrate_terminal: str | None = Field(
        None,
        description="Terminal role (one of `terminals`, usually `b`) that ties to the process "
        "substrate for the devices of this card that match `substrate_models`: an NMOS bulk in a "
        "p-substrate process. An N-well PMOS bulk is not the substrate: leave it unset",
    )
    substrate_models: str | None = Field(
        None,
        description="Regex (full match, case-insensitive) of the models of this card whose "
        "`substrate_terminal` is the substrate; None: every model of the card",
    )
    length_params: list[str] = Field(default_factory=lambda: ["w", "l"])
    length_unit: float = Field(1e-6, description="Metres per unit of a written length")
    length_suffix: str = Field("u", description="Suffix a written length gets (`u`, or none)")
    plain_length_unit: float = Field(
        1.0,
        description="Metres per unit of a source length written without a suffix that is "
        ">= 1e-3 (sky130 netlists: plain micrometres, 1e-6)",
    )


class PdkDevice(BaseModel):
    """A primitive the schematic editor can add: its model and how a netlist card spells it."""

    kind: str = Field(description="nmos, pmos, res, cap, ind, diode, npn or pnp")
    model: str = Field(description="Model or subckt name (`sg13_lv_nmos`, `rppd`)")
    letter: str = Field(
        "X", description="Instance letter: X for models that are subckts, M/R/C/Q/D otherwise"
    )
    pins: list[str] = Field(default_factory=list, description="Terminal names in card order")
    params: dict[str, str] = Field(
        default_factory=dict, description="Default instance parameters (netlist spelling)"
    )
    label: str = Field("", description="Short description for the palette")

    @field_validator("params", mode="before")
    @classmethod
    def _params_as_text(cls, v: object) -> object:
        # YAML reads `ng: 1` as an int; the netlist spelling is the text
        return {str(k): str(x) for k, x in v.items()} if isinstance(v, dict) else v


class PdkDescriptor(BaseModel):
    name: str
    description: str = ""
    layer_map: str | None = None
    layer_properties: str | None = None
    tech_lef: str | None = Field(None, description="Technology LEF (routing layers, cuts, grid)")
    klayout_tech: str | None = None
    drc: dict[str, str] = Field(default_factory=dict, description="tool -> deck path")
    lvs: dict[str, str] = Field(default_factory=dict, description="tool -> deck/setup path")
    drc_deck_calibre: str | None = Field(None, description="Calibre DRC rule file")
    lvs_deck_calibre: str | None = Field(None, description="Calibre LVS rule file")
    drc_deck_pvs: str | None = Field(None, description="PVS/Pegasus DRC rule file")
    lvs_deck_pvs: str | None = Field(None, description="PVS/Pegasus LVS rule file")
    magic_rc: str | None = None
    xschem_rc: str | None = None
    model_paths: list[str] = Field(default_factory=list)
    sim: dict[str, SimSetup] = Field(default_factory=dict, description="simulator -> setup")
    pdk_root: str | None = Field(None, description="Absolute root the relative paths hang off")
    container_subdir: str | None = Field(
        None,
        description="Where this PDK lives below a directory holding several PDKs "
        "(e.g. `~/tools/PDKs`): lets one `pdk_root` serve every PDK of a project",
    )
    extra_layers: dict[str, list[int]] = Field(
        default_factory=dict,
        description="Layer name -> [gds layer, datatype] for layers the `.map` file lacks",
    )
    boundary: list[str | int] | None = Field(
        None, description="Cell boundary layer: [name, gds layer, datatype]"
    )
    pin_datatype: int = Field(2, description="Datatype of the pin purpose of routing layers")
    label_datatype: int = Field(25, description="Datatype of the label purpose of routing layers")
    label_ports_only: bool = Field(
        False,
        description="Label only the circuit's ports in routed layouts (decks that compare the "
        "pin count: sky130 KLayout LVS)",
    )
    well_spacing_um: float | None = Field(
        None,
        description="Minimum spacing between two wells of different potential (um): blocks keep "
        "half of it free on every side so abutting cells obey it (abstract blocks)",
    )
    lef_pads: bool = Field(
        False,
        description="Use the tech LEF via enclosures. Routing layer minimum areas are read "
        "from the LEF independently.",
    )
    magic_ports: bool = Field(
        False,
        description="Turn the layout's text labels into Magic ports before extraction (GDS "
        "written by aicdo labels only the circuit's ports)",
    )
    env: dict[str, str] = Field(
        default_factory=dict,
        description="Environment for Magic / Netgen runs; `{root}` is the PDK root, `{parent}` "
        "its parent directory (the sky130 rc file reads $PDK_ROOT = the parent)",
    )
    drc_vars: dict[str, str] = Field(
        default_factory=dict, description="Extra `-rd` variables for the KLayout DRC deck"
    )
    lvs_vars: dict[str, str] = Field(
        default_factory=dict, description="Extra `-rd` variables for the KLayout LVS deck"
    )
    device_cards: list[DeviceCardSpec] = Field(
        default_factory=list,
        description="Primitive device cards the PDK's tools read (netlist converter)",
    )
    drc_variants: dict[str, str] = Field(
        default_factory=dict,
        description="KLayout DRC deck variant -> deck path (`default` is `drc.klayout`)",
    )
    devices: list[PdkDevice] = Field(
        default_factory=list,
        description="Primitives the schematic editor offers (models, pins, default parameters)",
    )

    def sim_setup(self, simulator: str) -> SimSetup | None:
        return self.sim.get(simulator)

    def device_card(self, model: str | None) -> DeviceCardSpec | None:
        """The device card of a model (full, case-insensitive regex match), or None."""
        if not model:
            return None
        for spec in self.device_cards:
            if re.fullmatch(spec.models, model, re.IGNORECASE):
                return spec
        return None

    def substrate_role(self, model: str | None) -> str | None:
        """The terminal role of a device of `model` that is the process substrate (`b` for an
        NMOS in a p-substrate process), or None: the card names none, or the model is not one of
        its `substrate_models` (an N-well PMOS)."""
        spec = self.device_card(model)
        if spec is None or not spec.substrate_terminal or not model:
            return None
        if spec.substrate_models and not re.fullmatch(spec.substrate_models, model, re.IGNORECASE):
            return None
        return spec.substrate_terminal

    def terminal_nets(self, model: str | None, nodes: list[str]) -> dict[str, str] | None:
        """Terminal role (`d`, `g`, `p`, `n`, `b`...) -> net for the nodes of a device card of
        `model`, in the card's `terminals` order (a card with fewer nodes leaves the rest out;
        `terminal_defaults` are not applied). None when the PDK has no card for the model."""
        spec = self.device_card(model)
        if spec is None:
            return None
        return dict(zip(spec.terminals, nodes, strict=False))

    def sim_libs(
        self, simulator: str, corner: str | None = None, root: str | Path | None = None
    ) -> list[tuple[Path, str | None]]:
        """Resolved (file, section) pairs for a corner (default: the setup's default corner).

        Libraries without a section for the corner are skipped. Raises ValueError for a
        corner that no library knows. `root` replaces the PDK root (an overlay setup).
        """
        setup = self.sim_setup(simulator)
        if setup is None:
            raise ValueError(f"PDK {self.name} has no {simulator} simulation setup")
        corner = corner or setup.default_corner
        if corner not in setup.corners():
            raise ValueError(
                f"PDK {self.name} has no corner {corner!r} for {simulator}; "
                f"known: {', '.join(setup.corners())}"
            )
        out: list[tuple[Path, str | None]] = []
        for lib in setup.libs:
            section = lib.section_for(corner)
            if section is None:
                continue
            path = self.resolve(lib.file, root)
            assert path is not None
            if lib.optional and not path.is_file():
                continue
            out.append((path, section))
        return out

    def resolve(self, rel: str | None, pdk_root: str | Path | None = None) -> Path | None:
        """Absolute path for a descriptor-relative path."""
        if rel is None:
            return None
        p = Path(rel)
        if p.is_absolute():
            return p
        root = pdk_root or self.pdk_root
        if root is None:
            raise ValueError(f"pdk_root is not set; cannot resolve {rel!r} for PDK {self.name}")
        return Path(root).expanduser() / p

    def with_root(self, pdk_root: str | Path | None) -> PdkDescriptor:
        return self.model_copy(update={"pdk_root": str(pdk_root) if pdk_root else self.pdk_root})

    def drc_deck_variants(self) -> list[str]:
        """Names of the KLayout DRC deck variants (`default` first)."""
        names = ["default"] if self.drc.get("klayout") else []
        return names + [v for v in self.drc_variants if v != "default"]

    def klayout_drc_deck(self, variant: str | None = None) -> str | None:
        """Descriptor-relative path of the KLayout DRC deck of a variant (None if unknown)."""
        if not variant or variant == "default":
            return self.drc.get("klayout")
        return self.drc_variants.get(variant)

    def tool_env(self) -> dict[str, str]:
        """`env` with `{root}` / `{parent}` filled in (empty when the root is not set)."""
        if not self.pdk_root:
            return {}
        root = Path(self.pdk_root).expanduser()
        return {
            k: v.format(root=str(root), parent=str(root.parent), name=self.name)
            for k, v in self.env.items()
        }

    def root_matches(self, root: str | Path) -> bool:
        """True when `root` looks like this PDK's root (its layer map or tech file exists)."""
        base = Path(root).expanduser()
        probe = self.layer_map or self.klayout_tech or self.magic_rc
        return bool(probe) and (base / str(probe)).is_file()


def resolve_pdk_root(
    desc: PdkDescriptor,
    pdk_root: str | Path | None,
    pdk_roots: dict[str, str] | None = None,
) -> str | None:
    """The root directory of one PDK for a project.

    Order: an explicit `[pdk_roots] <name> = ...` entry; the global `pdk_root` if it is this
    PDK's root; `pdk_root/<container_subdir>` if it is a directory holding several PDKs; else
    the global `pdk_root` unchanged (so a single-PDK project behaves as before).
    """
    explicit = (pdk_roots or {}).get(desc.name)
    if explicit:
        return str(Path(explicit).expanduser())
    if not pdk_root:
        return None
    base = Path(pdk_root).expanduser()
    if desc.root_matches(base):
        return str(base)
    if desc.container_subdir:
        cand = base / desc.container_subdir
        if desc.root_matches(cand):
            return str(cand)
    return str(base)


def pdk_roots_of(
    pdk_root: str | Path | None, pdk_roots: dict[str, str] | None = None
) -> dict[str, str]:
    """Resolved root of every shipped PDK (see `resolve_pdk_root`); PDKs without one are skipped."""
    out: dict[str, str] = {}
    for name in available_pdks():
        root = resolve_pdk_root(load_pdk(name), pdk_root, pdk_roots)
        if root:
            out[name] = root
    return out


def overlay_root(settings: Mapping[str, Any] | None, pdk: str) -> str | None:
    """The overlay root a simulator backend's settings give for `pdk` (`SimSetup.overlay`):
    `model_roots.<pdk>` first, then `model_root`; `~` is expanded. None when not configured."""
    cfg = settings or {}
    roots = cfg.get("model_roots")
    root = roots.get(pdk) if isinstance(roots, dict) else None
    root = root or cfg.get("model_root")
    return str(Path(str(root)).expanduser()) if root else None


@dataclass
class OverlayRoot:
    """Result of `resolve_overlay`: `root` is None when nothing was found (`error` then names
    why, or is empty when simply nothing is configured and no default location holds one)."""

    root: str | None = None
    source: str = ""  # "config" or "default location <dir>"
    error: str = ""


def resolve_overlay(
    settings: Mapping[str, Any] | None, desc: PdkDescriptor, simulator: str
) -> OverlayRoot:
    """The overlay root for `desc`'s `simulator` setup: the explicit setting (`overlay_root`)
    always wins; else the setup's `overlay_search` directory is scanned for converted revisions
    (`<rev>/<pdk>/libs.tech/<simulator>/models`). Exactly one is used; several is an error
    (never picked silently); none leaves `root` None."""
    explicit = overlay_root(settings, desc.name)
    if explicit:
        return OverlayRoot(explicit, "config")
    setup = desc.sim_setup(simulator)
    if setup is None or not setup.overlay_search:
        return OverlayRoot()
    base = Path(setup.overlay_search.format(pdk=desc.name)).expanduser()
    if not base.is_dir():
        return OverlayRoot()
    found = sorted(
        d / desc.name
        for d in base.iterdir()
        if (d / desc.name / "libs.tech" / simulator / "models").is_dir()
    )
    if len(found) > 1:
        return OverlayRoot(
            error=f"several converted {simulator} model overlays for {desc.name} under {base}: "
            f"{', '.join(str(f) for f in found)}; set [backends.{simulator}] "
            f"model_roots.{desc.name} to the one to use"
        )
    if found:
        return OverlayRoot(str(found[0]), f"default location {base}")
    return OverlayRoot()


def available_pdks() -> list[str]:
    return sorted(p.stem for p in _DATA.glob("*.yaml"))


def _load_file(path: Path) -> dict[str, Any]:
    if path.suffix == ".toml":
        with open(path, "rb") as f:
            return tomllib.load(f)
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"{path}: PDK descriptor must be a mapping")
    return data


def load_pdk(
    name_or_path: str | Path,
    pdk_root: str | Path | None = None,
    pdk_roots: dict[str, str] | None = None,
) -> PdkDescriptor:
    """Load a shipped descriptor by name, or a YAML/TOML file by path.

    `pdk_root` may be the PDK's own root or a directory holding several PDKs, and `pdk_roots`
    maps PDK names to roots (see `resolve_pdk_root`).
    """
    p = Path(name_or_path)
    if p.suffix in {".yaml", ".yml", ".toml"} and p.is_file():
        desc = PdkDescriptor.model_validate(_load_file(p))
    else:
        f = _DATA / f"{name_or_path}.yaml"
        if not f.is_file():
            raise FileNotFoundError(
                f"unknown PDK {name_or_path!r}; shipped: {', '.join(available_pdks())}"
            )
        desc = PdkDescriptor.model_validate(_load_file(f))
    return desc.with_root(resolve_pdk_root(desc, pdk_root, pdk_roots))
