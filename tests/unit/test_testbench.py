"""Testbench generation (kinds, roles, parameters) and the layout-source chain."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from aicdo.api import create_app
from aicdo.backends.core import CoreBackend
from aicdo.backends.fake import FakeBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.cli import runtime
from aicdo.cli.main import app as cli_app
from aicdo.core.engine import Engine
from aicdo.core.jobs import JobState
from aicdo.core.project import Project
from aicdo.core.simlayout import (
    SimLayoutBody,
    extracted_netlist,
    extracted_top,
    merge_options,
    run_layout_sim,
    session_options,
    sim_sources,
    source_ref,
)
from aicdo.core.stages import StageError
from aicdo.ir import LayoutRef
from aicdo.ops.catalogue import SimRequest
from aicdo.pdks import load_pdk
from aicdo.sim import testbench as tb
from tests.conftest import make_engine

AMP_PORTS = ["inp", "inn", "out", "vdd", "vss"]


def amp_roles() -> dict[str, str]:
    return tb.guess_roles(AMP_PORTS)


# ---------------------------------------------------------------- role guessing


@pytest.mark.parametrize(
    ("port", "role"),
    [
        ("vdd", "supply"),
        ("AVDD", "supply"),
        ("vdda", "supply"),
        ("vss", "ground"),
        ("gnd", "ground"),
        ("in", "input"),
        ("vin", "input"),
        ("inp", "input+"),
        ("inn", "input-"),
        ("out", "output"),
        ("vout", "output"),
        ("outn", "output-"),
        ("vb", "bias_v"),
        ("vbias1", "bias_v"),
        ("ibias", "bias_i"),
        ("clk", "clock"),
        ("en", "enable"),
        ("zzz", "none"),
    ],
)
def test_guess_role(port: str, role: str) -> None:
    assert tb.guess_role(port) == role


def test_pair_makes_lone_input_open() -> None:
    roles = tb.guess_roles(["in", "inp", "inn"])
    assert roles == {"in": "none", "inp": "input+", "inn": "input-"}


def test_role_aliases_and_unknown() -> None:
    assert tb.normalize_role("inp") == "input+"
    assert tb.normalize_role("Output+") == "output"
    with pytest.raises(tb.TestbenchError, match="unknown role"):
        tb.normalize_role("banana")


# ---------------------------------------------------------------- kinds


def sources(res: tb.TestbenchResult) -> dict[str, dict[str, Any]]:
    return {s["node"]: s for s in res.request["sources"]}


def test_every_kind_has_slots_params_defaults() -> None:
    ids = {k.id for k in tb.kinds()}
    assert {"op", "dc", "ac", "tran", "inv_vtc", "inv_tran", "amp_open", "amp_buffer"} <= ids
    assert "mirror_iv" in ids
    assert {"comparator", "osc_freq"} <= ids
    for k in tb.kinds():
        assert k.group and k.summary
        assert any(s.required for s in k.slots) or k.id in ("op", "tran")
        for p in k.params:
            assert p.default != ""
            if p.choices:
                assert p.default in p.choices


def test_generated_request_validates_as_sim_run() -> None:
    cases = {
        "op": amp_roles(),
        "ac": amp_roles(),
        "dc": {"in": "input", "out": "output", "vdd": "supply", "vss": "ground"},
        "tran": {"in": "input", "out": "output", "vdd": "supply", "vss": "ground"},
        "inv_vtc": {"in": "input", "out": "output", "vdd": "supply", "vss": "ground"},
        "inv_tran": {"in": "input", "out": "output", "vdd": "supply", "vss": "ground"},
        "amp_open": amp_roles(),
        "mirror_iv": {"ib": "bias_i", "out": "output", "vss": "ground"},
        "comparator": {"inp": "input+", "inn": "input-", "clk": "clock", "out": "output"},
        "osc_freq": {"out": "output", "vdd": "supply", "vss": "ground", "en": "enable"},
    }
    for kind, roles in cases.items():
        res = tb.generate(kind, roles, bias={"ib": "10u"})
        req = SimRequest(netlist_path="x.sp", top="dut", **res.request)
        assert req.analyses, kind


def test_op_ties_supply_ground_bias() -> None:
    roles = {"vdd": "supply", "vss": "ground", "vb": "bias_v", "ib": "bias_i", "in": "input"}
    res = tb.generate("op", roles, {"vdd": "1.8"}, {"vb": "0.5", "ib": "20u"})
    src = sources(res)
    assert src["vdd"]["dc"] == "1.8"
    assert src["vss"]["dc"] == 0
    assert src["vb"]["dc"] == "0.5"
    assert src["in"]["dc"] == "0.6"
    cur = src["vss"]  # the current source sits between node 0 and the port
    assert cur["ref"] == "0"
    ibias = next(s for s in res.request["sources"] if s.get("kind") == "i")
    assert ibias["ref"] == "ib"
    assert ibias["node"] == "0"
    assert ibias["dc"] == "20u"
    assert res.request["analyses"] == [{"type": "op"}]


DIFF_ROLES = {
    "inp": "input+", "inn": "input-", "outp": "output", "outn": "output-",
    "vdd": "supply", "vss": "ground",
}  # fmt: skip


def elems(res: tb.TestbenchResult) -> list[tuple[str, str, str]]:
    return [(e["kind"], e["node"], e["ref"]) for e in res.request.get("elements", [])]


def test_amp_open_diff_in_single_out_with_servo() -> None:
    res = tb.generate("amp_open", amp_roles())
    src = sources(res)
    assert src["inp"]["ac"] == 1 and src["inp"]["dc"] == "0.6"
    # DC servo: a huge inductor from the output to the negative input, grounded for AC
    assert ("l", "out", "inn") in elems(res) and ("c", "inn", "0") in elems(res)
    assert "inn" not in src
    measures = {m["name"]: m["expr"] for m in res.request["measures"]}
    assert {"gain_db", "ugbw_hz", "pm_deg"} <= set(measures)
    assert "vdb(out)" in measures["gain_db"] and "vout_cm" not in measures
    assert [a["type"] for a in res.request["analyses"]] == ["op", "ac"]
    assert res.wiring.config["input"] == "differential"
    assert res.wiring.config["output"] == "single-ended"


def test_amp_open_no_feedback_splits_the_ac_drive() -> None:
    res = tb.generate("amp_open", amp_roles(), {"feedback": "none"})
    src = sources(res)
    assert src["inp"]["ac"] == 0.5 and src["inn"]["ac"] == -0.5
    assert src["inn"]["dc"] == "0.6" and not any(k == "l" for k, _, _ in elems(res))
    gain = next(m for m in res.wiring.measures if m.name == "gain_db")
    assert "v(inp) - v(inn)" in gain.what and "v(out)" in gain.what


def test_amp_open_unity_gain_buffer() -> None:
    res = tb.generate("amp_buffer", amp_roles())
    assert res.kind == "amp_buffer" and ("r", "out", "inn") in elems(res)
    names = {m["name"] for m in res.request["measures"]}
    assert {"gain_db", "bw3db_hz", "peak_db"} <= names and "pm_deg" not in names
    # the closed-loop class fixes a differential input and a single-ended output: the second
    # output leg is not used
    assert any("output-" in w for w in tb.generate("amp_buffer", DIFF_ROLES).warnings)
    with pytest.raises(tb.TestbenchError, match="needs a input"):
        tb.generate("amp_buffer", {"in": "input", "out": "output"})
    # the id of earlier versions still works, and picks the class from its feedback
    legacy = tb.generate("amp_ac", amp_roles(), {"feedback": "buffer"})
    assert legacy.kind == "amp_buffer" and tb.generate("amp_ac", amp_roles()).kind == "amp_open"
    with pytest.raises(tb.TestbenchError, match="fixes feedback"):
        tb.generate("amp_buffer", amp_roles(), {"feedback": "servo"})


def test_amp_open_differential_output() -> None:
    res = tb.generate("amp_open", DIFF_ROLES)
    fixture = (
        Path(__file__).resolve().parents[2] / "web/src/__tests__/fixtures/amp-differential.json"
    )
    assert json.loads(fixture.read_text()) == res.request
    SimRequest.model_validate({"netlist_path": "amp.sp", "top": "amp", **res.request})
    assert res.wiring.config["output"] == "differential"
    assert ("e", "tb_od", "0") in elems(res)
    measures = {m["name"]: m for m in res.request["measures"]}
    assert "vdb(tb_od)" in measures["gain_db"]["expr"]
    assert measures["vout_cm"] == {
        "name": "vout_cm", "analysis": "dc", "expr": "FIND v(tb_oc) AT=0.6",
    }  # fmt: skip
    assert [a["type"] for a in res.request["analyses"]] == ["op", "dc", "ac"]
    # one required role per leg
    with pytest.raises(tb.TestbenchError, match="output -"):
        tb.generate("amp_open", {**DIFF_ROLES, "outn": "none"}, {"output": "differential"})


def test_amp_open_single_ended_input_servo_couples_the_source() -> None:
    roles = {"in": "input", "out": "output", "vdd": "supply", "vss": "ground"}
    res = tb.generate("amp_open", roles)
    assert res.wiring.config["input"] == "single-ended"
    src = sources(res)
    assert "in" not in src and src["tb_acin"]["ac"] == 1 and src["tb_acin"]["dc"] == 0
    assert ("c", "tb_acin", "in") in elems(res) and ("l", "out", "in") in elems(res)
    # a lone positive leg is the single-ended input
    again = tb.generate("amp_open", {**roles, "in": "input+"}, {"input": "single-ended"})
    assert ("l", "out", "in") in elems(again)
    # explicit differential with a missing negative leg is an error
    with pytest.raises(tb.TestbenchError, match="input \\+ port"):
        tb.generate("amp_open", roles, {"input": "differential"})


def test_amp_open_loads() -> None:
    both = tb.generate("amp_open", amp_roles(), {"load": "R and C", "rload": "10k"})
    kinds = {(k, n) for k, n, _ in elems(both)}
    assert ("c", "out") in kinds and ("r", "out") in kinds
    only_r = tb.generate("amp_open", amp_roles(), {"load": "R"})
    assert ("c", "out") not in {(k, n) for k, n, _ in elems(only_r)}
    assert (
        next(e for e in only_r.request["elements"] if e["kind"] == "r" and e["node"] == "out")[
            "value"
        ]
        == "100k"
    )


def test_amp_open_cmrr_and_psrr() -> None:
    res = tb.generate("amp_open", amp_roles(), {"cmrr": "yes", "psrr": "yes"})
    src = sources(res)
    assert src["tb_cm"]["ac"] == 0 and src["vdd"]["ac"] == 0
    assert src["inp"]["ref"] == "tb_cm"  # input legs ride on the common-mode node
    assert "control" not in res.request  # no simulator control program: structured variants
    variants = {v["name"]: v for v in res.request["variants"]}
    assert list(variants) == ["cmrr", "psrr"]
    # every AC drive of the bench is listed: only the one under test is on (1), the rest off (0)
    ov = {o["source"]: o["ac"] for o in variants["cmrr"]["overrides"]}
    assert ov == {"tb_cm": 1, "tb_inp": 0, "tb_vdd": 0}
    ov = {o["source"]: o["ac"] for o in variants["psrr"]["overrides"]}
    assert ov == {"tb_cm": 0, "tb_inp": 0, "tb_vdd": 1}
    assert variants["cmrr"]["analyses"] == [res.request["analyses"][-1]]  # the gain run's sweep
    measures = {m["name"]: m for m in res.request["measures"]}
    assert measures["cm_gain_db"]["variant"] == "cmrr"
    assert measures["ps_gain_db"]["variant"] == "psrr"
    assert measures["cmrr_db"]["expr"] == "PARAM='gain_db-cm_gain_db'"
    assert "variant" not in measures["cmrr_db"] and "variant" not in measures["gain_db"]
    plain = tb.generate("amp_open", amp_roles())
    assert "variants" not in plain.request and "control" not in plain.request
    with pytest.raises(tb.TestbenchError, match="CMRR needs a differential input"):
        tb.generate("amp_open", {"in": "input", "out": "output"}, {"cmrr": "yes"})
    with pytest.raises(tb.TestbenchError, match="PSRR needs a supply"):
        tb.generate(
            "amp_open", {"inp": "input+", "inn": "input-", "out": "output"}, {"psrr": "yes"}
        )


def test_amp_slots_and_metrics_follow_the_configuration() -> None:
    kind = tb.get_kind("amp_open")
    se = {"input": "single-ended", "output": "single-ended"}
    diff = {"input": "differential", "output": "differential"}
    assert {s.id for s in tb.active_slots(kind, se)} >= {"in_se", "out_p"}
    assert "in_p" not in {s.id for s in tb.active_slots(kind, se)}
    assert {"in_p", "in_n", "out_n"} <= {s.id for s in tb.active_slots(kind, diff)}
    assert "in_se" not in {s.id for s in tb.active_slots(kind, diff)}
    metrics = {m.name for m in kind.metrics if tb.active(m.when, {**diff, "feedback": "servo"})}
    assert "vout_cm" in metrics and "bw3db_hz" not in metrics


def test_guess_config_from_roles() -> None:
    assert tb.guess_config("amp_open", {"inp": "input+", "inn": "input-", "o": "output"}) == {
        "input": "differential", "output": "single-ended",
    }  # fmt: skip
    assert tb.guess_config("amp_open", {"in": "input", "o": "output", "on": "output-"}) == {
        "input": "single-ended", "output": "differential",
    }  # fmt: skip
    assert tb.guess_config("inv_vtc", {"in": "input"}) == {}


def test_wiring_describes_ports_parts_and_measures() -> None:
    res = tb.generate("amp_open", amp_roles(), {"feedback": "none", "cload": "1p"})
    w = res.wiring
    assert {(p.port, p.side) for p in w.pins} >= {("inp", "left"), ("out", "right"), ("vdd", "top")}
    parts = {p.name: p for p in w.parts}
    assert parts["tb_inp"].label == "0.6 V dc, ac +0.5 V" and parts["tb_inn"].a == "inn"
    assert parts["tb_load_out"].label == "C 1p"
    assert all(m.what for m in w.measures if m.name in ("gain_db", "ugbw_hz", "pm_deg"))
    for kind in ("inv_vtc", "inv_tran", "mirror_iv", "comparator", "osc_freq", "tran", "ac"):
        roles = {
            "a": "input+", "b": "input-", "c": "input", "o": "output", "k": "clock",
            "v": "supply", "g": "ground", "e": "enable", "i": "bias_i",
        }  # fmt: skip
        spec = tb.get_kind(kind)
        use = {
            port: role for port, role in roles.items()
            if any(role in s.roles for s in spec.slots) and role != "input"
        }  # fmt: skip
        if not any(r in use.values() for r in ("input", "input+")) and kind not in (
            "mirror_iv",
            "osc_freq",
        ):
            use["c"] = "input"
        if "input+" in use.values() and "input" in use.values():
            use.pop("c")
        out = tb.generate(
            kind, use, {"inverting": "inverting"} if kind == "inv_tran" else {}, {"i": "1u"}
        )
        assert out.wiring.parts and out.wiring.pins, kind
        if out.request.get("measures"):
            assert all(m.what or m.name.startswith("ph_") for m in out.wiring.measures), kind


def test_inverter_kinds() -> None:
    roles = {"in": "input", "out": "output", "vdd": "supply", "vss": "ground"}
    vtc = tb.generate("inv_vtc", roles, {"vdd": "1.8"})
    dc = vtc.request["analyses"][0]
    assert dc["type"] == "dc" and dc["source"] == "tb_in" and dc["stop"] == "1.8"
    assert {m["name"] for m in vtc.request["measures"]} == {"vsw", "voh", "vol"}
    assert (
        "WHEN v(out)=0.9" in next(m for m in vtc.request["measures"] if m["name"] == "vsw")["expr"]
    )

    sw = tb.generate("inv_tran", roles, {"cload": "10f"})
    assert sw.request["elements"] == [
        {"kind": "c", "name": "tb_load", "node": "out", "ref": "0", "value": "10f"}
    ]
    measures = {m["name"]: m["expr"] for m in sw.request["measures"]}
    assert "RISE=1 TARG v(out) VAL=0.6 FALL=1" in measures["tpd_hl"]
    assert "pulse(" in sources(sw)["in"]["wave"]

    noninv = tb.generate("inv_tran", roles, {"inverting": "non-inverting"})
    m2 = {m["name"]: m["expr"] for m in noninv.request["measures"]}
    assert "FALL=1 TARG v(out) VAL=0.6 FALL=1" in m2["tpd_hl"]


def test_mirror_comparator_oscillator() -> None:
    mir = tb.generate(
        "mirror_iv", {"ib": "bias_i", "out": "output", "vss": "ground"}, bias={"ib": 1e-5}
    )
    assert mir.request["analyses"][0]["source"] == "tb_out"
    assert "i(vtb_out)" in mir.request["save"]
    cmp_ = tb.generate(
        "comparator", {"inp": "input+", "inn": "input-", "clk": "clock", "out": "output"}
    )
    s = sources(cmp_)
    assert s["clk"]["wave"].startswith("pulse(")
    assert s["inp"]["dc"] == "0.605" and s["inn"]["dc"] == "0.595"
    assert any(m["name"] == "tdec" for m in cmp_.request["measures"])
    osc = tb.generate("osc_freq", {"out": "output", "vdd": "supply", "en": "enable"})
    assert sources(osc)["en"]["wave"].startswith("pulse(0 1.2")  # enable is pulsed, not tied
    assert [m["name"] for m in osc.request["measures"]] == ["period_s", "freq_hz"]
    no_en = tb.generate("osc_freq", {"out": "output", "vdd": "supply"})
    assert any("enable" in w for w in no_en.warnings)


# ---------------------------------------------------------------- errors


def test_missing_required_role_is_clear() -> None:
    with pytest.raises(tb.TestbenchError, match=r"needs a output port.*'output'"):
        tb.generate("amp_open", {"inp": "input+", "vdd": "supply"})
    with pytest.raises(tb.TestbenchError, match="needs a input port"):
        tb.generate("inv_vtc", {"out": "output", "vdd": "supply"})


def test_duplicate_role_and_bad_values() -> None:
    with pytest.raises(tb.TestbenchError, match="2 ports have the role 'output'"):
        tb.generate("amp_open", {"inp": "input+", "a": "output", "b": "output"})
    with pytest.raises(tb.TestbenchError, match="both 'input' and 'input\\+'"):
        tb.generate("ac", {"a": "input", "b": "input+"})
    with pytest.raises(tb.TestbenchError, match="give it a value"):
        tb.generate("op", {"vb": "bias_v"})
    with pytest.raises(tb.TestbenchError, match="not a number"):
        tb.generate("op", {"vdd": "supply"}, {"vdd": "lots"})
    with pytest.raises(tb.TestbenchError, match="no parameter 'nope'"):
        tb.generate("op", {}, {"nope": 1})
    with pytest.raises(tb.TestbenchError, match="not one of"):
        tb.generate("inv_tran", {"in": "input", "out": "output"}, {"inverting": "maybe"})
    with pytest.raises(tb.TestbenchError, match="unknown testbench kind"):
        tb.generate("nope", {})


def test_unused_roles_and_open_ports_warn() -> None:
    res = tb.generate("inv_vtc", {"in": "input", "out": "output", "vdd": "supply", "q": "none"})
    assert any("'q' has no role" in w for w in res.warnings)
    res = tb.generate("inv_vtc", {"in": "input", "out": "output", "vdd": "supply", "c": "clock"})
    assert any("'clock'" in w and "not used" in w for w in res.warnings)


def test_spice_numbers() -> None:
    assert tb.to_float("100f") == pytest.approx(1e-13)
    assert tb.to_float("10meg") == 1e7
    assert tb.to_float("2m") == 2e-3
    assert tb.to_float(3) == 3.0


# ---------------------------------------------------------------- deck cards


def test_current_source_and_elements_reach_the_deck() -> None:
    from aicdo.backends.ngspice.deck import build_deck

    res = tb.generate(
        "mirror_iv", {"ib": "bias_i", "out": "output", "vss": "ground"}, bias={"ib": "10u"}
    )
    req = SimRequest(netlist_path="m.sp", top="mir", **res.request)
    text = build_deck(req, "m.sp", ["ib", "out", "vss"]).text
    assert "Itb_i_ib 0 ib dc 10u" in text
    assert "Vtb_out out 0 dc 0" in text
    amp = tb.generate("amp_open", amp_roles())
    text = build_deck(
        SimRequest(netlist_path="a.sp", top="amp", **amp.request), "a.sp", AMP_PORTS
    ).text
    assert "Ctb_load_out out 0 100f" in text and "Ltb_fb out inn 1T" in text


def test_measure_failure_does_not_replace_a_value() -> None:
    from aicdo.sim import parse_meas_log

    log = "pm_deg = 8.2e+01\nother = 1\npm_deg = failed\n"
    assert parse_meas_log(log, ["pm_deg"]) == {"pm_deg": 82.0}


# ---------------------------------------------------------------- API and CLI


@pytest.fixture
def client(tmp_path: Path, registry: BackendRegistry) -> Any:
    with TestClient(create_app(make_engine(tmp_path / "p", registry))) as c:
        yield c


def test_api_testbench_endpoints(client: TestClient) -> None:
    r = client.get("/api/v1/sim/testbenches")
    assert r.status_code == 200
    body = r.json()
    assert "amp_open" in {k["id"] for k in body["kinds"]} and "input+" in body["roles"]
    r = client.post("/api/v1/sim/roles", json={"ports": AMP_PORTS})
    assert r.json()["inp"] == "input+"
    r = client.post("/api/v1/sim/testbench", json={"kind": "amp_open", "roles": amp_roles()})
    assert r.status_code == 200
    assert {m["name"] for m in r.json()["request"]["measures"]} >= {"gain_db", "pm_deg"}
    r = client.post("/api/v1/sim/testbench", json={"kind": "amp_open", "roles": {"inp": "input+"}})
    assert r.status_code == 422 and "needs a output port" in r.json()["detail"]


def test_api_ports(client: TestClient, tmp_path: Path) -> None:
    client.post("/api/v1/designs", json={"name": "a", "top": "amp"})
    client.put(
        "/api/v1/designs/a/netlist",
        json={"text": ".subckt amp inp inn out vdd vss\n.ends\n.subckt other a b\n.ends\n"},
    )
    r = client.get("/api/v1/designs/a/sim/ports").json()
    assert r["top"] == "amp" and r["ports"] == AMP_PORTS and r["subckts"] == ["amp", "other"]
    other = tmp_path / "x.cir"
    other.write_text(".subckt solo a b\n.ends\n")
    r = client.get("/api/v1/designs/a/sim/ports", params={"path": str(other)}).json()
    assert r["top"] == "solo" and r["ports"] == ["a", "b"]
    assert client.get("/api/v1/designs/a/sim/ports", params={"path": "/nope"}).status_code == 422


def test_cli_sim_show(
    tmp_path: Path, registry: BackendRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "aicdo.toml").write_text('pdk = "ihp-sg13g2"\n')
    monkeypatch.setattr(runtime, "make_engine", lambda r: Engine(Project.load(r), registry))
    monkeypatch.delenv("AICDO_SERVER", raising=False)
    net = tmp_path / "amp.sp"
    net.write_text(".subckt amp p n o vdd vss\n.ends\n")
    base = [
        "--project",
        str(root),
        "sim",
        "--netlist",
        str(net),
        "--top",
        "amp",
        "-t",
        "amp_open",
        "--show",
    ]
    runner = CliRunner()
    bad = runner.invoke(cli_app, base)
    assert bad.exit_code == 1 and "needs a" in bad.output
    ok = runner.invoke(
        cli_app, [*base, "--role", "p=input+", "--role", "n=input-", "--role", "o=output"]
    )
    assert ok.exit_code == 0, ok.output
    assert '"gain_db"' in ok.output and '"top": "amp"' in ok.output
    # a bias port takes its mode from the value, and targets travel with the request
    net.write_text(".subckt amp p n o vdd vss ib\n.ends\n")
    full = runner.invoke(
        cli_app,
        [*base, "--role", "p=input+", "--role", "n=input-", "--role", "o=output"]
        + ["--bias", "ib=i:10u", "--target", "gain_db=>=20"],
    )
    assert full.exit_code == 0, full.output
    assert '"kind": "i"' in full.output and '"gain_db": ">=20"' in full.output
    bad_target = runner.invoke(
        cli_app, [*base, "--role", "p=input+", "--role", "n=input-", "--role", "o=output"]
        + ["--bias", "ib=i:10u", "--target", "gain_db=lots"],
    )  # fmt: skip
    assert bad_target.exit_code == 1 and "target" in bad_target.output


# ---------------------------------------------------------------- layout source chain


def test_chain_helpers() -> None:
    assert extracted_netlist({"artifacts": [{"kind": "lvs_report", "path": "a"}]}) is None
    assert extracted_netlist({"artifacts": [{"kind": "spice", "path": "/x/e.cir"}]}) == "/x/e.cir"
    text = ".subckt inv a b\n.ends\n.subckt other a\n.ends\n"
    assert extracted_top(text, "INV", None) == "inv"
    assert extracted_top(text, "gone", "other") == "other"
    assert extracted_top(text, "gone", None) is None
    assert extracted_top(".subckt only a\n.ends\n", None, None) == "only"
    assert merge_options({"options": {"a": 1}}, {"b": 2}) == {"options": {"a": 1, "b": 2}}
    feat = {"devices": {"layout_only": True}}
    assert session_options(feat, "devices") == {"layout_only": True}
    assert session_options(feat, "parasitics") is None
    assert session_options(True, "devices") is None


NETLIST = ".subckt inv in out vdd vss\n.ends\n"


class SessionSim(FakeBackend):
    """A backend that owns a canvas and simulates it after its own extraction."""

    name = "canvasim"

    def capabilities(self) -> dict[str, Any]:
        caps = super().capabilities()
        caps["sim.run"].features["post_layout_options"] = {
            "devices": {"layout_only": True, "parasitics": "off"}
        }
        caps["verify.lvs"].features.pop("extracts_netlist")
        return caps


def make(tmp_path: Path) -> Engine:
    reg = BackendRegistry(discover=False)
    reg.register(CoreBackend)
    reg.register(FakeBackend)
    reg.register(SessionSim)
    return make_engine(tmp_path / "p", reg)


async def design_with_layout(eng: Engine) -> str:
    eng.designs.create("inv", pdk="p", top="inv", netlist_text=NETLIST)
    job = await eng.flow.run_stage("inv", "cell", backend="fake")
    await eng.jobs.wait(job.id)
    return job.id


async def test_sources_choices(tmp_path: Path) -> None:
    eng = make(tmp_path)
    cell_job = await design_with_layout(eng)
    src = await sim_sources(eng, eng.designs.get("inv"), cell_job)
    by = {c.mode: c for c in src.choices}
    assert by["devices"].ok and [b.backend for b in by["devices"].backends] == ["fake"]
    assert not by["parasitics"].ok and "verify.pex" in by["parasitics"].reason
    # no layout at all: every choice is greyed out with the reason
    eng.designs.create("empty", pdk="p", netlist_text=NETLIST)
    none = await sim_sources(eng, eng.designs.get("empty"))
    assert not any(c.ok for c in none.choices) and "no layout" in none.choices[0].reason
    with pytest.raises(StageError, match="unknown job"):
        source_ref(eng, eng.designs.get("inv"), "nope")


async def test_session_layout_uses_the_owners_post_layout(tmp_path: Path) -> None:
    eng = make(tmp_path)
    await design_with_layout(eng)

    def mark(d: Any) -> None:
        d.layout = LayoutRef(kind="session", canvas="cv", backend="canvasim", cell="inv")

    await eng.designs.update("inv", mark)
    src = await sim_sources(eng, eng.designs.get("inv"))
    devices = next(c for c in src.choices if c.mode == "devices")
    assert devices.ok
    owner = next(b for b in devices.backends if b.backend == "canvasim")
    assert owner.via == "session"
    # parasitics: the owner declares no mapping for it, and nothing else extracts them
    assert not next(c for c in src.choices if c.mode == "parasitics").ok


async def test_chain_extracts_then_simulates(tmp_path: Path) -> None:
    eng = make(tmp_path)
    cell_job = await design_with_layout(eng)
    params: dict[str, Any] = {"analyses": [{"type": "op"}]}
    job = await eng.flow.run_stage("inv", "placing", backend="fake")
    await eng.jobs.wait(job.id)
    parent = await run_layout_sim(
        eng, "inv", SimLayoutBody(job=cell_job, mode="devices", backend="fake", params=params)
    )
    done = await eng.jobs.wait(parent.id)
    assert done.state == JobState.SUCCEEDED, done.result
    result = done.result or {}
    assert result["ok"] and result["stages"][0]["state"] == "succeeded"
    ext = result["artifacts"][0]
    assert ext["kind"] == "spice" and Path(ext["path"]).is_file()
    # the jobs: an extraction (verify.lvs) and the simulation, both children of the chain
    ops = [j.op for j in eng.jobs.list() if j.op in ("verify.lvs", "sim.run")]
    assert sorted(ops) == ["sim.run", "verify.lvs"]
    sim_job = next(j for j in eng.jobs.list() if j.op == "sim.run")
    assert sim_job.request["netlist_path"] == ext["path"]  # simulated the extracted netlist
    assert sim_job.request["top"] == "inv"
    assert eng.designs.get("inv").stage("simulation").status == "done"


async def test_chain_refuses_what_is_not_possible(tmp_path: Path) -> None:
    eng = make(tmp_path)
    cell_job = await design_with_layout(eng)
    with pytest.raises(StageError, match="With parasitics"):
        await run_layout_sim(eng, "inv", SimLayoutBody(job=cell_job, mode="parasitics"))
    with pytest.raises(StageError, match="extraction by core is not possible"):
        await run_layout_sim(eng, "inv", SimLayoutBody(job=cell_job, extract_backend="core"))


def test_extracted_cards_become_x_calls() -> None:
    from aicdo.ir.netlist_convert import from_lvs_cards
    from aicdo.pdks import load_pdk

    cards = load_pdk("ihp-sg13g2").device_cards
    text = (
        ".SUBCKT inv in out vdd vss\n"
        "M$1 vss in out vss sg13_lv_nmos L=0.13u W=1u AS=0.34p\n"
        "+ PD=2.68u rfmode=0\n"
        "R1 a b 1k\n"
        ".ENDS inv\n"
    )
    out, count = from_lvs_cards(text, cards)
    assert count == 1
    assert "XM_1 vss in out vss sg13_lv_nmos L=0.13u W=1u AS=0.34p PD=2.68u rfmode=0" in out
    assert "R1 a b 1k" in out
    assert from_lvs_cards("R1 a b 1k\n", cards) == ("R1 a b 1k\n", 0)


def test_capability_features_name_the_extractors() -> None:
    from aicdo.backends.aicl import AiclBackend
    from aicdo.backends.klayout import KLayoutBackend

    assert KLayoutBackend().capabilities()["verify.lvs"].features["extracts_netlist"] is True
    feature = AiclBackend().capabilities()["sim.run"].features["post_layout_options"]
    assert session_options(feature, "devices") == {"layout_only": True, "parasitics": "off"}
    assert session_options(feature, "parasitics") == {"layout_only": True, "parasitics": "on"}


# ---------------------------------------------------------------- classes, roles, targets


def test_classes_are_grouped_with_roles_params_and_metrics() -> None:
    groups: list[str] = []
    for k in tb.kinds():
        if not groups or groups[-1] != k.group:
            groups.append(k.group)
    assert groups == [
        "Amplifier",
        "Inverter / logic",
        "Current mirror / bias",
        "Comparator",
        "Oscillator",
        "Generic",
    ]
    ids = {k.id for k in tb.kinds()}
    assert ids >= {"amp_open", "amp_buffer", "inv_vtc", "inv_tran", "mirror_iv", "comparator"}
    assert ids >= {"osc_freq", "op", "dc", "ac", "tran"} and "amp_ac" not in ids
    for k in tb.kinds():
        assert k.summary and k.slots and k.params
        assert all(p.default != "" for p in k.params)
        reported = [m for m in k.metrics if not m.when]
        assert reported or k.id in ("op", "dc", "ac", "tran", "amp_buffer")


def test_amp_classes_split_open_and_closed_loop() -> None:
    open_loop, closed = tb.get_kind("amp_open"), tb.get_kind("amp_buffer")
    assert [p.choices for p in open_loop.params if p.name == "feedback"] == [["servo", "none"]]
    assert closed.preset["feedback"] == "buffer"
    assert not {"feedback", "cmrr"} & {p.name for p in closed.params}
    names = {m.name for m in closed.metrics}
    assert "bw3db_hz" in names and "pm_deg" not in names
    assert "bw3db_hz" not in {m.name for m in open_loop.metrics}
    # the preset counts as set for every condition: a closed-loop run measures the buffer
    res = tb.generate("amp_buffer", amp_roles())
    assert {"gain_db", "bw3db_hz", "peak_db"} <= {m["name"] for m in res.request["measures"]}
    assert res.request["testbench"]["kind"] == "amp_buffer"


def test_bias_mode_is_part_of_the_role_or_the_value() -> None:
    roles = {"ib": "bias", "vb": "bias_v", "x": "none", "o": "output"}
    r, b = tb.apply_bias_modes(roles, {"ib": "i:10u", "vb": "0.6", "x": "V: 0.3"})
    assert r == {"ib": "bias_i", "vb": "bias_v", "x": "bias_v", "o": "output"}
    assert b == {"ib": "10u", "vb": "0.6", "x": "0.3"}
    res = tb.generate("mirror_iv", {"ib": "bias", "o": "output"}, bias={"ib": "i:5u"})
    current = next(x for x in res.request["sources"] if x["name"] == "tb_i_ib")
    assert current["kind"] == "i" and current["dc"] == "5u"


def test_roles_are_guessed_from_port_names() -> None:
    roles = tb.guess_roles(["VDD", "vss", "inp", "inn", "vout", "vbias", "ibias", "clk", "en", "x"])
    assert roles == {
        "VDD": "supply",
        "vss": "ground",
        "inp": "input+",
        "inn": "input-",
        "vout": "output",
        "vbias": "bias_v",
        "ibias": "bias_i",
        "clk": "clock",
        "en": "enable",
        "x": "none",
    }
    # a lone "in" next to a differential pair is not a third input
    assert tb.guess_roles(["inp", "inn", "in"])["in"] == "none"


@pytest.mark.parametrize(
    ("value", "spec", "expect"),
    [
        (42.0, ">=40", True),
        (38.0, ">=40", False),
        (5e-10, "<1n", True),
        (2e-9, "<1n", False),
        (25.0, "20..30", True),
        (31.0, "20..30", False),
        (-0.5, "-1..0", True),
        (1.2, "1.2", True),
        (1.5, "1.2", False),
        (42.0, "", None),
        ("failed", ">=1", None),
    ],
)
def test_check_target(value: float | str, spec: str, expect: bool | None) -> None:
    assert tb.check_target(value, spec) is expect


def test_check_target_rejects_a_malformed_spec() -> None:
    with pytest.raises(tb.TestbenchError, match="target"):
        tb.check_target(1.0, "lots")


def test_readiness_reports_the_default_overlay_root(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    root = home / "Workspace/tools/vacask/pdks/ihp-sg13g2/r1/ihp-sg13g2"
    desc = load_pdk("ihp-sg13g2")
    setup = desc.sim_setup("vacask")
    assert setup is not None
    for rel in [lib.file for lib in setup.libs] + setup.includes:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("* x\n")
    client.post("/api/v1/designs", json={"name": "a", "pdk": "ihp-sg13g2"})
    body = client.get("/api/v1/designs/a/sim/readiness").json()
    assert "vacask, models from default location" in body["models"]["detail"]


def test_readiness_endpoint(client: TestClient) -> None:
    client.post("/api/v1/designs", json={"name": "a", "pdk": "ihp-sg13g2"})
    r = client.get("/api/v1/designs/a/sim/readiness")
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) >= {"simulator", "models", "extraction", "corners"}
    for key in ("simulator", "models", "extraction"):
        assert isinstance(body[key]["ok"], bool) and body[key]["label"]
