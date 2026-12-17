"""Flatten a SPICE hierarchy to leaf devices (for flat LVS of a top that holds abstract cells)."""

from __future__ import annotations

import ast
import operator
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from aicdo.ir.netlist import Device, Netlist, ParamValue, parse_spice, parse_value


class FlattenError(ValueError):
    """The hierarchy cannot be flattened (unknown top, recursive subcircuits)."""


_TOKEN = re.compile(
    r"(?P<num>(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?(?:meg|[tgkmunpf])?[a-z]*)|(?P<id>[A-Za-z_]\w*)"
    r"|(?P<op>\*\*|[-+*/()])|(?P<sp>\s+)",
    re.I,
)
_BINOPS: dict[type, Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
}


def _ast_eval(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _ast_eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
        v = _ast_eval(node.operand)
        return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
        return float(_BINOPS[type(node.op)](_ast_eval(node.left), _ast_eval(node.right)))
    raise ValueError("unsupported expression")


def eval_param(value: ParamValue, env: Mapping[str, ParamValue]) -> ParamValue:
    """A parameter value with its expression (``'w*nf'``, ``{2*l}``) evaluated against ``env``.

    Numbers are returned as they are; an expression that cannot be evaluated (unknown name,
    functions, strings) comes back unchanged.
    """
    if not isinstance(value, str):
        return value
    text = value.strip()
    quoted = len(text) >= 2 and text[0] == text[-1] and text[0] in "'\""
    if quoted or (text.startswith("{") and text.endswith("}")):
        text = text[1:-1]
    low = {k.lower(): v for k, v in env.items()}
    parts: list[str] = []
    pos = 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if m is None:
            return value
        pos = m.end()
        if m.group("num"):
            num = parse_value(m.group("num"))
            if isinstance(num, str):
                return value
            parts.append(repr(num))
        elif m.group("id"):
            got = low.get(m.group("id").lower())
            if isinstance(got, str):
                got = eval_param(got, {})
            if not isinstance(got, float | int):
                return value
            parts.append(repr(float(got)))
        else:
            parts.append(m.group("op") or " ")
    try:
        return _ast_eval(ast.parse("".join(parts), mode="eval"))
    except (ValueError, SyntaxError, ZeroDivisionError, OverflowError):
        return value


def library(*texts: str) -> dict[str, Netlist]:
    """Every subcircuit of the given SPICE texts by lower-case name (later texts win)."""
    subs: dict[str, Netlist] = {}

    def add(nl: Netlist) -> None:
        for s in nl.subckts:
            if "PARAMS:" in s.ports:  # CDL: `.SUBCKT name a b PARAMS: k=v`
                s.ports = s.ports[: s.ports.index("PARAMS:")]
            subs[s.name.lower()] = s
            add(s)

    for t in texts:
        add(parse_spice(t))
    return subs


def top_subckt(text: str) -> str | None:
    """The subcircuit of ``text`` that no other subcircuit instantiates (the last one)."""
    nl = parse_spice(text)
    used = {d.model.lower() for s in nl.subckts for d in s.devices if d.model}
    tops = [s.name for s in nl.subckts if s.name.lower() not in used]
    return tops[-1] if tops else None


def flatten(
    subs: dict[str, Netlist],
    top: str,
    keep: frozenset[str] = frozenset(),
    path_names: bool = False,
) -> Netlist:
    """``top`` with every instantiated subcircuit expanded.

    Internal nets are named ``inst.net``; a device keeps its letter first (``M1`` in ``X1``
    becomes ``MX1.1``) so tools still read it as the same kind of card. With ``path_names`` a
    device is named by its path instead (``XM1`` in ``XN1`` becomes ``XN1.XM1``). Instances of
    the lower-case names in ``keep`` stay as leaves (abstract blocks, devices of the engine).

    The multiplier ``m`` on a call multiplies every device inside, through all nesting levels,
    into the leaf's ``m`` (a leaf with no multiplier in effect is left as it is). A block whose
    own lines use ``m`` in an expression (``m=m``, ``'2*m'``) applies its call's ``m`` itself, so
    that ``m`` is not multiplied in again. A multiplier that cannot be applied raises
    `FlattenError` naming the instance.
    """
    root = subs.get(top.lower())
    if root is None:
        raise FlattenError(f"subcircuit {top!r} not found")
    out = Netlist(name=root.name, ports=list(root.ports), params=dict(root.params))
    env = {k: eval_param(v, {}) for k, v in root.params.items()}
    _expand(subs, root, "", {p: p for p in root.ports}, out, (root.name.lower(),), env,
            keep, path_names)  # fmt: skip
    return out


def _key(params: Mapping[str, ParamValue], name: str) -> str | None:
    """The key of ``params`` that is ``name`` (parameter names are case-insensitive)."""
    return next((k for k in params if k.lower() == name), None)


def uses_m(d: Device) -> bool:
    """True when a parameter expression of the line mentions the name ``m`` (``m=m``, ``'2*m'``).

    Shared with the netlist standardizer (`ir.netlist_convert`): a block whose lines use ``m``
    applies its call's ``m`` itself; any other block is multiplied by it.
    """
    for v in d.params.values():
        if isinstance(v, str):
            for t in _TOKEN.finditer(v):
                if (t.group("id") or "").lower() == "m":
                    return True
    return False


def multiplier_value(v: object) -> int | None:
    """``v`` as a positive integer multiplier, or None when it is not one."""
    if isinstance(v, bool) or not isinstance(v, int | float) or v < 1 or abs(v - round(v)) > 1e-9:
        return None
    return round(v)


def _call_multiplier(d: Device, path: str, child: str, env: Mapping[str, ParamValue]) -> int:
    """The positive integer ``m`` written on the call ``d`` of ``child`` (1 when it has none)."""
    key = _key(d.params, "m")
    if key is None:
        return 1
    v = eval_param(d.params[key], env)
    mv = multiplier_value(v)
    if mv is None:
        raise FlattenError(
            f"{path}: multiplier {key}={d.params[key]!r} on the call of {child} is not a "
            "positive integer"
        )
    return mv


def _apply_multiplier(params: dict[str, ParamValue], path: str, mult: int) -> None:
    """``params`` with the leaf's own ``m`` (evaluated) times ``mult`` in the key it already has."""
    key = _key(params, "m")
    own = params[key] if key else 1
    if isinstance(own, bool) or not isinstance(own, int | float):
        raise FlattenError(
            f"{path}: cannot multiply its m={own!r} by {mult} (the multiplier of the "
            "enclosing call(s)): not a number after evaluation"
        )
    total = own * mult
    params[key or "m"] = round(total) if abs(total - round(total)) < 1e-9 else total


_GROUND = {"0", "gnd", "gnd!", "vss!", "vdd!"}


def _expand(
    subs: dict[str, Netlist],
    sub: Netlist,
    prefix: str,
    nets: dict[str, str],
    out: Netlist,
    stack: tuple[str, ...],
    env: Mapping[str, ParamValue],
    keep: frozenset[str] = frozenset(),
    path_names: bool = False,
    mult: int = 1,
) -> None:
    def net(n: str) -> str:
        if n in nets:
            return nets[n]
        if n.lower() in _GROUND:
            return n
        return f"{prefix}{n}"

    for d in sub.devices:
        if "/" in d.terminals:  # CDL: `Xname nodes / subckt`
            d = d.model_copy(update={"terminals": [t for t in d.terminals if t != "/"]})
        child = subs.get(d.model.lower()) if d.model and d.model.lower() not in keep else None
        if child is not None:
            if child.name.lower() in stack:
                raise FlattenError(f"recursive subcircuit {child.name!r}")
            if len(child.ports) != len(d.terminals):
                raise FlattenError(
                    f"{d.name}: {len(d.terminals)} nodes for {child.name} "
                    f"({len(child.ports)} ports)"
                )
            path = f"{prefix}{d.name}"
            cm = _call_multiplier(d, path, child.name, env)
            uses = [uses_m(c) for c in child.devices]
            if any(uses):
                if not all(uses) and cm > 1:
                    raise FlattenError(
                        f"{path}: m={cm} on the call of {child.name}, whose lines use m in "
                        "some devices and not in others: cannot tell what m multiplies"
                    )
                cmult = mult  # the block applies its call's m itself
            else:
                cmult = mult * cm
            mapped = {p: net(t) for p, t in zip(child.ports, d.terminals, strict=True)}
            cenv: dict[str, ParamValue] = {}
            for k, v in child.params.items():  # defaults may use the earlier ones
                cenv[k] = eval_param(v, {**env, **cenv})
            cenv.update({k: eval_param(v, env) for k, v in d.params.items()})
            _expand(
                subs,
                child,
                f"{prefix}{d.name}.",
                mapped,
                out,
                (*stack, child.name.lower()),
                cenv,
                keep,
                path_names,
                cmult,
            )
        else:
            params = {k: eval_param(v, env) for k, v in d.params.items()}
            if mult > 1:
                _apply_multiplier(params, f"{prefix}{d.name}", mult)
            out.devices.append(
                Device(
                    name=(
                        f"{prefix}{d.name}"
                        if path_names
                        else f"{d.name[0]}{prefix}{d.name[1:]}"
                        if prefix
                        else d.name
                    ),
                    model=d.model,
                    terminals=[net(t) for t in d.terminals],
                    params=params,
                )
            )


@dataclass(frozen=True)
class MultipliedCall:
    """A call of a block with an effective multiplier above 1."""

    path: str  #: instance path from the top (``X1``, ``XA.X2``)
    instance: str  #: the instance name on its own line
    block: str  #: the called block
    m: int  #: the multiplier written on this call (evaluated in its context)
    defined: bool  #: False when the netlist holds no definition of ``block`` (abstract block)
    forwarded: bool = False  #: the block declares ``m`` and hands it on bare (``m=m``) everywhere


def forwards_m(block: Netlist) -> bool:
    """True when ``block`` declares a parameter ``m`` and every line in it passes it on bare
    (``m=m``): the call's ``m`` reaches the devices through the block's own parameter."""
    if _key(block.params, "m") is None or not block.devices:
        return False
    for d in block.devices:
        key = _key(d.params, "m")
        v = d.params.get(key) if key else None
        if not (isinstance(v, str) and v.strip().lower() == "m"):
            return False
    return True


def multiplied_calls(
    subs: dict[str, Netlist],
    top: str,
    is_device: Callable[[str], bool] = lambda model: False,
) -> list[MultipliedCall]:
    """Every call reachable from ``top`` whose multiplier ``m`` (evaluated in its context, so
    ``m=m`` inside a block called with ``m=3`` counts as 3) is an integer above 1.

    A call of a block that ``subs`` defines is followed into the block. A call of a model
    ``subs`` does not define is a device (m on a device is its own multiplier: not reported) when
    ``is_device(model)`` says so, otherwise an abstract block: reported with ``defined=False``.
    A call of a block inside itself (a device named like its wrapper) is not followed.
    Raises `FlattenError` for an unknown ``top`` or an ``m`` on a call of a block that
    is not a positive integer (fractional ``m`` on a device is left alone).
    """
    root = subs.get(top.lower())
    if root is None:
        raise FlattenError(f"subcircuit {top!r} not found")
    found: list[MultipliedCall] = []
    env = {k: eval_param(v, {}) for k, v in root.params.items()}
    _walk_calls(subs, root, "", (root.name.lower(),), env, is_device, found)
    return found


def _walk_calls(
    subs: dict[str, Netlist],
    sub: Netlist,
    prefix: str,
    stack: tuple[str, ...],
    env: Mapping[str, ParamValue],
    is_device: Callable[[str], bool],
    found: list[MultipliedCall],
) -> None:
    for d in sub.devices:
        if not d.model:
            continue
        child = subs.get(d.model.lower())
        path = f"{prefix}{d.name}"
        if child is None:
            if d.kind != "X" or is_device(d.model):
                continue
            cm = _call_multiplier(d, path, d.model, env)
            if cm > 1:
                found.append(MultipliedCall(path, d.name, d.model, cm, False))
            continue
        if child.name.lower() in stack:
            continue  # a device named like its own wrapper (`.subckt cap_cmim` of a `cap_cmim`)
        cm = _call_multiplier(d, path, child.name, env)
        if cm > 1:
            found.append(MultipliedCall(path, d.name, child.name, cm, True, forwards_m(child)))
        cenv: dict[str, ParamValue] = {}
        for k, v in child.params.items():
            cenv[k] = eval_param(v, {**env, **cenv})
        cenv.update({k: eval_param(v, env) for k, v in d.params.items()})
        _walk_calls(subs, child, f"{path}.", (*stack, child.name.lower()), cenv, is_device, found)
