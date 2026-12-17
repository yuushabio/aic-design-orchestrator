"""ALIGN drops the multiplier `m` of a subcircuit call: every entry point refuses such a netlist."""

from __future__ import annotations

from pathlib import Path

import pytest

from aicdo.backends.align import AlignBackend, AlignError, refuse_multiplied_calls
from aicdo.core.runner import ToolResult
from aicdo.ir.cellspec import CellSpec
from aicdo.ir.netlist import Netlist
from aicdo.ops.catalogue import CreateFromNetlistRequest, GenerateRequest, NetlistAnalyzeRequest
from tests.unit.test_align import _ctx

BLK = (
    ".subckt blk d1 d2 g1 g2 s vss m=1\n"
    "xm0 d1 g1 s vss sg13_lv_nmos w=1.04u l=0.13u nf=2 m=1\n"
    "xm1 d2 g2 s vss sg13_lv_nmos w=1.04u l=0.13u nf=2 m=1\n.ends blk\n"
)
PASS = BLK.replace("m=1\nxm1", "m=m\nxm1").replace("nf=2 m=1\n.ends", "nf=2 m=m\n.ends")


def top(call: str) -> str:
    return f".subckt top d1 d2 g1 g2 s vss\n{call}\n.ends top\n"


def pdk(tmp_path: Path) -> Path:
    return _ctx(tmp_path).project_root / "align_home/pdks/FinFET14nm_Mock_PDK"


def test_refused_call_names_instance_block_and_m(tmp_path: Path) -> None:
    with pytest.raises(AlignError) as exc:
        refuse_multiplied_calls(BLK + top("x1 d1 d2 g1 g2 s vss blk m=3"), "top", pdk(tmp_path))
    msg = str(exc.value)
    assert "x1: m=3 on the call of blk" in msg and "3 separate calls" not in msg
    assert "separate calls of the block on the same nets" in msg


def test_nested_call_and_its_path_are_named(tmp_path: Path) -> None:
    text = (
        BLK
        + ".subckt mid d1 d2 g1 g2 s vss\nxa d1 d2 g1 g2 s vss blk m=2\n.ends mid\n"
        + top("xb d1 d2 g1 g2 s vss mid")
    )
    with pytest.raises(AlignError, match=r"xb\.xa: m=2 on the call of blk"):
        refuse_multiplied_calls(text, "top", pdk(tmp_path))


def test_abstract_block_call_is_refused(tmp_path: Path) -> None:
    with pytest.raises(AlignError, match="xa: m=2 on the call of abstract block opamp"):
        refuse_multiplied_calls(top("xa d1 d2 g1 g2 s vss opamp m=2"), "top", pdk(tmp_path))


@pytest.mark.parametrize(
    "text",
    [
        BLK + top("x1 d1 d2 g1 g2 s vss blk m=1"),
        BLK + top("x1 d1 d2 g1 g2 s vss blk"),
        # m on a device is the device's own multiplier
        top("xm0 d1 g1 s vss sg13_lv_nmos w=1.04u l=0.13u nf=2 m=4"),
        top("xm0 d1 g1 s vss n w=1.04u l=0.13u m=4\nxa d1 d2 g1 g2 s vss opamp"),
        # a block that declares m and hands it on bare: ALIGN builds a primitive per value of m
        PASS + top("x1 d1 d2 g1 g2 s vss blk m=3"),
        PASS + top("x1 d1 d2 g1 g2 s vss blk m=2\nx2 d1 d2 g1 g2 s vss blk m=3"),
    ],
)
def test_allowed(text: str, tmp_path: Path) -> None:
    refuse_multiplied_calls(text, "top", pdk(tmp_path))


