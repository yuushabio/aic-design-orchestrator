"""Backend titles (API, CLI, worker) and domains derived from capabilities (snapshot, defaults)."""

from __future__ import annotations

import pytest

from aicdo.backends.base import Backend, CapabilityInfo
from aicdo.backends.registry import BackendRegistry
from aicdo.cli.render import backends_table
from aicdo.core.engine import BackendInfo
from aicdo.ops.domains import default_keys, domains_of, op_domains

TITLES = {
    "aicl-copilot-studio": "AICL Co-Pilot Studio",
    "analace-kernel": "ANALACE Kernel",
    "align": "ALIGN",
    "bag": "BAG3",
    "core": "aicdo core",
    "klayout": "KLayout",
    "magic": "Magic / Netgen",
    "magical": "MAGICAL",
    "native": "Native layout engine (KLayout)",
    "ngspice": "ngspice",
    "virtuoso": "Cadence Virtuoso",
    "xschem": "xschem",
    "xyce": "Xyce",
}

#: Domains derived from the ops each backend implements (snapshot: a change is a decision).
DOMAINS = {
    "aicl-copilot-studio": {"generator", "layout", "placing", "routing", "sim", "verify"},
    "analace-kernel": {"layout", "placing", "routing", "verify"},
    "align": {"generator", "layout", "netlist", "placing", "routing"},
    "bag": {"generator", "layout", "netlist"},
    "core": {"netlist"},
    "klayout": {"layout", "verify"},
    "magic": {"layout", "netlist", "verify"},
    "magical": {"generator", "layout", "netlist", "placing", "routing"},
    "native": {"layout", "netlist", "placing", "routing"},
    "ngspice": {"sim"},
    "virtuoso": {"layout", "netlist", "schematic", "sim", "verify"},
    "xschem": {"netlist", "schematic"},
    "xyce": {"sim"},
}


@pytest.fixture(scope="module")
def registry() -> BackendRegistry:
    return BackendRegistry()


@pytest.mark.parametrize("name", sorted(TITLES))
def test_title_and_domains(registry: BackendRegistry, name: str) -> None:
    b = registry.get(name)
    assert b.title == TITLES[name]
    assert registry.title(name) == TITLES[name]
    assert set(b.domains) == DOMAINS[name]
    assert b.domains == domains_of(b.capabilities())


def test_op_domains() -> None:
    assert op_domains("layout.place") == {"layout", "placing"}
    assert op_domains("layout.route") == {"layout", "routing"}
    assert op_domains("layout.create_from_netlist") == {"layout"}
    assert op_domains("generator.generate") == {"generator"}
    assert default_keys("layout.route") == ["routing", "layout"]
    assert default_keys("verify.drc") == ["verify"]


class _Place(Backend):
    name = "p"

    def capabilities(self) -> dict[str, CapabilityInfo]:
        return {"layout.place": CapabilityInfo()}

    async def probe(self, ctx):  # type: ignore[no-untyped-def]
        raise NotImplementedError

    async def handle(self, op, request, ctx):  # type: ignore[no-untyped-def]
        raise NotImplementedError


def test_display_name_falls_back_to_id() -> None:
    assert _Place().display_name == "p"
    assert _Place().domains == {"layout", "placing"}


def test_cli_table_shows_title() -> None:
    info = BackendInfo(
        name="aicl-copilot-studio", title="AICL Co-Pilot Studio", domains=["layout"], ops=[], worker=False  # noqa: E501
    )
    t = backends_table([info], probe=False)
    assert [c.header for c in t.columns][:2] == ["name", "title"]
    assert t.columns[1]._cells[0] == "AICL Co-Pilot Studio"  # noqa: SLF001
