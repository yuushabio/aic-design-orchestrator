# Native layout engine (KLayout)

The native layout engine (KLayout): real IHP SG13G2 devices from the PDK's KLayout PCells,
abstracts, GDS assembly, and the application of placements and routings. It has **no placement
or routing algorithm of its own**: it builds the `PlacementProblem` / `RoutingProblem` from the
netlist and device cells, runs whichever placer, router or constraint-finder plugin is named (the
reference plugins `rows`, `anneal`, `maze`, `pairs` of `aicdo.plugins.reference`, your project
plugins, worker-hosted plugins, MAGICAL's), validates the result and writes the GDS. See
[plugins.md](../plugins.md). It is where a placer or router you write runs on a real design and
gets real DRC/LVS.

Domains (derived): layout, placing, routing, netlist. Ops: `layout.create_from_netlist`, `layout.place`, `layout.route`,
`netlist.analyze`. Needs KLayout (`klayout -b`) and the IHP PDK with
`libs.tech/klayout/python/sg13g2_pycell_lib` (`pdk_root` = the `ihp-sg13g2` directory). Settings:
`[backends.native] klayout = "/path/klayout"`, `timeout` (seconds per KLayout script).

## Flow

| Op | What it does | Result |
|---|---|---|
| `layout.create_from_netlist` | builds one cell per distinct device, extracts abstracts, writes `problem.json` and `devices.gds` | `LayoutRef(kind="native", run_dir, cell)` |
| `layout.place` | runs a placer plugin, validates and legalises, assembles `placed.gds` | native ref with `preview_path`; `metrics` |
| `layout.route` | runs a router plugin, writes wires, vias and pin labels into `routed.gds` | `LayoutRef(kind="gds", path, cell)`; `metrics` |
| `netlist.analyze` | runs a constraint-finder plugin | `constraints` (stored on the design) |

Run dir: `<project>/.aicdo/designs/<name>/native/` when the design exists, else
`<job run dir>/native/`; `out_dir` overrides both. Create wipes it. A routed GDS ref
(`kind=gds` inside a native run dir) continues the run, so you can place or route again with
another plugin without creating the cell again.

```
problem.json         PlacementProblem + library (devices.gds), cell, netlist, ports
devices.gds          one flat cell per device block
netlist.sp           the input netlist; netlist_lvs.sp = the same with M cards (use for LVS)
placement.json       the legalised Placement (metrics included)
routing.json         the Routing: wires {net, layer, points, width}, vias {net, via, x, y},
                     unrouted, metrics (the layout viewer colours nets with it)
placed.gds           devices placed
routed.gds           devices + wires + vias + pin labels (Metal1 label datatype 25)
placement_problem.json / routing_problem.json   written by dump_problem
```

## Cell gallery

A cell render shows all the devices of the create, not only the first cell: `core/gallery.py` runs
a KLayout batch script over the render snapshot and writes `gallery.gds` / `gallery.json` beside
the raw GDS (`<job run dir>/render/`). The `AICDO_GALLERY` top cell places the devices in a wrapped
grid with spacing and a text label (layer 63/0) per instance; the raw cells stay in the file, so
the viewer's cell picker still reaches them. Native: one instance per netlist device (matched devices
share a cell, the label is the netlist name). MAGICAL: the device GDS files. ALIGN: the `2_primitives`
GDS files. AICL: the exported canvas (`build --no-place`), BAG: the template cell, both as they are.
`gallery.json` gives the metrics the compare grid shows: `devices`, `cell_bbox_um2`,
`device_area_um2` (the sum of the device boxes; for a flat AICL export the cell box), next to
`runtime_s`. A gallery that fails (no KLayout) is skipped; the render keeps the first GDS.

## Devices

| netlist model | PCell | pins |
|---|---|---|
| `sg13_lv_nmos`, `sg13_lv_pmos` (`w`, `l`, `ng`, `m`) | `nmos`, `pmos` | S, D, G, B |
| `sg13_hv_nmos`, `sg13_hv_pmos` (`w`, `l`, `ng`, `m`; thick gate oxide) | `nmosHV`, `pmosHV` | S, D, G, B |
| `rsil`, `rppd` (`w`, `l`, `m`; card `X.. p n b model`) | `rsil`, `rppd` | 1, 2, B |
| `cap_cmim` (`w`, `l`, `m`; card `X.. p n cap_cmim`, `p` = top plate) | `cmim` | PLUS, MINUS |

Anything else (subcircuit instances that are neither defined in the netlist nor abstracts, other
models) is an error that names the device. `X<name>` transistor instances (xschem style) are accepted.

