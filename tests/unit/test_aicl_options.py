"""The editor's real `options schema` as form schemas, and list-valued request options."""

from __future__ import annotations

from typing import Any

import pytest

from aicdo.backends.aicl import algorithms, commands
from aicdo.backends.aicl.algorithms import AlgorithmOptionError
from aicdo.ir.layoutref import LayoutRef
from aicdo.ops.catalogue import RouteRequest
from tests.unit.test_aicl_structured import as_reply, catalogue

LAYOUT = LayoutRef(kind="session", backend="aicl-copilot-studio", canvas="c")


def atlas() -> dict[str, dict[str, Any]]:
    atlas = next(a for a in catalogue()["router"] if a.name == "ATLAS_ROUTER")
    props: dict[str, dict[str, Any]] = atlas.options_schema["properties"]
    return props


def test_real_schema_kinds_map_to_form_types() -> None:
    p = atlas()
    assert p["flatten"]["type"] == "boolean" and p["flatten"]["default"] is True  # checkbox
    assert p["power_mode"]["enum"] == ["none", "mesh", "rail", "ring"]
    assert p["power_mode"]["x-section"] == "Power"
    # list-like kinds are string arrays; pairs are one 'a,b; c,d' string
    assert p["layers"]["type"] == "array" and p["layers"]["items"] == {"type": "string"}
    assert p["keep"]["type"] == "array"
    assert p["symmetric_nets"]["type"] == "string" and p["symmetric_nets"]["x-aicl-kind"] == "pairs"
    # a choice of [true, false, "observe"] is an on|off|observe enum, not "true"/"false"
    assert p["matched_symmetric_nets"]["enum"] == ["on", "off", "observe"]
    assert p["matched_symmetric_nets"]["default"] == "on"


def test_every_real_option_has_a_known_form_type() -> None:
    for kind in ("placer", "router"):
        for alg in catalogue()[kind]:
            for key, prop in alg.options_schema["properties"].items():
                assert prop["type"] in {"integer", "number", "boolean", "string", "array"}, key


def test_route_accepts_list_values_in_options() -> None:
    req = RouteRequest(
        layout=LAYOUT,
        options={"router.layers": ["Metal4", "Metal5"], "router.power_mode": "rail"},
    )
    assert req.options["router.layers"] == ["Metal4", "Metal5"]
    steps = commands.route_steps(req, {"router": catalogue()["router"]})
    assert steps[-1] == "route layers=Metal4,Metal5 power_mode=rail"


def test_list_and_pair_values_become_command_words() -> None:
    cat = catalogue()["router"]
    args = algorithms.algorithm_args(
        cat,
        "router",
        None,
        {
            "router.symmetric_nets": [["inp", "inn"], ["outp", "outn"]],
            "router.keep": ["a", "sub/b"],
            "router.matched_symmetric_nets": "off",
        },
    )
    assert args == " symmetric_nets='inp,inn; outp,outn' keep=a,sub/b matched_symmetric_nets=off"


@pytest.mark.parametrize(
    "given,word", [(True, "on"), ("true", "on"), (False, "off"), ("observe", "observe")]
)
def test_on_off_choices_accept_booleans(given: object, word: str) -> None:
    args = algorithms.algorithm_args(
        catalogue()["router"], "router", None, {"router.matched_symmetric_nets": given}
    )
    assert args == f" matched_symmetric_nets={word}"


def test_bad_list_values_are_refused() -> None:
    with pytest.raises(AlgorithmOptionError, match="flat list"):
        algorithms.algorithm_args(
            catalogue()["router"], "router", None, {"router.layers": [["a"], ["b"]]}
        )
    with pytest.raises(AlgorithmOptionError, match="not one of"):
        algorithms.algorithm_args(
            catalogue()["router"], "router", None, {"router.matched_symmetric_nets": "maybe"}
        )


def test_without_a_catalogue_lists_are_still_joined() -> None:
    assert algorithms.algorithm_args(None, "router", None, {"router.layers": ["M4", "M5"]}) == (
        " layers=M4,M5"
    )


def test_recorded_schema_has_no_token() -> None:
    """Guards the fixture (no token in it)."""
    reply = as_reply("options_schema.json")
    assert "aicl_" not in reply.text
    data = algorithms.parse_schema(reply)
    assert data is not None
    assert {a["name"]: len(a["options"]) for a in data["routers"]} == {
        "ATLAS_ROUTER": 12,
        "DIRECT_ROUTER": 9,
    }
