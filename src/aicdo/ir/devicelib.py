"""The device library: the backend-neutral result of cell creation.

A cell stage that can produce one writes ``device_lib.json`` next to its files (the paths in it
are relative to that file, so the directory can be copied):

- ``gds``: one GDS cell per distinct device (named ``DeviceLibrary.devices[].cell``);
- ``problem``: the `PlacementProblem` (abstracts with pins/metal shapes, instances, nets);
- ``netlist_lvs``: the LVS netlist of the cell; ``netlist``: the source netlist;
- ``devices``: per distinct device the model, parameters, terminal (pin) names and the instances
  with their nets, enough to describe each cell as a subcircuit (one device, or ``members``).

Placers and routers of other backends place and route this library instead of rebuilding the
cell. `LayoutRef.device_lib` holds the path of ``device_lib.json``.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_serializer

from aicdo.ir.netlist import Device, Netlist, write_spice
from aicdo.ir.physical import PlacementProblem

LIBRARY_FILE = "device_lib.json"
#: Files of a library directory that a consumer copies into its own run directory.
_COPY = ("devices.gds", "problem.json", "netlist_lvs.sp", "netlist.sp", "devices_preview.gds")


class LibraryError(Exception):
    pass


class LibraryMember(BaseModel):
    """One device of a multi-device cell (a differential pair, a mirror), in netlist form."""

    name: str = Field(description="Device name inside the cell subcircuit (M1, M2, ...)")
    model: str | None = None
    nodes: list[str] = Field(description="Terminal nodes, in card order, as cell pin names")
    params: dict[str, Any] = Field(default_factory=dict)


class LibraryDevice(BaseModel):
    """One distinct device cell: a GDS cell with pins, and every instance of it.

    A cell is either one device (``model`` and ``params``) or several (``members``: the
    subcircuit body, one card per member)."""

    kind: Literal["device", "abstract"] = Field(
        "device",
        description="'abstract': a fixed block (a standard cell) whose GDS cell is the abstract's "
        "own: pins and box, no model, no parameters, no sizing, no matching. Written to the "
        "file only when 'abstract' (a library of devices is unchanged)",
    )
    block: str = Field(description="Key into PlacementProblem.blocks")
    cell: str = Field(description="GDS cell name in the library's GDS")
    model: str | None = Field(None, description="Device model of the netlist")
    pins: list[str] = Field(description="Terminal names, in the order of the subcircuit ports")
    params: dict[str, Any] = Field(default_factory=dict, description="Device parameters (w, l...)")
    members: list[LibraryMember] = Field(
        default_factory=list,
        description="Devices of a multi-device cell; empty for a one-device cell",
    )
    unlaid: list[str] = Field(
        default_factory=list,
        description="Terminals in `pins` that the cell draws no pin for (a resistor's body `B`): "
        "recorded with the device and its instance nets, not ports of the cell's subcircuit",
    )
    @model_serializer(mode="wrap")
    def _ser(self, handler: Any) -> dict[str, Any]:
        out: dict[str, Any] = handler(self)
        if out.get("kind") == "device":
            out.pop("kind")
        return out

    @property
    def is_abstract(self) -> bool:
        return self.kind == "abstract"

    @property
    def card_nodes(self) -> list[str]:
        """The nodes of a one-device cell's card: its pins, with a tied bulk (a cell with `D`,
        `G`, `S` and no `B`: source and bulk are one net, drawn tied inside the cell) on `S`."""
        if {"D", "G", "S"} <= set(self.pins) and "B" not in self.pins:
            return [*self.pins, "S"]
        return list(self.pins)

    @property
    def laid_pins(self) -> list[str]:
        """The pins the GDS cell has (all but `unlaid`), in subcircuit port order."""
        return [p for p in self.pins if p not in self.unlaid]

    instances: dict[str, dict[str, str]] = Field(
        default_factory=dict, description="Instance name -> {pin: net}"
    )


_CAP_MODEL = re.compile(r"(^|[_.])cap", re.IGNORECASE)


def _card_name(dev: LibraryDevice) -> str:
    """Card name of a one-device subcircuit: a MOS is `M1`, a capacitor model `C1`, else `R1`.
    The letter decides the device class the reading tool (AICL's LVS) compares the layout's
    extracted device against: a capacitor written as an `R` card never matches."""
    if "G" in dev.pins:
        return "M1"
    return "C1" if dev.model and _CAP_MODEL.search(dev.model) else "R1"


class LibrarySummary(BaseModel):
    """What the UI shows of a library (Cell stage)."""

    producer: str
    pdk: str
    cell: str
    device_cells: int
    instances: int
    labelled: bool
    devices: list[dict[str, Any]]


class DeviceLibrary(BaseModel):
    version: int = 1
    producer: str = Field(description="Backend that created the cell")
    generator: str | None = Field(
        None,
        description="Who drew the device geometry when that is not the producer's default "
        "(MAGICAL on IHP: 'magical' = its own generator, unset = the native PCells)",
    )
    pdk: str
    cell: str = Field(description="Top cell of the design")
    gds: str = "devices.gds"
    pin_gds: str | None = Field(
        None,
        description="The same cells with a text label per pin shape (device pin name), for "
        "consumers that read pins from labels (AICL abstracts, ALIGN black boxes)",
    )
    problem: str = "problem.json"
    netlist_lvs: str = "netlist_lvs.sp"
    netlist: str = "netlist.sp"
    preview: str | None = None
    dbu_per_um: int = 1000
    ports: list[str] = Field(default_factory=list)
    devices: list[LibraryDevice] = Field(default_factory=list)
    alternatives: list[LibraryDevice] = Field(
        default_factory=list,
        description="Other drawn variants of the devices' cells (a producer that draws several "
        "concrete cells per primitive, ALIGN): no instances here; `for_placement` moves the "
        "instances a placement put on a variant onto it",
    )
    #: Directory of the file (set on load; not stored).
    dir: str | None = Field(None, exclude=True)

    # -- paths --------------------------------------------------------------------
    def path(self, name: str) -> Path:
        if self.dir is None:
            raise LibraryError("library has no directory (load it from its file)")
        return Path(self.dir) / name

    @property
    def file(self) -> Path:
        return self.path(LIBRARY_FILE)

    @property
    def gds_path(self) -> Path:
        return self.path(self.gds)

    @property
    def labelled_gds_path(self) -> Path:
        """The GDS whose cells carry pin labels (the plain GDS when there is no labelled one)."""
        return self.path(self.pin_gds) if self.pin_gds else self.gds_path

    @property
    def instance_count(self) -> int:
        return sum(len(d.instances) for d in self.devices)

    def load_problem(self) -> PlacementProblem:
        """The placement problem; each instance sits on the block of the device that holds it
        (`devices`, so a `for_placement` library answers with its variants)."""
        data = json.loads(self.path(self.problem).read_text())
        prob = PlacementProblem.model_validate(data.get("problem", data))
        block_of = {i: d.block for d in self.devices for i in d.instances}
        for inst in prob.instances:
            if inst.name in block_of and block_of[inst.name] in prob.blocks:
                inst.block = block_of[inst.name]
        return prob

    def for_placement(self, placement: Any) -> DeviceLibrary:
        """The library as a placement used it: an instance whose entry names another drawn cell
        (`placement.source.cells`, entry -> GDS cell) moves onto that variant of its device.
        Returns self when the placement names none. Raises `LibraryError` for a cell the library
        does not have."""
        src = getattr(placement, "source", None)
        cells: dict[str, str] = dict(getattr(src, "cells", None) or {})
        if not cells:
            return self
        by_cell = {d.cell: d for d in [*self.devices, *self.alternatives]}
        moved: dict[str, str] = {}
        for dev in self.devices:
            for inst in dev.instances:
                want = cells.get(inst)
                if want and want != dev.cell:
                    if want not in by_cell:
                        raise LibraryError(f"{inst} is placed on cell {want}, not in the library")
                    moved[inst] = want
        if not moved:
            return self
        new: dict[str, LibraryDevice] = {
            d.cell: d.model_copy(update={"instances": {}}) for d in by_cell.values()
        }
        for dev in self.devices:
            for inst, nets in dev.instances.items():
                new[moved.get(inst, dev.cell)].instances[inst] = dict(nets)
        used = [d for d in new.values() if d.instances]
        unused = [d for d in new.values() if not d.instances]
        return self.model_copy(update={"devices": used, "alternatives": unused})

    def summary(self) -> LibrarySummary:
        return LibrarySummary(
            producer=self.producer, pdk=self.pdk, cell=self.cell,
            device_cells=len(self.devices), instances=self.instance_count,
            labelled=bool(self.pin_gds),
            devices=[
                {"cell": d.cell, "model": d.model, "pins": d.pins, "count": len(d.instances),
                 **({"kind": d.kind} if d.is_abstract else {})}
                for d in self.devices
            ],
        )  # fmt: skip

    # -- io -----------------------------------------------------------------------
    @classmethod
    def load(cls, file: str | Path) -> DeviceLibrary:
        f = Path(file)
        try:
            lib = cls.model_validate_json(f.read_text())
        except (OSError, ValueError) as exc:
            raise LibraryError(f"cannot read the device library {f}: {exc}") from exc
        lib.dir = str(f.resolve().parent)
        return lib

    def save(self, directory: str | Path) -> Path:
        d = Path(directory)
        f = d / LIBRARY_FILE
        f.write_text(json.dumps(self.model_dump(mode="json"), indent=1))
        self.dir = str(d.resolve())
        return f

    def check(self) -> None:
        """Raise `LibraryError` when a file of the library is missing."""
        for n in (self.gds, self.problem):
            if not self.path(n).is_file():
                raise LibraryError(f"device library file missing: {self.path(n)}")

    def copy_to(self, dest: str | Path) -> Path:
        """Copy the library's files into ``dest`` (a consumer's run directory); the producer's
        files are never touched. Returns the copy's ``device_lib.json``."""
        self.check()
        d = Path(dest)
        d.mkdir(parents=True, exist_ok=True)
        extra = [n for n in (self.pin_gds, self.preview) if n]
        for n in {*_COPY, self.gds, self.problem, self.netlist_lvs, self.netlist, *extra}:
            src = self.path(n)
            if src.is_file():
                shutil.copyfile(src, d / n)
        shutil.copyfile(self.file, d / LIBRARY_FILE)
        return d / LIBRARY_FILE

    # -- one-device subcircuits (AICL abstracts, ALIGN black boxes) ----------------
    def device_subckts(self) -> Netlist:
        """One subcircuit per distinct device cell (named after its GDS cell, ports = pins); a
        multi-device cell's body holds one card per member."""
        subs: list[Netlist] = []
        for dev in self.devices:
            if dev.is_abstract:
                # a fixed block: ports only, no card (there is no device to size or match)
                subs.append(Netlist(name=dev.cell, ports=dev.laid_pins, devices=[]))
                continue
            if dev.members:
                subs.append(
                    Netlist(
                        name=dev.cell,
                        ports=dev.laid_pins,
                        devices=[
                            Device(
                                name=m.name, model=m.model, terminals=list(m.nodes),
                                params=dict(m.params),
                            )
                            for m in dev.members
                        ],
                    )
                )  # fmt: skip
                continue
            # a tied bulk is not a pin: its node is the source pin
            card_nodes = dev.card_nodes
            subs.append(
                Netlist(
                    name=dev.cell,
                    ports=dev.laid_pins,
                    devices=[
                        Device(
                            name=_card_name(dev),
                            model=dev.model,
                            terminals=card_nodes,
                            params=dict(dev.params),
                        )
                    ],
                )
            )
        return Netlist(subckts=subs)

    def device_subckts_spice(self) -> str:
        return write_spice(self.device_subckts()) + ".end\n"

    def top_spice(self, name: str | None = None) -> str:
        """The top subcircuit as calls of the device subcircuits (instance names kept)."""
        by_inst: dict[str, tuple[LibraryDevice, dict[str, str]]] = {}
        for dev in self.devices:
            for inst, nets in dev.instances.items():
                by_inst[inst] = (dev, nets)
        devices: list[Device] = []
        for inst, (dev, nets) in by_inst.items():
            terms = [nets.get(p) or f"nc_{inst}_{p}" for p in dev.laid_pins]
            call = inst if inst[:1].upper() == "X" else f"X{inst}"
            devices.append(Device(name=call, model=dev.cell, terminals=terms))
        top = Netlist(name=name or self.cell, ports=list(self.ports), devices=devices)
        return write_spice(top) + ".end\n"
