"""MAGICAL's IHP generator: poly resistors, MIM capacitor and hv MOS (rules on the geometry)."""

from __future__ import annotations

import pytest

from aicdo.backends.magical import devgen as dg
from aicdo.backends.magical.devgen import rules as R
from aicdo.backends.magical.devgen.build import device_spec, lvs_params
from aicdo.backends.magical.ihp_devices import MagicalDevicesBackend
from aicdo.backends.native import devices as dev
from aicdo.ir.netlist import parse_spice

Box = tuple[int, int, int, int]


def inside(a: Box, b: Box, margin: int = 0) -> bool:
    """`a` lies inside `b` with `margin` to spare on every side."""
    return (
        b[0] + margin <= a[0]
        and b[1] + margin <= a[1]
        and a[2] <= b[2] - margin
        and a[3] <= b[3] - margin
    )


def one(cell: dg.geom.Cell, layer: str) -> Box:
    boxes = cell.boxes(layer)
    assert len(boxes) == 1, (layer, boxes)
    return boxes[0]


def spacing(a: Box, b: Box) -> int:
    dx = max(a[0] - b[2], b[0] - a[2], 0)
    dy = max(a[1] - b[3], b[1] - a[3], 0)
    return max(dx, dy) if dx == 0 or dy == 0 else int((dx * dx + dy * dy) ** 0.5)


# ---------------------------------------------------------------------------- resistors

RES = [
    ("rsil", 500, 1000, 0),
    ("rsil", 1000, 5000, 0),
    ("rppd", 500, 2000, 0),
    ("rppd", 2000, 5000, 0),
    ("rppd", 800, 2300, 1),
    ("rhigh", 500, 960, 0),
    ("rhigh", 1000, 3000, 0),
    ("rhigh", 1000, 4000, 1),
]


def make_res(c: tuple[str, int, int, int]) -> dg.Resistor:
    return dg.Resistor(c[0], "r", c[1], c[2], c[3])


@pytest.mark.parametrize("case", RES, ids=lambda c: "_".join(map(str, c)))
def test_resistor_contacts_follow_the_marker_rules(case: tuple[str, int, int, int]) -> None:
    kind, w, _, bends = case
    r = make_res(case)
    c = r.cell
    body = c.boxes("PolyRes")
    first = min(body, key=lambda b: b[1])
    gap = R.RSIL_RES_S_CONT if kind == "rsil" else R.SAL_S_CONT
    conts = c.boxes("Cont")
    assert len(conts) >= 2 and all(b[2] - b[0] == b[3] - b[1] == R.CONT for b in conts)  # Cnt.a
    # marker to Cont: RES space (Rsil.b) / SalBlock space, min = max (Rppd.c, Rhi.d)
    marker = c.boxes("RES" if kind == "rsil" else "SalBlock")
    for k in conts:
        assert min(spacing(k, m) for m in marker) == gap
    for k in conts:  # Cnt.d: poly around every Cont
        assert any(inside(k, p, R.GAT_EN_CONT) for p in c.boxes("GatPoly"))
        # Metal1 over the Cont: M1.c (0) on the sides, the M1.c1 end cap (0.05) on the other axis
        assert any(inside(k, m) and k[1] >= m[1] + R.M1_ENDCAP and k[3] <= m[3] - R.M1_ENDCAP
                   for m in c.boxes("Metal1"))  # fmt: skip
    assert min(b[2] - b[0] for b in body) >= R.RES_W_MIN and (first[2] - first[0]) == w  # Rsil.a
    xs = sorted({k[0] for k in conts})
    assert all(b - a >= R.CONT + R.CONT_S for a, b in zip(xs, xs[1:], strict=False))  # Cnt.b
    ext = one(c, "EXTBlock")
    for p in c.boxes("GatPoly"):
        assert inside(p, ext, R.RES_EXT_EN)  # Rsil.e / Rppd.d / Rhi.e
    if kind != "rsil":
        psd = one(c, "pSD")
        assert all(inside(p, psd, R.RES_PSD_EN) for p in c.boxes("GatPoly"))  # Rppd.b / Rhi.c
        assert all(inside(b, psd, R.RES_PSD_EN) for b in body)
        assert bool(c.boxes("nSD")) == (kind == "rhigh")  # nSD only in rhigh, same as pSD
        assert not c.boxes("nSD") or one(c, "nSD") == psd
        assert all(m[2] - m[0] >= R.SAL_W for m in marker)  # Sal.a
    else:
        assert not c.boxes("pSD") and not c.boxes("SalBlock")
    assert bool(c.boxes("RES")) == (kind == "rsil")
    assert bends in (0, 1)


