# ruff: noqa: B905
"""MAGICAL's device generator forked for IHP SG13G2: rule set and generated geometry."""

from __future__ import annotations

import itertools
from pathlib import Path
from typing import Any

import pytest

from aicdo.backends.magical import devgen, ihp_flow
from aicdo.backends.magical import devgen as dg
from aicdo.backends.magical.devgen import geom
from aicdo.backends.magical.devgen import rules as R
from aicdo.backends.magical.ihp_devices import MagicalDevicesBackend
from aicdo.backends.native import devices as dev
from aicdo.ir.netlist import parse_spice

Box = tuple[int, int, int, int]

#: (nmos, w per finger nm, l nm, nf): the OTA's devices plus corners of the supported range
CASES = [
    (True, 2000, 500, 2),
    (True, 2000, 1000, 4),
    (False, 3000, 500, 2),
    (True, 1000, 130, 1),
    (False, 300, 130, 1),
    (True, 300, 130, 2),
    (True, 1000, 500, 3),
    (False, 1125, 300, 3),
    (False, 2000, 130, 8),
    (True, 4000, 2000, 5),
]


def ids(c: tuple[bool, int, int, int]) -> str:
    return f"{'n' if c[0] else 'p'}_w{c[1]}_l{c[2]}_nf{c[3]}"


def make(case: tuple[bool, int, int, int]) -> dg.Mosfet:
    nmos, w, length, nf = case
    return dg.Mosfet(nmos, "d", w, length, nf)


def contained(inner: Box, outer: Box, margin: int) -> bool:
    return (
        inner[0] - outer[0] >= margin
        and inner[1] - outer[1] >= margin
        and outer[2] - inner[2] >= margin
        and outer[3] - inner[3] >= margin
    )


def covered(box: Box, rects: list[Box]) -> bool:
    """Whether `box` lies inside the union of `rects` (coordinate-compressed cells)."""
    xs = sorted({box[0], box[2], *(v for r in rects for v in (r[0], r[2]) if box[0] < v < box[2])})
    ys = sorted({box[1], box[3], *(v for r in rects for v in (r[1], r[3]) if box[1] < v < box[3])})
    for x1, x2 in zip(xs, xs[1:]):
        for y1, y2 in zip(ys, ys[1:]):
            if not any(r[0] <= x1 and x2 <= r[2] and r[1] <= y1 and y2 <= r[3] for r in rects):
                return False
    return True


def enclosed(inner: Box, rects: list[Box], margin: int) -> bool:
    """`inner` grown by `margin` lies inside the union of `rects` (an enclosure rule)."""
    grown = (inner[0] - margin, inner[1] - margin, inner[2] + margin, inner[3] + margin)
    return covered(grown, rects)


def gap(a: Box, b: Box) -> int:
    """Euclidean-free edge distance (0 when touching or overlapping)."""
    dx = max(a[0] - b[2], b[0] - a[2], 0)
    dy = max(a[1] - b[3], b[1] - a[3], 0)
    return max(dx, dy) if dx == 0 or dy == 0 else int((dx * dx + dy * dy) ** 0.5)


# ---------------------------------------------------------------------------- rule set


def test_rules_carry_the_ihp_sg13g2_deck_values() -> None:
    """Pinned to SG13G2_os_layout_rules.pdf Rev 0.4 / sg13g2_tech_default.json (um -> nm)."""
    assert (R.M1_W, R.M1_S, R.CONT, R.CONT_S) == (160, 180, 160, 180)  # M1.a/b, Cnt.a/b
    assert (R.ACT_EN_CONT, R.GAT_EN_CONT) == (70, 70)  # Cnt.c, Cnt.d
    assert (R.CONT_POLY_ACT_S, R.CONT_ACT_POLY_S) == (140, 110)  # Cnt.e, Cnt.f
    assert (R.GAT_W, R.GAT_S, R.GAT_ENDCAP, R.GAT_ACT_S) == (130, 180, 180, 70)  # Gat.a-d
    assert (R.ACT_W, R.ACT_S) == (150, 210)  # Act.a/b
    assert (R.PSD_EN_PACT_NW, R.PSD_EN_PACT_PW, R.PSD_EN_PFET_GATE) == (180, 30, 300)
    assert (R.NW_EN_PACT, R.NW_EN_TIE, R.NW_S) == (310, 240, 620)
    assert R.GRID == 5


def test_layers_are_the_ihp_gds_numbers() -> None:
    mos = {
        "Activ": (1, 0), "GatPoly": (5, 0), "Cont": (6, 0), "Metal1": (8, 0),
        "pSD": (14, 0), "NWell": (31, 0),
    }  # fmt: skip
    assert {k: R.LAYERS[k] for k in mos} == mos
    assert R.LAYERS["ThickGateOx"] == (44, 0) and R.LAYERS["MIM"] == (36, 0)  # sg13g2.map
    assert R.PIN_LAYER == "Metal1"


