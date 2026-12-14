"""Testbench generation: a kind, port roles and parameters become the pieces of a `sim.run` request.

A *kind* (op, ac, amp_open, inv_vtc, ...) declares the port roles it needs and its parameters with
defaults. `generate` turns kind + roles + parameters into sources, elements, analyses, measures and
the signals to save, independent of the simulator. The web UI, the REST API (`POST
/api/v1/sim/testbench`) and the CLI (`aicdo sim`) all call it, so the generated request is the same
everywhere and stays editable afterwards.

Roles: `supply`, `ground`, `input` (single ended), `input+` / `input-` (differential), `output`,
`output-` (second leg of a differential output), `bias_v` (voltage bias, needs a value),
`bias_i` (current bias into the port, needs a value), `clock`, `enable` and `none` (left open).

Extra ports (`ExtraPort`) go beyond the roles: a voltage or current source, a resistor, a capacitor
or an inductor from any DUT port or internal net of the netlist to a reference node (ground by
default), e.g. a bias on a node that is not one of the class's roles, a second stimulus or an
extra load. They are added after the class's own bench; one that would fight a source of a role
(a source on a node a role already drives) is an error. Internal nets are exposed as ports of the
top subcircuit by the engine (`SimRequest.expose`).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field

from aicdo.sim.deck import fmt_num

ROLES = (
    "supply",
    "ground",
    "input",
    "input+",
    "input-",
    "output",
    "output-",
    "bias_v",
    "bias_i",
    "clock",
    "enable",
    "none",
)
_ROLE_ALIASES = {
    "vdd": "supply",
    "gnd": "ground",
    "vss": "ground",
    "in": "input",
    "inp": "input+",
    "inn": "input-",
    "in+": "input+",
    "in-": "input-",
    "input_p": "input+",
    "input_n": "input-",
    "output+": "output",
    "out": "output",
    "outn": "output-",
    "out-": "output-",
    "output_n": "output-",
    "bias": "bias_v",
    "vbias": "bias_v",
    "ibias": "bias_i",
    "clk": "clock",
    "en": "enable",
    "": "none",
}
#: roles that may be given to several ports
_MULTI = ("supply", "ground", "bias_v", "bias_i", "enable", "none")


class TestbenchError(ValueError):
    """The testbench cannot be generated (missing role, bad value); the message says what to fix."""

    __test__ = False  # not a pytest class


_WHEN = "Shown (and used) only while every parameter named here has one of the listed values"


class TbParam(BaseModel):
    name: str
    label: str
    default: str
    unit: str = ""
    help: str = ""
    choices: list[str] = Field(default_factory=list, description="Allowed values (empty: a number)")
    choice_labels: dict[str, str] = Field(
        default_factory=dict, description="Display text of a choice (default: the value)"
    )
    when: dict[str, list[str]] = Field(default_factory=dict, description=_WHEN)
    advanced: bool = Field(
        False, description="A solver or sweep detail (resolution, edge times): shown collapsed"
    )


class TbSlot(BaseModel):
    """A place of the testbench a port fills: any one of `roles`."""

    id: str
    label: str
    roles: list[str]
    required: bool = False
    help: str = ""
    when: dict[str, list[str]] = Field(default_factory=dict, description=_WHEN)


class TbMetric(BaseModel):
    name: str
    label: str
    unit: str = ""
    when: dict[str, list[str]] = Field(default_factory=dict, description=_WHEN)


class TestbenchKind(BaseModel):
    __test__ = False

    id: str
    label: str
    group: str
    summary: str
    slots: list[TbSlot]
    params: list[TbParam]
    metrics: list[TbMetric] = Field(default_factory=list)
    builder: str = Field("", description="Generator the class uses (default: its id)")
    preset: dict[str, str] = Field(
        default_factory=dict,
        description="Parameters the class fixes (a closed-loop amplifier class fixes its "
        "feedback); they are not editable and count as set for every `when`",
    )


ExtraKind = Literal["v", "i", "r", "c", "l"]
_WAVE = re.compile(r"^(pulse|sin|pwl|exp|sffm)\s*\(.*\)$", re.IGNORECASE)
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


class ExtraPort(BaseModel):
    """A source or load the user adds on a node besides the class's roles.

    `v`: voltage source from `node` to `ref`; `i`: current source driving `dc` amps from `ref`
    into `node`; `r`, `c`, `l`: a resistor, capacitor or inductor of `value` between `node` and
    `ref`. A source takes a DC value, an AC magnitude and a transient waveform
    (`pulse(...)`, `sin(...)`, `pwl(...)`); at least one."""

    node: str = Field(description="A DUT port, or an internal net of the netlist")
    kind: ExtraKind
    ref: str = Field("0", description="Reference node (default ground)")
    name: str = Field("", description="Element name (default derived from node and kind)")
    dc: float | str | None = None
    ac: float | str | None = None
    wave: str | None = Field(None, description="Transient waveform: pulse(...), sin(...), pwl(...)")
    value: float | str | None = Field(None, description="R, C or L value")


class TbPart(BaseModel):
    """One element of the generated bench between two nodes (`a`, `b`: a port, `0` or an
    internal `tb_*` node)."""

    kind: str = Field(description="v, i (sources), c, r, l (passives) or e (VCVS probe)")
    name: str
    a: str
    b: str
    label: str
    note: str = ""


class TbPin(BaseModel):
    """A port of the circuit under test as the bench connects it."""

    port: str
    role: str
    side: str = Field(description="left (drives), right (loads), top (supply), bottom (ground)")


class TbMeasure(BaseModel):
    name: str
    label: str
    unit: str = ""
    expr: str
    what: str = Field("", description="The quantity in words / formula, e.g. v(outp)-v(outn)")


class TbWiring(BaseModel):
    """How the generated bench is wired, for display: pins, the parts on them, the measures."""

    pins: list[TbPin] = Field(default_factory=list)
    parts: list[TbPart] = Field(default_factory=list)
    measures: list[TbMeasure] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    config: dict[str, str] = Field(default_factory=dict, description="Resolved parameters")


class TestbenchResult(BaseModel):
    """The pieces of the `sim.run` request, plus notes for the user."""

    __test__ = False

    kind: str
    request: dict[str, Any]
    warnings: list[str] = Field(default_factory=list)
    wiring: TbWiring = Field(default_factory=TbWiring)


# ---------------------------------------------------------------- numbers

_SUFFIX = {
    "t": 1e12,
    "g": 1e9,
    "meg": 1e6,
    "k": 1e3,
    "m": 1e-3,
    "u": 1e-6,
    "n": 1e-9,
    "p": 1e-12,
    "f": 1e-15,
}
_NUM = re.compile(r"^([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)\s*([a-z]*)$", re.IGNORECASE)


def to_float(value: Any, what: str = "value") -> float:
    """A number or a SPICE value ('1.2', '10meg', '100f') as float."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return float(value)
    m = _NUM.match(str(value).strip())
    if m:
        unit = m.group(2).lower()
        if not unit:
            return float(m.group(1))
        for suffix in ("meg", "mil"):
            if unit.startswith(suffix):
                return float(m.group(1)) * (1e6 if suffix == "meg" else 25.4e-6)
        if unit[0] in _SUFFIX:
            return float(m.group(1)) * _SUFFIX[unit[0]]
    raise TestbenchError(f"{what}: {value!r} is not a number (use 1.2, 10meg, 100f, ...)")


def _fn(x: float) -> str:
    return fmt_num(float(f"{x:.6g}"))


# ---------------------------------------------------------------- role guessing

_GUESS: list[tuple[str, re.Pattern[str]]] = [
    ("supply", re.compile(r"^(?:[ad]?vdd[a-z0-9_]*|vcc[a-z0-9_]*|vpwr|vdd)$", re.I)),
    ("ground", re.compile(r"^(?:[ad]?vss[a-z0-9_]*|[ad]?gnd[a-z0-9_]*|vgnd|0)$", re.I)),
    ("input+", re.compile(r"^(?:inp\d*|vinp|vip|ip|in_p|vin_p|in\+|vin\+)$", re.I)),
    ("input-", re.compile(r"^(?:inn|vinn|vim|vin_n|im|in_n|inn\d*|in-|vin-)$", re.I)),
    ("input", re.compile(r"^(?:v?in\d*|vi|input)$", re.I)),
    ("output-", re.compile(r"^(?:outn|voutn|von|out_n|out-|vout-|vo_n)$", re.I)),
    ("output", re.compile(r"^(?:v?out[p]?\d*|vo|vop|output|y|out_p|out\+)$", re.I)),
    ("bias_i", re.compile(r"^(?:ibias\w*|ib\w*|iref\w*|ibn|ibp|i_bias\w*)$", re.I)),
    ("bias_v", re.compile(r"^(?:vb(?:ias)?\w*|vbn\w*|vbp\w*|vref\w*|vcm\w*|vcasc?\w*)$", re.I)),
    ("clock", re.compile(r"^(?:clk\w*|clock\w*|phi\d*|ck\w*)$", re.I)),
    ("enable", re.compile(r"^(?:en\w*|enable\w*|ena\w*|pd|pdn|rst\w*|reset\w*)$", re.I)),
]


