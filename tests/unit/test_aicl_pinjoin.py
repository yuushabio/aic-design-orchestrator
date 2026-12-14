"""``pin_join``: AICL's ``--must-join`` for label-only ties, with the relabelling as fallback."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from aicdo.backends.aicl import AiclBackend, parsers, splitpins
from aicdo.backends.aicl.client import AbstractError, CommandReply
from aicdo.backends.base import BackendContext
from aicdo.ir.abstract import AbstractBlock
from tests.unit.test_aicl_abstracts import (
    CDL,
    GDS,
    TOP,
    URL,
    FakeEditor,
    blocks,
    gen_req,
    reply,
)

HELP_NEW = "abstract families | scan ... | import CELLS ... [--must-join PINS] | bind NAME ..."
HELP_OLD = "abstract families | scan ... | import CELLS ... | bind NAME [SUBCKT] [PORT=PIN ...]"
JOIN_WARN = (
    "Abstract cell ({d}): join_pins {p}: 2 groups of its pieces could not be joined inside "
    "the cell (every strap and via stack up to the cap is blocked); its pieces stay apart"
)


class JoinEditor(FakeEditor):
    """FakeEditor that knows ``--must-join`` (or not), keeps ``join_pins`` per design."""

    def __init__(self, *, new: bool = True, listed: bool = True, unjoinable: tuple[str, ...] = ()):
        super().__init__()
        self.new, self.listed, self.unjoinable = new, listed, unjoinable
        self.join: dict[str, list[str]] = {}

    def _report(self, name: str, pins: list[str]) -> list[tuple[str, str]]:
        lines: list[tuple[str, str]] = []
        for p in pins:
            if p in self.unjoinable:
                lines.append(("warn", JOIN_WARN.format(d=name, p=p)))
            else:
                lines.append(("ok", f"{name}: {p}: joined inside the cell"))
        return lines

    def __call__(self, request: httpx.Request) -> httpx.Response:
        cmd: str = json.loads(request.content)["command"]
        words = cmd.split()
        if cmd == "help abstract":
            self.sent.append({"command": cmd})
            return httpx.Response(200, json=reply([("plain", HELP_NEW if self.new else HELP_OLD)]))
        flag = words.index("--must-join") if "--must-join" in words else -1
        pins = [] if flag < 0 or words[flag + 1] == "none" else words[flag + 1].split(",")
        if flag >= 0 and not self.new:
            self.sent.append({"command": cmd})
            return httpx.Response(200, json=reply([("error", "unknown option --must-join")], False))
        if cmd.startswith("abstract bind") and flag >= 0:
            self.sent.append({"command": cmd})
            self.join[words[2].strip("'")] = [p for p in pins if p not in self.unjoinable]
            return httpx.Response(200, json=reply(self._report(words[2].strip("'"), pins)))
        if cmd == "ls designs" and self.listed:
            self.sent.append({"command": cmd})
            head = "design          kind      terminals          must-join   cells"
            rows = [
                f"{n:<16}{k:<10}{', '.join(t):<19}{', '.join(self.join.get(n, [])) or '-':<12}3"
                for n, (k, t) in self.designs.items()
            ]
            return httpx.Response(200, json=reply([("plain", r) for r in [head, *rows]]))
        res = super().__call__(request)
        if cmd.startswith("abstract import") and flag >= 0:
            data = json.loads(res.content)
            cells = [w.split("=")[0].strip("'") for w in words[2:] if "=" in w]
            for c in cells:
                self.join[c] = [p for p in pins if p not in self.unjoinable]
                data["lines"] += [{"kind": k, "text": t} for k, t in self._report(c, pins)]
            return httpx.Response(200, json=data)
        return res

    def imports(self) -> list[str]:
        return [c for c in self.commands if c.startswith("abstract import")]


@pytest.fixture
def ctx(tmp_path: Path) -> BackendContext:
    return BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / "run",
        pdk="ihp-sg13g2",
        settings={"url": URL, "token": "aicl_abc_secret", "abstract_name": "{cell}"},
    )


@pytest.fixture
def files(tmp_path: Path) -> dict[str, Path]:
    gds = tmp_path / "cells.gds"
    gds.write_bytes(GDS)
    cdl = tmp_path / "cells.cdl"
    cdl.write_text(CDL)
    top = tmp_path / "top.spice"
    top.write_text(TOP)
    return {"gds": gds, "cdl": cdl, "top": top}


@pytest.fixture
def candidates(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """The KLayout analysis result (design -> split pin labels); the tests set it."""
    found: dict[str, list[str]] = {}

    async def fake(self: Any, blocks: Any, ctx: Any, pdk: Any, work: Any) -> Any:
        return dict(found), []

    monkeypatch.setattr(AiclBackend, "_join_candidates", fake)
    return found


@pytest.fixture
def relabel_calls(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Replace the KLayout relabelling: marks VDD of inv_a as split into VDD / VDD__1."""
    calls: list[Any] = []

    async def fake(
        self: Any, blks: list[AbstractBlock], ctx: Any, pdk: Any, work: Any, only: Any = None
    ) -> splitpins.SplitOutcome:
        calls.append(only)
        out = splitpins.SplitOutcome(blocks=list(blks))
        names = [b.design_name for b in blks if b.design_name == "inv_a"]
        if names and (only is None or "VDD" in only.get("inv_a", [])):
            pin = splitpins.PinSplit("VDD", ["VDD", "VDD__1"])
            out.splits["inv_a"] = splitpins.BlockSplit(
                "inv_a", [pin], ["Y", "A", "VDD", "VSS"], {"VDD": ["VDD__1"]}
            )
            out.messages.append("abstract inv_a: split VDD into 2 pins (VDD, VDD__1)")
        return out

    monkeypatch.setattr(AiclBackend, "_split_pins", fake)
    return calls


