# gLayout backend (`glayout`)

[gLayout](https://github.com/idea-fasoc/OpenFASOC/tree/main/openfasoc/generators/glayout) is the
gdsfactory-based analog layout generator of OpenFASOC (PyPI `glayout`). Its cells are written once
against a `MappedPDK`; gLayout ships MappedPDKs for `sky130`, `gf180` and `ihp130`. The `glayout`
backend uses it as a **device-cell producer**: one DRC-clean transistor cell per distinct device of
the design's netlist, written as a device library that the native engine (or MAGICAL, AICL) places
and routes. It also draws gLayout's own cells whole (current mirror, differential pair, flipped
voltage follower, opamp). It is wired for **SKY130A** only; the other MappedPDKs are listed by the
probe but have no AICDO flow.

| Op | What it does |
|---|---|
| `layout.create_from_netlist` (`options.mode=devices`, the default and only mode) | one gLayout `nmos` / `pmos` cell per distinct transistor, written as a device library (`LayoutRef.device_lib`, producer `glayout`), plus a preview of the cells side by side |
| `generator.list_templates` | `nmos`, `pmos`, `current_mirror`, `diff_pair`, `flipped_voltage_follower`, `opamp` with their parameters and defaults |
| `generator.generate` | one of those cells whole, as a GDS (no LEF, no netlist) |

It declares `produces_device_library` (`mode=devices`) and `produces_device_library_pdks: [sky130A]`;
placing with native, MAGICAL or AICL then reads "places the glayout device library" through their
`consumes_device_library`. The backend itself does not place or route.

```
aicdo stage run ota cell -b glayout -p options.mode=devices          # -p options.guard_ring=true
aicdo stage run ota placing -b native
aicdo stage run ota routing -b native
aicdo stage run ota verification -a lvs -b klayout
```

## Install

`scripts/glayout/install.sh`, see [../install.md](../install.md#glayout) for the exact invocation
(`MEMCAP=8G scripts/memcap bash scripts/glayout/install.sh`). `glayout` 0.2.0 pins
`gdsfactory<=7.7.0` and `numpy<=1.24.0`: Python 3.10 or 3.11 only, so the script builds its own venv
(`~/Workspace/tools/glayout/venv`), on a standalone CPython 3.11 fetched with `uv` when the machine
has none. gLayout runs out of process: AICDO is not installed in that venv and gLayout is never
imported into aicdo's interpreter.

Settings (`[backends.glayout]`): `python` (the venv's Python; default
`~/Workspace/tools/glayout/venv/bin/python`) or `glayout_home` (the install prefix), `timeout`
(seconds per worker call, 900). Check: `aicdo backends probe glayout`; the probe reports gLayout's
version, the venv's Python and gdsfactory versions, the MappedPDKs gLayout ships (`pdks`: sky130,
gf180, ihp130), which of them AICDO can use (`aicdo_pdks`: `sky130A`), the model names each draws
and whether the SKY130A install is found. It is unavailable, with the reason, when there is no
venv Python (`bash scripts/glayout/install.sh`), when the setting points at a missing file, when
gLayout does not start (its error is quoted) or when the MappedPDK of a supported process is
missing.

## How a call runs

`runner.py` starts `worker.py` (`backends/glayout/worker.py`, stdlib plus gLayout, no AICDO import)
with the venv's Python, once per call, with `<command> request.json result.json` (commands `info`,
`devices`, `generate`); stdout and stderr go to `glayout_<command>.log` in the run directory, so the
call is logged to the job, cancellable and has a timeout. One `devices` call draws every cell of the
netlist in one process (the gLayout import costs a few seconds). Unit tests
replace the runner with a fake worker (`tests/unit/test_glayout.py`); this is the same shape as BAG's
`run_bag.sh` and MAGICAL's own interpreter, without a JSON-RPC loop.

## Devices mode

`backends/glayout/devices.py` (tool-free, unit-tested) plans, `ir/devicecell.py` (shared with BAG's
devices mode) reads the cells back and writes the library.