def guess_role(port: str) -> str:
    """The role a port name suggests (`none` when nothing matches)."""
    for role, pattern in _GUESS:
        if pattern.match(port):
            return role
    return "none"


def guess_roles(ports: list[str]) -> dict[str, str]:
    """A role for every port from its name. Single `input`/`output` ports that have a differential
    partner become the matching `input+` / `output` leg."""
    roles = {p: guess_role(p) for p in ports}
    # a lone "in"/"a"/"b" next to a real pair is not a second input
    if "input+" in roles.values() and "input-" in roles.values():
        for p, r in roles.items():
            if r == "input":
                roles[p] = "none"
    return roles


def normalize_role(role: str) -> str:
    r = role.strip().lower()
    r = _ROLE_ALIASES.get(r, r)
    if r not in ROLES:
        raise TestbenchError(f"unknown role {role!r}; roles are {', '.join(ROLES)}")
    return r


# ---------------------------------------------------------------- kinds

_VDD = TbParam(
    name="vdd", label="Supply", default="1.2", unit="V", help="Voltage on every supply port."
)
_VCM = TbParam(
    name="vcm",
    label="Input common mode",
    default="0.6",
    unit="V",
    help="DC level of the input(s); usually about half the supply.",
)
_CLOAD = TbParam(
    name="cload",
    label="Load capacitance",
    default="100f",
    unit="F",
    help="Capacitor from each output to ground.",
)
_BASE = [
    TbSlot(id="supply", label="Supply", roles=["supply"], help="Tied to the supply voltage"),
    TbSlot(id="ground", label="Ground", roles=["ground"], help="Tied to node 0"),
    TbSlot(id="bias_v", label="Voltage bias", roles=["bias_v"], help="DC voltage (needs a value)"),
    TbSlot(id="bias_i", label="Current bias", roles=["bias_i"], help="DC current into the port"),
    TbSlot(id="enable", label="Enable", roles=["enable"], help="Tied to the supply voltage"),
]


def _slot(
    id_: str,
    label: str,
    roles: list[str],
    required: bool = False,
    help_: str = "",
    when: dict[str, list[str]] | None = None,
) -> TbSlot:
    return TbSlot(id=id_, label=label, roles=roles, required=required, help=help_, when=when or {})


def _m(name: str, label: str, unit: str = "", when: dict[str, list[str]] | None = None) -> TbMetric:
    return TbMetric(name=name, label=label, unit=unit, when=when or {})


def _p(name: str, label: str, default: str, unit: str = "", help_: str = "", **kw: Any) -> TbParam:
    return TbParam(name=name, label=label, default=default, unit=unit, help=help_, **kw)


_IN = _slot("input", "Input", ["input", "input+"], False, "Single ended, or the positive leg")
_IN_REQ = _slot("input", "Input", ["input", "input+"], True, "Single ended, or the positive leg")
_INN = _slot("input-", "Negative input", ["input-"], False, "Second leg of a differential input")
_OUT = _slot("output", "Output", ["output"], False)
_OUT_REQ = _slot("output", "Output", ["output"], True)
_OUTN = _slot(
    "output-", "Negative output", ["output-"], False, "Second leg of a differential output"
)
_CLK = _slot("clock", "Clock", ["clock"], False)
_FSTART = _p("fstart", "Start frequency", "1", "Hz", "Lowest frequency of the AC sweep.")
_PPD = _p("points", "Points per decade", "10", "", "Resolution of the AC sweep.")

KINDS: dict[str, TestbenchKind] = {}


#: parameters that tune the run rather than describe the bench (collapsed in the UI)
_ADVANCED = {"fstart", "fstop", "points", "tstep", "trise", "skip", "delay", "step"}


def _kind(
    id_: str,
    label: str,
    group: str,
    summary: str,
    slots: list[TbSlot],
    params: list[TbParam],
    metrics: list[TbMetric] | None = None,
) -> None:
    KINDS[id_] = TestbenchKind(
        id=id_,
        label=label,
        group=group,
        summary=summary,
        slots=[*slots, *_BASE],
        params=[p.model_copy(update={"advanced": p.name in _ADVANCED}) for p in params],
        metrics=metrics or [],
    )


_kind(
    "op",
    "Operating point",
    "Generic",
    "DC operating point with the supply, bias and any input at its DC level.",
    [_IN, _INN, _OUT, _OUTN, _CLK],
    [_VDD, _VCM],
)
_kind(
    "dc",
    "DC sweep",
    "Generic",
    "Sweep the input source and record the outputs (a differential input sweeps both legs "
    "together).",
    [_IN_REQ, _INN, _OUT, _OUTN],
    [
        _VDD,
        _p("start", "Sweep start", "0", "V", "First value of the swept input."),
        _p("stop", "Sweep stop", "1.2", "V", "Last value (default: the supply)."),
        _p("step", "Sweep step", "0.01", "V", "Increment of the sweep."),
    ],
)
_kind(
    "ac",
    "AC sweep",
    "Generic",
    "Small-signal frequency sweep from the input (1 V AC, or +-0.5 V on a differential pair).",
    [_IN_REQ, _INN, _OUT, _OUTN],
    [
        _VDD,
        _VCM,
        _FSTART,
        _p("fstop", "Stop frequency", "1g", "Hz", "Highest frequency of the AC sweep."),
        _PPD,
    ],
)
_kind(
    "tran",
    "Transient",
    "Generic",
    "Transient run. The clock and the input get a pulse train between 0 and the supply.",
    [_IN, _INN, _OUT, _OUTN, _CLK],
    [
        _VDD,
        _p("tstop", "Stop time", "100n", "s", "End of the run."),
        _p("tstep", "Step", "100p", "s", "Maximum time step."),
        _p("period", "Pulse period", "20n", "s", "Period of the input and clock pulses."),
        _p("trise", "Rise and fall time", "100p", "s", "Edge time of the pulses."),
    ],
)
_kind(
    "inv_vtc",
    "Voltage transfer curve",
    "Inverter / logic",
    "DC sweep of the input over the supply range: switching point and output levels.",
    [_IN_REQ, _slot("output", "Output", ["output"], True)],
    [
        _VDD,
        _p("points", "Sweep points", "120", "", "Number of input values between 0 and the supply."),
    ],
    [
        _m("vsw", "Switching point (Vout = Vdd/2)", "V"),
        _m("voh", "Output high", "V"),
        _m("vol", "Output low", "V"),
    ],
)
_kind(
    "inv_tran",
    "Switching transient",
    "Inverter / logic",
    "Pulse at the input, propagation delays and edge times at the output.",
    [_IN_REQ, _OUT_REQ],
    [
        _VDD,
        _CLOAD,
        _p("period", "Pulse period", "20n", "s", "Period of the input pulse."),
        _p("trise", "Input rise and fall time", "100p", "s", "Edge time of the input pulse."),
        _p("delay", "Start delay", "1n", "s", "Time before the first input edge."),
        _p(
            "inverting",
            "Output polarity",
            "inverting",
            "",
            "Whether the output edge goes the other way (inverter) or the same way (buffer, "
            "chain of an even number of stages).",
            choices=["inverting", "non-inverting"],
        ),
    ],
    [
        _m("tpd_hl", "Delay, output falling", "s"),
        _m("tpd_lh", "Delay, output rising", "s"),
        _m("t_rise", "Output rise time (10-90%)", "s"),
        _m("t_fall", "Output fall time (90-10%)", "s"),
    ],
)