def _gen(files: dict[str, Path], **kw: Any) -> Any:
    return gen_req(files, blocks(files), **kw)


def _top_sent(ed: FakeEditor) -> str:
    for body in ed.sent:
        for name, data in (body.get("files") or {}).items():
            if name.endswith(".spice") and isinstance(data, str):
                return data
    raise AssertionError("no top netlist was sent")


# ------------------------------------------------------------------ parsers


def test_parse_join_report_lines() -> None:
    rep = CommandReply.from_json(
        "x",
        reply(
            [
                ("ok", "imported inv_a"),
                ("warn", JOIN_WARN.format(d="inv_a", p="VDD")),
                ("ok", "inv_a: VSS: joined inside the cell"),
                ("ok", "inv_a: VSS: its pieces are joined inside the cell already"),
            ]
        ),
    )
    out = parsers.parse_join_report(rep)
    assert out.joined == {"inv_a": ["VSS", "VSS"]}
    assert list(out.failed["inv_a"]) == ["VDD"] and "2 groups" in out.failed["inv_a"]["VDD"]
    assert len(out.matched) == 3


@pytest.mark.parametrize("column", ["must-join", "join_pins"])
def test_parse_designs_with_and_without_join_pins(column: str) -> None:
    rows = [
        f"design   kind      terminals      {column:<10} cells",
        "inv_a    abstract  Y, A, VDD      VDD, VSS   3",
        "nand_a   abstract  Y, A, VSS      -          3",
    ]
    rep = CommandReply.from_json("x", reply([("plain", r) for r in rows]))
    got = parsers.parse_designs(rep)
    assert got["inv_a"].join_pins == ["VDD", "VSS"] and got["inv_a"].terminals == ["Y", "A", "VDD"]
    assert got["nand_a"].join_pins == []
    old = CommandReply.from_json(
        "x",
        reply(
            [
                ("plain", "design  kind      terminals  cells"),
                ("plain", "q       abstract  Y          3"),
            ]
        ),
    )
    assert parsers.parse_designs(old)["q"].join_pins is None


def test_parse_import_failures_names_the_cells() -> None:
    rep = CommandReply.from_json(
        "x",
        reply(
            [
                ("ok", "imported inv_a"),
                ("warn", "inv_b: design exists, skipped"),
                ("error", "inv_c: imported nothing"),
                ("error", "2 cell(s) not imported: inv_c, nand_a"),
            ],
            False,
        ),
    )
    assert parsers.parse_import_failures(rep) == ["inv_c", "nand_a"]
    skipped = CommandReply.from_json("x", reply([("warn", "inv_b: design exists, skipped")]))
    assert parsers.parse_import_failures(skipped) == []


@pytest.mark.parametrize(
    ("options", "settings", "mode"),
    [
        ({}, {}, "must_join"),
        ({"pin_join": "relabel"}, {}, "relabel"),
        ({}, {"pin_join": "off"}, "off"),
        ({"pin_join": "must-join"}, {"pin_join": "off"}, "must_join"),
        ({"split_label_pins": False}, {}, "off"),
        ({}, {"split_label_pins": "false"}, "off"),
        ({"split_label_pins": True}, {}, "must_join"),
        ({"pin_join": "relabel", "split_label_pins": False}, {}, "relabel"),
        ({}, {"split_label_pins": False, "pin_join": "relabel"}, "relabel"),
    ],
)
def test_pin_join_mode_and_the_old_setting(
    ctx: BackendContext, options: dict[str, Any], settings: dict[str, Any], mode: str
) -> None:
    ctx.settings.update(settings)
    assert AiclBackend._pin_join_mode(ctx, options) == mode


