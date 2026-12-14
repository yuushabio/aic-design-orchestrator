"""Measurement evaluator: the `.meas` vocabulary aicdo's testbench classes generate, computed
from full-resolution `Dataset`s (simulator-neutral; backends opt in through the `measure_engine`
capability feature, see docs/architecture.md).

Supported measures (`SimMeasure.expr`, keywords case-insensitive; semantics follow the ngspice
`.meas` manual, checked against ngspice on the same data):

- `FIND <expr> AT=<x>`: linear interpolation at the sweep value `x` (inside the range)
- `FIND <expr> WHEN <expr>=<value> [RISE=n|FALL=n|CROSS=n|CROSS=LAST]`: the first expression at the
  n-th crossing; `WHEN <expr>=<value> ...` alone gives the sweep value of the crossing
- `TRIG <expr> VAL=<v> [RISE|FALL|CROSS=n] TARG <expr> VAL=<v> [RISE|FALL|CROSS=n]`
  (also `TRIG AT=<x>`): TARG minus TRIG, both crossings counted from the start of the run
- `MAX|MIN|PP <expr> [FROM=<x>] [TO=<x>]`: over the samples in the window (AVG, RMS and INTEG
  are not supported)
- `PARAM='<expression>'` over other measures (any variant), dependency ordered, with numbers
  (SPICE suffixes), `+ - * / ^ **`, parentheses, `pi`, and the functions below

Expressions over a dataset use `v(n)`, `i(src)`, `vdb vm vp vr vi idb im ip ir ii (n)` and
`v(a,b)` for a difference; `db()`, `ph()` (radians, like ngspice's `vp`; not unwrapped),
`mag()`, `abs()`, `real()`, `imag()`, `sqrt()`, `ln()`, `log10()`, `exp()`, `sin()`, `cos()`,
`tan()`. Crossing, extremum and interpolation measures need a real expression (use `vdb(x)`, not
`v(x)`, on AC data).

Anything outside this fails that one measure with a message (`MeasureError`); there is no silent
NaN or zero. Interpolation is linear in the sweep value, so uneven grids (adaptive transient
steps) are handled; a decreasing sweep (a downward DC sweep) works too.
"""

from __future__ import annotations

import cmath
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from aicdo.ops.catalogue import SimMeasure, SimRequest
from aicdo.sim.data import Dataset

__all__ = [
    "MeasureError",
    "MeasureOutcome",
    "depends_on_variants",
    "evaluate_for_backend",
    "evaluate_measures",
    "parse_measure",
]

Number = float | complex
Value = Number | list[Number]


class MeasureError(ValueError):
    """A measure outside the supported vocabulary, or one that cannot be computed (no crossing,
    sweep value outside the data, unknown vector...)."""


# ---------------------------------------------------------------- lexer

_TOKEN = re.compile(
    r"""\s*(?:
    (?P<num>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?(?P<suf>[A-Za-z]*))
  | (?P<id>[A-Za-z_][\w.$#:]*)
  | (?P<op>\*\*|[-+*/^])
  | (?P<lp>\()
  | (?P<rp>\))
  | (?P<eq>=)
  | (?P<comma>,)
  | (?P<str>'[^']*'|"[^"]*"|\{[^}]*\})
    )""",
    re.X,
)
_SUFFIX = {
    "t": 1e12, "g": 1e9, "meg": 1e6, "k": 1e3, "m": 1e-3, "mil": 25.4e-6,
    "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15,
}  # fmt: skip


@dataclass(frozen=True)
class _Tok:
    kind: str  # num id op lp rp eq comma str
    text: str
    value: float = 0.0


def _number(text: str) -> float:
    m = re.fullmatch(r"((?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)([A-Za-z]*)", text)
    assert m
    mant, suf = float(m.group(1)), m.group(2).lower()
    if not suf:
        return mant
    # SPICE: the scale factor is the leading letters (`1meg`, `1mil`, `10kHz`), the rest is a unit
    for key in ("meg", "mil"):
        if suf.startswith(key):
            return mant * _SUFFIX[key]
    if suf[0] in _SUFFIX:
        return mant * _SUFFIX[suf[0]]
    return mant  # a bare unit such as `V` or `s`