_SE = ["single-ended"]
_DIFF = ["differential"]
_OPEN = ["servo", "none"]
_LOAD_C = ["C", "R and C"]
_LOAD_R = ["R", "R and C"]
_kind(
    "amp_ac",
    "Amplifier AC",
    "Amplifier",
    "Operating point plus AC response of an amplifier. Choose single-ended or differential "
    "input and output, how the AC operating point is set (DC servo, unity-gain buffer, none) "
    "and the load; the roles, parameters and measures follow.",
    [
        _slot("in_se", "Input", ["input"], True, "The single-ended input", {"input": _SE}),
        _slot(
            "in_p",
            "Input +",
            ["input+"],
            True,
            "Positive leg of the differential input",
            {"input": _DIFF},
        ),  # fmt: skip
        _slot(
            "in_n",
            "Input -",
            ["input-"],
            True,
            "Negative leg of the differential input",
            {"input": _DIFF},
        ),  # fmt: skip
        _slot("out_p", "Output", ["output"], True, "The output (positive leg if differential)"),
        _slot(
            "out_n",
            "Output -",
            ["output-"],
            True,
            "Negative leg of the differential output",
            {"output": _DIFF},
        ),  # fmt: skip
    ],
    [
        _VDD,
        _p(
            "input",
            "Input",
            "differential",
            "",
            "Single-ended: one input port driven with 1 V AC. Differential: two ports driven "
            "+0.5 / -0.5 V AC (open loop) so the differential input is 1 V.",
            choices=["single-ended", "differential"],
        ),
        _p(
            "output",
            "Output",
            "single-ended",
            "",
            "Single-ended: measure v(out). Differential: measure v(out+) - v(out-) through the "
            "helper node tb_od, and the output common mode.",
            choices=["single-ended", "differential"],
        ),
        _p(
            "feedback",
            "AC operating point",
            "servo",
            "",
            "How the output is kept at its DC operating point. DC servo: output to the "
            "negative input through a 1 TH inductor (closed at DC, open for AC), AC response "
            "stays open loop. Unity-gain buffer: output tied to the negative input, the closed "
            "loop is measured. None: nothing closes the loop (the output may saturate).",
            choices=["servo", "buffer", "none"],
            choice_labels={
                "servo": "Open loop with DC servo",
                "buffer": "Unity-gain buffer",
                "none": "None (open loop, as is)",
            },
        ),
        _p(
            "load",
            "Load",
            "C",
            "",
            "What hangs on each output to ground: a capacitor, a resistor or both in parallel.",
            choices=["C", "R", "R and C"],
        ),
        _p(
            "cload",
            "Load capacitance",
            "100f",
            "F",
            "Capacitor from each output to ground.",
            when={"load": _LOAD_C},
        ),  # fmt: skip
        _p(
            "rload",
            "Load resistance",
            "100k",
            "ohm",
            "Resistor from each output to ground.",
            when={"load": _LOAD_R},
        ),  # fmt: skip
        _VCM,
        _p(
            "fstart", "Start frequency", "1", "Hz", "Lowest AC frequency; the DC gain is read here."
        ),
        _p("fstop", "Stop frequency", "10g", "Hz", "Highest AC frequency."),
        _p("points", "Points per decade", "20", "", "Resolution of the AC sweep."),
        _p(
            "cmrr",
            "Measure CMRR",
            "no",
            "",
            "Extra AC run with a common-mode input (both legs +1 V AC, differential input 0): "
            "CMRR = differential gain / common-mode gain at the start frequency. Needs a "
            "differential input and no buffer.",
            choices=["no", "yes"],
        ),
        _p(
            "psrr",
            "Measure PSRR",
            "no",
            "",
            "Extra AC run with 1 V AC on the supply and the input AC off: PSRR = differential "
            "gain / supply-to-output gain at the start frequency. Needs a supply port.",
            choices=["no", "yes"],
        ),
    ],
    [
        _m("gain_db", "Gain", "dB"),
        _m("ugbw_hz", "Unity-gain frequency", "Hz", {"feedback": _OPEN}),
        _m("pm_deg", "Phase margin", "deg", {"feedback": _OPEN}),
        _m("bw3db_hz", "Closed-loop -3 dB bandwidth", "Hz", {"feedback": ["buffer"]}),
        _m("peak_db", "Closed-loop peaking (max gain)", "dB", {"feedback": ["buffer"]}),
        _m("vout_cm", "Output common mode", "V", {"output": _DIFF}),
        _m("cmrr_db", "CMRR", "dB", {"cmrr": ["yes"]}),
        _m("psrr_db", "PSRR", "dB", {"psrr": ["yes"]}),
    ],
)


def _derive_amp_classes() -> None:
    """The amplifier classes: open loop (servo or none) and closed loop (unity-gain buffer),
    both built by the amp_ac generator."""
    full = KINDS.pop("amp_ac")
    fb = next(p for p in full.params if p.name == "feedback")
    open_fb = fb.model_copy(update={"choices": ["servo", "none"]})
    KINDS["amp_open"] = full.model_copy(
        update={
            "id": "amp_open",
            "label": "Amplifier, open loop",
            "builder": "amp_ac",
            "summary": "Gain, unity-gain frequency and phase margin of an amplifier. A DC servo "
            "(or nothing) sets the operating point and the AC response stays open loop. Choose "
            "single-ended or differential input and output, and the load.",
            "params": [open_fb if p.name == "feedback" else p for p in full.params],
            "metrics": [m for m in full.metrics if m.name not in ("bw3db_hz", "peak_db")],
        }
    )
    fixed = {
        "feedback": "buffer",
        "input": "differential",
        "output": "single-ended",
        "cmrr": "no",
    }
    KINDS["amp_buffer"] = full.model_copy(
        update={
            "id": "amp_buffer",
            "label": "Amplifier, closed loop (buffer)",
            "builder": "amp_ac",
            "summary": "The amplifier as a unity-gain buffer (output tied to the negative input): "
            "closed-loop gain, -3 dB bandwidth and peaking.",
            "preset": fixed,
            "params": [p for p in full.params if p.name not in (*fixed, "cmrr")],
            "metrics": [
                m for m in full.metrics if m.name not in ("ugbw_hz", "pm_deg", "cmrr_db", "vout_cm")
            ],
        }
    )


_derive_amp_classes()

_kind(
    "mirror_iv",
    "Output current vs voltage",
    "Current mirror / bias",
    "Sweep the output voltage and record the current into the sweep source (negative when the "
    "circuit sinks current).",
    [_slot("output", "Output", ["output"], True, "Driven by the sweep; its current is recorded")],
    [
        _VDD,
        _p(
            "vout_nom",
            "Nominal output voltage",
            "0.6",
            "V",
            "Output voltage at which the output current is reported.",
        ),
        _p(
            "points",
            "Sweep points",
            "60",
            "",
            "Number of output voltages between 0 and the supply.",
        ),
    ],
    [
        _m("iout", "Current into the source at the nominal voltage", "A"),
        _m("iout_max", "Largest output current", "A"),
        _m("iout_min", "Smallest output current", "A"),
    ],
)
_kind(
    "comparator",
    "Clocked decision",
    "Comparator",
    "A clock pulse with a small differential input: time from clock edge to decision.",
    [_slot("input", "Input", ["input+", "input"], True, "Positive leg"), _INN, _OUT_REQ, _OUTN]
    + [_slot("clock", "Clock", ["clock"], True)],
    [
        _VDD,
        _VCM,
        _p(
            "vdiff",
            "Differential input",
            "10m",
            "V",
            "Input + sits vdiff/2 above and input - vdiff/2 below the common mode.",
        ),
        _CLOAD,
        _p("period", "Clock period", "10n", "s", "The clock rises after a quarter period."),
        _p("trise", "Clock edge time", "100p", "s", "Rise and fall time of the clock."),
        _p(
            "decision",
            "Output decision",
            "rise",
            "",
            "Direction the output swings after the clock edge",
            choices=["rise", "fall"],
        ),
    ],
    [
        _m("tdec", "Decision time", "s"),
        _m("vout_final", "Output at the end", "V"),
    ],
)
_kind(
    "osc_freq",
    "Oscillation frequency",
    "Oscillator",
    "Transient run and the frequency of the output. An enable port is pulsed to start it.",
    [_OUT_REQ],
    [
        _VDD,
        _CLOAD,
        _p("tstop", "Stop time", "100n", "s", "End of the run; long enough for several cycles."),
        _p("tstep", "Step", "10p", "s", "Maximum time step; well below the period."),
        _p("skip", "Cycles to skip", "3", "", "Start-up cycles ignored"),
    ],
    [
        _m("period_s", "Period", "s"),
        _m("freq_hz", "Frequency", "Hz"),
    ],
)


#: groups of the class picker, in display order (specific circuit types first, generic last)
GROUP_ORDER = (
    "Amplifier",
    "Inverter / logic",
    "Current mirror / bias",
    "Comparator",
    "Oscillator",
    "Generic",
)
#: ids of earlier versions -> the class that replaced them
_ALIASES = {"amp_ac": "amp_open"}


def kinds() -> list[TestbenchKind]:
    """The testbench classes grouped in `GROUP_ORDER`, in definition order within a group."""
    order = {g: i for i, g in enumerate(GROUP_ORDER)}
    return sorted(KINDS.values(), key=lambda k: order.get(k.group, len(order)))


def resolve_kind(kind: str, params: dict[str, Any] | None = None) -> str:
    """The class id for `kind`, which may be an id of an earlier version (`amp_ac`: the
    closed-loop class when it asks for `feedback=buffer`, else the open-loop one)."""
    if kind == "amp_ac" and str((params or {}).get("feedback", "")) == "buffer":
        return "amp_buffer"
    return _ALIASES.get(kind, kind)


def get_kind(kind: str) -> TestbenchKind:
    try:
        return KINDS[resolve_kind(kind)]
    except KeyError:
        raise TestbenchError(
            f"unknown testbench kind {kind!r}; kinds are {', '.join(KINDS)}"
        ) from None


# ---------------------------------------------------------------- generation


