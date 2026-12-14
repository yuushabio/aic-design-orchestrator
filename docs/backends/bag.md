# BAG backend

Parameterized analog generators through BAG3's `gen_cell.py` (xbase / bag3_digital templates) on
two tech plugins, chosen per call from the design PDK: the sky130 plugin
(google/skywater-pdk-libs-sky130_bag3_pr) for `sky130A` and an IHP SG13G2 plugin written for AICDO
for `ihp-sg13g2` (section "IHP SG13G2" below). Public bluecheetah BAG3 repos, OpenAccess-free,
raw mode only. BAG is template-driven: a generator class plus parameters gives a
schematic netlist and a layout. It does not read an arbitrary netlist.

Install location: `settings.bag_home`, default `~/Workspace/tools/bag` (needs `run_bag.sh`,
`env/bin/python` and `ws/`). Without it the backend probes as unavailable and the integration
tests (`requires_bag`) skip.

Domains: generator. Ops: `generator.generate`, `generator.list_templates`, `netlist.from_template`,
`layout.create_from_netlist`.

## How to use BAG in AICDO

BAG is a template generator: a generator class plus parameters gives a netlist and a layout. It
cannot lay out an arbitrary netlist, and it has no placer or router, so a BAG cell is made in two
matching steps on the stage pages (or with the same two ops from the CLI):

