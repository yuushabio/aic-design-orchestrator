"""Backend-independent netlist templates.

A template is a PDK-neutral netlist (`netlists/<id>.sp`) plus metadata (`netlists/<id>.yaml`:
id, name, description, category, top cell, ports with roles, supported PDKs, suggested testbench
kind). The neutral form writes transistors as `XM1 d g s b nmos w=4 l=0.5 ng=2` (`w` the total
width and `l` in micrometres, `l=lmin` the PDK's minimum length) and capacitors as
`XC1 a b mimcap w=15 l=15`; `render_template` turns them into the device cards of a PDK from its
profile in `netlists/profiles.yaml`. Everything else (subcircuits, instances, comments) passes
through, so a new PDK needs a profile and no code.

A hierarchical template lists the templates whose subcircuits it instances in `uses`; the
rendered text carries those subcircuits first, then the top.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from aicdo.ir.netlist import parse_spice
from aicdo.pdks.names import canonical_pdk

_DIR = Path(__file__).parent / "netlists"

PortRole = Literal["supply", "ground", "input", "output", "bias", "clock", "inout"]


class TemplateError(Exception):
    """A template problem (the caller maps it to a message)."""


class UnknownTemplate(TemplateError):
    pass


class UnsupportedPdk(TemplateError):
    pass


class TemplatePort(BaseModel):
    name: str
    role: PortRole


class NetlistTemplate(BaseModel):
    """Metadata of one template."""

    id: str
    name: str
    description: str = ""
    category: str
    top: str = Field(description="The top subcircuit of the rendered netlist")
    ports: list[TemplatePort] = Field(description="Ports of the top subcircuit with their roles")
    pdks: list[str] = Field(description="PDKs the template supports")
    testbench: str = Field(
        "", description="Suggested simulation testbench kind (aicdo.sim.testbench), e.g. amp_open"
    )
    testbench_roles: dict[str, str] = Field(
        default_factory=dict,
        description="Port -> role of the suggested testbench (input, input+, input-, output, "
        "output-, supply, ground, bias_v, bias_i, clock, enable)",
    )
    testbench_bias: dict[str, str] = Field(
        default_factory=dict, description="Port -> value of its bias_v / bias_i role"
    )
    testbench_params: dict[str, str] = Field(
        default_factory=dict,
        description="Parameters of the suggested testbench (kind defaults), including its "
        "configuration choices (amp_open: input / output = single-ended | differential, "
        "feedback = servo | buffer | none, load = C | R | R and C)",
    )
    testbench_note: str = Field(
        "", description="One line on how the suggested testbench treats this circuit"
    )
    uses: list[str] = Field(
        default_factory=list, description="Templates whose subcircuits this one instances"
    )

    @property
    def hierarchical(self) -> bool:
        return bool(self.uses)


class RenderedTemplate(BaseModel):
    """A template rendered for one PDK."""

    template: NetlistTemplate
    pdk: str
    text: str
    top: str
    subckts: list[str] = Field(description="Every subcircuit of the text, the top last")
    vdd: float = Field(description="Nominal supply of the PDK's core devices, volts")


@cache
def _profiles() -> dict[str, dict[str, Any]]:
    data = yaml.safe_load((_DIR / "profiles.yaml").read_text())
    return {canonical_pdk(k): v for k, v in data.items()}


def supported_pdks() -> list[str]:
    """PDKs that have a rendering profile."""
    return list(_profiles())


@cache
def _all() -> dict[str, NetlistTemplate]:
    out: dict[str, NetlistTemplate] = {}
    for f in sorted(_DIR.glob("*.yaml")):
        if f.name == "profiles.yaml":
            continue
        t = NetlistTemplate.model_validate(yaml.safe_load(f.read_text()))
        t = t.model_copy(update={"pdks": [canonical_pdk(p) for p in t.pdks]})
        if f.stem != t.id:
            raise TemplateError(f"{f.name}: the id {t.id!r} must match the file name")
        out[t.id] = t
    return out


def list_templates() -> list[NetlistTemplate]:
    """All templates, ordered by category then name."""
    return sorted(_all().values(), key=lambda t: (t.category, t.name.lower()))


def get_template(template_id: str) -> NetlistTemplate:
    try:
        return _all()[template_id]
    except KeyError:
        known = ", ".join(sorted(_all()))
        raise UnknownTemplate(
            f"unknown netlist template {template_id!r} (known: {known})"
        ) from None


def _num(v: float) -> str:
    return f"{round(v, 4):g}"


def _params(tokens: list[str]) -> dict[str, str]:
    return {k.lower(): v for k, _, v in (t.partition("=") for t in tokens if "=" in t)}


def _render_line(line: str, prof: dict[str, Any], template_id: str) -> str:
    tokens = line.split()
    models: dict[str, str] = prof["models"]
    first_kv = next((i for i, t in enumerate(tokens) if "=" in t), None)
    if first_kv is None or first_kv < 2 or tokens[first_kv - 1].lower() not in models:
        return line  # a subcircuit instance, a plain R / C / source, ...
    kind = tokens[first_kv - 1].lower()
    nodes = tokens[1 : first_kv - 1]
    p = _params(tokens[first_kv:])
    lmin = float(prof["lmin"])
    try:
        if kind == "mimcap":
            fields = {"w": _num(float(p["w"])), "l": _num(float(p["l"])), "m": p.get("m", "1")}
            card = prof["cap_params"].format(**fields)
        else:
            ng = int(p.get("ng", "1"))
            w_total = round(float(p["w"]) * float(prof["size_scale"]), 4)
            length = lmin if p["l"].lower() == "lmin" else float(p["l"])
            fields = {
                "w_total": _num(w_total),
                "w_finger": _num(w_total / ng),
                "l": _num(length),
                "ng": str(ng),
                "m": p.get("m", "1"),
            }
            card = prof["mos_params"].format(**fields)
    except (KeyError, ValueError) as exc:
        raise TemplateError(f"template {template_id}: cannot render {line!r}: {exc!r}") from None
    return f"{tokens[0]} {' '.join(nodes)} {models[kind]} {card}"


@cache
def _neutral(template_id: str) -> str:
    return (_DIR / f"{template_id}.sp").read_text()


def render_template(template_id: str, pdk: str | None) -> RenderedTemplate:
    """The template as SPICE for `pdk` (device models and parameters of that PDK).

    Raises `UnknownTemplate`, and `UnsupportedPdk` when the template or the catalogue has no
    support for the PDK (nothing is rendered with a guessed device mapping).
    """
    t = get_template(template_id)
    name = canonical_pdk(pdk)
    if not name:
        raise UnsupportedPdk("no PDK given: a template is rendered for one PDK")
    prof = _profiles().get(name)
    if prof is None or name not in t.pdks:
        raise UnsupportedPdk(f"template {t.id!r} supports {', '.join(t.pdks)}, not {name!r}")
    out: list[str] = [f"* {t.name} ({t.id}) for {name}, aicdo netlist template"]
    for dep in [*t.uses, t.id]:
        for line in _neutral(dep).splitlines():
            if not line.strip():
                continue
            if line.lstrip().startswith("*"):
                out.append(line)
            else:
                out.append(_render_line(line, prof, dep))
    text = "\n".join(out) + "\n"
    subckts = [s.name for s in parse_spice(text).subckts]
    return RenderedTemplate(
        template=t, pdk=name, text=text, top=t.top, subckts=subckts, vdd=float(prof["vdd"])
    )


_SUBCKT = re.compile(r"^\s*\.subckt\s+(\S+)", re.IGNORECASE)
_ENDS = re.compile(r"^\s*\.ends\b", re.IGNORECASE)


def extract_subckt(text: str, name: str) -> str | None:
    """The text of subcircuit `name` (``.subckt`` to ``.ends``, nested ones included) with the
    comment lines directly above it, or None when the netlist has no such subcircuit."""
    lines = text.splitlines()
    start = depth = -1
    for i, line in enumerate(lines):
        m = _SUBCKT.match(line)
        if start < 0:
            if m and m.group(1).lower() == name.lower():
                start, depth = i, 1
            continue
        if m:
            depth += 1
        elif _ENDS.match(line):
            depth -= 1
            if depth == 0:
                first = start
                while first > 0 and lines[first - 1].lstrip().startswith("*"):
                    first -= 1
                return "\n".join(lines[first : i + 1]) + "\n"
    return None


def subckt_ports(text: str, name: str) -> list[str]:
    """Ports of subcircuit `name` in `text` (empty when it is not there)."""
    for s in parse_spice(text).subckts:
        if s.name.lower() == name.lower():
            return list(s.ports)
    return []
