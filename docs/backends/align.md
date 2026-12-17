# ALIGN backend

Netlist plus constraints to analog layout (GDS/LEF) through ALIGN's `schematic2layout.py`.
ALIGN ships only mock PDKs (FinFET14nm, Bulk45nm, Bulk65nm, Nonuniform). For the design PDK
`ihp-sg13g2` the backend uses an in-repo ALIGN PDK for IHP SG13G2 (see "IHP SG13G2 PDK" below).
Any other PDK needs `options.pdk_dir` (or `settings.pdk_dir`) pointing to a custom ALIGN PDK
directory.

Domains: generator, layout, netlist. Ops: `generator.generate`, `generator.list_templates`,
`netlist.analyze`, `layout.create_from_netlist`, `layout.place`, `layout.route`, `layout.check`,
`layout.import_gds`.

## Locating the install

Installing ALIGN: [../install.md](../install.md#align); `scripts/align/install.sh` builds a venv install
under one prefix and prints the `binary` / `align_home` settings for it. Run it exactly as
`MEMCAP=8G scripts/memcap bash scripts/align/install.sh [flags]` and never `source` it (or `. it`):
the script sets `set -e` and exits, which would close your terminal. It refuses to be sourced and
prints a message instead.

`schematic2layout.py` is often a pyenv shim or a symlink. AICDO resolves shims (`pyenv which`)
and symlinks, then looks for the ALIGN source tree (the one with `pdks/`) in this order:
`settings.align_home`, `<root>/ALIGN-public` next to the resolved venv, the directory the
resolved script's interpreter imports `align` from, and `~/Workspace/tools/ALIGN-public`. The
same interpreter runs `json2gds` and `gen_pl_gds.py`.

## Mock PDKs and IHP-named netlists

Results on ALIGN's PDKs always carry `<pdk>: mock PDK, not manufacturable`. A netlist with IHP
devices (`sg13_lv_nmos`/`pmos`, `ng`) is mapped with `ir/modelmap.py` to the PDK's `n`/`p`
(`ng` becomes `nf`) before every ALIGN call. Parameters the mock model does not declare
(`mm_ok`, ...) are dropped, and FinFET-style PDKs (`nfin` in `models.sp`) get `nfin` derived from
`w` (67.5 nm per fin, clamped to 2..12). Netlists already using the PDK's names are untouched.

## One-shot: `generator.generate`

Runs the whole flow in one ALIGN call in the job's run dir and returns GDS/LEF artifacts.

## Staged flow: create, place, route

The three layout ops split the same flow over one persistent run dir, so a design can be placed,
inspected and routed in separate jobs.

| Op | ALIGN steps | Result |
|---|---|---|
| `layout.create_from_netlist` | `--flow_stop 2_primitives` | `LayoutRef(kind="align_run", run_dir, cell=top)` |
| `layout.place` | `--flow_start 3_pnr:prep --flow_stop 3_pnr:gui` | the same `align_run` ref |
| `layout.route` | `--flow_start 3_pnr:route --nroutings 1` | `LayoutRef(kind="gds", path, cell)` |

- **Run dir.** `<project>/.aicdo/designs/<name>/align/` when that design exists, else
  `<job run dir>/align/`; `out_dir` overrides both. It holds `netlist/` (inputs plus a default
  `.const.json` with inferred power and ground ports), `work/` (ALIGN's working dir, the stage dirs
  `1_topology`, `2_primitives`, `3_pnr`) and `aicdo_align_run.json` (top, PDK dir and options, so
  place and route need no PDK argument). Create wipes and recreates the run dir.
- **PDK.** Pass `options.pdk` (an ALIGN PDK name or alias such as `FinFET14nm`) or rely on the
  backend context PDK. Other options use the same keys as `generate` (`seed`, `effort`,
  `variants`, `placer`, ...). Options given at create are remembered and can be overridden at
  place and route.
- **Place.** `3_pnr:gui` runs without `--gui`; it only writes `__placements_to_run__.json`, which
  routing reloads. The message reports the number of placements and the best (lowest cost)
  placement's cost, HPWL and normalised area from `__placer_dump__.json`.
- **Route.** ALIGN asserts `nroutings == 1`, so it is forced. The GDS ref's `cell` is the ALIGN
  variant name, for example `FIVE_TRANSISTOR_OTA_0`, which is the real top cell in the GDS.
  Artifacts: GDS, LEF and the `3_pnr/<TOP>_*.json` files.
- **Errors.** Place and route accept only an `align_run` ref; a `gds` or `session` ref (or a
  netlist alone) fails with a message pointing at `layout.create_from_netlist`. Route before place
  fails with "run layout.place first".
- **Limits.** Constraints are read at create time: `CreateFromNetlistRequest.constraints`
  (symmetry pairs, matching groups, aspect ratio) are translated like in the one-shot path
  (`constraints.translate`, device names upper-cased) into the staged
  `netlist/<top>.const.json`; without any, only the supply ports are written. So
  `PlaceRequest.constraints` is ignored with a message. `RouteRequest.nets` is ignored; ALIGN
  routes all nets. An `align_run` ref is usable only by ALIGN (see `core/stages.py`).
- **Stage form.** The cell generator `primitives` declares the constraint kinds it reads at
  create time (`constraint_fields`: symmetry pairs, matching groups with the styles `none`,
  `common_centroid`, `interdigitated`, symmetric nets), so Cell creation > Parameters shows
  their editors next to `quantize`, `lvs_drawn_l` and `pdk_dir`. The placer and the router
  declare none. A group with another style or with a subcircuit path gets a `warning:` message.

## Stages beyond generation

- **`netlist.analyze`** runs `--flow_stop 1_topology` and parses `1_topology/<top>.const.json` into
  `Constraints`: `GroupBlocks` to matching groups (pattern `cc`/`id` gives the style),
  `SymmetricBlocks` to symmetry pairs (a self-symmetric group of two devices is a pair),
  `SymmetricNets` to `symmetric_nets`, `Order`/`Align`/`AlignInOrder` to ordering/alignment,
  `AspectRatio`, `Boundary`. Power/ground ports and templates are skipped. Device names take the
  netlist's spelling. The same parser backs the constraint finder plugin `align.topology`
  (entry point `aicdo.constraint_finders`; options `pdk_dir`, `timeout`). When the design's PDK is
  not an ALIGN PDK the topology run uses Bulk65nm (it only needs generic models).
  `request.finder` other than `align.topology` is rejected.
- **Create** also converts `2_primitives/*.gds.json` with `align.gdsconv.json2gds` into
  `<run>/primitives_gds/*.gds` (GDS artifacts, `metrics.primitives`) and returns the `const.json`.
- **Place** builds `<run>/preview/<variant>.placement.gds` of the lowest-cost placement with
  ALIGN's `bin/gen_pl_gds.py` (placement verilog from `__placer_dump__.json[2]`) and stores it as
  `preview_path` of the returned `align_run` ref. `metrics` hold the best placement's cost, HPWL,
  `area_norm`, ...
- **Route** passes `-x` (disable with `options.extract=false`) and returns the RC-extracted
  netlist `3_pnr/<variant>.cir` (a SPICE artifact), the `.errors` file, and `metrics`
  `errors`/`shorts`/`opens`/`drc_errors`.
- **`layout.check`** parses `<variant>.errors` (lines `SHORT`, `OPEN`, `DIFFERENT WIDTH`,
  `DRC ERROR`, `POSTPROCESSOR ERROR`) of an `align_run` or routed `gds` ref into
  `violations` and `categories` (`short`, `open`, `drc`, `different_width`, `postprocessor`).
  These are ALIGN's own routing checks, not signoff DRC.
- **`layout.import_gds`** stores a GDS as a black-box leaf `<blackbox_dir>/<name>.gds`
  (`layout_path` is the directory, default `<project>/.aicdo/align/blackbox/`; the file name is
  the `top_cell` argument or the GDS file stem, because ALIGN matches it to the subckt name).
  Mark the subckt `* @: Generator(name='black_box')`; create then passes `--blackbox_dir`
  (automatically from the default directory, or via `options.blackbox_dir`). Netlist ports must
  match the GDS pin labels; use `options.scale` to match the GDS units (`1e9` for the ALIGN
  `fixed_height` example). Black-box placement is slow (about 60 s for that example).

Typical timings on the five-transistor OTA (FinFET14nm mock PDK): create 2 s, place 11-18 s,
route 6 s.

### Device library: produced, not consumed

**Produced.** Cell creation on a real PDK (IHP SG13G2, SKY130A) writes a device library next to the
run (`device_lib.json`, `devices.gds`, `devices_pins.gds`, `problem.json`, `netlist.sp`,
`netlist_lvs.sp`; `LayoutRef.device_lib`), so AICL and any other consumer place and route ALIGN's own
cells instead of rebuilding the circuit. It is an adapter on the generic `DeviceLibraryBuilder`
(`backends/align/library.py`, [../architecture.md](../architecture.md), "Device library"):

- **Cells.** One library device per distinct primitive, named by its concrete cell (`DP_NMOS_B_86626701_X1_Y1`).
  Its pins are the primitive's terminals (`.json` terminals of type `pin`, in the order of the
  primitive subcircuit in `1_topology/__primitives_library__.json`), its `members` the primitive's
  transistors (`M1`, `M2`, ... with model and `w`, `l`, `ng`/`nf`, `m` from the same file), so a
  consumer binds the abstract to a multi-device subcircuit. A concrete cell is the first
  `<abstract>_X*_Y*` ALIGN generated (`2_primitives/__primitives__.json`).
