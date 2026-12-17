# PDKs and backends

Two open PDKs are first class: **IHP SG13G2** (`ihp-sg13g2`) and **SkyWater SKY130A**
(`sky130A`). A design carries its PDK (`Design.pdk`; the New Design dialog has a PDK picker fed
by `GET /api/v1/pdks`), so one project can hold designs on both.

## Descriptors and roots

`src/aicdo/pdks/data/<name>.yaml` references files of an installed PDK relative to its root
(never copies them): layer map, `.lyp`, `.lyt`, tech LEF (the routing `Tech`), KLayout DRC and
LVS decks, Magic rc / Netgen setup, xschem rc, ngspice / Xyce model libraries and corners. The
descriptor also carries what the decks need to run (`drc_vars`, `lvs_vars`, `env`), layers the
`.map` lacks (`extra_layers`), the pin and label datatypes, and `drc_variants`.

One project, two PDKs: the root of a PDK is found per call, in this order

1. `[pdk_roots] <name> = "<path>"` in `aicdo.toml` / the user config;
2. `pdk_root` when it is that PDK's own root (its layer map exists below it);
3. `pdk_root/<container_subdir>` (`sky130A`, `IHP-Open-PDK/ihp-sg13g2`), so
   `pdk_root = "~/Workspace/tools/PDKs"` serves both;
4. else `pdk_root` unchanged (a single-PDK project behaves as before).

`Engine._ctx` resolves it for the design's PDK (`BackendContext.pdk_root`) and hands the whole
table over as `BackendContext.pdk_roots` (workers get it too), so a backend that loads a
descriptor for another PDK than the context's still finds its files.

Verified against the install (volare `sky130A`, `libs.tech/*`, `libs.ref/*`): every path of
`sky130A.yaml` exists. Notes from that check:

- The install's `sky130A.lyt` names `sky130.lyp`; the real file is `sky130A.lyp` (descriptor
  uses the real one).
- `tech_lef` is `sky130_fd_sc_hd__nom.tlef`, the only tech LEF of the install; it gives
  `li1` (local interconnect, vertical, pitch 0.46), `met1`..`met5` and the cuts `mcon`, `via`,
  `via2`, `via3`, `via4`. `licon` has no routing layer below and is not in the `Tech`.
- The KLayout DRC deck `sky130A_mr.drc` **runs no rule group unless `feol`, `beol`, `offgrid`
  are switched on** (an unswitched run reports 0 violations on anything), so the descriptor
  sets them (`drc_vars`). It reads `$top_cell` / `$thr` (the klayout backend passes both the
  IHP and the sky130 spellings).
- The KLayout LVS deck names the substrate net itself (`sky130_gnd`); the backend passes the
  netlist's ground port as `lvs_sub`. Schematic devices must be `X` calls with SI `w` / `l`
  (`convert_subckts: "true"` in `lvs_vars`).
- **Top cell names.** The KLayout LVS decks pair the layout top cell with the schematic
  subcircuit of the same name (IHP: "Can't find a schematic counterpart for the top cell"). When
  they differ (a GDS exported from an AICL canvas is `aicdo_<design>` / `aicdo_<design>_ho`, any
  imported GDS may be named anything), the klayout backend writes a copy of the netlist next to
  the report (`<layout>_schematic.sp`) with the schematic top subcircuit renamed to the layout
  top, and says so ("LVS: layout top aicdo_ota_ho compared as schematic top ota5t"). The
  originals are never touched. The decks have no variable for this. Layout top: option
  `layout_top`, else the request's `cell`, else the GDS's single top cell. Schematic top: option
  `schematic_top`, else the request's `top` (the Verification stage passes the design's top, or
  the device library's cell), else the only / last `.subckt`; a subcircuit already named like
  the layout top is used as is. The Verification stage's LVS of a layout built from a native
  device library uses the library's `netlist_lvs.sp` (M cards, drawn devices) unless
  `netlist_path` is given.
- The Magic rc reads `$PDK_ROOT` as the directory *holding* `sky130A` (`env` in the
  descriptor); Netgen needs the schematic devices as `X` subcircuit calls to name the pins like
  the extracted layout.