@pytest.mark.parametrize(
    "text",
    [
        # declared m, not used by the devices (ALIGN would drop it)
        BLK + top("x1 d1 d2 g1 g2 s vss blk m=3"),
        # used but not declared (ALIGN stops with an assertion), expression, only some lines
        PASS.replace(" m=1\nxm0", "\nxm0", 1) + top("x1 d1 d2 g1 g2 s vss blk m=3"),
        PASS.replace("nf=2 m=m", "nf=2 m='2*m'") + top("x1 d1 d2 g1 g2 s vss blk m=3"),
        PASS.replace("nf=2 m=m\nxm1", "nf=2 m=1\nxm1") + top("x1 d1 d2 g1 g2 s vss blk m=3"),
    ],
)
def test_pass_through_is_refused_when_alignment_cannot_apply_it(text: str, tmp_path: Path) -> None:
    with pytest.raises(AlignError, match="x1: m=3 on the call of blk"):
        refuse_multiplied_calls(text, "top", pdk(tmp_path))


def test_a_netlist_without_the_top_is_left_to_align(tmp_path: Path) -> None:
    refuse_multiplied_calls("garbage ((", "top", pdk(tmp_path))
    refuse_multiplied_calls(BLK, "nope", pdk(tmp_path))


# ---------------------------------------------------------------- entry points


def _no_run(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    async def fake(argv, cwd=None, **kw):  # type: ignore[no-untyped-def]
        calls.append(list(argv))
        Path(kw["log_path"]).write_text("log\n")
        return ToolResult(argv=list(argv), returncode=1, duration=0.1)

    monkeypatch.setattr("aicdo.backends.align.run_tool", fake)
    return calls


BAD = BLK + top("x1 d1 d2 g1 g2 s vss blk m=3")


async def test_generate_refuses_before_running_align(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _no_run(monkeypatch)
    spec = CellSpec(name="top", pdk="FinFET14nm", netlist=Netlist.from_spice(BAD), top="top")
    res = await AlignBackend().handle(
        "generator.generate", GenerateRequest(spec=spec), _ctx(tmp_path)
    )
    assert not res.ok and "x1: m=3 on the call of blk" in res.messages[0]
    assert res.messages[0].startswith("align generator.generate failed: ")
    assert not calls


async def test_generate_from_a_netlist_path_is_refused_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _no_run(monkeypatch)
    f = tmp_path / "top.sp"
    f.write_text(BAD)
    spec = CellSpec(name="top", pdk="FinFET14nm", netlist_path=str(f), top="top")
    res = await AlignBackend().handle(
        "generator.generate", GenerateRequest(spec=spec), _ctx(tmp_path)
    )
    assert not res.ok and "x1: m=3" in res.messages[0] and not calls


async def test_staged_create_refuses_before_running_align(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _no_run(monkeypatch)
    res = await AlignBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=BAD, name="top", top="top", options={"pdk": "FinFET14nm"}
        ),
        _ctx(tmp_path),
    )
    assert not res.ok and "x1: m=3 on the call of blk" in res.messages[0]
    assert res.messages[0].startswith("align layout.create_from_netlist failed: ")
    assert not calls


async def test_analyze_refuses_before_running_align(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _no_run(monkeypatch)
    res = await AlignBackend().handle(
        "netlist.analyze",
        NetlistAnalyzeRequest(netlist_text=BAD, top="top", pdk="FinFET14nm"),
        _ctx(tmp_path),
    )
    assert not res.ok and "x1: m=3 on the call of blk" in res.messages[0]
    assert res.messages[0].startswith("align netlist.analyze failed: ")
    assert not calls


async def test_m1_still_reaches_align(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _no_run(monkeypatch)
    text = BLK + top("x1 d1 d2 g1 g2 s vss blk m=1")
    res = await AlignBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=text, name="top", top="top", options={"pdk": "FinFET14nm"}
        ),
        _ctx(tmp_path),
    )
    assert calls  # ALIGN ran (the fake exits 1: that is its failure, not a refusal)
    assert not any("m=" in m and "call of" in m for m in res.messages)
