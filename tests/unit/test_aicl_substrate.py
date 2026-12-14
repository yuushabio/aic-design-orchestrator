# ruff: noqa: F811
"""``substrate_nodes`` on the editor backend: ``abstract import ... --substrate`` (grouped by node
list), ``abstract bind NAME --substrate`` for a reused cell, gated on the editor's
``help abstract``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from aicdo.backends.aicl import AiclBackend, commands, parsers
from aicdo.backends.aicl.client import CommandReply
from aicdo.backends.base import BackendContext
from tests.unit.test_aicl_abstracts import URL, blocks, gen_req, reply
from tests.unit.test_aicl_pinjoin import JoinEditor, ctx, files  # noqa: F401

HELP_SUB = (
    "import CELLS ... [--must-join PINS] [--substrate NODES] | bind NAME [--substrate N|none]"
)
HELP_NO_SUB = "import CELLS ... [--must-join PINS] | bind NAME [SUBCKT] [PORT=PIN ...]"


class SubEditor(JoinEditor):
    def __init__(self, *, sub: bool = True, listed_substrate: bool = False) -> None:
        super().__init__()
        self.sub, self.listed_substrate = sub, listed_substrate
        self.substrate: dict[str, str] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        cmd: str = json.loads(request.content)["command"]
        if cmd == "help abstract":
            self.sent.append({"command": cmd})
            return httpx.Response(
                200, json=reply([("plain", HELP_SUB if self.sub else HELP_NO_SUB)])
            )
        if cmd == "ls designs" and self.listed_substrate:
            self.sent.append({"command": cmd})
            head = "design          kind      terminals          substrate   cells"
            rows = [
                f"{n:<16}{k:<10}{', '.join(t):<19}{self.substrate.get(n, '-'):<12}3"
                for n, (k, t) in self.designs.items()
            ]
            return httpx.Response(200, json=reply([("plain", r) for r in [head, *rows]]))
        res = super().__call__(request)
        words = cmd.split()
        if "--substrate" in words:
            nodes = words[words.index("--substrate") + 1]
            if cmd.startswith("abstract bind"):
                self.substrate[words[2].strip("'")] = nodes
            else:
                for w in words[2:]:
                    if "=" in w:
                        self.substrate[w.split("=")[0].strip("'")] = nodes
        return res


def _blocks(files: dict[str, Path]) -> list[Any]:
    bl = blocks(files)
    bl[0] = bl[0].model_copy(update={"substrate_nodes": ["B"]})  # inv_a; nand_a is not named
    return bl


@pytest.fixture
def candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(self: Any, blocks: Any, ctx: Any, pdk: Any, work: Any) -> Any:
        return {}, []

    monkeypatch.setattr(AiclBackend, "_join_candidates", fake)


def test_command_builders() -> None:
    assert commands.substrate_flag(["B", "NB"]) == " --substrate B,NB"
    assert commands.substrate_flag([]) == ""
    assert (
        commands.bind_substrate_command("rv_rppd", ["B"]) == "abstract bind rv_rppd --substrate B"
    )
    assert commands.bind_substrate_command("x", []) == "abstract bind x --substrate none"


def test_designs_listing_reads_the_substrate_column() -> None:
    rep = CommandReply.from_json(
        "x",
        reply([
            ("plain", "design   kind      terminals   must-join   substrate   cells"),
            ("plain", "rv_r     abstract  1, 2        -           B           1"),
            ("plain", "rv_n     abstract  D, G        -           -           1"),
        ]),
    )  # fmt: skip
    rows = parsers.parse_designs(rep)
    assert rows["rv_r"].substrate == ["B"] and rows["rv_n"].substrate == []


@respx.mock
async def test_substrate_is_imported_per_node_list(
    ctx: BackendContext,
    files: dict[str, Path],
    candidates: None,  # noqa: F811
) -> None:
    ed = SubEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", gen_req(files, _blocks(files)), ctx)
    assert res.ok, res.messages
    imports = ed.imports()
    assert len(imports) == 2  # one per distinct substrate list
    assert any("inv_a=inv_a" in c and "nand_a" not in c and c.endswith("--substrate B")
               for c in imports)  # fmt: skip
    assert any("nand_a=nand_a" in c and "--substrate" not in c for c in imports)
    assert not any("has no `abstract" in m for m in res.messages)


@respx.mock
async def test_an_editor_without_substrate_gets_a_warning_and_no_flag(
    ctx: BackendContext,
    files: dict[str, Path],
    candidates: None,  # noqa: F811
) -> None:
    ed = SubEditor(sub=False)
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", gen_req(files, _blocks(files)), ctx)
    assert res.ok, res.messages
    assert not any("--substrate" in c for c in ed.commands)
    assert any(
        m.startswith("warning:") and "--substrate" in m and "inv_a: B" in m for m in res.messages
    ), res.messages


@respx.mock
async def test_a_reused_cell_with_other_substrate_nodes_is_bound(
    ctx: BackendContext,
    files: dict[str, Path],
    candidates: None,  # noqa: F811
) -> None:
    ed = SubEditor(listed_substrate=True)
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    assert (
        await AiclBackend().handle("generator.generate", gen_req(files, _blocks(files)), ctx)
    ).ok
    n_imports = len(ed.imports())
    # the same cells again (not replaced): the editor already lists inv_a on B, nothing to bind
    again = await AiclBackend().handle("generator.generate", gen_req(files, _blocks(files)), ctx)
    assert again.ok and len(ed.imports()) == n_imports
    assert not any(c.startswith("abstract bind") for c in ed.commands)
    # other nodes wanted: a bind, no import
    other = [b.model_copy(update={"substrate_nodes": ["B", "NB"]}) for b in _blocks(files)[:1]]
    other += blocks(files)[1:]
    res = await AiclBackend().handle("generator.generate", gen_req(files, other), ctx)
    assert res.ok, res.messages
    assert "abstract bind inv_a --substrate B,NB" in ed.commands
    assert len(ed.imports()) == n_imports