@pytest.mark.parametrize("case", RES, ids=lambda c: "_".join(map(str, c)))
def test_resistor_pins_are_metal1_bars_of_the_mos_size(case: tuple[str, int, int, int]) -> None:
    r = make_res(case)
    pins = {p.name: p for p in r.pins()}
    assert set(pins) == {"1", "2"}
    bars = []
    for p in pins.values():
        assert len(p.shapes) == 1 and p.shapes[0][0] == "Metal1"
        b = p.shapes[0][1:]
        bars.append(b)
        assert b[3] - b[1] == R.BAR_H and (b[2] - b[0]) * (b[3] - b[1]) >= R.M1_AREA  # M1.d
        assert b in r.cell.boxes("Metal1")
        assert inside(b, r.bounding_box(), R.HALO_N)
    assert spacing(*bars) >= R.PIN_GAP  # different nets are at least 0.25 um apart
    top = [b[1] for b in bars]
    assert (top[0] == top[1]) == (case[3] == 1)  # a meander has both ends at the bottom


def test_resistor_meander_is_drawn_for_the_deck_length() -> None:
    """The IHP LVS deck reads l of a meander as the PolyRes height (stripe + one width)."""
    r = dg.Resistor("rppd", "r", 800, 2300, 1)
    res = r.cell.boxes("PolyRes")
    ys = [b[1] for b in res] + [b[3] for b in res]
    assert max(ys) - min(ys) == 2300
    stripes = [b for b in res if b[2] - b[0] == 800]
    assert len(stripes) == 2 and stripes[1][0] - stripes[0][2] == R.RES_PS


@pytest.mark.parametrize(
    ("args", "text"),
    [
        (("rppd", 400, 2000, 0), "Rppd.a"),
        (("rppd", 500, 400, 0), "Rppd.e"),
        (("rhigh", 500, 900, 0), "rhigh_minL"),
        (("rppd", 500, 2000, 2), "b = 2"),
        (("rppd", 800, 1200, 1), "b = 1 draws stripes"),
        (("rfoo", 500, 2000, 0), "unknown resistor"),
    ],
)
def test_resistor_limits_are_reported(args: tuple[str, int, int, int], text: str) -> None:
    with pytest.raises(dg.ResError, match=text):
        dg.Resistor(args[0], "r", args[1], args[2], args[3])


# ---------------------------------------------------------------------------- MIM capacitor


