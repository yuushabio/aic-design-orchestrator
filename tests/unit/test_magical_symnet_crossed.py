"""IdeaPlace symmetric net pairs: crossed assignment for swapped two-terminal passive pairs."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import aicdo.backends.magical as mg


def _host() -> ModuleType:
    path = Path(mg.__file__).parent / "plugin_host.py"
    spec = importlib.util.spec_from_file_location("ph_symnet_crossed_under_test", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _net(name: str, kind: str, *pins: tuple[str, str]) -> dict[str, Any]:
    return {"name": name, "kind": kind, "pins": [{"instance": i, "pin": p} for i, p in pins]}


def _cap(name: str, w: float = 1e-5) -> dict[str, Any]:
    return {"name": name, "params": {"pcell": "cmim", "w": w, "l": w}}


def _mos(name: str, w: float = 1e-6) -> dict[str, Any]:
    return {"name": name, "params": {"polarity": "n", "w": w, "l": 2e-7, "ng": 1}}


def _cap_pair_problem(swapped: bool) -> dict[str, Any]:
    """XC1 (PLUS=SH, MINUS=OA); XC2 has SH on MINUS and OB on PLUS when swapped, else the reverse.

    A MOS drain loads each of OA and OB.
    """
    c2 = (("XC2", "MINUS"), ("XC2", "PLUS")) if swapped else (("XC2", "PLUS"), ("XC2", "MINUS"))
    return {
        "instances": [_cap("XC1"), _cap("XC2"), _mos("XM1"), _mos("XM2")],
        "nets": [
            _net("SH", "signal", ("XC1", "PLUS"), c2[0]),
            _net("OA", "signal", ("XC1", "MINUS"), ("XM1", "D")),
            _net("OB", "signal", c2[1], ("XM2", "D")),
        ],
    }


def test_crossed_cap_pair() -> None:
    ph = _host()
    problem = _cap_pair_problem(swapped=True)
    # pin by pin would give SH/OB (PLUS of XC1 on SH, PLUS of XC2 on OB); the mirror is OA/OB
    assert ph.derive_net_pairs(problem, [("XC1", "XC2")]) == [("OA", "OB")]


def test_straight_mirrored_passive_pair_unchanged() -> None:
    ph = _host()
    problem = _cap_pair_problem(swapped=False)
    # straight: SH/SH dropped, OA/OB mirrored; the crossed one (SH/OB, OA/SH) is not
    assert ph.derive_net_pairs(problem, [("XC1", "XC2")]) == [("OA", "OB")]


def test_neither_mirrors_keeps_straight() -> None:
    ph = _host()
    # the load on OB differs from the one on OA, so no assignment mirrors: the straight one stays
    # (scan order is by pin name, MINUS first: OA/SH, then SH is taken)
    problem = _cap_pair_problem(swapped=True)
    problem["instances"][3] = _mos("XM2", w=3e-6)
    assert ph.derive_net_pairs(problem, [("XC1", "XC2")]) == [("OA", "SH")]


def test_mos_pairs_unchanged() -> None:
    ph = _host()
    problem = {
        "instances": [_mos("XM1"), _mos("XM2")],
        "nets": [
            _net("D1", "signal", ("XM1", "D")),
            _net("D2", "signal", ("XM2", "D")),
            _net("G1", "signal", ("XM1", "G")),
            _net("G2", "signal", ("XM2", "G")),
            _net("S", "signal", ("XM1", "S"), ("XM2", "S")),
        ],
    }
    assert ph.derive_net_pairs(problem, [("XM1", "XM2")]) == [("D1", "D2"), ("G1", "G2")]


def test_supplies_still_excluded() -> None:
    ph = _host()
    problem = {
        "instances": [_cap("XC1"), _cap("XC2")],
        "nets": [
            _net("VDD", "power", ("XC1", "PLUS")),
            _net("A", "signal", ("XC1", "MINUS")),
            _net("B", "signal", ("XC2", "PLUS")),
            _net("VSS", "ground", ("XC2", "MINUS")),
        ],
    }
    # straight gives VDD/B and A/VSS, crossed VDD/VSS and A/B: supply pairs never come out
    assert ph.derive_net_pairs(problem, [("XC1", "XC2")]) == [("A", "B")]
    problem["nets"][1]["kind"] = problem["nets"][2]["kind"] = "ground"
    assert ph.derive_net_pairs(problem, [("XC1", "XC2")]) == []


def test_lv_and_hv_loads_differ() -> None:
    ph = _host()
    # same W/L/nf on the loads, but XM2 is high-voltage: OA and OB do not mirror
    problem = _cap_pair_problem(swapped=False)
    problem["instances"][3]["params"]["hv"] = "True"
    problem["instances"][2]["params"]["hv"] = "False"
    pin_net = {(p["instance"], p["pin"]): n["name"] for n in problem["nets"] for p in n["pins"]}
    loads = ph._structural_loads(problem, pin_net, set())
    assert loads["OA"] != loads["OB"]
    # swapped caps: crossed OA/OB would mirror with equal devices, not with an HV one, so the
    # straight assignment is kept
    swapped = _cap_pair_problem(swapped=True)
    swapped["instances"][3]["params"]["hv"] = True
    assert ph.derive_net_pairs(swapped, [("XC1", "XC2")]) == [("OA", "SH")]
    swapped["instances"][3]["params"]["hv"] = False
    assert ph.derive_net_pairs(swapped, [("XC1", "XC2")]) == [("OA", "OB")]


def test_replica_bias_problem() -> None:
    ph = _host()
    fixture = Path(__file__).parent.parent / "fixtures" / "magical" / "replica_bias.problem.json"
    problem = json.loads(fixture.read_text())
    pairs = [(p["a"], p["b"]) for p in problem["constraints"]["symmetry_pairs"]]
    found = ph.derive_net_pairs(problem, pairs)
    assert ("voutn", "voutp") in found
    assert ("voutn", "net12") not in found
    # the cap and resistor pairs alone: net12 is shared, not paired
    passives = [("XCSN", "XCSP"), ("XRSN", "XRSP")]
    assert ph.derive_net_pairs(problem, passives) == [("voutn", "voutp")]
