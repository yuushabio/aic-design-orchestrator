"""Three-terminal resistor cards: the parser keeps the body node, the library records it."""

from __future__ import annotations

from aicdo.backends.native import devices as dev
from aicdo.ir.devicelib_builder import CellEntry, DeviceLibraryBuilder, InstanceEntry
from aicdo.ir.netlist import parse_spice, write_spice
from aicdo.ir.physical import LayerRect, Pin, Rect, Tech
from aicdo.pdks.model import load_pdk

NL = """.subckt t a b vss
R1 a b vss rppd w=1u l=2u
R2 a b 1k
R3 a b rm 2k
XR4 a b vss rsil w=1u l=2u m=1
.ends t
"""


def test_three_node_r_card_keeps_the_body_and_the_model() -> None:
    devs = {d.name: d for d in parse_spice(NL).subckts[0].devices}
    r1 = devs["R1"]
    assert r1.model == "rppd" and r1.terminals == ["a", "b", "vss"]
    assert r1.params == {"w": 1e-6, "l": 2e-6}  # no stray `value`
    assert devs["R2"].model is None and devs["R2"].params["value"] == 1000.0
    assert devs["R3"].model == "rm" and devs["R3"].terminals == ["a", "b"]
    assert devs["R3"].params["value"] == 2000.0
    assert devs["XR4"].terminals == ["a", "b", "vss"] and devs["XR4"].model == "rsil"


def test_three_node_r_card_round_trips() -> None:
    text = write_spice(parse_spice(NL))
    assert "R1 a b vss rppd w=1u l=2u" in text
    again = {d.name: d for d in parse_spice(text).subckts[0].devices}
    assert again["R1"].terminals == ["a", "b", "vss"] and again["R1"].model == "rppd"


def test_pdk_device_card_gives_the_terminal_roles() -> None:
    pdk = load_pdk("ihp-sg13g2")
    assert pdk.terminal_nets("rppd", ["x", "y", "z"]) == {"p": "x", "n": "y", "b": "z"}
    assert pdk.terminal_nets("RHIGH", ["x", "y"]) == {"p": "x", "n": "y"}
    assert (pdk.terminal_nets("sg13_lv_nmos", list("dgsb")) or {})["b"] == "b"
    assert pdk.terminal_nets("nope", ["x"]) is None


def test_native_resistor_spec_has_the_body_as_a_tap_pin() -> None:
    nl = parse_spice(NL).subckts[0]
    spec = {
        s.name: s
        for s in dev.specs_from_netlist(
            nl.model_copy(update={"devices": [d for d in nl.devices if d.name in ("R1", "XR4")]}),
            "ihp-sg13g2",
        )
    }
    # the cell draws a substrate tap for the body: B is a laid-out pin, nothing is unlaid
    assert spec["R1"].nets == {"1": "a", "2": "b", "B": "vss"} and spec["R1"].body == {}
    assert spec["R1"].params["tap"] is True and spec["XR4"].nets["B"] == "vss"


def test_library_records_the_resistor_with_model_and_body_pin() -> None:
    nl = parse_spice(NL).subckts[0]
    r1 = nl.devices[0]
    specs = dev.specs_from_netlist(nl.model_copy(update={"devices": [r1]}), "ihp-sg13g2")
    spec = specs[0]
    # a producer whose cell draws no body pin (MAGICAL, ALIGN) records B as unlaid
    spec.nets.pop("B")
    spec.body["B"] = "vss"
    tech = Tech(name="t", dbu_per_um=1000, layers=[])
    pins = [
        Pin(name=n, shapes=[LayerRect(layer="Metal1", rect=Rect(x1=0, y1=0, x2=10, y2=10))])
        for n in ("1", "2")
    ]
    lb = DeviceLibraryBuilder(producer="magical", pdk="ihp-sg13g2", cell="t", tech=tech,
                              ports=["a", "b", "vss"])  # fmt: skip
    lb.add_cell(CellEntry(block=spec.block, cell=spec.block, width=100, height=100, pins=pins,
                          pin_order=[*spec.nets, *spec.body], model=r1.model, params={"w": 1e-6},
                          unlaid=list(spec.body)))  # fmt: skip
    lb.add_instance(InstanceEntry("R1", spec.block, {**spec.nets, **spec.body}))
    lib = lb.library()
    d = lib.devices[0]
    assert d.model == "rppd" and d.pins == ["1", "2", "B"]
    assert d.instances["R1"] == {"1": "a", "2": "b", "B": "vss"}
    prob = lb.problem()
    # the problem has no pin B (the cell draws none): the body net does not connect a layout pin
    assert all(p.pin != "B" for n in prob.nets for p in n.pins)
    sub = lib.device_subckts().subckts[0]
    # the cell has no body pin: not a port, but the card keeps its third node
    assert d.unlaid == ["B"] and sub.ports == ["1", "2"]
    assert sub.devices[0].terminals == ["1", "2", "B"] and sub.devices[0].model == "rppd"
    assert f"XR1 a b {spec.block}" in lib.top_spice()


def test_capacitor_abstract_is_a_c_card_not_an_r_card() -> None:
    """A device-library capacitor is written `C1 ... cap_cmim`: AICL's LVS compares the layout's
    extracted capacitor against the device class of the card (an `R` card never matches)."""
    from aicdo.ir.devicelib import DeviceLibrary, LibraryDevice

    lib = DeviceLibrary(
        producer="magical", pdk="ihp-sg13g2", cell="t", ports=["a", "b"],
        devices=[
            LibraryDevice(block="c", cell="c", model="cap_cmim", pins=["PLUS", "MINUS"],
                          instances={"XC1": {"PLUS": "a", "MINUS": "b"}}),
            LibraryDevice(block="r", cell="r", model="rsil", pins=["1", "2"],
                          instances={"XR1": {"1": "a", "2": "b"}}),
        ],
    )  # fmt: skip
    names = {s.name: s.devices[0].name for s in lib.device_subckts().subckts}
    assert names == {"c": "C1", "r": "R1"}