- sky130 netlists write `w` / `l` as plain micrometres (`w=4 l=0.5`); SI values (`4u`) are
  accepted by the native engine and ALIGN preparation.
- LVS reference forms (generic, driven by `device_cards`; `ir/netlist_convert.py`). The two
  readers disagree on sky130 units: the PDK's Magic / Netgen extraction writes plain
  micrometres (`w=2.5`, so `2.5u` is a 2.5e-6 difference of 200%), KLayout reads a bare number
  as metres (`w=2.5` would be 2.5 m). Magic's LVS therefore compares against a copy
  `<reference>_pdk_form.sp` (X calls, plain micrometres where `plain_length_unit` is set, the
  card's own multiplier as `m`) and says so in a message; a reference already in that form (the
  fixtures, a stdcell library) is passed on untouched. KLayout's LVS copy (`*_lvs_cards.sp`)
  spells bare micrometres as SI. Both accept either form of a sky130 reference.
- Multiplier: Netgen's sky130 setup deletes `mult` (and `nf`), so `mult=2` against a `mult=1`
  layout was a false match; KLayout's reader applies only `m`. Both copies write the card's
  `mult` as `m` (once: `apply_call_multipliers` folds it first when it flattens calls with
  `m`). Finger meaning, measured on the extraction: Netgen and KLayout compare the total width
  (fingers summed) against the reference `w`; neither reads `nf`, so the native sky130 layout
  (total `w` over `nf` fingers) matches `w=4 nf=2`, while the descriptor's `w_total: false`
  (per finger) is not checked by either tool.
- Netgen verdict: "Final result: Circuits match uniquely." can follow "Netlists match uniquely
  with property errors." (a wrong `w` / `l` / `m`); property errors are a mismatch and are named
  (`w layout 4 vs reference 9 (delta 76.9%)`) in the message and the report metadata.
- KLayout's sky130 LVS deck exits with code 1 after "Netlists don't match"; with the log stating
  it and the report written, that is a mismatch verdict, not a failed run.
