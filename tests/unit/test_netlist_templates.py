"""The netlist template catalogue, its API and CLI, and splitting a subcircuit off a design."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from aicdo.api import create_app
from aicdo.backends.core import CoreBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.cli.main import app as cli_app
from aicdo.ir.netlist import check_spice, parse_spice
from aicdo.pdks import load_pdk
from aicdo.pdks.names import detect_pdk
from aicdo.templates import (
    UnknownTemplate,
    UnsupportedPdk,
    extract_subckt,
    get_template,
    list_templates,
    render_template,
    subckt_ports,
    supported_pdks,
)
from tests.conftest import make_engine

V1 = "/api/v1"
IDS = [t.id for t in list_templates()]
PDKS = ["ihp-sg13g2", "sky130A"]
#: the BAG inv_analog cell's pins (its gen.yaml), which the inv subcircuit must match
BAG_INV_PORTS = ["in", "out", "VDD", "VSS"]


def test_catalogue_contents() -> None:
    assert {
        "inverter",
        "ota_5t",
        "current_mirror_nmos",
        "diff_pair",
        "ota_two_stage",
        "comparator_strongarm",
        "inv_chain",
        "ring_oscillator",
    } <= set(IDS)
    cats = {t.category for t in list_templates()}
    assert {"amplifier", "logic", "bias", "comparator", "hierarchical"} <= cats
    assert set(PDKS) <= set(supported_pdks())
    assert [t for t in list_templates() if t.hierarchical and t.category == "hierarchical"]


@pytest.mark.parametrize("pdk", PDKS)
@pytest.mark.parametrize("tid", IDS)
def test_template_parses_and_matches_its_metadata(tid: str, pdk: str) -> None:
    t = get_template(tid)
    assert pdk in t.pdks and t.description and t.testbench and t.name
    r = render_template(tid, pdk)
    assert [d for d in check_spice(r.text) if d.severity == "error"] == []
    assert r.top == t.top and r.subckts[-1] == t.top
    assert subckt_ports(r.text, t.top) == [p.name for p in t.ports]
    assert {p.role for p in t.ports} >= {"ground"}
    assert detect_pdk(r.text) == pdk
    nl = parse_spice(r.text)
    top = next(s for s in nl.subckts if s.name == t.top)
    # every port is connected to something
    assert set(top.ports) <= {n for d in top.devices for n in d.terminals}
    # every instanced subcircuit is defined in the text
    defined = {s.name for s in nl.subckts}
    assert {
        d.model for s in nl.subckts for d in s.devices if d.model and d.kind == "X"
    } <= defined | _models(pdk)


def _models(pdk: str) -> set[str]:
    """Device model names of a PDK's profile (primitives, not subcircuits of the template)."""
    from aicdo.templates.catalogue import _profiles

    return {m.lower() for m in _profiles()[pdk]["models"].values()}


@pytest.mark.parametrize("pdk", PDKS)
def test_rendered_devices_use_the_pdk_cards(pdk: str) -> None:
    """MOS cards carry the PDK's own device cards (convert_netlist writes the same form)."""
    from aicdo.ir.netlist_convert import convert_netlist

    desc = load_pdk(pdk)
    for t in list_templates():
        r = render_template(t.id, pdk)
        res = convert_netlist(
            r.text, cards=desc.device_cards, pdk=pdk, top=t.top, keep=r.subckts[:-1]
        )
        assert res.primitives > 0
        assert not [w for w in res.warnings if "unconverted" not in w and "keep" not in w], (
            res.warnings
        )


def test_ihp_and_sky130_card_forms() -> None:
    ihp = render_template("inverter", "ihp").text
    assert "XN out in VSS VSS sg13_lv_nmos w=0.8u l=0.13u ng=2 m=1" in ihp
    sky = render_template("inverter", "sky130").text
    assert "XN out in VSS VSS sky130_fd_pr__nfet_01v8 w=0.5 l=0.15 nf=2 mult=1" in sky
    mim = render_template("ota_two_stage", "ihp").text
    assert "XC1 n2 out cap_cmim w=15u l=15u m=1" in mim
    assert (
        "sky130_fd_pr__cap_mim_m3_1 w=15 l=15 mf=1"
        in render_template("ota_two_stage", "sky130A").text
    )
    # no neutral token survives
    for tid in IDS:
        for pdk in PDKS:
            text = render_template(tid, pdk).text
            body = "\n".join(ln for ln in text.splitlines() if not ln.startswith("*"))
            assert not re.search(r"\b(nmos|pmos|mimcap|lmin)\b", body)


