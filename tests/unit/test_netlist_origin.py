"""The Netlist stage records the template run that made the design netlist; Cell creation of a
template-driven backend takes the template and parameters from it (`with_netlist_origin`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from aicdo.core.design import Design, DesignStore
from aicdo.core.stages import apply_result, get_stage, with_netlist_origin

NET = "* t\n.subckt t a b\nR1 a b 1k\n.ends\n"


def made_from_template(tmp_path: Path) -> tuple[DesignStore, Design]:
    store = DesignStore(tmp_path / "d")
    design = store.create("x", pdk="ihp-sg13g2")
    sp = tmp_path / "t.sp"
    sp.write_text(NET)
    req: dict[str, Any] = {"template": "ota_5t", "params": {"seg_in": 6}}
    apply_result(
        store, design, "netlist", get_stage("netlist").action("from_template"), "job7", "bag",
        req, req, {"ok": True, "artifacts": [{"kind": "spice", "path": str(sp)}]}, None,
    )  # fmt: skip
    return store, design


def test_from_template_records_the_origin(tmp_path: Path) -> None:
    _, design = made_from_template(tmp_path)
    org = design.netlist_origin
    assert org is not None and org.template == "ota_5t" and org.params == {"seg_in": 6}
    assert org.job == "job7" and org.backend == "bag" and org.sha256


def test_a_cell_request_without_a_template_takes_the_netlist_stages(tmp_path: Path) -> None:
    store, design = made_from_template(tmp_path)
    req, notes = with_netlist_origin(store, design, {"options": {"mode": "rows"}})
    opts = req["options"]
    assert opts["mode"] == "rows" and opts["specs_file"] == "ota_5t"
    assert json.loads(opts["params"]) == {"seg_in": 6}
    assert opts["netlist_origin"] == "template" and notes == []
    # no options at all (template mode) works the same
    req, _ = with_netlist_origin(store, design, {})
    assert req["options"]["specs_file"] == "ota_5t"


def test_an_edited_netlist_is_marked_stale(tmp_path: Path) -> None:
    store, design = made_from_template(tmp_path)
    path = store.netlist_path(design)
    assert path is not None
    path.write_text(NET.replace("1k", "2k"))
    req, _ = with_netlist_origin(store, design, {})
    assert req["options"]["netlist_origin"] == "template-edited"


def test_an_explicit_template_is_an_override_and_warns(tmp_path: Path) -> None:
    store, design = made_from_template(tmp_path)
    req, notes = with_netlist_origin(store, design, {"options": {"specs_file": "inv_analog"}})
    assert req["options"] == {"specs_file": "inv_analog"}  # nothing filled in
    assert len(notes) == 1 and notes[0].startswith("warning:") and "ota_5t" in notes[0]
    same, notes = with_netlist_origin(store, design, {"options": {"specs_file": "ota_5t"}})
    assert notes == [] and "netlist_origin" not in same["options"]


def test_no_record_changes_nothing(tmp_path: Path) -> None:
    store = DesignStore(tmp_path / "d")
    design = store.create("y", netlist_text=NET)
    req: dict[str, Any] = {"options": {"mode": "rows"}}
    assert with_netlist_origin(store, design, req) == (req, [])


def test_another_netlist_source_clears_the_origin(tmp_path: Path) -> None:
    store, design = made_from_template(tmp_path)
    src = tmp_path / "n.sp"
    src.write_text(NET)
    apply_result(
        store, design, "netlist", get_stage("netlist").action("import"), "j2", "fake",
        {}, {"path": str(src)}, {"ok": True}, None,
    )  # fmt: skip
    assert design.netlist_origin is None


def test_netlist_file_defaults_to_the_template_name(tmp_path: Path) -> None:
    store, design = made_from_template(tmp_path)
    assert design.netlist == "ota_5t.sp"
    assert store.resolve_file("x", "ota_5t.sp").read_text() == NET
    assert not store.resolve_file("x", "netlist.sp").exists()


def _run(store: DesignStore, design: Design, tmp_path: Path, req: dict[str, Any]) -> None:
    sp = tmp_path / "t.sp"
    sp.write_text(NET)
    apply_result(
        store, design, "netlist", get_stage("netlist").action("from_template"), "j", "bag",
        req, req, {"ok": True, "artifacts": [{"kind": "spice", "path": str(sp)}]}, None,
    )  # fmt: skip


def test_netlist_file_from_the_request_and_collisions(tmp_path: Path) -> None:
    import pytest

    from aicdo.core.design import NetlistFileExists
    from aicdo.core.stages import check_netlist_target

    store, design = made_from_template(tmp_path)
    _run(store, design, tmp_path, {"template": "ota_5t", "netlist_file": "amp"})
    assert design.netlist == "amp.sp" and not store.resolve_file("x", "ota_5t.sp").exists()
    store.save_file("x", "other.sp", b"* mine\n")
    with pytest.raises(NetlistFileExists):
        check_netlist_target(store, design, {"template": "ota_5t", "netlist_file": "other.sp"})
    check_netlist_target(store, design, {"template": "ota_5t", "netlist_file": "amp.sp"})
    with pytest.raises(NetlistFileExists):
        store.write_netlist(design, NET, file="other.sp")
    assert store.resolve_file("x", "other.sp").read_text() == "* mine\n"
