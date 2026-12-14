"""IHP SG13G2 PDK resolution and netlist checks for the ALIGN backend (no ALIGN needed)."""

from __future__ import annotations

from pathlib import Path

import pytest

from aicdo.backends.align import AlignBackend, AlignError, ihp
from aicdo.backends.base import BackendContext

FIX = Path(__file__).parent.parent / "fixtures" / "align"


def _ctx(tmp_path: Path, pdk: str | None = "ihp-sg13g2", **settings: object) -> BackendContext:
    return BackendContext(
        project_root=tmp_path, run_dir=tmp_path / "run", pdk=pdk, settings=dict(settings)
    )


def _fake_pdk(root: Path) -> Path:
    root.mkdir(parents=True)
    (root / "layers.json").write_text("{}")
    return root


def test_bundled_pdk_is_complete() -> None:
    for name in ("layers.json", "models.sp", "mos.py", "gen_param.py", "LICENSE", "NOTICE"):
        assert (ihp.BUNDLED_PDK / name).is_file(), name
    assert ihp.is_ihp_pdk_dir(ihp.BUNDLED_PDK)


@pytest.mark.parametrize("name", ["ihp-sg13g2", "IHP_SG13G2", "ihpsg13g2", "sg13g2"])
def test_default_resolves_to_bundled_fork(tmp_path: Path, name: str) -> None:
    got = AlignBackend.resolve_pdk_dir(_ctx(tmp_path, None), name, {})
    assert got == ihp.BUNDLED_PDK


def test_context_pdk_selects_ihp(tmp_path: Path) -> None:
    assert AlignBackend.resolve_pdk_dir(_ctx(tmp_path), None, {}) == ihp.BUNDLED_PDK


def test_ihp_pdk_dir_setting_overrides(tmp_path: Path) -> None:
    custom = _fake_pdk(tmp_path / "mine")
    got = AlignBackend.resolve_pdk_dir(_ctx(tmp_path, ihp_pdk_dir=str(custom)), None, {})
    assert got == custom


def test_ihp_pdk_dir_setting_must_exist(tmp_path: Path) -> None:
    with pytest.raises(ihp.IhpPdkError, match="layers.json"):
        AlignBackend.resolve_pdk_dir(_ctx(tmp_path, ihp_pdk_dir=str(tmp_path / "nope")), None, {})


def test_explicit_pdk_dir_wins(tmp_path: Path) -> None:
    custom = _fake_pdk(tmp_path / "explicit")
    ctx = _ctx(tmp_path, ihp_pdk_dir=str(tmp_path / "other"))
    assert AlignBackend.resolve_pdk_dir(ctx, None, {"pdk_dir": str(custom)}) == custom
    with pytest.raises(AlignError, match="does not exist"):
        AlignBackend.resolve_pdk_dir(ctx, None, {"pdk_dir": str(tmp_path / "missing")})


def test_other_names_do_not_resolve_to_ihp(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, pdk="gf180mcu", align_home=str(tmp_path / "no_align"))
    with pytest.raises(AlignError, match="not available"):
        AlignBackend.resolve_pdk_dir(ctx, None, {})


def test_sky130_resolves_to_the_bundled_fork(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, pdk="sky130A", align_home=str(tmp_path / "no_align"))
    assert AlignBackend.resolve_pdk_dir(ctx, None, {}) == ihp.BUNDLED_SKY130
    assert AlignBackend.resolve_pdk_dir(ctx, "ihp-sg13g2", {}) == ihp.BUNDLED_PDK  # spec wins


def test_mock_pdk_dir_is_not_ihp(tmp_path: Path) -> None:
    mock = _fake_pdk(tmp_path / "mock")
    (mock / "models.sp").write_text(".model n nmos w=1\n")
    assert not ihp.is_ihp_pdk_dir(mock)


def test_prepare_renames_ng_and_keeps_text() -> None:
    text = (FIX / "ihp_nmos.sp").read_text()
    out, warns = ihp.prepare_netlist(text)
    assert "ng=2" not in out and "nf=2" in out
    # IHP's w is the total width: ALIGN gets it per finger, and says so
    assert len(warns) == 1 and "ALIGN gets it as w/nf" not in warns[0] and "w/nf" in warns[0]
    assert out.count("\n") == text.count("\n")