def _lex(text: str) -> list[_Tok]:
    out: list[_Tok] = []
    pos = 0
    text = text.rstrip()
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if m is None or m.end() == pos:
            raise MeasureError(f"cannot read {text[pos:].strip()[:20]!r} in {text!r}")
        pos = m.end()
        if m.group("num") is not None:
            out.append(_Tok("num", m.group("num"), _number(m.group("num"))))
        elif m.group("id") is not None:
            out.append(_Tok("id", m.group("id")))
        else:
            for k in ("op", "lp", "rp", "eq", "comma", "str"):
                if m.group(k) is not None:
                    out.append(_Tok(k, m.group(k)))
                    break
    return out


# ---------------------------------------------------------------- expression AST

# ('num', v) ('name', id) ('probe', fn, [nodes]) ('call', fn, [args]) ('bin', op, l, r) ('neg', a)
Node = tuple[Any, ...]

_PROBES = {"v", "i", "vdb", "vm", "vp", "vr", "vi", "idb", "im", "ip", "ir", "ii"}
_FUNCS = {
    "db", "ph", "mag", "abs", "real", "imag", "sqrt", "ln", "log10", "exp", "sin", "cos", "tan",
}  # fmt: skip
_CONST = {"pi": math.pi}
_KEYWORDS = {
    "find", "when", "at", "trig", "targ", "val", "rise", "fall", "cross", "last", "td", "from",
    "to", "max", "min", "avg", "pp", "rms", "integ", "param", "deriv",
}  # fmt: skip


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.toks = _lex(text)
        self.i = 0

    # -- token helpers
    def peek(self, k: int = 0) -> _Tok | None:
        return self.toks[self.i + k] if self.i + k < len(self.toks) else None

    def next(self) -> _Tok:
        t = self.peek()
        if t is None:
            raise MeasureError(f"unexpected end of {self.text!r}")
        self.i += 1
        return t

    def kw(self, *names: str) -> str | None:
        t = self.peek()
        if t is not None and t.kind == "id" and t.text.lower() in names:
            self.i += 1
            return t.text.lower()
        return None

    def expect_kw(self, name: str) -> None:
        if self.kw(name) is None:
            t = self.peek()
            raise MeasureError(
                f"expected {name.upper()} in {self.text!r}, found {t.text if t else 'the end'!r}"
            )

    def expect(self, kind: str) -> _Tok:
        t = self.next()
        if t.kind != kind:
            raise MeasureError(f"unexpected {t.text!r} in {self.text!r}")
        return t

    def end(self) -> None:
        t = self.peek()
        if t is not None:
            raise MeasureError(f"unsupported or misplaced {t.text!r} in {self.text!r}")

    # -- expressions
    def expr(self) -> Node:
        left = self.term()
        while (t := self.peek()) is not None and t.kind == "op" and t.text in "+-":
            self.i += 1
            left = ("bin", t.text, left, self.term())
        return left

    def term(self) -> Node:
        left = self.power()
        while (t := self.peek()) is not None and t.kind == "op" and t.text in "*/":
            self.i += 1
            left = ("bin", t.text, left, self.power())
        return left

    def power(self) -> Node:
        base = self.unary()
        t = self.peek()
        if t is not None and t.kind == "op" and t.text in ("^", "**"):
            self.i += 1
            return ("bin", "^", base, self.power())  # right associative
        return base

    def unary(self) -> Node:
        t = self.peek()
        if t is not None and t.kind == "op" and t.text in "+-":
            self.i += 1
            inner = self.unary()
            return ("neg", inner) if t.text == "-" else inner
        return self.primary()

    def primary(self) -> Node:
        t = self.next()
        if t.kind == "num":
            return ("num", t.value)
        if t.kind == "lp":
            e = self.expr()
            self.expect("rp")
            return e
        if t.kind == "str":
            raise MeasureError(f"unexpected quoted text {t.text} in {self.text!r}")
        if t.kind != "id":
            raise MeasureError(f"unexpected {t.text!r} in {self.text!r}")
        name = t.text.lower()
        nxt = self.peek()
        if nxt is not None and nxt.kind == "lp":
            self.i += 1
            if name in _PROBES:
                nodes = self.probe_args()
                if not 1 <= len(nodes) <= 2:
                    raise MeasureError(f"{t.text}(...) takes one node, or two for a difference")
                return ("probe", name, nodes)
            if name not in _FUNCS:
                raise MeasureError(
                    f"function {t.text!r} is not supported (supported: "
                    f"{', '.join(sorted(_FUNCS))}, and v i vdb vm vp vr vi idb im ip ir ii)"
                )
            args = [self.expr()]
            while self.peek() is not None and self.peek().kind == "comma":  # type: ignore[union-attr]
                self.i += 1
                args.append(self.expr())
            self.expect("rp")
            if len(args) != 1:
                raise MeasureError(f"{t.text}() takes one argument")
            return ("call", name, args)
        if name in _KEYWORDS:
            raise MeasureError(f"unexpected keyword {t.text.upper()} in {self.text!r}")
        return ("name", name)

    def probe_args(self) -> list[str]:
        nodes: list[str] = []
        cur: list[str] = []
        while True:
            t = self.next()
            if t.kind == "rp":
                break
            if t.kind == "comma":
                nodes.append("".join(cur))
                cur = []
            elif t.kind in ("id", "num", "op"):
                cur.append(t.text)
            else:
                raise MeasureError(f"cannot read the node name in {self.text!r}")
        nodes.append("".join(cur))
        if any(not n for n in nodes):
            raise MeasureError(f"empty node name in {self.text!r}")
        return [n.lower() for n in nodes]


