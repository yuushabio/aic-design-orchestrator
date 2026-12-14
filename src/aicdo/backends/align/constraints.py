"""Translate aicdo layout Constraints into ALIGN `<subckt>.const.json` constraint lists."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from aicdo.ir.cellspec import (
    Alignment,
    Boundary,
    Constraints,
    MatchingGroup,
    Ordering,
    PlacementStyle,
    SymmetricNets,
    SymmetryPair,
)
from aicdo.ir.netlist import Netlist

_POWER = re.compile(r"^(vdd|vcc|avdd|dvdd|vddh|vdda|vpwr|vpos)\w*$", re.I)
_GROUND = re.compile(r"^(0|gnd|vss|avss|dvss|vssa|agnd|dgnd|vneg|gnd!)\w*$", re.I)
_PATTERN = {PlacementStyle.COMMON_CENTROID: "cc", PlacementStyle.INTERDIGITATED: "id"}
# +-10 % window around the requested width/height ratio
_AR_TOLERANCE = 0.10


def infer_supply_ports(ports: list[str]) -> tuple[list[str], list[str]]:
    """Pick power and ground ports out of a subckt port list by name."""
    power = [p for p in ports if _POWER.match(p)]
    ground = [p for p in ports if _GROUND.match(p)]
    return power, ground


def _csv(value: Any) -> list[str]:
    if value is None or value is False:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    return [s.strip() for s in str(value).split(",") if s.strip()]


def translate(
    constraints: Constraints,
    netlist: Netlist | None = None,
    power_ports: Any = None,
    ground_ports: Any = None,
    aliases: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Build the ALIGN constraint list. `aliases` (upper-case netlist name -> upper-case name ALIGN
    got, `ihp.PassiveMap.aliases`) renames the devices of the constraints the same way the
    netlist's were.

    Mapping: power/ground ports -> PowerPorts/GroundPorts (explicit or inferred from the subckt
    ports); symmetry_pairs -> SymmetricBlocks (one per axis, a==b is self-symmetric);
    matching_groups -> GroupBlocks (+ Generator pattern cc/id for common-centroid/interdigitated)
    and SameTemplate; aspect_ratio -> AspectRatio.
    """
    out: list[dict[str, Any]] = []
    alias = aliases or {}

    def dev(name: str) -> str:
        return alias.get(name.upper(), name.upper())

    power = [p.upper() for p in _csv(power_ports)]
    ground = [p.upper() for p in _csv(ground_ports)]
    if netlist is not None and not (power and ground):
        p_inf, g_inf = infer_supply_ports(netlist.ports)
        power = power or [p.upper() for p in p_inf]
        ground = ground or [p.upper() for p in g_inf]
    if power:
        out.append({"constraint": "PowerPorts", "ports": power})
    if ground:
        out.append({"constraint": "GroundPorts", "ports": ground})

    by_dir: dict[str, list[list[str]]] = {}
    for pair in constraints.symmetry_pairs:
        # A "vertical" axis mirrors left/right -> ALIGN direction "V".
        direction = "H" if pair.axis.lower().startswith("h") else "V"
        a, b = dev(pair.a), dev(pair.b)
        by_dir.setdefault(direction, []).append([a] if a == b else [a, b])
    for direction in sorted(by_dir, reverse=True):
        out.append({"constraint": "SymmetricBlocks", "pairs": by_dir[direction],
                    "direction": direction})  # fmt: skip

    for i, grp in enumerate(constraints.matching_groups):
        devs = [dev(d) for d in grp.devices]
        pattern = _PATTERN.get(grp.style)
        if pattern or len(devs) > 1:
            name = (grp.name or f"MATCH{i}").upper().replace(" ", "_")
            block: dict[str, Any] = {
                "constraint": "GroupBlocks",
                "instance_name": f"X_{name}",
                "instances": devs,
            }
            if pattern:
                block["generator"] = {"name": "MOS", "parameters": {"pattern": pattern}}
            out.append(block)
        if len(devs) > 1:
            out.append({"constraint": "SameTemplate", "instances": devs})

    for sn in constraints.symmetric_nets:
        direction = "H" if sn.axis.lower().startswith("h") else "V"
        out.append({"constraint": "SymmetricNets", "net1": sn.net_a.upper(),
                    "net2": sn.net_b.upper(), "direction": direction})  # fmt: skip

    if constraints.aspect_ratio:
        r = constraints.aspect_ratio
        out.append({"constraint": "AspectRatio",
                    "ratio_low": round(r * (1 - _AR_TOLERANCE), 6),
                    "ratio_high": round(r * (1 + _AR_TOLERANCE), 6)})  # fmt: skip
    return out


# ---------------------------------------------------------------- ALIGN -> aicdo

_ALIGN_PATTERN = {"cc": PlacementStyle.COMMON_CENTROID, "id": PlacementStyle.INTERDIGITATED}
_ALIGN_EDGE = {
    "h_top": "top",
    "h_bottom": "bottom",
    "h_center": "center_y",
    "v_left": "left",
    "v_right": "right",
    "v_center": "center_x",
    "top": "top",
    "bottom": "bottom",
    "left": "left",
    "right": "right",
}


def _axis(direction: Any) -> str:
    return "horizontal" if str(direction).upper().startswith("H") else "vertical"


def _group_pairs(members: list[str]) -> list[tuple[str, str]]:
    """Pair up the devices of a self-symmetric group (a lone device mirrors itself)."""
    if len(members) == 1:
        return [(members[0], members[0])]
    pairs = [(members[i], members[i + 1]) for i in range(0, len(members) - 1, 2)]
    if len(members) % 2:
        pairs.append((members[-1], members[-1]))
    return pairs


