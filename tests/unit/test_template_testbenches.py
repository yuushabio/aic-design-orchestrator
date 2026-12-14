"""The netlist templates suggest testbenches the simulation rail knows (kinds and port roles)."""

from __future__ import annotations

import pytest

from aicdo.sim import testbench as tb
from aicdo.templates import list_templates

TEMPLATES = [t.id for t in list_templates()]


@pytest.mark.parametrize("tid", TEMPLATES)
def test_template_testbench_is_a_rail_kind(tid: str) -> None:
    t = next(x for x in list_templates() if x.id == tid)
    assert t.testbench in tb.KINDS, f"{tid}: {t.testbench!r} is not one of {sorted(tb.KINDS)}"


@pytest.mark.parametrize("tid", TEMPLATES)
def test_template_port_roles_are_valid_for_the_kind(tid: str) -> None:
    t = next(x for x in list_templates() if x.id == tid)
    kind = tb.get_kind(t.testbench)
    accepted = {r for slot in kind.slots for r in slot.roles}
    ports = {p.name for p in t.ports}
    assert set(t.testbench_roles) == ports, f"{tid}: every port needs a testbench role"
    for port, role in t.testbench_roles.items():
        assert role in tb.ROLES, f"{tid}.{port}: {role!r} is not a rail role"
        assert role in accepted, f"{tid}.{port}: kind {kind.id} does not use the role {role!r}"
    for port, role in t.testbench_roles.items():
        if role in ("bias_v", "bias_i"):
            assert port in t.testbench_bias, f"{tid}.{port}: a {role} port needs a bias value"
    assert set(t.testbench_bias) <= ports
    assert set(t.testbench_params) <= {p.name for p in kind.params}


@pytest.mark.parametrize("tid", TEMPLATES)
def test_template_testbench_generates(tid: str) -> None:
    """The suggested kind, roles, bias and parameters make a request without errors."""
    t = next(x for x in list_templates() if x.id == tid)
    gen = tb.generate(t.testbench, t.testbench_roles, t.testbench_params, t.testbench_bias)
    assert gen.request["analyses"]
    unused = [w for w in gen.warnings if "not used by" in w or "has no role" in w]
    assert not unused, unused


def test_differential_output_is_measurable() -> None:
    """A differential output gets a VCVS node: `.meas` cannot take v(a)-v(b)."""
    t = next(x for x in list_templates() if x.id == "diff_pair")
    req = tb.generate("amp_open", t.testbench_roles, {}, t.testbench_bias).request
    assert {"kind": "e", "name": "tb_od", "node": "tb_od", "ref": "0", "value": "outp outn 1"} in (
        req["elements"]
    )
    assert all("vdb(tb_od)" in m["expr"] for m in req["measures"] if m["name"] == "gain_db")
