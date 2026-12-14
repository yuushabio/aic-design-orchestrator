"""The editor's placers and routers (``options schema``) as backend-neutral `AlgorithmInfo`.

``options schema`` answers one JSON document ``{placers, routers, cells, skipped}``; each placer
and router carries ``options`` ``[{key, label, kind, default, help, choices, min, max, section}]``.
Kinds: int, float, bool, choice, str, text, list, pairs, layers, vias. The values are passed to
``place`` / ``route`` as ``key=value`` words.

Form schema: list-like kinds (``list``, ``layers``) are string arrays, ``pairs`` is one string
(``a,b; c,d``), a choice of ``[true, false, "observe"]`` is the string enum ``on|off|observe``, a
choice of just ``[true, false]`` is a boolean. A request may give an array for a list-like option;
it is joined with commas.
"""

from __future__ import annotations

import json
import shlex
from typing import Any

from aicdo.backends.base import AlgorithmInfo

from .client import CommandReply

DEFAULT_ALGORITHM = {"placer": "RCA_PLACER", "router": "ATLAS_ROUTER"}
_KEYS = {"placer": "placers", "router": "routers"}
_STRINGISH = {"str", "text", "list", "pairs", "layers", "vias"}
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


class AlgorithmOptionError(ValueError):
    """An algorithm option the editor would refuse."""


def parse_schema(reply: CommandReply) -> dict[str, Any] | None:
    """The JSON document of ``options schema`` (None if the editor does not know the command)."""
    if not reply.ok:
        return None
    text = reply.text.strip()
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) and ("placers" in data or "routers" in data) else None


_LISTISH = {"list", "layers"}


def _onoff(value: Any) -> Any:
    """``True`` / ``False`` choices as the words the editor shows (``on`` / ``off``)."""
    if isinstance(value, bool):
        return "on" if value else "off"
    return value


def _pairs_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return "; ".join(
        ",".join(map(str, p)) if isinstance(p, list | tuple) else str(p) for p in value or []
    )


def _default(opt: dict[str, Any]) -> Any:
    d = opt.get("default")
    kind = opt.get("kind")
    if kind == "pairs":
        return _pairs_text(d) if d else None
    if kind in _LISTISH:
        return [str(x) for x in d] if isinstance(d, list) and d else None
    if kind == "choice":
        return _onoff(d)
    return d


def option_property(opt: dict[str, Any]) -> dict[str, Any]:
    kind = str(opt.get("kind") or "str")
    prop: dict[str, Any] = {"title": opt.get("label") or opt.get("key", "")}
    choices = list(opt.get("choices") or [])
    if kind == "int":
        prop["type"] = "integer"
    elif kind == "float":
        prop["type"] = "number"
    elif kind == "bool" or (choices and all(isinstance(c, bool) for c in choices)):
        prop["type"] = "boolean"
        choices = []
    elif kind in _LISTISH:
        prop["type"] = "array"
        prop["items"] = {"type": "string"}
    else:
        prop["type"] = "string"
    if choices:
        prop["enum"] = [_onoff(c) for c in choices]
    if kind in ("int", "float"):
        if opt.get("min") is not None:
            prop["minimum"] = opt["min"]
        if opt.get("max") is not None:
            prop["maximum"] = opt["max"]
    default = _default(opt)
    if default is not None and default != "" and default != []:
        prop["default"] = default
    help_ = str(opt.get("help") or "")
    if opt.get("section"):
        prop["x-section"] = opt["section"]
        prop["x-group"] = opt["section"]  # the web form collapses fields by group
    if help_:
        prop["description"] = help_
    prop["x-aicl-kind"] = kind
    if kind == "pairs":
        prop["x-placeholder"] = "a,b; c,d"  # the input hint of the generic form
    return prop


#: The settings the form opens on (`x-main`) for an engine with a long option list; the rest fold.
#: Keys, not engine names: the editor and the headless worker publish the same options.
MAIN_OPTIONS = {
    "placer": (
        "seed", "seeds", "candidates", "steps", "clearance", "legalize", "allow_rotation",
        "hpwl_weight", "area_weight", "ar_target", "flatten",
    ),
    "router": (
        "route_search", "min_metal", "max_metal", "power_mode", "rip_up", "rip_up_rounds",
        "symmetric_nets", "symmetric_cells", "symmetry_axis", "flatten",
    ),
}  # fmt: skip
#: An engine with no more options than this shows them all (nothing is marked main).
MAIN_MIN_OPTIONS = 12


def mark_main(props: dict[str, dict[str, Any]], kind: str) -> None:
    """Mark `x-main` on an engine with a long option list; a short one stays whole."""
    plain = [k for k, p in props.items() if p.get("x-kind") != "constraint"]
    if len(plain) <= MAIN_MIN_OPTIONS:
        return
    for k in MAIN_OPTIONS.get(kind, ()):
        if k in props:
            props[k]["x-main"] = True