def test_prepare_renames_ng_on_continuation_line() -> None:
    text = ".subckt a d g s b\nxm0 d g s b sg13_lv_nmos w=1.04u\n+ l=0.13u ng=2 m=1\n.ends a\n"
    assert "+ l=0.13u nf=2 m=1" in ihp.prepare_netlist(text)[0]


def test_fixtures_are_valid() -> None:
    for name in ("ihp_nmos", "ihp_cmirror", "ihp_diffpair", "ihp_ota5t"):
        ihp.prepare_netlist((FIX / f"{name}.sp").read_text())


def _dev(params: str, model: str = "sg13_lv_nmos") -> str:
    return f".subckt t d g s b\nxm0 d g s b {model} {params}\n.ends t\n"


def test_w_must_be_multiple_of_260nm() -> None:
    with pytest.raises(ihp.IhpPdkError, match=r"multiple of 260 nm.*1040 or 1300"):
        ihp.prepare_netlist(_dev("w=2.2u l=0.13u nf=2"))


def test_w_too_wide() -> None:
    with pytest.raises(ihp.IhpPdkError, match=r"at most 3120 nm"):
        ihp.prepare_netlist(_dev("w=7.28u l=0.13u nf=2"))


def test_nf_must_be_even_and_present() -> None:
    with pytest.raises(ihp.IhpPdkError, match=r"nf=3 must be even"):
        ihp.prepare_netlist(_dev("w=1.04u l=0.13u ng=3"))
    with pytest.raises(ihp.IhpPdkError, match=r"must be an even integer"):
        ihp.prepare_netlist(_dev("w=1.04u l=0.13u"))


def test_all_errors_are_reported_together() -> None:
    with pytest.raises(ihp.IhpPdkError) as exc:
        ihp.prepare_netlist(_dev("w=1.1u l=0.13u ng=3"))
    assert "multiple of 260 nm" in str(exc.value) and "must be even" in str(exc.value)


def test_gate_length_is_a_warning() -> None:
    _, warns = ihp.prepare_netlist(_dev("w=2.08u l=0.5u nf=2"))
    warns = [w for w in warns if "w/nf" not in w]
    assert len(warns) == 1 and "l=500 nm is ignored" in warns[0]
    assert "set 'LVS uses the drawn L'" in warns[0]


def test_cell_option_lvs_drawn_l_is_declared_next_to_quantize(tmp_path: Path) -> None:
    import asyncio

    algs = asyncio.run(AlignBackend().algorithms("cell", _ctx(tmp_path)))
    props = algs[0].options_schema["properties"]
    assert list(props)[:2] == ["quantize", "lvs_drawn_l"]
    assert props["lvs_drawn_l"]["title"] == "LVS uses the drawn L"
    assert props["lvs_drawn_l"]["default"] is False


def test_fork_draws_no_nsd_over_nmos_or_taps() -> None:
    """IHP has no n-implant: nSD (7/0) over a gate makes the LVS deck drop the device."""
    import json

    layers = json.loads((ihp.BUNDLED_PDK / "layers.json").read_text())["Abstraction"]
    by_name = {lay["Layer"]: lay.get("GdsLayerNo") for lay in layers}
    assert by_name["Nselect"] != 7 and by_name["Nselect"] not in {
        n for k, n in by_name.items() if k != "Nselect"
    }
    assert 7 not in by_name.values()


def test_hv_devices_are_checked_and_other_models_ignored() -> None:
    with pytest.raises(ihp.IhpPdkError):
        ihp.prepare_netlist(_dev("w=1.1u l=0.45u nf=2", "sg13_hv_nmos"))
    out, warns = ihp.prepare_netlist(_dev("w=1.1u ng=3", "n"))
    assert "ng=3" in out and warns == []


def test_total_w_becomes_per_finger_for_align() -> None:
    from aicdo.ir.netlist import parse_spice

    def w_of(text: str) -> float:
        nl = parse_spice(text)
        dev = (nl.subckts[0].devices if nl.subckts else nl.devices)[0]
        return float(dev.params["w"])

    out, warns = ihp.prepare_netlist(_dev("w=2.08u l=0.13u ng=2"))
    assert abs(w_of(out) - 1.04e-6) < 1e-12
    assert any("w/nf" in w and "2.08" in w for w in warns)
    # one finger: w is already per finger, nothing is converted and there is no note
    out, warns = ihp.finger_widths(_dev("w=1.04u l=0.13u nf=1"))
    assert abs(w_of(out) - 1.04e-6) < 1e-12 and warns == []


