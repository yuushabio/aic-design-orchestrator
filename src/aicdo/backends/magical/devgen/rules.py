"""IHP SG13G2 rule set for the MAGICAL device generator fork.

Replaces MAGICAL's `glovar.tsmc40_glovar` (a TSMC40-like mock PDK). All values are in nm; the
GDS layer numbers and the design rules come from the IHP-Open-PDK (Apache-2.0), ihp-sg13g2:

- `SG13G2_os_layout_rules.pdf` Rev 0.4 (rule names are quoted next to every value);
- `libs.tech/klayout/tech/sg13g2.map` (layer numbers);
- `libs.tech/klayout/tech/drc/rule_decks/sg13g2_tech_default.json` and `ihp-sg13g2.drc`, the KLayout
  deck the result is checked with (`nactiv = Activ not pSD`: there is no drawn n+ implant).

Rules of the MOS generator come first, then the thick-gate-oxide (hv MOS), the poly resistor and
the MIM capacitor ones; each value names its rule (and the PCell parameter when the rule is not in
the PDF, see the comments). Python 3.8 compatible.
"""

from __future__ import annotations

PDK = "ihp-sg13g2"
#: Manufacturing grid (deck `grid` 0.005 um).
GRID = 5

#: name -> (GDS layer, datatype) from sg13g2.map / the deck's layer definitions.
LAYERS: dict[str, tuple[int, int]] = {
    "Activ": (1, 0),
    "GatPoly": (5, 0),
    "Cont": (6, 0),
    "nSD": (7, 0),  # drawn only inside rhigh (Rhi.b note)
    "Metal1": (8, 0),
    "pSD": (14, 0),
    "RES": (24, 0),  # rsil definition layer (Rsil.b / Rsil.f)
    "SalBlock": (28, 0),
    "NWell": (31, 0),
    "ThickGateOx": (44, 0),
    "MIM": (36, 0),
    "Metal5": (67, 0),
    "EXTBlock": (111, 0),
    "TopVia1": (125, 0),
    "TopMetal1": (126, 0),
    "PolyRes": (128, 0),  # resistor body marker the LVS deck measures (`polyres_drw`)
    "Vmim": (129, 0),
}
#: layer of the router-facing pin shapes of the abstract (the layer name of the tech LEF).
PIN_LAYER = "Metal1"

# --- Metal1 / Cont
M1_W = 160  # M1.a  min Metal1 width
M1_S = 180  # M1.b  min Metal1 space
M1_AREA = 90_000  # M1.d  min Metal1 area 0.09 um2 (nm2)
CONT = 160  # Cnt.a  Cont width (min = max)
CONT_S = 180  # Cnt.b  min Cont space
M1_ENDCAP = 50  # M1.c1  Metal1 end-cap enclosure of Cont (M1.c side enclosure is 0)

# --- Activ / GatPoly
ACT_W = 150  # Act.a  min Activ width
ACT_S = 210  # Act.b  min Activ space
ACT_EN_CONT = 70  # Cnt.c  Activ enclosure of Cont
GAT_W = 130  # Gat.a  min GatPoly width (= minimum channel length of the 1.2 V devices)
GAT_S = 180  # Gat.b  min GatPoly space
GAT_ENDCAP = 180  # Gat.c  GatPoly extension over Activ (end cap)
GAT_ACT_S = 70  # Gat.d  min GatPoly space to Activ
GAT_EN_CONT = 70  # Cnt.d  GatPoly enclosure of Cont
CONT_POLY_ACT_S = 140  # Cnt.e  Cont on GatPoly space to Activ
CONT_ACT_POLY_S = 110  # Cnt.f  Cont on Activ space to GatPoly