def test_pin_join_mode_rejects_unknown_values(ctx: BackendContext) -> None:
    with pytest.raises(AbstractError, match="pin_join"):
        AiclBackend._pin_join_mode(ctx, {"pin_join": "nope"})


# ------------------------------------------------------------------ must_join


@respx.mock
async def test_import_gets_must_join_and_nothing_is_rewritten(
    ctx: BackendContext, files: dict[str, Path], candidates: dict[str, list[str]]
) -> None:
    candidates.update({"inv_a": ["VDD", "VSS"], "nand_a": ["VSS"]})
    ed = JoinEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", _gen(files), ctx)
    assert res.ok, res.messages
    imports = ed.imports()
    assert len(imports) == 2  # one per distinct --must-join set
    assert any("inv_a=inv_a" in c and c.endswith("--must-join VDD,VSS") for c in imports)
    assert any("nand_a=nand_a" in c and c.endswith("--must-join VSS") for c in imports)
    assert any(m == "abstract inv_a: pin(s) VDD, VSS joined inside the cell (must-join)"
               for m in res.messages)  # fmt: skip
    assert not any("split" in m or "unjoined" in m for m in res.messages)
    assert _top_sent(ed) == TOP  # no extra ports, no rewrite
    assert not any(c.startswith("abstract bind") for c in ed.commands)


@respx.mock
async def test_no_pins_to_join_is_the_plain_import(
    ctx: BackendContext, files: dict[str, Path], candidates: dict[str, list[str]]
) -> None:
    ed = JoinEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", _gen(files), ctx)
    assert res.ok, res.messages
    assert ed.imports() == [
        "abstract import inv_a=inv_a nand_a=nand_a --gds cells.gds --netlist cells.cdl"
        " --process ihpSG13G2"
    ]
    assert "help abstract" not in ed.commands  # nothing to join: no editor check


@respx.mock
@pytest.mark.parametrize(
    ("have", "binds"),
    [
        ({"inv_a": ["VDD"]}, ["abstract bind inv_a --must-join VDD,VSS"]),
        ({"inv_a": ["VDD", "VSS"]}, []),
        ({"inv_a": ["VSS", "VDD"]}, []),
    ],
)
async def test_reused_abstract_is_rebound_when_join_pins_differ(
    ctx: BackendContext,
    files: dict[str, Path],
    candidates: dict[str, list[str]],
    have: dict[str, list[str]],
    binds: list[str],
) -> None:
    candidates["inv_a"] = ["VDD", "VSS"]
    ed = JoinEditor()
    ed.designs = {n: ("abstract", ed.pins[n]) for n in ("inv_a", "nand_a")}
    ed.join = dict(have)
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", _gen(files), ctx)
    assert res.ok, res.messages
    assert not ed.imports() and not any(c.startswith("design delete") for c in ed.commands)
    assert [c for c in ed.commands if c.startswith("abstract bind")] == binds
    assert any("joined inside the cell" in m for m in res.messages) is bool(binds)


@respx.mock
async def test_reused_abstract_with_unlisted_join_pins_is_bound(
    ctx: BackendContext, files: dict[str, Path], candidates: dict[str, list[str]]
) -> None:
    """`ls designs` without a join_pins column: the pins are unknown, so bind."""
    candidates["inv_a"] = ["VDD", "VSS"]
    ed = JoinEditor(listed=False)
    ed.designs = {n: ("abstract", ed.pins[n]) for n in ("inv_a", "nand_a")}
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", _gen(files), ctx)
    assert res.ok, res.messages
    assert [c for c in ed.commands if c.startswith("abstract bind")] == [
        "abstract bind inv_a --must-join VDD,VSS"
    ]


@respx.mock
async def test_reused_abstract_loses_stale_join_pins(
    ctx: BackendContext, files: dict[str, Path], candidates: dict[str, list[str]]
) -> None:
    ed = JoinEditor()
    ed.designs = {n: ("abstract", ed.pins[n]) for n in ("inv_a", "nand_a")}
    ed.join = {"inv_a": ["VDD"]}
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", _gen(files), ctx)
    assert res.ok, res.messages
    assert [c for c in ed.commands if c.startswith("abstract bind")] == [
        "abstract bind inv_a --must-join none"
    ]


