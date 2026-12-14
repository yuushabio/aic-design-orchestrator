"""Opt-in width quantizer of the ALIGN IHP netlist preparation (no ALIGN needed)."""

from __future__ import annotations

from pathlib import Path

import pytest

from aicdo.backends.align import ihp

FIX = Path(__file__).parent.parent / "fixtures"
OTA5 = (FIX / "xschem" / "ota5t.spice").read_text()


def test_quantize_widths_keeps_valid_values() -> None:
    assert ihp.quantize_widths(1560, 2, 1) == (1560, 2, 1)


@pytest.mark.parametrize("w_nm,nf,m", [(4000, 2, 1), (6000, 2, 1), (8000, 4, 1), (3000, 3, 2)])
def test_quantize_widths_result_is_valid_and_close(w_nm: int, nf: int, m: int) -> None:
    nw, nnf, nm = ihp.quantize_widths(w_nm, nf, m)
    assert nw % ihp.W_QUANTUM_NM == 0
    assert 2 * ihp.W_QUANTUM_NM <= nw <= ihp.MAX_FINS * ihp.W_QUANTUM_NM
    assert nnf % 2 == 0 and nnf >= 2 and nm >= 1
    total, new_total = w_nm * nf * m, nw * nnf * nm
    assert abs(new_total - total) <= total * 0.06


def test_quantize_splits_wide_devices_through_nf_and_m() -> None:
    nw, nnf, nm = ihp.quantize_widths(8000, 4, 1)  # 32 um in total
    assert nw <= ihp.MAX_FINS * ihp.W_QUANTUM_NM
    assert abs(nw * nnf * nm - 32000) <= 32000 * 0.03


def test_ota5_breaks_the_rules_without_quantize() -> None:
    with pytest.raises(ihp.IhpPdkError, match="multiple of 260"):
        ihp.prepare_netlist(OTA5)


def test_quantize_netlist_rewrites_ota5_and_reports_every_change() -> None:
    text, warnings = ihp.prepare_netlist(OTA5, quantize=True)
    assert ihp.check_text(text)[0] == []  # now valid
    adjusted = [w for w in warnings if w.startswith(ihp.ADJUSTED)]
    assert len(adjusted) == 5
    for name in ("XM1", "XM2", "XM3", "XM4", "XM5"):
        assert any(w.removeprefix(ihp.ADJUSTED).startswith(name) for w in adjusted)
    assert "total width" in adjusted[0] and "%" in adjusted[0]
    lines = {ln.split()[0]: ln for ln in text.splitlines() if ln.startswith("XM")}
    # matched devices end up identical
    assert lines["XM1"].split("sg13_lv_nmos")[1] == lines["XM2"].split("sg13_lv_nmos")[1]
    assert lines["XM3"].split("sg13_lv_pmos")[1] == lines["XM4"].split("sg13_lv_pmos")[1]


def test_quantize_leaves_valid_netlists_alone() -> None:
    text = (FIX / "align" / "ihp_nmos.sp").read_text()
    out, warnings = ihp.prepare_netlist(text, quantize=True)
    assert (out, warnings) == ihp.prepare_netlist(text)


def test_quantize_adds_missing_nf_and_fixes_odd_nf() -> None:
    text = (
        ".subckt t d g s b\n"
        "XM1 d g s b sg13_lv_nmos w=1.56u l=0.13u ng=3\n"
        "XM2 d g s b sg13_lv_nmos w=1.56u l=0.13u\n"
        ".ends t\n"
    )
    out, warnings = ihp.prepare_netlist(text, quantize=True)
    assert ihp.check_text(out)[0] == []
    assert len([w for w in warnings if w.startswith(ihp.ADJUSTED)]) == 2


def test_invalid_netlist_error_points_at_the_snap_option() -> None:
    bad = ".subckt t a b\nXM1 a b b b sg13_lv_nmos w=3.78u l=0.13u nf=1\n.ends\n"
    with pytest.raises(ihp.IhpPdkError, match="Snap devices to the grid"):
        ihp.prepare_netlist(bad)
    text, warns = ihp.prepare_netlist(bad, quantize=True)
    assert any("widths adjusted" in w for w in warns)


async def test_align_cell_algorithm_offers_quantize(tmp_path: Path) -> None:
    from aicdo.backends.align import AlignBackend
    from aicdo.backends.base import BackendContext

    ctx = BackendContext(project_root=tmp_path, run_dir=tmp_path, settings={})
    (alg,) = await AlignBackend().algorithms("cell", ctx)
    q = alg.options_schema["properties"]["quantize"]
    assert q["type"] == "boolean" and q["default"] is False and q["title"]
