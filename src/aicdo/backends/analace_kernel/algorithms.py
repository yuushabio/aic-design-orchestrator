"""The worker's placers and routers (the `engines` op) as backend-neutral `AlgorithmInfo`.

``engines`` answers ``{engines: [{name, kind, description, headless, options, constraints}]}``;
``options`` and ``constraints`` are lists of ``{key, label, kind, default, help, choices, ...}``.
Options travel as ``placer.<key>`` / ``router.<key>`` request options (``x-prefixed``, like the
editor backend); the constraint fields as ``placer.constraints.<key>`` /
``router.constraints.<key>``. Types and choices are checked here for a clear error; ranges are
left to AICL (the ``minimum`` / ``maximum`` the engines report are generic bounds, not limits).
"""

from __future__ import annotations

import json
from typing import Any

from aicdo.backends.aicl import algorithms as editor_algos
from aicdo.backends.base import AlgorithmInfo

DEFAULT_ALGORITHM = editor_algos.DEFAULT_ALGORITHM
CONSTRAINTS_PREFIX = "constraints."
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


class AlgorithmOptionError(ValueError):
    """An algorithm option AICL would refuse."""


def _field_property(opt: dict[str, Any]) -> dict[str, Any]:
    """A JSON Schema property for one option / constraint field (ranges dropped, see above)."""
    clean = {k: v for k, v in opt.items() if k not in ("min", "max", "minimum", "maximum")}
    return editor_algos.option_property(clean)


def _describe(engine: dict[str, Any], skipped: int) -> str:
    text = str(engine.get("description") or "")
    if skipped:
        text += (
            f" ({skipped} list-entry or nested per-name constraint field(s) of the worker "
            "are not offered here.)"
        )
    return text.strip()


def _title(segment: str) -> str:
    words = segment.replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def constraint_property(c: dict[str, Any]) -> dict[str, Any] | None:
    """The form property of one constraint field, or None for a field the form cannot express.

    The worker names constraint fields by a dotted path into its constraints tree; ``*`` stands for
    any net or sub-cell (``nets.*.top_wire.width``). Marked ``x-kind: constraint`` (the web form
    keeps these apart from the options). A path with one ``*`` is per name: ``x-per`` is the
    collection (``nets``) and ``x-field`` the path below the name, so the form shows one table
    row per net. Other paths are grouped by the worker's section, else by their first segment.
    A path with a list entry (``relays[]``) or two ``*`` cannot be set from a flat form: None.
    """
    key = str(c["key"])
    if "[]" in key or key.count("*") > 1:
        return None
    prop = _field_property(c)
    prop["x-kind"] = "constraint"
    if "*" in key:
        head, _, rest = key.partition(".*")
        prop["x-per"] = head
        prop["x-field"] = rest.lstrip(".") or "value"
        prop["x-group"] = f"Per {head.replace('_', ' ')}"
    else:
        section = prop.get("x-section")
        first = key.split(".")[0] if "." in key else ""
        prop["x-group"] = section or (_title(first) if first else "General")
    return prop


def match_key(key: str, props: dict[str, Any]) -> str | None:
    """The schema key a concrete constraint path (`nets.vout.top_wire.width`) is an instance of."""
    if key in props:
        return key
    parts = key.split(".")
    for pk in props:
        if not pk.startswith(CONSTRAINTS_PREFIX) or "*" not in pk:
            continue
        pparts = pk[len(CONSTRAINTS_PREFIX) :].split(".")
        want = (
            key[len(CONSTRAINTS_PREFIX) :].split(".")
            if key.startswith(CONSTRAINTS_PREFIX)
            else parts
        )
        if len(pparts) == len(want) and all(
            a == "*" or a == b for a, b in zip(pparts, want, strict=True)
        ):
            return pk
    return None


#: The worker publishes a router's constraint fields as paths into the constraints *model*
#: (`defaults.top_wire.min_width`, `nets.<net>.top_wire.layer`); the engine reads the dict
#: form, whose top-level keys are named otherwise (checked against the real worker: ``defaults`` /
#: ``nets`` are refused as "not ATLAS constraint fields"). A placer's paths are its dict's keys.
ROUTER_LEVEL_KEYS = {"defaults": "default_constraints", "nets": "terminal_constraints"}


def nest_constraints(flat: dict[str, Any], kind: str) -> dict[str, Any]:
    """Dotted constraint paths as the nested dict the worker's ``place`` / ``route`` take."""
    out: dict[str, Any] = {}
    for path, value in flat.items():
        node = out
        first, _, rest = path.partition(".")
        if kind == "router" and first in ROUTER_LEVEL_KEYS:
            path = ROUTER_LEVEL_KEYS[first] + ("." + rest if rest else "")
        *head, last = path.split(".")
        for seg in head:
            nxt = node.setdefault(seg, {})
            if not isinstance(nxt, dict):
                raise AlgorithmOptionError(f"constraint {path!r} clashes with another constraint")
            node = nxt
        node[last] = value
    return out


def algorithms_from_engines(engines: list[dict[str, Any]], kind: str) -> list[AlgorithmInfo]:
    """The engines of ``kind`` (placer | router); the ones not offered headless are unavailable."""
    out: list[AlgorithmInfo] = []
    for e in engines:
        if e.get("kind") != kind:
            continue
        props = {o["key"]: _field_property(o) for o in e.get("options", []) if o.get("key")}
        skipped = 0
        for c in e.get("constraints", []):
            if not c.get("key"):
                continue
            built = constraint_property(c)
            if built is None:
                skipped += 1
                continue
            props[CONSTRAINTS_PREFIX + c["key"]] = built
        editor_algos.mark_main(props, kind)
        name = str(e.get("name"))
        headless = bool(e.get("headless", True))
        out.append(
            AlgorithmInfo(
                name=name,
                label=name,
                description=_describe(e, skipped),
                options_schema={
                    "type": "object",
                    "properties": props,
                    "additionalProperties": False,
                    "x-prefixed": True,
                },
                default=name == DEFAULT_ALGORITHM.get(kind),
                available=headless,
                reason="" if headless else "not offered by the headless worker (interactive)",
            )
        )
    if out and not any(a.default and a.available for a in out):
        for a in out:
            a.default = False
        first = next((a for a in out if a.available), None)
        if first is not None:
            first.default = True
    return out