@respx.mock
async def test_unjoined_pin_warns_and_falls_back_to_relabel_for_that_pin(
    ctx: BackendContext,
    files: dict[str, Path],
    candidates: dict[str, list[str]],
    relabel_calls: list[Any],
) -> None:
    candidates["inv_a"] = ["VDD", "VSS"]
    ed = JoinEditor(unjoinable=("VDD",))
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", _gen(files), ctx)
    assert res.ok, res.messages
    assert any(
        m.startswith("warning: abstract inv_a: pin VDD: 2 groups") and "could not be joined" in m
        for m in res.messages
    )
    assert relabel_calls == [{"inv_a": ["VDD"]}]  # only the pin that could not be joined
    assert any(m.startswith("note: falling back to pin_join = relabel for inv_a (VDD)")
               for m in res.messages)  # fmt: skip
    imports = [c for c in ed.commands if c.startswith("abstract import")]
    assert imports[0].endswith("--must-join VDD,VSS")
    assert "design delete inv_a" in ed.commands
    assert imports[-1].endswith("--must-join VSS") and "inv_a=inv_a" in imports[-1]
    assert "X1 n a vdd vss vdd inv_a" in _top_sent(ed)  # VDD__1 tied to the VDD net
    assert any("connected the split pins on 1 instance(s)" in m for m in res.messages)
    # The editor's own copy of the warning is not repeated in the build output.
    assert sum("could not be joined" in m for m in res.messages) == 1


