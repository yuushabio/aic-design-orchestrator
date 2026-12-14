"""A small, safe evaluator for SPICE parameter expressions (no `eval`).

Handles numbers with SI suffixes (`130n`, `1.2meg`, `2.5u`, `1e-6`), parameter names, `+ - * / **`
(and `^`), unary signs, parentheses, `'...'` / `{...}` / `"..."` wrappers and a few functions
(`sqrt abs min max pow int floor ceil ln log exp`). Names are case-insensitive. Anything else
raises `ExprError`.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping

from aicdo.ir.netlist import ParamValue, parse_value


class ExprError(ValueError):
    """The expression cannot be evaluated (unknown name, bad syntax, division by zero...)."""


_TOKEN = re.compile(
    r"""\s*(?:
        (?P<num>(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?(?:meg|mil|[tgkmunpf])?[a-z]*)
      | (?P<name>[a-z_][a-z0-9_.$!<>\[\]]*)
      | (?P<op>\*\*|[-+*/^(),])
    )""",
    re.IGNORECASE | re.VERBOSE,
)
_SUFFIX = re.compile(r"^((?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)(meg|mil|[tgkmunpf])?[a-z]*$", re.I)
_SCALE = {
    "t": 1e12,
    "g": 1e9,
    "meg": 1e6,
    "k": 1e3,
    "m": 1e-3,
    "mil": 25.4e-6,
    "u": 1e-6,
    "n": 1e-9,
    "p": 1e-12,
    "f": 1e-15,
}
_FUNCS: dict[str, Callable[..., float]] = {
    "sqrt": math.sqrt,
    "abs": abs,
    "min": min,
    "max": max,
    "pow": math.pow,
    "int": lambda x: float(int(x)),
    "floor": math.floor,
    "ceil": math.ceil,
    "ln": math.log,
    "log": math.log10,
    "exp": math.exp,
}


def _number(text: str) -> float:
    m = _SUFFIX.match(text)
    if not m:
        raise ExprError(f"bad number {text!r}")
    value = float(m.group(1))
    suffix = (m.group(2) or "").lower()
    return value * _SCALE[suffix] if suffix else value


def _unwrap(text: str) -> str:
    s = text.strip()
    while len(s) >= 2 and (s[0], s[-1]) in {("'", "'"), ('"', '"'), ("{", "}")}:
        s = s[1:-1].strip()
    return s


class _Parser:
    def __init__(self, text: str, scope: Mapping[str, ParamValue], seen: tuple[str, ...]) -> None:
        self.text, self.scope, self.seen = text, scope, seen
        self.toks: list[tuple[str, str]] = []
        pos = 0
        while pos < len(text):
            if not text[pos:].strip():
                break
            m = _TOKEN.match(text, pos)
            if not m or m.end() == pos:
                raise ExprError(f"unexpected character {text[pos:].strip()[:1]!r} in {text!r}")
            kind = m.lastgroup or ""
            self.toks.append((kind, m.group(kind)))
            pos = m.end()
        self.i = 0

    def peek(self) -> tuple[str, str]:
        return self.toks[self.i] if self.i < len(self.toks) else ("end", "")

    def take(self) -> tuple[str, str]:
        tok = self.peek()
        self.i += 1
        return tok

    def parse(self) -> float:
        value = self.expr()
        if self.peek()[0] != "end":
            raise ExprError(f"unexpected {self.peek()[1]!r} in {self.text!r}")
        return value

    def expr(self) -> float:
        value = self.term()
        while self.peek() in (("op", "+"), ("op", "-")):
            op = self.take()[1]
            rhs = self.term()
            value = value + rhs if op == "+" else value - rhs
        return value

    def term(self) -> float:
        value = self.unary()
        while self.peek() in (("op", "*"), ("op", "/")):
            op = self.take()[1]
            rhs = self.unary()
            if op == "/" and rhs == 0:
                raise ExprError(f"division by zero in {self.text!r}")
            value = value * rhs if op == "*" else value / rhs
        return value

    def unary(self) -> float:
        if self.peek() in (("op", "-"), ("op", "+")):
            sign = self.take()[1]
            value = self.unary()
            return -value if sign == "-" else value
        return self.power()

    def power(self) -> float:
        base = self.atom()
        if self.peek() in (("op", "**"), ("op", "^")):
            self.take()
            exp = self.unary()
            try:
                return float(base**exp)
            except (OverflowError, ZeroDivisionError, ValueError) as exc:
                raise ExprError(f"bad power in {self.text!r}: {exc}") from None
        return base

    def atom(self) -> float:
        kind, text = self.take()
        if kind == "num":
            return _number(text)
        if kind == "op" and text == "(":
            value = self.expr()
            if self.take() != ("op", ")"):
                raise ExprError(f"missing ')' in {self.text!r}")
            return value
        if kind == "name":
            if self.peek() == ("op", "(") and text.lower() in _FUNCS:
                self.take()
                args: list[float] = []
                if self.peek() != ("op", ")"):
                    args.append(self.expr())
                    while self.peek() == ("op", ","):
                        self.take()
                        args.append(self.expr())
                if self.take() != ("op", ")"):
                    raise ExprError(f"missing ')' in {self.text!r}")
                try:
                    return float(_FUNCS[text.lower()](*args))
                except (ValueError, TypeError, OverflowError) as exc:
                    raise ExprError(f"{text}(...) failed in {self.text!r}: {exc}") from None
            return self.lookup(text)
        raise ExprError(f"unexpected {text or 'end'!r} in {self.text!r}")

    def lookup(self, name: str) -> float:
        key = name.lower()
        if key in self.seen:
            raise ExprError(f"parameter {name!r} refers to itself")
        if key not in self.scope:
            raise ExprError(f"unknown parameter {name!r}")
        return evaluate(self.scope[key], self.scope, (*self.seen, key))


def evaluate(
    value: ParamValue, scope: Mapping[str, ParamValue], seen: tuple[str, ...] = ()
) -> float:
    """The number `value` stands for: a float is returned as is, a string is evaluated with the
    names of `scope` (lower-case keys; their values may be expressions too). Raises `ExprError`."""
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, int | float):
        return float(value)
    text = _unwrap(value)
    if not text:
        raise ExprError("empty expression")
    plain = parse_value(text)
    if isinstance(plain, float):
        return plain
    return _Parser(text, scope, seen).parse()
