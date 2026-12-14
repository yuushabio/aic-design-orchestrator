"""Build an op request from `-f file` and `-p key=value` using the request model's field types."""

from __future__ import annotations

import json
import types
from pathlib import Path
from typing import Any, Literal, Union, get_args, get_origin

import yaml
from pydantic import BaseModel

from aicdo.core.config import deep_merge


class ParamError(ValueError):
    pass


def _unwrap(ann: Any) -> Any:
    if get_origin(ann) in (Union, types.UnionType):
        args = [a for a in get_args(ann) if a is not type(None)]
        if len(args) == 1:
            return _unwrap(args[0])
    return ann


def _is_str(ann: Any) -> bool:
    ann = _unwrap(ann)
    if ann is str:
        return True
    if get_origin(ann) is Literal:
        return all(isinstance(a, str) for a in get_args(ann))
    if get_origin(ann) in (Union, types.UnionType):
        return all(_is_str(a) for a in get_args(ann) if a is not type(None))
    return False


def coerce_value(raw: str, ann: Any) -> Any:
    """String values stay strings; others are parsed as JSON, falling back to the raw text."""
    if _is_str(ann):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        if get_origin(_unwrap(ann)) is list:
            return [s.strip() for s in raw.split(",") if s.strip()]
        return raw


def set_param(model: Any, data: dict[str, Any], key: str, raw: str) -> None:
    parts = key.split(".")
    container: Any = model
    cur = data
    for i, part in enumerate(parts):
        if isinstance(container, type) and issubclass(container, BaseModel):
            fields = container.model_fields
            if part not in fields:
                raise ParamError(
                    f"unknown field {part!r} in {key!r}; known: {', '.join(sorted(fields))}"
                )
            child: Any = fields[part].annotation
        elif get_origin(container) is dict and len(get_args(container)) == 2:
            child = get_args(container)[1]
        else:
            child = Any
        if i == len(parts) - 1:
            cur[part] = coerce_value(raw, child)
        else:
            nxt = cur.setdefault(part, {})
            if not isinstance(nxt, dict):
                raise ParamError(f"{'.'.join(parts[: i + 1])!r} is not an object")
            cur = nxt
            container = _unwrap(child)


def build_request(model: type[BaseModel], file: Path | None, params: list[str]) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if file is not None:
        loaded = yaml.safe_load(file.read_text())  # YAML is a superset of JSON
        if not isinstance(loaded, dict):
            raise ParamError(f"{file}: request must be a mapping")
        data = loaded
    over: dict[str, Any] = {}
    for p in params:
        key, sep, raw = p.partition("=")
        if not sep or not key:
            raise ParamError(f"bad parameter {p!r}; expected key=value")
        set_param(model, over, key.strip(), raw)
    return deep_merge(data, over)


def build_stage_params(model: type[BaseModel] | None, params: list[str]) -> dict[str, Any]:
    """`-p key=value` for `stage run`, nested like `aicdo run` (`options.key=1`).

    Fields of the action's request model are typed by it; other keys pass through untyped.
    """
    out: dict[str, Any] = {}
    for p in params:
        key, sep, raw = p.partition("=")
        if not sep or not key:
            raise ParamError(f"bad parameter {p!r}; expected key=value")
        key = key.strip()
        known = model is not None and key.split(".")[0] in model.model_fields
        set_param(model if known else dict[str, Any], out, key, raw)
    return out