@pytest.mark.parametrize("pdk", PDKS)
def test_hierarchical_inverter_matches_bag_inv_analog(pdk: str) -> None:
    inv = render_template("inverter", pdk)
    assert subckt_ports(inv.text, "inv") == BAG_INV_PORTS
    for tid in ("inv_chain", "ring_oscillator"):
        r = render_template(tid, pdk)
        assert get_template(tid).uses and "inv" in r.subckts and r.subckts[-1] == tid
        sub = extract_subckt(r.text, "inv")
        ref = extract_subckt(inv.text, "inv")
        assert sub is not None and ref is not None
        # the subcircuit is the same text as the inverter template's
        assert [ln for ln in sub.splitlines() if not ln.startswith("*")] == [
            ln for ln in ref.splitlines() if not ln.startswith("*")
        ]
        assert sum(1 for d in parse_spice(r.text).subckts[-1].devices if d.model == "inv") >= 3
    ring = parse_spice(render_template("ring_oscillator", pdk).text).subckts[-1]
    assert len([d for d in ring.devices if d.kind == "X"]) % 2 == 1  # an odd ring of inversions


def test_bag_inv_analog_ports_are_still_these() -> None:
    gen = Path(__file__).parents[2] / "src/aicdo/backends/bag/generators/aicdo_bag_analog"
    text = (gen / "specs_gen/inv_analog/gen.yaml").read_text()
    assert "Pins: in, out, VDD, VSS" in text


def test_errors() -> None:
    with pytest.raises(UnknownTemplate):
        get_template("nope")
    with pytest.raises(UnsupportedPdk):
        render_template("inverter", "asap7")
    with pytest.raises(UnsupportedPdk):
        render_template("inverter", None)


def test_extract_subckt() -> None:
    text = "* c\n.subckt a x y\nR1 x y 1\n.ends a\n.subckt b x\nXa x x a\n.ends b\n"
    assert extract_subckt(text, "A") == "* c\n.subckt a x y\nR1 x y 1\n.ends a\n"
    assert extract_subckt(text, "zz") is None


# ---------------------------------------------------------------- API


@pytest.fixture
def client(tmp_path: Path, registry: BackendRegistry) -> Iterator[TestClient]:
    registry.register(CoreBackend)
    with TestClient(create_app(make_engine(tmp_path / "p", registry))) as c:
        yield c


def test_api_list_and_detail(client: TestClient) -> None:
    items = client.get(f"{V1}/netlist-templates").json()
    assert {t["id"] for t in items} == set(IDS)
    assert all(t["supported"] is None for t in items)
    inv = next(t for t in items if t["id"] == "inverter")
    assert inv["ports"][0] == {"name": "in", "role": "input"} and inv["testbench"] == "inv_vtc"
    assert all(
        t["supported"] for t in client.get(f"{V1}/netlist-templates", params={"pdk": "ihp"}).json()
    )
    got = client.get(f"{V1}/netlist-templates/inv_chain", params={"pdk": "sky130"}).json()
    assert got["pdk"] == "sky130A" and "sky130_fd_pr__nfet_01v8" in got["text"]
    assert (
        got["subckts"] == ["inv", "inv_chain"] and got["vdd"] == 1.8 and got["uses"] == ["inverter"]
    )
    # an unsupported PDK: a message, no text
    other = client.get(f"{V1}/netlist-templates/inverter", params={"pdk": "asap7"}).json()
    assert other["supported"] is False and other["text"] is None and "asap7" in other["message"]
    assert client.get(f"{V1}/netlist-templates/inverter").json()["text"] is None
    assert client.get(f"{V1}/netlist-templates/nope").status_code == 404


