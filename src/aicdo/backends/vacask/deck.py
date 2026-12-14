"""VACASK input for a `sim.run` request (pure functions, golden-testable).

The circuit is emitted from aicdo's netlist IR (`aicdo.ir.netlist`), not by a SPICE converter:
subcircuits (nested too), `X` instances of PDK devices, `R`/`C`/`L`/`E` elements, `V`/`I`
sources and `.param`. Everything else is rejected with the offending card and the reason; nothing
is dropped silently. Identifiers are lower-cased (SPICE is case-insensitive, VACASK is not), so
result names match what ngspice reports.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from aicdo.ir.netlist import (
    Netlist,
    ParamValue,
    _split_params,
    check_spice,
    parse_spice,
    parse_value,
)
from aicdo.ops.catalogue import (
    AcAnalysis,
    Analysis,
    DcAnalysis,
    SimElement,
    SimRequest,
    TranAnalysis,
)
from aicdo.sim.variants import check_variants, plan_variants

__all__ = [
    "AnalysisRun",
    "UnsupportedRequest",
    "VacaskDeck",
    "build_deck",
    "build_toml",
    "check_supported",
    "parse_save",
]


class UnsupportedRequest(ValueError):
    """The request (or netlist) uses something the VACASK backend does not translate."""


@dataclass(frozen=True)
class AnalysisRun:
    index: int
    kind: str  # op | dc | ac | tran
    name: str  # VACASK analysis name; its raw file is `<name>.raw`
    sweep: str | None = None  # name of the sweep vector (dc)
    x_label: str = ""  # label of the sweep axis in the dataset (ngspice conventions)
    variant: str = ""  # name of the `SimVariant` the run belongs to ("" for the base run)

    @property
    def raw(self) -> str:
        return f"{self.name}.raw"


@dataclass
class VacaskDeck:
    text: str
    runs: list[AnalysisRun]
    #: normalized vector names (`v(out)`, `i(vin)`) the request asked to save, per run index
    expected: dict[int, list[str]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- numbers and identifiers

_RESERVED = frozenset(
    {
        *("include", "section", "endsection", "load", "model", "global", "ground", "subckt"),
        *("ends", "parameters", "control", "endc", "analysis", "sweep", "embed", "save"),
    }
)
_BARE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")


def _ident(name: str, *, node: bool = False) -> str:
    """A VACASK identifier: lower-cased, single-quoted when it is not a plain identifier."""
    n = name.lower()
    if _BARE.match(n) and n not in _RESERVED:
        return n
    if node and n.isdigit():
        return n
    return "'" + n.replace("'", "''") + "'"


def _num(v: ParamValue | None) -> float | None:
    """The numeric value of a request/netlist number ('1k', 1e3), None for an expression."""
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, int | float):
        return float(v)
    p = parse_value(v)
    return p if isinstance(p, float) else None


def _fnum(x: float) -> str:
    s = format(float(x), ".15g")
    # VACASK reads a digits-only literal as a 32-bit integer: 1e12 would overflow ("out of
    # bounds"), so a whole number that large is written as a real
    return s + ".0" if abs(x) >= 2**31 and s.lstrip("-").isdigit() else s


# a SPICE number with a scale suffix inside an expression (`1u`, `10k`, `2meg`, `1.5pF`)
_SCALED = re.compile(
    r"(?<![\w.$])((?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?(?:meg|mil|[tgkmunpf])[a-z_]*)(?![\w$.(])"
)


def _val(v: ParamValue) -> str:
    """A number or expression as VACASK text. `{expr}` and `'expr'` lose their wrapper.

    SI suffixes are SPICE's (case-insensitive: `m` milli, `meg` mega, `g` giga, `1M` = 1e-3);
    VACASK's differ (`M` mega, `g` unknown), so every scaled number is written as a plain
    float."""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, int | float):
        return _fnum(v)
    s = v.strip()
    if (s.startswith("{") and s.endswith("}")) or (s.startswith("'") and s.endswith("'")):
        s = s[1:-1].strip()
    s = s.lower()

    def scaled(m: re.Match[str]) -> str:
        n = parse_value(m.group(1))
        return _fnum(n) if isinstance(n, float) else m.group(1)

    return _SCALED.sub(scaled, s)


# ---------------------------------------------------------------- the circuit


class _Models:
    """Built-in device modules the emitted circuit uses (loaded and declared once)."""

    _TABLE = {
        "v": ("aicdo_v", None, "vsource"),
        "i": ("aicdo_i", None, "isource"),
        "e": ("aicdo_e", None, "vcvs"),
        "r": ("aicdo_r", "resistor.osdi", "resistor"),
        "c": ("aicdo_c", "capacitor.osdi", "capacitor"),
        "l": ("aicdo_l", "inductor.osdi", "inductor"),
    }

    def __init__(self) -> None:
        self.used: list[str] = []

    def name(self, kind: str) -> str:
        if kind not in self.used:
            self.used.append(kind)
        return self._TABLE[kind][0]

    def lines(self) -> list[str]:
        out = [f'load "{self._TABLE[k][1]}"' for k in self.used if self._TABLE[k][1]]
        out += [f"model {self._TABLE[k][0]} {self._TABLE[k][2]}" for k in self.used]
        return out


def _card(line: str) -> tuple[list[str], dict[str, ParamValue]]:
    pos, params = _split_params(line.split())
    return pos, params


def _wave(text: str) -> tuple[str, list[str]]:
    """(function, arguments) of `pulse(...)`-style text; ValueError if it is not one."""
    m = re.fullmatch(r"\s*(\w+)\s*\((.*)\)\s*", text, re.S)
    if not m:
        raise UnsupportedRequest(f"waveform {text!r}: expected pulse(...), sin(...), pwl(...)")
    return m.group(1).lower(), [t for t in re.split(r"[\s,]+", m.group(2).strip()) if t]


@dataclass
class _Ctx:
    """Defaults a waveform needs from the transient analysis (SPICE: TSTEP, TSTOP)."""

    tstep: str | None = None


def _wave_params(text: str, ctx: _Ctx) -> tuple[str, float | None]:
    """VACASK source parameters for a SPICE waveform, and its value at t=0 (None: unknown)."""
    fn, a = _wave(text)
    n = len(a)
    if fn == "pulse":
        if n < 2 or n > 7:
            raise UnsupportedRequest(f"waveform {text!r}: pulse takes 2 to 7 arguments")
        tr = _num(a[3]) if n > 3 else None
        tf = _num(a[4]) if n > 4 else None
        dflt = ctx.tstep or "1e-09"
        # SPICE: a zero or missing rise/fall time means TSTEP; VACASK needs rise > 0 and reads
        # fall = 0 as "no fall"
        rise = dflt if (n < 4 or tr is not None and tr <= 0) else _val(a[3])
        fall = dflt if (n < 5 or tf is not None and tf <= 0) else _val(a[4])
        width = _val(a[5]) if n > 5 else "0"
        period = _val(a[6]) if n > 6 else "0"
        delay = _val(a[2]) if n > 2 else "0"
        return (
            f'type="pulse" val0={_val(a[0])} val1={_val(a[1])} delay={delay} rise={rise} '
            f"fall={fall} width={width} period={period}",
            _num(a[0]),
        )
    if fn == "sin":
        if n < 3 or n > 6:
            raise UnsupportedRequest(
                f"waveform {text!r}: sin takes offset, amplitude, frequency and up to 3 more"
            )
        extra = ""
        if n > 3:
            extra += f" delay={_val(a[3])}"
        if n > 4:
            extra += f" theta={_val(a[4])}"
        if n > 5:
            extra += f" tdphase={_val(a[5])}"
        return (
            f'type="sine" sinedc={_val(a[0])} ampl={_val(a[1])} freq={_val(a[2])}{extra}',
            _num(a[0]),
        )
    if fn == "pwl":
        if n < 4 or n % 2:
            raise UnsupportedRequest(f"waveform {text!r}: pwl takes time/value pairs (at least 2)")
        first = _num(a[1]) if _num(a[0]) == 0 else None
        return f'type="pwl" wave=[{", ".join(_val(x) for x in a)}]', first
    if fn == "exp":
        if n < 2 or n > 6:
            raise UnsupportedRequest(f"waveform {text!r}: exp takes 2 to 6 arguments")
        td1, tau1, td2, tau2 = (_num(a[k]) if n > k else None for k in (2, 3, 4, 5))
        if td1 is None or tau1 is None or td2 is None or tau2 is None:
            raise UnsupportedRequest(
                f"waveform {text!r}: give exp(v1 v2 td1 tau1 td2 tau2) with numeric times"
            )
        if td2 <= td1:
            raise UnsupportedRequest(f"waveform {text!r}: exp needs td2 > td1")
        return (
            f'type="exp" val0={_val(a[0])} val1={_val(a[1])} delay={_fnum(td1)} '
            f"td2={_fnum(td2 - td1)} tau1={_fnum(tau1)} tau2={_fnum(tau2)}",
            _num(a[0]),
        )
    raise UnsupportedRequest(
        f"waveform {text!r}: {fn}(...) is not supported (pulse, sin, pwl, exp)"
    )


def _source_line(
    inst: str,
    kind: str,
    node: str,
    ref: str,
    dc: ParamValue | None,
    ac: ParamValue | None,
    wave: str | None,
    models: _Models,
    ctx: _Ctx,
    warnings: list[str],
) -> str:
    params: list[str] = []
    if wave and wave.strip():
        wp, t0 = _wave_params(wave, ctx)
        params.append(wp)
        dcv = _num(dc)
        if dc is not None and (t0 is None or dcv is None or abs(dcv - t0) > 1e-12):
            warnings.append(
                f"source {inst}: dc={_val(dc)} is ignored with a waveform; VACASK takes the "
                "waveform value at t=0 for the operating point"
            )
    else:
        params.append(f"dc={_val(dc) if dc is not None else '0'}")
    if ac is not None:
        params.append(f"mag={_val(ac)}")
    return (
        f"{_ident(inst)} ({_ident(node, node=True)} {_ident(ref, node=True)}) "
        f"{models.name(kind)} {' '.join(params)}"
    )


def _source_from_card(line: str, models: _Models, ctx: _Ctx, warnings: list[str]) -> str:
    """A netlist `V`/`I` card: `Vname n+ n- [dc] value [ac mag] [pulse(...)]`."""
    head = line.split(None, 3)
    if len(head) < 3:
        raise UnsupportedRequest(f"{line!r}: a source needs two nodes")
    name, node, ref = head[0], head[1], head[2]
    rest = head[3] if len(head) > 3 else ""
    wave = None
    m = re.search(r"\b(pulse|sin|pwl|exp)\s*\([^)]*\)", rest, re.I)
    if m:
        wave = m.group(0)
        rest = rest[: m.start()] + rest[m.end() :]
    toks = rest.split()
    dc: ParamValue | None = None
    ac: ParamValue | None = None
    i = 0
    while i < len(toks):
        t = toks[i].lower()
        if t == "dc" and i + 1 < len(toks):
            dc, i = toks[i + 1], i + 2
        elif t == "ac" and i + 1 < len(toks):
            ac, i = toks[i + 1], i + 2
            if i < len(toks) and _num(toks[i]) is not None:
                raise UnsupportedRequest(f"{line!r}: an AC phase is not supported")
        elif _num(toks[i]) is not None and dc is None:
            dc, i = toks[i], i + 1
        else:
            raise UnsupportedRequest(f"{line!r}: cannot read {toks[i]!r} of the source card")
    return _source_line(name, name[0].lower(), node, ref, dc, ac, wave, models, ctx, warnings)


def _two_terminal(
    dev_name: str, kind: str, terms: list[str], value: ParamValue, models: _Models, par: str
) -> str:
    return (
        f"{_ident(dev_name)} ({' '.join(_ident(t, node=True) for t in terms)}) "
        f"{models.name(kind)} {par}={_val(value)}"
    )


def _emit_scope(
    nl: Netlist, models: _Models, ctx: _Ctx, warnings: list[str], depth: int
) -> list[str]:
    pad = "  " * depth
    out: list[str] = []
    for k, v in nl.params.items():
        out.append(f"{pad}parameters {_ident(k)}={_val(v)}")
    # devices and the cards the IR keeps verbatim, in source order is not needed: VACASK reads
    # instances in any order; `.param` keeps its own order
    for raw in nl.extra:
        line = raw.strip()
        low = line.lower()
        kind = low[:1]
        if low.startswith(".param"):
            pos, params = _card(line[len(".param") :])
            if pos or not params:
                raise UnsupportedRequest(f"{line!r}: expected `.param name=value ...`")
            out += [f"{pad}parameters {_ident(k)}={_val(v)}" for k, v in params.items()]
        elif low.startswith("."):
            word = low.split()[0]
            raise UnsupportedRequest(
                f"{line!r}: the directive {word} is not translated to VACASK "
                "(supported: .subckt/.ends, .param)"
            )
        elif kind in "vi":
            out.append(pad + _source_from_card(line, models, ctx, warnings))
        elif kind == "l":
            pos, params = _card(line)
            if len(pos) != 4 or params:
                raise UnsupportedRequest(f"{line!r}: expected `L<name> n1 n2 <value>`")
            out.append(pad + _two_terminal(pos[0], "l", pos[1:3], pos[3], models, "l"))
        elif kind == "e":
            pos, params = _card(line)
            if len(pos) != 6 or params:
                raise UnsupportedRequest(f"{line!r}: expected `E<name> n+ n- nc+ nc- <gain>`")
            terms = " ".join(_ident(t, node=True) for t in pos[1:5])
            out.append(f"{pad}{_ident(pos[0])} ({terms}) {models.name('e')} gain={_val(pos[5])}")
        else:
            letter = line[:1].upper()
            raise UnsupportedRequest(
                f"{line!r}: device letter {letter} is not translated to VACASK "
                "(supported: X subcircuit/PDK devices, R, C, L, E, V, I)"
            )
    for d in nl.devices:
        kind = d.kind
        if kind in "RC":
            if d.model:
                raise UnsupportedRequest(
                    f"{d.name}: {kind} card with model {d.model!r}; use an X instance of the "
                    "PDK's device subcircuit instead"
                )
            par = "r" if kind == "R" else "c"
            extra = sorted(set(d.params) - {"value", par})
            if extra:
                raise UnsupportedRequest(
                    f"{d.name}: parameter(s) {', '.join(extra)} of a {kind} card are not "
                    "translated to VACASK"
                )
            value = d.params.get("value", d.params.get(par))
            if value is None:
                raise UnsupportedRequest(f"{d.name}: {kind} card without a value")
            out.append(pad + _two_terminal(d.name, kind.lower(), d.terminals, value, models, par))
        elif kind == "X":
            if not d.model:
                raise UnsupportedRequest(f"{d.name}: X card without a subcircuit name")
            terms = " ".join(_ident(t, node=True) for t in d.terminals)
            ps = "".join(f" {_ident(k)}={_val(v)}" for k, v in d.params.items())
            out.append(f"{pad}{_ident(d.name)} ({terms}) {_ident(d.model)}{ps}")
        else:
            raise UnsupportedRequest(
                f"{d.name}: a {kind} card is not translated to VACASK; MOS transistors are X "
                "instances of the PDK's device subcircuits (e.g. sg13_lv_nmos)"
            )
    for sub in nl.subckts:
        out.append(
            f"{pad}subckt {_ident(sub.name)} ({' '.join(_ident(p, node=True) for p in sub.ports)})"
        )
        out += _emit_scope(sub, models, ctx, warnings, depth + 1)
        out.append(f"{pad}ends")
    return out


# ---------------------------------------------------------------- request checks


def check_supported(request: SimRequest) -> None:
    """Reject what this backend does not translate, with an explanation (never a silent drop).
    Measures are not translated: aicdo evaluates them from the results."""
    try:
        check_variants(request)
    except ValueError as exc:
        raise UnsupportedRequest(str(exc)) from None
    if request.control and request.control.strip():
        raise UnsupportedRequest(
            "the vacask backend does not accept raw `control` text (it is simulator-specific); "
            "express the request through analyses, sources, elements, variants, options and save"
        )
    if "rawfile" in request.options:
        raise UnsupportedRequest("option 'rawfile' is set by the backend (ASCII raw files)")


_SAVE = re.compile(r"^\s*([vi])\(\s*([^()\s,@\[\]]+)\s*\)\s*$", re.I)
_BARE_SAVE = re.compile(r"^[^()\s,@\[\]]+$")


def parse_save(entry: str) -> tuple[str, str]:
    """('v', 'out') for `out` and `v(out)`; ('i', 'vin') for `i(vin)`. Hierarchy separator `.`."""
    s = entry.strip()
    if _BARE_SAVE.match(s):
        return "v", s.lower()
    m = _SAVE.match(s)
    if not m:
        raise UnsupportedRequest(
            f"save entry {entry!r}: only node voltages `v(node)` and branch currents `i(source)` "
            "can be recorded by the vacask backend"
        )
    return m.group(1).lower(), m.group(2).lower()


def _save_target(name: str) -> str:
    """A (possibly hierarchical) name as a VACASK save argument."""
    parts = name.split(".")
    if len(parts) == 1:
        return _ident(name, node=True)
    return "'" + ":".join(parts).replace("'", "''") + "'"


# ---------------------------------------------------------------- analyses


def _range(a: DcAnalysis) -> str:
    start, stop, step = _num(a.start), _num(a.stop), _num(a.step)
    if start is None or stop is None or step is None:
        # expressions: let VACASK evaluate them
        return f"from={_val(a.start)} to={_val(a.stop)} step={_val(a.step)}"
    if step == 0 or (stop - start) * step < 0:
        raise UnsupportedRequest(
            f"dc sweep {_val(a.start)} to {_val(a.stop)} with step {_val(a.step)}: "
            "the step must move from start towards stop"
        )
    # SPICE includes the end point when the span is a whole number of steps; a stepped sweep in
    # floating point may lose it, so the point count is made explicit
    n = int((stop - start) / step + 1e-9)
    if n == 0:
        return f"values=[{_fnum(start)}]"
    return f'from={_fnum(start)} to={_fnum(start + n * step)} mode="lin" points={n}'


def _tran_steps(a: TranAnalysis) -> tuple[str, str]:
    """(initial step, max step). SPICE TSTEP is the output interval and, with TSTOP, bounds the
    internal step: max step = min(TSTEP, (TSTOP - TSTART) / 50), as ngspice does."""
    tstep, tstop, tstart = _num(a.tstep), _num(a.tstop), _num(a.tstart)
    if tstep is None or tstop is None or tstart is None:
        return _val(a.tstep), _val(a.tstep)
    maxstep = min(tstep, (tstop - tstart) / 50) if tstop > tstart else tstep
    return _fnum(maxstep), _fnum(maxstep)


def _analysis_lines(
    i: int,
    a: Analysis,
    kinds: dict[str, str],
    waves: set[str],
    variant: str = "",
) -> tuple[AnalysisRun, list[str]]:
    name = f"an{i}_{a.type}"
    if isinstance(a, DcAnalysis):
        src = a.source.lower()
        inst = f"{kinds[src]}{src}" if src in kinds else src
        if src in waves:
            raise UnsupportedRequest(
                f"dc sweep of source {a.source!r}: it has a waveform, and VACASK sweeps only the "
                "`dc` parameter of a source (the waveform would not change)"
            )
        sweep = "dcsweep"
        label = f"{'i' if kinds.get(src) == 'i' else 'v'}-sweep"
        lines = [
            f'sweep {sweep} instance="{inst}" parameter="dc" {_range(a)}',
            f"  analysis {name} op",
        ]
        return AnalysisRun(i, "dc", name, sweep, f"{label[0]}({label})", variant), lines
    if isinstance(a, AcAnalysis):
        pts = a.points
        if a.sweep == "lin":
            if pts < 1:
                raise UnsupportedRequest("ac sweep lin needs at least 1 point")
            spec = (
                f"values=[{_val(a.fstart)}]"
                if pts == 1
                else f'from={_val(a.fstart)} to={_val(a.fstop)} mode="lin" points={pts - 1}'
            )
        else:
            spec = f'from={_val(a.fstart)} to={_val(a.fstop)} mode="{a.sweep}" points={pts}'
        return AnalysisRun(i, "ac", name, None, "frequency", variant), [
            f"analysis {name} ac {spec}"
        ]
    if isinstance(a, TranAnalysis):
        step, maxstep = _tran_steps(a)
        parts = [f"stop={_val(a.tstop)}", f"step={step}", f"maxstep={maxstep}"]
        start = _num(a.tstart)
        if start is None or start != 0:
            parts.append(f"start={_val(a.tstart)}")
        if a.uic:
            parts.append('icmode="uic"')
        return AnalysisRun(i, "tran", name, None, "time", variant), [
            f"analysis {name} tran {' '.join(parts)}"
        ]
    return AnalysisRun(i, "op", name, None, "op", variant), [f"analysis {name} op"]


def _option_value(v: object) -> str:
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, list):
        return "[" + ", ".join(_option_value(x) for x in v) + "]"
    if isinstance(v, int | float):
        return _fnum(float(v)) if isinstance(v, float) else str(v)
    return '"' + str(v).replace('"', '\\"') + '"'


# ---------------------------------------------------------------- the deck


def _elements(elements: list[SimElement], models: _Models) -> list[str]:
    out: list[str] = []
    for e in elements:
        inst = f"{e.kind}{e.name}"
        if e.kind == "e":
            toks = str(e.value).split()
            if len(toks) != 3:
                raise UnsupportedRequest(
                    f"element {inst}: a VCVS value is 'ctrl+ ctrl- gain', got {e.value!r}"
                )
            terms = [e.node, e.ref, toks[0], toks[1]]
            out.append(
                f"{_ident(inst)} ({' '.join(_ident(t, node=True) for t in terms)}) "
                f"{models.name('e')} gain={_val(toks[2])}"
            )
        else:
            par = {"r": "r", "c": "c", "l": "l"}[e.kind]
            out.append(_two_terminal(inst, e.kind, [e.node, e.ref], e.value, models, par))
    return out


def _source_names(request: SimRequest) -> tuple[dict[str, str], set[str]]:
    kinds: dict[str, str] = {s.name.lower(): s.kind for s in request.sources}
    waves = {s.name.lower() for s in request.sources if s.wave and s.wave.strip()}
    return kinds, waves


def build_deck(
    request: SimRequest,
    netlist_text: str,
    *,
    libs: list[tuple[str, str | None]] | None = None,
    includes: list[str] | None = None,
    title: str = "aicdo sim.run",
) -> VacaskDeck:
    """Assemble the VACASK input. `libs` are (file, section) pairs and `includes` plain files
    of the PDK, already resolved to absolute paths."""
    check_supported(request)
    diags = [d for d in check_spice(netlist_text) if d.severity == "error"]
    if diags:
        raise UnsupportedRequest(
            "netlist has errors: " + "; ".join(f"line {d.line}: {d.message}" for d in diags[:5])
        )
    nl = parse_spice(netlist_text)
    models = _Models()
    warnings: list[str] = []
    tran = next((a for a in request.analyses if isinstance(a, TranAnalysis)), None)
    ctx = _Ctx(tstep=_val(tran.tstep) if tran else None)

    body = _emit_scope(nl, models, ctx, warnings, 0)
    top_ports = None
    if request.top:
        sub = nl.find_subckt(request.top)
        top_ports = sub.ports if sub else None
    if request.top and top_ports is not None:
        terms = " ".join(_ident(p, node=True) for p in top_ports)
        body.append(f"xdut ({terms}) {_ident(request.top)}")
    for s in request.sources:
        body.append(
            _source_line(
                f"{s.kind}{s.name}",
                s.kind,
                s.node,
                s.ref,
                s.dc,
                s.ac,
                s.wave,
                models,
                ctx,
                warnings,
            )
        )
    body += _elements(request.elements, models)

    kinds, waves = _source_names(request)
    runs: list[AnalysisRun] = []
    expected: dict[int, list[str]] = {}
    control: list[str] = ['options rawfile="ascii"']
    opts = [f"{_ident(k)}={_option_value(v)}" for k, v in request.options.items()]
    if request.temperature is not None:
        opts.append(f"temp={_fnum(request.temperature)}")
    if opts:
        control.append("options " + " ".join(opts))
    saves = [parse_save(s) for s in request.save]
    plans, _restore = plan_variants(request)  # overrides are relative to the base request
    # (variant, change list, analysis) in run order: the base analyses, then each variant
    steps: list[tuple[str, list[str], Analysis]] = [("", [], a) for a in request.analyses]
    names = {s.name.lower(): f"{s.kind}{s.name}".lower() for s in request.sources}
    for plan in plans:
        alters = [
            f'alter instance("{names[ch.source.lower()]}") '
            f"{'mag' if ch.field == 'ac' else 'dc'}={_val(ch.value)}"
            for ch in plan.changes
        ]
        for k, a in enumerate(plan.variant.analyses):
            steps.append((plan.variant.name, alters if k == 0 else [], a))
    for i, (variant, alters, a) in enumerate(steps):
        run, lines = _analysis_lines(i, a, kinds, waves, variant)
        runs.append(run)
        control += alters
        if saves:
            control.append("clear saves")
            small = run.kind == "ac"
            fn = {"v": "dv" if small else "v", "i": "di" if small else "i"}
            control.append("save " + " ".join(f"{fn[k]}({_save_target(n)})" for k, n in saves))
            expected[i] = [f"{k}({n})" for k, n in saves]
        control += lines

    head = [title.replace("\n", " ")]
    for path, section in libs or []:
        head.append(f'include "{path}"' + (f" section={section}" if section else ""))
    head += [f'include "{p}"' for p in includes or []]
    text = "\n".join(
        [*head, *models.lines(), *body, "control", *[f"  {c}" for c in control], "endc"]
    )
    return VacaskDeck(text=text + "\n", runs=runs, expected=expected, warnings=warnings)


def build_toml(include_dirs: list[str], module_dirs: list[str]) -> str | None:
    """Extra VACASK config (`--extra-tomlfile`): search paths of a PDK's converted models."""
    if not include_dirs and not module_dirs:
        return None

    def arr(items: list[str]) -> str:
        return "[" + ", ".join('"' + p.replace('"', '\\"') + '"' for p in items) + "]"

    lines = ["# generated by aicdo", "[Paths]"]
    if include_dirs:
        lines.append(f"include_path_prefix = {arr(include_dirs)}")
    if module_dirs:
        lines.append(f"module_path_prefix = {arr(module_dirs)}")
    return "\n".join(lines) + "\n"
