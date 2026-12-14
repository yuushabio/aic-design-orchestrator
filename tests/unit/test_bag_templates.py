"""BAG templates as the UI sees them: names, labels, the never-empty cell generator list and the
message a layout request without a template gets."""

from __future__ import annotations

import shutil
from pathlib import Path

from aicdo.backends.bag import BagBackend, scan_templates, template_names
from aicdo.backends.base import BackendContext
from aicdo.ops.catalogue import CreateFromNetlistRequest
from tests.unit.test_bag import FIX, ctx_for, make_home


def add_schematic_only(home: Path) -> None:
    sch = home / "ws" / "data" / "pkg" / "specs_gen" / "inv_sch"
    sch.mkdir()
    shutil.copy(FIX / "inv_sch_gen.yaml", sch / "gen.yaml")


def test_template_names() -> None:
    assert template_names("data/bag3_digital/specs_gen/inv/gen.yaml") == ("bag3_digital", "inv")
    assert template_names("data/bag3_digital/specs_gen/inv_tap/gen.yaml") == (
        "bag3_digital",
        "inv_tap",
    )
    assert template_names("data/pkg/specs_gen/amps/ota_5t.yaml") == ("pkg", "amps/ota_5t")
    assert template_names("gen.yaml") == ("", "gen")


def test_scan_templates_names_and_params(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    add_schematic_only(home)
    t = {x.label: x for x in scan_templates(home)}
    assert set(t) == {"inv", "inv_sch"}
    assert t["inv"].package == "pkg" and t["inv"].params is not None
    assert t["inv"].params["seg"] == 2
    assert t["inv_sch"].schematic_only and t["inv_sch"].description.startswith("[schematic-only]")


async def test_cell_generators_are_labelled_by_template(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    algs = await BagBackend().algorithms("cell", ctx_for(tmp_path, home))
    # the "devices" and "rows" modes (one cell per device / per row) come after the templates; they
    # are not templates
    assert [a.name for a in algs][-2:] == ["devices", "rows"]
    algs = [a for a in algs if a.name not in ("devices", "rows")]
    assert [a.label for a in algs] == ["pkg/inv"]
    assert algs[0].default and algs[0].available
    assert algs[0].options_schema["x-request"] == {
        "specs_file": str(home / "ws" / "data" / "pkg" / "specs_gen" / "inv" / "gen.yaml")
    }


async def test_cell_generators_never_empty(tmp_path: Path) -> None:
    """An installed BAG without specs still lists one (unavailable) entry naming the path."""
    home = make_home(tmp_path)
    shutil.rmtree(home / "ws" / "data")
    algs = await BagBackend().algorithms("cell", ctx_for(tmp_path, home))
    algs = [a for a in algs if a.name not in ("devices", "rows")]
    assert len(algs) == 1 and not algs[0].available
    assert str(home / "ws" / "data") in (algs[0].reason or "")
    # an IHP design without the IHP workspace says the workspace is missing
    ctx = BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        pdk="ihp-sg13g2",
        settings={"bag_home": str(home)},
    )
    algs = await BagBackend().algorithms("cell", ctx)
    assert "ws_ihp/ is not installed" in (algs[0].reason or "")


async def test_create_from_netlist_message_lists_layout_templates(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    add_schematic_only(home)
    req = CreateFromNetlistRequest(netlist_text="* n\n.end\n", name="c")
    res = await BagBackend().handle("layout.create_from_netlist", req, ctx_for(tmp_path, home))
    assert not res.ok
    msg = res.messages[0]
    assert "ignores the netlist" in msg
    assert "data/pkg/specs_gen/inv/gen.yaml" in msg
    assert "inv_sch" not in msg  # schematic-only specs cannot make a layout
    # no specs at all: the message names the workspace that was searched
    shutil.rmtree(home / "ws" / "data")
    res = await BagBackend().handle("layout.create_from_netlist", req, ctx_for(tmp_path, home))
    assert "No layout templates were found under" in res.messages[0]