def test_prepare_netlist_drops_params_align_rejects() -> None:
    from aicdo.backends.align import mapping

    text = (
        ".subckt t vin_p net3 net5 VSS\n"
        "XM1 net3 vin_p net5 VSS sg13_lv_nmos w=12u l=0.18u ng=6 m=1 mm_ok=1\n"
        ".ends\n"
    )
    allowed = mapping.model_params(ihp.BUNDLED_PDK)
    assert allowed["sg13_lv_nmos"] == {"w", "l", "nf", "nfin", "m", "mult", "stack", "parallel"}
    out, notes = ihp.prepare_netlist(text, quantize=True, allowed_params=allowed)
    assert "mm_ok" not in out.lower() and "nf=" in out.lower()
    assert sum("XM1" in n and "mm_ok" in n for n in notes) == 1
    _, notes = ihp.prepare_netlist(text, quantize=True)  # no allow list: untouched
    assert not any("mm_ok" in n for n in notes)


TWO_PIN = {"rppd", "cap_cmim"}
RES3 = (
    ".subckt r a b vss\nXR0 a b vss rppd w=0.5u l=5u b=0 m=1\nXC0 a b cap_cmim w=4u l=4u\n.ends r\n"
)


def _models() -> tuple[dict[str, set[str]], set[str]]:
    from aicdo.backends.align import mapping

    return mapping.model_params(ihp.BUNDLED_PDK), mapping.two_pin_models(ihp.BUNDLED_PDK)


def test_bundled_fork_declares_resistors_and_cmim_with_two_pins() -> None:
    _, two = _models()
    assert {"rppd", "rsil", "rhigh", "cap_cmim"} <= two


def test_three_terminal_resistor_loses_its_body_with_a_warning() -> None:
    allowed, two = _models()
    out, notes = ihp.prepare_netlist(RES3, allowed_params=allowed, two_pin=two)
    assert "XR0 a b rppd r=2.6k" in out  # body and the unknown b= are gone, sized by R
    warn = [n for n in notes if "XR0" in n and "body terminal vss" in n]
    assert len(warn) == 1 and warn[0].startswith("warning:")
    assert "XC0 a b cap_cmim" in out and not [n for n in notes if "XC0" in n]
    assert ihp.two_pin_bodies(RES3, two) == {("r", "xr0"): "vss"}


def test_restore_bodies_puts_the_node_back() -> None:
    lvs = ".subckt r a b vss\nXR0 a b rppd w=0.5u l=5u m=1\n.ends r\n"
    assert "XR0 a b vss rppd w=0.5u" in ihp.restore_bodies(lvs, {("r", "xr0"): "vss"})
    assert ihp.restore_bodies(lvs, {}) == lvs


def test_unknown_device_models_are_refused_with_a_list() -> None:
    allowed, two = _models()
    text = (
        ".subckt r a b\nXR0 a b sg13_foo w=1u\nXC0 a b cap_weird w=1u\n"
        "XC1 a b cap_cmim w=4u l=4u\n.ends r\n"
    )
    with pytest.raises(ihp.IhpPdkError, match=r"XR0 \(sg13_foo\), XC0 \(cap_weird\)"):
        ihp.prepare_netlist(text, allowed_params=allowed, two_pin=two)


def _align_prep(text: str, info: ihp.PassiveMap | None = None) -> tuple[str, list[str]]:
    from aicdo.backends.align import mapping

    return ihp.prepare_netlist(
        text,
        allowed_params=mapping.model_params(ihp.BUNDLED_PDK),
        two_pin=mapping.two_pin_models(ihp.BUNDLED_PDK),
        prefixes=mapping.model_prefixes(ihp.BUNDLED_PDK),
        info=info,
    )


def test_allowed_params_follow_aligns_base_models() -> None:
    from aicdo.backends.align import mapping

    allowed = mapping.model_params(ihp.BUNDLED_PDK)
    base = {"value", "parallel", "stack"}
    assert allowed["rppd"] == base | {"r", "w", "l", "m"}
    assert allowed["cap_cmim"] == base | {"l", "w", "m", "mf"}
    assert {"nfin", "nf", "w", "l", "m"} <= allowed["sg13_lv_nmos"]
    prefixes = mapping.model_prefixes(ihp.BUNDLED_PDK)
    assert prefixes["rppd"] == "R" and prefixes["cap_cmim"] == "C"
    assert "sg13_lv_nmos" not in prefixes


