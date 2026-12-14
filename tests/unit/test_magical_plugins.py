"""magical.ideaplace / magical.anaroute plugins: discovery, errors and the worker round trip."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from aicdo.backends.magical import plugins as mp
from aicdo.ir.cellspec import Constraints, SymmetryPair
from aicdo.ir.physical import (
    Block,
    InstanceDef,
    LayerRect,
    Net,
    Pin,
    PinRef,
    PlacementProblem,
    Rect,
)
from aicdo.plugins.base import PluginContext
from aicdo.plugins.registry import PluginRegistry

STUB = '''
from pathlib import Path


class IdeaPlaceEx(object):
    """IdeaPlaceExPy stand-in: cells in a row."""

    def __init__(self):
        self.n = 0

    def readTechSimpleFile(self, p): pass
    def allocateCell(self):
        self.n += 1
        return self.n - 1
    def setCellName(self, *a): pass
    def allocatePin(self, c): return 0
    def setPinName(self, *a): pass
    def addPinShape(self, *a): pass
    def addCellShape(self, *a): pass
    def allocateNet(self): return 0
    def setNetName(self, *a): pass
    def setNetWgt(self, *a): pass
    def addPinToNet(self, *a): pass
    def markAsVddNet(self, *a): pass
    def markAsVssNet(self, *a): pass
    def openVirtualPinAssignment(self): pass
    def setIoPinBoundaryExtension(self, v): pass
    def setIoPinInterval(self, v): pass
    def numThreads(self, n): pass
    def readSymFile(self, p): pass
    def readSymNetFile(self, p): pass
    def solve(self, grid): return 0
    def xCellLoc(self, i): return 5000 + 2500 * i
    def yCellLoc(self, i): return 700
'''


@pytest.fixture
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A MAGICAL home whose wrapper runs the test interpreter with a stub IdeaPlaceExPy."""
    home = tmp_path / "magical"
    (home / "venv/bin").mkdir(parents=True)
    (home / "venv/bin/python").write_text("")
    (home / "stub").mkdir()
    (home / "stub/IdeaPlaceExPy.py").write_text(STUB)
    (home / "src/examples/mockPDK").mkdir(parents=True)
    (home / "src/examples/mockPDK/techfile.simple").write_text("M1 31\n")
    wrapper = home / "run_magical.sh"
    wrapper.write_text(f'#!/bin/sh\nPYTHONPATH="{home}/stub" exec "{sys.executable}" "$@"\n')
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("AICDO_MAGICAL_HOME", str(home))
    return home


def _problem() -> PlacementProblem:
    pin = Pin(name="G", shapes=[LayerRect(layer="M1", rect=Rect(x1=100, y1=0, x2=300, y2=100))])
    return PlacementProblem(
        name="t",
        tech=mp.mock_tech(),
        blocks={"nch": Block(name="nch", width=2000, height=1000, pins=[pin])},
        instances=[InstanceDef(name="A", block="nch"), InstanceDef(name="B", block="nch")],
        nets=[Net(name="x", pins=[PinRef(instance="A", pin="G"), PinRef(instance="B", pin="G")])],
        constraints=Constraints(symmetry_pairs=[SymmetryPair(a="A", b="B")]),
    )


def test_plugins_are_listed_with_an_error_without_magical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AICDO_MAGICAL_HOME", str(tmp_path / "nope"))
    reg = PluginRegistry(tmp_path)
    found = {p.name: p for p in reg.list_plugins() if p.name.startswith("magical.")}
    assert set(found) == {"magical.ideaplace", "magical.ideaplace_hier", "magical.anaroute"}
    assert (
        found["magical.ideaplace"].kind == "placer" and found["magical.anaroute"].kind == "router"
    )
    for info in found.values():
        assert info.origin == "entry_point"
        assert info.error and "MAGICAL is not installed" in info.error


def test_plugins_load_with_a_magical_home(fake_home: Path, tmp_path: Path) -> None:
    reg = PluginRegistry(tmp_path)
    infos = {p.name: p for p in reg.list_plugins() if p.name.startswith("magical.")}
    assert all(p.error is None for p in infos.values())
    assert "grid_step_nm" in infos["magical.ideaplace"].options_schema["properties"]


def test_ideaplace_round_trip_through_the_py38_host(fake_home: Path, tmp_path: Path) -> None:
    plugin = mp.IdeaPlace()
    try:
        ctx = PluginContext(run_dir=tmp_path / "w", settings={"magical_home": str(fake_home)})
        placement = plugin.place(_problem(), {}, ctx)
    finally:
        plugin.close()
    by = placement.by_name()
    assert (by["A"].x, by["A"].y, by["A"].orient) == (0, 0, "R0")
    assert (by["B"].x, by["B"].orient) == (2500, "MY")  # anchored at the origin
    assert placement.metrics["solver"] == "ideaplace"
    assert "hpwl_um" in placement.metrics  # aicdo's own metrics are added
    assert any("mock PDK, not manufacturable" in m for m in placement.messages)
    assert (tmp_path / "w" / "ideaplace.sym").read_text() == "A B\n"
    sym = placement.symmetry  # published for a router: the pairs it was given, its axis
    assert sym is not None and sym.axis_orientation == "vertical"
    assert sym.device_pairs == [("A", "B")] and sym.self_devices == [] and sym.net_pairs == []
    assert sym.axis_um == placement.metrics["symmetry_axis_um"]