def algorithms_from_schema(data: dict[str, Any], kind: str) -> list[AlgorithmInfo]:
    out: list[AlgorithmInfo] = []
    for entry in data.get(_KEYS.get(kind, ""), []) or []:
        props = {o["key"]: option_property(o) for o in entry.get("options", []) if o.get("key")}
        mark_main(props, kind)
        name = str(entry.get("name"))
        out.append(
            AlgorithmInfo(
                name=name,
                label=str(entry.get("label") or name),
                description=str(entry.get("description") or ""),
                options_schema={
                    "type": "object",
                    "properties": props,
                    "additionalProperties": False,
                    # the options travel as `<field>.<key>` request options (the web form reads it)
                    "x-prefixed": True,
                },
                default=name == DEFAULT_ALGORITHM.get(kind),
            )
        )
    if out and not any(a.default for a in out):
        out[0].default = True
    return out


def find(catalogue: list[AlgorithmInfo], name: str | None, kind: str) -> AlgorithmInfo | None:
    """The algorithm named `name` (``ATLAS`` is enough for ``ATLAS_ROUTER``), else the default."""
    if not name:
        return next((a for a in catalogue if a.default), None)
    suffix = "_PLACER" if kind == "placer" else "_ROUTER"
    want = name.upper()
    for a in catalogue:
        if a.name.upper() in (want, want + suffix):
            return a
    return None


def _coerce(key: str, value: Any, prop: dict[str, Any]) -> str:
    typ = prop.get("type")
    kind = prop.get("x-aicl-kind")
    if typ == "array" or kind == "pairs":
        return _coerce_list(key, value, kind)
    text = str(value).strip() if not isinstance(value, bool) else ("true" if value else "false")
    allowed = prop.get("enum")
    if allowed and "on" in allowed and typ == "string":  # on|off|... choices accept booleans
        low = text.lower()
        text = "on" if low in _TRUE else "off" if low in _FALSE else text
    if typ == "boolean":
        low = text.lower()
        if low not in _TRUE | _FALSE:
            raise AlgorithmOptionError(f"option {key}: {value!r} is not a boolean (on|off)")
        return "true" if low in _TRUE else "false"
    if typ in ("integer", "number"):
        try:
            num = int(text) if typ == "integer" else float(text)
        except ValueError:
            raise AlgorithmOptionError(f"option {key}: {value!r} is not a {typ}") from None
        lo, hi = prop.get("minimum"), prop.get("maximum")
        if (lo is not None and num < lo) or (hi is not None and num > hi):
            raise AlgorithmOptionError(f"option {key}: {num} is outside {lo}..{hi}")
        return text
    if allowed and text not in [str(a) for a in allowed]:
        raise AlgorithmOptionError(
            f"option {key}: {value!r} is not one of {', '.join(map(str, allowed))}"
        )
    return text


def _coerce_list(key: str, value: Any, kind: Any) -> str:
    """A list-like option as the editor's text: ``a,b`` (list, layers) or ``a,b; c,d`` (pairs)."""
    if kind == "pairs":
        if isinstance(value, str):
            return value.strip()
        if not isinstance(value, list | tuple):
            raise AlgorithmOptionError(f"option {key}: {value!r} is not a list of pairs")
        return _pairs_text(value)
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list | tuple):
        if any(isinstance(x, list | tuple | dict) for x in value):
            raise AlgorithmOptionError(f"option {key}: {value!r} is not a flat list")
        return ",".join(str(x).strip() for x in value)
    raise AlgorithmOptionError(f"option {key}: {value!r} is not a list")


def validate_options(info: AlgorithmInfo, options: dict[str, Any]) -> dict[str, str]:
    """Check `options` against the algorithm's schema; returns the values as command words."""
    props: dict[str, Any] = info.options_schema.get("properties", {})
    out: dict[str, str] = {}
    for key, value in options.items():
        if key not in props:
            known = ", ".join(sorted(props)) or "none"
            raise AlgorithmOptionError(f"{info.name} has no option {key!r} (options: {known})")
        out[key] = _coerce(key, value, props[key])
    return out


def format_args(values: dict[str, Any]) -> str:
    """`` key=value`` words, values quoted for the command language (empty if none)."""
    return "".join(f" {k}={shlex.quote(str(v))}" for k, v in values.items())


def split_options(options: dict[str, Any], prefix: str) -> dict[str, Any]:
    """``placer.steps=3000`` style entries of a request's options, without the prefix."""
    p = prefix + "."
    return {k[len(p) :]: v for k, v in options.items() if k.startswith(p)}


def algorithm_args(
    catalogue: list[AlgorithmInfo] | None,
    kind: str,
    name: str | None,
    options: dict[str, Any],
) -> str:
    """The ``key=value`` words for the chosen algorithm, validated when a catalogue is known."""
    extra = split_options(options, kind)
    if not extra:
        return ""
    if not catalogue:
        return format_args(
            {
                k: (
                    _coerce_list(k, v, None)
                    if isinstance(v, list | tuple)
                    else str(v).lower()
                    if isinstance(v, bool)
                    else v
                )
                for k, v in extra.items()
            }
        )
    info = find(catalogue, name, kind)
    if info is None:
        known = ", ".join(a.name for a in catalogue)
        raise AlgorithmOptionError(f"unknown {kind} {name!r} (available: {known})")
    if not info.available:
        raise AlgorithmOptionError(f"{info.name} is not available: {info.reason}")
    return format_args(validate_options(info, extra))