def test_api_create_design_from_template(client: TestClient) -> None:
    r = client.post(
        f"{V1}/designs", json={"name": "t", "pdk": "ihp", "template": "ring_oscillator"}
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert (
        d["pdk"] == "ihp-sg13g2"
        and d["top"] == "ring_oscillator"
        and d["netlist"] == "ring_oscillator.sp"
    )
    state = client.get(f"{V1}/designs/t/netlist").json()
    assert "sg13_lv_nmos" in state["text"] and state["detected_pdk"] == "ihp-sg13g2"
    assert state["name"] == "ring_oscillator.sp"
    assert state["subckts"] == ["inv", "nand2", "ring_oscillator"]
    # nothing is left behind by a failed create
    bad = client.post(f"{V1}/designs", json={"name": "u", "pdk": "ihp", "template": "nope"})
    assert bad.status_code == 404 and client.get(f"{V1}/designs/u").status_code == 404
    nopdk = client.post(f"{V1}/designs", json={"name": "v", "template": "inverter"})
    assert nopdk.status_code == 422 and client.get(f"{V1}/designs/v").status_code == 404
    both = client.post(
        f"{V1}/designs", json={"name": "w", "pdk": "ihp", "template": "inverter", "netlist": "* x"}
    )
    assert both.status_code == 422


def test_api_set_netlist_from_template(client: TestClient) -> None:
    client.post(
        f"{V1}/designs",
        json={"name": "d", "pdk": "sky130A", "netlist": "* x\n.subckt x a\nR1 a 0 1\n.ends\n"},
    )
    r = client.post(f"{V1}/designs/d/netlist/from-template", json={"template": "ota_5t"})
    assert r.status_code == 200, r.text
    assert "sky130_fd_pr__nfet_01v8" in r.json()["text"]
    assert client.get(f"{V1}/designs/d").json()["top"] == "ota_5t"
    assert client.get(f"{V1}/designs/d").json()["netlist_template"] == "ota_5t"
    # the design's PDK is used, a template without support for it is refused
    assert (
        client.post(
            f"{V1}/designs/d/netlist/from-template", json={"template": "inverter", "pdk": "asap7"}
        ).status_code
        == 422
    )
    assert (
        client.post(f"{V1}/designs/d/netlist/from-template", json={"template": "nope"}).status_code
        == 404
    )
    assert (
        client.post(
            f"{V1}/designs/zz/netlist/from-template", json={"template": "inverter"}
        ).status_code
        == 404
    )


def test_api_split_subckt_makes_an_abstract(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "buf", "pdk": "ihp", "template": "inv_chain"})
    r = client.post(f"{V1}/designs/buf/subckts/split", json={"subckt": "inv"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (
        body["sub"]["name"] == "buf_inv"
        and body["sub"]["top"] == "inv"
        and body["sub"]["pdk"] == "ihp-sg13g2"
    )
    assert [(b["cell"], b["from_design"]) for b in body["design"]["abstracts"]] == [
        ("inv", "buf_inv")
    ]
    sub = client.get(f"{V1}/designs/buf_inv/netlist").json()
    assert sub["subckts"] == ["inv"] and sub["text"].count(".subckt") == 1
    # the top keeps its own copy of the subcircuit
    assert "inv" in client.get(f"{V1}/designs/buf/netlist").json()["subckts"]
    # again: the name is taken; named: replaces the block of the same cell
    assert client.post(f"{V1}/designs/buf/subckts/split", json={"subckt": "inv"}).status_code == 409
    r2 = client.post(f"{V1}/designs/buf/subckts/split", json={"subckt": "inv", "name": "inv_bag"})
    assert r2.status_code == 200
    blocks = r2.json()["design"]["abstracts"]
    assert [(b["cell"], b["from_design"]) for b in blocks] == [("inv", "inv_bag")]
    assert (
        client.post(
            f"{V1}/designs/buf/subckts/split", json={"subckt": "zz", "name": "q"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"{V1}/designs/buf/subckts/split", json={"subckt": "inv_chain", "name": "q"}
        ).status_code
        == 422
    )
    assert client.get(f"{V1}/designs/q").status_code == 404


# ---------------------------------------------------------------- CLI


def test_cli_templates_and_design_new(tmp_path: Path) -> None:
    (tmp_path / "aicdo.toml").write_text('pdk = "ihp-sg13g2"\n')
    runner = CliRunner()
    proj = ["--project", str(tmp_path)]
    out = runner.invoke(cli_app, ["templates", "list", "--json"])
    assert out.exit_code == 0, out.output
    assert "ring_oscillator" in out.output
    shown = runner.invoke(cli_app, ["templates", "show", "inverter", "--pdk", "sky130"])
    assert shown.exit_code == 0 and "sky130_fd_pr__pfet_01v8" in shown.output
    bad = runner.invoke(cli_app, ["templates", "show", "inverter", "--pdk", "asap7"])
    assert bad.exit_code == 1 and "supports" in bad.output
    made = runner.invoke(cli_app, [*proj, "design", "new", "inv1", "--template", "inverter"])
    assert made.exit_code == 0, made.output
    text = (tmp_path / ".aicdo/designs/inv1/files/inverter.sp").read_text()
    assert "sg13_lv_nmos" in text
    gone = runner.invoke(cli_app, [*proj, "design", "new", "x1", "--template", "nope"])
    assert gone.exit_code == 1 and not (tmp_path / ".aicdo/designs/x1").exists()


def test_cli_design_new_netlist_file(tmp_path: Path) -> None:
    (tmp_path / "aicdo.toml").write_text('pdk = "ihp-sg13g2"\n')
    r = CliRunner().invoke(
        cli_app,
        ["--project", str(tmp_path), "design", "new", "d1", "-t", "inverter",
         "--netlist-file", "my inv"],
    )  # fmt: skip
    assert r.exit_code == 0, r.output
    assert (tmp_path / ".aicdo/designs/d1/files/my_inv.sp").is_file()


def test_api_netlist_file_name_default_and_custom(client: TestClient) -> None:
    client.post(f"{V1}/designs", json={"name": "a", "pdk": "ihp"})
    r = client.post(f"{V1}/designs/a/netlist/from-template", json={"template": "inverter"})
    assert r.status_code == 200 and r.json()["name"] == "inverter.sp"
    assert client.get(f"{V1}/designs/a").json()["netlist"] == "inverter.sp"
    files = [f["name"] for f in client.get(f"{V1}/designs/a/files").json()]
    assert "inverter.sp" in files and "netlist.sp" not in files
    # a custom name replaces the file (the old one is removed), the design follows it
    r = client.post(
        f"{V1}/designs/a/netlist/from-template",
        json={"template": "ring_oscillator", "netlist_file": "mine"},
    )
    assert r.status_code == 200 and r.json()["name"] == "mine.sp"
    files = [f["name"] for f in client.get(f"{V1}/designs/a/files").json()]
    assert "mine.sp" in files and "inverter.sp" not in files
    # editing the netlist keeps writing to the design's file
    client.put(f"{V1}/designs/a/netlist", json={"text": ".subckt x a b\n.ends\n"})
    assert client.get(f"{V1}/designs/a").json()["netlist"] == "mine.sp"


def test_api_netlist_file_collision_is_refused(client: TestClient, tmp_path: Path) -> None:
    client.post(f"{V1}/designs", json={"name": "b", "pdk": "ihp", "template": "inverter"})
    other = tmp_path / "p" / ".aicdo" / "designs" / "b" / "files" / "notes.sp"
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text("* keep me\n")
    r = client.post(
        f"{V1}/designs/b/netlist/from-template",
        json={"template": "ring_oscillator", "netlist_file": "notes.sp"},
    )
    assert r.status_code == 409 and "already exists" in r.text
    assert other.read_text() == "* keep me\n"
    assert client.get(f"{V1}/designs/b").json()["netlist"] == "inverter.sp"  # untouched
    # an unsafe path is reduced to its basename
    r = client.post(
        f"{V1}/designs",
        json={"name": "c", "pdk": "ihp", "template": "inverter", "netlist_file": "../x/y"},
    )
    assert r.status_code == 200 and r.json()["netlist"] == "y.sp"


def test_old_design_with_netlist_sp_keeps_working(tmp_path: Path) -> None:
    from aicdo.core.design import DesignStore

    store = DesignStore(tmp_path)
    d = store.create("old", pdk="ihp-sg13g2", netlist_text=".subckt a x\n.ends\n")
    assert d.netlist == "netlist.sp"
    store.set_netlist(d, ".subckt b x\n.ends\n")  # an edit keeps the legacy name
    assert d.netlist == "netlist.sp" and store.read_netlist(d) == ".subckt b x\n.ends\n"


def test_template_default_file_names() -> None:
    from aicdo.core.design import template_netlist_file

    assert template_netlist_file("inv_analog") == "inv_analog.sp"
    assert template_netlist_file("pkg.mod.MyGen") == "MyGen.sp"
    assert template_netlist_file("specs/inv_analog.yaml") == "inv_analog.sp"
    assert template_netlist_file("data/bag3_digital/specs_gen/inv/gen.yaml") == "inv.sp"
    assert template_netlist_file("") == "netlist.sp"


def test_abstracts_survive_netlist_edits_and_top_changes(client: TestClient) -> None:
    """Abstracts live on the design: re-setting the netlist (text or template) that keeps the
    subcircuit, or changing the top, must not drop them."""
    client.post(f"{V1}/designs", json={"name": "ring", "pdk": "ihp", "template": "ring_oscillator"})
    r = client.post(f"{V1}/designs/ring/subckts/split", json={"subckt": "inv", "name": "ring_inv"})
    assert r.status_code == 200, r.text

    def cells() -> list[tuple[str, str | None]]:
        d = client.get(f"{V1}/designs/ring").json()
        return [(b["cell"], b.get("from_design")) for b in d["abstracts"]]

    want = [("inv", "ring_inv")]
    assert cells() == want
    text = client.get(f"{V1}/designs/ring/netlist").json()["text"]
    edited = {"text": text + "\n* edit\n"}
    assert client.put(f"{V1}/designs/ring/netlist", json=edited).status_code == 200
    assert cells() == want
    r = client.post(
        f"{V1}/designs/ring/netlist/from-template", json={"template": "ring_oscillator"}
    )
    assert r.status_code == 200, r.text
    assert cells() == want
    blocks = [{"cell": "inv", "from_design": "ring_inv", "taps": False}]
    assert client.put(f"{V1}/designs/ring/abstracts", json=blocks).status_code == 200
    assert client.put(f"{V1}/designs/ring/netlist", json={"text": text}).status_code == 200
    assert client.get(f"{V1}/designs/ring").json()["abstracts"][0]["taps"] is False
