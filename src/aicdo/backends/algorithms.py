"""Helpers to build the backend-neutral algorithm catalogue (`Backend.algorithms`)."""

from __future__ import annotations

from typing import Any

from aicdo.backends.base import AlgorithmInfo

KINDS = ("placer", "router", "cell")


def flat_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """A pydantic JSON schema as a flat form schema: `T | None` becomes `T`, titles are dropped
    from the object, `$defs` stay out of the way (the form renders scalar properties)."""
    props: dict[str, Any] = {}
    for key, prop in (schema.get("properties") or {}).items():
        p = dict(prop)
        if "anyOf" in p:
            non_null = [a for a in p.pop("anyOf") if a.get("type") != "null"]
            if len(non_null) == 1:
                p = {**non_null[0], **p}
        if p.get("default") is None:
            p.pop("default", None)
        props[key] = p
    out: dict[str, Any] = {"type": "object", "properties": props}
    if schema.get("required"):
        out["required"] = list(schema["required"])
    return out


def prop(
    type_: str,
    description: str = "",
    default: Any = None,
    **extra: Any,
) -> dict[str, Any]:
    """One form property (`minimum`, `maximum`, `enum` ... go in `extra`)."""
    p: dict[str, Any] = {"type": type_, **extra}
    if description:
        p["description"] = description
    if default is not None:
        p["default"] = default
    return p


def algorithm(
    name: str,
    description: str,
    properties: dict[str, dict[str, Any]],
    *,
    label: str = "",
    default: bool = False,
) -> AlgorithmInfo:
    return AlgorithmInfo(
        name=name,
        label=label or name,
        description=description,
        options_schema={"type": "object", "properties": properties},
        default=default,
    )