@pytest.mark.parametrize(
    "wl", [(1140, 1150), (2000, 2000), (3000, 5000), (6990, 6990), (20000, 15000)]
)
def test_mim_follows_the_mim_rules(wl: tuple[int, int]) -> None:
    w, h = wl
    cap = dg.MimCapacitor("c", w, h)
    c = cap.cell
    mim, m5 = one(c, "MIM"), c.boxes("Metal5")
    plate = max(m5, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
    pad = min(m5, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
    assert mim[2] - mim[0] == w and mim[3] - mim[1] == h
    assert w >= R.MIM_W_MIN and w * h >= R.MIM_A_MIN  # MIM.a, MIM.f
    assert inside(mim, plate, R.MIM_M5_EN)  # MIM.c
    vias = c.boxes("Vmim")
    assert vias and all(inside(v, mim, R.MIM_EN_VIA) for v in vias)  # MIM.d
    assert all(v[2] - v[0] == R.TV1_W == v[3] - v[1] for v in vias)  # TV1.a
    assert all(spacing(a, b) >= R.TV1_S for a in vias for b in vias if a != b)  # TV1.b
    tm = c.boxes("TopMetal1")
    assert all(min(t[2] - t[0], t[3] - t[1]) >= R.TM1_W for t in tm)  # TM1.a
    for v in vias:
        assert any(inside(v, t, R.TV1_TM1_EN) for t in tm)  # TV1.d for the cuts
    # the terminal outside the MIM: TopVia1 on a Metal5 pad, space to the bottom plate
    via = one(c, "TopVia1")
    assert via[2] - via[0] == R.TV1_W and inside(via, pad, R.TV1_M5_EN)  # TV1.a, TV1.c
    assert any(inside(via, t, R.TV1_TM1_EN) for t in tm)  # TV1.d
    assert spacing(pad, plate) >= R.M5_S_WIDE and pad != plate  # M5.b / M5.f
    assert not inside(via, mim)


def test_mim_pins_are_metal5_shapes() -> None:
    cap = dg.MimCapacitor("c", 6990, 6990)
    pins = {p.name: p for p in cap.pins()}
    assert list(pins) == ["PLUS", "MINUS"]
    assert all(s[0] == "Metal5" for p in pins.values() for s in p.shapes)
    assert pins["MINUS"].bbox() == max(cap.cell.boxes("Metal5"), key=lambda b: b[2] - b[0])
    ab = cap.abstract("c")
    assert {p["name"] for p in ab["pins"]} == {"PLUS", "MINUS"}
    assert all(inside(s, cap.bounding_box()) for p in pins.values() for s in [p.bbox()])


@pytest.mark.parametrize(
    ("wl", "text"),
    [((1000, 5000), "MIM.a"), ((1140, 1140), "MIM.f"), ((100000, 100000), "MIM.g")],
)
def test_mim_limits_are_reported(wl: tuple[int, int], text: str) -> None:
    with pytest.raises(dg.CapError, match=text):
        dg.MimCapacitor("c", *wl)


# ---------------------------------------------------------------------------- hv MOS

HV = [
    (True, 600, 450, 1),
    (True, 2000, 500, 2),
    (False, 300, 400, 1),
    (False, 2000, 500, 3),
    (True, 4000, 2000, 5),
]


@pytest.mark.parametrize("case", HV, ids=lambda c: f"{'n' if c[0] else 'p'}_{c[1]}_{c[2]}_{c[3]}")
def test_hv_mos_has_thick_oxide_and_the_hv_rules(case: tuple[bool, int, int, int]) -> None:
    nmos, w, ln, nf = case
    m = dg.Mosfet(nmos, "m", w, ln, nf, hv=True)
    c = m.cell
    tgo = one(c, "ThickGateOx")
    channel = [(p[0], a[1], p[2], a[3]) for p in c.boxes("GatPoly") for a in c.boxes("Activ")
               if p[0] >= a[0] and p[2] <= a[2] and p[1] < a[1] and p[3] > a[3]]  # fmt: skip
    assert len(channel) == nf
    for g in channel:
        assert inside(g, tgo, R.TGO_EN_GATE)  # TGO.c
        assert g[2] - g[0] >= (R.HV_NMOS_MIN_L if nmos else R.HV_PMOS_MIN_L)  # Gat.a3 / a4
    device_act = [a for a in c.boxes("Activ") if spacing(a, tgo) == 0 and inside(a, tgo)]
    assert device_act and all(inside(a, tgo, R.TGO_EN_ACT) for a in device_act)  # TGO.a
    ring = [a for a in c.boxes("Activ") if a not in device_act]
    assert ring and all(spacing(a, tgo) >= R.TGO_S_ACT for a in ring)  # TGO.b
    assert tgo[2] - tgo[0] >= R.TGO_W and tgo[3] - tgo[1] >= R.TGO_W  # TGO.f
    gates = sorted(g[0] for g in channel)
    assert all(
        b - a_end >= R.HV_GAT_S
        for a_end, b in zip([g + ln for g in gates], gates[1:], strict=False)
    )  # Gat.b1
    if nmos:  # pSD.j1: the ring's pSD stays 0.4 um from the NFET gate
        assert all(spacing(g, p) >= R.HV_PSD_S_NFET_GATE for g in channel for p in c.boxes("pSD"))
    else:  # pSD.i1 around the PFET gates, NW.c1 around the P+ Activ
        psd = max(c.boxes("pSD"), key=lambda b: b[2] - b[0])
        assert all(inside(g, psd, R.HV_PSD_EN_PFET_GATE) for g in channel)
        nw = one(c, "NWell")
        assert all(inside(a, nw, R.HV_NW_EN_PACT) for a in device_act)
    assert inside(tgo, m.bounding_box(), R.HALO_HV // 2 + 0)


@pytest.mark.parametrize(("nmos", "ln", "rule"), [(True, 440, "Gat.a3"), (False, 390, "Gat.a4")])
def test_hv_gate_length_minimum(nmos: bool, ln: int, rule: str) -> None:
    with pytest.raises(dg.MosError, match=rule):
        dg.Mosfet(nmos, "m", 1000, ln, 1, hv=True)
    dg.Mosfet(nmos, "m", 1000, ln, 1, hv=False)  # the lv device allows it


# ---------------------------------------------------------------------------- netlist glue


def test_device_spec_reads_the_netlist_models() -> None:
    kind, block, p, nets = device_spec(
        "XR1", "rppd", {"w": 0.5e-6, "l": 2e-6, "b": 1}, ["a", "b", "vss"]
    )
    assert (kind, block) == ("res", "rppd_w500_l2000_b1") and nets == {"1": "a", "2": "b"}
    assert p["pcell"] == "rppd" and p["b"] == 1
    kind, block, _, nets = device_spec("XC1", "cap_cmim", {"w": 6e-6, "l": 5e-6}, ["p", "m"])
    assert (kind, block, nets) == ("cap", "cmim_w6000_l5000", {"PLUS": "p", "MINUS": "m"})
    kind, block, p, nets = device_spec(
        "XM1", "sg13_hv_pmos", {"w": 2e-6, "l": 4e-7, "ng": 2}, ["d", "g", "s", "s"]
    )
    assert block == "pmoshv_w2000_l400_ng2_t" and p["hv"] is True and "B" not in nets
    assert device_spec("XR", "res_rsil", {"w": 1e-6, "l": 1e-6}, ["a", "b"])[1].startswith("rsil_")
    with pytest.raises(ValueError, match="multiplier"):
        device_spec("XR", "rsil", {"w": 1e-6, "l": 1e-6, "m": 2}, ["a", "b"])
    with pytest.raises(ValueError, match="needs 2 terminals"):
        device_spec("XR", "rsil", {"w": 1e-6, "l": 1e-6}, ["a"])
    assert lvs_params("rppd", {"b": 1}) == {"ps": pytest.approx(180e-9)}
    assert lvs_params("rppd", {"b": 0}) == {} and lvs_params("sg13_lv_nmos", {}) == {}


def test_lvs_netlist_uses_the_card_letters_of_the_deck() -> None:
    text = (
        ".subckt t a b c vss\n"
        "XR1 a b vss rppd w=0.5u l=2u b=1 m=1\n"
        "XC1 b c cap_cmim w=6u l=6u m=1\n"
        "XM1 a b c vss sg13_hv_nmos w=2u l=0.5u ng=2 m=1\n"
        "XR2 a c vss rsil w=1u l=2u\n"
        ".ends t\n"
    )
    be = MagicalDevicesBackend()
    out = be._lvs_spice(dev.pick_circuit(parse_spice(text), None, text), "ihp-sg13g2", None)
    lines = {ln.split()[0]: ln for ln in out.splitlines() if ln[:1] in "RCM"}
    assert set(lines) == {"R1", "C1", "M1", "R2"}
    assert "ps=1.8e-07" in lines["R1"].replace("180n", "1.8e-07") or "ps=180n" in lines["R1"]
    specs = be._device_specs(dev.pick_circuit(parse_spice(text), None, text), "ihp-sg13g2", {})
    assert [s.kind for s in specs] == ["res", "cap", "mos", "res"]
    assert specs[2].nets["B"] == "vss"  # the guard ring is the bulk pin


def test_library_names_magical_as_producer_and_generator() -> None:
    assert MagicalDevicesBackend.library_producer == "magical"
    assert MagicalDevicesBackend.library_generator == "magical"
