"""pya device script of the native engine for SkyWater SKY130A.

The sky130 KLayout PCells need `gdsfactory` (not installed, and not a dependency of aicdo), so
the MOS generator is written here from the SKY130 design rules (diff, poly, licon1, li1, npc,
nsdm / psdm, nwell, tap). It follows the same contract as the IHP script in `scripts.py`: it
returns one cell per distinct device plus its abstract, with the pins on the first routing layer
(`li1`, the local interconnect; the router reaches it through `mcon`).

Geometry of one multi-finger MOS (nm, origin at the lower left of the diffusion; x runs along
the channel, y along the width)::

        [ gate pad: li1 + licon + npc on a poly bar ]      poly bar joins all fingers
        ====== S bus (li1) =============================
           |   |   |   source strips (li1) over licon columns
        [diff: S | gate | D | gate | S ...]  fingers, licons 170, pitch 340
           |   |   |   drain strips
        ====== D bus (li1) =============================
    [ptap / ntap]--- bulk tap on the left, li1 bar to the source when the bulk is tied

Rules used (sky130 DRM / KLayout `sky130A_mr.drc`): licon 0.17 square, spacing 0.17; poly
width >= 0.15, spacing >= 0.21, gate extension 0.15; source / drain strip 0.30 (licon to gate
0.065); diff enclosure of licon >= 0.06; li1 width/spacing 0.17, area 0.0561, no two adjacent
licon edges with less than 0.08 li1 enclosure; tap 0.41 square with licon; diff to tap 0.30;
nsdm / psdm enclose diff and tap by 0.125; npc 0.28 square around the poly licon; nwell
encloses everything of a PMOS by 0.2.
"""

from __future__ import annotations