**HV transistors** are the `nmosHV` / `pmosHV` PCells (the LV geometry plus `ThickGateOx`, layer
44/0), with their own blocks (`nmoshv_...`) and the same S/D/G/B pins and straps. The engine places
the bulk tap `0.28 um` clear of the thick-oxide region (TGO.b: Activ outside the oxide is 0.27 um
away from it), bridges the PMOS well to the tap's well, and gives the block a 0.43 um halo so
neighbours' oxide regions are 0.86 um apart (TGO.e). Min L is 0.45 um (the PCell's limit).

**Multiplicity (`m`)**
- *Transistors*: `m` parallel transistors are drawn as **one device with `ng * m` fingers** of
  the same finger width (`w / ng`) and length. The drawn total W is `w * m`; the block is named
  with the totals (`nmos_w6000_l500_ng6_b` for `w=2u ng=2 m=3`). The IHP LVS reader makes a
  `M` card with `m=3` a W of `w * 3`, so `netlist_lvs.sp` keeps the card as written (`m=3`) and the
  layout agrees; a wrong `m` is an LVS mismatch (tested). On sky130 the deck's reader ignores
  `m` / `mult`: `netlist_lvs.sp` carries the folded width (`w * m * mult`, no multiplier) and the
  layout draws `nf * m * mult` fingers. `m` must be a positive integer.