def test_lattice_is_one_m1_pitch_and_rounds_up() -> None:
    assert R.LATTICE == 340
    assert [R.lattice_ceil(v) for v in (1, 340, 341, 510, 880)] == [340, 340, 680, 680, 1020]
    assert R.snap(502) == 500 and R.snap(503) == 505


def test_gate_pitch_is_a_lattice_multiple_with_the_cont_space_to_poly() -> None:
    for case in CASES:
        m = make(case)
        assert m.gate_pitch % R.LATTICE == 0
        assert m.gate_pitch >= case[2] + R.CONT + 2 * R.CONT_ACT_POLY_S


# ---------------------------------------------------------------------------- geometry


@pytest.mark.parametrize("case", CASES, ids=ids)
def test_every_coordinate_is_on_the_manufacturing_grid(case: tuple[bool, int, int, int]) -> None:
    m = make(case)
    for _ly, *b in m.cell.shapes:
        assert all(v % R.GRID == 0 for v in b), b
    assert m.width % R.GRID == 0 and m.height % R.GRID == 0


@pytest.mark.parametrize("case", CASES, ids=ids)
def test_contacts_are_enclosed_by_activ_or_poly_and_spaced(
    case: tuple[bool, int, int, int],
) -> None:
    m = make(case)
    conts = m.cell.boxes("Cont")
    activ, poly = m.cell.boxes("Activ"), m.cell.boxes("GatPoly")
    assert conts
    for c in conts:
        assert c[2] - c[0] == R.CONT and c[3] - c[1] == R.CONT  # Cnt.a
        on_act = enclosed(c, activ, R.ACT_EN_CONT)  # Cnt.c
        on_poly = enclosed(c, poly, R.GAT_EN_CONT)  # Cnt.d
        assert on_act or on_poly, f"Cont {c} is not enclosed"
        if on_poly:  # Cnt.e / Cnt.j: a poly contact is clear of every Activ
            assert all(gap(c, a) >= R.CONT_POLY_ACT_S for a in activ)
    for a, b in itertools.combinations(conts, 2):
        assert gap(a, b) >= R.CONT_S, (a, b)  # Cnt.b
    # Cnt.f: a Cont on Activ keeps 110 nm from the gate poly over that Activ
    for c in conts:
        if enclosed(c, activ, R.ACT_EN_CONT):
            for p in poly:
                assert gap(c, p) >= R.CONT_ACT_POLY_S or not covered(c, activ), (c, p)


@pytest.mark.parametrize("case", CASES, ids=ids)
def test_gate_fingers_cross_the_activ_with_the_end_cap(case: tuple[bool, int, int, int]) -> None:
    _nmos, w, length, nf = case
    m = make(case)
    core = m.cell.boxes("Activ")[0]  # the device's own Activ comes before the ring's bars
    assert core[3] - core[1] == w
    fingers = [p for p in m.cell.boxes("GatPoly") if p[2] - p[0] == length]
    assert len(fingers) == nf
    for f in fingers:
        assert core[1] - f[1] >= R.GAT_ENDCAP  # Gat.c below the Activ
        assert f[3] > core[3] + R.GAT_ENDCAP - 1  # and above (the bar joins them)
        assert core[0] < f[0] and f[2] < core[2]  # the Activ extends past the gate both sides
    for a, b in zip(fingers, fingers[1:]):
        assert b[0] - a[2] >= R.GAT_S  # Gat.b


@pytest.mark.parametrize("case", CASES, ids=ids)
def test_pins_are_metal1_inside_the_block_and_pin_nets_stay_apart(
    case: tuple[bool, int, int, int],
) -> None:
    m = make(case)
    block = (0, 0, m.width, m.height)
    for pin in m.pins():
        assert pin.shapes, pin.name
        for ly, *b in pin.shapes:
            assert ly == "Metal1"
            assert contained(tuple(b), block, 0)  # type: ignore[arg-type]
            assert min(b[2] - b[0], b[3] - b[1]) >= R.M1_W  # M1.a
            assert (b[2] - b[0]) * (b[3] - b[1]) >= R.M1_AREA or pin.name == "B"  # M1.d
    # a via pad (65 nm past a pin) must keep M1.b to every other net: PIN_GAP
    pins: dict[str, list[Box]] = {
        p.name: [(s[1], s[2], s[3], s[4]) for s in p.shapes] for p in m.pins()
    }
    for (an, ash), (bn, bsh) in itertools.combinations(pins.items(), 2):
        for sa, sb in itertools.product(ash, bsh):
            assert gap(sa, sb) >= R.PIN_GAP, (an, bn, sa, sb)