# ---------------------------------------------------------------- parsed measures


@dataclass
class _Crossing:
    expr: Node
    value: Node
    mode: str = "cross"  # rise | fall | cross
    count: int | str = 1  # n, or "last"


@dataclass
class _Parsed:
    kind: str  # find_at find_when when trig stat param
    names: set[str] = field(default_factory=set)  # PARAM: measure names it reads
    expr: Node | None = None  # FIND / stat / PARAM expression
    at: Node | None = None
    cross: _Crossing | None = None
    trig: _Crossing | float | Node | None = None  # TRIG: crossing or AT=<node>
    targ: _Crossing | None = None
    stat: str = ""
    frm: Node | None = None
    to: Node | None = None


def _names(node: Node) -> set[str]:
    if node[0] == "name":
        return {node[1]}
    if node[0] in ("bin",):
        return _names(node[2]) | _names(node[3])
    if node[0] == "neg":
        return _names(node[1])
    if node[0] == "call":
        return set().union(*(_names(a) for a in node[2]))
    return set()


def _crossing(p: _Parser, *, trig_style: bool) -> _Crossing | Node:
    """`<expr>=<value> [RISE|FALL|CROSS=n]` (WHEN) or `<expr> VAL=<value> ...` (TRIG/TARG);
    TRIG/TARG may be `AT=<x>` (returns the node)."""
    if trig_style and p.kw("at"):
        p.expect("eq")
        return p.expr()
    expr = p.expr()
    if trig_style:
        p.expect_kw("val")
    p.expect("eq")
    value = p.expr()
    c = _Crossing(expr, value)
    seen = False
    while (k := p.kw("rise", "fall", "cross")) is not None:
        if seen:
            raise MeasureError("give one of RISE, FALL and CROSS")
        seen = True
        p.expect("eq")
        c.mode = k
        if p.kw("last"):
            if k != "cross":
                raise MeasureError("LAST goes with CROSS only")
            c.count = "last"
        else:
            t = p.expect("num")
            if t.value != int(t.value) or t.value < 1:
                raise MeasureError(f"{k.upper()}= takes a count of 1 or more, got {t.text}")
            c.count = int(t.value)
    if p.peek() is not None and p.peek().kind == "id" and p.peek().text.lower() == "td":  # type: ignore[union-attr]
        raise MeasureError("TD (delay) is not supported")
    return c