def from_align(items: list[dict[str, Any]], netlist: Netlist | None = None) -> Constraints:
    """Translate an ALIGN ``<subckt>.const.json`` constraint list into aicdo ``Constraints``.

    ``GroupBlocks`` become matching groups (their ``generator.parameters.pattern`` gives the
    style); ``SymmetricBlocks`` become symmetry pairs, with groups expanded to their devices (a
    self-symmetric group of two devices is a pair; a lone device mirrors itself);
    ``SymmetricNets`` become symmetric net pairs; ``Order``/``AlignInOrder`` become orderings,
    ``Align``/``AlignInOrder`` alignments, ``AspectRatio`` and ``Boundary`` their counterparts.
    Constraints without an equivalent (power/ground ports, templates, ...) are skipped. Device
    names take the spelling of ``netlist`` where it has them (ALIGN upper-cases everything).
    """
    canon: dict[str, str] = {}
    if netlist is not None:
        canon = {d.name.upper(): d.name for d in netlist.devices}

    def dev(name: str) -> str:
        return canon.get(str(name).upper(), str(name))

    groups: dict[str, list[str]] = {}
    for c in items:
        if c.get("constraint") == "GroupBlocks" and c.get("instance_name"):
            groups[str(c["instance_name"]).upper()] = [dev(i) for i in c.get("instances", [])]

    def expand(name: str) -> list[str]:
        return groups.get(str(name).upper()) or [dev(name)]

    out = Constraints()
    for c in items:
        kind = c.get("constraint")
        if kind == "GroupBlocks":
            devs = [dev(i) for i in c.get("instances", [])]
            gen = c.get("generator") or {}
            pattern = ((gen.get("parameters") or {}) if isinstance(gen, dict) else {}).get(
                "pattern"
            )
            if len(devs) > 1:
                out.matching_groups.append(
                    MatchingGroup(
                        name=str(c.get("instance_name") or ""),
                        devices=devs,
                        style=_ALIGN_PATTERN.get(str(pattern), PlacementStyle.NONE),
                    )
                )
        elif kind == "SymmetricBlocks":
            axis = _axis(c.get("direction"))
            for pair in c.get("pairs", []):
                if len(pair) == 1:
                    out.symmetry_pairs += [
                        SymmetryPair(a=a, b=b, axis=axis) for a, b in _group_pairs(expand(pair[0]))
                    ]
                elif len(pair) == 2:
                    left, right = expand(pair[0]), expand(pair[1])
                    if len(left) == len(right):
                        out.symmetry_pairs += [
                            SymmetryPair(a=a, b=b, axis=axis)
                            for a, b in zip(left, right, strict=True)
                        ]
        elif kind == "SymmetricNets" and c.get("net1") and c.get("net2"):
            out.symmetric_nets.append(
                SymmetricNets(
                    net_a=str(c["net1"]), net_b=str(c["net2"]), axis=_axis(c.get("direction"))
                )
            )
        elif kind in ("Order", "AlignInOrder") and len(c.get("instances", [])) >= 2:
            devs = [dev(i) for i in c["instances"]]
            direction = str(c.get("direction") or "horizontal")
            vertical = direction in ("vertical", "bottom_to_top", "top_to_bottom")
            if direction in ("right_to_left", "top_to_bottom"):
                devs = devs[::-1]
            out.ordering.append(
                Ordering(devices=devs, direction="bottom_to_top" if vertical else "left_to_right")
            )
            if kind == "AlignInOrder":
                line = str(c.get("line") or "")
                edge = _ALIGN_EDGE.get(line) or (
                    ("center_x" if vertical else "center_y") if line == "center" else None
                )
                if edge:
                    out.alignment.append(Alignment(devices=devs, edge=edge))
        elif kind == "Align" and len(c.get("instances", [])) >= 2:
            edge = _ALIGN_EDGE.get(str(c.get("line") or ""))
            if edge:
                out.alignment.append(Alignment(devices=[dev(i) for i in c["instances"]], edge=edge))
        elif kind == "AspectRatio":
            low, high = float(c.get("ratio_low", 0.1)), float(c.get("ratio_high", 10))
            if (low, high) != (0.1, 10.0) and low > 0 and high > low:
                out.aspect_ratio = round((low + high) / 2, 6)
                out.aspect_tolerance = round((high - low) / (high + low), 6)
        elif kind == "Boundary":
            width, height = c.get("max_width"), c.get("max_height")
            if width and height and float(width) < 1e4 and float(height) < 1e4:
                out.boundary = Boundary(width_um=float(width), height_um=float(height))
    return out


def read_const_json(path: Path, netlist: Netlist | None = None) -> Constraints:
    """Parse an ALIGN ``*.const.json`` file."""
    data = json.loads(path.read_text())
    if not isinstance(data, list):
        raise ValueError(f"{path} is not an ALIGN constraint list")
    return from_align([c for c in data if isinstance(c, dict)], netlist)


def find_const_json(topology_dir: Path, top: str) -> Path | None:
    """The ``<top>.const.json`` of an ALIGN ``1_topology`` directory (case-insensitive)."""
    files = sorted(topology_dir.glob("*.const.json"))
    for f in files:
        if f.name[: -len(".const.json")].lower() == top.lower():
            return f
    return files[0] if len(files) == 1 else None