def test_ideaplace_publishes_the_symmetry_it_wrote(fake_home: Path, tmp_path: Path) -> None:
    """Net pairs are the ones written to ideaplace.symnet; only declared devices are self."""
    prob = _problem()
    pin = prob.blocks["nch"].pins[0]
    prob.blocks["nch"].pins = [pin]
    prob.instances.append(InstanceDef(name="C", block="nch"))
    prob.instances.append(InstanceDef(name="D", block="nch"))
    prob.constraints.self_symmetric = ["C"]
    prob.nets = [
        Net(name="p", pins=[PinRef(instance="A", pin="G")]),
        Net(name="q", pins=[PinRef(instance="B", pin="G")]),
        Net(name="t", pins=[PinRef(instance="C", pin="G")]),
    ]
    plugin = mp.IdeaPlace()
    try:
        ctx = PluginContext(run_dir=tmp_path / "w", settings={"magical_home": str(fake_home)})
        placement = plugin.place(prob, {}, ctx)
    finally:
        plugin.close()
    sym = placement.symmetry
    assert sym is not None
    assert sym.net_pairs == [("p", "q")] and sym.self_nets == []
    assert sym.self_devices == ["C"]  # D is in no pair and not declared: not written
    assert (tmp_path / "w" / "ideaplace.symnet").read_text() == "p q\n"
    assert (tmp_path / "w" / "ideaplace.sym").read_text() == "A B\nC\n"


def test_missing_magical_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AICDO_MAGICAL_HOME", str(tmp_path))
    with pytest.raises(mp.MagicalMissing):
        mp.IdeaPlace()
    with pytest.raises(mp.MagicalMissing):
        mp.Anaroute()


def test_mock_tech_and_abstract_problem() -> None:
    tech = mp.mock_tech()
    assert tech.mock and [la.name for la in tech.layers] == [f"M{i}" for i in range(1, 8)]
    assert tech.via_between("M1", "M2") is not None and tech.layer("M1").gds_layer == 31
    abstract = {
        "name": "ota5",
        "blocks": {
            "ota5_M1": {
                "name": "ota5_M1",
                "bbox_nm": [-100, -50, 1900, 950],
                "pins": [
                    {"index": 1, "name": "1", "layer": 1, "rect": [0, 0, 200, 100]},
                    {"index": 3, "name": "3", "layer": 4294967295, "rect": [0, 0, 1, 1]},
                ],
            }
        },
        "instances": [{"name": "ota5_M1", "block": "ota5_M1"}],
        "nets": [
            {
                "name": "vdd",
                "power": True,
                "ground": False,
                "pins": [{"instance": "ota5_M1", "pin": "1"}],
            }
        ],
    }
    p = mp.problem_from_abstract(abstract)
    blk = p.blocks["ota5_M1"]
    assert (blk.width, blk.height) == (2000, 1000)
    assert [pin.name for pin in blk.pins] == ["1"]  # the layer-less bulk pin is dropped
    assert blk.pins[0].shapes[0].rect == Rect(x1=100, y1=50, x2=300, y2=150)  # moved to (0, 0)
    assert p.instances[0].name == "M1" and p.nets[0].kind == "power"
    assert p.nets[0].pins[0].instance == "M1"


def test_worker_client_command_override() -> None:
    from aicdo.plugins.worker import WorkerClient

    c = WorkerClient("py", "x", command=["a", "b"])
    assert c.command == ["a", "b"]
    assert os.path.basename(str(mp.HOST)) == "plugin_host.py"


def _project_with_home(tmp_path: Path, home: Path) -> Path:
    root = tmp_path / "proj"
    (root / ".aicdo").mkdir(parents=True)
    (root / ".aicdo" / "config.toml").write_text(f'[backends.magical]\nmagical_home = "{home}"\n')
    return root


def test_project_config_magical_home_makes_plugins_available(
    fake_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AICDO_MAGICAL_HOME", str(tmp_path / "nope"))  # the config wins
    monkeypatch.delenv("AICDO_CONFIG", raising=False)
    reg = PluginRegistry(_project_with_home(tmp_path, fake_home))
    infos = {p.name: p for p in reg.list_plugins() if p.name.startswith("magical.")}
    assert set(infos) == {"magical.ideaplace", "magical.ideaplace_hier", "magical.anaroute"}
    assert all(p.error is None for p in infos.values())


def test_project_config_magical_home_is_used_by_a_run(
    fake_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AICDO_MAGICAL_HOME", str(tmp_path / "nope"))
    monkeypatch.delenv("AICDO_CONFIG", raising=False)
    reg = PluginRegistry(_project_with_home(tmp_path, fake_home))
    try:
        ctx = PluginContext(run_dir=tmp_path / "w")  # no settings: the config supplies the home
        placement = reg.place("magical.ideaplace", _problem(), {}, ctx)
        assert placement.metrics["solver"] == "ideaplace"
        assert ctx.settings["magical_home"] == str(fake_home)
    finally:
        reg.get("placer", "magical.ideaplace").close()


def test_env_magical_home_still_works_without_a_config(
    fake_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AICDO_CONFIG", raising=False)
    assert mp.magical_home() == fake_home
    reg = PluginRegistry(tmp_path)
    assert all(p.error is None for p in reg.list_plugins() if p.name.startswith("magical."))