def test_resistor_is_sized_by_r_with_a_warning_and_renamed() -> None:
    text = ".subckt r a b vss\nXR0 a b vss rppd w=2u l=34u m=2\n.ends r\n"
    info = ihp.PassiveMap()
    out, notes = _align_prep(text, info)
    assert "R0 a b rppd r=2.21k" in out  # 260 ohm/sq * 17 sq / 2
    warn = [n for n in notes if "XR0" in n and "R=2210" in n]
    assert len(warn) == 1 and warn[0].startswith("warning:") and "mock metal" in warn[0]
    assert any("XR0 -> R0" in n for n in notes)
    assert info.aliases() == {"XR0": "R0"} and info.original("X_R0") == "X_XR0"
    # the LVS reference describes the real device again: name, w, l, m and the body node
    lvs = ihp.restore_devices(out, info)
    lvs = ihp.restore_bodies(lvs, ihp.two_pin_bodies(text, {"rppd"}))
    assert "XR0 a b vss rppd" in lvs and "r=" not in lvs
    assert all(k in lvs for k in ("w=2u", "l=34u", "m=2"))


def test_capacitor_multiplier_becomes_plate_length() -> None:
    text = ".subckt c a b\nXC2 a b cap_cmim w=10u l=10u m=3\nXC3 a b cap_cmim w=10u l=10u\n.ends\n"
    info = ihp.PassiveMap()
    out, notes = _align_prep(text, info)
    assert "C2 a b cap_cmim w=10u l=30u" in out and "m=3" not in out
    assert "C3 a b cap_cmim w=10u l=10u" in out
    assert len([n for n in notes if "m=3" in n and n.startswith("warning:")]) == 1
    assert not [n for n in notes if "XC3 (" in n]


def test_passives_that_cannot_be_drawn_are_refused() -> None:
    for text, msg in (
        (".subckt r a b\nXR0 a b rppd l=5u\n.ends\n", "needs w and l"),
        (".subckt r a b\nXC0 a b cap_cmim w=0.5u l=5u\n.ends\n", "minimum plate side"),
        (".subckt r a b\nXR0 a b rppd w=1u l=5u m=1.5\n.ends\n", "positive integer"),
    ):
        with pytest.raises(ihp.IhpPdkError, match=msg):
            _align_prep(text)


def test_prefixed_name_collisions_stay_unique() -> None:
    text = ".subckt r a b\nXR0 a b rppd w=1u l=5u\nR0 a b rppd w=1u l=5u\n.ends\n"
    out, _ = _align_prep(text)
    names = [ln.split()[0] for ln in out.splitlines() if ln[:1] in "XR"]
    assert len(set(n.lower() for n in names)) == 2 and all(n[0] in "Rr" for n in names)


def test_constraints_follow_renamed_devices() -> None:
    from aicdo.backends.align import constraints as cmap
    from aicdo.ir.cellspec import Constraints, SymmetryPair

    cons = Constraints(symmetry_pairs=[SymmetryPair(a="XR0", b="XR1")])
    out = cmap.translate(cons, None, aliases={"XR0": "R0", "XR1": "R1"})
    assert out[0]["pairs"] == [["R0", "R1"]]


def test_capacitor_odd_plate_side_snaps_to_even_nm() -> None:
    """ALIGN's MIM grid asserts on an odd side in nm: 4.665u becomes 4.664u, with a warning."""
    text = (
        ".subckt c a b\nXC0 a b cap_cmim w=4.665u l=4.665u\n"
        "XC1 a b cap_cmim w=4.666u l=4.666u\n.ends\n"
    )
    info = ihp.PassiveMap()
    out, notes = _align_prep(text, info)
    assert "C0 a b cap_cmim w=4.664u l=4.664u" in out
    assert "C1 a b cap_cmim w=4.666u" in out
    even = [n for n in notes if "even plate side" in n]
    assert len(even) == 1 and "XC0" in even[0] and even[0].startswith("warning:")
    assert info.real[("c", "c0")][1]["w"] == pytest.approx(4.665e-6)