- **The netlist** is converted to standard SPICE first (the generic converter). Every device must be a
  transistor of the PDK (the PDK descriptor's `device_cards`: terminals `d g s b`); its polarity comes
  from the descriptor (`devices`, else `substrate_models`). Resistors, capacitors, diodes and
  sub-circuits are refused, naming them (the native engine draws the PDK's resistors).
- **Models.** gLayout draws what its MappedPDK names (`MappedPDK.models`): on sky130
  `sky130_fd_pr__nfet_01v8` and `sky130_fd_pr__pfet_01v8`. A `_lvt`, `_hvt`, `_g5v0d10v5` or other
  model is sent to the worker, which refuses it naming the cell and its instances (no silent
  fallback to the standard transistor).
- **Sizes.** `w` is the **total** width over the fingers (as the native engine and the KLayout LVS
  deck read it: the layout's extracted `W` matches the netlist `w`), so a cell gets
  `width = w / nf` per finger, `length = l`, `fingers = nf`. A multiplier `m` / `mult` other than 1 is
  refused (use `nf`): gLayout's `multipliers` are separate rows whose buses it does not join.
  gLayout snaps the width per finger and the length to its grid (10 nm); the worker measures the
  drawn gates (poly over diffusion), and when they differ from the request the library's LVS netlist
  gets the drawn sizes with a `warning:` per cell.
- **One cell per distinct device** (model, total width, length, fingers):
  `glayout_<nmos|pmos>_w<total nm>_l<nm>_nf<n>`, every instance an instance of it in the library.
- **Options** (`options.*`, the cell generator "gLayout devices (one cell per device, for other
  backends to place/route)", `x-request: {mode: devices}`):

| Option | Default | Meaning |
|---|---|---|
| `taps` | `tie` | `tie`: gLayout's tie ring around the transistor is the bulk pin `B` (an NMOS' p-tap on the substrate, a PMOS' n-tap in its N-well). `none`: no ring and no pin `B` (`B` is *unlaid*, warning): the bulk must come from tap cells of the design |
| `dummy` | false | dummy gates on both sides; gLayout ties them off, and strict LVS sees them as extra shorted devices (the layout then does not match the netlist) |
| `guard_ring` | false | a second, outer tap ring on the substrate (DRC and strict LVS stay clean) |
| `tap_layer` | true | map gLayout's tie rings onto the PDK's `tap` layer (see "Tap layer"); off keeps gLayout's own mapping |
| `dnwell` | false | deep N-well (NMOS: DRC clean; PMOS: gLayout 0.2.0 raises `KeyError: 'min_enclosure'`, reported by cell name). The NMOS bulk is then an isolated P-well, not the substrate (warning) |
| `sd_layer` | `met3` | the gLayout generic metal the source and drain buses are routed up to, where `D` and `S` are pins (gLayout's `met2` is SKY130 metal 1, `met3` is metal 2; the pin layer is the one the generic layer maps to) |
| `gate_layer` | `met2` | the same for the gate bus (pin `G`) |

- **Pins.** `D`, `G`, `S` are the metal shapes of gLayout's own ports (`source_*`, `drain_*`,
  `gate_*`; `tie_*` for `B`) on the pin layer and every shape of that layer touching them, merged and
  cut into rectangles; the library's `devices_pins.gds` labels each shape. Everything else on a
  routing layer (li1, the finger straps) is an obstruction. The cell file is flat; its origin is the
  lower left of the cell box; the box is the bounding box of every shape (wells included) plus a
  margin.
- **Margins** (`ir/devicecell.derive_margins`): so that any two cells of the library abut at their
  boxes without breaking a spacing, each cell's margin is derived from where its shapes stay from its
  box and from **gLayout's own `min_separation` rules** of the MappedPDK (N-well 1.27 um, implants,
  diffusion, poly, contacts, metals), not from a table of ours. A PMOS cell's N-well runs to its box,
  so it gets 0.64 um; an NMOS cell 10 nm. Verified on all pairs of the cells of `devices_varied.sp`,
  side by side and one above the other: 0 violations.
- **Tap layer (backend-side fix).** gLayout 0.2.0's sky130 MappedPDK maps its generic `active_tap` to
  the **diffusion** layer (65/20). The tie rings are then diffusion plus implant, which the SKY130
  KLayout extraction does not take for a well or substrate contact: the PMOS N-well taps tied nothing
  and strict LVS failed (the extracted bulks were two floating nets). The worker sets the process-wide
  mapping `glayers["active_tap"] = "tap"` (the PDK's own 65/44 layer) at run time, in memory; no
  gLayout source is touched. It is reported as a `note:` and can be switched off with `options.tap_layer=false` (devices mode and
  `generator.generate`).
- **LVS netlist** (`netlist_lvs.sp`): the transistors stay `X` calls with `w` / `l` in metres, which
  the KLayout deck reads with `convert_subckts` (the form native writes for sky130).
- **Files** in the run directory: `device_lib.json`, `devices.gds`, `devices_pins.gds`,
  `problem.json`, `netlist.sp`, `netlist_lvs.sp`, `devices_preview.gds` (the cell
  `<cell>_devices`), `cells/<block>.gds`, and `glayout/` with the worker's request, result, log and
  raw cell files. The `LayoutRef` is `kind=gds` (the preview), `backend=glayout`, `device_lib`.

## Measured (SKY130A, gLayout 0.2.0, KLayout deck `sky130A_mr.drc`, `feol beol offgrid`)

The SKY130A deck has no `maximal` variant: one deck, run with the PDK descriptor's switches.

**The 5T OTA** (`ota_5t` rendered for sky130A: two NMOS `w=2.5 l=0.5 nf=2`, two PMOS `w=5 l=0.5
nf=2`, one NMOS tail `w=2.5 l=1 nf=2`): three cells.

| Cell (instances) | Box (um) | DRC alone |
|---|---|---|
| `glayout_nmos_w2500_l500_nf2` (XM1, XM2) | 4.89 x 6.41 | 0 |
| `glayout_pmos_w5000_l500_nf2` (XM3, XM4) | 5.99 x 8.75 | 0 |
| `glayout_nmos_w2500_l1000_nf2` (XM5) | 5.89 x 6.41 | 0 |
| the three side by side (`ota_5t_devices`) | | 0 |

The same cells with `guard_ring`, `dummy`: 0. With `taps=none`: 0.

**Eight devices of both polarities** (`tests/fixtures/glayout/devices_varied.sp`: `w=0.42 nf=1`
minimum width, `w=1`, `w=10 nf=8`, `w=3 l=2 nf=3` NMOS; `w=0.42`, `w=1`, `w=12 nf=6`, `w=4 l=1 nf=2`
PMOS): every cell alone 0, the preview 0, all 64 ordered pairs abutting at their boxes, side by side
and stacked, 0.

**Native place and route, then DRC and strict LVS** (`rows` + `maze`, the default reference
algorithms; the library's `netlist_lvs.sp`, strict LVS, no implicit nets):

| | Wire | Vias | Unrouted | DRC | LVS |
|---|---|---|---|---|---|
| gLayout cells, `sd_layer=met3` (default) | 87.65 um | 29 | 0 | 0 | **match** (5 devices) |
| + `guard_ring` | 103.9 um | 30 | 0 | 0 | **match** |
| + `dummy` | 104.6 um | 27 | 0 | 0 | no match: three tied-off dummy devices extracted |
| `taps=none` | 53.6 um | 15 | 0 | 0 | no match: bulks floating (nothing ties the wells) |
| `sd_layer=met2` | 60.6 um | 20 | 1 (`tail`) | 0 | no match (the open) |

For comparison native's own sky130 devices on the same OTA: 44.0 um, 28 vias (`test_sky130.py`).
gLayout's cells are larger (tie ring, well margins): the OTA bounding box of the default run is
276 um^2 at 74 % utilisation.

**gLayout's cells drawn whole** (`generator.generate`, gLayout defaults of its own signatures except
the sizes noted), DRC: `nmos` (w 1, l 0.15, 2 fingers) 0; `pmos` (w 2, 2 fingers) 0;
`current_mirror` 0; `diff_pair` (w 2, 2 fingers) 0; `flipped_voltage_follower` **4** (`m1.2` 1,
`via.2` 1, `m2.2` 2). `opamp` (defaults, 44 s, 140 x 110 um) **6** (`difftap.1_a` 2, `difftap.3` 4). The
FVF and opamp counts are the same with and without the tap mapping (`options.tap_layer`).

## Issues and limits

Tool-side (reported, not patched; gLayout sources are never edited):

- **Tie rings on diffusion, not on `tap`** (sky130 MappedPDK, see "Tap layer"). Worked around in the
  worker by remapping the generic layer at run time. gLayout's own helpers use Magic and Netgen files
  (`pdk_files`), where this mapping may be enough; the KLayout deck needs the `tap` layer.
- **`pmos(dnwell=True)` raises `KeyError: 'min_enclosure'`** on sky130 (a missing rule in the
  MappedPDK's `dnwell` row). Reported by cell name; `dnwell` on an NMOS works.
- **`flipped_voltage_follower` (4 violations) and `opamp` (6, `difftap.*`) are not DRC clean** with
  the SKY130 deck, with or without the tap mapping.
- **Narrow, adjacent source and drain buses.** With the default gLayout routing the S and D buses of a
  transistor are two 0.29 um tall metal 1 shapes 0.14 um apart (the minimum spacing). The native maze
  router (`router maze`, default options) then reports `unrouted tail: no path from XM1.S to XM2.S`
  on the OTA, for both placers (`rows`, `anneal`; 12 rip-ups): its via pads on the D pins (pad size
  plus spacing, 0.43 um) put halos over the S row. Moving the buses up one metal (`sd_layer=met3`: two
  0.43 um tall shapes, 0.28 um apart on metal 2) routes the OTA with no rip-up. This is a router
  limitation for pins that close, not a gLayout bug; it is the reason for the default.

aicdo-side limits:

- SKY130A only (`pdks = {sky130A}`); gLayout also ships gf180 and ihp130 MappedPDKs, which are not
  wired (no AICDO flow was verified on them).
- Transistors only, one multiplier, `01v8` models only (see above). No resistors, capacitors,
  diodes, HV or low-Vt devices.
- A cell's pin `B` is the tie ring; with `taps=none` the library has no bulk contact at all.
- gLayout's own DRC and LVS (`pdk_files` of the MappedPDK) are not used; aicdo's KLayout deck and
  strict LVS do the checks. The MappedPDK's `pdk_files` are pointed at aicdo's SKY130A install
  (`lvs_setup_tcl_file`, `magic_drc_file`, `pdk_root`) in the worker so that gLayout's helpers find
  it; no PDK is copied or downloaded.
