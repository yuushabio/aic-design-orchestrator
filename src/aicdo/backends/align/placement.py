"""ALIGN's placement (``__placer_dump__.json``) as the neutral `Placement` IR (placement handoff).

The dump holds, per placement variant, the placement verilog: one module whose ``instances`` are
ALIGN primitives with a ``transformation`` ``{oX, oY, sX, sY}`` (origin and mirror signs), and
``leaves`` with the primitives' ``bbox``. A primitive can hold several netlist devices (a
differential pair ``X_XM1_XM2``, a current mirror); its devices are interleaved inside the
primitive and ALIGN reports no per-device offsets, so such a group stays one entry, marked
unresolved.

Units are ALIGN's layout units: 1 nm divided by the PDK's ``ScaleFactor`` (``layers.json``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from aicdo.backends.align.postprocess import best_variant
from aicdo.ir.handoff import members_of
from aicdo.ir.physical import (
    PlacedInstance,
    Placement,
    PlacementGroup,
    PlacementSource,
)


class AlignPlacementError(ValueError):
    pass


def orient_of(sx: int, sy: int) -> str:
    """ALIGN mirror signs to an orientation name (MX flips y, MY flips x)."""
    return {(1, 1): "R0", (1, -1): "MX", (-1, 1): "MY", (-1, -1): "R180"}[
        (1 if sx >= 0 else -1, 1 if sy >= 0 else -1)
    ]


def device_names(instance: str, known: set[str]) -> list[str]:
    """Netlist devices behind an ALIGN instance name (``X_XM1_XM2`` -> XM1, XM2)."""
    for cand in (instance, instance.removeprefix("X_"), instance.removeprefix("x_")):
        found = members_of(cand, known) if known else None
        if found:
            return found
    return [instance.removeprefix("X_")]


def restore_names(placement: Placement, original: Callable[[str], str]) -> None:
    """Spell the device and instance names of `placement` as the netlist does: `original` maps
    an ALIGN name to the netlist's (resistors / capacitors ALIGN got under an ``R`` / ``C``
    prefixed name)."""
    for e in placement.placements:
        e.name = original(e.name)
    src = placement.source
    if src is None:
        return
    src.devices = {original(d): original(i) for d, i in src.devices.items()}
    src.sizes = {original(k): v for k, v in src.sizes.items()}
    src.cells = {original(k): v for k, v in src.cells.items()}
    for g in src.groups:
        g.name = original(g.name)
        g.devices = [original(d) for d in g.devices]
    src.notes = [original(n) for n in src.notes]


def from_dump(
    dump: Any, devices: list[str] | None = None, scale_factor: int = 1, pdk: str | None = None
) -> tuple[Placement, str]:
    """(`Placement`, variant name) of the lowest-cost placement in the dump.

    ``devices`` are the netlist's device names; they decide how an ALIGN instance name splits
    into devices. ``scale_factor`` is the PDK's ``ScaleFactor``.
    """
    picked = best_variant(dump)
    if picked is None:
        raise AlignPlacementError("no placement in __placer_dump__.json")
    variant, verilog = picked
    modules = verilog.get("modules") or []
    top = next((m for m in modules if m.get("concrete_name") == variant), None) or (
        modules[0] if modules else None
    )
    if top is None:
        raise AlignPlacementError(f"placement {variant} has no module")
    leaves = {
        str(leaf["concrete_name"]): leaf["bbox"]
        for leaf in verilog.get("leaves", [])
        if "concrete_name" in leaf and len(leaf.get("bbox", [])) == 4
    }
    known = set(devices or [])
    entries: list[PlacedInstance] = []
    sizes: dict[str, tuple[int, int]] = {}
    drawn: dict[str, str] = {}
    mapping: dict[str, str] = {}
    groups: list[PlacementGroup] = []
    notes: list[str] = []
    for inst in top.get("instances", []):
        name = str(inst["instance_name"])
        box = leaves.get(str(inst.get("concrete_template_name")))
        if box is None:
            notes.append(f"{name}: not a leaf primitive (hierarchy is not exported)")
            continue
        w, h = int(box[2] - box[0]), int(box[3] - box[1])
        tr = inst.get("transformation") or {}
        sx, sy = int(tr.get("sX", 1)), int(tr.get("sY", 1))
        ox, oy = int(tr.get("oX", 0)), int(tr.get("oY", 0))
        x = ox if sx >= 0 else ox - w
        y = oy if sy >= 0 else oy - h
        orient = orient_of(sx, sy)
        entries.append(PlacedInstance(name=name, x=x, y=y, orient=orient))
        sizes[name] = (w, h)
        drawn[name] = str(inst["concrete_template_name"])
        devs = device_names(name, known)
        for d in devs:
            mapping[d] = name
        if len(devs) > 1:
            groups.append(
                PlacementGroup(
                    name=name,
                    devices=devs,
                    x=x,
                    y=y,
                    w=w,
                    h=h,
                    orient=orient,
                    resolved=False,
                    method="unresolved",
                )  # fmt: skip
            )
            notes.append(
                f"primitive {name} = {'+'.join(devs)} ({inst.get('abstract_template_name')}): "
                "ALIGN gives no per-device offsets inside a primitive (unresolved)"
            )
    metrics: dict[str, float | int | str] = {}
    row = (dump[3] or {}).get(variant) if len(dump) > 3 and isinstance(dump[3], dict) else None
    if isinstance(row, dict):
        for k in ("cost", "hpwl", "area_norm", "hpwl_norm", "constraint_penalty"):
            if isinstance(row.get(k), int | float):
                metrics[k] = row[k]
    bb = top.get("bbox") or []
    if len(bb) == 4:
        metrics["bbox_w_um"] = round((bb[2] - bb[0]) / (1000 * scale_factor), 3)
        metrics["bbox_h_um"] = round((bb[3] - bb[1]) / (1000 * scale_factor), 3)
    return (
        Placement(
            placements=entries,
            metrics=metrics,
            source=PlacementSource(
                backend="align",
                pdk=pdk,
                cell=variant,
                dbu_per_um=1000 * scale_factor,
                devices=mapping,
                sizes=sizes,
                cells=drawn,
                groups=groups,
                notes=notes,
            ),
        ),
        variant,
    )
