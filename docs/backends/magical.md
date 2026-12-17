# MAGICAL backend

Netlist-driven analog layout (placement and routing) with MAGICAL, through its Python API.
MAGICAL ships only a mock 40 nm-like PDK (`examples/mockPDK`), so every result of its own flow is
**mock PDK, not manufacturable**; on IHP SG13G2 the placer and router run on the native engine's real
devices instead (see [IHP SG13G2](#ihp-sg13g2)); the messages of every op say so (`ir/modelmap.py`: `MAGICAL_MOCK`,
`mock_message`). It has no DRC/LVS; `layout.check` returns the router's own metrics.

Domains: generator, layout, netlist. Ops: `generator.generate`, `generator.list_templates`,
`netlist.analyze`, `layout.create_from_netlist`, `layout.place`, `layout.route`, `layout.check`.

## Install

`scripts/memcap bash scripts/magical/install.sh [PREFIX] [--force]` (never `source` it, which would close your terminal) builds the whole install (default prefix
`~/Workspace/tools/magical`, build dir `PREFIX-build`); steps, prerequisites and settings are in
[../install.md](../install.md#magical). The backend expects `settings.magical_home` to hold
`run_magical.sh`, `venv/bin/python` (Python 3.8) and `src/` (the MAGICAL checkout, with
`src/examples/mockPDK`). `run_magical.sh flow.json` is the one-shot flow (`mkdir -p gds`,
`Magical.py`); `run_magical.sh script.py args...` runs a script in the 3.8 venv with
`flow/python` on `PYTHONPATH`. aicdo's driver and plugin host go through it.

Source patches (`scripts/magical/patches/`, applied by the installer) that the 2019-era code needs
with GCC 11 / CMake 4 / Boost:

- `magical_flow-cxx-abi.patch`, `ideaplaceex-cxx-abi.patch`, `constgen-build-and-selfsym.patch`,
  `anaroute-cmake.patch`: `CMAKE_CXX_ABI` default `0` -> `1` (the conda libraries use the new
  `std::string` ABI; Limbo is built with `-DCMAKE_CXX_ABI=1` on the command line instead).
- `anaroute-cmake.patch`: also `pybind11_add_module(... NO_EXTRAS ...)`, `-O1 -g` instead of `-O3`,
  and Boost 1.74 headers first on the include path (`$BOOST174_DIR`, set by the installer):
  Boost.Geometry of newer Boost does not compile with anaroute.
- `anaroute-using-namespace.patch`: `using namespace std;` moved below the includes (Boost.Geometry's
  `set<0>` clashes with `std::set` otherwise).
- `constgen-build-and-selfsym.patch`: `SymDetect::addSelfSym` ran a range-for over `dfsVstPair`
  while `selfSymSrch` appends to it (invalidated iterators, a segfault with GCC 11); it is now an
  index loop over the original pairs. Compiled with `-O2` instead of `-Ofast -fprofile-use`, and
  `NO_EXTRAS` for pybind11.
- Limbo's solver and algorithm headers are copied by hand (header-only, not installed with those
  targets off). wnlib (no longer hosted at its old URL) is not needed: IdeaPlaceEx builds with it
  disabled.

## One-shot: `generator.generate`

Unchanged: stage the netlist (or an example template: `ota1`, `ota2`, `ota3`, `comp`, `adc1`,
`adc2`) and run `Magical.py` in the job's run dir. Returns `<top>.route.gds` (and the placement GDS).

## Staged flow: devices, analyze, place, replayed route, check

All staged ops run `src/aicdo/backends/magical/driver.py` under MAGICAL's py3.8 through
`run_magical.sh driver.py MODE request.json result.json` (a JSON file in, a JSON file out; the
driver imports nothing from AICDO). The run directory is the layout:

| Op | Driver mode | Result |
|---|---|---|
| `netlist.analyze` | `analyze`: `Flow.generateConstraints` (ConstGen / S3DET) | `Constraints` from `<top>.sym` (symmetric instance pairs; the `<cell>_` prefix is removed) |
| `layout.create_from_netlist` | `devices`: constraints, then `Flow.setup` per circuit (`Device_generator`, flipped for the right half of each pair) | `LayoutRef(kind="magical_run", run_dir, cell)` and the device GDS in `gds/` |
| `layout.place` | `place`: `Flow.implCktLayout` (IdeaPlaceEx via `Placer`/`PnR.placeOnly`, no route) | the same ref with `preview_path` = `<top>.place.gds`; metrics `hpwl_um`, `width_um`, `height_um`, `area_um2`, runtimes |
| `layout.route` | `route`: replay `route_state.json`, `solve`, `writeLayoutGds` | `LayoutRef(kind="gds", path=<top>.route.gds)`; metrics `wire_length_um`, `sym_wire_length_um`, `via_count`, `wire_area_um2`, `avg_degree_symmetry` |
| `layout.check` | `check`: the router metrics of the last route (`route_metrics.json`) | message with the numbers; `violations` is `None` (no DRC) |

- **Run dir:** `<project>/.aicdo/designs/<name>/magical/` when the design exists, else
  `<job run dir>/magical/`; `out_dir` overrides it. Create wipes it. It holds `<name>.sp` (MAGICAL
  spectre netlist, IHP device names mapped to `nch`/`pch`/`nf` by `modelmap.map_netlist(IHP,
  MAGICAL_MOCK)`), `flow.json`, `<top>.sym`/`.symnet`, `aicdo_magical_run.json`, the driver
  requests/results and logs, `gds/`, and after place `route_state.json`.
- **Constraints:** given at create (or at place; they rewrite `.sym`/`.symnet`) they are used as
  the symmetry pairs; without them MAGICAL's own detection runs. The placer `ideaplace` declares
  the symmetry pairs (`constraint_fields`), and the plugin `magical.ideaplace` the symmetry pairs
  and the self-symmetric devices (class attribute `constraints`), so Placing > Parameters shows
  their editors. The router and the cell generators declare none.
- **Replayed routing.** MAGICAL's in-memory state cannot be pickled. `place` runs the unmodified
  `PnR.runRoute` with `anaroutePy.AnaroutePy` replaced by a recording wrapper whose `solve` raises
  a stop exception; all calls before it (`parseLef`, `parseGds`, `addPin`, `addShape2Pin`,
  `addNet`, `setGridStep`, `addIOPort`, ...) are saved as JSON (argument types are kept: the
  int/str overloads of `addShape2Pin`/`addPin2Net` matter). `route`, in a new process, replays them
  on a fresh `AnaroutePy`, then does what `runRoute` does after the router is configured:
  `solve(False)`, `evaluate()`, `writeLayoutGds(place.gds, route.gds, True)`, `writeDumb`. Order
  was checked against `PnR.runRoute`; the placement GDS is the one `Placer.updatePlacementResult`
  rewrites (as in `PnR.routeOnly`).
- **Hierarchical designs:** the parent's `place.gds` embeds its children as they are when
  `updatePlacementResult` runs. In the one-shot flow they are routed by then; in the staged flow
  they are not. The place message warns about this; flat cells (all of the tested ones) are exact.
- **Router metrics** come from the `computeTotal*` methods of `AnaroutePy` (router units are half
  nanometres, `LEF DATABASE MICRONS 2000`); `evaluate()` itself only prints.

### Measured: ota5 (5 transistor OTA, symmetry pairs M1/M2 and M3/M4)

`tests/integration/test_magical.py::test_staged_flow_matches_oneshot`: devices 2.0 s, place 0.7 s,
replayed route 0.1 s. The replayed route gives wire length 30.600 um and 0 vias, the same as the
one-shot flow (`driver.py oneshot`, `Flow.run` with a metric-collecting router), and the routed GDS
records are identical (time stamps aside).

## Plugins: `magical.ideaplace`, `magical.ideaplace_hier`, `magical.anaroute`

Placer and router adapters for the plugin framework (`docs/plugins.md`), registered as entry
points of `aicdo.placers` / `aicdo.routers` (`backends/magical/plugins.py`). Without MAGICAL
installed they are listed with the error "MAGICAL is not installed at ...".

They run out of process: `plugin_host.py` is a py3.8 host that speaks the worker JSON-RPC
(`describe`, `run`, `shutdown`, `log`/`progress` notifications) on the plain JSON of the IR, started
by `WorkerClient(command=[run_magical.sh, plugin_host.py, --name ...])` (the step-1 host needs
py>=3.11 and AICDO). Its stdout fd is moved aside so MAGICAL's C++ prints cannot corrupt the
protocol.

- **`magical.ideaplace`** (`PlacementProblem` -> `Placement`): blocks become IdeaPlaceEx cells
  (`allocateCell`, `addCellShape`, `allocatePin` + `addPinShape` with the first shape of each pin),
  nets become nets (power/ground nets weight 0, marked VDD/VSS), symmetry goes in through
  `.sym`/`.symnet` files written as MAGICAL's own flow does (`S3DET.py`): `.sym` holds one `a b` line
  per `symmetry_pairs` entry and one single-name line per `Constraints.self_symmetric` instance (a
  self-symmetric cell on the axis), no other instances; `.symnet` holds net pairs by MAGICAL's symNet
  rule (two non-supply nets with the same number of instances, each instance on one having its
  symmetric partner on the other; each net in one pair) and no self-symmetric nets. Then
  `solve(grid)` (grid 200 nm, MAGICAL's own value on this tech). The right half of a pair gets its
  pins mirrored and comes back as `MY` (MAGICAL regenerates that device flipped). The result is
  anchored at (0, 0). Options: `grid_step_nm`, `threads`, `simple_tech_file`.
  Cell shapes are grown outward to multiples of the grid (IdeaPlaceEx warns "is not of multiples
  of grid step" on any other size): a left cell grows on its right/top, a mirrored (`MY`) cell on
  its left/top so the pair stays mirror-symmetric; pins keep their place inside the grown cell and
  the host adds the padding back, so positions are in the blocks' own coordinates and the real
  blocks (never larger than their cells) cannot overlap. A self-symmetric cell (in `self_symmetric`
  or a group's `self_symmetric`) is centred instead: its x grid padding is split equally (`ox = halo +
  pad // 2`) and its pins shift by the same `ox`, so the block's centre is the cell's centre (within
  0.5 nm for an odd padding) and IdeaPlaceEx's axis through the cell is the block's own (a plain cell
  would sit up to half a grid step left of it). Cell sizes are unchanged; only the pin boxes of
  self-symmetric cells move inside their cell. The result message reports how many cells
  were grown and by how much. **Limit: IdeaPlaceEx aborts in its global placement for more than
  100 cells** (measured 26.11.26: 100 identical cells place, 101 abort with an Eigen
  `resize` assertion or heap corruption, whatever the cell size, nets or symmetry; the grid warnings
  were not the cause). The pilot `magical_ota2_ihp` (35 MOS, 8 caps, 6 resistors with `m` up to 22,
  109 cells with each `m` copy a cell) hits it. The adapter turns the abort into a `PluginWorkerError`
  that names the cell count, the limit, the assertion line and the last IdeaPlaceEx log lines.
  Not patched (tool bug, MAGICAL is not maintained); fewer cells (grouping `m` copies into one
  block) is the way around it.
- **`magical.ideaplace_hier`** (`backends/magical/hier.py`, same IdeaPlace host): hierarchical placement
  for problems above the 100-cell limit, as MAGICAL's own flow places its ADC examples (sub-circuits
  first, then the system level). Option `groups` (instance -> group name; a dict, a JSON string or the
  path of a JSON file, because stage options hold scalars only) plus the IdeaPlace options; instances
  not in `groups` are top-level leaves. Steps:
  1. Option `group_subckt` (group -> source subckt, same forms as `groups`) says which groups are
     instances of the same subckt. MAGICAL lays a sub-circuit out once and instantiates it, so only the
     first group of each subckt (sorted group name) is placed; every other instance of it gets the same
     relative positions and orientations, members matched on the path suffix (`XMxi20__xm7` <->
     `XMxi22__xm7`). It is an error when the member sets, a corresponding member's block (size, pins) or
     the in-group symmetry constraints differ. Each group placed alone: its instances, the nets restricted to their pins (a net with pins on
     one instance only is kept), the flat symmetry pairs with both members in the group and the flat
     self-symmetric members. A group above 100 cells is an error; a one-instance group is not placed
     (origin).
  2. A group becomes a block: the bbox of its sub-placement (corner moved to (0, 0)). Pins: one block
     pin per (member instance, member pin) named `<inst>/<pin>`, for every member pin on a net that also
     touches something outside the group, with the member pin's first shape in block coordinates (the
     host uses the first shape only, so merging per net would lose the pin position).
  3. Top problem: the blocks plus the leaf instances; nets = the flat nets mapped onto blocks and
     leaves (a net inside one group stays in that group's problem). **Top rule (fixed):** a block pair
     (G1, G2) when at least one flat pair has one member in G1 and the other in G2 (the left block is
     the group of the first such pair's `a`; the cross-pair counts are reported; a group cross-paired
     with more than one other group is an error); leaf pairs = flat pairs between two leaves; a flat
     pair between a leaf and a group member is dropped at the top (counted and reported); top
     self-symmetric = the flat self-symmetric leaves + every group in no block pair that has at least
     one flat self-symmetric device. Flat pairs inside one group are kept in that group's problem.
  4. The top is placed with the host; the right block of a pair comes back `MY` as for any pair.
     IdeaPlaceEx asserts equal x length for the two cells of a pair, so both blocks of a block pair get
     the wider of the two widths (0 when both reuse one sub-placement; padding on the right of the narrower block's own frame; reported).
  5. Flatten: member position = block position + sub-placement position, the block's mirror applied
     (`x' = block width - x - instance width` for `MY`, orientation R0 <-> MY), over all flat instances;
     the native backend then legalizes as usual.
  The result's `symmetry` holds the top axis and only what holds by construction: the leaf pairs, the
  self-symmetric leaves and the cross-group flat pairs of a block pair whose groups share one
  sub-placement and whose members are the same device of the subckt (the right block is the exact mirror
  of the left one); no net pairs. Pairs inside a group are symmetric about the group's own axis only.
  Cross-group pairs of block-pair groups that do not share a sub-placement are not guaranteed;
  `symmetry_error` of the metrics (flat constraints) shows what is left. The report names, per subckt,
  the placed group and the groups reusing it. Messages: group cell counts, top cell
  count, block pairs, dropped pairs, padding, runtimes. Tests: `tests/unit/test_magical_hier.py`,
  `tests/integration/test_magical_plugins.py` (124 cells).
- **`magical.anaroute`** (`RoutingProblem` -> `Routing`): on the mock tech it writes a LEF (PO and CO layers first,
  because Anaroute treats LEF layer 0 specially; routing and cut layers; default vias; VIARULE
  GENERATE rules, from which Anaroute builds multi-cut vias) and a techfile (with the `OD` entry its
  GDS reader looks up) from `Tech`, writes the placed pin/obstruction shapes as a GDS, then makes
  the `PnR.runRoute` calls (grid origin = lowest pin centre, symmetry axis = region centre) and
  `solve`. The routed GDS is diffed against the placed one: new shapes on routing layers become
  `Wire`s (centre line plus width), shapes on cut layers `ViaInst`s, and nets are inferred by
  touching pin shapes (Anaroute's GDS carries no net names). Power nets are routed like signals
  (Anaroute's power mode needs the power stripes MAGICAL's placer adds). Options: `grid_step_nm`,
  `symmetry_axis_nm`, `io_nets` (cell ports, `addIOPort`). Anaroute asserts instead of failing
  cleanly on some inputs; that kills the worker, which the client reports with the log tail.
- `layout.create_from_netlist` with `options.abstract=true` also writes `abstract.json` (device
  abstracts from unflipped generated devices and the top-level connectivity);
  `plugins.problem_from_abstract()` turns it into a `PlacementProblem` and `plugins.mock_tech()`
  is the matching `Tech` (M1..M7, VIA1..VIA6). That is how the integration test feeds the adapters.
- `AICDO_MAGICAL_HOME` or `settings["magical_home"]` select the install;
  `AICDO_MAGICAL_HOST_LOG` / `AICDO_MAGICAL_HOST_DUMP` keep the host's stderr / last request.

Measured on ota5 (`tests/integration/test_magical_plugins.py`): `magical.ideaplace` 0.1 s, HPWL
39.6 um, no overlaps, symmetry error 0; `magical.anaroute` 0.1 s, 18 wires, 0 vias, 22.6 um of
wire, 1 net unrouted by aicdo's geometric check (the abstract-only blockages are much sparser than
a real placed layout, so this is not a quality statement about Anaroute).

## IHP SG13G2

On a real PDK the create stage writes the neutral device library (producer `magical`, see
"Device library" in [../architecture.md](../architecture.md)); `layout.place` (IdeaPlaceEx) places a
library made by the native engine too: it is copied into `<design>/magical/`, the producer's files
stay as they were. The mock-PDK flow (`pdk=mock`) neither writes nor reads a library.

MAGICAL's own device generator, techfile and LEF are the mock PDK's, but IdeaPlaceEx and Anaroute
only see geometry, so on IHP they run on the native engine's real data
([native.md](native.md)). The path is chosen by the backend option `pdk=ihp-sg13g2`, or
automatically when the design's PDK is IHP; `pdk=mock` keeps the mock flow. Every result message
of the IHP path starts with "MAGICAL on <PDK label>: native devices, IdeaPlaceEx
placement, Anaroute routing (real PDK geometry; the mock-PDK flow was not used)"; the mock flow
keeps its "mock PDK, not manufacturable" note.

| Op | IHP path |
|---|---|
| `layout.create_from_netlist` | native: IHP PCell devices, abstracts, `problem.json`, `devices.gds`, `netlist_lvs.sp` (run dir `<design>/magical/`); ref `native`, owned by `magical` |
| `layout.place` | native `layout.place` with the `magical.ideaplace` plugin on the native `PlacementProblem` (any other `placer` is ignored with a message) |
| `layout.route` | native `layout.route` with the `magical.anaroute` plugin on the `RoutingProblem`; native writes `routed.gds` with the Metal1 pin labels; ref `gds` |
| `layout.check` | routing metrics and a pointer to `verify.drc` / `verify.lvs` (KLayout, LVS against `netlist_lvs.sp`) |

`netlist.analyze` is MAGICAL's topological symmetry detection and is the same on both paths.

**Techfile and LEF from the IHP `Tech`** (`backends/magical/ihp.py`, written by `plugin_host.py`,
golden snippets in `tests/unit/test_magical_ihp.py`):

- Metal1..Metal5 (not the TopMetal layers) and Via1..Via4; widths, spacings and track pitches
  from `sg13g2_tech.lef` (pitch 0.42 um on the horizontal, 0.48 um on the vertical layers),
  `AREA` from the deck (Metal1 0.09, Metal2..5 0.144 um2), a `SPACINGTABLE`, `ENDOFLINE` and
  `MINSTEP` entry per layer (Anaroute dereferences them).
- Cuts are 0.19 um on every Via (the LEF has no `WIDTH` for Via1; the values are the deck values
  of `native.geometry.via_geometry`). Default vias have pads long along their layer's direction:
  0.05 um endcap, 0.01 um (Metal1) / 0.005 um side enclosure; `VIARULE GENERATE` per cut layer
  for the multi-cut vias Anaroute builds (they must all stay feasible, Anaroute crashes
  on a skipped one).
- The layers below Metal1 that Anaroute needs at LEF index 0 and 1 are IHP's `GatPoly`
  (masterslice) and `Cont`; the techfile carries the real GDS numbers (Activ = `OD` 1, GatPoly 5,
  Cont 6, Metal1 8, Via1 19, Metal2 10, Via2 29, Metal3 30, Via3 49, Metal4 50, Via4 66,
  Metal5 67), so the routed GDS lands on real IHP layers.
- Routing grid 100 nm (`grid_step_nm`): Anaroute makes access points only at grid points inside a
  pin, and the IHP device pins are 0.16 um strips. Anaroute's own DRC handles the spacing.
- IdeaPlaceEx gets a `techfile.simple` generated from the same layer numbers.

**Writing the result** (`Anaroute` option `draw`): by default (`anaroute`) Anaroute's metal and
cut rectangles (everything it added to the placed GDS) travel in `Routing.shapes` and native writes
them as they are, plus the pin labels; this is the variant that is DRC clean. The `Routing` also
holds the mapped `wires` (centre line plus width, snapped to the via centres, pads and
patches dropped), `vias` (one per cluster of cuts) and the nets, inferred from the touching pin
shapes (Anaroute's GDS has no net names); `unrouted` lists nets whose pins fall into more than
one connected group of the real geometry. `draw=native` redraws the mapped wires and vias with the
native via pads instead (worse: 15 DRC violations, LVS mismatch on ota5, because the mapped
centre lines lose Anaroute's pad and patch geometry).

### Fingered devices and unreachable pins

Anaroute lands on a pin at a routing-grid point inside its Metal1 shape and needs a via pad there
(cut plus enclosure, grown by the layer spacing) that stays clear of every other pin's Metal1.
MAGICAL's default via is two cuts wide (1x2): that 0.7 um pad cannot land on a 0.3 um gate pad
sitting between the interleaved source/drain strips of a device with many fingers, and a net with
such a pin fails every retry, so Anaroute reports "failed to route the problem" for the whole cell
(a comparator with ng 4..18 devices routed 0 of 12 nets after 70 s). `pin_access_blockers`
(`plugin_host.py`) checks this up front: when a pin cannot take the `via_cuts` pad (default `[1, 2]`)
the run uses single-cut vias, and a net with a pin no pad can reach at all is not sent to Anaroute
but reported as `unrouted <net>: pin <inst>.<pin>: no via landing site ...` while the other nets
route. This happens for the native PCell with an odd finger count (ng=3): its gate pad is 25 nm from
a source strip (the PCell itself has an M1.b violation there), so no pad keeps the 180 nm. The native
`maze` router reports the same pins ("has no usable access point").

**Grid origin.** Anaroute makes access points only at grid points, so the routing-grid origin
decides which positions of a pin it can use. The default origin is the lowest pin centre
(`PnR.findOrigin`, ten grid steps below it). When that leaves pins of multi-pin nets without a via
landing site, `choose_grid_origin` (`plugin_host.py`) tries the origins within one grid period
(shifts of 10 nm steps, nearest to the default first: an even number of nm, because the router
works in half nanometres and mirrors geometry about symmetry axes of integer coordinates, and
the manufacturing grid is 5 nm) and takes the one with the fewest blocked pins, the nearest to the
default on a tie; only a strictly smaller count moves it. When the default blocks no pin the origin
and the output stay exactly as they were. Only pin access decides (the same `pin_access_blockers`
check, including the single-cut fallback), never routed wirelength or DRC results. The result
messages say "routing grid origin moved by (dx, dy) nm ... N blocked pin(s) ... -> M". Pins that no
origin helps stay reported as `unrouted <net>: pin ...: no via landing site`. Example: with the
`anneal` placer the 290 nm via pad on pin `XM4.G` is at most 175 nm from foreign Metal1 at every
point of the default grid (rule 180 nm), the pin has legal positions only between the grid points;
an origin shifted by 10 nm gives it one and net n1 routes (DRC 0, LVS match). Anaroute's own
symmetry detection (below) is not given the origin, so shifted origins only change which grid
points exist.

**Redundant via arrays.** `solve(False)` makes Anaroute detect symmetric net pairs and
self-symmetric nets itself (`DrSymmetry`: the best axis comes from pin centres, the symmetry axis
option of the host only matters with a symmetry file, which AICDO does not give). A net it takes
for self-symmetric is routed twice, the second time mirrored about the detected axis. On the
`magical.ideaplace` placement of ota5t the axis of net n1 is the centre line of one pin (x =
1650 nm) and the grid points are at 30 nm mod 100, so every mirrored point lands 40 nm beside the
original: all of n1 is drawn twice (two double-cut Via1 arrays per place, 1370/1780 and 1330/1740,
Metal1 and Metal2 pads and wires shifted by 40 nm), which gives merged cuts of 230 x 190 nm
(V1.a) and cuts 40 nm apart (V1.b). The input does not cause it. `drop_redundant_vias` cleans
the router output up: arrays (cuts that are neighbours at exactly the cut spacing) of one net and
cut layer whose cuts overlap or are closer than the cut spacing conflict; per group the array with
most cuts (then the lowest-left one) stays and the others go, one by one, only when the
connectivity of the pin and metal shapes of the net is identical without them (every shape stays
connected through metal and remaining cuts) and the arrays that stay are enclosed by the metal of
both layers (side enclosure and end cap). The net comes from the pin shapes a connected group
touches; groups with no pin or with pins of two nets, and arrays of different nets, are never
touched. A conflict that stays gets a "warning: ... arrays of net n at ... were left: reason"
message, each removal a "removed a redundant Via1 array ..." message. Metal is never removed (the
pads of a dropped array stay and count as pads of the array that stays), so `Routing.shapes`
lose only cuts; `vias` is made from the remaining cuts (the `anaroute_via_count` metric stays the
router's own count), and the doubled wires stay (they are metal, DRC clean, and the `wirelength`
metric counts both).

### Measured: ota5t on IHP (KLayout 0.30, IHP deck, density off)

`tests/integration/test_magical_ihp.py`, LVS against native's `netlist_lvs.sp`:

| flow | wire (um) | vias | unrouted | DRC | LVS |
|---|---|---|---|---|---|
| magical create + place (IdeaPlaceEx, HPWL 53.8) + route (Anaroute) | 74.5 | 10 | 0 | 0 | match |
| native `rows` + `magical.anaroute` | 28.4 | 8 | 0 | 0 | match |
| native `anneal` + `magical.anaroute` | 20.2 | 9 | 0 | 0 | match |
| native `magical.ideaplace` + `magical.anaroute` | 33.2 | 5 | 0 | 0 (6: V1.a, V1.b before the via clean-up) | match |

(`aicdo bench --designs ota5 --placers rows,anneal,myplacer,magical.ideaplace --routers maze,magical.anaroute`,
17.12.26: before and after the grid-origin choice and the via clean-up only two of the eight
cases change, `anneal` + Anaroute, 1 unrouted net and LVS mismatch -> 0 and match, and
`magical.ideaplace` + Anaroute, DRC 6 -> 0.) Over 24 more layouts (eight netlists, `rows`,
`anneal`, `magical.ideaplace`; native devices) the origin moved once (a latch with a blocked gate
pin: 1 unrouted net and LVS mismatch -> routed and LVS match, with DRC 2 -> 3, the third error an
oversize V1.a cut of the net that now routes), vias were removed in four layouts (DRC 3 -> 0,
8 -> 4, 6 -> 0, 3 -> 1), the other 19 are identical; the DRC errors left there are Anaroute's own
(M1.a width, M2.a, oversize V1.a cuts).

Anaroute takes 1-2 s. For comparison native `rows` + `maze` is 37.7 um and 30 vias, and
IdeaPlaceEx + `maze` has 1 DRC violation (V2.a).

## MAGICAL's own IHP devices (port)

Option `devices` of Cell creation: `native` (default, the IHP PCells above) or `magical` (MAGICAL's
own device generator, ported to IHP SG13G2). In the GUI it is a property of the IHP cell
algorithms ("MAGICAL devices (IHP SG13G2 port)" selects it). The Cell stage label reads
"(devices from native by default)". The default stays `native`: the routed result of the port still
has Anaroute-side DRC violations in the default deck (below), and native is the proven path.

**Fork** (`backends/magical/devgen/`, `LICENSE` BSD-3-Clause (c) 2020 UT Austin and `NOTICE` list the
MAGICAL commit, `e40e4f311dc4939da92b7713b96697076ceae970`, and every change): `Mosfet`, `basic`,
`Pin` and `glovar` of MAGICAL's `device_generation`, rewritten on integer-nm rectangles (no
`gdspy`, no MAGICAL venv: it runs in aicdo's own interpreter, written to a GDS by a small
writer) with the IHP rule set `rules.py` instead of the TSMC40-like `glovar`. The MAGICAL
construction and pin style stay: lattice-aligned source/drain Metal1 strips with Cont columns, a
horizontal Metal1 gate bar over a poly bar, source bar above and drain bar below, a guard ring
whose Metal1 is the bulk pin `B` (N+ ring in an NWell for PMOS, P+ ring for NMOS; always drawn, the
IHP LVS needs the tie). `devgen/interface.py` is the generic seam: a `DeviceGenerator` (PDK name,
supported kinds, `generate`) registered per PDK; the backend glue, the algorithm options and the
stage label look generators up and name no PDK, so another PDK is a rule module plus a
registration. The native engine's cell creation does everything around the devices (netlist,
`problem.json`, labels, preview); the library is written by `ihp_flow._record_library`, a one-place
adapter (`producer=magical`, `generator=magical`) to move onto core's library builder.

**Rules** (all in nm, from `SG13G2_os_layout_rules.pdf` Rev 0.4 and the KLayout deck): M1.a 160, M1.b
180, M1.d 0.09 um2; Cnt.a 160, Cnt.b 180, Cnt.c 70 (Activ), Cnt.d 70 (GatPoly), Cnt.e 140, Cnt.f
110; Gat.a 130, Gat.b 180, Gat.c 180, Gat.d 70; Act.a 150, Act.b 210; pSD.c 180, pSD.c1 30, pSD.d
180, pSD.d1 30, pSD.i 300, pSD.j 300; NW.c 310, NW.e 240; layers Activ 1/0, GatPoly 5/0, Cont 6/0,
Metal1 8/0, pSD 14/0, NWell 31/0 (`sg13g2.map`). The gate pitch is `l + 0.38` rounded up to the
0.34 um lattice. `w` of the netlist is the total, the finger is `w / ng` (like the PCells).
Not MAGICAL: bars 0.26 um high and 0.25 um between different nets, because Anaroute's via pad
(0.29 um, 100 nm grid) otherwise reports "no via landing site" (seen on the first try).

**More rules** (`rules.py`, every value next to its rule name; nm):

| group | values |
|---|---|
| hv MOS (PDF 5.7, 5.3-5.5) | Gat.a3 450 (NFET l), Gat.a4 400 (PFET l), Gat.b1 250, TGO.a 270, TGO.b 270, TGO.c 340, TGO.d 340, TGO.e/f 860, pSD.i1 400, pSD.j1 400, NW.c1 620 |
| rsil / rppd / rhigh (6.2-6.4, Sal 5.x) | Rsil.a / Rppd.a / Rhi.a 500 (w), Rsil.f / Rppd.e / Rhi.f 500 (l; `rhigh_minL` 960 from `sg13g2_tech.json` is the model range), Rsil.b 120 (RES to Cont), Rppd.c / Rhi.d 200 (SalBlock to Cont, min = max), Rsil.e / Rppd.d / Rhi.e 180 (EXTBlock), Rppd.b / Rhi.c 180 (pSD, nSD), Sal.c 200, Sal.a 420; layers SalBlock 28/0, EXTBlock 111/0, PolyRes 128/0, RES 24/0, nSD 7/0 |
| cmim (6.11, TV1, TM1, M5) | MIM.a 1140, MIM.f 1.3 um2, MIM.g 5625 um2, MIM.c 600 (Metal5), MIM.d 360, MIM.e 600, TV1.a/b 420, TV1.c 100, TV1.d 420, TM1.a 1640, M5.b 210 / M5.f 600; layers MIM 36/0, Vmim 129/0, TopVia1 125/0, TopMetal1 126/0, Metal5 67/0 |

**Scope** (`devgen/`: `mosfet.py`, `resistor.py`, `capacitor.py`; models in `build.MODELS`):

| device | netlist model | drawn as | pins |
|---|---|---|---|
| lv / hv MOS | `sg13_lv_nmos/pmos`, `sg13_hv_nmos/pmos` (`w`, `l`, `ng`; hv: ThickGateOx, the hv `l` minimum, wider ring clearance) | as above | D G S B (Metal1) |
| poly resistors | `rsil`, `rppd`, `rhigh` (`res_*` too; `w`, `l`, `b` = 0 or 1) | vertical PolyRes body, contact area + Cont row + 0.26 um Metal1 bar at each end; rsil: RES + EXTBlock; rppd: SalBlock + pSD + EXTBlock; rhigh: also nSD | `1`, `2` (Metal1) |
| MIM capacitor | `cap_cmim` / `cmim` (`w`, `l`) | MIM + Vmim array + TopMetal1 top plate + Metal5 bottom plate (MIM.c); the top plate leaves the MIM on a TopMetal1 strap over a TopVia1 onto a Metal5 pad 0.6 um from the bottom plate | `PLUS` (pad), `MINUS` (plate), both Metal5 |

The router has Metal1..Metal5 only, so the TopMetal1 top plate cannot be a pin: the Metal5 pad is
the `PLUS` terminal (the LVS deck joins it to the top plate through TopVia1 outside the MIM). Both
cmim pins are Metal5 shapes. The third terminal (bulk) of a resistor is not drawn: its body sits
on the substrate, which the LVS deck connects through the other devices' P+ rings.

Errors, never fallbacks (`ihp_devices.py`): another model ("draws capacitor, MOS, resistor devices
only; ... no fallback"), `m != 1`, `w` / `l` below the minima (named rule), `b >= 2`, cmim
outside MIM.a / MIM.f / MIM.g, a PDK without a generator.

Not done, with the reason: resistor meanders of three or more stripes (the PCell puts the contacts
out of the resistor square, `contactpush`; not ported); `rfcmim`, `rfnmos` and other IHP devices
(no generator); odd-finger dummy strips; bulk tied to the source with one pin; a Metal5 top-plate
terminal needs the router's Metal5 (it has it, see the measurements).

**IHP LVS conventions found** (reported, not worked around in the deck): for a meander (`b = 1`) the
deck extracts `l` = PolyRes height = stripe + one width (the PCell draws stripes of `l`; the
deck's own testcases use the height), and it compares `ps` (poly space), which the xschem
netlist does not carry. The generator draws stripes of `l - w` and adds `ps=0.18u` to the LVS
netlist (`lvs_params`); the electrical length then follows the deck's convention, not the PCell's.

**Measured** (KLayout 0.30, IHP deck, density off; `tests/integration/test_magical_ihp.py`):

| check | native devices | MAGICAL devices |
|---|---|---|
| 12 device cells alone (NMOS/PMOS, w 0.3..20 um, l 0.13..2 um, ng 1..8), default deck | n/a (PCells) | 0 violations each |
| 5 cells alone, `maximal` deck | n/a | 0 violations each |
| ota5t, IdeaPlaceEx + Anaroute: unrouted | 0 | 0 |
| ota5t wire / vias | 74.5 um / 10 | 83.7 um / 19 |
| ota5t placed bbox | 153 um2 | 255 um2 (larger devices: lattice pitch, rings) |
| ota5t DRC (default) | 0 | 0 (2 V1.b before the via clean-up, see below) |
| ota5t DRC (maximal) | 0 | 0 (the same routed GDS; the maximal deck did not flag the V1.b) |
| ota5t LVS | match | match |
| multi-finger OTA (all devices ng 3, 4, 8) DRC / LVS / unrouted | 0 / match / 0 | 0, 0, 1 (M2.b) / mismatch (ng 3), match, match / 0 (re-measured 17.12.26; V1.a was reported earlier) |
| hv MOS (n, p; w 0.3..10 um, l 0.45..2 um, ng 1..5), 16 cells alone, default + maximal | n/a | 0 violations each |
| rsil / rppd / rhigh (w 0.5..5 um, l 1..10 um, b 0 and 1), 24 cells alone, default + maximal | n/a (rsil, rppd only) | 0 violations each |
| cmim (1.14 x 1.15 .. 30 x 30 um), 7 cells alone, default + maximal | n/a (not supported) | 0 violations each |
| single device LVS (extracted = netlist) | n/a | rsil, rppd, rhigh (w, l, b = 0), cmim (w, l), hv nmos / pmos (w, l): match; meander w, l, b, ps as the deck reads them: match |
| OTA + `rppd` + `cmim` 10 x 10 um (7 devices), full flow | n/a | HPWL 102.5 um, placed bbox 609 um2, 59 wires / 90.8 um (Metal5 4.8 um), 26 vias, 0 unrouted, LVS match, DRC default 2 (M5.a), maximal 0 |
| hv OTA + `rhigh` + `rsil` + `cmim` (8 devices), full flow | n/a | HPWL 182.6 um, bbox 728 um2, 74 wires / 248 um, 27 vias, 0 unrouted, LVS match, DRC default 2 (M5.a), maximal 0 |

The two M5.a violations of the mixed flows are a 40 nm Metal5 step: Anaroute's 0.2 um stub
ends inside the cmim terminal pad but 40 nm off its edge (the pad is 0.9 um, the stub is on the
router's 100 nm grid); router output, reported, not worked around.

The V1.b of the ota5t flow (two Via1 cuts 0.04 um apart in one via) was the mirrored duplicate of
a self-symmetric net, see "Redundant via arrays" above: the clean-up removes it (ota5t: 1 V1.b
before, 0 after; 2 were listed earlier), and the same removal clears the
overlapping arrays of the native-device layouts. What is left on this path is Anaroute's own:
single cuts it draws wider than 190 nm (V1.a: 270, 280, 290 and 350 nm x 190 nm in the layouts
measured; one rectangle in its GDS, not two arrays, so there is nothing redundant to drop), and
Metal2 width / area errors (M2.a, M2.b) on the port's long bars. The port's pins are long
horizontal bars that take multi-cut vias; the native pins are short strips that cannot. The devices
are clean, the routed result is not always, which is why `native` stays the default. Changing the
VIARULE spacing in `plugin_host.write_lef` made it worse (not understood, left alone).

## Per-PDK profiles and SKY130A

`backends/magical/profiles.py` holds one `PdkProfile` per real PDK (IHP SG13G2, SKY130A): the
routing layers Anaroute may use (`Metal1..Metal5`, `li1 met1..met4`), the OD / masterslice /
base-cut layers, the grid step, the via end cap and minimum areas; `anaroute_tech`,
`router_options` and `simple_tech_text` work for any profile. `ihp.py` keeps the old IHP names
as wrappers. The path is chosen for any PDK that has a profile (`pdk=` option or design PDK).

On sky130A the devices are the native MOS generator's, IdeaPlaceEx places (ota5: HPWL 47.5 um),
and the LEF / techfile come from the sky130 `Tech`; the via rules are made symmetric (Anaroute
asserts on end 0.06 vs side 0.03). **Anaroute then routes 0 of 5 nets** (blocked, see
[../pdks.md](../pdks.md)); route the MAGICAL placement with native `maze` through the handoff.

## Placement export

`layout.place` writes `placement.json` (`Placement` + `source`, backend `magical`) and returns it
as a `placement` artifact: the mock flow gets every child's offset / flip / size from the driver
(`driver.py` `nodes`, nm, `placement.py`), the IHP / sky130 path relabels the native engine's
file. Another backend can then route it (`placement_from`).

## Limits

- The mock flow (device generation, one-shot `generator.generate`) is mock PDK only; IHP device names
  are mapped to `nch`/`pch` only to run the same netlists, sizes are not rescaled to the 40 nm
  rules. IHP SG13G2 is covered by the native-devices path above.
- `nf`, `l`, `w`, `m` are the only transistor parameters the real inputs use; resistors and
  capacitors need models in `settings.model_map` (`rppoly`, `cfmom` style names).
- The Anaroute adapter has no guard ring, power stripes or device geometry blockages unless the
  caller adds them as obstructions.
- IHP path: Anaroute routes on Metal1 as well as the upper layers (the native `maze` keeps Metal1 for
  pins). Blocking the free Metal1 space so Anaroute stays on Metal2 and up made it fail on ota5.
  Verified on ota5t and the native test cases only: other netlists can leave nets unrouted
  (`WARNING: unrouted nets` in the route message, `metrics.unrouted`) or fail with an Anaroute
  crash (reported with the host log tail). No guard rings, no power stripes, the density rules are
  off in the KLayout backend, and symmetric routing options of Anaroute are not driven from
  the constraints. Devices are single-level `sg13_lv_nmos`/`sg13_lv_pmos`/`rsil`/`rppd`
  ([native.md](native.md)).
- MAGICAL is not under active development: Anaroute failures are recorded here, not reported upstream, and the tool is not patched. Known case: IHP ota5 with the
  `anneal` placement after the 24.11.26 native cell spacing change leaves 1 net unrouted
  (placement HPWL 30.64 µm; at HPWL 30.55 µm before the change it routed clean, 20.23 µm).