class _Ctx:
    """Mutable state while a testbench is assembled."""

    def __init__(self, kind: TestbenchKind, params: dict[str, str]) -> None:
        self.kind = kind
        self.p = params
        self.sources: list[dict[str, Any]] = []
        self.elements: list[dict[str, Any]] = []
        self.analyses: list[dict[str, Any]] = []
        self.measures: list[dict[str, Any]] = []
        self.save: list[str] = []
        self.warnings: list[str] = []
        self.used: set[str] = set()
        self.variants: list[dict[str, Any]] = []
        self.notes: list[str] = []
        #: part name -> explanation shown in the wiring view
        self.part_note: dict[str, str] = {}
        #: measure name -> the quantity in words
        self.what: dict[str, str] = {}
        #: port or node -> name of the voltage source on it
        self.src_of: dict[str, str] = {}
        #: node of an extra port -> whether it has a source (else only loads), for the wiring
        self.extra_nodes: dict[str, bool] = {}

    def num(self, name: str) -> float:
        return to_float(self.p[name], f"{name}")

    def name(self, stem: str) -> str:
        base = "tb_" + re.sub(r"\W+", "_", stem).strip("_").lower()
        out, n = base, 2
        while out in self.used:
            out, n = f"{base}_{n}", n + 1
        self.used.add(out)
        return out

    def vsrc(
        self,
        port: str,
        dc: Any = None,
        ac: Any = None,
        wave: str | None = None,
        ref: str = "0",
        stem: str | None = None,
        note: str = "",
    ) -> str:
        name = self.name(stem or port)
        s: dict[str, Any] = {"name": name, "node": port, "ref": ref}
        if dc is not None:
            s["dc"] = dc
        if ac is not None:
            s["ac"] = ac
        if wave:
            s["wave"] = wave
        self.sources.append(s)
        self.src_of.setdefault(port, name)
        if note:
            self.part_note[name] = note
        return name

    def element(
        self, kind: str, stem: str, node: str, value: Any, ref: str = "0", note: str = ""
    ) -> None:
        name = self.name(stem)
        self.elements.append({"kind": kind, "name": name, "node": node, "ref": ref, "value": value})
        if note:
            self.part_note[name] = note

    def measure(
        self, name: str, analysis: str, expr: str, what: str = "", variant: str | None = None
    ) -> None:
        m: dict[str, Any] = {"name": name, "analysis": analysis, "expr": expr}
        if variant:
            m["variant"] = variant
        self.measures.append(m)
        if what:
            self.what[name] = what

    def record(self, *nets: str) -> None:
        for n in nets:
            if n and n not in self.save:
                self.save.append(n)


def _pulse(lo: float, hi: float, delay: float, tr: float, period: float) -> str:
    width = max(period / 2 - tr, tr)
    args = (lo, hi, delay, tr, tr, width, period)
    return "pulse(" + " ".join(_fn(a) for a in args) + ")"