# --- implants and well
PSD_W = 310  # pSD.a  min pSD width
PSD_S = 310  # pSD.b  min pSD space
PSD_EN_PACT_NW = 180  # pSD.c   pSD enclosure of P+Activ in NWell
PSD_EN_PACT_PW = 30  # pSD.c1  pSD enclosure of P+Activ in PWell
PSD_S_NACT_PW = 180  # pSD.d   pSD space to unrelated N+Activ in PWell
PSD_S_NACT_NW = 30  # pSD.d1  pSD space to N+Activ in NWell
PSD_EN_PFET_GATE = 300  # pSD.i   pSD enclosure of the PFET gate
PSD_S_NFET_GATE = 300  # pSD.j   pSD space to the NFET gate
PSD_OV_CONT = 90  # Cnt.g2  pSD overlap of Cont on P+Activ (Cnt.g1: space to Cont on N+Activ)
NW_W = 620  # NW.a   min NWell width
NW_S = 620  # NW.b   min NWell space (same net; NW.b1 1.8 um between different nets)
NW_EN_PACT = 310  # NW.c   NWell enclosure of P+Activ
NW_EN_TIE = 240  # NW.e   NWell enclosure of an N+Activ tie
NW_S_PTIE = 240  # NW.f   NWell space to a P+Activ substrate tie
NW_S_NACT = 310  # NW.d   NWell space to external N+Activ

# --- devices
MIN_L = GAT_W  # sg13_lv_*: 0.13 um
#: smallest finger width: a Cont plus its Activ enclosure (Cnt.c) must fit.
MIN_W = CONT + 2 * ACT_EN_CONT

# --- thick gate oxide: sg13_hv_nmos / sg13_hv_pmos (3.3 V devices), PDF section 5.7 and 5.3-5.5
HV_NMOS_MIN_L = 450  # Gat.a3  min GatPoly width, channel length of a 3.3 V NFET
HV_PMOS_MIN_L = 400  # Gat.a4  min GatPoly width, channel length of a 3.3 V PFET
HV_GAT_S = 250  # Gat.b1  min space between unrelated 3.3 V GatPoly over Activ
TGO_EN_ACT = 270  # TGO.a  ThickGateOx extension over Activ
TGO_S_ACT = 270  # TGO.b  min space ThickGateOx to Activ outside the thick-oxide region
TGO_EN_GATE = 340  # TGO.c  ThickGateOx extension over GatPoly over Activ
TGO_S_GATE = 340  # TGO.d  min space ThickGateOx to GatPoly over Activ outside
TGO_W = 860  # TGO.f  min ThickGateOx width
TGO_S = 860  # TGO.e  min ThickGateOx space (merge below it)
HV_PSD_EN_PFET_GATE = 400  # pSD.i1  pSD enclosure of a PFET gate inside ThickGateOx
HV_PSD_S_NFET_GATE = 400  # pSD.j1  pSD space to an NFET gate inside ThickGateOx
HV_NW_EN_PACT = 620  # NW.c1  NWell enclosure of P+Activ inside ThickGateOx
HV_NW_EN_TIE = 620  # NW.e1  NWell enclosure of an N+ tie inside ThickGateOx (ring is outside it)

# --- poly resistors rsil / rppd / rhigh, PDF sections 6.2-6.4 (the PCells' `rsil_*` values)
RES_W_MIN = 500  # Rsil.a / Rppd.a / Rhi.a  min GatPoly (resistor body) width
RES_L_MIN = 500  # Rsil.f  min RES length; Rppd.e / Rhi.f  min SalBlock length
RHIGH_L_MIN = 960  # rhigh_minL of sg13g2_tech.json (model range; the PDF rule is 0.50)
RES_EXT_EN = 180  # Rsil.e / Rppd.d / Rhi.e  EXTBlock enclosure of GatPoly
RES_PSD_EN = 180  # Rppd.b / Rhi.c  pSD (and nSD) enclosure of GatPoly
RSIL_RES_S_CONT = 120  # Rsil.b  min RES space to Cont
SAL_EN = 200  # Sal.c  SalBlock extension over GatPoly (sides of the body)
SAL_S_CONT = 200  # Rppd.c / Rhi.d  SalBlock space to Cont (min = max: exactly 0.20)
SAL_W = 420  # Sal.a  min SalBlock width
RES_PS = 180  # `rppd_defPS` / Rppd poly space of the PCell's meander (the model's R uses it)
RES_MAX_BENDS = 1  # meanders with contacts out of the resistor square (b > 1) are not drawn