@pytest.mark.parametrize("case", CASES, ids=ids)
def test_source_and_drain_strips_alternate(case: tuple[bool, int, int, int]) -> None:
    nf = case[3]
    m = make(case)

    def strips(p: geom.Pin) -> list[tuple[str, int, int, int, int]]:
        return [s for s in p.shapes if s[4] - s[2] > R.M1_W and s[3] - s[1] == R.M1_W]

    xs = {("S", s[1]) for s in strips(m.source)} | {("D", s[1]) for s in strips(m.drain)}
    order = [n for n, _x in sorted(xs, key=lambda t: t[1])]
    assert order == ["S" if i % 2 == 0 else "D" for i in range(nf + 1)]


def test_pmos_has_psd_around_the_gate_and_an_nwell_ring() -> None:
    m = make((False, 2000, 500, 2))
    core = next(a for a in m.cell.boxes("Activ") if a[3] - a[1] == 2000)
    psd = m.cell.boxes("pSD")
    assert len(psd) == 1
    p = psd[0]
    assert core[0] - p[0] >= R.PSD_EN_PACT_NW  # pSD.c
    assert core[1] - p[1] >= R.PSD_EN_PFET_GATE and p[3] - core[3] >= R.PSD_EN_PFET_GATE  # pSD.i
    (nw,) = m.cell.boxes("NWell")
    for a in m.cell.boxes("Activ"):
        assert contained(a, nw, R.NW_EN_TIE if a != core else R.NW_EN_PACT)  # NW.e / NW.c
    ring = [a for a in m.cell.boxes("Activ") if a != core]
    assert len(ring) == 4 and all(gap(r, p) >= R.PSD_S_NACT_NW for r in ring)  # pSD.d1


def test_nmos_has_a_p_plus_ring_and_no_nwell() -> None:
    m = make((True, 2000, 500, 2))
    assert not m.cell.boxes("NWell")
    core = next(a for a in m.cell.boxes("Activ") if a[3] - a[1] == 2000)
    ring_psd = m.cell.boxes("pSD")
    assert ring_psd  # the substrate ring is P+
    for p in ring_psd:  # pSD.d: the n+ source/drain stays 180 nm from the ring implant
        assert gap(p, core) >= R.PSD_S_NACT_PW


def test_bulk_ring_is_a_closed_metal1_loop_on_the_b_pin() -> None:
    m = make((True, 2000, 500, 2))
    assert len(m.bulk.shapes) == 4
    box = geom.union_box([s[1:] for s in m.bulk.shapes])
    assert box[2] - box[0] > R.RING_W * 2 and box[3] - box[1] > R.RING_W * 2


def test_widths_are_drawn_exactly_and_the_block_has_the_halo() -> None:
    m = make((False, 1125, 300, 3))
    assert any(a[3] - a[1] == 1125 for a in m.cell.boxes("Activ"))
    allb = geom.union_box([s[1:] for s in m.cell.shapes])
    assert allb == (R.HALO_P, R.HALO_P, m.width - R.HALO_P, m.height - R.HALO_P)
    n = make((True, 1000, 500, 1))
    nb = geom.union_box([s[1:] for s in n.cell.shapes])
    assert nb[0] == R.HALO_N


def test_geometry_limits_are_reported() -> None:
    with pytest.raises(dg.MosError, match="minimum gate length"):
        dg.Mosfet(True, "x", 1000, 100, 1)
    with pytest.raises(dg.MosError, match="finger width"):
        dg.Mosfet(True, "x", 200, 500, 1)
    with pytest.raises(dg.MosError, match="nf"):
        dg.Mosfet(True, "x", 1000, 500, 0)


# ---------------------------------------------------------------------------- generate / GDS


def spec(
    block: str, pol: str, w: float, length: float, ng: int, kind: str = "mos"
) -> dict[str, Any]:
    return {"block": block, "kind": kind, "polarity": pol, "w": w, "l": length, "ng": ng}


def test_generate_writes_gds_and_abstracts(tmp_path: Path) -> None:
    out = tmp_path / "devices.gds"
    res = devgen.generate(
        [spec("n1", "n", 4e-6, 0.5e-6, 2), spec("p1", "p", 6e-6, 0.5e-6, 2)], str(out)
    )
    assert set(res["blocks"]) == {"n1", "p1"} and res["w_eff"] == {}
    cells = geom.read_gds(str(out))
    assert set(cells) == {"n1", "p1"}
    layers = {(ly, dt) for ly, dt, *_ in cells["p1"]}
    mos = {(1, 0), (5, 0), (6, 0), (8, 0), (14, 0), (31, 0)}
    assert layers == mos  # a (lv) PMOS draws the six MOS layers
    assert {(ly, dt) for ly, dt, *_ in cells["n1"]} == mos - {(31, 0)}
    b = res["blocks"]["n1"]
    assert (b["width"], b["height"]) == (
        geom.union_box([c[2:] for c in cells["n1"]])[2] + R.HALO_N,
        geom.union_box([c[2:] for c in cells["n1"]])[3] + R.HALO_N,
    )
    assert [p["name"] for p in b["pins"]] == ["D", "G", "S", "B"]
    assert all(s["layer"] == "Metal1" for p in b["pins"] for s in p["shapes"])


