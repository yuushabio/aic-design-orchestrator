"""Form fields for the layout constraints a backend or plugin consumes.

A backend (or plugin) that reads a kind of `aicdo.ir.cellspec.Constraints` declares it in the
options schema of the action with `constraint_fields(...)`. Each field is an ordinary schema
property with two markers the generic form understands:

- `x-widget`: how the value is edited. `names` picks names of the netlist (`x-names`: `devices`
  or `nets`; a string is one name, an array several). `rows` is a list of records, one column
  per item property (a pair table, a group editor). `instance-path` (a column of `rows`) is a
  subcircuit instance path; the name pickers of that row then list the subcircuits' devices.
- `x-bind`: where the value lives when it is not a request option. `constraints.<kind>` is the
  design's shared constraint of that kind (`Design.constraints`), which `build_request` feeds to
  every backend. A field without `x-bind` is a plain option of the backend.

The widgets are generic: any option of any backend or plugin may use them (with or without
`x-bind`). A backend that does not declare a constraint kind never shows it; it still warns at
run time about constraints it gets and cannot honour.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from aicdo.ir.cellspec import PlacementStyle

#: Prefix of `x-bind` for the shared constraints of the design
BIND_PREFIX = "constraints."


def _name(source: str, title: str) -> dict[str, Any]:
    return {"type": "string", "title": title, "x-widget": "names", "x-names": source}


def _names(source: str, title: str, min_items: int = 1) -> dict[str, Any]:
    return {
        "type": "array",
        "items": {"type": "string"},
        "minItems": min_items,
        "title": title,
        "x-widget": "names",
        "x-names": source,
    }


def _rows(required: list[str], properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "array",
        "x-widget": "rows",
        "items": {"type": "object", "required": required, "properties": properties},
    }


_AXIS = {"type": "string", "enum": ["vertical", "horizontal"], "default": "vertical"}
_STYLE_TITLE = {
    PlacementStyle.NONE: "none: only kept together",
    PlacementStyle.LINEAR: "linear: side by side in one row",
    PlacementStyle.INTERDIGITATED: "interdigitated: fingers alternate (ABAB)",
    PlacementStyle.COMMON_CENTROID: "common centroid: one shared centre (ABBA)",
}


def _matching_groups(styles: Sequence[str], path: bool) -> dict[str, Any]:
    props: dict[str, Any] = {
        "name": {
            "type": "string",
            "title": "Name",
            "pattern": r"^[\w.\-\[\]]*$",
            "x-unique": True,
        },
        "style": {
            "type": "string",
            "title": "Composer",
            "enum": list(styles),
            "default": styles[0],
            "x-enum-titles": {s: _STYLE_TITLE.get(PlacementStyle(s), s) for s in styles},
        },
        "devices": {**_names("devices", "Devices", 2), "x-exclusive": True},
    }
    if path:
        props["path"] = {
            "type": "string",
            "title": "Instance path",
            "description": "Subcircuit instance path of the devices (x1/x2); empty: top level",
            "x-widget": "instance-path",
        }
    return {
        **_rows(["devices"], props),
        "title": "Device groups",
        "description": "Devices built together as one cell by a composer. A device is in one "
        "group only.",
    }


def _field(kind: str, styles: Sequence[str], path: bool) -> dict[str, Any]:
    if kind == "symmetry_pairs":
        return {
            **_rows(
                ["a", "b"],
                {
                    "a": _name("devices", "Device A"),
                    "b": _name("devices", "Device B"),
                    "axis": {**_AXIS, "title": "Axis"},
                },
            ),
            "title": "Symmetry pairs",
            "description": "Two devices placed mirrored about the symmetry axis.",
        }
    if kind == "self_symmetric":
        return {
            **_names("devices", "Self-symmetric devices", 0),
            "description": "Devices centred on the symmetry axis.",
        }
    if kind == "matching_groups":
        return _matching_groups(styles, path)
    if kind == "alignment":
        edges = ["bottom", "top", "left", "right", "center_x", "center_y"]
        return {
            **_rows(
                ["devices"],
                {
                    "devices": _names("devices", "Devices", 2),
                    "edge": {"type": "string", "title": "Edge", "enum": edges, "default": "bottom"},
                },
            ),
            "title": "Alignment",
            "description": "Devices whose edge (or centre line) shares one coordinate.",
        }
    if kind == "ordering":
        return {
            **_rows(
                ["devices"],
                {
                    "devices": _names("devices", "Devices", 2),
                    "direction": {
                        "type": "string",
                        "title": "Direction",
                        "enum": ["left_to_right", "bottom_to_top"],
                        "default": "left_to_right",
                    },
                },
            ),
            "title": "Ordering",
            "description": "Devices in sequence along an axis.",
        }
    if kind == "symmetric_nets":
        return {
            **_rows(
                ["net_a", "net_b"],
                {
                    "net_a": _name("nets", "Net A"),
                    "net_b": _name("nets", "Net B"),
                    "axis": {**_AXIS, "title": "Axis"},
                },
            ),
            "title": "Symmetric nets",
            "description": "Two nets routed as mirror images.",
        }
    if kind == "self_symmetric_nets":
        return {
            **_names("nets", "Self-symmetric nets", 0),
            "description": "Nets routed mirror-symmetrically about the symmetry axis itself.",
        }
    if kind == "net_constraints":
        return {
            **_rows(
                ["net"],
                {
                    "net": {**_name("nets", "Net"), "x-unique": True},
                    "width_um": {"type": "number", "title": "Width (um)", "exclusiveMinimum": 0},
                    "min_layer": {"type": "string", "title": "Lowest layer"},
                    "max_layer": {"type": "string", "title": "Highest layer"},
                },
            ),
            "title": "Net constraints",
            "description": "Wire width and routing layer range per net.",
        }
    raise ValueError(f"no form field for constraint kind {kind!r} (known: {', '.join(KINDS)})")


#: Constraint kinds that have a form field
KINDS = (
    "symmetry_pairs",
    "self_symmetric",
    "matching_groups",
    "alignment",
    "ordering",
    "symmetric_nets",
    "self_symmetric_nets",
    "net_constraints",
)


def constraint_fields(
    kinds: Iterable[str],
    *,
    styles: Sequence[PlacementStyle | str] | None = None,
    path: bool = False,
) -> dict[str, dict[str, Any]]:
    """Schema properties (keyed by kind) for the constraint `kinds` a backend consumes, bound
    to the design's shared constraints. `styles` are the composer styles the backend builds
    matching groups with (default: `none`, groups are only kept together); `path`: it takes
    the subcircuit instance path of a group. Merge the result into an options schema:
    `{"type": "object", "properties": {..., **constraint_fields(["symmetry_pairs"])}}`."""
    names = [PlacementStyle(s).value for s in (styles or [PlacementStyle.NONE])]
    out: dict[str, dict[str, Any]] = {}
    for kind in kinds:
        field = _field(kind, names, path)
        field["x-bind"] = BIND_PREFIX + kind
        field["x-advanced"] = False
        out[kind] = field
    return out


def with_constraints(
    schema: dict[str, Any],
    kinds: Iterable[str],
    *,
    styles: Sequence[PlacementStyle | str] | None = None,
    path: bool = False,
) -> dict[str, Any]:
    """A copy of the options `schema` with the constraint fields added (an option of the same
    name wins)."""
    fields = constraint_fields(kinds, styles=styles, path=path)
    props = {**fields, **(schema.get("properties") or {})}
    # options first, constraints after them
    ordered = {k: v for k, v in props.items() if k not in fields}
    ordered.update({k: props[k] for k in fields if k not in ordered})
    return {**schema, "type": schema.get("type", "object"), "properties": ordered}


def bound_kinds(schema: dict[str, Any] | None) -> list[str]:
    """The constraint kinds an options schema declares (its `x-bind: constraints.<kind>`)."""
    out: list[str] = []
    for prop in ((schema or {}).get("properties") or {}).values():
        bind = prop.get("x-bind") if isinstance(prop, dict) else None
        if isinstance(bind, str) and bind.startswith(BIND_PREFIX):
            out.append(bind[len(BIND_PREFIX) :])
    return out


def option_properties(schema: dict[str, Any] | None) -> dict[str, Any]:
    """The properties of an options schema that are request options (not bound elsewhere)."""
    return {
        k: p
        for k, p in ((schema or {}).get("properties") or {}).items()
        if not (isinstance(p, dict) and p.get("x-bind"))
    }