def parse_measure(text: str) -> _Parsed:
    """Parse a measure expression (see the module doc); MeasureError when it is outside the
    supported vocabulary."""
    p = _Parser(text)
    head = p.next()
    if head.kind != "id":
        raise MeasureError(f"measure {text!r} must start with FIND, WHEN, TRIG, MAX, MIN, ...")
    word = head.text.lower()
    if word == "param":
        p.expect("eq")
        t = p.next()
        if t.kind == "str":
            inner = _Parser(t.text[1:-1])
            e = inner.expr()
            inner.end()
        else:  # PARAM=expr (no quotes)
            p.i -= 1
            e = p.expr()
        p.end()
        return _Parsed("param", names=_names(e), expr=e)
    if word == "find":
        expr = p.expr()
        if p.kw("at"):
            p.expect("eq")
            at = p.expr()
            p.end()
            return _Parsed("find_at", expr=expr, at=at)
        p.expect_kw("when")
        c = _crossing(p, trig_style=False)
        assert isinstance(c, _Crossing)
        p.end()
        return _Parsed("find_when", expr=expr, cross=c)
    if word == "when":
        c = _crossing(p, trig_style=False)
        assert isinstance(c, _Crossing)
        p.end()
        return _Parsed("when", cross=c)
    if word == "trig":
        trig = _crossing(p, trig_style=True)
        p.expect_kw("targ")
        targ = _crossing(p, trig_style=True)
        if not isinstance(targ, _Crossing):
            raise MeasureError("TARG AT=... is not supported")
        p.end()
        return _Parsed("trig", trig=trig, targ=targ)
    if word in ("avg", "rms", "integ"):
        raise MeasureError(
            f"measure {head.text.upper()} is not supported (no testbench class uses it, and "
            "its integration rule is not verified against ngspice); use MAX, MIN or PP"
        )
    if word in ("max", "min", "pp"):
        expr = p.expr()
        frm = to = None
        while (k := p.kw("from", "to")) is not None:
            p.expect("eq")
            if k == "from":
                frm = p.expr()
            else:
                to = p.expr()
        p.end()
        return _Parsed("stat", stat=word, expr=expr, frm=frm, to=to)
    raise MeasureError(
        f"measure {head.text.upper()} is not supported (FIND AT/WHEN, WHEN, TRIG/TARG, "
        "MAX, MIN, PP, PARAM)"
    )


# ---------------------------------------------------------------- evaluation


def _norm(name: str) -> str:
    return name.lower().replace(" ", "")


class _Data:
    """One analysis' dataset with lazily derived vectors."""

    def __init__(self, ds: Dataset) -> None:
        self.ds = ds
        self.x = ds.x
        self.by_name = {_norm(k): v for k, v in ds.vectors.items()}

    def raw(self, kind: str, node: str) -> list[Number]:
        key = f"{kind}({node})"
        vec = self.by_name.get(key)
        if vec is None:
            have = sorted(self.ds.vectors)
            shown = ", ".join(have[:12]) + (", ..." if len(have) > 12 else "")
            raise MeasureError(
                f"vector {key} is not in the {self.ds.analysis} results (have: {shown})"
            )
        return vec

    def probe(self, fn: str, nodes: list[str]) -> list[Number]:
        base = "v" if fn[0] == "v" else "i"
        vec = list(self.raw(base, nodes[0]))
        if len(nodes) == 2:
            if base != "v":
                raise MeasureError(f"{fn}(a,b) needs voltages")
            other = self.raw("v", nodes[1])
            vec = [a - b for a, b in zip(vec, other, strict=True)]
        what = fn[1:]
        if what == "":
            return vec
        return [_derive(what, v) for v in vec]


def _derive(what: str, v: Number) -> Number:
    c = complex(v)
    if what == "db":
        if c == 0:
            raise MeasureError("db of a zero value")
        return 20 * math.log10(abs(c))
    if what == "m":
        return abs(c)
    if what == "p":
        return cmath.phase(c)
    if what == "r":
        return c.real
    return c.imag  # "i"


