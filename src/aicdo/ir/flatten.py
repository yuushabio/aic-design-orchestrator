"""Flatten a SPICE hierarchy to leaf devices (for flat LVS of a top that holds abstract cells)."""

from __future__ import annotations

import ast
import operator
import re
from collections.abc import Callable, Mapping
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
    """
    root = subs.get(top.lower())
    if root is None:
        raise FlattenError(f"subcircuit {top!r} not found")
    out = Netlist(name=root.name, ports=list(root.ports), params=dict(root.params))
    env = {k: eval_param(v, {}) for k, v in root.params.items()}
    _expand(subs, root, "", {p: p for p in root.ports}, out, (root.name.lower(),), env,
            keep, path_names)  # fmt: skip
    return out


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
            )
        else:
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
                    params={k: eval_param(v, env) for k, v in d.params.items()},
                )
            )