DEVICES_SKY130 = r"""
NWELL, DIFF, TAP, POLY = (64, 20), (65, 20), (65, 44), (66, 20)
LICON, LI, NSDM, PSDM, NPC = (66, 44), (67, 20), (93, 44), (94, 20), (95, 20)

LIC = 170          # licon size and spacing
SD = 300           # source / drain strip width (x)
DIFF_ENC = 60      # diff beyond the first / last licon (y)
LI_END = 80        # li1 beyond the first / last licon (y)
LI_W = 170         # li1 strip width
GAP = 300          # diff to tap spacing (>= 0.27)
TAP_W = 410        # tap square (licon + 2 * 0.12)
SDM_ENC = 125      # nsdm / psdm enclosure of diff and tap
NWELL_ENC = 200    # nwell enclosure
POLY_END = 150     # gate poly beyond the diffusion
HALO = 200         # empty margin inside the abstract (half the spacing between devices)
HALO_NWELL = 640   # same for PMOS: two nwells must be 1.27 apart (nwell.2a), 0.635 each
MIN_W = 290        # smallest finger the licon column fits in


def snap5(v):
    return int(round(v / 5.0)) * 5


class Dev:
    def __init__(self):
        self.regs = {}
        self.pins = {}  # name -> [Box]

    def add(self, key, x1, y1, x2, y2):
        self.regs.setdefault(key, pya.Region()).insert(_box(x1, y1, x2, y2))

    def pin(self, name, x1, y1, x2, y2):
        self.pins.setdefault(name, []).append(_box(x1, y1, x2, y2))
        self.add(LI, x1, y1, x2, y2)


def build_mos(spec):
    pol, ng = spec["polarity"], int(spec["ng"])
    length, wtot = snap5(spec["l_nm"]), snap5(spec["w_nm"])
    tied = bool(spec.get("tied", False))
    if length < 150:
        raise RuntimeError("gate length %d nm is below the sky130 minimum of 150 nm" % length)
    wf = snap5(wtot / float(ng))
    if wf < MIN_W:
        raise RuntimeError("finger width %d nm is below the %d nm the licon column needs"
                           % (wf, MIN_W))
    d = Dev()
    pitch = SD + length
    ndiff = (ng + 1) * SD + ng * length
    n_lic = max(1, (wf + 50) // 340)
    span = 340 * n_lic - LIC
    yc0 = snap5((wf - span) / 2.0)
    lic_bot, lic_top = yc0, yc0 + span
    d.add(DIFF, 0, 0, ndiff, wf)

    # ---- source / drain licons and li1 strips
    d0 = lic_bot - LI_END - LI_W - LI_W          # drain bus (below the diffusion)
    s0 = lic_top + LI_END + LI_W                 # source bus (above the diffusion)
    s_strips, d_strips = [], []
    for k in range(ng + 1):
        x1 = k * pitch + (SD - LI_W) // 2
        for i in range(n_lic):
            y = lic_bot + 340 * i
            d.add(LICON, x1, y, x1 + LIC, y + LIC)
        if k % 2 == 0:
            d.pin("S", x1, lic_bot - LI_END, x1 + LI_W, s0 + LI_W)
            s_strips.append(x1)
        else:
            d.pin("D", x1, d0, x1 + LI_W, lic_top + LI_END)
            d_strips.append(x1)
    if len(s_strips) > 1:
        d.pin("S", s_strips[0], s0, s_strips[-1] + LI_W, s0 + LI_W)
    if len(d_strips) > 1:
        d.pin("D", d_strips[0], d0, d_strips[-1] + LI_W, d0 + LI_W)

    # ---- gate: poly fingers, a bar above the source bus, licon + npc + li1 pad
    gx = [SD + j * pitch for j in range(ng)]
    pb0 = s0 + LI_W + LI_W
    pbar_top = pb0 + 330
    for x in gx:
        d.add(POLY, x, -POLY_END, x + length, pbar_top)
    xc = snap5((gx[0] + gx[-1] + length) / 2.0)
    d.add(POLY, min(gx[0], xc - 165), pb0, max(gx[-1] + length, xc + 165), pbar_top)
    d.add(LICON, xc - 85, pb0 + 80, xc + 85, pb0 + 250)
    d.add(NPC, xc - 140, pb0 + 25, xc + 140, pb0 + 305)
    d.pin("G", xc - 165, pb0, xc + 165, pbar_top)

    # ---- bulk tap on the left: ptap (nmos, in the substrate) or ntap (pmos, in the well)
    ym = snap5(wf / 2.0)
    tx = -GAP - TAP_W // 2
    d.add(TAP, tx - TAP_W // 2, ym - TAP_W // 2, tx + TAP_W // 2, ym + TAP_W // 2)
    d.add(LICON, tx - 85, ym - 85, tx + 85, ym + 85)
    tap_sdm = NSDM if pol == "p" else PSDM
    d.add(tap_sdm, tx - TAP_W // 2 - SDM_ENC, ym - TAP_W // 2 - SDM_ENC,
          tx + TAP_W // 2 + SDM_ENC, ym + TAP_W // 2 + SDM_ENC)
    if tied:
        d.pin("S", tx - 165, ym - 85, s_strips[0] + LI_W, ym + 85)
    else:
        d.pin("B", tx - 165, ym - 85, tx + 165, ym + 85)

    # ---- implant over the diffusion (and the gates), nwell for pmos
    dev_sdm = PSDM if pol == "p" else NSDM
    d.add(dev_sdm, -SDM_ENC, -SDM_ENC, ndiff + SDM_ENC, wf + SDM_ENC)
    if pol == "p":
        left = tx - TAP_W // 2
        d.add(NWELL, left - NWELL_ENC, -NWELL_ENC, ndiff + NWELL_ENC, wf + NWELL_ENC)
        d.add(NWELL, left - NWELL_ENC, ym - TAP_W // 2 - NWELL_ENC, left + 2 * NWELL_ENC,
              ym + TAP_W // 2 + NWELL_ENC)
    return d


def main():
    ly = pya.Layout()
    ly.dbu = 0.001
    cells, blocks = [], {}
    for spec in PARAMS["devices"]:
        if spec["kind"] != "mos":
            raise RuntimeError("the sky130 native engine generates MOS devices only")
        d = build_mos(spec)
        allbox = pya.Box()
        for r in d.regs.values():
            allbox += r.bbox()
        for boxes in d.pins.values():
            for b in boxes:
                allbox += b
        halo = HALO_NWELL if spec["polarity"] == "p" else HALO
        dx, dy = snap5(halo - allbox.left), snap5(halo - allbox.bottom)
        width = snap5(allbox.width() + 2 * halo)
        height = snap5(allbox.height() + 2 * halo)
        cell = ly.create_cell(spec["block"])
        t = pya.Trans(dx, dy)
        for key, r in d.regs.items():
            li = ly.layer(key[0], key[1])
            for poly in r.merged().each():
                cell.shapes(li).insert(poly.transformed(t))
        pins = []
        for pname in sorted(d.pins):
            shapes = []
            for b in d.pins[pname]:
                bb = b.transformed(t)
                shapes.append({"layer": "li1", "x1": bb.left, "y1": bb.bottom,
                               "x2": bb.right, "y2": bb.top})
            pins.append({"name": pname, "shapes": shapes})
        blocks[spec["block"]] = {"name": spec["block"], "width": width, "height": height,
                                 "pins": pins, "cell": spec["block"]}
        cells.append(cell)
    _write(ly, PARAMS["out_gds"], cells)
    RESULT["blocks"] = blocks
"""
