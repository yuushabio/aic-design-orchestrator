# ALIGN PDK abstraction for IHP SG13G2

ALIGN PDK for the open-source IHP SG13G2 130nm SiGe BiCMOS process, adapted
from `pdks/SKY130_PDK`. Rule values were taken from the IHP-Open-PDK
repository: `SG13G2_os_layout_rules.pdf` (Rev 0.4) and the machine-readable
rule set `libs.tech/klayout/tech/drc/rule_decks/sg13g2_tech_default.json`;
GDS layer numbers from `libs.tech/klayout/tech/sg13g2.map`.

## Layer mapping

| ALIGN layer | SG13G2 layer (GDS) | Grid |
|---|---|---|
| Poly | GatPoly (5/0) | V, pitch 520 |
| M1 | Metal1 (8/0) | V, pitch 520, width 240 |
| V0 | Cont (6/0) | 160 sq, space 180 |
| M2 | Metal2 (10/0) | H, pitch 520, width 280 |
| V1 | Via1 (19/0) | 190 sq, space 220 |
| M3 | Metal3 (30/0) | V, pitch 520, width 240 |
| V2 | Via2 (29/0) | 190 sq |
| M4 | Metal4 (50/0) | H, pitch 520, width 280 |
| V3 | Via3 (49/0) | 190 sq |
| M5 | Metal5 (67/0) | V, pitch 1040, width 620 |
| V4 | Via4 (66/0) | 190 sq |
| M6 | TopMetal1 (126/0) | H, pitch 3360, width 1680 |
| V5 | TopVia1 (125/0) | 420 sq, space 420 |
| Active / Tap | Activ (1/0) | |
| Nselect | unused (195/0) | not nSD, see NOTICE |
| Pselect | pSD (14/0) | |
| Nwell | NWell (31/0) | |
| Hvt | ThickGateOx (44/0) | HV (3.3V) devices |
| CapMIMLayer | MIM (36/0) | |
| CapMIMContact | TopVia1 (125/0) | extraction-invisible MIM contact |

`Fin`, `Lvt`, `Rvt`, `Slvt`, `Npc` are abstraction-internal (mapped to unused
GDS layers 190-194 and never or only virtually drawn). Signal routing uses
M1-M5; TopMetal1/TopVia1 are reserved for the MIM cap top-plate connection
(and TopMetal2 is not modeled).

## Devices

Declared in `models.sp`:

- MOS: `sg13_lv_nmos`, `sg13_lv_pmos` (LV, 1.5V — no marking layer) and
  `sg13_hv_nmos`, `sg13_hv_pmos` (HV, 3.3V — drawn with ThickGateOx).
  Gate width `w` must be a multiple of the W-quantization pitch **260nm**
  (`design_info.Fin_pitch`); `nf` must be even; min `l` is 130nm (LV).
- Cap: `cap_cmim` MIM cap between Metal5 and TopMetal1, ~1.5 fF/um^2
  (`design_info.cap_density_fF_per_um2`), max 1000 fF per instance.
  Plain SPICE `c` instances are also accepted.
- Res / inductor model stubs are declared but the resistor generator is
  inherited untested from SKY130_PDK.

## Design decisions

- Contacted-poly/M1 pitch is 520nm: gate 130 + 2x (gate-to-contact 110) +
  contact 160, rounded up to the 5nm grid and matched to M1 pitch so the MOS
  generator can share gate/M1 tracks (same scheme as SKY130_PDK).
- M2 pitch 520 (not the 410 minimum): M1/M3 line-end stubs in the MOS unit
  cell are separated by `M2pitch - 2*(via/2 + end_enclosure)`; 520 keeps
  those gaps at/above the real M1 space (180) and Metal2-5 space (210).
  The unit cell is 28 "fins" x 260nm = 14 M2 tracks.
- M5 width 620 = TopVia1 420 + 2x TV1.c 100, so TopVia1 fits on an M5 track.
- M4 pitch equals the M2 pitch (520): auto-generated sub-blocks (e.g.
  current-mirror banks) expose pins on M4, and the placer snaps blocks to
  M2 rows — a coarser M4 pitch would push those pins off the routing grid.
- The MIM cap generator (`cap.py`) centers the plate on an M5 routing track
  (ALIGN's extractor connects vias to metal only at matching centerlines),
  contacts the top plate through an extraction-invisible TopVia1 patch
  (CapMIMContact), and brings both terminals down to **M3 pins** so pins stay
  on-grid for any placement (M5 pins sit on a 2x-M1-pitch grid and go
  off-grid on odd placement columns — the failure mode of the SKY130 cap).

## Usage

```sh
schematic2layout.py <netlist_dir> -p pdks/ihpsg13g2 -w <workdir>
```

Validated on: `examples/switched_capacitor_filter_ihp` (MOS + MIM caps,
0 shorts / 0 opens / 0 DRC) and a telescopic OTA (MOS only, 0 errors).

## Known limitations

- `GroupCaps` (common-centroid cap arrays) produce plate shorts — the PnR
  cap-array router is not adapted (same limitation as SKY130_PDK).
- The resistor generator (`res.py`) is a direct copy from SKY130_PDK and
  draws mock metal resistors; it has not been validated for SG13G2 (rsil,
  rppd, rhigh poly resistors with SalBlock are not modeled).
- The abstraction is conservative but not DRC-sign-off accurate: run the IHP
  KLayout DRC deck on the generated GDS before fabrication. Min-area rules
  (e.g. Metal2-5 0.144 um^2) are only approximated via MinL.
- Bipolar (HBT), varicaps, Schottky diodes and TopMetal2 are not modeled.

## AICDO fork

This copy lives in AICDO at `src/aicdo/backends/align/pdks/IHP_SG13G2/` and is the default PDK
of the AICDO ALIGN backend for the design PDK `ihp-sg13g2`. See `NOTICE` for the provenance and
the list of changes. Additional limits found while validating with the IHP KLayout DRC:

- Max transistor width is 12 fins (3.12 um) per device: the 28-fin unit cell needs 8 dummy fins
  per side. Use `m` or `nf` for more width.
- The drawn gate length is always 130 nm; `l` in the netlist is ignored. HV devices therefore
  violate the HV gate-length rules (Gat.a3/Gat.a4) of the `sg13g2_maximal.drc` deck.