def _func(fn: str, v: Number) -> Number:
    try:
        if fn == "db":
            return _derive("db", v)
        if fn == "ph":
            return cmath.phase(complex(v))
        if fn in ("mag", "abs"):
            return abs(v)
        if fn == "real":
            return complex(v).real
        if fn == "imag":
            return complex(v).imag
        if isinstance(v, complex) and v.imag != 0:
            f = {
                "sqrt": cmath.sqrt, "ln": cmath.log, "log10": cmath.log10, "exp": cmath.exp,
                "sin": cmath.sin, "cos": cmath.cos, "tan": cmath.tan,
            }  # fmt: skip
            return f[fn](v)
        r = complex(v).real
        g = {
            "sqrt": math.sqrt, "ln": math.log, "log10": math.log10, "exp": math.exp,
            "sin": math.sin, "cos": math.cos, "tan": math.tan,
        }  # fmt: skip
        return g[fn](r)
    except (ValueError, OverflowError) as exc:
        raise MeasureError(f"{fn}({v}): {exc}") from None


def _op(op: str, a: Number, b: Number) -> Number:
    try:
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op == "/":
            return a / b
        return a**b
    except ZeroDivisionError:
        raise MeasureError("division by zero") from None
    except OverflowError:
        raise MeasureError("numeric overflow") from None


def _eval(node: Node, data: _Data | None, params: Mapping[str, float]) -> Value:
    kind = node[0]
    if kind == "num":
        return float(node[1])
    if kind == "name":
        name = node[1]
        if name in params:
            return params[name]
        if name in _CONST:
            return _CONST[name]
        if data is not None:
            raise MeasureError(
                f"unknown name {name!r}: vectors are written v(node), i(source), vdb(node), ..."
            )
        raise MeasureError(f"unknown name {name!r}: no measure of that name has a value")
    if kind == "probe":
        if data is None:
            raise MeasureError(f"{node[1]}({','.join(node[2])}) needs analysis data")
        return data.probe(node[1], node[2])
    if kind == "neg":
        v = _eval(node[1], data, params)
        return [-a for a in v] if isinstance(v, list) else -v
    if kind == "call":
        v = _eval(node[2][0], data, params)
        return [_func(node[1], a) for a in v] if isinstance(v, list) else _func(node[1], v)
    a = _eval(node[2], data, params)
    b = _eval(node[3], data, params)
    op = node[1]
    if isinstance(a, list):
        if isinstance(b, list):
            if len(a) != len(b):
                raise MeasureError("vectors of different length")
            return [_op(op, p, q) for p, q in zip(a, b, strict=True)]
        return [_op(op, p, b) for p in a]
    if isinstance(b, list):
        return [_op(op, a, q) for q in b]
    return _op(op, a, b)


def _scalar(v: Value, what: str) -> float:
    if isinstance(v, list):
        raise MeasureError(f"{what} must be a single number, not a vector")
    c = complex(v)
    if c.imag != 0:
        raise MeasureError(f"{what} is complex")
    return c.real


def _real_vec(v: Value, n: int, what: str) -> list[float]:
    if not isinstance(v, list):
        return [_scalar(v, what)] * n
    out: list[float] = []
    for a in v:
        c = complex(a)
        if c.imag != 0:
            raise MeasureError(
                f"{what} is complex: use vdb(), vm(), vp(), vr() or vi() (not v()) on AC data"
            )
        out.append(c.real)
    return out


def _interp_at(x: list[float], y: list[float], at: float) -> float:
    for i in range(1, len(x)):
        x0, x1 = x[i - 1], x[i]
        if (x0 - at) * (x1 - at) <= 0:
            if x0 == x1:
                return y[i]
            if at == x0:
                return y[i - 1]
            return y[i - 1] + (y[i] - y[i - 1]) * (at - x0) / (x1 - x0)
    if len(x) == 1 and x[0] == at:
        return y[0]
    raise MeasureError(f"AT={at:g} is outside the sweep range {x[0]:g} to {x[-1]:g}")


