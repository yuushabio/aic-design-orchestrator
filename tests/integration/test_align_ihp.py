"""ALIGN on the IHP SG13G2 PDK, checked with the real IHP KLayout DRC (slow)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from aicdo.backends.align import AlignBackend
from aicdo.backends.base import BackendContext
from aicdo.backends.klayout import KLayoutBackend
from aicdo.ir.artifact import ArtifactKind
from aicdo.ir.cellspec import CellSpec
from aicdo.ir.netlist import Netlist
from aicdo.ops.catalogue import DrcRequest, GenerateRequest

PDK_ROOT = Path.home() / "Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"
FIX = Path(__file__).parent.parent / "fixtures" / "align"
#: DRC violations achieved with the forked PDK (default `ihp-sg13g2.drc` deck, density off).
ACHIEVED = {"ihp_nmos": 0, "ihp_diffpair": 0, "ihp_ota5t": 0}

pytestmark = [
    pytest.mark.requires_align,
    pytest.mark.requires_klayout,
    pytest.mark.slow,
    pytest.mark.skipif(
        AlignBackend.binary(BackendContext(project_root=Path("."), run_dir=Path("."))) is None,
        reason="ALIGN not installed",
    ),
    pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout not installed"),
    pytest.mark.skipif(not PDK_ROOT.is_dir(), reason="IHP PDK not available"),
]


def _ctx(tmp_path: Path, sub: str) -> BackendContext:
    return BackendContext(
        project_root=tmp_path,
        run_dir=tmp_path / sub,
        pdk="ihp-sg13g2",
        pdk_root=str(PDK_ROOT),
    )


async def _generate_and_drc(fixture: str, top: str, tmp_path: Path) -> int:
    nl = Netlist.from_spice((FIX / f"{fixture}.sp").read_text())
    spec = CellSpec(name=top, pdk="ihp-sg13g2", netlist=nl, top=top)
    ctx = _ctx(tmp_path, "gen")
    res = await AlignBackend().handle(
        "generator.generate", GenerateRequest(spec=spec, outputs=["gds"]), ctx
    )
    assert res.ok, res.messages
    assert not any("mock" in m.lower() for m in res.messages), res.messages
    gds = next(Path(a.path) for a in res.artifacts if a.kind == ArtifactKind.GDS)
    drc_ctx = _ctx(tmp_path, "drc")
    drc = await KLayoutBackend().handle(
        "verify.drc",
        DrcRequest(layout_path=str(gds), cell=gds.stem, out_dir=str(tmp_path / "drc")),
        drc_ctx,
    )
    assert drc.violations is not None, drc.messages  # type: ignore[attr-defined]
    return int(drc.violations)  # type: ignore[attr-defined]


async def test_nmos_drc(tmp_path: Path) -> None:
    n = await _generate_and_drc("ihp_nmos", "single_nmos", tmp_path)
    assert n <= ACHIEVED["ihp_nmos"], f"{n} DRC violations"


async def test_diffpair_drc(tmp_path: Path) -> None:
    n = await _generate_and_drc("ihp_diffpair", "diffpair", tmp_path)
    assert n <= ACHIEVED["ihp_diffpair"], f"{n} DRC violations"


async def test_ota5t_drc(tmp_path: Path) -> None:
    n = await _generate_and_drc("ihp_ota5t", "ota5t", tmp_path)
    assert n <= ACHIEVED["ihp_ota5t"], f"{n} DRC violations"


async def test_invalid_width_is_a_clear_error(tmp_path: Path) -> None:
    nl = Netlist.from_spice(
        ".subckt bad d g s b\nxm0 d g s b sg13_lv_nmos w=1.1u l=0.13u nf=2\n.ends bad\n"
    )
    res = await AlignBackend().handle(
        "generator.generate",
        GenerateRequest(spec=CellSpec(name="bad", pdk="ihp-sg13g2", netlist=nl, top="bad")),
        _ctx(tmp_path, "gen"),
    )
    assert not res.ok
    assert "multiple of 260 nm" in " ".join(res.messages)


async def test_create_with_rppd_and_cmim(tmp_path: Path) -> None:
    """ALIGN draws a resistor (sized from R) and a MIM cap of an IHP netlist (XR0 / XC0 names,
    a body node, w / l / m); netlist_lvs.sp keeps the real devices."""
    from aicdo.ops.catalogue import CreateFromNetlistRequest

    text = (
        ".subckt rc a b vss\n"
        "XR0 a b vss rppd w=2u l=34u m=1\n"
        "XC0 a b cap_cmim w=10u l=10u m=2\n"
        ".ends rc\n"
    )
    res = await AlignBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=text, name="rc", top="rc"),
        _ctx(tmp_path, "create"),
    )
    assert res.ok, res.messages
    msgs = " ".join(res.messages)
    assert "R=" in msgs and "mock metal resistor" in msgs and "m=2 became l=20u" in msgs
    lvs = next(Path(a.path) for a in res.artifacts if Path(a.path).name == "netlist_lvs.sp")
    body = lvs.read_text().lower()
    assert "xr0 a b vss rppd" in body and "w=2u" in body and "xc0 a b cap_cmim" in body
    assert "m=2" in body and "r=" not in body


async def test_create_current_mirror_and_odd_cap(tmp_path: Path) -> None:
    """Primitive generation passes for a ratioed mirror whose width is 11 fins (2.86 um: ALIGN's
    scaling gives 2.8599999999999997E-06, which a truncating check read as 2859 nm) and for a
    MIM cap with an odd side in nm."""
    from aicdo.ops.catalogue import CreateFromNetlistRequest

    text = (
        ".subckt cm ib o1 o2 vss a b\n"
        "XM17 ib ib vss vss sg13_lv_nmos w=2.86u l=0.78u ng=34 m=4\n"
        "XM18 o1 ib vss vss sg13_lv_nmos w=2.86u l=0.78u ng=34 m=4\n"
        "XM19 o2 ib vss vss sg13_lv_nmos w=2.86u l=0.78u ng=34 m=4\n"
        "XC0 a b cap_cmim w=4.665u l=4.665u\n"
        ".ends cm\n"
    )
    res = await AlignBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(
            netlist_text=text, name="cm", top="cm", options={"quantize": True}
        ),
        _ctx(tmp_path, "create"),
    )
    assert res.ok, res.messages
    assert "even plate side" in " ".join(res.messages)


_BLK = (
    ".subckt blk d1 d2 g1 g2 s vss m=1\n"
    "xm0 d1 g1 s vss sg13_lv_nmos w=1.04u l=0.13u nf=2 m={m}\n"
    "xm1 d2 g2 s vss sg13_lv_nmos w=1.04u l=0.13u nf=2 m={m}\n.ends blk\n"
)
_TOP = ".subckt top d1 d2 g1 g2 s vss\nx1 d1 d2 g1 g2 s vss blk m={n}\n.ends top\n"


async def test_m_on_a_call_is_refused_in_every_entry_point(tmp_path: Path) -> None:
    """ALIGN drops m on a call without a word: refused before it runs (m=1 still works)."""
    from aicdo.ops.catalogue import CreateFromNetlistRequest, NetlistAnalyzeRequest

    be = AlignBackend()
    bad = _BLK.format(m=1) + _TOP.format(n=3)
    good = _BLK.format(m=1) + _TOP.format(n=1)
    want = "x1: m=3 on the call of blk"

    spec = CellSpec(name="top", pdk="ihp-sg13g2", netlist=Netlist.from_spice(bad), top="top")
    res = await be.handle("generator.generate", GenerateRequest(spec=spec), _ctx(tmp_path, "g"))
    assert not res.ok and want in res.messages[0], res.messages

    res = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=bad, name="top", top="top"),
        _ctx(tmp_path, "c"),
    )
    assert not res.ok and want in res.messages[0], res.messages

    res = await be.handle(
        "netlist.analyze", NetlistAnalyzeRequest(netlist_text=bad, top="top"), _ctx(tmp_path, "a")
    )
    assert not res.ok and want in res.messages[0], res.messages

    res = await be.handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=good, name="top", top="top"),
        _ctx(tmp_path, "c1"),
    )
    assert res.ok, res.messages
    res = await be.handle(
        "netlist.analyze", NetlistAnalyzeRequest(netlist_text=good, top="top"), _ctx(tmp_path, "a1")
    )
    assert res.ok, res.messages


async def test_pass_through_m_builds_a_primitive_per_value(tmp_path: Path) -> None:
    """A block that declares m and hands it on (m=m) is applied by ALIGN: allowed."""
    import json

    from aicdo.ops.catalogue import CreateFromNetlistRequest

    text = _BLK.format(m="m") + _TOP.format(n=3)
    res = await AlignBackend().handle(
        "layout.create_from_netlist",
        CreateFromNetlistRequest(netlist_text=text, name="top", top="top"),
        _ctx(tmp_path, "c"),
    )
    assert res.ok, res.messages
    prims = next(tmp_path.rglob("2_primitives/__primitives__.json"))
    values = {v["parameters"]["M1"]["M"] for v in json.loads(prims.read_text()).values()}
    assert values == {"3"}