1. **Netlist stage, From template, backend bag.** The backend select marks bag as
   *template-driven* and its help line says how many templates it has for the design's process.
   The template picker lists them (`GET /api/v1/backends/bag/templates?pdk=...`, the
   `generator.list_templates` op without a job), grouped by package, schematic-only ones tagged.
   Pick one, edit its parameters (prefilled from the specs file), run: `netlist.from_template`
   writes the netlist and it becomes the design netlist. The request carries `template` (the spec
   name) and `params`. Templates are found automatically: the picker scans the workspace of the
   process's tech plugin (`<bag_home>/ws` for sky130A, `<bag_home>/ws_ihp` for ihp-sg13g2) for
   `data/**/specs_gen/**/*.yaml`; a specs file dropped there appears on the next visit. Further
   directories are scanned too: aicdo's bundled generators (IHP) and `[backends.bag]
   template_dirs`, see "Own templates and generators".
   **Browse...** picks a specs file anywhere the file browser reaches instead (the installed BAG
   workspaces are among its roots, labelled `BAG ws_ihp (ihp-sg13g2)`; also the project, the design
   and `[files] roots`); the file's absolute path is sent as `template` (a `.yaml` name is a specs
   file, see Ops). A class name typed under Advanced works too. When nothing is listed the picker
   says why in the backend's words (BAG not configured: set `[backends.bag] bag_home` in
   `aicdo.toml`; the workspace is not installed: run `scripts/bag/install_ihp.sh`; no specs under
   `<ws>/data/**/specs_gen/**/*.yaml`; the process is not sky130A or ihp-sg13g2) and keeps Browse
   and Advanced; it never falls back to a bare text field.
2. **Cell creation, backend bag.** Cell creation needs no template pick when the design netlist
   was made by From template: the Netlist stage records the template and parameters of that run
   (`Design.netlist_origin`: template, params, job, a hash of the netlist text), and a cell request
   for a template-driven backend (capability feature `requires_option: template`) with no template
   gets them from it, in the planner (`core.stages.with_netlist_origin`), so the CLI works the same as
   the UI: `aicdo stage run <d> cell -b bag` or `-p 'options={"mode":"rows"}'`. The request then
   carries `options.specs_file`, `options.params` and `options.netlist_origin` (`template`, or
   `template-edited` when the netlist text has changed since the run). The web form shows a read-only
   line ("Template: ota_5t with 1 parameter, from the Netlist stage (job ...)") and a "Use a
   different template..." button that reveals the picker; an explicit template that differs from the
   recorded one is an override and the result warns. When the netlist did not come from a template
   (typed, imported, another source clears the record) the picker shows as before and a run without
   a template is refused with the list of layout templates. *Edited netlist:* template mode draws
   the template, not the edits, and warns (use devices mode for the edited netlist); rows mode takes
   sizes and nets from the current design netlist with the template's row partition, warns, and
   refuses (naming the devices) when a partition device is missing from the netlist or a netlist
   device is in no row. The netlist argument is ignored by BAG in template mode (the result says
   so). With BAG unconfigured the picker shows the same reason instead of the generator list.
   **Default template.** A spec yaml may say `default: true` (`TemplateInfo.default`); the pickers
   offer it first (after the template From template used). `aicdo_bag_analog/inv_analog` is the
   default; bag3_digital's `inv` stays listed with its UNTAPPED warning. A spec may also list
   `aliases:` (former names): a design whose stage params still say `inv_tapped` resolves to
   `inv_analog` with a `warning:` saying it was renamed.
3. **Verification with klayout** (`verify.drc`, `verify.lvs`); see "IHP SG13G2" below for the
   LVS settings. Placing and Routing do not apply to a BAG *template* cell: BAG draws the whole
   cell. To place and route BAG's devices with another backend, use the devices mode (section
   "Device cells for other backends").

The other cell backends (native, ALIGN, MAGICAL, AICL) ignore templates and rebuild the cell from
the netlist, so a BAG netlist can also be laid out by them.

**Template options.** Every option of the bundled (aicdo's own) templates, with defaults, units and
sources, is in [bag-templates.md](bag-templates.md), generated by `scripts/bag/make_template_docs.py`.
The template picker shows the same docs next to the parameters.

## Ops

| Op | gen_cell flags | Result |
|---|---|---|
| `generator.generate` | `-raw -mod` | `gds` and `cdl` artifacts (schematic and layout); schematic-only specs give only `cdl` |
| `netlist.from_template` | `--no-layout -raw` | `cdl` (format `cdl`) or `spice` (format `spice`) artifact |
| `layout.create_from_netlist` | `-raw` | `LayoutRef(kind="gds", path, cell, backend="bag")`; with `options.mode=devices` one run per distinct device and a device library (`LayoutRef.device_lib`); with `options.mode=rows` one run per device row of a template (section "One cell per row") |
| `generator.list_templates` | none | templates; schematic-only ones have `schematic_only=true` |

- **`netlist.from_template`.** `template` is a BAG class (`lay_class`; a path containing `.schematic.` becomes `sch_class`) or a specs file under
  `<bag_home>/ws` (a `.yaml` name); `params` are merged in. BAG writes CDL; `format="spice"` copies
  the same text to `<cell>.sp`. The artifact becomes the design netlist in a flow stage. The
  file is hierarchical: BAG primitive subckts (`nmos4_standard`, `pmos4_standard`, ... mapped to
  s8 model names such as `nshort`/`pshort`), sized wrapper subckts, then the top cell last. Cells
  use BAG primitives, not `sky130_fd_pr__*`; the result carries a note saying so.
- **`layout.create_from_netlist`.** Layout run (`-raw`; BAG also writes the CDL, which is ignored).
  `--no-sch -raw` was tried first and does not work: BAG then calls Cadence `si` to export the
  schematic and exits 1 after writing the GDS. The netlist argument is ignored (a message
  says so). Give `options.template` (a layout class) or `options.specs_file`, and optionally
  `options.params` as a JSON object string (options are scalar-only), `options.impl_lib`. The cell
  name is the request `name`.
- **`generator.list_templates`.** Scans `ws/data/**/specs_gen/**/*.yaml` of the PDK's workspace.
  A specs file with a `sch_class` but no `lay_class` is tagged `[schematic-only]`; it works for
  `netlist.from_template` but not for layout creation. Each template carries its absolute `path`, `source` (`bundled` | `user`) and `readonly`; the result's
  `user_template_dir` is where "Save as copy" writes (see "User templates").
  The result says `template_driven: true` and `template_files: [".yaml", ".yml"]` (a template may
  be given as a specs file path), and with no templates its message says why: `run_bag.sh`
  missing under `bag_home` (not ok; the message names the setting to add), the workspace of the
  PDK not installed (not ok), or no specs under the glob (ok, empty). `Backend.file_roots` adds
  the installed workspaces to the web's file browser.

## Standard SPICE

BAG's CDL uses its own primitives (`nmos4_standard`, ... wrapping `sg13_lv_nmos` with
`w='w*nf' ng=nf`), which only BAG-aware tools read. `netlist.from_template` therefore also writes
**standard SPICE** (request field `standard_spice`, default on; the Netlist stage option): the
generic converter (docs/architecture.md, "Netlist converter") with BAG's dialect
(`backends/bag/dialect.py`: recognises the `[np]mos4_*` primitive subcircuits; on sky130 maps the
s8 models `nshort` / `pshort` to `sky130_fd_pr__nfet_01v8` / `pfet_01v8`, lengths in um) flattens it
to the PDK's devices. The design netlist is `<cell>.sp`, the BAG CDL stays as `<cell>.cdl` (a design
file, an artifact with `metadata.role=original`). `standard_spice=false` gives the old behaviour
(CDL text, `.sp` copy); a failed conversion is an error, not a silent fallback. The Netlist stage
action "Convert to SPICE" (`netlist.to_standard`) does the same to any design netlist.

```
.subckt inverter in out VDD VSS
*.ipin in
*.opin out
*.iopin VDD
*.iopin VSS
XN out in VSS VSS sg13_lv_nmos w=1.2u l=0.13u ng=3 m=1
XP out in VDD VDD sg13_lv_pmos w=1.8u l=0.13u ng=3 m=1
.ends
```

The BAG layout (`layout.create_from_netlist` with bag) is still BAG's own cell. KLayout LVS of it
against the converted netlist matches exactly where it matched the CDL (`ota_5t`, `cs_amp`,
`comp_strongarm`; the untapped bag3_digital `inv` mismatches either way, floating bulks); the
klayout backend writes the X-call devices as `M` cards for the deck (`LVS: n device(s) written as M
cards`). Other backends take the converted netlist as any IHP netlist: native (cell, place, route,
KLayout DRC 0 and LVS match), MAGICAL and ALIGN. ALIGN reads `w` as per finger (see
backends/align.md), so a standard IHP netlist's total `w` is interpreted per finger there: `inv`
and `comp_strongarm` build with "Snap devices to the grid", `ota_5t` and `cs_amp` fail in ALIGN's
width check (pmos `w=2.34u nf=4`).

## Device cells for other backends

BAG can also be used the other way round: instead of its own connected cell it draws only the
**devices** and leaves connecting them to a placer and router of another backend (AICL, native,
MAGICAL). Cell creation with BAG and `options.mode=devices` (the cell generator "Split by Cells", `x-request: {mode: devices}`):

- **No template.** It works for any netlist on IHP SG13G2: BAG CDL or standard SPICE, run through
  the generic converter first (`ir/netlist_convert.py`), so every device is a PDK primitive with
  the total `w` and `ng`. The netlist argument is *used* here (in template mode it is ignored).
- **One cell per distinct device** (`backends/bag/devices.py`): transistors with the same model,
  width per finger, length and fingers are one BAG cell `bag_<nmos|pmos>_w<total nm>_l<nm>_ng<n>`;
  every instance is a device-library instance of it. A cell is one transistor of `seg = ng` fingers
  in one row, drawn by `aicdo_bag_analog.layout.mos_device` (`NMOSDeviceCore` / `PMOSDeviceCore` in
  `MOSDeviceWrapper`, a `TapWrapper`; schematic classes `nmos_device` / `pmos_device`) with
  substrate (NMOS) or N-well (PMOS) taps and the pins `D`, `G` and `S`. Which pins the cell has
  depends on the device's netlist connection (see **Source tied to the bulk**).
- **Source tied to the bulk (S = B).** A device whose source and bulk are on the same net
  (`XN out in VSS VSS nmos`; the tail transistor, the loads, an inverter's devices) is drawn as
  the templates draw a source on the supply: the source is wired to the row's `sup` rail inside
  the cell and the taps are joined to that rail with metal, so source and bulk are one net and
  one pin. **The pin is `S`; there is no `B` pin** (`NMOSDeviceCore(tie_source=True)`,
  wrapper `bulk: S`, `rail_in_core: true`; block name `bag_<nmos|pmos>_w..._l..._ng<n>_sb`). The
  library cell has the pins `D`, `G`, `S`, its instances map `S` to the net, the card in the
  library's one-device subcircuits has its bulk on `S`
  (`LibraryDevice.card_nodes`; AICL's substrate nodes for such an NMOS is `S`), and the placement
  problem has no `B` pin for the router to join. A device with S != B (`diff_pair`'s input pair,
  S = tail, B = VSS) keeps the separate pins `D`, `G`, `S`, `B`, `B` being the tap metal
  (the untied cell, the name without `_sb`): the two kinds are distinct cells even at the same
  size. With `taps=none` there is no tap to tie to: nothing is tied, the cells keep S and B
  as before (`B` unlaid), also when S = B in the netlist. Nothing else is connected: no supply
  rail reaches outside the cell. The consumer connects `D`, `G` and `S` (and `B` of an untied
  cell) to whatever nets the netlist gives.
- **Taps** (`taps=both | one | none`, default `one`). `both` connects two tap columns.
  `one` makes a compact bulk pin at one tap column, on the side `tap_side` names (`left` or
  `right`, default right; the template's `tap_side` parameter in `options.params` is read when
  the option is unset; `tap_side=both` asks for both columns). The rows mode takes the same two
  options. A device wider than the IHP one-tap limit gets both columns with a note, unless a
  `tap_side` of left or right was asked for. `none` leaves the logical bulk terminal in the
  library netlist and marks it unlaid. The design must provide an appropriate substrate
  or well tie. An isolated untapped cell can fail latch-up checks.
- **Pins.** `D`, `G` and `S` expose the Metal2 wires that join the transistor fingers.
  `B` (a cell with S != B) exposes the tap metal; in a tied cell the `S` pin is the rail the
  taps join. The generator only extends short wires to
  meet the IHP minimum Metal2 area. Downstream routing adds the inter-device wiring.
  When direct access is blocked, native maze can land a via inside a compact pin
  that already provides the required enclosure. Native routing sizes its via pads
  to the LEF minimum metal area. The compact IHP 5T OTA routes in both modes with
  zero maximal-deck DRC violations and matching LVS. The earlier handoff measurements
  below used access straps.
- **Sizes to BAG's units** (a unit is 5 nm): `w` total -> per finger `w / ng` -> the row `width`
  in units (the device's own finger width, not a fixed row), `seg` = `ng`, `lch` from `l`. BAG's IHP plugin draws only lch 26 (0.13 um):
  another `l` is an **error naming the device**, unless the option `snap_l` is set, which draws
  0.13 um and writes `warning: <device>: l=... snapped to the drawn 0.13u ...` per device (the LVS
  netlist then carries the drawn `l`). A width that is not on the 5 nm grid is snapped with a
  `warning:` per device and the LVS netlist carries the drawn width. A multiplier `m != 1` is
  refused (use `ng`).
- **Resistors and capacitors** (and HV devices, diodes, sub-circuits that survive the converter)
  cannot be drawn by the IHP plugin (MOS rows only): the run is refused before BAG starts with a
  message naming them (`XR1 (rsil)`, `C1`) and pointing at a backend that draws them (native draws
  `rsil` / `rppd`). There is no silent fallback.
- **The library** is written through `DeviceLibraryBuilder` (docs/architecture.md, "Device
  library"): `devices.gds` (one flat cell per device, the boundary layer added), `devices_pins.gds`
  (a label per pin shape), `problem.json` (abstracts with pins, obstructions and box, instances,
  nets), `netlist_lvs.sp` (the standard IHP form: M cards, total `w`, drawn `l`), `netlist.sp`,
  `device_lib.json` (producer `bag`) and `devices_preview.gds`, the cell `<cell>_devices` with
  every transistor instance side by side (built from `devices_pins.gds`, so the viewer shows the pin
  labels; the per-cell files in `cells/` carry them too, `devices.gds` stays the bare drawing). The `LayoutRef` is `kind=gds` (the preview), `backend=bag`,
  and `device_lib` names `device_lib.json`, so Placing and Routing with AICL, native or MAGICAL
  consume it like the native and ALIGN libraries (BAG itself does not place, so nothing is
  "rebuilt"). A device cell's box is BAG's cell box plus a **margin derived from the
  cell's geometry** (`derive_margins`): for every layer the distance of its shapes to BAG's box is
  read from the GDS, and a cell's margin is the largest `(S - d - d') / 2` over the IHP spacing
  rules `S` (Activ, GatPoly, Cont, Metal1-3, Via1-2, pSD 0.31, NWell 0.62, NWell to Activ 0.31,
  pSD to Activ 0.30) and every cell `d'` of the library, so that any two cells whose boxes touch
  (or are further apart) keep every spacing. A PMOS cell's N-well runs to BAG's box edge, so it
  gets 0.31 um (half the N-well space) on every side; an NMOS cell has nothing near its box edge
  and gets a negative margin (the box is trimmed, never so far that a shape pokes out; x about
  -0.28 um, y about -0.03 um with its Metal3 pin straps near the edge). It is a margin per cell,
  not a per-pair spacing, because the placement problem has one global `spacing` between boxes
  and a margin per block states the same thing exactly (NMOS next to NMOS needs none, PMOS next
  to PMOS 0.62 um). Cells abutting side by side and one above the other are DRC clean
  (`tests/integration/test_bag_devices.py`). BAG's GDS has no boundary shape,
  so `MOSDeviceWrapper` writes the cell's bounding box to a JSON file next to the GDS. BAG's
  hierarchical GDS is flattened by `ir/gdsread.py` (no KLayout needed for the library step),
  because the cells of a device library are flat.
- **Capability features.** `layout.create_from_netlist` declares `produces_device_library:
  {option: mode, value: devices}` and `produces_device_library_pdks: [ihp-sg13g2]` (and keeps
  `requires_option: template` for the template mode, which is unchanged: BAG's own connected
  cell). Placing with AICL / native / MAGICAL is then "places the bag device library ...; the cell
  is not rebuilt" through their existing `consumes_device_library`.

```
aicdo stage run inv netlist -a from_template -b bag -p template=inv_analog
aicdo stage run inv cell -b bag -p options.mode=devices          # -p options.snap_l=true
aicdo stage run inv placing -b aicl
aicdo stage run inv routing -b aicl
aicdo stage run inv verification -a lvs -b klayout
```

**Measured** (IHP SG13G2; BAG's `inv_analog` and `ota_5t` netlists from `netlist.from_template`,
converted; KLayout deck `ihp-sg13g2.drc` default, **strict** LVS, no `implicit_nets`; AICL editor on
8799). Each device cell alone and the preview of the cells side by side: DRC 0 in the default and
the maximal deck (cell sizes in the table below). Generation takes about 2 s per distinct cell.

| Library placed and routed by | Result |
|---|---|
| AICL placing + AICL routing, `inv_analog` | XN at (0, 0), XP at (0, 3.56 um); AICL "routed 4 terminal(s)"; DRC 0; LVS match |
| AICL placing + AICL routing, `ota_5t` | XLD (0, 0), XINP (0, 3.14), XLO (0, 6.70), XINN (0, 9.84), XT (0, 13.40) um; "routed 8 terminal(s)"; DRC 0; LVS match |
| native `rows` + native `maze`, `inv_analog` | XN (0, 0), XP (0, 3.56) um; all 4 nets routed (14 wires, 10 vias); DRC 0 (default and maximal deck); LVS match. Before the maze fix: 10 wires, 6 vias, DRC 3 (`M2.b`), LVS mismatch |
| native `rows` + native `maze`, `ota_5t` | XINN (0, 0), XINP (0, 3.56), XLO (0, 7.12), XT (0, 10.26), XLD (0, 13.82) um; all nets routed (33 wires, 28 vias); DRC 0 (default and maximal deck); LVS match (`anneal`: 23 vias, also 0 / match). Before the maze fix: 21 wires, 16 vias, DRC 10 (`M2.b` 1, `M3.b` 9), LVS mismatch |
| MAGICAL `ideaplace` + `anaroute`, `ota_5t` | XINP (0, 0), XINN (0, 4.00), XT (0, 8.00), XLD (0, 12.01), XLO (0, 15.61) um; 0 unrouted nets, 34 wires, 9 vias; DRC 16 (`M3.a` 6, `M3.b` 1, `V2.a` 2, `V2.b` 1, `V3.a` 4, `V3.b` 2); LVS match |

**Cell sizes and routed area** (um; `inv_analog`: NMOS w=0.8 um ng=2, PMOS w=1.2 um ng=2;
`ota_5t`: NMOS w=1.6 um ng=4, PMOS w=2.4 um ng=4). The first column is the first version (taps on
both sides, 0.31 um margin everywhere, a Metal2 `sup` track per row); the rest are the margins
derived from the geometry and the `taps` modes. The positions in the rows above are from the first
version.

| Cell | first version | `taps=both` | `taps=one` (default) | `taps=none` |
|---|---|---|---|---|
| inverter NMOS | 6.74 x 3.56 = 24.0 | 5.56 x 2.88 = 16.0 | 4.15 x 2.88 = 12.0 | 4.15 x 2.68 = 11.1 |
| inverter PMOS | 6.74 x 3.14 = 21.2 | 6.74 x 3.14 = 21.2 | 5.21 x 3.14 = 16.4 | 5.21 x 3.14 = 16.4 |
| `ota_5t` NMOS | 7.76 x 3.56 = 27.6 | 6.58 x 2.88 = 18.9 | 5.17 x 2.88 = 14.9 | 5.17 x 2.68 = 13.9 |
| `ota_5t` PMOS | 7.76 x 3.14 = 24.4 | 7.76 x 3.14 = 24.4 | 6.23 x 3.14 = 19.6 | 6.23 x 3.14 = 19.6 |

| Routed (DRC default / maximal, strict LVS) | first version | `taps=one` | native's own devices |
|---|---|---|---|
| native `rows` + `maze`, `inv_analog` | 6.74 x 6.70 = 45.2 um2; 0 / 0, match | 5.21 x 6.02 = 31.4 um2; 0 / 0, match | 2.93 x 3.75 = 11.0 um2 (0 / 3: native's own cells break `M1.d`, `M2.d` in the maximal deck) |
| native `rows` + `maze`, `ota_5t` | 7.76 x 16.96 = 131.6 um2; 0 / 0, match | 10.34 x 12.04 = 124.5 um2 (the default `rows` packs two NMOS per row); with `row_width_um=6.3` 6.23 x 14.92 = 93.0 um2; 0 / 0, match | 7.51 x 8.18 = 61.5 um2 (0 / 2, `M2.d`) |
| AICL place + route, `inv_analog` | 6.74 x 6.70 = 45.2 um2; 0 / 0, match | 5.21 x 6.02 = 31.4 um2; 0 / 0, match | |
| AICL place + route, `ota_5t` | 7.76 x 16.96 = 131.6 um2; 0 / 0, match | 11.40 x 8.64 = 98.5 um2; 0 / 0, match | |

**Where the dead space is** (first version, NMOS of the inverter, 6.74 x 3.56 um = 24.0 um2): the
transistor is 2 fingers, Activ 1.53 x 0.40 um (0.61 um2; with the gate poly end caps 1.53 x 1.09 um
= 1.7 um2), 2.5 % of the cell (PMOS: Activ 1.53 x 0.60, 4.3 %). Around it: BAG's edge cells
(`MOSEdge`, 1.02 um on each side, which xbase sets from the tech and cannot be changed from
outside; the layout starts 0.51 um inside it) and two tap columns with their gaps (Activ 0.81 x
0.40 um, 0.6 um from the device, each with its pSD or N-well): 4.6 um of the 6.12 um BAG width are
not the device, 2.04 of them edge cells. In height the row has four Metal2 tracks (`sup`, gate,
drain, source: 4 x 0.42 um) plus the row's own 0.6 um and the end rows: 2.94 um for a 0.4 um wide
device (the row `width` is already the device's finger width, so it is not oversized). Then
aicdo's 0.31 um on every side (0.62 um per dimension, 20 % of the cell). A PMOS cell's N-well
fills BAG's whole box (15.4 um2 for 0.92 um2 of Activ). The Metal3 pin straps (0.2 x 1.2 um) sit inside the box but reach to 0.03 um of its top and
bottom edge. The `ota_5t` cells are the same with 4 fingers.

What was trimmed: the margin of an NMOS cell (derived, negative) and one of the two tap columns
(`one`). What stays xbase's: the edge cells (a third of the width) and the Metal2 track height of
a row. The `sup` track (0.2 um of an NMOS cell's height, it carries the bulk rail) is kept in
`one` on purpose: with the bulk pin only a short strap at the tap, AICL's router could not
reach it from the other pins (`not routed: VSS`, LVS mismatch) and `maze` left a Metal3 via pad
below the min-area rule (`M3.d`, maximal deck); `none` has no rail and is that much lower.

AICL and native are both working paths now: the BAG cells place and route, DRC clean (default and
maximal deck) and strict-LVS clean. The first native runs (rows + `maze`) finished every net but had
DRC violations and an LVS mismatch, which were the reference router's limits with pins on upper
layers, fixed in `maze` itself (generic, nothing BAG-specific; docs/backends/native.md, "Pins and
obstacles in `maze`"):

- the pin metal of *other* nets on Metal2 / Metal3 was not an obstacle, so wires passed within the
  spacing of the straps (`M3.b` edge pairs 0.02 um apart) or touched them (the LVS mismatch). Every
  pin shape and obstruction on a routing layer now blocks the other nets, with the layer's spacing
  from the tech (a via pad is longer than the wire along the track and counts: a Via2 pad on the
  Metal2 bulk rail used to poke 45 nm toward the finger joins, `M2.b`);
- the access check for a pin was a Metal1 via-pad check applied to every layer (`layer == 0` is
  both Metal1 and, in the grid, the first routing layer), so D / G / S on Metal2 had no access
  point. A pin is now reached on its own layer: directly on a routing layer, by Via1 on Metal1, by
  the tech's via from the top routed layer for the layer above;
- the grid added a track through the middle of every pin under 0.6 um and dropped the lattice
  lines near it, which left pins without access (`in:XN.G` with the first 0.72 um straps). A track
  is added only where no lattice line reaches the pin, or the pin has no access otherwise.

MAGICAL's `anaroute` routes and matches LVS but its vias and Metal3 wires break the IHP via /
Metal3 size rules (`V2.a`, `V3.a`, `M3.a`). Before the 0.31 um box margin the MAGICAL run also
reported 6 `NW.b` (well spacing between neighbouring PMOS cells).

**Not done / limits.** Transistors only (lv MOS, lch 26); no resistors, capacitors, HV devices;
IHP only (the sky130 plugin is not used for this mode); `m` must be 1. The web Cell creation page
lists the "devices" generator through the generic cell-generator picker, but its BAG template
picker has no widget for it yet (use `options.mode=devices`, the CLI or the API).

## Tap placement in the bundled IHP templates

In **Template parameters**, set the top-level `"tap_side"` key to `"left"` or `"right"` to
draw a single column of supply-connected taps. The default, `"both"`, retains two columns.
The wrapper keeps the IHP plugin's active-area and implant spacing. Check DRC and LVS for
your chosen dimensions, especially on wider templates where a single tap can exceed the
latch-up distance.

For a template with an NMOS and a PMOS row, the NMOS and PMOS taps share one column per side by
default (`"same_col_taps": true`, which sets xbase's `same_col_sub` tile option for the core).
Without it xbase staggers them (NMOS tap on the outer column, PMOS on the inner), each column
`2 * seg + sub_sep_col` wide, and the cell, wells and supply rails grow: `inv_analog` is 9.18 um
wide staggered and 6.12 um shared (4.59 um with a single tap side). An explicit `same_col_sub` in
the core's `pinfo.options` is kept; a `pinfo` that is not a `row_specs` mapping is left alone. Set
`"same_col_taps": false` for the old staggered layout. With a shared column and a p-well row
under the PMOS row, the wrapper also draws the p implant between the tap column's implant and the
PMOS implant (a corner gap that would fail the maximal deck's `pSD.b`); the strips stay below the
PMOS implant's lower edge in the tap column, clear of the N-well tap's active.

## One cell per row

The devices mode draws single transistors. The **rows mode** (`options.mode=rows`, the cell generator
"Split by Device Rows", `x-request: {mode: rows}`, `x-needs-template: true`) draws what BAG
is good at, a **device row** with its wiring, as a cell of its own, and leaves the connections *between*
rows to another backend (AICL, native, MAGICAL). A BAG template (xbase) arranges its transistors in
rows (`pinfo.row_specs`); for every row of the template the mode draws

- the row's devices as the template places them: the same segments (`ng`), the same order, the same
  width per finger (`min_sep_col` apart, no centring in a wider cell);
- the row's substrate / N-well taps (`taps`: `both` | `one` | `none`, as in the devices mode) and its
  supply rail: the sources on the row's bulk net are joined to the `sup` rail, which the taps are joined
  to with metal (strict LVS matches). This is the devices mode's "source tied to the bulk", per
  device of the row: a row may mix tied devices (S net = the row's bulk net, e.g. the tail
  transistor) and untied ones (the input pair, S = tail); the bulk net is the one rail pin (named
  after the net, never a separate `B`), and the untied devices' sources stay on their own wires;
- the wiring of the nets that **stay inside the row** (the tail node of a differential pair, the
  shared gates of a mirror, the gate-drain join of a diode): one Metal2 wire per net on its own
  track, with a Metal3 strap where a net has a gate wire and a drain / source wire.

A net that connects outside the row (a port of the design, or a terminal of a device in another
row) is a **pin** of the row cell. The pin is on the existing in-row wire or the
strap that joins the net's in-row terminals. The bulk pin is on the supply rail.
Rows are exported as separate cells. The result is a device library (`ir/devicelib_builder.py`): one entry per row cell
with `members` (the row's devices in netlist form, the in-row nets inside), pins = the row's external
nets, **one instance per row** (named after the row, each pin on the net of the same name), and
`netlist_lvs.sp` = **the template's standard netlist**. AICL, native or MAGICAL place the rows and route
the pins against that netlist: the Netlist stage is *From template* (standard SPICE), the Cell stage this
mode, then Placing, Routing and Verification as for any device library.

```
aicdo stage run ota netlist -a from_template -b bag -p template=ota_5t
aicdo stage run ota cell -b bag -p options.mode=rows -p options.specs_file=ota_5t   # -p options.taps=both
aicdo stage run ota placing -b aicl                  # or: -b native -p placer=rows
aicdo stage run ota routing -b aicl                  # or: -b native -p router=maze
aicdo stage run ota verification -a lvs -b klayout
```

In the web UI the Cell creation Mode select lists "Default template" (the template as one connected cell), "Split by Cells" and "Split by Device Rows"; the template
picker stays next to it (it is the `x-needs-template` flag of the algorithm, generic: any mode that
draws the rows of a template keeps the picker) and the mode's options (`taps`) show below. The
template comes from the Netlist stage's record (see "Cell creation, backend bag"), so the rows follow the
parameters the netlist was made with; the sizes and nets come from the design netlist.

*An explicit override with parameters.* (Parameters are merged into the spec's `params` mapping, so a
layout parameter such as `seg_in` is `{"params": {"seg_in": 6}}`.) When the request names a template itself and gives
`options.params`, the sizes cannot come from the design netlist, which was made with other values:
rows mode runs BAG's netlist generation with the spec plus those parameters (the `netlist.from_template`
path through the converter to standard SPICE) and takes the devices, sizes and nets of the row cells
from it. Every device that differs from the design netlist (missing, other model, size, connection)
gets a `warning:` ("the design netlist has XT w=1.6u, the template with these parameters gives
w=2.4u"), the first six one by one, then a count. The library's LVS netlist (`netlist_lvs.sp`) is the
regenerated one, and the result says so. Rationale: the row cells are drawn from the regenerated
netlist, so a layout compared with the design netlist would mismatch by construction wherever they
differ; using the regenerated netlist keeps the layout and its LVS reference consistent, and the
warnings make a design netlist that is out of step with the parameters visible instead of hiding it.
Without parameters the LVS netlist is the design netlist.

**Where the rows come from: data.** The row partition is the `rows` section of the template's specs
file, one entry per `pinfo.row_specs` row in order, with the devices of the row left to right, named
as in the template's netlist:

```yaml
rows:
  - {name: nrow, devices: [XT, XINP, XINN]}   # tail, input pair
  - {name: prow, devices: [XLD, XLO]}         # mirror diode, mirror output
```

BAG ignores the section (AICDO strips it before the BAG run). `rows.load_partition` /
`check_partition` / `check_template_rows` (`backends/bag/rows.py`) refuse, naming what is wrong: a
template with **no `rows`** ("has no `rows` section ... Add it to the template's specs file, or use
another template or the devices mode"), a malformed section, a device the netlist does not have, a
device in two rows (or twice in one), a device of the netlist in no row, a partition with another
row count than the layout's `row_specs`, a row whose devices are the other polarity than its
`mos_type`. **Decision on templates without a partition** (bag3_digital's `inv`, workspace specs,
user templates): they are *refused*, not guessed. Deriving one row per MOS type is not safe: it
ignores how the template arranges its rows (several NMOS rows in `sa_double_tail`, the order inside a
row) and the partition is what makes the row cells look like the template's rows. Adding the section
to a template is one line per row. The bundled `aicdo_bag_analog` templates have it, checked
against the layout class and the schematic instances (`tests/unit/test_bag_rows.py`):

| Template | Rows (devices left to right, as the layout class places them) |
|---|---|
| `ota_5t` | `nrow` XT, XINP, XINN; `prow` XLD, XLO |
| `diff_pair` | `nrow` XT, XINP, XINN |
| `cs_amp`, `cs_amp_diode` | `nrow` XN; `prow` XP |
| `nmos_mirror` | `nrow` XR, XO |
| `inv_analog` | `nrow` XN; `prow` XP |
| `comp_strongarm` | `nrow` XLN1, XINP, XT, XINN, XLN2; `prow` XRO1, XLP1, XRD1, XRD2, XLP2, XRO2 |
| `sa_double_tail` | `n1row` XINP, XT1, XINN; `n2row` XRS1, XMP, XLN1, XLN2, XMN, XRS2; `prow` XRP1, XLP1, XT2, XLP2, XRP2 |

**How a row is drawn: one generic class.** `aicdo_bag_analog.layout.row_cell.RowCore` is driven by a
row description (`devices`: name, `seg`, `w`, the `d` / `g` / `s` nets; `rail`: the bulk net; `pins`: the
external nets) and works for every template. `MOSDeviceWrapper` (the devices mode's wrapper, with the
new `rail_in_core` parameter) adds the taps. AICDO builds the description from the netlist:

- the netlist is converted to standard SPICE and every transistor to BAG's units like in the devices mode
  (`devices.draw_mos`: width per finger on the 5 nm grid, `l` the one drawn gate length unless `snap_l`,
  with `warning:` per snapped device); resistors, capacitors and the like are refused;
- **net classification** (`rows.classify_nets`): a net is a *pin* when it is a port of the circuit or
  touches a device (any terminal, the bulk too) of another row; the others are wired inside. The bulk
  net is always a pin (the tap rail). A row is one polarity and has one bulk net;
- one `sig` wire per net with a gate in the row (below the devices), one per net on a drain or source
  (above them, the sources on the bulk net go to the `sup` rail); the row spec in the BAG run is sized
  from that count (`sig<0:n-1>`). A gate or drain on the bulk net is refused (the rail takes
  sources; swap drain and source in the netlist if it is the drain);
- the pins are listed in the circuit's port order first, then the other external nets, the bulk net last.

*Taps and size.* `taps=one` (the default) becomes `both` for a row wider than 5 fingers (the far device would be
out of reach of one tap column, 3 um as in the devices mode) with a `note:` per row; `none` draws no tap
(`warning: taps=none ...`, the cell alone then breaks the latch-up rules and its bulk floats in LVS).
The box is BAG's plus the margins derived from the geometry of *all* the row cells
(`devices.derive_margins`), so row cells abut without a spacing violation.

*What of the template's arrangement is kept.* The device order and the segment counts of every row, and
so the mirror symmetry the templates use (`comp_strongarm`'s `outn` side left and `outp` side right;
`sa_double_tail`'s second stage mirrored around the centre; the diode device of a mirror before the
output device). None of the bundled layout classes interdigitates a pair (a differential pair is
`XINP | XINN` side by side, not `ABAB`), so there is no interdigitation to lose. Not kept: the
template's centring of a shorter row in the cell's width (rows start at column 0, the cell is as
wide as its row) and the vertical straps that join one net across rows (that is what the next
backend routes).

**Measured** (IHP SG13G2; BAG's netlists from `netlist.from_template`, standard SPICE; default `taps`;
KLayout `ihp-sg13g2.drc` default and maximal deck, **strict** LVS (no `implicit_nets`); AICL editor on
8799). Row cells, um (box with the margins), each alone: **DRC 0 in both decks and LVS match against its
row subcircuit** (the cell's layout against the row's devices with the in-row nets inside), for all 8
bundled templates (17 row cells):

| Template | Row cell (devices) | Box (um) | Pins | Wired inside |
|---|---|---|---|---|
| `ota_5t` | `nrow` (XT, XINP, XINN; 12 fingers, taps both) | 12.70 x 4.36 | inn, inp, vb, out, d1, VSS | tail |
| | `prow` (XLD, XLO; 8 fingers, both) | 10.82 x 3.14 | out, d1, VDD | |
| `diff_pair` | `nrow` (XT, XINP, XINN; 12 fingers, both) | 12.56 x 4.36 | inn, inp, vb, outn, outp, VSS | tail |
| `comp_strongarm` | `nrow` (XLN1, XINP, XT, XINN, XLN2; 16 fingers, both) | 16.78 x 5.40 | clk, inn, inp, outn, outp, dip, din, VSS | tail |
| | `prow` (6 devices; 12 fingers, both) | 16.94 x 4.82 | clk, outn, outp, dip, din, VDD | |
| `sa_double_tail` | `n1row` (3 devices; 12 fingers) | 12.70 x 4.36 | clk, inn, inp, dip, din, VSS | tail1 |
| | `n2row` (6 devices; 12 fingers) | 15.76 x 4.56 | clkb, outn, outp, dip, din, VSS | |
| | `prow` (5 devices; 12 fingers) | 15.92 x 5.66 | clk, clkb, outn, outp, dip, din, VDD | tail2 |
| `nmos_mirror` | `nrow` (XR, XO; 6 fingers, both) | 8.48 x 2.68 | iin, iout, VSS | |
| `cs_amp` | `nrow` (XN; 4 fingers, one) / `prow` (XP) | 5.17 x 2.68 / 6.23 x 3.14 | in, out, VSS / vb, out, VDD | |
| `cs_amp_diode` | `nrow` / `prow` (XP 2 fingers) | 5.17 x 2.26 / 5.21 x 3.14 | in, out, VSS / out, VDD | |
| `inv_analog` | `nrow` / `prow` (2 fingers, one) | 4.15 x 2.68 / 5.21 x 3.14 | in, out, VSS / in, out, VDD | |

`taps=none`: DRC only `LU.a` / `LU.b` (the latch-up rules, as in the devices mode) and LVS "does not
match" (the bulk floats), as documented. Placed and routed by another backend against the template's
standard netlist (`netlist_lvs.sp`), DRC (default / maximal) and strict LVS:

| Placing + routing | `ota_5t` | `diff_pair` | `comp_strongarm` |
|---|---|---|---|
| AICL placing + AICL routing | 12.70 x 7.50 = 95.3 um2; Xnrow (0, 0), Xprow (1.88, 4.36); ATLAS "routed 7 terminal(s)"; DRC 0 / 0; LVS match | 12.56 x 4.36 = 54.8 um2; "routed 6 terminal(s)"; 0 / 0; match | 16.94 x 10.22 = 173.1 um2; Xnrow (0, 0), Xprow (0, 5.40); "routed 9 terminal(s)"; 0 / 0; match |
| native `rows` + `maze` | 95.3 um2, 6 wires, 4 vias, wirelength 8.9 um, 0 unrouted; 0 / 0; match | 54.8 um2, nothing to route (one row cell: every net is a pin of it); 0 / 0; match | 173.1 um2, 21 wires, 16 vias, 39.0 um, 0 unrouted; 0 / 0; match |
| native `anneal` + `maze` | 95.3 um2, 6 wires, 4 vias, 5.4 um; 0 / 0; match | | 173.1 um2, 21 wires, 16 vias, 39.0 um; 0 / 0; match |

Neither AICL's router nor `maze` had a problem reaching the pins (Metal3 straps and the Metal2
rail) of the row cells; no router or BAG bug was found. The row cell of a one-row template has no net to
route: the placed cell is the row cell itself and the full-netlist LVS is the cell's own.

**Limits.** IHP only, transistors only (as the devices mode); a template needs its `rows` section; a
net that is a port and an in-row net at once is a pin (the design's ports are always reachable); a gate or
drain on the bulk net is refused; `m` must be 1. The sizes of a row cell come from the netlist, not from
the template's parameters. Tests: `tests/unit/test_bag_rows.py` (partition loading and validation,
net classification, the specs, the library with members from real BAG GDS fixtures in
`tests/fixtures/bag/rows`, the op with the BAG run replaced, the catalogue entry) and
`tests/integration/test_bag_rows.py` (real BAG and KLayout: every row cell alone is DRC clean in both decks
and matches its row subcircuit, `ota_5t`, `diff_pair`, `comp_strongarm`).

## Not supported, and why

- `sim.run`: BAG has no simulator of its own and Spectre is not installed.
- DRC/LVS through BAG's own checker: Calibre is not installed. Use the klayout backend
  (`verify.drc` / `verify.lvs`); IHP results are in the IHP SG13G2 section.
- `layout.place` / `layout.route`: BAG draws layouts from parameterized templates; it has no
  netlist-driven placer or router. Its cells can be placed and routed by other backends: devices
  mode, "Device cells for other backends".
- LEF output: needs Cadence abstract.
- The sky130 layermap was hand-written from public layer numbers; GDS layers are approximate
  (the IHP one uses the numbers of the IHP DRC deck).

These notes are in the capability info (`generator.generate` features `unsupported`).

## Tests

`tests/unit/test_bag.py` mocks `run_tool` and uses `tests/fixtures/bag/` (an inverter specs file,
a schematic-only specs file, and a CDL file that is a real BAG output). `tests/integration/test_bag.py`
runs real BAG (`-m requires_bag`): probe, template listing, `generator.generate`, a netlist from a
layout template, one from a schematic-only template, and a cell from a template, then the same
for IHP SG13G2 plus KLayout DRC and LVS of the generated inverters (`requires_klayout`; the DRC
count must stay at or below the achieved number, 0 with taps). The PDK-based plugin selection is
unit tested (`select_tech`, `--tech` in the launcher call, the `bag_tech` override).
`tests/unit/test_bag_templates.py` covers `template_dirs`, labels, file roots and the run
environment; `tests/unit/test_bag_devices.py` and `tests/unit/test_gdsread.py` the devices mode
(grouping, units, refusals, the library from real BAG GDS fixtures in `tests/fixtures/bag/devices`,
the whole op with BAG replaced by those fixtures, the option schema) and the GDS reader;
`tests/integration/test_bag_devices.py` (real BAG, KLayout) checks every device cell alone and the
side-by-side preview for DRC 0 (default and maximal deck); `tests/integration/test_bag_analog.py` generates the netlist and GDS of every
AICDO template with real BAG and checks DRC (default and maximal deck) and LVS with KLayout.

## Own templates and generators

**aicdo's generator package.** BAG ships generators only for logic (bag3_digital); the analog
ones live in this repo as `src/aicdo/backends/bag/generators/aicdo_bag_analog/` (Apache-2.0
header, marked as aicdo's code): layout classes on xbase `MOSBase` in bag3_digital's style
(`layout/`), their schematic classes with the YAML netlist info BAG3 needs (`schematic/`,
`schematic/netlist_info/*.yaml`, written by `scripts/bag/make_netlist_info.py` since there is no
Virtuoso to export them) and the bundled specs (`specs_gen/<name>/gen.yaml`). The schematics are
built from xbase's `nmos4_stack` / `pmos4_stack` (stack 1), as bag3_digital's inverter is, so the
netlist comes out in the usual BAG form (`nmos4_standard` wrappers on the IHP primitives).

**How BAG finds it.** BAG resolves `lay_class` / `sch_class` / `cls_name` with `importlib`, so the
package only has to be importable. `bag_libs.def` is read by BAG's database object and feeds only
the OpenAccess/Skill schematic export, which raw mode never calls; a library missing from it
works (verified: schematic, netlist and layout). AICDO therefore edits nothing in the install or
the workspaces: every `gen_cell.py` run gets `PYTHONPATH` extended with the generators directory
(`runenv.run_env`; `run_bag.sh` keeps the inherited `PYTHONPATH` after its own entries, so BAG,
xbase and the tech plugin cannot be shadowed).

**Settings** (`[backends.bag]` in `aicdo.toml`):

| Setting | Meaning |
|---|---|
| `template_dirs` | list of directories scanned for specs files (`**/*.yaml` holding a `lay_class` or `sch_class`); relative entries are taken from the project directory, `~` is expanded. Added to the workspace and bundled templates, for every PDK |
| `python_path` | list of directories added to BAG's `PYTHONPATH`: the generator packages of your own specs |
| `user_template_dir` | the directory saved user templates go to (default `<project>/.aicdo/templates/bag/`; `[templates] dir` sets the root for every backend). See "User templates" |
| `bundled_templates` | `false` hides aicdo's bundled specs (default `true`) |

Templates from `template_dirs` are listed in the picker (Netlist "From template", Cell creation
with bag) under the directory's name (`mytemplates/amps/diff`; a directory called `specs_gen` is
named after its parent), are named by their absolute path, and the directories are roots of the
file browser (`BAG templates (<dir>)`; the bundled ones `BAG templates bundled with aicdo`).
`template` / `options.specs_file` also accept a picker label (`ota_5t`, `aicdo_bag_analog/ota_5t`)
when it is unique. The bundled templates are listed for IHP SG13G2 only (they need the IHP
plugin: lch 26, MOS rows only).

## User templates

The bundled templates (aicdo's `aicdo_bag_analog`, the BAG workspaces' specs) are read-only. The
template picker (Netlist "From template", Cell creation) badges each template `bundled
(read-only)` or `user` and offers, with a template picked:

- **Copy template**: an unchanged copy under a new name (asks the name);
- **Save as copy**: the parameters currently in the picker become the defaults of a new template
  (asks the name; the original is untouched);
- **Save** (user templates only): overwrites the picked user template with the parameters above;
- **Delete** (user templates only, asks to confirm).

The stage keeps using the id of the template the action leaves picked, so after "Save as copy" the
run uses the new template. The same operations are the API (`POST` / `PUT` / `DELETE
/api/v1/backends/bag/templates`, see docs/architecture.md); names are checked server-side: a letter,
then letters, digits, `_` or `-` (at most 64; no dots, no slashes, so no path traversal), and a name
already used by any template (bundled, workspace, alias or user) is refused with 409, never
shadowed. Writing is only ever done inside the user templates directory; a template whose file
resolves outside the user directories (a symlink) is treated as read-only. There are no CLI
commands for generator templates (`aicdo templates` is the netlist-template catalogue), so
nothing to mirror there.

**Where they live.** One directory per backend, outside the package: by default
`<project>/.aicdo/templates/bag/` (project-local, beside the machine-local config; remove it to
reset). `[templates] dir = "<path>"` moves the root of all backends' directories (`<dir>/bag/`;
relative to the project, `~` expanded), `[backends.bag] user_template_dir = "<path>"` sets bag's
directory exactly. A copy is `<dir>/<name>/gen.yaml`: the whole directory of the source is copied
when the source is a `<dir>/gen.yaml` (sibling files come along), the spec keeps its `lay_class` /
`sch_class` (the generator package stays where it is, on `PYTHONPATH`), drops `default` and
`aliases`, records `copied_from` and `aicdo_tech` (the tech plugin it was saved for; it is not
listed for the other one) and has the edited parameters merged into its `params` (JSON string
keys merge into YAML integer keys as in a run). YAML comments of the original are not kept. The
directories in `template_dirs` are the user's too (listed `user`, saved over and deleted), but new
copies always go to the user templates directory.

**Listing and names.** User templates are listed under the package `user` (a `template_dirs` entry
under its directory name) after the bundled ones, named by their absolute path like any
`template_dirs` template, and resolve by `user/<name>` or by the bare label. A file dropped into
the directory by hand that clashes with another label is listed too (distinct ids) and the list
message warns about the clash; a bare label that matches two templates is an "ambiguous" error
naming both, so use `<package>/<name>` or the path. The option reference
(`docs/backends/bag-templates.md`, `scripts/bag/make_template_docs.py`) documents the bundled
templates only; user templates never enter it.

**Adding a template.** Copy a bundled `gen.yaml`, change the sizes and drop it in a directory
listed in `template_dirs`. For a new topology write the layout and schematic classes (copy
`layout/ota_5t.py`, `schematic/ota_5t.py`, add the cell to `scripts/bag/make_netlist_info.py`),
put their package's parent directory in `python_path`, and reference the classes in the specs.
Notes learned writing the bundled ones:

- Several wires of one name in a row's `bot_wires` / `top_wires` must be written as a bus,
  `"sig<0:2>"` (three `sig` tracks, listed from the bottom up); a repeated plain `sig` is one
  wire and xbase reports "dependency loop detected".
- In an unflipped row the gate tracks are the bottom group and the drain/source tracks the top
  group; the PMOS row sits above the NMOS row; Metal3 verticals (`hm_vm_join`) join the NMOS and
  PMOS drain wires. No diffusion abutment in the IHP plugin: devices in a row are `min_sep_col`
  apart.
- Wrap the core in aicdo's `aicdo_bag_analog.layout.tapped.TapWrapper` (`draw_taps: true`) as
  the bundled specs do, not in bag3_digital's `STDCellWrapper`: without taps the IHP deck reports
  latch-up (`LU.b`) and LVS sees floating bulks, and `STDCellWrapper`'s taps are only labelled
  (see "How the taps are connected").

**Bundled templates** (IHP SG13G2, lch 26, `top_layer: 3`, NMOS 0.40 um and PMOS 0.60 um per
finger, `seg` fingers per device, taps on both sides):

| Template | Circuit | Pins | Default sizes |
|---|---|---|---|
| `inv_analog` | inverter (bag3_digital's `InvCore`) with taps tied to VDD / VSS; use this instead of bag3_digital's untapped `inv` | in, out, VDD, VSS | seg 2 |
| `cs_amp` | NMOS common source, PMOS current-source load | in, vb, out, VDD, VSS | seg_n 4, seg_p 4 |
| `cs_amp_diode` | same with a diode-connected PMOS load (`diode_load: true`) | in, out, VDD, VSS | seg_n 4, seg_p 2 |
| `ota_5t` | NMOS pair, PMOS mirror load, NMOS tail | inp, inn, vb, out, VDD, VSS | seg_in 4, seg_tail 4, seg_load 4 |
| `nmos_mirror` | NMOS current mirror, ratio seg_out / seg_ref | iin, iout, VSS | seg_ref 2, seg_out 4 |
| `diff_pair` | NMOS pair with tail, open drains | inp, inn, vb, outp, outn, VSS | seg_in 4, seg_tail 4 |
| `sa_double_tail` | double-tail latched sense amplifier (Schinkel et al., ISSCC 2007): NMOS pair on a clk tail with PMOS precharge of dip / din, then a cross-coupled latch with PMOS tail (clkb), NMOS intermediate devices (gates dip / din) and NMOS reset (clkb); 14 devices, 3 rows (NMOS, NMOS, PMOS); inp > inn gives outp high | inp, inn, outp, outn, clk, clkb, VDD, VSS | seg_in 4, seg_t1 4, seg_pre 2, seg_mid 2, seg_ln 2, seg_lp 2, seg_rs 2, seg_t2 4 |
| `comp_strongarm` | StrongARM latch comparator: NMOS clk tail and pair, cross-coupled NMOS latch stacked on dip / din, cross-coupled PMOS latch, PMOS resets (clk) on dip, din, outp, outn; 11 devices, 2 rows; inp > inn gives outp high | inp, inn, outp, outn, clk, VDD, VSS | seg_in 4, seg_tail 4, seg_ln 2, seg_lp 2, seg_rst 2 |

Parameters are the nested `params.params` of the specs (the wrapper's `params`); the picker
shows them as JSON. The OTA's `w_in` / `w_tail` / `w_load` (and `w_n`, `w_p`, `w` of the others)
are optional narrower widths than the row's.

**How the taps are connected.** bag3_digital's `STDCellWrapper` draws the substrate / N-well taps
beside the core but only labels them (`add_pin(..., connect=True)` does not draw metal), and the
core's `VDD` / `VSS` rails span the core only, so the tap Metal1 never touches them: the bulks
float. With KLayout's `implicit_nets=VDD,VSS` the same-named labels are joined and the problem
is invisible; a strict LVS (no `implicit_nets`) shows `VDD`, `VDD$1`, `VSS`, `VSS$1` (and a third
`VSS$2` for `sa_double_tail`'s second NMOS row). `TapWrapper` / `TapCell`
(`layout/tapped.py`) do what xbase's `add_supply_column` does: `add_tap` puts a p+ substrate tap
in every NMOS row and an N-well tap in every PMOS row on both sides, then each tap's Metal1 is
joined (`connect_to_tracks`, Via1) to a Metal2 rail on the core's own `sup` track of that row,
drawn over the whole cell width so it overlaps the core's rail. Rails of the same net in several
rows (`sa_double_tail`, two NMOS rows) are joined by a Metal3 strap in the left tap area. So NMOS
bulk reaches VSS through the substrate taps and PMOS bulk reaches VDD through the N-well taps,
all by metal. The specs use `lay_class: aicdo_bag_analog.layout.tapped.TapWrapper`; the core
needs a `sup` wire in each row it draws a rail in (as all bundled cores have).

**Inverter.** bag3_digital's `inv` (`InvCore`, in the workspace, not editable by AICDO) has no
taps: floating bulks, LVS mismatch (1 DRC violation in the default deck, 3 in the maximal one),
and its `inv_tap` (`STDCellWrapper`) has the label-only taps above (strict LVS mismatch). They
stay listed; the template picker's description says "UNTAPPED" for `inv`, points at
`aicdo_bag_analog/inv_analog`, and marks `inv_tap` as label-only taps. `inv_analog` is
`TapWrapper` around the same `InvCore`, so its netlist is bag3_digital's inverter (`XN`, `XP`) and
it matches a strict LVS. A specs file may carry a top-level `description:` string, which the
picker shows (BAG ignores the key).

**Measured** (KLayout, IHP deck: `ihp-sg13g2.drc` default and `sg13g2_maximal.drc`, density off;
**strict** LVS of the GDS against BAG's netlist, no `implicit_nets`; and
`tests/integration/klayout_tap_check.py`, which extracts Cont / Metal1-3 / Via1-2 connectivity and
checks that every substrate tap is on the net labelled VSS, every well tap on VDD, and that VDD /
VSS are not split; generation 3-10 s each):

| Template | DRC default | DRC maximal | strict LVS | tap check (taps / on supply by metal) |
|---|---|---|---|---|
| `cs_amp` | 0 | 0 | match | 2 substrate, 2 well / yes |
| `cs_amp_diode` | 0 | 0 | match | 2 substrate, 2 well / yes |
| `ota_5t` | 0 | 0 | match | 2 substrate, 2 well / yes |
| `nmos_mirror` | 0 | 0 | match | 2 substrate, no PMOS / yes |
| `diff_pair` | 0 | 0 | match | 2 substrate, no PMOS / yes |
| `sa_double_tail` | 0 | 0 | match | 4 substrate, 2 well / yes |
| `comp_strongarm` | 0 | 0 | match | 2 substrate, 2 well / yes |
| `inv_analog` | 0 | 0 | match | 2 substrate, 2 well / yes |

Before the tap connection (STDCellWrapper) every one of these had its taps drawn but a strict LVS
mismatch (`VDD`/`VSS` split in two, three for `sa_double_tail`'s `VSS`), and the tap check
reported VDD / VSS split into 3 to 6 nets.

The two clocked templates (`sa_double_tail`, `comp_strongarm`) have several wires per net: each net
is drawn as Metal2 wires per row joined by one Metal3 strap (`route_nets` in `layout/_util.py`),
rows centred on each other; they were only measured at the defaults. The CDL port order is
alphabetical (BAG sorts the terminals); the directions are in `*.PININFO` (inputs I, outputs O,
VDD / VSS B). There is no SR-latch output stage (`comparator_sr`): it needs a second core class
with series NMOS stacks, which was not worth it here.

These are the shipped defaults. Other sizes are not guaranteed clean (not exhaustive): with
seg_in 2 (`ota_5t`) or seg_n 1 / seg_p 8 (`cs_amp_diode`) the maximal deck reports `M2.d` (a
Metal2 piece shorter than its minimum area; 1 to 2 violations), and a device width below the
row's (`w_in: 60`, `w_load: 100` in a row of 80 / 120) gives 12 `M1.b` (Metal1 spacing) in the
default deck. LVS matched in all of these. To size a row differently, change the `width` in the
`row_specs` rather than a per-device `w_*`. Not fixed here: both come from the IHP plugin's
Metal1 / Metal2 shapes and the xbase router, which AICDO does not edit.

## Install

Overview and prerequisites: [../install.md](../install.md#bag).

`scripts/bag/install.sh` builds everything under `~/Workspace/tools/bag` (run it as
`scripts/memcap bash scripts/bag/install.sh`, never `source` it, which would close your terminal). The pieces and why each is needed:

- **Env.** micromamba (static binary in `bin/`) creates a conda-forge env in `env/`: Python 3.10,
  gcc/g++ 11, boost-cpp 1.72, fmt 8, spdlog 1.9, yaml-cpp, cmake, numpy, scipy, ruamel.yaml,
  networkx and the other BAG requirements. Newer toolchains break cbag: gcc 16 (operator== lookup)
  and boost 1.78+ (`boost::geometry` default strategy for cbag's rectangle type). All caches
  (`conda-pkgs`, pip, XDG, matplotlib) are redirected into `tools/bag/cache` by `env.sh`.
- **Sources** in `src/`: `BAG_framework` (bluecheetah/bag) with `pybag`, `cbag`, `cbag_polygon`,
  `pybind11_generics` and `pybind11` cloned by hand (their `.gitmodules` use ssh URLs), `xbase`,
  `bag3_digital`, `bag3_testbenches`, `sky130_bag3_pr` (the tech plugin and primitives).
- **Patches** (`scripts/bag/patches`, applied by the installer): cbag uses shared boost and drops a
  missing `tests/` subdirectory; two static lambdas in cbag's spirit headers (duplicate symbols);
  pybag builds without OpenAccess (`oa.cpp` dropped, `bind_schematic` called directly);
  `collections.abc` import for Python >= 3.10; the sky130 plugin drops its MIM tech
  (public xbase has no `xbase.layout.cap.tech`) and the `guard_ring_col` argument the public
  xbase does not know. The plugin was written for a newer private xbase, so only logic cells
  with MOS devices work; MIM caps, resistors and anything needing `guard_ring_col` do not.
- **pybag** is built Release with `CXXFLAGS="-include limits ..."` (old headers miss includes) and
  `setup.py build_ext --build-type Release --parallel 4`; `__init__.py` and `enum.py` are copied next
  to the built `core.*.so` in `_build/lib/pybag`.
- **Hand-written workspace files** (`scripts/bag/files`, copied to `ws/`):
  `run_bag.sh` sets `BAG_WORK_DIR=ws`, `BAG_CONFIG_PATH`, `BAG_TECH_CONFIG_DIR=ws/tech`,
  `PYTHONPATH` (BAG, pybag build, xbase, bag3_digital, bag3_testbenches, the sky130 plugin), `cd`s
  into `ws/` and execs `env/bin/python`. `bag_config.yaml` is the plugin's config minus Virtuoso,
  using `aicdo_bag_db.NullDb` (a database stub: this BAG master has no database class that works
  without OpenAccess or Virtuoso, and `-raw` never uses it). `tech/gds_setup/gds.layermap` is the
  sky130 layer map written from public GDS numbers (approximate). `tech/calibre_setup/source.added`
  is a placeholder for the NDA LVS include. `ws/skywater130` links to `tech` because
  `netlist_setup.yaml` looks up `skywater130/netlist_setup/bag_prim.cdl` relative to `ws/`.
  `bag_libs.def` lists the schematic packages (`BAG_prim`, `xbase`, `bag3_digital`).
- **IHP plugin and workspace.** `install_ihp.sh` (last step of `install.sh`, also runnable alone)
  copies `scripts/bag/files/ihp/bag3_ihp_sg13g2_pr` to `src/`, builds `ws_ihp/` (config with
  `tech_lib: ihp_sg13g2`, IHP `gds.layermap`, links to the plugin's `tech_config.yaml`,
  `netlist_setup`, `ws_ihp/ihp_sg13g2 -> tech`, specs) and installs the launcher that takes
  `--tech`. See the IHP SG13G2 section.
- **Specs.** BAG specs use `lay_class` / `sch_class`, not `dut_class`. `ws/data/bag3_digital/specs_gen/inv`
  (layout via `InvCore`) and `inv_sch` (schematic only) are the specs the tests use. The pinfo
  needs `sig` and `sup` wire rows in `row_specs`; `top_layer: 3`, sky130 `lch: 30` (150 nm).
  The bag3_digital flop (`FlopCore` in `STDCellWrapper`) was not made to work: its `row_specs` need
  several `sig` wires per row, and the wire placer reports a dependency loop.

## IHP SG13G2

`ihp-sg13g2` is the common PDK across the open backends, so BAG also runs on it. The tech plugin
`bag3_ihp_sg13g2_pr` is written from scratch for AICDO (nothing downloaded; it follows the
structure of the sky130 plugin: `TechInfo`, `MOSTech`, `tech_params.yaml`, `BAG_prim`,
`netlist_setup`). Sources live in `scripts/bag/files/ihp/`, `scripts/bag/install_ihp.sh` installs
them (it is the last step of `install.sh`, and can be re-run alone with `scripts/memcap bash scripts/bag/install_ihp.sh`).

**Selection.** `run_bag.sh --tech ihp|sky130` (or `AICDO_BAG_TECH`) picks the plugin on
`PYTHONPATH` and the workspace: `ws/` for sky130, `ws_ihp/` for IHP. The backend passes the flag
from the PDK of the call: the request PDK (`spec.pdk`, `pdk` of `netlist.from_template` and
`generator.list_templates`; `options.pdk` of `layout.create_from_netlist`), else the context PDK,
else sky130 (the historical default). `sky130A` selects the sky130 plugin, `ihp-sg13g2` the IHP
one, any other PDK is an error. The setting `bag_tech` (`auto`, `sky130` or `ihp`) overrides the
PDK. The sky130 launcher call has no `--tech`, so an older `run_bag.sh` keeps working.
Template names are relative to the workspace of the selected plugin (`data/bag3_digital/specs_gen/
inv/gen.yaml` exists in both).

**What the plugin has** (`$BAG_TOOLS/src/bag3_ihp_sg13g2_pr`):

- *Layers and grid.* Activ, GatPoly, Cont, nSD, pSD, NWell, Metal1-5, Via1-4, TopMetal1/2,
  TopVia1/2 with the IHP GDS numbers (`ws_ihp/tech/gds_setup/gds.layermap`, from the DRC deck's
  `layers_def.drc`). Routing layers 0-6 are Metal1..5, TopMetal1, TopMetal2 (Metal1 is the vertical
  `MOSBase` connection layer, since IHP has no local interconnect: Cont lands on Metal1). Grid
  (`tech_config.yaml`): Metal1 w 0.22 / pitch 0.51 um, Metal2 0.20 / 0.42, Metal3 0.20 / 0.51,
  Metal4 0.20 / 0.84, Metal5 0.20 / 1.02, TopMetal1 1.64 / 3.28, TopMetal2 2.0 / 4.0. Widths,
  spaces, areas and via enclosures are the values of `sg13g2_tech_default.json` and the tech LEF.
- *MOS template* (`MOSTechIHPSG13G2`, LV NMOS and PMOS): lch 0.13 um only, contacted poly pitch
  0.51 um (Lg + 2 x 0.11 Cnt.f + 0.16 Cont), Activ min width 0.30 um (one Cont plus 0.07 Cnt.c),
  GatPoly pad of 0.38 um with a Cont (Cnt.d, Cnt.e), 0.18 um endcap, pSD 0.30 um around PFET gates
  (pSD.i) and 0.18 um around taps, NWell 0.31 um enclosure of P+ Activ and 0.31 um space to N+
  Activ (NW.c/d), 0.24 um for taps (NW.e/f). No nSD is drawn: the IHP LVS excludes devices under
  nSD, and N+ is every Activ outside pSD. MOS rows, taps (`STDCellWrapper`), spaces and edges work.
- *Netlist primitives.* `BAG_prim` `nmos4_standard|svt` and `pmos4_standard|svt` instantiate
  `sg13_lv_nmos` / `sg13_lv_pmos` with `l`, `w = nf * w` (IHP's `w` is the total width) and
  `ng = nf`, so `netlist.from_template` writes IHP device names. The CDL calls them in BAG style
  (`XN b d g s / nmos4_standard l=130n nf=2 w=400n`), which the KLayout LVS reads.
- *Unsupported.* MIM caps, resistors, guard rings, abutment, double gates, HV devices
  (`sg13_hv_*`, ThickGateOx), `lch` other than 26 (0.13 um), and TopMetal in the MOS grid. The
  plugin raises on guard rings and on resistor/MIM requests.

**Specs.** `ws_ihp/data/bag3_digital/specs_gen/`: `inv` (`InvCore`, no taps), `inv_tap`
(`STDCellWrapper` around `InvCore`, taps on both sides but only labelled), `inv_sch` (schematic
only); aicdo's `inv_analog` is the connected version (see "How the taps are connected"). They use
`lch: 26`, nch width 80 (0.40 um) and pch width 120 (0.60 um) per finger, `top_layer: 3`.

**Checks** (`verify.drc` / `verify.lvs` of the klayout backend, `pdk=ihp-sg13g2`):

| Cell | DRC (default IHP deck, density off) | LVS |
|---|---|---|
| `inv_tap` (seg 2, with taps) | 0 violations | match |
| `inv` (seg 2, no taps) | 1: `LU.b` (no substrate/well tap within reach) | floating bulk, not asserted |

`inv_tap` is also clean for seg 1, 3, 4 and for wider devices (pch 250, nch 150) and minimum widths
(60 / 60), each with an LVS match; the deck's density mode reports nothing on these small cells
and no fill is generated. Notes for LVS:

- BAG ties same-named supply pins by label (`VDD:`), not by wire. The plugin drops the colon
  (`TechInfo.finalize_template`) so the label matches the schematic port, and the layout keeps
  separate physical rails and tap wires. For these bag3_digital cells give the IHP LVS the
  equivalent connection (aicdo's own cells do not need it):
  `lvs_vars: {implicit_nets: "VDD,VSS"}` (backend setting, passed as `-rd implicit_nets=...`).
- BAG writes pin shapes and their text labels on the pin purpose, which the layer map sends to
  datatype 25 (where the IHP deck reads net labels); the pin shapes land there as polygons too.

**Limits.** Only the inverter (any seg and widths) was verified clean. The bag3_digital NAND2/NOR2
and flop specs hit the wire-placer dependency loop on sky130 as well (a spec/generator problem,
not tech), and `InvChain` fails on layer connections. No tap-distance (latch-up) fill beyond the
`STDCellWrapper` taps, no antenna, no density fill. The Cont-to-Metal2 stack is only exercised
through Metal4 (`top_layer: 3`).

**As an AICL abstract cell.** The tapped inverter (`aicdo_inv_tap_ihp`) imported as an abstract
block places and routes in an AICL top. The label-only supply ties above would leave the tap
wires open (the VDD rail and the VDD tap wires are separate metal), so the AICL backend splits
such pins itself (`pin_join`, default `must_join`; see "Same-named pins on separate metal" in
`docs/backends/aicl-copilot-studio.md`): the AICL editor joins the pieces inside the cell (`abstract import
--must-join VDD,VSS`, pins found by aicdo's KLayout connectivity analysis), with no change to the
GDS, the subcircuit or the top netlist. A pin the editor cannot join is relabelled by AICDO
(`VDD` becomes `VDD`, `VDD__1`, ... in its copy of the GDS, the subcircuit gains those ports, the
top connects them); `pin_join = relabel` does that for all pins. Result for the pair (editor on
8799): AICL DRC clean, AICL LVS match (hier), KLayout DRC 0 and LVS match on the export, no
`implicit_nets`, for `must_join` and `relabel`. With `pin_join = off` (or the old
`split_label_pins = false`) the AICL LVS mismatches (hier and flat). Nothing in BAG, xbase or the
IHP plugin changed. `tests/integration/test_aicl.py` asserts all three cases.