def _cross_points(
    x: list[float], y: list[float], level: float, mode: str
) -> list[tuple[float, int, float]]:
    """(sweep value, index of the segment's end point, fraction along it) of every crossing of
    `level` by the piecewise-linear signal, in order; `mode` keeps rising, falling or all.

    Samples are above, below or exactly on the level. Between a sample above and one below the
    crossing is interpolated. A run of samples on the level between two different sides is one
    crossing, at its first sample; one between the same side counts as a touch, a rise and a
    fall at the sample when the run is a single sample (ngspice's behaviour); a longer run (a
    plateau on the level) counts as a rise when reached from below and nothing when reached
    from above, where ngspice's own results agree (checked on its data); a signal that ends on
    the level crossed it at the first sample of the run (a plateau at the end from above: no
    crossing); a signal that starts on the level counts as above, and leaving it downwards is
    a fall at the last sample of the run."""
    out: list[tuple[float, int, float]] = []
    n = len(y)

    def at_sample(k: int) -> tuple[float, int, float]:
        return (x[k], k, 1.0) if k >= 1 else (x[0], 1, 0.0)

    def add(direction: str, point: tuple[float, int, float]) -> None:
        if mode in ("cross", direction):
            out.append(point)

    def side(v: float) -> int:
        return (v > level) - (v < level)

    prev = 0  # side of the last sample off the level (0: none yet)
    i = 0
    while i < n:
        s = side(y[i])
        if s != 0:
            if prev != 0 and s != prev:
                frac = (level - y[i - 1]) / (y[i] - y[i - 1])
                add("rise" if s > 0 else "fall", (x[i - 1] + frac * (x[i] - x[i - 1]), i, frac))
            prev = s
            i += 1
            continue
        j = i
        while j + 1 < n and side(y[j + 1]) == 0:
            j += 1
        nxt = side(y[j + 1]) if j + 1 < n else 0
        a = prev if prev != 0 else (1 if i == 0 else 0)
        if prev == 0:  # starts on the level: counts as above
            if nxt < 0:
                add("fall", at_sample(j))
        elif nxt == 0:  # ends on the level
            if a < 0 or j == i:
                add("rise" if a < 0 else "fall", at_sample(i))
        elif nxt != a:
            add("rise" if nxt > 0 else "fall", at_sample(i))
        elif j == i:  # touch
            add("rise" if a < 0 else "fall", at_sample(i))
            add("fall" if a < 0 else "rise", at_sample(i))
        elif a < 0:  # plateau reached from below and left below: a rise
            add("rise", at_sample(i))
        if nxt != 0:
            prev = nxt
        i = j + 1 if nxt == 0 else j + 1
    return out


def _pick(
    points: list[tuple[float, int, float]], c: _Crossing, what: str
) -> tuple[float, int, float]:
    if not points:
        raise MeasureError(f"{what}: the signal never crosses the level ({c.mode.upper()})")
    if c.count == "last":
        return points[-1]
    assert isinstance(c.count, int)
    if c.count > len(points):
        raise MeasureError(
            f"{what}: {c.mode.upper()}={c.count} asked for, but the signal crosses the level "
            f"{len(points)} time(s)"
        )
    return points[c.count - 1]