def test_generate_splits_the_total_width_over_the_fingers(tmp_path: Path) -> None:
    res = devgen.generate([spec("n1", "n", 4e-6, 0.5e-6, 2)], str(tmp_path / "d.gds"))
    cells = geom.read_gds(str(tmp_path / "d.gds"))
    heights = {c[5] - c[3] for c in cells["n1"] if c[0] == 1}
    assert 2000 in heights  # the netlist's w is the total: 2 x 2 um fingers
    assert res["w_eff"] == {}


def test_generate_reports_a_width_that_does_not_split_onto_the_grid(tmp_path: Path) -> None:
    res = devgen.generate([spec("n1", "n", 1.0e-6, 0.5e-6, 3)], str(tmp_path / "d.gds"))
    assert res["w_eff"] == {"n1": 3 * 335}  # 333.3 nm fingers snap to 335 nm


def test_generate_rejects_unknown_kinds(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="does not draw 'diode'"):
        devgen.generate([spec("r1", "n", 1e-6, 1e-6, 1, kind="diode")], str(tmp_path / "d.gds"))


def test_gds_real_and_roundtrip(tmp_path: Path) -> None:
    for v in (1e-3, 1e-9, 1.0, 0.0):  # the units record: excess-64 base-16 real
        raw = geom._real8(v)
        back = (int.from_bytes(raw[1:], "big") / (1 << 56)) * 16.0 ** ((raw[0] & 0x7F) - 64)
        assert back == pytest.approx(v, rel=1e-14, abs=0)
    c = geom.Cell("top")
    c.add("Metal1", (0, 0, 160, 500))
    geom.write_gds(str(tmp_path / "t.gds"), [c])
    assert geom.read_gds(str(tmp_path / "t.gds")) == {"top": [(8, 0, 0, 0, 160, 500)]}
    with pytest.raises(ValueError):
        c.add("Metal1", (0, 0, 0, 10))
    with pytest.raises(KeyError):
        c.add("Nope", (0, 0, 1, 1))


# ---------------------------------------------------------------------------- integration glue


def circuit(text: str) -> object:
    nl = parse_spice(text)
    return dev.pick_circuit(nl, None, text)


def test_the_port_draws_mos_and_gives_every_device_a_bulk_pin() -> None:
    text = (
        ".subckt t a b c vdd vss\n"
        "XM1 a b c vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1\n"  # bulk apart from the source
        "XM2 c b vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1\n"  # bulk tied to the source
        "XM3 a b vss vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1\n"  # tied
        ".ends t\n"
    )
    specs = MagicalDevicesBackend()._device_specs(circuit(text), "ihp-sg13g2", {})
    assert [s.nets["B"] for s in specs] == ["vss", "vdd", "vss"]
    assert all(s.block.endswith("_b") and s.params["tied"] is False for s in specs)


@pytest.mark.parametrize(
    "line",
    [
        "XD1 a b sg13_lv_rf_nmos w=4u l=0.5u ng=2",  # not a model of the generator
        "XC1 a b cap_rfcmim w=7u l=7u wfeed=3u",
        "XR1 a b sub! rppd w=0.5u l=2u b=2",  # meander out of range
        "XR1 a b sub! rppd w=0.4u l=2u",  # below Rppd.a
        "XM9 a b vss vss sg13_lv_nmos w=4u l=0.5u ng=2 m=2",
    ],
)
def test_unsupported_devices_are_reported_not_drawn(line: str, tmp_path: Path) -> None:
    text = (
        f".subckt t a b vss\nXM1 a b vss vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1\n{line}\n.ends t\n"
    )
    be = MagicalDevicesBackend()
    try:
        specs = be._device_specs(circuit(text), "ihp-sg13g2", {})
        be._generator("ihp-sg13g2").generate(
            [s.script_spec() for s in specs], str(tmp_path / "d.gds")
        )
    except (dev.DeviceError, ValueError) as err:
        msg = str(err)
    else:
        raise AssertionError("expected a clear error")
    assert msg, "an error with a message"
    if "cap_rfcmim" in line or "rf_nmos" in line:
        assert "draws" in msg and 'devices="native"' in msg and "no fallback" in msg


def test_devices_option_values() -> None:
    assert ihp_flow.devices_option({}) == ihp_flow.DEFAULT_DEVICES == "native"
    assert ihp_flow.devices_option({"devices": "Magical"}) == "magical"
    with pytest.raises(ValueError, match="native, magical"):
        ihp_flow.devices_option({"devices": "pcell"})
