"""Writing a device library: the generic part of Cell creation, shared by every backend.

A backend that creates cells (native PCells, ALIGN primitives, a plugin) describes what it made
and `DeviceLibraryBuilder` does the rest: the problem (abstracts with pins and metal, instances,
nets), ``devices.gds`` (merged from the backend's cell files, or the file the backend wrote),
``devices_pins.gds`` (a text label per pin shape), the source and LVS netlists and
``device_lib.json``. The backend supplies only its specifics:

- ``add_cell(CellEntry)``: one distinct device cell: GDS cell name, box, pins with shapes, and
  either the one device it holds (``model`` / ``params``) or its ``members`` (a multi-device
  cell such as a differential pair, in netlist form);
- ``add_instance(InstanceEntry)``: an instance of a cell with its pin -> net map;
- the cell files (``write(gds_files=...)``) and the netlists.

Consumers (placers and routers of other backends) read the result through `DeviceLibrary`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aicdo.ir.cellspec import Constraints
from aicdo.ir.devicelib import DeviceLibrary, LibraryDevice, LibraryMember
from aicdo.ir.gdslib import (
    GdsLibError,
    Label,
    add_boundaries,
    add_labels,
    cell_names,
    merge_gds,
)
from aicdo.ir.physical import (
    Block,
    InstanceDef,
    LayerRect,
    Net,
    NetKind,
    Pin,
    PinRef,
    PlacementProblem,
    Tech,
)

_POWER = re.compile(r"^(vdd|vcc|avdd|dvdd|vdda|vddd)", re.I)
_GROUND = re.compile(r"^(vss|gnd|agnd|dgnd|vssa|vssd|0)$", re.I)


def net_kind(name: str) -> NetKind:
    if _GROUND.match(name):
        return "ground"
    if _POWER.match(name):
        return "power"
    return "signal"


class LibraryBuildError(Exception):
    """The library cannot be written (a message for the user)."""


@dataclass
class CellEntry:
    """One distinct device cell."""

    block: str  # key into PlacementProblem.blocks
    cell: str  # GDS cell name
    width: int
    height: int
    pins: list[Pin]
    obstructions: list[LayerRect] = field(default_factory=list)
    #: terminal names in subcircuit port order (default: the pins' order)
    pin_order: list[str] | None = None
    model: str | None = None  # a one-device cell
    params: dict[str, Any] = field(default_factory=dict)
    members: list[LibraryMember] = field(default_factory=list)  # a multi-device cell
    #: terminals of the device that the cell draws no pin for (a resistor's body): they are
    #: subcircuit ports and instance nets of the library, but not pins of the placement problem
    unlaid: list[str] = field(default_factory=list)
    #: another drawn variant of a cell that has instances (same device, other geometry): in the
    #: files, listed as `DeviceLibrary.alternatives`, no instance of its own
    alternative: bool = False
    #: "abstract": a fixed block (standard cell): no model / params, never sized or matched
    kind: str = "device"


@dataclass
class InstanceEntry:
    name: str
    block: str
    nets: dict[str, str]  # cell pin -> net
    params: dict[str, float | int | str] = field(default_factory=dict)


class DeviceLibraryBuilder:
    """Collects cells and instances, then `write`s the library into a run directory."""

    def __init__(
        self,
        *,
        producer: str,
        pdk: str,
        cell: str,
        tech: Tech,
        ports: Sequence[str],
        dbu_per_um: int | None = None,
        net_kind_of: Callable[[str], NetKind] = net_kind,
        generator: str | None = None,
    ) -> None:
        self.producer, self.pdk, self.cell, self.tech = producer, pdk, cell, tech
        self.ports = list(ports)
        self.dbu_per_um = dbu_per_um or tech.dbu_per_um
        self._net_kind = net_kind_of
        self.generator = generator  # who drew the devices, when not the producer's default
        self.cells: dict[str, CellEntry] = {}
        self.instances: list[InstanceEntry] = []

    # -- what the backend supplies ---------------------------------------------------
    def add_cell(self, entry: CellEntry) -> None:
        self.cells[entry.block] = entry

    def add_instance(self, entry: InstanceEntry) -> None:
        if entry.block not in self.cells:
            raise LibraryBuildError(f"instance {entry.name}: no cell {entry.block!r} added")
        self.instances.append(entry)

    # -- derived ------------------------------------------------------------------
    def problem(
        self, constraints: Constraints | None = None, gds_path: str = "devices.gds"
    ) -> PlacementProblem:
        blocks = {
            k: Block(
                name=k, width=c.width, height=c.height, pins=c.pins,
                obstructions=c.obstructions, gds_path=gds_path, cell=c.cell,
            )
            for k, c in self.cells.items()
        }  # fmt: skip
        net_pins: dict[str, list[PinRef]] = {}
        for i in self.instances:
            unlaid = self.cells[i.block].unlaid
            for pin, net in i.nets.items():
                if pin in unlaid:
                    continue
                net_pins.setdefault(net, []).append(PinRef(instance=i.name, pin=pin))
        return PlacementProblem(
            name=self.cell,
            tech=self.tech,
            blocks=blocks,
            instances=[
                InstanceDef(name=i.name, block=i.block, params=i.params) for i in self.instances
            ],
            nets=[Net(name=n, pins=p, kind=self._net_kind(n)) for n, p in net_pins.items()],
            constraints=constraints or Constraints(),
            spacing=0,
        )

    def library(self) -> DeviceLibrary:
        by: dict[str, LibraryDevice] = {}
        for i in self.instances:
            c = self.cells[i.block]
            dev = by.get(i.block)
            if dev is None:
                dev = by[i.block] = LibraryDevice(
                    kind=c.kind,
                    block=i.block, cell=c.cell, model=c.model,
                    pins=list(c.pin_order or [p.name for p in c.pins]),
                    params=dict(c.params), members=list(c.members), unlaid=list(c.unlaid),
                )  # fmt: skip
            dev.instances[i.name] = dict(i.nets)
        alts = [
            LibraryDevice(
                block=c.block, cell=c.cell, model=c.model,
                pins=list(c.pin_order or [p.name for p in c.pins]),
                params=dict(c.params), members=list(c.members),
            )
            for c in self.cells.values()
            if c.alternative and c.block not in by
        ]  # fmt: skip
        return DeviceLibrary(
            producer=self.producer, pdk=self.pdk, cell=self.cell, dbu_per_um=self.dbu_per_um,
            ports=list(self.ports), devices=list(by.values()), alternatives=alts,
            generator=self.generator,
        )  # fmt: skip

    def label_cells(self, problem: PlacementProblem | None = None) -> dict[str, list[Label]]:
        """A label (the pin name) at the centre of every pin shape, per GDS cell. Shapes on a
        layer the tech does not know are skipped."""
        blocks = (problem or self.problem()).blocks
        out: dict[str, list[Label]] = {}
        for b in blocks.values():
            texts: list[Label] = []
            for pin in b.pins:
                for sh in pin.shapes:
                    try:
                        lay = self.tech.layer(sh.layer)
                    except KeyError:
                        continue
                    cx, cy = sh.rect.center()
                    texts.append(
                        Label(
                            pin.name, lay.gds_layer, self.tech.label_datatype, round(cx), round(cy)
                        )
                    )
            out[b.cell or b.name] = texts
        return out

    # -- writing --------------------------------------------------------------------
    def write(
        self,
        run: Path,
        *,
        netlist: str,
        netlist_lvs: str,
        gds_files: Sequence[Path] | None = None,
        problem: PlacementProblem | None = None,
        constraints: Constraints | None = None,
        extra_problem: Mapping[str, Any] | None = None,
        labelled: bool = True,
    ) -> tuple[DeviceLibrary, list[str]]:
        """Write ``devices.gds`` (merged from ``gds_files`` when given, else the file the backend
        already wrote there), ``problem.json``, ``netlist.sp``, ``netlist_lvs.sp``,
        ``devices_pins.gds`` and ``device_lib.json`` into ``run``. ``problem`` replaces the
        built one (a backend that has its own). Returns (library, messages); a failed label file
        is a message and leaves ``pin_gds`` unset."""
        run.mkdir(parents=True, exist_ok=True)
        msgs: list[str] = []
        if gds_files:
            try:
                merge_gds(gds_files, run / "devices.gds", self.dbu_per_um)
                bl = self.tech.boundary_layer
                if bl is not None:  # consumers read each cell's outline from the boundary layer
                    tmp = run / "devices.tmp.gds"
                    boxes = {
                        c.cell: (bl.gds_layer, bl.gds_datatype, 0, 0, c.width, c.height)
                        for c in self.cells.values()
                    }
                    add_boundaries(run / "devices.gds", tmp, boxes)
                    tmp.replace(run / "devices.gds")
            except (OSError, GdsLibError) as exc:
                raise LibraryBuildError(f"cannot write devices.gds: {exc}") from exc
        prob = problem or self.problem(constraints)
        (run / "netlist.sp").write_text(netlist)
        (run / "netlist_lvs.sp").write_text(netlist_lvs)
        (run / "problem.json").write_text(
            json.dumps(
                {
                    "problem": prob.model_dump(mode="json"),
                    "library": {"gds": "devices.gds", "dbu_per_um": self.dbu_per_um},
                    "cell": self.cell,
                    "netlist": "netlist.sp",
                    "ports": self.ports,
                    **(extra_problem or {}),
                },
                indent=1,
            )
        )
        lib = self.library()
        if labelled:
            try:
                labels = self.label_cells(prob)
                add_labels(run / "devices.gds", run / "devices_pins.gds", labels)
                lib.pin_gds = "devices_pins.gds"
                # the per-cell files carry the pin labels too (they are what a viewer or a
                # KLayout run on one cell opens); devices.gds stays the unlabelled drawing
                for f in gds_files or []:
                    mine = {n: labels[n] for n in cell_names(f) if n in labels}
                    if mine:
                        tmp = f.with_suffix(".labelled.gds")
                        add_labels(f, tmp, mine)
                        tmp.replace(f)
            except (OSError, GdsLibError) as exc:
                msgs.append(f"no labelled device GDS (pin labels): {exc}")
        lib.save(run)
        return lib, msgs