- **Instances.** The primitive instances of `1_topology/<TOP>.verilog.json` (`X_XMN2_XMN3`) with their
  nets, spelled as the netlist spells them (ALIGN upper-cases nets).
- **Files.** `devices.gds` merges `primitives_gds/*.gds` (units rewritten to 1 dbu = 1 nm, standard
  form: ALIGN declares the user unit as one metre, which AICL's reader takes literally and then
  finds no pins), plus the PDK boundary rectangle per cell. `devices_pins.gds` adds a label per pin
  shape on the shape's layer (ALIGN's pins sit on Metal2/Metal3). `problem.json` holds the
  abstracts (box from the primitive `bbox`, pins, the other metal as obstructions), instances and
  nets; ALIGN layer names map to the tech's by GDS layer number.
- **`netlist_lvs.sp`** is the netlist ALIGN actually built: with `quantize` the snapped one, wrapped
  as `.subckt` when the input was flat. For IHP the finger count is spelled `ng` again and
  transistors are `M` cards, which is what KLayout's reader expects. `w` is written as the total
  width (`w * nf`) and `l` as in the netlist, or the drawn L with `lvs_drawn_l` (see "LVS
  conventions"). A consumer that verifies an ALIGN layout must use this file, not `netlist.sp`.
- **Hierarchical netlists** (sub-blocks are not primitives) get no device library, but still get
  `netlist_lvs.sp`: the quantized / drawn-L netlist ALIGN laid out, hierarchy kept, devices in the
  same LVS convention (total W). Verification uses it for the layout (the layout ref names the run
  directory and top cell; without a `problem.json` the run's `netlist_lvs.sp` is taken), so
  `quantize` / `lvs_drawn_l` runs no longer mismatch on every snapped device. The `layout.route`
  result ref (a `gds` ref whose cell is a placement variant such as `TOP_0`) carries `run_dir` (the
  `align/` dir) too, and the stage builder takes the top subckt of `netlist_lvs.sp` from it
  (`stages._lvs_top`: the subckt named by the cell, else its `<name>_<n>` base, else the one top).
- **Not produced** (with a `no device library: ...` message, and the run is unchanged): the mock
  PDKs, black boxes, a primitive without a pin shape, or when the PDK root
  is unknown (the tech comes from the PDK descriptor).
- **Placement.** `layout.place` keeps `device_lib` on the result. The exported `placement.json` has
  one entry per primitive instance named like the library instance, sizes equal to the library
  block, positions the lower-left of the oriented box from the cell origin (ALIGN's cell box starts
  at the origin and equals the shape box, so AICL's shape-box convention needs no shift), and
  orientation from `sX`/`sY` (`sY=-1` MX, `sX=-1` MY, both R180), so `library_fits` accepts it.
  ALIGN's placer may pick another concrete variant of a primitive than the library's first one
  (`NMOS_S_..._X1_Y2` 3120 x 16640 vs `X2_Y1` 4160 x 9360): the library keeps every concrete cell
  (`DeviceLibrary.alternatives`: in `devices.gds`, no instances) and `placement.json` records the cell
  drawn per entry (`source.cells`), so `DeviceLibrary.for_placement` moves the instances onto the
  variants the placer used and `library_fits` accepts the placement (before, it always said "X_XM5 is
  4160 x 9360 in the placement, not the library's cell" and AICL rebuilt the cells).
- **Checked live** (ihp-sg13g2, flat 5-transistor netlist with off-grid widths, `quantize`): AICL
  routes ALIGN's three primitives as abstracts; the instance transforms in the exported GDS equal
  those of `preview/<variant>.placement.gds`. AICL DRC clean and KLayout DRC 0 violations; ota5t with `quantize` + `lvs_drawn_l`: KLayout LVS match (12.11.26). For
  LVS of ALIGN's own routed GDS see "LVS conventions".

**Not consumed.** ALIGN still rebuilds the cell (or refuses, with `foreign_cell = "error"`) instead
of placing a *native* device library. A spike (09.11.26) fed a native IHP two-device mirror
(`sg13_lv_nmos` w=2u l=0.5u ng=2) to ALIGN's black-box flow (labels on Metal1 8/25, ALIGN's IHP M1
label datatype; GDS file name upper-cased like the subckt; `scale=1000`). The leaf was accepted and
placed, but not routed:

- The merged S pin polygon's bounding box contained the D and G labels (`gds2lefjson` matches
  labels against polygon bounding boxes): 10 shorts. Rebuilding the pins as one rectangle per pin
  shape from `problem.json` removed the shorts.
- The router then found no grid vertices on the pins (`Router-Error: fail to find source
  vertices on grids`): the PCell Metal1 pin centres (x = 1180, 2060, 2440 nm) are off ALIGN's
  IHP M1 grid (520 nm pitch, offset 0) by 140, 20 and 360 nm, the D pin is 160 nm wide and the G
  pad (300x300 nm) is below M1 MinL 380 nm. Result: 2 opens, nothing routed on M2/V1.

Consuming a native library would need on-grid M1 (or M2/V1) pin stubs synthesised per device, or an
ALIGN IHP grid that matches the PCell geometry.

## Placement handoff

`layout.place` also writes `<run>/placement.json` (artifact kind `placement`, `source.backend =
align`) from the best placement of `__placer_dump__.json[2]`: per ALIGN primitive the lower-left
(`oX`/`oY`, minus the width/height when `sX`/`sY` is -1), the orientation (`sY=-1` is MX, `sX=-1`
is MY), the box from the leaf `bbox`, and `dbu_per_um = 1000 * ScaleFactor` of the PDK. The names
are ALIGN's (`X_XM1_XM2`); `source.devices` maps the netlist devices to them. A primitive can hold
several devices (a differential pair, a mirror); ALIGN gives no offsets inside it, so such a group
is *unresolved* (`resolved: false`). A router that needs per-device positions refuses it or, with
`group_policy=estimate`, spreads the members over the primitive's box. A router that works on
ALIGN's device library (native on `cell -b align`) has the primitive itself as its instance, which
takes the primitive's position and orientation exactly; the policy is not consulted then. On ota5 (quantized): XM1+XM2
and XM3+XM4 are groups, XM5 is a primitive of its own. ALIGN itself only routes its own placement
run (`layout.route` needs the `align_run` ref); native and AICL can route this placement
(`placement_from`; AICL on ALIGN's own cells through the device library above, native on its own
rebuilt devices with a warning), see "Placement handoff" in [architecture.md](../architecture.md).

## IHP SG13G2 PDK

`src/aicdo/backends/align/pdks/IHP_SG13G2/` is a fork of the user's `ALIGN-pdk-ihpsg13g2-local`
(commit db5bb7c; itself adapted from ALIGN's SKY130_PDK, BSD-3, see its `LICENSE` and `NOTICE`).
It is used when the spec or context PDK is `ihp-sg13g2` (also `IHP_SG13G2`, `ihpsg13g2`) and no
`pdk_dir` is given. Override the directory with `[backends.align] ihp_pdk_dir = "..."`.
Results on it carry no "mock PDK" message.

Netlist rules, checked by `backends/align/ihp.py` before ALIGN runs (all violations are listed in
one error):

- Device models `sg13_lv_nmos`, `sg13_lv_pmos`, `sg13_hv_nmos`, `sg13_hv_pmos` work natively.
  The PDK spells fingers `nf`; `ng=` is renamed to `nf=` automatically.
- ALIGN asserts on instance parameters its model does not list. Any parameter outside the `.model`
  line of the PDK's `models.sp` or of ALIGN's built-in base model it derives from is dropped
  before ALIGN runs (`ihp.drop_unsupported_params`; `mapping.model_params` = the `.model` line's
  parameters plus `BASE_PARAMS`, which mirrors `Library.default_models` in ALIGN's
  `align/schema/library.py`: NMOS / PMOS `w l nfin nf m parallel stack`, RES / CAP / IND
  `value parallel stack`; IHP fork `rppd`: `value parallel stack r w l m`), e.g. `mm_ok`, with one
  note naming what was dropped per device. This applies to create, generate and analyze.
- **Resistor and capacitor instance names.** ALIGN's `Instance` validator demands that a device of
  a model derived from RES / CAP / IND starts with `R` / `C` / `L` (`XR0 ... rppd` fails with the
  misleading "could not identify device parameters"; `R0 ... rppd w= l=` is fine). `prefix_names`
  renames such devices for ALIGN (`XR0` -> `R0`, `XC2` -> `C2`, else the prefix is put in front;
  collisions stay unique), with one note; the constraints are renamed the same way, and the
  names (and the real sizes) are restored in `netlist_lvs.sp`, the device library, and
  `placement.json` (`passives.json` in the run dir keeps the map).
- **Resistor and capacitor sizes.** The fork's resistor generator reads `R` (or `value`) only and
  draws a *mock metal resistor* (it is the SKY130_PDK generator, not an `rppd` / `rsil` / `rhigh`
  poly resistor). `translate_passives` turns an IHP resistor's `w`, `l`, `m` into
  `R = rsh * l / w / m` (typical sheet resistance of the IHP models: rsil 7, rppd 260, rhigh 1360
  ohm/sq, `AlignRules.res_sheet`), with one warning per device stating the translation and that the
  drawn resistor is a mock. The capacitor generator reads `w` and `l` (MIM plate, nm) and no
  multiplier: `cap_cmim` `m > 1` becomes `l * m` (same area) with a warning. Refused with a clear
  message: a resistor or capacitor without positive `w` / `l`, a non-integer `m`, a MIM plate side
  under 1.14 um. The generator's 2 nm MIM grid asserts on an odd plate side in nm
  (`width % 2`), so each side (after the `m` fold) is snapped to the nearest even nm with a
  warning (4.665u -> 4.664u, -0.043% area); the LVS netlist keeps the real size. `netlist_lvs.sp` keeps the real device (`w`, `l`, `m`, body node), so LVS still
  reports a layout that does not contain the real poly resistor.
- **`m` on a subcircuit call is refused.** ALIGN reads `m` on a device but drops it on a call of a
  block and lays out one copy, without a warning. `generator.generate`, `layout.create_from_netlist`,
  `netlist.analyze` and the `align.topology` finder stop before running ALIGN when a call reachable
  from the top has an effective `m` above 1 (`x1: m=3 on the call of blk. ...`): write that many
  separate calls on the same nets. A call of an abstract block counts too. The one form ALIGN does
  apply, checked on the real tool: a block that declares `m` and passes it on bare (`m=m` on every
  line, also through nested blocks); it builds a primitive per value of `m` (a block called with
  `m=2` and `m=3` gets two variants). `m` as an expression (`'2*m'`), `m` used but not declared, or
  used on only some lines is refused. The netlist is never rewritten (`ir.flatten.multiplied_calls`).
- IHP resistors (`rppd`, `rsil`, `rhigh`) are written with a third body node
  (`XR0 a b VSS rppd ...`) but the fork's model has two pins (`PLUS`, `MINUS`; ALIGN asserts on a
  third net). `prepare_netlist` drops the body node for ALIGN with one warning per device naming
  it (`ihp.drop_two_pin_bodies`; the two-pin models are the `res` / `cap` / `ind` lines of
  `models.sp`), and `netlist_lvs.sp` puts it back, so the LVS reference still describes the real
  three-terminal device. `cap_cmim` is declared by the fork (two pins) and works. A device whose
  model the fork does not declare and the netlist does not define is refused up front with a list
  (`no device model for XR0 (foo), ...`) instead of an ALIGN assertion (skipped when the netlist
  includes files). The fork's geometry is unchanged.
- `w` must be a multiple of 260 nm and at most 3.12 um per device (12 fins; use `m` or `nf` for
  more width). `nf` must be given and even. `m` is free.
- `l` is not honoured: gates are always drawn 130 nm long (a warning says so, with a hint to the
  option `lvs_drawn_l`, see "LVS conventions" below).

`options.quantize=true` (opt-in, `ihp.quantize_netlist`; the GUI checkbox "Snap devices to the grid"
in the ALIGN cell options: on Cell creation with backend align, and under "Rebuild the cell with
align" on Placing / Routing when ALIGN rebuilds another backend's cell, where it travels as the
stage param `cell_options`, CLI `-p 'cell_options={"quantize": true}'`) fixes the first rule
instead of failing:
each device with an invalid `w`, an odd or missing `nf` is rewritten with a valid `w` (a multiple
of 260 nm, 2 to 12 fins), an even `nf` and an `m` so that the total width `w * nf * m` stays as close
as possible (ties go to the smallest change; matched devices get identical results). Every change
is a `widths adjusted: ...` warning with the old and new total width, and the render gets a
"widths adjusted" badge. ota5 (4u/6u/8u wide): XM1/XM2 become w 2.08u m 2 (+4.0%), XM3/XM4 w 3.12u
m 2 (+4.0%), XM5 w 2.6u nf 4 m 3 (-2.5%). "Create with all backends" turns it on for ALIGN on IHP.
- Resistors and MIM caps come unchanged from the source PDK and are not validated here.
- **Current-mirror "width of device ... should be multiple of fin pitch" (fixed 26.11.26).**
  ALIGN groups devices that share a gate net into one primitive (`CMC_*`, `DCL_*`) and
  `gen_param.py` of the fork checks each member's `W` as `int(W * 1E9) % 260`. The width itself is
  not derived from the group (it is the netlist's, quantized per device, and identical for the
  members, which the same file asserts). The failure was float truncation: ALIGN's scaling turns
  `2.86u` (11 fins, valid) into `2.8599999999999997E-06`, and `int()` of that times 1E9 is 2859.
  The pilot's XM17/XM18 (`w=2.86u l=0.78u nf=34 m=4`) failed on it although the quantizer had left
  them alone. The fork (IHP and SKY130A copies) now uses `round()` for the check and the fin count,
  so the quantizer needs no group logic. Ratioed members of different fin width would still hit
  ALIGN's "W should be same for all devices" assertion; quantized per-device widths of one
  mirror can differ, which is not covered yet.

### LVS conventions

**Width on input.** IHP netlists give `w` as the total width (`w = w_finger * nf`);
ALIGN draws `w` per finger. `ihp.finger_widths` (IHP only, `AlignRules.netlist_w_total`; sky130 is left as it is until its convention is confirmed) (part of `prepare_netlist`) therefore hands ALIGN
`w/nf` for every multi-finger device and notes it in the result; one-finger devices are unchanged.
The LVS netlist converts back to the total width (below). Live on IHP, BAG's converted `ota_5t` and
`cs_amp` (4 fingers) now build with snap on (total width within -2.5 % / +8.3 %); before, they
failed ALIGN's fin-pitch check because the total width was taken as the finger width.

Three differences between ALIGN's IHP PDK and the IHP KLayout LVS deck decided whether an ALIGN
layout compared (found 11.11.26 on a flat 5T OTA: the extraction had 2 PMOS and no NMOS at all):

- **No nSD.** ALIGN's `Nselect` region used to be drawn on nSD (7/0) over every NMOS and n-tap.
  IHP has no n-implant (n+ is "not pSD"); the deck *excludes* every gate under nSD
  (`mos_exclude = pwell_block + nSD + trans`), so no NMOS was extracted. The fork maps `Nselect`
  to the unused GDS layer 195 (the region still sets the cell box; dropping it breaks ALIGN's
  "cell height is a multiple of the M2 pitch" check). See the fork's NOTICE.
- **Width.** ALIGN's `w` is per finger (`w=2.08u ng=2`); IHP's LVS (and native / MAGICAL) read `w` as
  the total (`4.16u`). `AlignRules.lvs_w_total` (True for IHP and for sky130, whose deck copies the
  card's `W` and ignores `nf`) makes `library.lvs_netlist` write `w = w_finger * nf` into
  `netlist_lvs.sp`. ALIGN's own input netlist keeps its convention. sky130 is set from reading its
  deck (`sky130.lvs` takes `params["W"]` literally); not run live.
- **Gate length.** The drawn `L` is always 130 nm (150 nm sky130) whatever `l` says. By default
  `netlist_lvs.sp` keeps the netlist's `l`, so LVS reports the real mismatch (L only). The cell
  option `lvs_drawn_l` (title "LVS uses the drawn L", next to `quantize`, modelled on native's
  `lvs_drawn_w`; CLI `-p 'options={"lvs_drawn_l": true}'`) writes `l = <drawn L>` instead, with one
  `warning:` per changed device ("LVS compares against the drawn L=0.13u, not the netlist's
  l=0.52u: the layout does not implement the requested gate length").

Measured live (5T OTA, KLayout LVS on the routed GDS of ALIGN's own router, quantize on; ALIGN
routing check 0 shorts / 0 opens):

| netlist l | `lvs_drawn_l` | LVS | KLayout DRC default / maximal |
|---|---|---|---|
| 1.04u, 0.52u | off | no match, only L differs (extracted L=0.13u, W 3.64 / 3.12 / 4.16u) | 0 / n.a. |
| 1.04u, 0.52u | on | match, 5 warnings | 0 / 0 |
| 0.13u | off | match | 0 / n.a. |

### DRC results

Real IHP KLayout deck (`ihp-sg13g2.drc`, default rule set, via `verify.drc`; density off, as in the
klayout backend defaults), on ALIGN output with the routed top cell. Before = the source PDK
unchanged, after = the fork. Circuits: `tests/fixtures/align/ihp_*.sp`.

| Circuit | Before (source PDK) | After (fork) |
|---|---|---|
| single NMOS (w 1.04u, nf 2) | 6 (Cnt.c: 6) | 0 |
| current mirror (2x NMOS) | 6 (Cnt.c: 6) | 0 |
| diff pair (2x NMOS, m 2) | 6 (Cnt.c: 6) | 0 |
| routed 5T OTA (3 NMOS, 2 PMOS, 12 fins each) | 48 (Cnt.c: 48) | 0 |

The only failing rule was Cnt.c (Activ enclosure of Cont >= 70 nm): the abstraction ended the
active area at the contact edge. The single fix is `Active.poly_enclosure` 340 -> 410 nm in
`layers.json`. Further layouts that were also clean: 8-finger x 6 multiplier NMOS, PMOS-only
ratioed mirror (1:3), HV NMOS + PMOS pair.

What the clean result does not cover:

- **Density** rules (`rule_decks/density.drc`, run separately by IHP's `run_drc.py`) are chip-level
  (window-based) and are not part of the default deck. Run on the OTA and the NMOS they give the
  same 9 findings (AFil.g, GFil.g, M1.j to M5.j, TM1.c, TM2.c: minimum density, one each); a
  single block cannot meet them, they are solved by fill at the chip level. Not "fixed".
- **`sg13g2_maximal.drc`** (extra rules). Clean for the NMOS and the OTA. The HV pair gives 18
  violations in 5 categories (Gat.a3 4, Gat.a4 4: HV gate length 0.45/0.40 um vs the fixed
  130 nm gate; TGO.a 4, pSD.b 4, pSD.a 2: ThickGateOx/pSD geometry). Not fixed: it needs a
  variable gate length in the generator. HV devices should not be used for tape-out.
- **LVS** (KLayout, after the fork's nSD change): see "LVS conventions". Antenna and electrical
  correctness were not checked.

## SKY130A PDK

The design PDK `sky130A` resolves to the in-repo fork `pdks/SKY130A/` (ALIGN's `SKY130_PDK`
as shipped, BSD-3, see its `NOTICE`; only the `round()` fix of the fin-pitch check in `gen_param.py` above). Wiring is the same as for IHP,
with the numbers of `AlignRules` in `ihp.py` (`IHP_RULES` is the default of every function,
`SKY130_RULES`): `rules_for_name` / `rules_for_dir` choose by PDK, `prepare_netlist` rewrites
plain-micrometre `w` / `l` to metres (`to_si`; `l=150m` from `write_spice` counts as 0.15 um),
checks `w` as a multiple of the 210 nm fin pitch with 2..12 fins, even `nf`, and warns that
`l` is ignored (150 nm gates); `options.quantize=true` of the staged ops snaps widths with
`quantize_widths`. `settings.sky130_pdk_dir` overrides the fork.

Measured (`tests/integration/test_sky130.py`, KLayout `sky130A_mr.drc`, feol + beol + offgrid):

| netlist | violations |
|---|---|
| `align_nmos.sp` (1.26 um, nf=2) | 0 |
| `align_ota5t.sp` (routed 5T OTA, 9 s) | 0 |

LVS, resistors and MIM caps are not checked. Memory: the OTA fits the 10 GB cap.

## Running the integration tests under the memory cap
Run them through `scripts/memcap` (see [install.md](../install.md)). Peak memory measured on 08.11.26:
- `tests/integration/test_align.py` (staged and mock flows, black-box import) and the NMOS and diff
  pair tests in `test_align_ihp.py` fit in `MEMCAP=8G`.
- `test_align_ihp.py::test_ota5t_drc` (routed 5T OTA on IHP plus KLayout DRC) needs `MEMCAP=10G`.
- `test_generate_from_spec` and `test_generate_template_telescopic` (one-shot flows) exceed 8G;
  run them alone with the full 12G cap, or not at all while other jobs share the slice.