- DRC deck variants: IHP has `default` (`ihp-sg13g2.drc`) and `maximal` (`sg13g2_maximal.drc`,
  adds the minimum-area rules M2.d / M3.d; AICL's runner uses it). sky130A has only `default`
  (asking for `maximal` there is an error that lists the variants). Select with the DRC option
  `deck_variant=default|maximal` or the klayout backend setting `deck_variant`; the result
  carries `deck` and `deck_variant`.

## Support matrix

Placing on another backend's cell: native, MAGICAL (real PDK) and AICL place a design's device
library (IHP verified; sky130A untried) without rebuilding the cell; ALIGN, BAG and the MAGICAL
mock flow rebuild it (or refuse with `[stages] foreign_cell = "error"`), see
[architecture.md](architecture.md) "Device library".

Design under test: the 5-transistor OTA (`tests/fixtures/xschem/ota5t.spice` on IHP,
`tests/fixtures/sky130/ota5t.spice` on sky130A). DRC / LVS are KLayout with the PDK decks
unless said otherwise. "0 / match" = 0 violations, netlists match.

| Backend | IHP SG13G2 | SKY130A |
|---|---|---|
| **native** devices | IHP PCells (`sg13_lv_nmos/pmos`, `rsil`, `rppd`) | built-in MOS generator (`sky130_fd_pr__nfet_01v8/pfet_01v8`; the PDK PCells need gdsfactory) |
| native `rows` + `maze` | 0 / match (HPWL 41.5, wire 37.7 um, 30 vias) | 0 / match (HPWL 37.5, wire 44.0 um, 28 vias) |
| native `anneal` + `maze` | 0 / match (HPWL 30.6, wire 24.5 um, 32 vias) | 0 / match (HPWL 35.6, wire 36.2 um, 33 vias) |
| native `magical.ideaplace` + `maze` | 1 (V2.a) / match | not run |
| **Magic / Netgen** | stdcell inverter 0 / match (still, with `magic_ports` on); native OTA, `rows` and `anneal` + `maze`: Magic DRC 0, Netgen "match uniquely", pins included (`magic_ports: true`; without ports Netgen ended with "Top level cell failed pin matching"); a 9 um width on two transistors: property errors, mismatch | native `rows` and `anneal` OTA: Magic DRC 0, Netgen "match uniquely"; wrong width and `mult=2` against a `mult=1` layout: mismatch; `mult=2` against a `mult=2` layout: match |
| **ngspice** (tt, op + ac) | DC gain 25.07 dB, 0 dB at about 23.3 MHz | DC gain 35.85 dB, GBW 22.84 MHz |
| **Xyce** 7.10 | same as ngspice (PSP103 plugin) | loads `sky130.lib.spice` as it is: 35.85 dB, GBW 22.85 MHz |
| **AICL** (editor process) | `ihpSG13G2`: 0 / match (editor runner and KLayout) | `sky130A`: editor DRC clean, LVS match; KLayout on the export 0 / match; sim: gain 46.6 dB, UGB 3.27 MHz, PM 46.9 deg |
| **ALIGN** | forked PDK: NMOS, mirror, diff pair, routed OTA 0 DRC (LVS not checked) | forked PDK: NMOS and routed OTA (`align_ota5t.sp`) 0 DRC (LVS not checked) |
| **MAGICAL** | IdeaPlaceEx HPWL 53.8 + Anaroute 74.5 um: 0 / match; native `rows`/`anneal` + Anaroute 0 / match | IdeaPlaceEx works (HPWL 47.5); Anaroute routes 0 of 5 nets (blocked, below) |
| **BAG** | inverter with taps 0 / match, without taps 1 (LU.b) | inverter 0 DRC |

Native device coverage: IHP has LV and HV MOS, resistors (`rsil`, `rppd`), MIM caps and `m`
(see [backends/native.md](backends/native.md)); sky130 has LV MOS with `m` / `mult` (HV, resistors
and caps are rejected). Not covered on either PDK: guard rings, dummies, density fill.

### How the GUI and API use the matrix

Each backend class declares `pdks` (PDK -> ops it works for, `None` = any / unknown;
`aicdo.backends.base.Backend.pdk_support`). `core/stages.py` marks a backend that does not
support the effective PDK as not ok ("does not support sky130A", or "... for layout.route" when
only some ops work, e.g. MAGICAL on sky130A: place yes, route no); automatic backend choice skips
it and the stage's backend dropdown shows it disabled with that reason. The effective PDK is the
`pdk` stage param (`GET .../stages/{stage}/backends?pdk=`), else for cell creation the PDK the
netlist's device models identify (`aicdo.pdks.names.detect_pdk`), else the design's PDK.

### What is blocked, and why

- **MAGICAL Anaroute on sky130A.** The techfile / LEF generated from the sky130 `Tech` loads
  (after making the via-rule enclosures symmetric and lower >= upper, which Anaroute asserts),
  IdeaPlaceEx places, but Anaroute finishes with 0 wires and all 5 nets unrouted. The li1
  pin layer (vertical, 0.17 um strips, local interconnect) probably does not fit Anaroute's
  Metal1 pin model; not diagnosed further. The placement itself is usable (the
  `placement.json` handoff below), e.g. routed by native `maze`.
- **Native sky130 devices** are generated from the design rules, not from the PDK's own PCells
  (`libs.tech/klayout/python/cells` needs `gdsfactory`, which is not installed).
- **sky130 model bins.** With the ngspice / Xyce `sky130.lib.spice`, some `w`, `l`, `nf`
  combinations hit broken bins (for example `w=4 l=1 nf=2` aborts with a BSIM4 "Dsub negative"
  error, `w=8 l=1 nf=2` conducts 20x too much). The fixture uses combinations that were
  checked (`nf=1` for the long devices).
- **ALIGN sky130** needs the width rules of the abstraction (multiples of the 210 nm fin pitch,
  2..12 fins, even `nf`, 150 nm gates); `options.quantize=true` in the staged ops fixes a netlist.
  LVS and resistors / MIM caps are not checked.

## Placement handoff from MAGICAL

`layout.place` on the magical backend writes `placement.json` (the `Placement` IR with a
`source` block, `backend: magical`) and returns it as a `placement` artifact, for the mock-PDK
flow (the driver reports every child's offset, flip and size) and for the IHP / sky130 path
(the native engine's file, relabelled as made by MAGICAL). A routing stage can then take
`placement_from=<job>`; see the handoff section of [architecture.md](architecture.md).
