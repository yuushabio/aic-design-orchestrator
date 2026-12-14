"""What each backend and plugin declares as the parameters of a stage action: its own options
and the constraint kinds it consumes (`aicdo.ir.constraint_schema`). A kind that is not declared
is never shown; the forms are built from these schemas only."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from aicdo.backends.aicl import AiclBackend
from aicdo.backends.align import AlignBackend
from aicdo.backends.base import BackendContext
from aicdo.backends.magical import MagicalBackend
from aicdo.backends.native import NativeBackend
from aicdo.cli.render import algorithm_options_table, algorithms_table
from aicdo.core.stages import feature_fields
from aicdo.ir.constraint_schema import (
    KINDS,
    bound_kinds,
    constraint_fields,
    option_properties,
    with_constraints,
)
from aicdo.ops.catalogue import get_op
from aicdo.plugins import Placer, get_plugin_registry


def _ctx(tmp_path: Path) -> BackendContext:
    return BackendContext(project_root=tmp_path, run_dir=tmp_path / "run")


def test_every_kind_has_a_bound_widget_field() -> None:
    fields = constraint_fields(KINDS)
    assert list(fields) == list(KINDS)
    for kind, f in fields.items():
        assert f["x-bind"] == f"constraints.{kind}"
        assert f["x-widget"] in ("rows", "names")
        assert f["title"] and f["type"] == "array"
        assert "$ref" not in str(f)  # self-contained: survives flat_schema and any transport
    pairs = fields["symmetry_pairs"]["items"]["properties"]
    assert pairs["a"]["x-widget"] == "names" and pairs["a"]["x-names"] == "devices"
    assert fields["symmetric_nets"]["items"]["properties"]["net_a"]["x-names"] == "nets"
    assert fields["self_symmetric"]["items"] == {"type": "string"}


def test_matching_groups_field_lists_the_backends_styles_and_path() -> None:
    plain = constraint_fields(["matching_groups"])["matching_groups"]["items"]["properties"]
    assert plain["style"]["enum"] == ["none"] and "path" not in plain
    f = constraint_fields(["matching_groups"], styles=["linear", "common_centroid"], path=True)
    item = f["matching_groups"]["items"]
    assert item["properties"]["style"]["enum"] == ["linear", "common_centroid"]
    assert item["properties"]["style"]["default"] == "linear"
    assert item["properties"]["path"]["x-widget"] == "instance-path"
    assert item["properties"]["devices"]["minItems"] == 2
    assert item["properties"]["devices"]["x-exclusive"] is True
    with pytest.raises(ValueError, match="zigzag"):
        constraint_fields(["matching_groups"], styles=["zigzag"])
    with pytest.raises(ValueError, match="no form field"):
        constraint_fields(["telepathy"])


def test_with_constraints_keeps_options_first_and_reports_kinds() -> None:
    schema = {"type": "object", "properties": {"gap_um": {"type": "number"}}}
    out = with_constraints(schema, ["symmetry_pairs", "ordering"])
    assert list(out["properties"]) == ["gap_um", "symmetry_pairs", "ordering"]
    assert bound_kinds(out) == ["symmetry_pairs", "ordering"]
    assert list(option_properties(out)) == ["gap_um"]
    assert bound_kinds(schema) == [] and bound_kinds(None) == []


def test_a_plugin_declares_constraints_with_a_class_attribute() -> None:
    class Opts(BaseModel):
        gap_um: float = 0.2

    class Mine(Placer):
        name = "mine"
        Options = Opts
        constraints = ("symmetry_pairs", "matching_groups")
        matching_styles = ("interdigitated",)

    class Plain(Placer):
        name = "plain"
        Options = Opts

    schema = Mine().options_schema()
    assert list(schema["properties"]) == ["gap_um", "symmetry_pairs", "matching_groups"]
    style = schema["properties"]["matching_groups"]["items"]["properties"]["style"]
    assert style["enum"] == ["interdigitated"]
    assert bound_kinds(Plain().options_schema()) == []
    # the constraint fields are not options: the model still parses the plain options
    assert Mine().parse_options({"gap_um": 1.0}).model_dump() == {"gap_um": 1.0}


def test_reference_plugins_declare_what_they_read(tmp_path: Path) -> None:
    reg = get_plugin_registry(tmp_path)
    kinds = {
        (p.kind, p.name): bound_kinds(p.options_schema)
        for p in [*reg.list_plugins("placer"), *reg.list_plugins("router")]
    }
    assert kinds[("placer", "rows")] == ["symmetry_pairs", "matching_groups"]
    assert kinds[("placer", "anneal")] == ["symmetry_pairs"]
    assert kinds[("router", "maze")] == ["symmetric_nets", "self_symmetric_nets", "net_constraints"]


async def _cell(backend: Any, tmp_path: Path) -> dict[str, list[str]]:
    algos = await backend.algorithms("cell", _ctx(tmp_path))
    return {a.name: bound_kinds(a.options_schema) for a in algos}


async def test_backends_declare_only_the_constraints_they_consume(tmp_path: Path) -> None:
    # native: the devices only; its placers and routers (plugins) declare their own
    assert await _cell(NativeBackend(), tmp_path) == {"ihp_pcells": []}
    # the AICL editor builds groups with its composers, without a subcircuit path
    (aicl,) = await AiclBackend().algorithms("cell", _ctx(tmp_path))
    assert bound_kinds(aicl.options_schema) == ["matching_groups"]
    item = aicl.options_schema["properties"]["matching_groups"]["items"]["properties"]
    assert item["style"]["enum"] == ["interdigitated", "common_centroid"] and "path" not in item
    # ALIGN reads its constraints at create time
    (align,) = await AlignBackend().algorithms("cell", _ctx(tmp_path))
    assert bound_kinds(align.options_schema) == [
        "symmetry_pairs",
        "matching_groups",
        "symmetric_nets",
    ]
    item = align.options_schema["properties"]["matching_groups"]["items"]["properties"]
    assert item["style"]["enum"] == ["none", "common_centroid", "interdigitated"]
    for kind in ("placer", "router"):
        for a in await AlignBackend().algorithms(kind, _ctx(tmp_path)):
            assert bound_kinds(a.options_schema) == []
    # MAGICAL writes the symmetry pairs before IdeaPlaceEx runs
    magical = MagicalBackend()
    (placer,) = await magical.algorithms("placer", _ctx(tmp_path))
    assert bound_kinds(placer.options_schema) == ["symmetry_pairs"]
    (router,) = await magical.algorithms("router", _ctx(tmp_path))
    assert bound_kinds(router.options_schema) == []


def test_request_fields_say_who_fills_or_takes_them() -> None:
    for op in ("layout.create_from_netlist", "layout.place", "layout.route"):
        props = get_op(op).request_model.model_json_schema()["properties"]
        assert props["constraints"]["x-filled-by"] == "design"
    route = get_op("layout.route").request_model.model_json_schema()["properties"]
    assert route["fallback_placement"]["x-filled-by"] == "engine"
    assert route["dump_problem"]["x-feature"] == "dump_problem"
    assert "native" not in route["dump_problem"]["description"]
    assert feature_fields("layout.place") == {
        "dump_problem": "dump_problem",
        "load_solution": "load_solution",
    }
    assert feature_fields("netlist.from_template") == {"standard_spice": "netlist_dialect"}
    assert feature_fields("layout.create_from_netlist") == {"abstracts": "abstracts"}
    assert route["abstracts"]["x-filled-by"] == "design"
    # the native engine declares the features of the fields it takes
    caps = NativeBackend().capabilities()
    for op in ("layout.place", "layout.route"):
        assert all(caps[op].features.get(f) for f in feature_fields(op).values())


async def test_cli_lists_constraints_apart_from_options(tmp_path: Path) -> None:
    (align,) = await AlignBackend().algorithms("cell", _ctx(tmp_path))
    table = algorithm_options_table(align)
    kinds = dict(zip(table.columns[0].cells, table.columns[1].cells, strict=True))
    assert kinds["symmetry_pairs"] == "constraint" and kinds["quantize"] == "boolean"
    counts = algorithms_table([("cell", align)])
    assert list(counts.columns[3].cells) == [str(len(option_properties(align.options_schema)))]
