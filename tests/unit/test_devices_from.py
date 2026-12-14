from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.base import CapabilityInfo
from aicdo.backends.fake import FakeBackend
from aicdo.backends.magical import MagicalBackend
from aicdo.backends.registry import BackendRegistry
from aicdo.core.stages import compatible
from tests.conftest import make_engine


class _Magical(FakeBackend):
    """Fake run, MAGICAL's real Cell creation capability (devices_from)."""

    name = "magical"

    def capabilities(self) -> dict[str, CapabilityInfo]:
        caps = super().capabilities()
        caps["layout.create_from_netlist"] = MagicalBackend().capabilities()[
            "layout.create_from_netlist"
        ]
        return caps


@pytest.mark.parametrize(("pdk", "expect"), [("ihp-sg13g2", "native by default"), ("mock", None)])
async def test_cell_creation_says_where_the_devices_come_from(
    tmp_path: Path, pdk: str, expect: str | None
) -> None:
    reg = BackendRegistry(discover=False)
    reg.register(_Magical)
    eng: Any = make_engine(tmp_path / "p", reg)
    eng.designs.create("a", pdk=pdk, netlist_text="* x\n.subckt a b\nR1 b 0 1k\n.ends\n")
    c = await compatible(eng, "cell", "from_netlist", "magical", eng.designs.get("a"))
    assert c.devices_from == expect
    assert ("devices come from native" in c.reason) == (expect is not None)
    if expect:
        assert "devices=magical" in c.reason  # the option that selects MAGICAL's own devices