def _json_value(key: str, text: str) -> Any:
    """A free-form (``any`` / ``dict``) field typed as JSON; plain words stay text."""
    t = text.strip()
    if t[:1] in ("[", "{") or t in ("true", "false", "null") or _is_number(t):
        try:
            return json.loads(t)
        except ValueError:
            raise AlgorithmOptionError(f"option {key}: {text!r} is not valid JSON") from None
    return text


def _is_number(t: str) -> bool:
    try:
        float(t)
    except ValueError:
        return False
    return True


def _pairs(key: str, value: Any) -> list[list[str]]:
    """Pairs as the worker takes them: 2-element lists. Text ``a,b; c,d`` (or JSON) also works."""
    if isinstance(value, str):
        text = value.strip()
        if text[:1] == "[":
            value = _json_value(key, text)
        else:
            value = [[w for w in p.replace(",", " ").split()] for p in text.split(";") if p.strip()]
    if not isinstance(value, list | tuple):
        raise AlgorithmOptionError(f"option {key}: {value!r} is not a list of pairs")
    out: list[list[str]] = []
    for p in value:
        if not isinstance(p, list | tuple) or len(p) != 2:
            raise AlgorithmOptionError(f"option {key}: {p!r} is not a pair of two names")
        out.append([str(p[0]), str(p[1])])
    return out


def _coerce(key: str, value: Any, prop: dict[str, Any]) -> Any:
    typ = prop.get("type")
    allowed = prop.get("enum")
    if typ == "boolean":
        if isinstance(value, bool):
            return value
        low = str(value).strip().lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
        raise AlgorithmOptionError(f"option {key}: {value!r} is not a boolean")
    if typ in ("integer", "number"):
        if isinstance(value, bool):
            raise AlgorithmOptionError(f"option {key}: {value!r} is not a {typ}")
        try:
            return int(str(value)) if typ == "integer" else float(str(value))
        except ValueError:
            raise AlgorithmOptionError(f"option {key}: {value!r} is not a {typ}") from None
    if prop.get("x-aicl-kind") in ("any", "dict") and isinstance(value, str):
        return _json_value(key, value)
    if prop.get("x-aicl-kind") == "pairs":
        return _pairs(key, value)
    if typ == "array":
        if isinstance(value, str):
            return [s.strip() for s in value.split(",") if s.strip()]
        return [str(v) for v in value]
    if allowed:
        # on|off choices accept booleans; the worker takes the real value of the choice
        for a in allowed:
            if str(a).lower() == str(value).strip().lower():
                return a
        if isinstance(value, bool) and {"on", "off"} <= {str(a) for a in allowed}:
            return "on" if value else "off"
        raise AlgorithmOptionError(
            f"option {key}: {value!r} is not one of {', '.join(map(str, allowed))}"
        )
    return value if not isinstance(value, bool) else str(value).lower()


def split_options(options: dict[str, Any], kind: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(options, constraints)`` of the ``<kind>.<key>`` request options, prefixes removed."""
    own = editor_algos.split_options(options, kind)
    cons = {
        k[len(CONSTRAINTS_PREFIX) :]: v for k, v in own.items() if k.startswith(CONSTRAINTS_PREFIX)
    }
    plain = {k: v for k, v in own.items() if not k.startswith(CONSTRAINTS_PREFIX)}
    return plain, cons


def resolve(
    catalogue: list[AlgorithmInfo] | None,
    kind: str,
    name: str | None,
    options: dict[str, Any],
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """``(engine name, options, constraints)`` for the worker, checked against the catalogue.

    ``name`` may be short (``ATLAS`` for ``ATLAS_ROUTER``); none picks the default engine.
    Raises `AlgorithmOptionError` for an unknown or unavailable engine or option.
    """
    plain, cons = split_options(options, kind)
    if not catalogue:
        return name or DEFAULT_ALGORITHM[kind], plain, cons
    info = editor_algos.find(catalogue, name, kind)
    if info is None:
        known = ", ".join(a.name for a in catalogue)
        raise AlgorithmOptionError(f"unknown {kind} {name!r} (available: {known})")
    if not info.available:
        raise AlgorithmOptionError(f"{info.name} is not available: {info.reason}")
    props: dict[str, Any] = info.options_schema.get("properties", {})
    out: dict[str, Any] = {}
    out_cons: dict[str, Any] = {}
    for key, value in plain.items():
        if key not in props:
            known = ", ".join(sorted(k for k in props if not k.startswith(CONSTRAINTS_PREFIX)))
            raise AlgorithmOptionError(
                f"{info.name} has no option {key!r} (options: {known or 'none'})"
            )
        out[key] = _coerce(key, value, props[key])
    for key, value in cons.items():
        found = match_key(CONSTRAINTS_PREFIX + key, props)
        prop = props.get(found) if found else None
        if prop is None:
            known = ", ".join(
                sorted(
                    k[len(CONSTRAINTS_PREFIX) :] for k in props if k.startswith(CONSTRAINTS_PREFIX)
                )
            )
            raise AlgorithmOptionError(
                f"{info.name} has no constraint {key!r} (constraints: {known or 'none'})"
            )
        out_cons[key] = _coerce(key, value, prop)
    return info.name, out, out_cons