# --- MIM capacitor cmim, PDF section 6.11 and TopVia1 (5.21)
MIM_W_MIN = 1140  # MIM.a  min MIM width
MIM_A_MIN = 1_300_000  # MIM.f  min MIM area (nm2)
MIM_A_MAX = 5_625_000_000  # MIM.g  max MIM area per device (nm2)
MIM_S = 600  # MIM.b  min MIM space
MIM_M5_EN = 600  # MIM.c  Metal5 enclosure of MIM
MIM_EN_VIA = 360  # MIM.d  MIM enclosure of the top-plate via (Vmim; PCell `Mim_d`)
MIM_TM1_S = 600  # MIM.e  min TopMetal1 space to MIM (TopMetal1 of other nets)
TV1_W = 420  # TV1.a  TopVia1 / Vmim width (min = max)
TV1_S = 420  # TV1.b  min TopVia1 space; the PCell pitch of the Vmim array is 0.84 um (cont_dist)
VMIM_S = 840  # PCell `cont_dist` between Vmim cuts
TV1_M5_EN = 100  # TV1.c  Metal5 enclosure of TopVia1
TV1_TM1_EN = 420  # TV1.d  TopMetal1 enclosure of TopVia1
TM1_W = 1640  # TM1.a  min TopMetal1 width
TM1_S = 1640  # TM1.b  min TopMetal1 space
M5_S = 210  # M5.b  min Metal5 space (wide metal: M5.e 0.24, M5.f 0.60 above 10 um wide)
M5_S_WIDE = 600  # M5.f  Metal5 space when a line is wider than 10 um with 10 um parallel run
M5_W = 200  # M5.a  min Metal5 width

# --- MAGICAL's lattice and pin style (kept from the original generator)
#: Source/drain strips and the gate pitch live on a lattice of one M1 width plus one M1 space
#: (MAGICAL: `min_w['M1'] + min_w['SP']`); every finger pitch is a multiple of it.
LATTICE = M1_W + M1_S
#: gap between M1 shapes of different nets (bars, strips, the guard ring). Anaroute's via pad on
#: Metal1 is 0.29 um (0.19 um cut + 2 x 0.05 um end cap) on a 0.16 um pin: it reaches 65 nm past
#: the pin and must still keep M1.b (0.18 um) to the next net, or the pin has "no via landing site".
PIN_GAP = 250
#: height of the source, drain and gate bars. Anaroute puts its via pads on a 100 nm grid, so a
#: 0.16 um bar may offer only a row at its very edge (the pad then reaches 145 nm out); 0.26 um
#: always has a row within 50 nm of the centre, where the pad reaches 65 nm out at most.
BAR_H = 260
#: Activ width of the guard ring: Cont + Activ enclosure on both sides.
RING_W = CONT + 2 * ACT_EN_CONT
#: pSD enclosure of the NMOS substrate ring (pSD.c1 30 nm, Cnt.g2 needs 90 nm over the Cont which
#: sits 70 nm inside the Activ, so 20 nm; 100 nm keeps the implant wider than pSD.a with margin)
RING_PSD_EN = 100
#: block halo (nm) added around a device's shapes in its abstract: half the largest same-layer
#: space of the cell on each side. P devices carry an NWell: 2 x 310 keeps NW.b between wells.
HALO_N = 160
HALO_P = 310
#: hv devices: half of TGO.e (0.86 um), the largest same-layer space of the cell
HALO_HV = 430


def snap(v: float, grid: int = GRID) -> int:
    """`v` (nm) rounded to the manufacturing grid."""
    return int(round(v / grid)) * grid


def lattice_ceil(v: float) -> int:
    """MAGICAL's `legal()`: round a length up to a multiple of the lattice pitch."""
    n = -(-int(round(v)) // LATTICE)
    return n * LATTICE
