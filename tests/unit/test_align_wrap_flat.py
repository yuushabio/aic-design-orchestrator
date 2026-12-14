from __future__ import annotations

from pathlib import Path
from typing import Any

from aicdo.backends.align import topology
from aicdo.ir.netlist import parse_spice

FLAT = """* flat
**.subckt amp vb vss vdd out in
*.ipin vb
.param wn=1u
Xmn1 tail vb vss vss sg13_lv_nmos w=3.78u l=1.04u
+ ng=1
Xmn2 out in tail vss sg13_lv_nmos w=3.06u l=0.52u ng=1
**.ends
.end
"""


def test_flat_netlist_is_wrapped_with_header_ports() -> None:
    text, note = topology.wrap_flat(FLAT, "amp")
    assert note and "amp vb vss vdd out in" in note
    sub = parse_spice(text).find_subckt("amp")
    assert sub is not None and sub.ports == ["vb", "vss", "vdd", "out", "in"]
    assert [d.name for d in sub.devices] == ["Xmn1", "Xmn2"]
    assert sub.devices[0].params.get("ng") == 1
    lines = text.strip().splitlines()
    head = lines.index(".subckt amp vb vss vdd out in")
    assert lines[-1] == ".end" and ".param wn=1u" in lines[:head]


def test_ports_fall_back_to_pin_comments_then_all_nets() -> None:
    pins = "*.ipin a\n*.opin y\nM1 y a 0 0 nmos\n"
    sub = parse_spice(topology.wrap_flat(pins, "t")[0]).find_subckt("t")
    assert sub is not None and sub.ports == ["a", "y"]
    bare = "M1 y a 0 0 nmos\n"
    sub = parse_spice(topology.wrap_flat(bare, "t")[0]).find_subckt("t")
    assert sub is not None and sub.ports == ["y", "a", "0"]


def test_netlist_with_the_top_subckt_is_unchanged() -> None:
    text = ".subckt t a y\nM1 y a 0 0 nmos\n.ends\n"
    assert topology.wrap_flat(text, "t") == (text, None)
    child = ".subckt inv a y\nM1 y a 0 0 nmos\n.ends\nX1 a y inv\n"
    out, note = topology.wrap_flat(child, "top")
    assert note is not None
    nl = parse_spice(out)
    assert nl.find_subckt("inv") is not None and nl.find_subckt("top") is not None


def test_primitives_preview_places_every_primitive_in_a_row(tmp_path: Path) -> None:
    import json

    from aicdo.backends.align import postprocess

    prims = tmp_path / "2_primitives"
    prims.mkdir()
    for name, (w, h) in {"A": (100, 50), "B": (200, 80)}.items():
        st = {"strname": name, "elements": [
            {"type": "boundary", "layer": 1, "xy": [10, 5, 10, h, w, h, w, 5, 10, 5]}
        ]}  # fmt: skip
        data = {"header": 600, "bgnlib": [{"libname": "pcell", "units": [1e-9, 1e-9],
                                           "bgnstr": [st]}]}  # fmt: skip
        (prims / f"{name}.gds.json").write_text(json.dumps(data))
    out = tmp_path / "p.gds.json"
    assert postprocess.primitives_preview_json(tmp_path, "t", out, gap=1000) == 2
    lib = json.loads(out.read_text())["bgnlib"][0]
    top = lib["bgnstr"][-1]
    assert top["strname"] == "t_primitives" and lib["units"] == [1e-9, 1e-9]
    assert [(e["sname"], e["xy"]) for e in top["elements"]] == [
        ("A", [-10, -5]),
        ("B", [90 + 1000 - 10, -5]),
    ]
    assert postprocess.primitives_preview_json(tmp_path / "none", "t", out) == 0


def test_placement_preview_instances_leaves_with_align_transforms(tmp_path: Path) -> None:
    import json

    from aicdo.backends.align import postprocess

    prims = tmp_path / "2_primitives"
    prims.mkdir()
    for name in ("A_X1_Y1", "B_X1_Y1"):
        st = {"strname": name, "elements": [{"type": "boundary", "layer": 1, "xy": [0, 0, 0, 5]}]}
        (prims / f"{name}.gds.json").write_text(
            json.dumps({"header": 600, "bgnlib": [{"libname": "p", "bgnstr": [st]}]})
        )
    tr = [(1, 1), (1, -1), (-1, -1), (-1, 1)]
    verilog: dict[str, Any] = {
        "leaves": [{"concrete_name": "A_X1_Y1"}, {"concrete_name": "B_X1_Y1"}],
        "modules": [{"concrete_name": "TOP_0", "instances": [
            {"concrete_template_name": "A_X1_Y1" if i % 2 == 0 else "B_X1_Y1",
             "transformation": {"oX": 10 * i, "oY": 7, "sX": sx, "sY": sy}}
            for i, (sx, sy) in enumerate(tr)
        ]}],
    }  # fmt: skip
    out = tmp_path / "pl.gds.json"
    assert postprocess.placement_preview_json(tmp_path, verilog, out)
    top = json.loads(out.read_text())["bgnlib"][0]["bgnstr"][-1]
    assert top["strname"] == "TOP_0"
    got = [(e.get("strans"), e.get("angle"), e["xy"]) for e in top["elements"]]
    assert got == [
        (None, None, [0, 7]),
        (32768, None, [10, 7]),
        (None, 180, [20, 7]),
        (32768, 180, [30, 7]),
    ]
    verilog["leaves"].append({"concrete_name": "BLACKBOX"})
    assert not postprocess.placement_preview_json(tmp_path, verilog, out)