class _Evaluator:
    def __init__(self, data: _Data, params: Mapping[str, float]) -> None:
        self.data = data
        self.params = params

    def scalar(self, node: Node, what: str) -> float:
        return _scalar(_eval(node, self.data, self.params), what)

    def vec(self, node: Node, what: str) -> list[float]:
        return _real_vec(_eval(node, self.data, self.params), len(self.data.x), what)

    def crossing(self, c: _Crossing, what: str) -> tuple[float, int, float, list[float]]:
        y = self.vec(c.expr, "the WHEN/VAL expression")
        level = _eval(c.value, self.data, self.params)
        if isinstance(level, list):
            # signal against another signal: cross where the difference crosses zero
            other = _real_vec(level, len(y), "the compared expression")
            y = [a - b for a, b in zip(y, other, strict=True)]
            lv = 0.0
        else:
            lv = _scalar(level, "the crossing level")
        t, i, frac = _pick(_cross_points(self.data.x, y, lv, c.mode), c, what)
        return t, i, frac, y

    def run(self, m: _Parsed) -> float:
        x = self.data.x
        if m.kind == "find_at":
            assert m.expr is not None and m.at is not None
            return _interp_at(x, self.vec(m.expr, "the FIND expression"), self.scalar(m.at, "AT"))
        if m.kind == "find_when":
            assert m.expr is not None and m.cross is not None
            _t, i, frac, _y = self.crossing(m.cross, "WHEN")
            target = self.vec(m.expr, "the FIND expression")
            return target[i - 1] + frac * (target[i] - target[i - 1])
        if m.kind == "when":
            assert m.cross is not None
            return self.crossing(m.cross, "WHEN")[0]
        if m.kind == "trig":
            assert isinstance(m.targ, _Crossing)
            if isinstance(m.trig, _Crossing):
                t0 = self.crossing(m.trig, "TRIG")[0]
            else:
                t0 = self.scalar(m.trig, "TRIG AT")  # type: ignore[arg-type]
            return self.crossing(m.targ, "TARG")[0] - t0
        return self.stat(m)

    def stat(self, m: _Parsed) -> float:
        assert m.expr is not None
        x = self.data.x
        y = self.vec(m.expr, "the measured expression")
        lo = self.scalar(m.frm, "FROM") if m.frm is not None else min(x[0], x[-1])
        hi = self.scalar(m.to, "TO") if m.to is not None else max(x[0], x[-1])
        if lo > hi:
            raise MeasureError(f"FROM={lo:g} is after TO={hi:g}")
        idx = [i for i, xv in enumerate(x) if lo <= xv <= hi]
        if not idx:
            raise MeasureError(f"no data between FROM={lo:g} and TO={hi:g}")
        window = [y[i] for i in idx]
        if m.stat == "max":
            return max(window)
        if m.stat == "min":
            return min(window)
        if m.stat == "pp":
            return max(window) - min(window)
        raise MeasureError(f"{m.stat.upper()} is not supported")  # unreachable: parse rejects it


# ---------------------------------------------------------------- driver


@dataclass
class MeasureOutcome:
    """Values by measure name, and why each failed measure has none."""

    values: dict[str, float] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)


def _param_value(node: Node, params: Mapping[str, float]) -> float:
    return _scalar(_eval(node, None, params), "the PARAM expression")


def depends_on_variants(measures: Sequence[SimMeasure]) -> set[str]:
    """Names of the PARAM measures that read (directly or through other PARAMs) a measure that
    runs on a variant: a simulator's own `.meas` cannot see another run's result, so a backend
    with native measures computes just these with `evaluate_measures(..., only=...)` from the
    values of the others."""
    by = {m.name: m for m in measures}
    parsed: dict[str, _Parsed | None] = {}
    for m in measures:
        try:
            parsed[m.name] = parse_measure(m.expr)
        except MeasureError:
            parsed[m.name] = None

    def cross(name: str, seen: frozenset[str]) -> bool:
        m, p = by.get(name), parsed.get(name)
        if m is None or name in seen:
            return False
        if m.variant:
            return True
        return p is not None and p.kind == "param" and any(cross(d, seen | {name}) for d in p.names)

    return {
        m.name
        for m in measures
        if not m.variant
        and (p := parsed[m.name]) is not None
        and p.kind == "param"
        and any(cross(d, frozenset({m.name})) for d in p.names)
    }


