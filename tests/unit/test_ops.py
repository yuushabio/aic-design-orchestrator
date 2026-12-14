from __future__ import annotations

import pytest

from aicdo.ops import OPS, UnknownOperation, get_op, list_ops

REQUIRED = [
    "layout.import_gds",
    "layout.export_gds",
    "layout.export_oasis",
    "layout.create_cell",
    "layout.add_shapes",
    "layout.place_instance",
    "layout.screenshot",
    "schematic.create",
    "schematic.export",
    "netlist.export",
    "netlist.import",
    "generator.generate",
    "generator.list_templates",
    "verify.drc",
    "verify.lvs",
    "verify.pex",
]


def test_required_ops_present() -> None:
    assert set(REQUIRED) <= set(OPS)


@pytest.mark.parametrize("name", REQUIRED)
def test_schemas_and_result_shape(name: str) -> None:
    spec = get_op(name)
    schema = spec.json_schema()
    assert schema["request"]["type"] == "object"
    assert spec.domain == name.split(".")[0]
    res_props = schema["result"]["properties"]
    assert {"ok", "messages", "artifacts"} <= set(res_props)
    r = spec.result_model()
    assert r.ok and r.messages == [] and r.artifacts == []


def test_lookup_and_domains() -> None:
    assert {s.name for s in list_ops("verify")} == {"verify.drc", "verify.lvs", "verify.pex"}
    with pytest.raises(UnknownOperation):
        get_op("nope.nothing")


def test_request_validation() -> None:
    spec = get_op("layout.add_shapes")
    req = spec.request_model.model_validate(
        {
            "layout_path": "a.gds",
            "cell": "c",
            "shapes": [{"kind": "box", "layer": {"layer": 1}, "x1": 0, "y1": 0, "x2": 1, "y2": 1}],
        }
    )
    assert req.shapes[0].kind == "box"  # type: ignore[attr-defined]
    with pytest.raises(ValueError):
        spec.request_model.model_validate({"layout_path": "a", "cell": "c", "shapes": [], "x": 1})