def _by_role(roles: dict[str, str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {r: [] for r in ROLES}
    for port, role in roles.items():
        out[role].append(port)
    return out


def _bias_value(port: str, bias: dict[str, Any], what: str) -> Any:
    if port not in bias or str(bias[port]).strip() == "":
        raise TestbenchError(f"port {port!r} is a {what} bias: give it a value")
    to_float(bias[port], f"bias of {port}")
    return bias[port]


def _base(ctx: _Ctx, by: dict[str, list[str]], bias: dict[str, Any]) -> None:
    vdd = ctx.p["vdd"]
    to_float(vdd, "vdd")
    for port in by["ground"]:
        if port != "0":
            ctx.vsrc(port, dc=0, note="ground")
    for port in by["supply"]:
        ctx.vsrc(port, dc=vdd, note="supply")
    for port in by["enable"]:
        ctx.vsrc(port, dc=vdd, note="enable: tied to the supply")
    for port in by["bias_v"]:
        ctx.vsrc(port, dc=_bias_value(port, bias, "voltage"), note="DC bias voltage")
    for port in by["bias_i"]:
        value = _bias_value(port, bias, "current")
        # the current flows into the port: from node 0 through the source to the port
        name = ctx.name("i_" + port)
        ctx.sources.append({"name": name, "kind": "i", "node": "0", "ref": port, "dc": value})


def _extra_kind_name(kind: str) -> str:
    return {"v": "voltage source", "i": "current source", "r": "resistor", "c": "capacitor",
            "l": "inductor"}[kind]  # fmt: skip


def check_extra(
    extra: list[ExtraPort], ports: list[str], nets: list[str] | None
) -> list[ExtraPort]:
    """The extra ports with node names resolved (any letter case) to the port or net they name.
    Unknown nodes, bad values and duplicate names are errors."""
    known = {n.lower(): n for n in [*(nets or []), *ports]}
    seen: set[str] = set()
    out: list[ExtraPort] = []
    for i, x in enumerate(extra, 1):
        what = f"extra port {i} ({x.node} {_extra_kind_name(x.kind)})"

        def resolve(node: str, what: str = what) -> str:
            node = node.strip()
            if node in ("0", "gnd", "GND"):
                return "0"
            if node.lower() not in known:
                raise TestbenchError(
                    f"{what}: unknown node {node!r}; nodes are the ports ({', '.join(ports)})"
                    + (f" and the internal nets ({', '.join(nets)})" if nets else "")
                )
            return known[node.lower()]

        node, ref = resolve(x.node), resolve(x.ref or "0")
        if node == "0":
            raise TestbenchError(f"{what}: node 0 is ground; pick the node to drive or load")
        if node == ref:
            raise TestbenchError(f"{what}: the node and its reference are both {node!r}")
        name = x.name.strip()
        if name:
            if not _NAME.match(name):
                raise TestbenchError(f"{what}: name {name!r} must be letters, digits and _")
            if name.lower() in seen:
                raise TestbenchError(f"extra port name {name!r} is used twice")
            seen.add(name.lower())
        upd: dict[str, Any] = {"node": node, "ref": ref, "name": name}
        if x.kind in ("v", "i"):
            if x.dc is None and x.ac is None and not (x.wave or "").strip():
                raise TestbenchError(f"{what}: give a DC value, an AC magnitude or a waveform")
            for fld in ("dc", "ac"):
                if getattr(x, fld) is not None:
                    to_float(getattr(x, fld), f"{fld} of {what}")
            wave = (x.wave or "").strip()
            if wave and not _WAVE.match(wave):
                raise TestbenchError(
                    f"{what}: waveform {wave!r}: use pulse(...), sin(...) or pwl(...)"
                )
            if x.value is not None and str(x.value).strip() != "":
                raise TestbenchError(f"{what}: a source takes dc / ac / wave, not a value")
            upd.update(wave=wave or None, value=None)
        else:
            if x.value is None or str(x.value).strip() == "":
                raise TestbenchError(f"{what}: give a value")
            if to_float(x.value, f"value of {what}") <= 0:
                raise TestbenchError(f"{what}: the value must be positive")
            if x.dc is not None or x.ac is not None or (x.wave or "").strip():
                raise TestbenchError(f"{what}: a {_extra_kind_name(x.kind)} takes a value only")
        out.append(x.model_copy(update=upd))
    return out


def _split_top(text: str, sep: str = ",") -> list[str]:
    """Split on `sep` outside parentheses (a waveform's arguments may hold spaces, not commas)."""
    out, depth, cur = [], 0, ""
    for ch in text:
        depth += (ch == "(") - (ch == ")")
        if ch == sep and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    return [*out, cur]


_EXTRA_KEYS = ("dc", "ac", "wave", "value", "ref", "name")


def parse_extra(text: str) -> ExtraPort:
    """An extra port from its command line form `NODE:KIND:SPEC`.

    KIND is v, i, r, c or l. SPEC is a comma separated list: for a source `dc=0.6`, `ac=1`, a
    waveform (`pulse(0 1.8 0 1n 1n 5n 10n)`, `sin(...)`, `pwl(...)`; `wave=` optional) and a
    bare number meaning dc; for r, c, l the value (`1p`, `value=1p`). Any kind takes `ref=NODE`
    (default ground) and `name=NAME`. Examples: `vbn:v:dc=0.6`, `vb:i:10u`, `out:c:1p`,
    `in:v:dc=0.9,ac=1,pulse(0.8 1 0 1n 1n 5n 10n)`, `out:r:10k,ref=vss`."""
    node, _, rest = text.partition(":")
    kind, _, spec = rest.partition(":")
    kind = kind.strip().lower()
    if not node.strip() or kind not in ("v", "i", "r", "c", "l") or not spec.strip():
        raise TestbenchError(
            f"--extra {text!r}: use NODE:KIND:SPEC with KIND v, i, r, c or l, e.g. "
            "vbn:v:dc=0.6 or out:c:1p"
        )
    fields: dict[str, Any] = {}
    for item in (t.strip() for t in _split_top(spec) if t.strip()):
        key, eq, val = item.partition("=")
        if eq and "(" not in key and key.strip().lower() in _EXTRA_KEYS:
            fields[key.strip().lower()] = val.strip()
        elif _WAVE.match(item):
            fields["wave"] = item
        elif "dc" not in fields and "value" not in fields:
            fields["value" if kind in ("r", "c", "l") else "dc"] = item
        else:
            raise TestbenchError(f"--extra {text!r}: cannot read {item!r}")
    try:
        return ExtraPort(node=node.strip(), kind=kind, **fields)
    except ValueError as exc:
        raise TestbenchError(f"--extra {text!r}: {exc}") from None


def _driven(ctx: _Ctx) -> set[str]:
    """Nodes a source of the class's own bench already drives (a current source drives the node
    it feeds)."""
    driven: set[str] = set()
    for s in ctx.sources:
        if s.get("kind", "v") == "v":
            driven.add(s["node"])
        else:
            driven.add(s["ref"] if s["node"] == "0" else s["node"])
    return driven


def _apply_extra(ctx: _Ctx, extra: list[ExtraPort], roles: dict[str, str]) -> None:
    role_driven = _driven(ctx)
    v_driven: set[str] = set()
    for x in extra:
        label = f"extra port on {x.node} ({_extra_kind_name(x.kind)})"
        if x.kind in ("v", "i") and x.node in role_driven:
            role = roles.get(x.node, "")
            by = f"its role {role!r}" if role and role != "none" else "the testbench class"
            raise TestbenchError(
                f"{label}: {x.node!r} is already driven by {by}; set its role to 'none' "
                "or put the extra port on another node"
            )
        if x.kind == "v" and x.node in v_driven:
            raise TestbenchError(f"{label}: {x.node!r} already has an extra voltage source")
        if x.name:
            if x.name.lower() in {u.lower() for u in ctx.used}:
                raise TestbenchError(f"extra port name {x.name!r} is already used by the bench")
            ctx.used.add(x.name)
            name = x.name
        else:
            name = ctx.name(f"x_{x.node}_{x.kind}")
        ctx.part_note[name] = f"extra {_extra_kind_name(x.kind)} on {x.node}"
        ctx.extra_nodes.setdefault(x.node, False)
        if x.kind in ("v", "i"):
            ctx.extra_nodes[x.node] = True
        if x.kind == "v":
            s: dict[str, Any] = {"name": name, "node": x.node, "ref": x.ref}
            v_driven.add(x.node)
        elif x.kind == "i":
            # the current flows from the reference through the source into the node
            s = {"name": name, "kind": "i", "node": x.ref, "ref": x.node}
        else:
            ctx.elements.append(
                {"kind": x.kind, "name": name, "node": x.node, "ref": x.ref, "value": x.value}
            )
            continue
        for fld in ("dc", "ac", "wave"):
            if getattr(x, fld) is not None:
                s[fld] = getattr(x, fld)
        ctx.sources.append(s)


def _inputs(by: dict[str, list[str]]) -> tuple[str | None, str | None]:
    pos = (by["input+"] or by["input"])[:1]
    neg = by["input-"][:1]
    return (pos[0] if pos else None), (neg[0] if neg else None)


def _outs(by: dict[str, list[str]]) -> list[str]:
    return [*by["output"], *by["output-"]]


def _vo(by: dict[str, list[str]]) -> str:
    """AC/DC output expression: single ended, or the difference of both legs."""
    out = by["output"][0]
    return f"v({out},{by['output-'][0]})" if by["output-"] else f"v({out})"


def _diff_node(ctx: _Ctx, by: dict[str, list[str]]) -> str:
    """The measured output node: the output port, or for a differential output a node `tb_od`
    driven by a VCVS of the two legs (`.meas` cannot take `v(a)-v(b)` or `v(a,b)`)."""
    out = by["output"][0]
    if not by["output-"]:
        return out
    node = "tb_od"
    ctx.element("e", "od", node, f"{out} {by['output-'][0]} 1")
    ctx.record(node)
    return node


def _expr_db(node: str) -> str:
    return f"vdb({node})"


def _expr_ph(node: str) -> str:
    return f"vp({node})"


def _build_op(ctx: _Ctx, by: dict[str, list[str]], bias: dict[str, Any]) -> None:
    pos, neg = _inputs(by)
    vcm = ctx.p["vcm"]
    for port in (pos, neg):
        if port:
            ctx.vsrc(port, dc=vcm, note="input at its common-mode level")
    for port in by["clock"]:
        ctx.vsrc(port, dc=0, note="clock held low")
    ctx.analyses.append({"type": "op"})
    ctx.record(*[p for p in (pos, neg) if p], *_outs(by))


def _build_dc(ctx: _Ctx, by: dict[str, list[str]], bias: dict[str, Any]) -> None:
    pos, neg = _inputs(by)
    assert pos
    swept = ctx.vsrc(pos, dc=ctx.p["start"], note="swept input")
    if neg:
        ctx.vsrc(neg, dc=ctx.p["start"], note="swept together with the positive leg")
    ctx.analyses.append(
        {
            "type": "dc",
            "source": swept,
            "start": ctx.p["start"],
            "stop": ctx.p["stop"],
            "step": ctx.p["step"],
        }  # fmt: skip
    )
    ctx.record(pos, *_outs(by))


def _build_ac(ctx: _Ctx, by: dict[str, list[str]], bias: dict[str, Any]) -> None:
    pos, neg = _inputs(by)
    assert pos
    vcm = ctx.p["vcm"]
    ctx.vsrc(pos, dc=vcm, ac=0.5 if neg else 1, note="AC drive")
    if neg:
        ctx.vsrc(neg, dc=vcm, ac=-0.5, note="AC drive, opposite phase")
    ctx.notes.append(
        "Differential input: +0.5 / -0.5 V AC (1 V differential)."
        if neg
        else "Single-ended input: 1 V AC."
    )
    ctx.analyses.append({"type": "op"})
    ctx.analyses.append(_ac(ctx))
    ctx.record(pos, *_outs(by))


def _ac(ctx: _Ctx) -> dict[str, Any]:
    points = max(1, round(ctx.num("points")))
    return {"type": "ac", "sweep": "dec", "points": points, "fstart": ctx.p["fstart"],
            "fstop": ctx.p["fstop"]}  # fmt: skip


def _build_tran(ctx: _Ctx, by: dict[str, list[str]], bias: dict[str, Any]) -> None:
    vdd, period, tr = ctx.num("vdd"), ctx.num("period"), ctx.num("trise")
    wave = _pulse(0, vdd, tr, tr, period)
    pos, neg = _inputs(by)
    for port in (pos, neg):
        if port:
            ctx.vsrc(port, dc=0, wave=wave, note="input pulse train")
    for port in by["clock"]:
        ctx.vsrc(port, dc=0, wave=wave, note="clock pulse train")
    ctx.analyses.append(
        {"type": "tran", "tstep": ctx.p["tstep"], "tstop": ctx.p["tstop"], "tstart": 0}
    )
    ctx.record(*[p for p in (pos, neg) if p], *by["clock"], *_outs(by))


def _build_inv_vtc(ctx: _Ctx, by: dict[str, list[str]], bias: dict[str, Any]) -> None:
    vdd = ctx.num("vdd")
    pos, _ = _inputs(by)
    assert pos
    out = by["output"][0]
    swept = ctx.vsrc(pos, dc=0, note="swept from 0 to the supply")
    n = max(10, round(ctx.num("points")))
    ctx.analyses.append(
        {"type": "dc", "source": swept, "start": 0, "stop": ctx.p["vdd"], "step": _fn(vdd / n)}
    )
    ctx.measure(
        "vsw", "dc", f"WHEN v({out})={_fn(vdd / 2)}",
        f"the input v({pos}) at which v({out}) = Vdd/2",
    )  # fmt: skip
    ctx.measure("voh", "dc", f"MAX v({out})", f"largest v({out}) of the sweep")
    ctx.measure("vol", "dc", f"MIN v({out})", f"smallest v({out}) of the sweep")
    ctx.record(pos, out)


def _build_inv_tran(ctx: _Ctx, by: dict[str, list[str]], bias: dict[str, Any]) -> None:
    vdd, period, tr = ctx.num("vdd"), ctx.num("period"), ctx.num("trise")
    delay = ctx.num("delay")
    pos, _ = _inputs(by)
    assert pos
    out = by["output"][0]
    ctx.vsrc(pos, dc=0, wave=_pulse(0, vdd, delay, tr, period), note="input pulse, 0 to Vdd")
    ctx.element("c", "load", out, ctx.p["cload"], note="load capacitor")
    ctx.analyses.append(
        {
            "type": "tran",
            "tstep": _fn(period / 400),
            "tstop": _fn(delay + 2.2 * period),
            "tstart": 0,
        }  # fmt: skip
    )
    half = _fn(vdd / 2)
    lo, hi = _fn(0.1 * vdd), _fn(0.9 * vdd)
    if ctx.p["inverting"] == "inverting":
        hl, lh = ("RISE", "FALL"), ("FALL", "RISE")  # (input edge, output edge)
    else:
        hl, lh = ("FALL", "FALL"), ("RISE", "RISE")
    for name, (i_edge, o_edge) in (("tpd_hl", hl), ("tpd_lh", lh)):
        ctx.measure(
            name,
            "tran",
            f"TRIG v({pos}) VAL={half} {i_edge}=1 TARG v({out}) VAL={half} {o_edge}=1",
            f"v({pos}) {i_edge.lower()}s through Vdd/2 to v({out}) {o_edge.lower()}s through Vdd/2",
        )
    ctx.measure(
        "t_rise", "tran", f"TRIG v({out}) VAL={lo} RISE=1 TARG v({out}) VAL={hi} RISE=1",
        f"v({out}) from 10% to 90% of Vdd, first rising edge",
    )  # fmt: skip
    ctx.measure(
        "t_fall", "tran", f"TRIG v({out}) VAL={hi} FALL=1 TARG v({out}) VAL={lo} FALL=1",
        f"v({out}) from 90% to 10% of Vdd, first falling edge",
    )  # fmt: skip
    ctx.record(pos, out)


def _amp_check(ctx: _Ctx, by: dict[str, list[str]]) -> None:
    p = ctx.p
    diff_in = p["input"] == "differential"
    if p["feedback"] == "buffer" and (not diff_in or p["output"] == "differential"):
        raise TestbenchError(
            "a unity-gain buffer feeds a single-ended output back to the negative input: it "
            "needs a differential input and a single-ended output"
        )
    if p["cmrr"] == "yes" and (not diff_in or p["feedback"] == "buffer"):
        raise TestbenchError(
            "CMRR needs a differential input (a common-mode drive of both legs) and no buffer"
        )
    if p["psrr"] == "yes" and not by["supply"]:
        raise TestbenchError("PSRR needs a supply port: assign the role 'supply' to one")


def _amp_loads(ctx: _Ctx, by: dict[str, list[str]]) -> None:
    load = ctx.p["load"]
    for port in _outs(by):
        if "C" in load:
            ctx.element("c", "load_" + port, port, ctx.p["cload"], note="load capacitor")
        if "R" in load:
            ctx.element("r", "rload_" + port, port, ctx.p["rload"], note="load resistor")


def _amp_probes(ctx: _Ctx, by: dict[str, list[str]]) -> str:
    """The node the gain is measured on; a differential output also gets a common-mode node."""
    out = by["output"][0]
    if not by["output-"]:
        return out
    outn = by["output-"][0]
    od = _diff_node(ctx, by)
    ctx.part_note[ctx.elements[-1]["name"]] = f"probe: {od} = v({out}) - v({outn})"
    # output common mode (v(out) + v(outn)) / 2 as two VCVS in series
    ctx.element("e", "oc_half", "tb_oc_p", f"{out} 0 0.5", note="probe: half of the positive leg")
    ctx.element(
        "e", "oc", "tb_oc", f"{outn} 0 0.5", ref="tb_oc_p",
        note=f"probe: tb_oc = (v({out}) + v({outn})) / 2",
    )  # fmt: skip
    ctx.record("tb_oc")
    return od


def _build_amp_ac(ctx: _Ctx, by: dict[str, list[str]], bias: dict[str, Any]) -> None:
    p = ctx.p
    _amp_check(ctx, by)
    pos, neg = _inputs(by)
    assert pos
    diff_in, diff_out = p["input"] == "differential", p["output"] == "differential"
    fb, vcm, out = p["feedback"], p["vcm"], by["output"][0]
    cmrr, psrr = p["cmrr"] == "yes", p["psrr"] == "yes"
    _amp_loads(ctx, by)
    gnd = "tb_cm" if cmrr else "0"  # AC reference of the inputs: node 0, or the common-mode drive
    if cmrr:
        ctx.vsrc("tb_cm", dc=0, ac=0, stem="cm", note="common-mode AC drive (off in the gain run)")
    if diff_in and not neg:
        raise TestbenchError("a differential input needs a port with the role 'input-'")

    in_txt = f"v({pos})"  # the quantity the gain is referred to (1 V AC)
    if fb == "servo" and diff_in:
        assert neg
        sweep = ctx.vsrc(pos, dc=vcm, ac=1, ref=gnd, note="input +, 1 V AC (input - is AC ground)")
        ctx.element(
            "l", "fb", out, "1T", ref=neg,
            note="DC servo: closes the loop at DC only (a 1 TH inductor), open for AC",
        )  # fmt: skip
        ctx.element(
            "c", "acgnd", neg, "1T", ref=gnd, note="grounds the negative input for AC (1 TF)"
        )
        ctx.notes.append(
            f"DC feedback from {out} to {neg} sets the operating point; only {pos} is driven "
            f"(1 V AC), {neg} is AC ground, so the loop stays open for AC."
        )
        sweep_dc = vcm
    elif fb == "servo":
        sweep = ctx.vsrc(
            "tb_acin", dc=0, ac=1, stem="in", note="single-ended input, 1 V AC, no DC (blocked)"
        )
        ctx.element("c", "acin", "tb_acin", "1T", ref=pos, note="AC coupling of the source (1 TF)")
        ctx.element(
            "l", "fb", out, "1T", ref=pos,
            note="DC servo: closes the loop at DC only; the input sits where the output settles",
        )  # fmt: skip
        sweep_dc = "0"
        in_txt = "v(tb_acin)"
        ctx.notes.append(
            f"The input {pos} has no DC source: a 1 TH inductor from {out} sets its DC level "
            "(negative feedback needs an inverting amplifier). The AC source couples in "
            "through a 1 TF capacitor."
        )
    elif fb == "buffer":
        assert neg
        sweep = ctx.vsrc(pos, dc=vcm, ac=1, note="input +, 1 V AC")
        ctx.element("r", "fb", out, "1m", ref=neg, note="unity-gain feedback: output to input -")
        ctx.notes.append(f"{out} is tied to {neg}: the closed-loop buffer response is measured.")
        sweep_dc = vcm
    elif diff_in:
        assert neg
        sweep = ctx.vsrc(pos, dc=vcm, ac=0.5, ref=gnd, note="differential input, +0.5 V AC")
        ctx.vsrc(neg, dc=vcm, ac=-0.5, ref=gnd, note="differential input, -0.5 V AC")
        sweep_dc = vcm
        in_txt = f"v({pos}) - v({neg})"
        ctx.notes.append("No feedback: the DC operating point is whatever the open loop gives.")
    else:
        sweep = ctx.vsrc(pos, dc=vcm, ac=1, note="single-ended input, 1 V AC")
        sweep_dc = vcm
        ctx.notes.append("No feedback: the DC operating point is whatever the open loop gives.")

    if psrr:  # the supply source gets an AC value (0 here) so the PSRR run can alter it
        name = ctx.src_of[by["supply"][0]]
        next(s for s in ctx.sources if s["name"] == name)["ac"] = 0
    ctx.analyses.append({"type": "op"})
    if diff_out:
        stop = to_float(sweep_dc) + 1e-3
        ctx.analyses.append(
            {"type": "dc", "source": sweep, "start": sweep_dc, "stop": _fn(stop), "step": "1m"}
        )
    ctx.analyses.append(_ac(ctx))

    node = _amp_probes(ctx, by)
    fstart = ctx.p["fstart"]
    db, ph = _expr_db(node), _expr_ph(node)
    out_txt = f"v({out}) - v({by['output-'][0]})" if diff_out else f"v({out})"
    ctx.measure(
        "gain_db", "ac", f"FIND {db} AT={fstart}", f"[{out_txt}] / [{in_txt}] at {fstart} Hz"
    )
    if fb == "buffer":
        ctx.measure(
            "bw3db_hz", "ac", f"WHEN {db}=-3 FALL=1", f"frequency where {db} falls to -3 dB"
        )
        ctx.measure("peak_db", "ac", f"MAX {db}", f"largest {db} over the sweep")
    else:
        ctx.measure("ugbw_hz", "ac", f"WHEN {db}=0 FALL=1", f"frequency where {db} crosses 0 dB")
        ctx.measure("ph_dc_rad", "ac", f"FIND {ph} AT={fstart}")
        ctx.measure("ph_ugbw_rad", "ac", f"FIND {ph} WHEN {db}=0 FALL=1")
        ctx.measure(
            "pm_deg",
            "ac",
            "PARAM='180+(ph_ugbw_rad-ph_dc_rad)*180/3.14159265358979'",
            f"180 deg + phase of {node} at unity gain relative to its phase at {fstart} Hz",
        )
    if diff_out:
        ctx.measure(
            "vout_cm", "dc", f"FIND v(tb_oc) AT={sweep_dc}",
            f"(v({out}) + v({by['output-'][0]})) / 2 at the DC operating point",
        )  # fmt: skip
    _amp_extras(ctx, by, node, cmrr, psrr)
    ctx.record(pos, *([neg] if neg else []), *_outs(by))


def _amp_extras(ctx: _Ctx, by: dict[str, list[str]], node: str, cmrr: bool, psrr: bool) -> None:
    """CMRR and PSRR: one request variant each. A variant re-runs the AC analysis with every AC
    drive of the bench off except the one under test (1 V common mode, or 1 V on the supply);
    its response at the start frequency is a measure of that variant, and the difference to
    `gain_db` is a PARAM over both runs (a simulator-neutral description: each backend turns
    the variants into its own runs)."""
    if not (cmrr or psrr):
        return
    ac = dict(ctx.analyses[-1])
    drives = [s["name"] for s in ctx.sources if s.get("ac") is not None]
    db = _expr_db(node)
    fstart = ctx.p["fstart"]

    def variant(name: str, active: str, what: str) -> None:
        ctx.variants.append(
            {
                "name": name,
                "description": what,
                "overrides": [{"source": s, "ac": 1 if s == active else 0} for s in drives],
                "analyses": [dict(ac)],
            }
        )

    if cmrr:
        variant("cmrr", "tb_cm", "1 V AC common mode on both input legs, other AC drives off")
        ctx.measure(
            "cm_gain_db", "ac", f"FIND {db} AT={fstart}",
            f"{db} at {fstart} Hz for 1 V AC common mode on both input legs", variant="cmrr",
        )  # fmt: skip
        ctx.measure(
            "cmrr_db", "ac", "PARAM='gain_db-cm_gain_db'",
            f"gain_db minus the {db} response to 1 V AC common mode on both input legs",
        )  # fmt: skip
    if psrr:
        supply = by["supply"][0]
        variant("psrr", ctx.src_of[supply], f"1 V AC on the supply {supply}, other AC drives off")
        ctx.measure(
            "ps_gain_db", "ac", f"FIND {db} AT={fstart}",
            f"{db} at {fstart} Hz for 1 V AC on the supply {supply}", variant="psrr",
        )  # fmt: skip
        ctx.measure(
            "psrr_db", "ac", "PARAM='gain_db-ps_gain_db'",
            f"gain_db minus the {db} response to 1 V AC on the supply {supply}",
        )  # fmt: skip


def _build_mirror(ctx: _Ctx, by: dict[str, list[str]], bias: dict[str, Any]) -> None:
    vdd = ctx.num("vdd")
    out = by["output"][0]
    swept = ctx.vsrc(out, dc=0, note="output held by the sweep source, 0 to the supply")
    n = max(10, round(ctx.num("points")))
    ctx.analyses.append(
        {"type": "dc", "source": swept, "start": 0, "stop": ctx.p["vdd"], "step": _fn(vdd / n)}
    )
    vnom = ctx.p["vout_nom"]
    to_float(vnom, "vout_nom")
    cur = f"i(v{swept})"
    what = f"current through the sweep source {swept} (negative when the circuit sinks it)"
    ctx.measure("iout", "dc", f"FIND {cur} AT={vnom}", f"{what} at {vnom} V")
    ctx.measure("iout_max", "dc", f"MAX {cur}", f"largest {what}")
    ctx.measure("iout_min", "dc", f"MIN {cur}", f"smallest {what}")
    ctx.record(out, cur)


def _build_comparator(ctx: _Ctx, by: dict[str, list[str]], bias: dict[str, Any]) -> None:
    vdd, period, tr = ctx.num("vdd"), ctx.num("period"), ctx.num("trise")
    vcm, vdiff = ctx.num("vcm"), ctx.num("vdiff")
    pos, neg = _inputs(by)
    assert pos
    clk, out = by["clock"][0], by["output"][0]
    if neg:
        ctx.vsrc(pos, dc=_fn(vcm + vdiff / 2), note="input +: common mode + vdiff/2")
        ctx.vsrc(neg, dc=_fn(vcm - vdiff / 2), note="input -: common mode - vdiff/2")
    else:
        ctx.vsrc(pos, dc=_fn(vcm + vdiff), note="input: common mode + vdiff")
        ctx.warnings.append("single input: the decision is against the circuit's own reference")
    ctx.vsrc(clk, dc=0, wave=_pulse(0, vdd, period / 4, tr, period), note="clock pulse")
    for port in _outs(by):
        ctx.element("c", "load_" + port, port, ctx.p["cload"], note="load capacitor")
    ctx.notes.append(f"The decision is read on {out}; {clk} rises after a quarter period.")
    tstop = 1.5 * period
    ctx.analyses.append(
        {"type": "tran", "tstep": _fn(period / 400), "tstop": _fn(tstop), "tstart": 0}
    )
    half = _fn(vdd / 2)
    edge = "RISE" if ctx.p["decision"] == "rise" else "FALL"
    ctx.measure(
        "tdec",
        "tran",
        f"TRIG v({clk}) VAL={half} RISE=1 TARG v({out}) VAL={half} {edge}=1",
        f"v({clk}) rises through Vdd/2 to v({out}) {edge.lower()}s through Vdd/2",
    )
    ctx.measure(
        "vout_final", "tran", f"FIND v({out}) AT={_fn(tstop)}",
        f"v({out}) at the end of the run",
    )  # fmt: skip
    ctx.record(pos, *([neg] if neg else []), clk, *_outs(by))


def _build_osc(ctx: _Ctx, by: dict[str, list[str]], bias: dict[str, Any]) -> None:
    vdd = ctx.num("vdd")
    out = by["output"][0]
    # an enable port is stepped up after a short delay, which kicks the loop out of its
    # balanced operating point; _base() tied it to the supply, so it is replaced here
    ctx.sources = [s for s in ctx.sources if s["node"] not in by["enable"]]
    ctx.used = {s["name"] for s in ctx.sources}
    for port in by["enable"]:
        ctx.vsrc(
            port, dc=0, wave=f"pulse(0 {_fn(vdd)} 1n 100p 100p 1 2)",
            note="enable steps up at 1 ns and starts the oscillation",
        )  # fmt: skip
    ctx.element("c", "load", out, ctx.p["cload"], note="load capacitor")
    ctx.analyses.append(
        {"type": "tran", "tstep": ctx.p["tstep"], "tstop": ctx.p["tstop"], "tstart": 0}
    )
    half = _fn(vdd / 2)
    skip = max(1, round(ctx.num("skip")))
    ctx.measure(
        "period_s",
        "tran",
        f"TRIG v({out}) VAL={half} RISE={skip + 1} TARG v({out}) VAL={half} RISE={skip + 2}",
        f"time between two rising edges of v({out}) after {skip} start-up cycles",
    )
    ctx.measure("freq_hz", "tran", "PARAM='1/period_s'", "1 / period_s")
    if not by["enable"]:
        ctx.warnings.append(
            "no enable port: the oscillator must start from its own noise (ngspice may stay "
            "at its operating point). Assign the role enable to a start-up port."
        )
    ctx.record(out, *by["enable"])


_BUILD: dict[str, Callable[[_Ctx, dict[str, list[str]], dict[str, Any]], None]] = {
    "op": _build_op,
    "dc": _build_dc,
    "ac": _build_ac,
    "tran": _build_tran,
    "inv_vtc": _build_inv_vtc,
    "inv_tran": _build_inv_tran,
    "amp_ac": _build_amp_ac,
    "mirror_iv": _build_mirror,
    "comparator": _build_comparator,
    "osc_freq": _build_osc,
}


def active(when: dict[str, list[str]], values: dict[str, str]) -> bool:
    """Whether a slot, parameter or metric with the condition `when` applies to `values`."""
    return all(values.get(k) in v for k, v in when.items())


def active_slots(kind: TestbenchKind, values: dict[str, str]) -> list[TbSlot]:
    return [s for s in kind.slots if active(s.when, values)]


def apply_bias_modes(
    roles: dict[str, str], bias: dict[str, Any]
) -> tuple[dict[str, str], dict[str, Any]]:
    """A bias port is a voltage or a current: `bias_v` / `bias_i`, or the role `bias` with the
    mode in the value (`v:0.6`, `i:10u`; a bare number is a voltage). Returns roles and values
    with the mode resolved into the role."""
    out_roles = dict(roles)
    out_bias = dict(bias)
    for port, role in roles.items():
        r = role.strip().lower()
        value = str(bias.get(port, "")).strip()
        m = re.match(r"^([vi])\s*:\s*(.*)$", value, re.IGNORECASE)
        if r not in ("bias", "bias_v", "bias_i") and not (m and r in ("none", "")):
            continue
        mode = "bias_i" if r == "bias_i" else "bias_v"
        if m:
            mode = "bias_i" if m.group(1).lower() == "i" else "bias_v"
            value = m.group(2).strip()
        out_roles[port] = mode
        if value or port in bias:
            out_bias[port] = value
    return out_roles, out_bias


_TARGET = re.compile(r"^\s*(>=|<=|>|<|=)?\s*(\S+?)\s*(?:\.\.\s*(\S+))?\s*$")


def check_target(value: float | str | None, spec: str) -> bool | None:
    """Whether a measured value meets a target: `>=40`, `<1n`, `20..30` (inclusive range) or a
    bare number (equal within 1 %). None when there is no spec or no numeric value."""
    spec = spec.strip()
    if not spec or isinstance(value, str) or value is None:
        return None
    m = _TARGET.match(spec)
    if not m:
        raise TestbenchError(f"target {spec!r}: use >=40, <1n, 20..30 or a number")
    op, a, b = m.groups()
    lo = to_float(a, "target")
    if b is not None:
        return lo <= value <= to_float(b, "target")
    if op in (None, "="):
        return abs(value - lo) <= abs(lo) * 0.01 if lo else value == 0
    return {">=": value >= lo, "<=": value <= lo, ">": value > lo, "<": value < lo}[op]


def guess_config(kind: str, roles: dict[str, str]) -> dict[str, str]:
    """Configuration parameters (`input`, `output`: single-ended / differential) the port roles
    imply: a negative leg means differential, a lone input or output means single-ended."""
    spec = get_kind(kind)
    names = {p.name for p in spec.params}
    by = _by_role({port: normalize_role(r) for port, r in roles.items()})
    out: dict[str, str] = {}
    if "input" in names:
        if by["input-"]:
            out["input"] = "differential"
        elif by["input"] or by["input+"]:
            out["input"] = "single-ended"
    if "output" in names:
        if by["output-"]:
            out["output"] = "differential"
        elif by["output"]:
            out["output"] = "single-ended"
    return out


def _check_roles(
    kind: TestbenchKind, by: dict[str, list[str]], ports: list[str], values: dict[str, str]
) -> list[str]:
    """Missing / duplicate roles are errors; roles the kind does not use are warnings."""
    warnings: list[str] = []
    slots = active_slots(kind, values)
    accepted = {r for slot in slots for r in slot.roles}
    for slot in slots:
        if not slot.required:
            continue
        if not any(by[r] for r in slot.roles):
            have = ", ".join(ports) or "none"
            want = " or ".join(f"'{r}'" for r in slot.roles)
            raise TestbenchError(
                f"testbench {kind.id!r} needs a {slot.label.lower()} port: assign the role "
                f"{want} to one of the ports ({have})"
            )
    for role in ROLES:
        if role in _MULTI or role not in accepted:
            continue
        if len(by[role]) > 1:
            raise TestbenchError(
                f"testbench {kind.id!r}: {len(by[role])} ports have the role {role!r} "
                f"({', '.join(by[role])}); only one is allowed"
            )
    if len(by["input"]) + len(by["input+"]) > 1:
        raise TestbenchError(
            f"testbench {kind.id!r}: both 'input' and 'input+' are assigned "
            f"({', '.join([*by['input'], *by['input+']])}); use one single ended input, or "
            "input+ with input-"
        )
    for role in ROLES:
        if role not in accepted and role != "none" and by[role]:
            warnings.append(
                f"role {role!r} of {', '.join(by[role])} is not used by {kind.id}: left open"
            )
    return warnings


# ---------------------------------------------------------------- wiring description

_SIDE = {
    "supply": "top",
    "ground": "bottom",
    "output": "right",
    "output-": "right",
}


def _fmt_src(s: dict[str, Any]) -> str:
    parts: list[str] = []
    unit = "A" if s.get("kind") == "i" else "V"
    if s.get("dc") is not None:
        parts.append(f"{s['dc']} {unit} dc")
    if s.get("ac") is not None:
        parts.append(f"ac {to_float(s['ac']):+g} {unit}")
    if s.get("wave"):
        parts.append(str(s["wave"]))
    return ", ".join(parts) or f"0 {unit} dc"


def _wiring(ctx: _Ctx, norm: dict[str, str], values: dict[str, str]) -> TbWiring:
    parts: list[TbPart] = []
    for s in ctx.sources:
        kind = s.get("kind", "v")
        note = ctx.part_note.get(s["name"], "")
        parts.append(
            TbPart(kind=kind, name=s["name"], a=s["node"], b=s["ref"], label=_fmt_src(s), note=note)
        )
    for e in ctx.elements:
        name, value = e["name"], str(e["value"])
        label = {"c": f"C {value}", "r": f"R {value}", "l": f"L {value}"}.get(e["kind"], "")
        if e["kind"] == "e":
            plus, minus, gain = value.split()
            label = f"v({e['node']}) = " + (
                f"v({plus}) - v({minus})" if gain == "1" else f"{gain} * v({plus})"
            )
            if e["ref"] != "0":
                label = f"v({e['node']}) = v({e['ref']}) + {gain} * v({plus})"
        parts.append(
            TbPart(
                kind=e["kind"],
                name=name,
                a=e["node"],
                b=e["ref"],
                label=label,
                note=ctx.part_note.get(name, ""),
            )  # fmt: skip
        )
    pins = [
        TbPin(port=port, role=role, side=_SIDE.get(role, "left"))
        for port, role in norm.items()
        if role != "none"
    ]
    pinned = {p.port for p in pins}
    for node, driven in ctx.extra_nodes.items():
        if node not in pinned:
            role = "extra" if node in norm else "net"
            pins.append(TbPin(port=node, role=role, side="left" if driven else "right"))
    measures: list[TbMeasure] = []
    metrics = {m.name: m for m in ctx.kind.metrics}
    for m in ctx.measures:
        info = metrics.get(m["name"])
        measures.append(
            TbMeasure(
                name=m["name"],
                label=info.label if info else m["name"],
                unit=info.unit if info else "",
                expr=m["expr"],
                what=ctx.what.get(m["name"], ""),
            )
        )
    return TbWiring(
        pins=pins, parts=parts, measures=measures, notes=list(ctx.notes), config=dict(values)
    )


def generate(
    kind: str,
    roles: dict[str, str],
    params: dict[str, Any] | None = None,
    bias: dict[str, Any] | None = None,
    extra: Sequence[ExtraPort | dict[str, Any]] | None = None,
    nets: list[str] | None = None,
) -> TestbenchResult:
    """Pieces of a `sim.run` request for `kind`.

    `roles` maps every port to a role (missing ports count as `none`), `params` overrides the
    kind's parameter defaults, `bias` gives the value of each `bias_v` / `bias_i` port.
    Configuration parameters left out (`input`, `output`) follow from the roles. `extra` adds
    sources and loads on any port or on an internal net (`nets`: the nets of the netlist that are
    not ports); see `ExtraPort`.
    The result has `analyses`, `sources`, `elements`, `measures` and `save`, and `wiring`
    describes how the bench is connected.
    """
    kind = resolve_kind(kind, params)
    spec = get_kind(kind)
    roles, bias = apply_bias_modes(roles, bias or {})
    known = {p.name: p for p in spec.params}
    given = {k: v for k, v in (params or {}).items() if v is not None and str(v).strip() != ""}
    for key in list(given):
        if key in spec.preset:
            if str(given[key]) != spec.preset[key]:
                raise TestbenchError(
                    f"testbench {kind!r} fixes {key}={spec.preset[key]!r}; pick another class "
                    f"for {key}={given[key]!r}"
                )
            del given[key]
    for key in given:
        if key not in known:
            raise TestbenchError(
                f"testbench {kind!r} has no parameter {key!r}; parameters are {', '.join(known)}"
            )
    for key, val in guess_config(kind, roles).items():
        given.setdefault(key, val)
    values = {p.name: str(given.get(p.name, p.default)) for p in spec.params}
    values.update(spec.preset)
    for p in spec.params:
        if p.choices and values[p.name] not in p.choices:
            raise TestbenchError(
                f"parameter {p.name!r}: {values[p.name]!r} is not one of {', '.join(p.choices)}"
            )
    norm = {port: normalize_role(role) for port, role in roles.items()}
    by = _by_role(norm)
    if values.get("input") == "single-ended" and by["input+"] and not by["input-"]:
        # a lone positive leg is the single-ended input
        by["input"], by["input+"] = by["input+"], []
        norm = {p: ("input" if r == "input+" else r) for p, r in norm.items()}
    warnings = _check_roles(spec, by, list(roles), values)
    extras = check_extra(
        [x if isinstance(x, ExtraPort) else ExtraPort.model_validate(x) for x in extra or []],
        list(roles),
        nets,
    )
    on_extra = {x.node for x in extras}
    ctx = _Ctx(spec, values)
    ctx.warnings.extend(warnings)
    for port in by["none"]:
        if port in on_extra:
            continue
        ctx.warnings.append(f"port {port!r} has no role: left unconnected")
    # the swept DC range follows the supply unless the user set it
    if kind == "dc" and "stop" not in given:
        values["stop"] = values["vdd"]
    if not by["supply"] and kind not in ("dc", "ac"):
        ctx.warnings.append("no supply port: nothing powers the circuit")
    _base(ctx, by, bias or {})
    _BUILD[spec.builder or spec.id](ctx, by, bias or {})
    _apply_extra(ctx, extras, norm)
    req: dict[str, Any] = {"analyses": ctx.analyses, "sources": ctx.sources}
    if ctx.elements:
        req["elements"] = ctx.elements
    if ctx.measures:
        req["measures"] = ctx.measures
    if ctx.save:
        req["save"] = ctx.save
    if ctx.variants:
        req["variants"] = ctx.variants
    # which class made the request, kept with the job so a result says what it measured
    req["testbench"] = {"kind": kind, "label": spec.label, "group": spec.group}
    if extras:
        req["testbench"]["extra"] = [x.model_dump(exclude_none=True) for x in extras]
        port_set = {p.lower() for p in roles}
        nodes = [n for x in extras for n in (x.node, x.ref)]
        used = [n for n in nodes if n != "0" and n.lower() not in port_set]
        if used:
            req["expose"] = list(dict.fromkeys(used))
    return TestbenchResult(
        kind=kind, request=req, warnings=ctx.warnings, wiring=_wiring(ctx, norm, values)
    )
