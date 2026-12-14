from __future__ import annotations

from pathlib import Path

import pytest

from aicdo.backends.core import CoreBackend
from aicdo.backends.core.convert import cdl_to_spice, spice_to_cdl
from aicdo.backends.fake import FakeBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.core.engine import Engine
from aicdo.ir import LayoutRef
from aicdo.ops.catalogue import (
    LayoutRefResult,
    NetlistCheckResult,
    NetlistImportResult,
    SimResult,
    get_op,
)
from tests.conftest import make_engine

SP = (
    ".subckt inv in out vdd vss w=1u\nM1 out in vss vss nm w=1u l=130n\n"
    "Xl in out leaf m=2\n.ends\n"
)


@pytest.fixture
def eng(tmp_path: Path) -> Engine:
    reg = BackendRegistry(discover=False)
    reg.register(CoreBackend)
    reg.register(FakeBackend)
    return make_engine(tmp_path / "p", reg)


def test_cdl_roundtrip() -> None:
    cdl = spice_to_cdl(SP)
    assert "*.PININFO in:B out:B vdd:B vss:B" in cdl
    assert "Xl in out / leaf m=2" in cdl
    assert cdl_to_spice(cdl) == SP


def test_layoutref_validation() -> None:
    assert LayoutRef(kind="gds", path="a.gds").cell is None
    with pytest.raises(ValueError, match="path"):
        LayoutRef(kind="gds")
    with pytest.raises(ValueError, match="backend"):
        LayoutRef(kind="session", canvas="c")
    LayoutRef(kind="align_run", run_dir="/x")


def test_ops_registered() -> None:
    for n in (
        "layout.create_from_netlist",
        "layout.place",
        "layout.route",
        "netlist.convert",
        "netlist.check",
        "sim.run",
    ):
        assert get_op(n).json_schema()["request"]["properties"]
    sim = get_op("sim.run").request_model.model_validate(
        {
            "netlist_path": "x.sp",
            "analyses": [{"type": "op"}, {"type": "ac", "fstart": 1, "fstop": "1meg"}],
        }
    )
    assert sim.analyses[1].type == "ac"  # type: ignore[attr-defined]
    with pytest.raises(ValueError):
        get_op("layout.create_from_netlist").request_model.model_validate({"name": "n"})


async def test_core_import_check_convert(eng: Engine, tmp_path: Path) -> None:
    f = tmp_path / "a.sp"
    f.write_text(SP + "R1 a\n")
    imp = await eng.run("netlist.import", {"path": str(f)}, "core")
    assert isinstance(imp, NetlistImportResult) and imp.netlist is not None
    assert imp.netlist.subckts[0].name == "inv"
    chk = await eng.run("netlist.check", {"path": str(f)}, "core")
    assert isinstance(chk, NetlistCheckResult)
    assert chk.ok is False and chk.errors == 1 and chk.diagnostics[0].line == 5
    clean = await eng.run("netlist.check", {"text": SP}, "core")
    assert isinstance(clean, NetlistCheckResult) and clean.ok and clean.devices == 2
    conv = await eng.run("netlist.convert", {"path": str(f), "to": "cdl"}, "core")
    assert conv.artifacts[0].kind.value == "cdl"
    assert "/ leaf" in Path(conv.artifacts[0].path).read_text()


async def test_fake_layout_and_sim(eng: Engine) -> None:
    res = await eng.run(
        "layout.create_from_netlist", {"netlist_text": SP, "name": "inv", "top": "inv"}, "fake"
    )
    assert isinstance(res, LayoutRefResult) and res.layout is not None
    assert res.layout.kind == "gds" and Path(res.layout.path or "").is_file()
    placed = await eng.run("layout.place", {"layout": res.layout.model_dump()}, "fake")
    routed = await eng.run("layout.route", {"layout": res.layout.model_dump()}, "fake")
    assert isinstance(placed, LayoutRefResult) and placed.layout is not None
    assert isinstance(routed, LayoutRefResult) and routed.layout is not None
    sim = await eng.run(
        "sim.run",
        {"netlist_path": "x.sp", "measures": [{"name": "gain", "expr": "max v(out)"}]},
        "fake",
    )
    assert isinstance(sim, SimResult)
    assert sim.measures == {"gain": 1.0} and sim.vectors[0].name == "v(out)"
    assert sim.artifacts[0].kind.value == "waveform"