@respx.mock
async def test_unjoined_pin_without_a_working_relabel_is_reported(
    ctx: BackendContext,
    files: dict[str, Path],
    candidates: dict[str, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidates["inv_a"] = ["VDD"]

    async def none(self: Any, blks: Any, ctx: Any, pdk: Any, work: Any, only: Any = None) -> Any:
        return splitpins.SplitOutcome(blocks=list(blks), messages=["note: no KLayout"])

    monkeypatch.setattr(AiclBackend, "_split_pins", none)
    ed = JoinEditor(unjoinable=("VDD",))
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", _gen(files), ctx)
    assert res.ok, res.messages
    assert any(
        "pins that could not be joined inside the cell stay apart: inv_a: VDD" in m
        for m in res.messages
    )
    assert _top_sent(ed) == TOP


# ------------------------------------------------------------------ old editor


@respx.mock
async def test_editor_without_must_join_falls_back_to_relabel(
    ctx: BackendContext,
    files: dict[str, Path],
    candidates: dict[str, list[str]],
    relabel_calls: list[Any],
) -> None:
    candidates["inv_a"] = ["VDD"]
    ed = JoinEditor(new=False)
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", _gen(files), ctx)
    assert res.ok, res.messages
    assert any("the editor has no `abstract ... --must-join`" in m for m in res.messages)
    assert relabel_calls == [None]
    assert not any("--must-join" in c for c in ed.imports())
    assert "X1 n a vdd vss vdd inv_a" in _top_sent(ed)


@respx.mock
async def test_unknown_option_error_on_import_falls_back_to_relabel(
    ctx: BackendContext,
    files: dict[str, Path],
    candidates: dict[str, list[str]],
    relabel_calls: list[Any],
) -> None:
    """An editor whose help does not say, but refuses the option."""
    candidates["inv_a"] = ["VDD"]
    ed = JoinEditor(new=False)
    ed_help = ed.__call__

    def lying(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content)["command"] == "help abstract":
            return httpx.Response(200, json=reply([("plain", HELP_NEW)]))
        return ed_help(request)

    respx.post(f"{URL}/api/cmd").mock(side_effect=lying)
    res = await AiclBackend().handle("generator.generate", _gen(files), ctx)
    assert res.ok, res.messages
    assert any("refused `--must-join` (unknown option)" in m for m in res.messages)
    assert not any("--must-join" in c for c in ed.imports()[1:])
    assert "X1 n a vdd vss vdd inv_a" in _top_sent(ed)


# ------------------------------------------------------------------ off / relabel


@respx.mock
@pytest.mark.parametrize("opts", [{"pin_join": "off"}, {"split_label_pins": False}])
async def test_off_neither_analyses_nor_joins(
    ctx: BackendContext,
    files: dict[str, Path],
    candidates: dict[str, list[str]],
    relabel_calls: list[Any],
    opts: dict[str, Any],
) -> None:
    candidates["inv_a"] = ["VDD", "VSS"]
    ed = JoinEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", _gen(files, **opts), ctx)
    assert res.ok, res.messages
    assert not relabel_calls
    assert not any("--must-join" in c for c in ed.commands)
    assert _top_sent(ed) == TOP and not any("joined" in m for m in res.messages)


@respx.mock
async def test_relabel_mode_splits_without_must_join(
    ctx: BackendContext,
    files: dict[str, Path],
    candidates: dict[str, list[str]],
    relabel_calls: list[Any],
) -> None:
    candidates["inv_a"] = ["VDD", "VSS"]
    ed = JoinEditor()
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", _gen(files, pin_join="relabel"), ctx)
    assert res.ok, res.messages
    assert relabel_calls == [None]
    assert not any("--must-join" in c for c in ed.commands)
    assert "X1 n a vdd vss vdd inv_a" in _top_sent(ed)


@respx.mock
async def test_bad_pin_join_value_is_an_error(ctx: BackendContext, files: dict[str, Path]) -> None:
    respx.post(f"{URL}/api/cmd").mock(side_effect=JoinEditor())
    res = await AiclBackend().handle("generator.generate", _gen(files, pin_join="x"), ctx)
    assert not res.ok and "pin_join" in res.messages[0]


def test_must_join_options_are_in_the_vendored_command_table(files: dict[str, Path]) -> None:
    from aicdo.backends.aicl import commands
    from tests.unit.test_aicl import TABLE

    group = commands.group_abstracts(blocks(files))[0]
    for stmt in (
        group.import_(group.blocks, "ihpSG13G2", ["VDD", "VSS"]),
        commands.bind_join_command("inv_a", ["VDD"]),
        commands.bind_join_command("inv_a", []),
    ):
        spec = TABLE[stmt.split()[0]]
        for w in stmt.split():
            if w.startswith("--"):
                assert w[2:] in spec["valued"] + spec["flags"], stmt
    assert commands.bind_join_command("inv_a", []) == "abstract bind inv_a --must-join none"


# ------------------------------------------------------------------ import ok:false


class FailingImport(JoinEditor):
    """`abstract import` answers ok:false, "N cell(s) not imported: X" last (as the editor does)."""

    def __init__(self, *, kind: str = "error", **kw: Any) -> None:
        super().__init__(**kw)
        self.kind = kind

    def __call__(self, request: httpx.Request) -> httpx.Response:
        cmd: str = json.loads(request.content)["command"]
        if cmd.startswith("abstract import"):
            self.sent.append({"command": cmd})
            lines = [
                ("ok", "imported nand_a"),
                ("warn", "inv_b: design exists, skipped"),
                (self.kind, "inv_a: no matching cell"),
                (self.kind, "1 cell(s) not imported: inv_a"),
            ]
            return httpx.Response(200, json=reply(lines, False))
        return super().__call__(request)


@respx.mock
@pytest.mark.parametrize("kind", ["error", "plain"])
async def test_import_ok_false_names_the_failed_cells(
    ctx: BackendContext,
    files: dict[str, Path],
    candidates: dict[str, list[str]],
    kind: str,
) -> None:
    ed = FailingImport(kind=kind)
    respx.post(f"{URL}/api/cmd").mock(side_effect=ed)
    res = await AiclBackend().handle("generator.generate", _gen(files), ctx)
    assert not res.ok
    msg = " ".join(res.messages)
    assert "not imported: inv_a" in msg and "imported: nand_a" in msg, msg


@respx.mock
async def test_import_skipped_cell_is_only_a_warning(
    ctx: BackendContext, files: dict[str, Path], candidates: dict[str, list[str]]
) -> None:
    ed = JoinEditor()
    ed_call = ed.__call__

    def skipping(request: httpx.Request) -> httpx.Response:
        res = ed_call(request)
        if json.loads(request.content)["command"].startswith("abstract import"):
            data = json.loads(res.content)
            data["lines"].append({"kind": "warn", "text": "inv_b: design exists, skipped"})
            return httpx.Response(200, json=data)
        return res

    respx.post(f"{URL}/api/cmd").mock(side_effect=skipping)
    res = await AiclBackend().handle("generator.generate", _gen(files), ctx)
    assert res.ok, res.messages


def test_parse_designs_must_join_column_after_cells() -> None:
    """The live editor lists `must-join` last (after `cells`)."""
    rows = [
        "design          kind      terminals                              cells  must-join",
        "orch_inv        abstract  Y, A, VSS, VDD                         3      VDD,VSS",
        "plain           abstract  Y, A                                   3      -",
    ]
    got = parsers.parse_designs(CommandReply.from_json("x", reply([("plain", r) for r in rows])))
    assert got["orch_inv"].join_pins == ["VDD", "VSS"]
    assert got["orch_inv"].terminals == ["Y", "A", "VSS", "VDD"]
    assert got["plain"].join_pins == []
