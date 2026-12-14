"""IdeaPlace symmetric net pairs leave out power/ground nets."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

import aicdo.backends.magical as mg


def _host() -> ModuleType:
    path = Path(mg.__file__).parent / "plugin_host.py"
    spec = importlib.util.spec_from_file_location("ph_symnet_under_test", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _net(name: str, kind: str, *pins: tuple[str, str]) -> dict[str, Any]:
    return {"name": name, "kind": kind, "pins": [{"instance": i, "pin": p} for i, p in pins]}


def test_mim_pair_skips_supply_signal_pairs() -> None:
    ph = _host()
    # XC1 (VDD, VBP2) / XC2 (VBN2, VSS): pin by pin this would pair VDD/VBN2 and VBP2/VSS
    problem = {
        "nets": [
            _net("VDD", "power", ("XC1", "P")),
            _net("VBP2", "signal", ("XC1", "N")),
            _net("VBN2", "signal", ("XC2", "P")),
            _net("VSS", "ground", ("XC2", "N")),
        ]
    }
    assert ph.derive_net_pairs(problem, [("XC1", "XC2")]) == []
    # a signal pair on the same devices is still found; the skipped supply pairs take nothing
    problem["nets"].append(_net("A", "signal", ("XC1", "X")))
    problem["nets"].append(_net("B", "signal", ("XC2", "X")))
    assert ph.derive_net_pairs(problem, [("XC1", "XC2")]) == [("A", "B")]


def test_transistor_pair_unchanged() -> None:
    ph = _host()
    problem = {
        "nets": [
            _net("net4", "signal", ("XM9", "D")),
            _net("net5", "signal", ("XM10", "D")),
            _net("INP", "signal", ("XM9", "G")),
            _net("INN", "signal", ("XM10", "G")),
            _net("net1", "signal", ("XM9", "S"), ("XM10", "S")),
            _net("VSS", "ground", ("XM9", "B"), ("XM10", "B")),
        ]
    }
    pairs = ph.derive_net_pairs(problem, [("XM9", "XM10")])
    assert {frozenset(p) for p in pairs} == {frozenset(("net4", "net5")), frozenset(("INP", "INN"))}
    assert len(pairs) == 2


def test_power_to_power_excluded() -> None:
    ph = _host()
    problem = {
        "nets": [
            _net("VDD", "power", ("XA", "P")),
            _net("VSS", "ground", ("XB", "P")),
        ]
    }
    assert ph.derive_net_pairs(problem, [("XA", "XB")]) == []
