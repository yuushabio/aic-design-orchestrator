"""Extra ports of a testbench: sources and loads on ports or internal nets, beyond the roles."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from aicdo.api import create_app
from aicdo.backends.registry import BackendRegistry
from aicdo.cli import runtime
from aicdo.cli.main import app as cli_app
from aicdo.core.engine import Engine, _expose_request
from aicdo.core.project import Project
from aicdo.ops.catalogue import SimRequest
from aicdo.sim import testbench as tb
from aicdo.sim.deck import expose_nets, internal_nets
from tests.conftest import make_engine

PORTS = ["inp", "inn", "out", "vdd", "vss", "vb"]
NETS = ["tail", "x1"]


def roles(**over: str) -> dict[str, str]:
    return {**tb.guess_roles(PORTS), "vb": "none", **over}


def gen(extra: list[dict[str, Any]], r: dict[str, str] | None = None, **kw: Any) -> Any:
    return tb.generate("amp_open", r or roles(), extra=extra, nets=NETS, **kw)


def test_current_source_bias_on_a_free_port() -> None:
    res = gen([{"node": "vb", "kind": "i", "dc": "10u"}])
    cur = next(s for s in res.request["sources"] if s.get("kind") == "i")
    # the current flows from the reference (ground) into the node
    assert (cur["node"], cur["ref"], cur["dc"]) == ("0", "vb", "10u")
    assert res.request["testbench"]["extra"] == [
        {"node": "vb", "kind": "i", "ref": "0", "name": "", "dc": "10u"}
    ]
    assert "expose" not in res.request
    assert not any("vb" in w and "no role" in w for w in res.warnings)
    assert any(p.a == "0" and p.b == "vb" and "extra" in p.note for p in res.wiring.parts)
    assert any(p.port == "vb" and p.role == "extra" for p in res.wiring.pins)


def test_voltage_source_with_dc_ac_and_wave_on_a_reference_node() -> None:
    res = gen(
        [{"node": "vb", "kind": "v", "dc": 0.6, "ac": 1, "wave": "sin(0.6 0.1 1meg)", "ref": "vss"}]
    )
    src = next(s for s in res.request["sources"] if s["node"] == "vb")
    assert (src["dc"], src["ac"], src["wave"], src["ref"]) == (0.6, 1, "sin(0.6 0.1 1meg)", "vss")


def test_loads_on_a_port_and_an_internal_net() -> None:
    res = gen(
        [
            {"node": "out", "kind": "c", "value": "1p"},
            {"node": "tail", "kind": "r", "value": "10k", "ref": "vss"},
            {"node": "x1", "kind": "l", "value": "1n", "name": "lx"},
        ]
    )
    els = {e["name"]: e for e in res.request["elements"]}
    assert els["tb_x_out_c"]["value"] == "1p" and els["tb_x_out_c"]["ref"] == "0"
    assert els["tb_x_tail_r"]["ref"] == "vss" and els["lx"]["node"] == "x1"
    # the internal nets are asked to be exposed as ports of the top subcircuit
    assert res.request["expose"] == ["tail", "x1"]
    pins = {p.port: p for p in res.wiring.pins}
    assert pins["tail"].role == "net" and pins["out"].role == "output"


def test_loads_never_clash_with_role_sources() -> None:
    res = gen([{"node": "vdd", "kind": "c", "value": "1p"}])
    assert any(e["node"] == "vdd" for e in res.request["elements"])


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"node": "vdd", "kind": "v", "dc": 1}, "already driven by its role 'supply'"),
        ({"node": "inp", "kind": "i", "dc": "1u"}, "already driven by its role"),
        ({"node": "vss", "kind": "v", "dc": 0}, "already driven"),
        ({"node": "nope", "kind": "c", "value": "1p"}, "unknown node 'nope'"),
        ({"node": "vb", "kind": "c", "value": "1p", "ref": "nope"}, "unknown node 'nope'"),
        ({"node": "0", "kind": "v", "dc": 1}, "ground"),
        ({"node": "vb", "kind": "v"}, "give a DC value"),
        ({"node": "vb", "kind": "v", "dc": "abc"}, "dc of"),
        ({"node": "vb", "kind": "v", "wave": "square(1 2)"}, "waveform"),
        ({"node": "vb", "kind": "c"}, "give a value"),
        ({"node": "vb", "kind": "r", "value": "-1"}, "positive"),
        ({"node": "vb", "kind": "c", "value": "1p", "dc": 1}, "takes a value only"),
        ({"node": "vb", "kind": "c", "value": "1p", "ref": "vb"}, "both 'vb'"),
        ({"node": "vb", "kind": "r", "value": "1k", "name": "1bad"}, "must be letters"),
    ],
)
def test_clashes_and_bad_values_are_errors(extra: dict[str, Any], message: str) -> None:
    with pytest.raises(tb.TestbenchError, match=message):
        gen([extra])


def test_duplicate_names_and_second_voltage_source() -> None:
    twice = [
        {"node": "vb", "kind": "r", "value": "1k", "name": "rx"},
        {"node": "out", "kind": "r", "value": "1k", "name": "RX"},
    ]
    with pytest.raises(tb.TestbenchError, match="used twice"):
        gen(twice)
    with pytest.raises(tb.TestbenchError, match="already used by the bench"):
        gen([{"node": "vb", "kind": "r", "value": "1k", "name": "tb_load_out"}])
    with pytest.raises(tb.TestbenchError, match="already has an extra voltage source"):
        gen([{"node": "vb", "kind": "v", "dc": 1}, {"node": "vb", "kind": "v", "dc": 2}])


def test_a_role_source_on_the_node_clashes_even_when_the_role_is_bias() -> None:
    with pytest.raises(tb.TestbenchError, match="already driven by its role 'bias_v'"):
        gen([{"node": "vb", "kind": "i", "dc": "1u"}], roles(vb="bias_v"), bias={"vb": "0.6"})


def test_internal_net_needs_the_net_list() -> None:
    with pytest.raises(tb.TestbenchError, match="unknown node 'tail'"):
        tb.generate("amp_open", roles(), extra=[{"node": "tail", "kind": "c", "value": "1p"}])


def test_parse_extra_syntax() -> None:
    x = tb.parse_extra("vbn:v:dc=0.6")
    assert (x.node, x.kind, x.dc) == ("vbn", "v", "0.6")
    assert tb.parse_extra("out:c:1p").value == "1p"
    i = tb.parse_extra("vb:i:10u")
    assert (i.kind, i.dc) == ("i", "10u")
    full = tb.parse_extra("in:v:dc=0.9,ac=1,pulse(0.8 1 0 1n 1n 5n 10n),ref=vss,name=vstim")
    assert (full.dc, full.ac, full.ref, full.name) == ("0.9", "1", "vss", "vstim")
    assert full.wave == "pulse(0.8 1 0 1n 1n 5n 10n)"
    assert tb.parse_extra("out:r:10k,ref=vss").ref == "vss"
    for bad in ("out", "out:x:1", "out:c:", "out:c:1p,2p"):
        with pytest.raises(tb.TestbenchError, match="--extra"):
            tb.parse_extra(bad)


def test_internal_nets_and_expose() -> None:
    text = ".subckt amp a b o vdd vss\nM1 tail a x1 vss nmos\nM2 o b tail vss nmos\n+ w=1u\n.ends\n"
    assert internal_nets(text, "amp") == ["tail", "x1"]
    out = expose_nets(text, "amp", ["tail", "a"])
    assert out.splitlines()[0] == ".subckt amp a b o vdd vss tail"
    assert out.splitlines()[1] == "M1 tail a x1 vss nmos"
    par = expose_nets(".subckt amp a o w=1u\nM1 a o n x nmos\n.ends\n", "amp", ["n"])
    assert par.splitlines()[0] == ".subckt amp a o n w=1u"
    with pytest.raises(ValueError, match="no .subckt"):
        expose_nets(text, "other", ["tail"])


def test_engine_exposes_nets_in_a_copy_of_the_netlist(tmp_path: Path) -> None:
    net = tmp_path / "amp.sp"
    net.write_text(".subckt amp a o\nM1 o a tail vss nmos\n.ends\n")
    req = SimRequest(netlist_path=str(net), top="amp", expose=["tail"])
    run = tmp_path / "run"
    run.mkdir()
    out = _expose_request(req, run, tmp_path)
    assert isinstance(out, SimRequest) and out.expose == []
    assert Path(out.netlist_path).read_text().startswith(".subckt amp a o tail")
    assert net.read_text().startswith(".subckt amp a o\n")  # the original is untouched
    plain = SimRequest(netlist_path=str(net), top="amp")
    assert _expose_request(plain, run, tmp_path) is plain


def test_generated_request_with_extras_validates() -> None:
    res = gen(
        [{"node": "tail", "kind": "i", "dc": "5u"}, {"node": "out", "kind": "c", "value": "1p"}]
    )
    SimRequest(netlist_path="x.sp", top="amp", **res.request)


# ---------------------------------------------------------------- API and CLI


@pytest.fixture
def client(tmp_path: Path, registry: BackendRegistry) -> Any:
    with TestClient(create_app(make_engine(tmp_path / "p", registry))) as c:
        yield c


def test_api_testbench_with_extra_and_ports_nets(client: TestClient) -> None:
    client.post("/api/v1/designs", json={"name": "a", "top": "amp"})
    client.put(
        "/api/v1/designs/a/netlist",
        json={"text": ".subckt amp inp inn out vdd vss vb\nM1 out inp tail vss nmos\n.ends\n"},
    )
    ports = client.get("/api/v1/designs/a/sim/ports").json()
    assert ports["nets"] == ["tail"]
    body = {
        "kind": "amp_open",
        "roles": roles(),
        "extra": [{"node": "tail", "kind": "c", "value": "1p"}],
        "nets": ports["nets"],
    }
    r = client.post("/api/v1/sim/testbench", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["request"]["expose"] == ["tail"]
    r = client.post("/api/v1/sim/testbench", json={**body, "nets": []})
    assert r.status_code == 422 and "unknown node 'tail'" in r.json()["detail"]
    clash = {**body, "extra": [{"node": "vdd", "kind": "v", "dc": 1}]}
    r = client.post("/api/v1/sim/testbench", json=clash)
    assert r.status_code == 422 and "already driven" in r.json()["detail"]


def test_cli_sim_extra(
    tmp_path: Path, registry: BackendRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "aicdo.toml").write_text('pdk = "ihp-sg13g2"\n')
    monkeypatch.setattr(runtime, "make_engine", lambda r: Engine(Project.load(r), registry))
    monkeypatch.delenv("AICDO_SERVER", raising=False)
    net = tmp_path / "amp.sp"
    net.write_text(".subckt amp p n o vdd vss vb\nM1 o p tail vss nmos\n.ends\n")
    base = ["--project", str(root), "sim", "--netlist", str(net), "--top", "amp", "-t", "amp_open"]
    base += ["--show", "--role", "p=input+", "--role", "n=input-", "--role", "o=output"]
    base += ["--role", "vb=none"]
    runner = CliRunner()
    ok = runner.invoke(cli_app, [*base, "--extra", "vb:i:dc=10u", "--extra", "tail:c:1p"])
    assert ok.exit_code == 0, ok.output
    assert '"extra"' in ok.output and '"expose"' in ok.output and '"tail"' in ok.output
    bad = runner.invoke(cli_app, [*base, "--extra", "vdd:v:dc=1"])
    assert bad.exit_code == 1 and "already driven" in bad.output
    syntax = runner.invoke(cli_app, [*base, "--extra", "oops"])
    assert syntax.exit_code == 1 and "NODE:KIND:SPEC" in syntax.output