- *Resistors and capacitors*: their PCells have no finger count, so `m > 1` becomes **`m`
  parallel devices** `<name>_m0 .. _m<m-1>` (each `m = 1`) before anything else: `netlist.sp`
  and `netlist_lvs.sp` of the run hold the expanded devices, the layout has `m` cells, and the
  deck's parallel combiner (`PARALLEL_RES`, the MIM extractor's `m`) merges them back for the
  comparison. The message says which devices were expanded.
  **Constraints naming such a device follow the copies** (`devices.remap_constraints`, applied
  where the problem is built and again when place / route take the request's constraints): a
  symmetry pair `(A, B)` becomes `(A_m<k>, B_m<k>)` for every copy (unequal copy counts: the
  first `min(nA, nB)` copies are paired and a warning names the copies left without a partner;
  `(A, A)`: each copy self-symmetric), matching groups, alignment and ordering list all the
  copies, and a fixed position of an expanded device is dropped with a warning (copies cannot
  share one position). A name that is no device stays as written for the consumer to report.

**Resistors** carry a substrate tap: a p-tap (Activ, pSD, contact, Metal1) 0.6 um right of the
body, exposed as pin `B` (the card's body terminal; it is a laid-out pin, not an unlaid one).
The IHP deck extracts a resistor with three terminals (`R n1 n2 sub model`); without a tap the
substrate terminal is a floating net and LVS fails. A card with two nodes (no body) gets no tap
and no `B`. All resistors and the NMOS bulks of a circuit are one substrate: a body net that
differs from the other bulks shorts them in the layout (not checked). The PCell is created with
`Calculate=R` (w and l as given): its default `Calculate=l` re-derives `l` from the default
resistance (rppd with `l=5u` came out 1.33 um long) and the cell now checks the drawn body size.

**MIM capacitors** (`cmim`, made earlier, `tests/integration/test_native_cap.py`): the PCell's
Metal5 bottom plate is `MINUS`; the TopMetal1 top plate gets a TopMetal1 strap over a TopVia1 to a
Metal5 pad outside the bottom plate, which is `PLUS`, so both pins are on Metal5 (the top
routed layer) and the TopMetal1 plate is an obstruction for the router. The block's halo is
0.83 um (two top plates abut 1.64 um apart: TM1.b).

Around the PCell the engine adds what the PCell leaves open: a poly bar, contact and Metal1 pad
joining the gates (G), Metal1 straps joining the source strips (S) and the drain strips (D), and
a bulk tap (p-tap for NMOS, n-tap with its NWell for PMOS). When the netlist ties the bulk to the
source, the tap is joined to the S strap and there is no `B` pin; otherwise `B` is a pin. A block
has a margin (0.16 um, PMOS 0.31 um for the NWell spacing) so blocks that abut obey the spacing
rules.

Blocks are `aicdo.ir.physical.Block`s; the native engine's own pins are Metal1 shapes and the
router routes on Metal2..Metal4. A block from another producer (a BAG device cell, an ALIGN
primitive) may have pins on any layer, and `maze` handles them (below).

**Pins and obstacles in `maze`** (the reference router, `plugins/reference/maze.py`; generic:
nothing is specific to a producer, and it is not part of the native backend). Pins may be on any layer:

- a Metal1 pin is reached by a Via1 at a mesh point where the pad fits (clear of other nets'
  Metal1);
- a pin on a routing layer (Metal2.., the layers `maze` routes on) is reached **directly**: a
  wire end on a mesh point inside the shape (the wire's end square lands in it), no via. A
  Metal3 strap 0.2 x 1.2 um or a Metal2 rail gets its access on the track(s) that overlap it;
- a pin on the layer just above the routed ones is reached by a via from the top routed layer
  (the via of the tech, pad sized from its enclosure).

**Every pin shape and obstruction on a routing layer is an obstacle for all other nets**, with the
layer's minimum spacing from the tech: a wire end (or via pad) within spacing of another net's
pin metal, or of any obstruction, is not allowed (Euclidean, so corners are not over-blocked). A
net may use its own pin metal; it keeps the spacing to it where it does not touch (no notches).
Pins in no net block like obstructions. The mesh is the track lattice at the routing pitch; a
pin the lattice does not reach (the shape, shrunk by what the pad needs, has no line through it)
gets one track through its middle, and a pin that still has no usable access point after that
gets one too and the mesh is rebuilt. Thin pins do not remove lattice lines that reach them.

## Place and route options

Both ops take `options` (`-p options.key=value`) and the request fields below. Everything in
`options` that is not a control key goes to the plugin's `Options` model.

| key | meaning |
|---|---|
| `placer` / `router` | any registered plugin name (also the request fields); defaults come from `[backends.native] placer` / `router` / `finder`, built in `rows`, `maze`, `pairs` |
| `dump_problem=true` | write `placement_problem.json` / `routing_problem.json` and stop |
| `load_solution=<path>` | use a Placement / Routing JSON instead of running a plugin |

`dump_problem` and `load_solution` are also request fields, so `-p dump_problem=true` and
`-p load_solution=sol.json` work on the command line. This is how you run an external binary:
dump the problem, solve it anywhere, load the solution.

```
aicdo stage run ota5 placing -b native -p placer=anneal -p options.seed=3
aicdo stage run ota5 placing -b native -p dump_problem=true       # writes the problem, stops
aicdo stage run ota5 placing -b native -p load_solution=my_placement.json
aicdo stage run ota5 routing -b native -p router=maze -p options.layers=4
```

**Legalisation.** After a placer the engine checks that every instance is placed once, with an
allowed orientation, snaps to the manufacturing grid and pushes overlapping instances apart
(listed in the messages). **Routing check.** Wires must be on known layers, Manhattan, vias must
exist in the tech. A router that leaves nets unrouted does not fail the stage: the message starts
with `WARNING: unrouted nets: ...`, `metrics.unrouted` counts them and LVS will show the opens.

**Via geometry.** A via is the cut (Via1..Via4: 0.19 um squares) plus a pad on each metal: 0.05 um
longer than the cut along the track and as wide as the metal (Metal1 pads: 0.21 um across, the
Via1 enclosure rule V1.c is 0.01 um, long along the pin shape). Cuts are 0.19 um, the tech LEF
has no cut width for Via1.

## Verification

```
aicdo stage run ota5 verification -a drc -b klayout
aicdo stage run ota5 verification -a lvs -p netlist_path=<run dir>/netlist_lvs.sp -b klayout
```

LVS needs `netlist_lvs.sp` (transistors as `M` cards; the IHP LVS deck does not read `X`
transistors). **A cell draws the netlist's finger width or the create fails.** The drawn W is
measured as the channel (gate over Activ, per finger), which is what the extractor reads, not
the Activ bbox: a finger below the contact size (0.3u) has Activ widened to 0.3u while the channel
stays at W. The PCell takes the total W and divides it by `ng`; above its maximum finger width
(`<pcell>_maxW` in the PDK's `sg13g2_tech.json`: 10u for `nmos`/`pmos`/HV) or below its minimum
it silently falls back to the minimum width (`WARNING: wrong width: using minimum width` in the
KLayout log; xm0b of the pilot, 43.2u over `ng=4` = 10.8u per finger, was drawn as 0.15u fingers,
Activ 0.3u, so the engine saw W=1.2u and the extractor 0.6u). A drawn W that differs by at most
10 nm per finger (the PCell's grid snap) or 1% of W is a grid-snap difference: creation warns per
device (8.6u over 18 fingers draws 8.55u). Anything larger is an error naming the device, the
netlist W, the drawn W and the PCell's maximum finger width, with the `ng` to raise to
(`raise ng to at least 5`); the cell option `accept_w_mismatch=true` (GUI: "Accept a materially
different drawn W") draws what the PCell draws and only warns. The third way out, for a finger
above the maximum, is the cell option `raise_ng_to_fit=true` (GUI: "Raise the finger count to fit
the PCell's maximum finger width", default off): such a device is drawn with the smallest
`ng' > ng` whose finger `W/ng'` is within the PCell's maximum finger width (total W and L
unchanged; `ng' * m` must stay within the PCell's `*_maxNG`, 100, else the create fails naming the
device). One `warning:` per device gives the netlist `ng` and finger width and the drawn ones
(`ng=4 (10.8u per finger) ... ng=5 (8.64u per finger)`); `netlist_lvs.sp` and `netlist.sp` carry
the drawn `ng'`, and the changes are returned machine-readably as `finger_changes.json` (also the
`finger_changes` metadata of that artifact): `{device, netlist_ng, drawn_ng, w_total_um,
w_finger_netlist_um, w_finger_drawn_um}` per device, for a harness to record. For a grid-snap difference, `netlist_lvs.sp`
keeps the netlist W and LVS reports the mismatch; the cell option `lvs_drawn_w=true` (GUI:
"LVS uses the drawn W" under the IHP PCells generator) writes the drawn W instead so LVS
matches the layout as drawn. The same holds for the gate length: a PCell clamps L to its
minimum (a netlist `l=0.04u` on `sg13_lv_nmos` is drawn at 0.13u) or snaps it to its grid, the
drawn L is read from the poly width of the generated PCell, cell creation warns per device
(`netlist L=40 nm, the PCell draws L=130 nm ...`), and the cell option `lvs_drawn_l=true`
(GUI: "LVS uses the drawn L") writes the drawn L into `netlist_lvs.sp`; off, LVS reports the L
mismatch. The finger count is read from the drawn poly too: the IHP `nmos` / `pmos` (and HV)
PCells cap `ng` at 100 (`*_maxNG` in the PDK's tech JSON) and draw that many fingers at the
requested total W (`ng=104` is drawn as 100 fingers, 101 diffusion strips), so the cell is built
from the drawn gates, and creation warns per device (`the netlist asks for 104 fingers, the PCell
draws 100 ...`). LVS compares the total W, not the finger count, so it is unaffected; an
inconsistent drawing (strips other than gates + 1) is still an error. Each device cell is
checked for spacing violations of the tech's routing layers (the LEF spacing, e.g. M1.b 0.18u)
right after it is generated, before placement; a violation is a warning naming the cell, layer
and location. The drain strap, below the fingers, keeps the spacing from the lowest source strip
(narrow fingers have strips that reach below the poly: the 0.15u finger cell had a 0.145u gap
between the strap and the middle source strip) and the gate pad keeps it from the strap. Only the circuit's ports are labelled (`label_ports_only`, as for sky130A), each once with its
net name, on the topmost metal the net's routing has (datatype 25; a net without routing falls
back to its first pin strip). The cell is then usable as an abstract block of another tool: a label
on the Metal1 pin strip under the cell's own Metal2-4 routing leaves a router of the enclosing
layout without access (AICL left `vss` unrouted), and labelled internal nets (`n1`, `tail`) become
extra pins. Every device has its own bulk tap, wired to the bulk net, so no tap option is needed.

## Sizing sidecar (`sizing`)

The cell option `sizing=<path>` fixes the cell structure per device from an AICDO JSON sidecar;
`sizing_partial=true` lets devices without an entry keep the automatic structure (default: every
transistor, resistor and capacitor needs an entry). W, L, resistor w / l and capacitor plate area
never change and the netlist is not rewritten. Without the option nothing changes (same cells,
same files; checked byte for byte against the unsized create).

```json
{"schema": "aicdo.sizing/1",
 "devices": {"XI22.XM5": {"kind": "mos", "fingers": 3, "finger_width_um": 1.6},
             "XR47": {"kind": "res", "segments": 8},
             "XC4": {"kind": "cap", "matrix": [2, 1]}},
 "source": {"free-form provenance": "copied into the record"}}
```

Keys are the flat device names (after subcircuit expansion, `XI22.XM5`), matched case-insensitively.
Errors name the devices: a sidecar device the circuit lacks, a transistor / resistor / capacitor
the sidecar lacks (without `sizing_partial`), a kind mismatch, and any entry for a device with
`m > 1` (a resistor / capacitor with `m > 1` is `<name>_m<k>` copies).

- `mos`: `ng = fingers`; `|fingers * finger_width - W| <= 10 nm * fingers`. The PCell's grid
  and `ng` limit are handled as before (parallel PCell instances). Block name `..._ng<fingers>`.
- `res` (rppd, rsil): `segments = n` series bodies instead of the automatic rule, near-equal on
  summing exactly to l, longer first: when l is on the 10 nm grid the split is `q` or `q + 10 nm`
  (40 um in 3 = 13.34 + 13.33 + 13.33, as the campaign was drawn); when l is on the 5 nm grid only,
  it is `q` or `q + 5 nm` (1.925 um in 2 = 0.965 + 0.960); l must be a multiple of 5 nm. The
  rppd / rsil / rhigh PCells draw any 5 nm length below 90 um exactly (probed in KLayout 0.30). rppd draws a body of 90 um or more only in whole um, so a split
  whose near-equal segments are 90 um or more and off the whole um has no such drawing and is an
  error, never a different split. A segment above the PCell maximum, or
  `segments=1` where the PCell cannot draw l exactly, is an error. Block name `..._s<n>`.
- `cap` (cmim): `matrix = [rows, cols]` unit PCells of `w / cols` x `l / rows` on the 10 nm
  grid (PCell minimum 1.14 um); a total plate area more than 0.5 % off is an error. Units are
  spaced by MIM.b (0.6 um) and by the TopMetal1 spacing of the tech between the top plates; the
  Metal5 bottom plates are one rectangle (MINUS), TopMetal1 straps join the top plates, one PLUS
  pad on Metal5 via TopVia1 as for a single capacitor. `[1, 1]` is today's cell. Block name
  `..._a<rows>x<cols>`.

`sizing_applied.json` (artifact `what="sizing_applied"`) records the sidecar's sha256 and
`source` and, per device, the requested and drawn structure measured on the drawn geometry:
MOS fingers, finger width and PCell instances; resistor segment lengths (nm), their sum and l;
capacitor matrix, unit w / l, requested and drawn area and the relative difference. The message
`sizing: N device(s) sized from <path> (sha256 <12 hex>)` is added.

LVS (KLayout, IHP deck): the extractor merges fingers (one device, total W) and series resistor
bodies (one resistor, summed l), so the input netlist matches for those. A capacitor matrix is
extracted as `m = rows * cols` parallel units `w=<unit w> l=<unit l>`, not as one `w x l`
capacitor, so the untouched input netlist does NOT match; `netlist_lvs.sp` carries the unit w / l
and `m` for it, and the drawn `ng` for transistors, and matches.

## Routing constraints (net width, layer range, symmetry)

The constraints are the generic ones of the IR, so any router plugin can honour them; `maze`
is the reference implementation. They come from `Constraints` (`aicdo.ir.cellspec`: the route
request's `constraints`, else the ones saved with the problem, i.e. the design's):

| constraint | `Constraints` field | in the `RoutingProblem` |
|---|---|---|
| wire width, layer range of a net | `net_constraints=[NetConstraint(net, width_um, min_layer, max_layer)]` | `RoutingNet.width` (dbu, rounded up to twice the grid), `min_layer`, `max_layer` |
| matched net pair | `symmetric_nets=[SymmetricNets(net_a, net_b)]` | `RoutingNet.symmetric_with` (both ways) |
| a net that must mirror itself (tail, shared bias, supplies of a symmetric stage) | `self_symmetric_nets=[net, ...]` | `RoutingNet.self_symmetric` |
| symmetry axis | `symmetry_pairs` plus the placement | `RoutingProblem.symmetry_axis` (vertical `x = position`, from the placed boxes of the pairs whose orientations are mirrored; pairs that disagree are in `notes`) |

`RoutingProblem.notes` carries what could not even be stated (a constraint on a net the netlist
does not have, a pair not placed mirrored, a width rounded to the grid); the native engine
prints them as `note: ...` messages. The tech carries the width-dependent spacing of the LEF
(`RoutingLayer.spacing_table`, `spacing_for(width)`; IHP Metal2..5: 0.24 um from 0.39 um wide,
0.60 um from 10 um wide), `max_width` and `min_cut_width` (IHP: two cuts from 1.4 um).

How `maze` honours them; a constraint it cannot honour is reported per net, never dropped:

- **Width.** The net is drawn that wide on every layer. Its neighbours keep the layer's
  spacing for that width (wide-metal rule M*.e / M*.f), and a narrow net next to a wide
  *pin shape* keeps the wide-shape spacing. A width at the layer maximum or above is reported
  (`unrouted <net>: constraint not honoured: width ...`). A width at the minimum-cut width gets
  two cuts side by side on every via between routing layers; vias landing on a pin have one cut
  (a message says so).
- **Layer range.** Wire segments stay on `min_layer..max_layer`; a via stack may pass through a
  layer outside the range (to land on a Metal1 pin). An unknown layer name, a range above the
  routed layers (`options.layers`), below Metal2 or empty leaves the net unrouted with the reason
  (`unrouted <net>: constraint not honoured: min_layer Metal5 is above the routed layers ...`).
- **Symmetry** (`options.symmetry`, default on). When the problem has a vertical axis, the mesh
  is mirror-symmetric about it. A pair: one net is routed on its side, every path is checked free
  for the net *and* its mirror image and committed with it, so the two routes are exact mirror
  images; pins are matched by mirrored access points, not by name. A self-symmetric net is routed
  on the left half (plus the axis; with no mesh line on the axis a wire step joins the mirrored
  nodes next to it) and mirrored. The result is checked numerically on the emitted geometry
  (`symmetry A/B: mirrored exactly (n shapes)`, metrics `symmetric_pairs`,
  `self_symmetric_nets`). When it is impossible (no axis, horizontal axis, pins that do not
  mirror, blocked, `options.symmetry=false`) the nets are routed independently and
  `symmetry A/B: not honoured, routed independently: <reason>` says why (a pair that fails
  during routing falls back the same way).
- **Same-net cuts.** Two vias of one net on one cut layer are never closer than the cut pitch
  (cut plus cut spacing, 0.41 um on IHP): this removes the same-net Metal2 notch that two
  parallel Via2 stubs 0.35 um apart used to leave (the HV OTA with `rows`, M2.b 4 + V2.b 1).

Set them on the design's constraints (`net_constraints`, `symmetric_nets`,
`self_symmetric_nets`, next to `symmetry_pairs`); the route stage passes them to the request.
The stage form shows a constraint only with a plugin that declares it (class attribute
`constraints`, see [plugins.md](../plugins.md)): `maze` declares these three, `rows` the symmetry
pairs and matching groups, `anneal` the symmetry pairs. The cell generator declares none. The
request fields `dump_problem` and `load_solution` are marked `x-feature` in the op and shown
only for a backend that declares the features, as native does.
`dump_problem` writes all of it into `routing_problem.json` (per-net fields, `symmetry_axis`,
`notes`), so an external router sees the same constraints; `load_solution` takes a `Routing` as
before and still reports the problem's notes.

Measured (`tests/integration/test_native_constraints.py`, KLayout 0.30.12, IHP, density off; DRC on the
default and the maximal deck, LVS):

| case | wire (um) | DRC | LVS |
|---|---|---|---|
| ota5, `rows`, `vdd`/`vss` 0.6 um | 36.5 | 0 / 0 | match |
| ota5, `anneal`, `vdd`/`vss` 0.4 um (`layers=4`) | 30.2 | 0 / 0 | match |
| ota5, `rows`, `vss` 1.5 um (two cuts per via) | 36.0 | 0 / 0 | match |
| ota5, `rows`, `out` max Metal3, `tail` min Metal3 | 38.2 | 0 / 0 | match |
| symmetric OTA (M1/M2, M3/M4, M5A/M5B), `outp`/`outn` mirrored, `tail`, `vb`, `vbn`, `vdd`, `vss` self-symmetric | 41.6 | 0 / 0 | match |
| ota5 `n1`/`out` + `tail` symmetric (cannot mirror: reported) | 38.6 | 0 / 0 | match |

## Results on ota5 (5T OTA, IHP SG13G2)

Real runs (`tests/integration/test_native.py`, KLayout 0.30.12, IHP deck, density off):

| placer + router | DRC violations | LVS | unrouted | wire (um) | vias |
|---|---|---|---|---|---|
| rows + maze | 0 | match | 0 | 37.8 | 28 |
| anneal + maze | 0 | match | 0 | 25.4 | 29 |
| rows + `magical.anaroute` | 0 | match | 0 | 28.4 | 8 |

## Results on the device cases (IHP SG13G2)

`tests/integration/test_native_devices.py`: every case through create, place (`rows` and
`anneal`), route (`maze`), KLayout DRC on the `default` and the `maximal` decks, and LVS
(KLayout 0.30.12, density off). Cases: single HV NMOS / PMOS, an HV 5T OTA, an `m=3` NMOS, an OTA
with `m=2` / `m=4`, a single MIM cap, MIM `m=2`, a single `rppd`, `rsil` `m=3`, an RC pair and an
RC / MIM filter (`rppd` + 3x `rsil` + `cap_cmim` + 2x `cap_cmim`).

| result | cases |
|---|---|
| 0 unrouted, DRC 0 on both decks, LVS match | all of them, `rows` and `anneal` |

LVS is checked both ways: the same layout against a netlist with another `m` (or another
resistor length) does not match. Sky130 `m` / `mult` OTA (`sky_m`): DRC 0, LVS match with
`rows` and `anneal`.

## Device library

`layout.create_from_netlist` also writes `device_lib.json` (see "Device library" in
[../architecture.md](../architecture.md)) and `devices_pins.gds` (the device cells with a label per
pin shape; the plain `devices.gds` stays unlabelled so routed GDS files carry only top-level
labels). `layout.place` accepts a library of another backend (MAGICAL): it is copied into
`<design>/native/` first and placed there; a library the native engine made itself is used in place.

## Placement handoff

`layout.place` writes `placement.json` with a `source` block (backend `native`, one entry per
device, box sizes) and returns it as an artifact of kind `placement`.

`layout.route` with `placement_path` (stage param `placement_from=<job id | current>`) routes a
placement made by another backend (AICL, ALIGN, a plugin) on IHP:

1. native builds its own PCell devices for the netlist (as `create`; into `<job run dir>/native/`
   unless the layout already is a native run), so the result is a native layout;
2. `ir.handoff.apply_to_problem` takes the per-device positions (scaled by the DBUs), changes an
   orientation the block does not allow to R0, and lists the overlapping pairs (native PCells are
   not the other generator's cells; `metrics.handoff_overlaps`);
3. the usual legalisation pushes overlaps apart (`metrics.handoff_moves`), then the router runs.

Groups: a device the source placed inside a group it could not resolve (an ALIGN primitive) is
refused, naming the devices, unless `options.group_policy=estimate` spreads the members over the
group's box in listed order. AICL groups are resolved (`split`), so they need nothing.

```
aicdo stage run ota5 routing -b native -p placement_from=current -p router=maze
aicdo stage run ota5 routing -b native -p placement_from=00007-ab12cd -p options.group_policy=estimate
```

Live on ota5 (IHP, KLayout 0.30.12 default deck, density off): AICL RCA placement -> native maze:
0 unrouted, LVS match, DRC 5 (M2.b 4, V2.b 1: spacing where the tight AICL positions squeeze the
tracks; rows/anneal + maze give 0). ALIGN placement (quantize) -> native maze with
`group_policy=estimate`: 0 unrouted, DRC 0, LVS match (area 195 um2, the estimate spreads the
pairs).

## SKY130A

The native engine runs on `sky130A` too (design PDK `sky130A`, `pdk_root` may be the directory
that holds both PDKs, see [../pdks.md](../pdks.md)). The sky130 PCells need `gdsfactory`, so
`scripts_sky130.py` generates the MOS devices from the design rules instead: multi-finger
`sky130_fd_pr__nfet_01v8` / `pfet_01v8` (`nf`, plain-micrometre `w` / `l`; SI values are
accepted), with `licon` columns of 0.17 um at pitch 0.34 um, `li1` strips and buses for source
and drain, a poly bar with `licon` + `npc` + `li1` pad for the gate, `ptap` / `ntap` on the left
(tied to the source when the bulk is), `nsdm` / `psdm`, and the PMOS `nwell` (0.64 um margin in
the abstract so two wells are 1.27 um apart). The pins are `li1` shapes; the first routing layer
of the `Tech` is `li1`, so `maze` reaches them through `mcon` and routes on `met1`..`met3`.

- Via pads follow the tech LEF (`lef_pads`): side / end-of-line enclosure, and the minimum area
  (`AREA`) by lengthening the pad; the pads of one net are merged with the wire and notches
  narrower than the spacing are closed (`close_spacing`, same net only).
- Only the circuit's ports are labelled (`li1` label datatype 5; on the topmost routed metal of the
  net, as for IHP): the KLayout LVS compares the pin count.
- `netlist_lvs.sp` keeps the `X` transistor calls and writes `w` / `l` in metres: the KLayout
  deck reads them with `convert_subckts`, Netgen needs the `X` form too.
- Devices: MOS only (`nf * m * mult` fingers, see "Multiplicity"). Resistors, capacitors and the
  1.8 V-only `g5v0d10v5` (HV) devices are rejected with a message naming the device: the open
  PDK's resistor / MIM cells are gdsfactory PCells like the MOS ones and would need their own
  design-rule generators (not straightforward, so not done).

Measured on the sky130 ota5 (`tests/integration/test_sky130.py`): `rows` + `maze` wire 44.0 um,
28 vias, `anneal` + `maze` 36.2 um, 33 vias; both 0 violations and an LVS match with KLayout,
Magic DRC 0 and Netgen match.

## Abstract blocks

`layout.create_from_netlist` accepts `abstracts` (the design's Abstracts, `from_design` resolved to
files by the stage, or `gds_path` + `netlist_path`), and declares the `abstracts` feature, so a
hierarchical circuit can be built with open tools only: a top whose subcircuit (`inv`) is a layout
made elsewhere (BAG's `inv_analog`, a native design, any GDS with pin labels). Each `X` instance
whose subckt is an abstract becomes an instance of that block; the top's own devices are drawn as
usual and placed, with the blocks, by the same placers and routers (`rows`, `anneal`, `maze`).

How a block is read (`backends/native/abstracts.py`, tool-free, no KLayout):

- the GDS cell is flattened and written as one cell `abs_<subckt>` of `devices.gds`, its lower-left
  corner moved to the origin plus a halo (`options.abstract_halo`, um; default half the PDK's `well_spacing_um`: ihp-sg13g2
  0.62 -> 0.31, sky130A 1.27 -> 0.635, so abutting blocks obey it; a PDK with none gets half its
  largest routing spacing and a warning);
- pins are the labels on routing layers at the tech's label datatype (datatype 25 on IHP, what BAG
  and native write), each on the shape(s) of its layer that hold the label (pin purpose first, else
  drawing). The subcircuit's ports name them; `AbstractBlock.ports` maps a port to a differently
  spelled label. Extra labels are ignored (with a warning; their metal is an obstruction);
- every other shape on a routing layer is an obstruction for the router (`maze`); the box is the
  bounding box of the drawn shapes plus the halo;
- the subcircuit comes from `netlist_path` (CDL or SPICE; the abstract's own file wins) or, when no
  file is given, from the top netlist. The instance's nodes follow its port order.

Errors are explicit, each naming the abstract or instance: GDS or netlist file or cell missing,
a port with no pin label in the GDS, a port map naming a non-port, a GDS in another database unit
than the PDK (another PDK or process: it is not rescaled), a subcircuit not defined, an instance
whose node count differs from the subcircuit's ports, an abstract declared twice, and an `X`
instance of a subcircuit that is neither a native device nor an abstract (the engine does not
expand subcircuits; the message says whether the netlist defines it). A declared abstract with no
instance, and `substrate_nodes` (not used: LVS is flat), give a `warning:`.

A run with abstracts has **no device library** (the message says so): `problem.json` and
`devices.gds` carry everything place and route need (`layout.place` / `layout.route` take no
`abstracts`; the blocks are in the problem). `netlist_lvs.sp` is the **flat expansion** of the
circuit (the abstracts' netlists inlined, transistors as `M` cards), and the LVS stage compares
against it when the run has no library. LVS of a hierarchical netlist you give yourself also works
(KLayout's deck flattens the schematic; the subcircuits must be in that file).

Supplies: the abstract's VDD/VSS pins are routed like any other pin. A block whose supply pins sit
on Metal2 rails (BAG) is reached directly; the BAG cells' shared tap column keeps the rails clean.

Verified (`tests/integration/test_native_abstracts.py`, IHP, KLayout, density off): a buffer of four
BAG `inv_analog` instances (block 6.74 x 4.755 um with the halo; the cell is 6.12 x 4.135 um):
`rows` + `maze` and `anneal` + `maze` both 0 unrouted, DRC 0, strict LVS match (8 transistors).

Known limits: a native-built cell used as an abstract exposes its supplies and signals on Metal1
strips under its own Metal2-4 routing, which `maze` often cannot reach (a single-inverter cell:
`vss` has no access point; a two-finger-per-device cell: `vdd` or the next stage's `in` unrouted).
Those are router access limits, reported rather than worked around. Placement is by the block's
box, so blocks keep at least twice the halo between them.

## Limits

- One level of hierarchy: devices, plus abstract blocks (made elsewhere); the engine does not
  expand subcircuits of the netlist.
- No guard rings, dummies or well sharing between devices; every PMOS has its own NWell.
- The maze router uses a mesh of tracks (fillers at 0.44 um plus a track through each pin) and
  has no timing awareness. Widths, layer ranges and vertical-axis symmetry are honoured (see
  "Routing constraints"); a horizontal axis, via arrays on pin landings of wide nets and
  current-density limits are not.
- DRC cleanliness is verified on ota5 and small test cases, not guaranteed for any netlist: the
  density rules are off in the KLayout backend, and antenna rules are not tried (wide-metal spacing is: see "Routing constraints").