def evaluate_measures(
    measures: Sequence[SimMeasure],
    datasets: Mapping[str | None, Sequence[Dataset]],
    *,
    known: Mapping[str, float] | None = None,
    external: set[str] | None = None,
    only: set[str] | None = None,
) -> MeasureOutcome:
    """Evaluate `measures` on full-resolution datasets.

    `datasets` maps a variant name (None: the base run) to that run's datasets. A measure reads
    the last dataset of its `analysis` (default: the first dc/ac/tran analysis of its run), like
    ngspice's `.meas` after the last run of that analysis. PARAM measures are evaluated in
    dependency order over all measure values. `known` seeds values computed elsewhere (a
    simulator's native `.meas`) and `external` names the measures that only come from there: one
    without a value counts as failed. With `only`, just those measures (and what they need) are
    computed. A measure that fails gets an entry in `errors`, and everything that depends on it
    fails with a message naming it."""
    out = MeasureOutcome()
    by = {m.name: m for m in measures}
    if len(by) != len(measures):
        raise MeasureError("two measures have the same name")
    parsed: dict[str, _Parsed] = {}
    for m in measures:
        try:
            parsed[m.name] = parse_measure(m.expr)
        except MeasureError as exc:
            out.errors[m.name] = str(exc)
    values: dict[str, float] = dict(known or {})
    ext = external or set()
    state: dict[str, str] = {}  # name -> "busy" | "done"

    def dataset(m: SimMeasure) -> Dataset:
        runs = datasets.get(m.variant)
        if runs is None:
            raise MeasureError(
                f"variant {m.variant!r} has no results" if m.variant else "no base results"
            )
        sweeps = [d for d in runs if d.analysis != "op"]
        if m.analysis is None:
            if not sweeps:
                raise MeasureError("needs a dc, ac or tran analysis")
            return sweeps[0]
        match = [d for d in runs if d.analysis == m.analysis]
        if not match:
            where = f" of variant {m.variant!r}" if m.variant else ""
            raise MeasureError(f"no {m.analysis} analysis{where} in the results")
        return match[-1]

    def compute(name: str) -> None:
        if name in values or name in out.errors or name in ext:
            return
        if state.get(name) == "busy":
            raise MeasureError(f"measure {name!r} depends on itself")
        m = by[name]
        p = parsed.get(name)
        if p is None:
            return
        state[name] = "busy"
        try:
            deps: dict[str, float] = {}
            names = (
                p.names
                if p.kind == "param"
                else set().union(*(_names(n) for n in (p.at, p.frm, p.to) if n is not None))
            )
            for d in sorted(names):
                if d in _CONST:
                    continue
                if d not in by:
                    raise MeasureError(f"unknown name {d!r}: no measure of that name")
                compute(d)
                if d in out.errors:
                    raise MeasureError(f"depends on measure {d!r}, which failed")
                if d not in values:
                    raise MeasureError(f"depends on measure {d!r}, which has no value")
                deps[d] = values[d]
            if p.kind == "param":
                assert p.expr is not None
                values[name] = _param_value(p.expr, deps)
            else:
                values[name] = _Evaluator(_Data(dataset(m)), deps).run(p)
        except MeasureError as exc:
            out.errors[name] = str(exc)
        finally:
            state[name] = "done"

    for m in measures:
        if only is None or m.name in only:
            compute(m.name)
    for k, v in values.items():
        if k in by and k not in out.errors and not math.isfinite(v):
            out.errors[k] = f"the result is not finite ({v})"
    out.values = {k: v for k, v in values.items() if k in by and k not in out.errors}
    return out


def evaluate_for_backend(
    request: SimRequest,
    datasets: Sequence[Dataset],
    features: Mapping[str, object],
    native: Mapping[str, float | str] | None = None,
) -> tuple[dict[str, float | str], list[str]]:
    """Measure values of a finished run and the messages for the ones that failed.

    A backend whose `sim.run` capability declares `measure_engine: "aicdo"` has no native
    measures: all of them are evaluated here. Otherwise `native` holds what the simulator's
    `.meas` printed, and only the PARAM measures that combine several runs (see
    `depends_on_variants`) are evaluated here, from those values. Failed measures stay in the
    result as the string `failed`."""
    by_variant: dict[str | None, list[Dataset]] = {}
    for ds in datasets:
        by_variant.setdefault(ds.variant or None, []).append(ds)
    all_names = {m.name for m in request.measures}
    values: dict[str, float | str] = dict(native or {})
    if features.get("measure_engine") == "aicdo":
        outcome = evaluate_measures(request.measures, by_variant)
        values = {}
    else:
        mine = depends_on_variants(request.measures)
        if not mine:
            return values, []
        seed = {k: v for k, v in values.items() if isinstance(v, float)}
        outcome = evaluate_measures(
            request.measures, by_variant, known=seed, external=all_names - mine, only=mine
        )
        for name in mine:
            values.pop(name, None)
    messages: list[str] = []
    values.update(outcome.values)
    for name, why in outcome.errors.items():
        values[name] = "failed"
        messages.append(f"measure {name} failed: {why}")
    return values, messages
