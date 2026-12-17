# Architecture

Design of the Analog IC Design Orchestrator (`aicdo`).

```
CLI (Typer) ─┐                         ┌─ worker: klayout / magic / xschem
Web UI ──────┼─ REST/WS ─▶ API server ─┼─ worker: virtuoso (skillbridge)
Python SDK ──┘   (FastAPI)  │          ├─ worker: align / magical / bag / glayout (own venvs)
                            ▼          └─ worker: aicl-copilot-studio (HTTP client to the AICL web editor)
                      Core engine
              op registry · router · job manager · project/config
```

CLI and API only use `aicdo.core.engine.Engine`.

API notes beyond the ops and designs: `GET /api/v1/backends/{name}/templates?pdk=` lists a
backend's generator templates (`generator.list_templates` run in-process, no job) for the
template pickers, each with `source` (`bundled` | `user`) and `readonly`, and the result's
`user_template_dir` (empty when the backend keeps no user templates; `Backend.save_template` /
`delete_template`, `aicdo.templates.user`): `POST` (a copy under a new name, 409 when the name is
taken, 422 for a bad name), `PUT` (overwrite a user template, 403 for a bundled one) and `DELETE
?template=` (user only, 403 otherwise) on the same path save and remove user templates (see
docs/backends/bag.md, "User templates"); `GET /api/v1/files/roots?design=` and `GET /api/v1/files?root=&path=` serve
the web's file picker (`core/files.py`): the project, the design directory, backend directories, the PDK
roots, `[files] roots`, and Home and `/` (any directory; `[files] any_dir = false` turns that off) are browsable, a path never escapes its root (`..`, absolute paths and symlinks
pointing outside are refused), `.aicdo/config.toml` and token / key files are never listed, and
the token applies. `POST /api/v1/designs/{name}/files` with several `files` stores them together
under `.aicdo/designs/<name>/uploads/<batch>/` and returns their absolute paths (a `.sch` with its
`.sym` files for From schematic); with one `file` and a `role` it is the netlist / GDS upload.
Request fields that take a user file carry `x-path` (`{"kind": "file", "accept": [...]}`) in their
JSON schema; the web renders those as `PathField` (browse, upload, recent paths).

Netlist templates (a backend-independent library of starting circuits, see [templates.md](templates.md)):
`GET /api/v1/netlist-templates?pdk=` and `/{id}?pdk=`, `template` in `POST /designs`,
`POST /designs/{name}/netlist/from-template`, and `POST /designs/{name}/subckts/split` (a subcircuit becomes a design
of its own and an `AbstractBlock(from_design=...)` of the top).

## Concepts
- **Operations** (`ops/`): generic typed ops grouped by domain (layout, schematic, netlist,
  generator, verify). Each is an `OpSpec` with pydantic request/result models and JSON schemas.
  Every result has `ok`, `messages`, `artifacts`.
- **IR** (`ir/`): `Netlist`, `CellSpec`, `Geometry` (int dbu), `Artifact` (typed file refs).
  Bulk data moves as files, small structures as IR.
- **Backends** (`backends/`): `Backend` ABC with `name` (the id configs use), `title` (display name, e.g. "AICL Co-Pilot Studio"), `capabilities()`,
  `probe(ctx)`, `handle(op, request, ctx)`. `domains` is derived from the capabilities (`ops/domains.py`: the op prefix, plus `placing` for `layout.place` and `routing` for `layout.route`); `[defaults]` accepts those keys, `placing` / `routing` before `layout`. Discovered lazily via the `aicdo.backends` entry
  point group; unsupported ops raise `UnsupportedOperation`.
- **Plugins** (`plugins/`, see [plugins.md](plugins.md)): placers, routers and constraint finders
  (and custom kinds) on a neutral physical IR (`ir/physical.py`: `Tech`, `Block`,
  `PlacementProblem`/`Placement`, `RoutingProblem`/`Routing`). Discovered lazily from entry points
  (`aicdo.placers`, ...), `<project>/plugins/*.py`, `[plugins] paths` and out-of-process workers
  (`[plugins.<name>] python = ...`); broken plugins are listed with their error. `plugins/metrics.py`
  scores placements and routings; `aicdo bench` tabulates placers x routers x designs.
- **Router**: explicit backend, else project default for the op's domain, else first capable
  available backend. Always returns an explanation.
- **Workers**: out-of-process backends, JSON-RPC 2.0 over stdio (newline-delimited), possibly
  in another venv (`[backends.X] python = ...`).
- **Jobs**: asyncio manager, SQLite at `<project>/.aicdo/jobs.db`, run dirs under
  `<project>/.aicdo/runs/<job-id>/`, async event subscription. Cleanup (`core/cleanup.py`):
  `DELETE /jobs/{id}`, `POST /jobs/clear` (filters: ids, design, stage, action, states,
  older_than; `dry_run`), `DELETE /designs/{name}?jobs=true`, `aicdo jobs clear|rm`, and the
  Jobs page / stage History / delete-design dialogs. A job is never deleted while running, or while
  a design uses it (`in_use_jobs`: the layout's path / run_dir / preview_path / device_lib, a
  stage's last_job, its `placement_from`, recorded outputs, any design field pointing into the run
  dir, the `placement_path` / `fallback_*` inputs of a last job, and a flow parent of any of
  those); skipped jobs are reported with the reason.
- **Stages**: the flow stage registry (`core/stages.py`) can be extended through the
  `aicdo.stages` entry-point group. `Design.constraints` (from `netlist.analyze`) is fed into
  place/route/create/generate requests. `LayoutRef` kinds: `gds`, `session`, `align_run`,
  `native`, `magical_run` (run directories may carry a `preview_path` GDS).
- **Config**: layers are deep-merged, lowest first: existing `~/.config/aicdo/config.toml`,
  `<project>/aicdo.toml` (pdk, `[defaults]`, `[backends.X]`), machine-local
  `<project>/.aicdo/config.toml`, then `AICDO_CONFIG`. The config is live: `Project.check` (rate
  limited to once a second, called from an API dependency) compares the layers' mtime/size, and
  `Project.reload` swaps in the new `Config`, or keeps the last good one and records the
  `ConfigError` (file, line, column; `GET /config`, `POST /config/reload`). `Engine.refresh_config`
  then refreshes what caches config (router defaults, probes, workers, plugins). Needs a restart:
  `[server] host/port/token`, `AICDO_CONFIG` and `HOME` themselves.
- **PDKs** (`pdks/`): descriptors (layer map, decks, rc files) referenced relative to the PDK's
  root; IHP SG13G2 and SKY130A side by side, per-design PDK, `[pdk_roots]` (see [pdks.md](pdks.md)).

## Backends
klayout, magic, xschem (open tools), ngspice/xyce/vacask (simulators; vacask is experimental, see
[backends/vacask.md](backends/vacask.md)), virtuoso (skillbridge), align/magical/bag (generators in
own venvs), aicl-copilot-studio (HTTP client for `POST /api/cmd` of the AICL web editor), native (the layout engine:
IHP PCells, abstracts and GDS assembly; it hosts placer/router plugins such as the reference
`rows`, `anneal`, `maze`, see `backends/native.md` and `plugins.md`).

## Device library
Cell creation has one canonical, backend-neutral result: the **device library**
(`ir/devicelib.py`, `device_lib.json` in the run directory; `LayoutRef.device_lib` names it, and
place/route results keep it). It holds one GDS cell per distinct device (`devices.gds`, plus
`devices_pins.gds` with a label per pin shape), the `PlacementProblem` (`problem.json`: abstracts with
pins, metal shapes and terminal names, instances, nets), the LVS netlist, the PDK and the
producer. Native, ALIGN (real PDKs), MAGICAL (real PDK) and BAG's devices mode (IHP, one BAG cell
per distinct transistor, see [backends/bag.md](backends/bag.md), "Device cells for other backends")
and rows mode (IHP, one BAG cell per device row of a template, with the row's wiring inside and its
outside nets as pins: multi-device entries with `members`, one instance per row; "One cell per row")
and gLayout's devices mode (SKY130A, one gLayout transistor per distinct device, see
[backends/glayout.md](backends/glayout.md)) create it; designs without one (old designs, BAG template cells, AICL canvases, the mock PDKs, the
MAGICAL mock flow) behave as before.

- **Writing a library: `DeviceLibraryBuilder`** (`ir/devicelib_builder.py`) is the extension point
  for any backend that creates cells. The backend only describes what it made: `add_cell(CellEntry)`
  per distinct device cell (GDS cell name, box, pins with shapes and metal, and either the one
  device it holds, `model` / `params`, or `members`, the devices of a multi-device cell in netlist
  form) and `add_instance(InstanceEntry)` per instance (pin -> net). `write(run, netlist=,
  netlist_lvs=, gds_files=)` does the common work: merges the cell files into `devices.gds`
  (`ir/gdslib.py`, no external tool; standard GDS units, the tech's boundary layer per cell),
  builds `problem.json` (or takes the backend's own), `devices_pins.gds` (a text label per pin
  shape), the source and LVS netlists and `device_lib.json`. Native (`NativeBackend._write_library`)
  and ALIGN (`backends/align/library.py`, from its topology and primitive files) are adapters of
  this, as are BAG's devices mode (`backends/bag/devices.py`: cells drawn by BAG, read back from its
  GDS with the tool-free `ir/gdsread.py`: flatten, pin shapes by label), gLayout's devices mode
  (`backends/glayout/devices.py`) and both through the shared reader `ir/devicecell.py` (cell box,
  flat cell, pins by label or by rectangle, obstructions, abutment margins from a spacing table,
  `write_device_library`) and rows mode
  (`backends/bag/rows.py`: the row partition is data, the `rows` section of a template's specs; its
  `members` entries are the row's devices, the pins its external nets); MAGICAL's IHP path writes through native's code and patches `producer` / `generator`
  afterwards (`magical/ihp_flow._record_library`; the builder takes `producer=` and `generator=`
  so it can pass them directly).
- **One device or several per cell.** A `LibraryDevice` is one GDS cell. `model` / `params` describe a
  one-device cell; `members` (`LibraryMember`: name, model, nodes, params) a cell holding several
  devices, as ALIGN's primitives do (a differential pair `DP_NMOS_B_..._X1_Y1`). `device_subckts()`
  writes one subcircuit per cell (a multi-device body has one card per member), which is what a
  consumer binds an abstract to; `top_spice()` calls the cells with the instance names and nets.
- **Consumers.** A backend declares the capability feature `consumes_device_library` on
  `layout.place` (native, magical on a real PDK, aicl, analace-kernel). Placing a design whose layout carries a
  library with such a backend does **not** rebuild the cell (reason "places the <producer> device
  library"); native and MAGICAL copy the library into their own run directory (the producer's files
  and the library stay untouched), AICL imports every device cell as an abstract cell
  (see [backends/aicl-copilot-studio.md](backends/aicl-copilot-studio.md); the headless worker backend does the same with
  `abstract.import`, [backends/analace-kernel.md](backends/analace-kernel.md)). Auto-choice prefers these over
  rebuilders.
- **Rebuilders.** A backend without the capability (align, bag, the MAGICAL mock flow; why ALIGN:
  [backends/align.md](backends/align.md), "Device library: produced, not consumed") rebuilds the
  cell from the netlist first (`recreates_cell`), unless the policy `foreign_cell = "error"` says
  otherwise: `[stages] foreign_cell = "rebuild" | "error"` in the config (default `rebuild`), per
  run the stage param `foreign_cell`; with `error` such a backend is not ok ("cannot use the
  <producer> device library; rebuild disabled"). The GUI shows "(uses device library)" /
  "(rebuilds cell first)" in the backend select and, for a rebuilding backend, a checkbox "Rebuild
  the cell with <backend>" (unchecked sends `foreign_cell=error`).
  The rebuild is Cell creation with the stage's backend; its options come from the stage param
  `cell_options` (an object; CLI `-p 'cell_options={"quantize": true}'` or
  `-p cell_options.quantize=true`), which `core/flow.py: _recreate_cell` sends as the rebuild's
  `options`. Like `foreign_cell` it is a planner parameter and never reaches the stage's own op
  request. The GUI shows the group "Cell rebuild options (<backend>)" under the checkbox: the
  backend's cell generators (`useAlgorithms(backend, "cell", pdk)`, the same picker Cell creation
  uses), so an ALIGN rebuild on IHP can turn on "Snap devices to the grid" (`quantize`). A failed
  rebuild fails the stage with "<backend> could not create the cell (the <stage> stage rebuilds it
  first): ...; set the cell rebuild options ..., stage param cell_options, or run Cell creation with
  <backend>".
- **Later consumers.** The interface is the capability plus `DeviceLibrary`: per distinct cell a
  GDS cell, a subcircuit (`device_subckts`) and pin labels (`pin_gds`), which is also what ALIGN's
  black-box flow needs (one GDS per device named as a subcircuit, body pin included,
  `--blackbox_dir` / `--scale`); ALIGN does not consume it yet.
- **No silent rebuild.** Wherever a consumer cannot use the producer's cells as they are, it says so:
  a `warning:` job message and, before the run, a `WARNING:` in the backend's compat reason. The
  wording comes from the data (`DeviceLibrary.producer`) and from capability features
  (`handoff_fallback`, `handoff_library` on `layout.route`), not from backend names.

## Placement handoff
A placement made by one backend can be routed by another. Every placing backend writes a neutral
`placement.json` next to its result (the `Placement` IR of `ir/physical.py` plus a `source` block:
backend, PDK, `dbu_per_um`, the netlist-device to placed-entry mapping, the entry box sizes, and
the device groups) and returns it as an artifact of kind `placement`. The job's render snapshot
(`<job run dir>/render/placement.json`) keeps a copy.

- **Stage parameter.** Routing takes `placement_from=<job id | current>` (`current` = the last
  placing job). `core/flow.py` resolves it (`core/stages.py: resolve_placement`, the snapshot
  copy first) to the op field `RouteRequest.placement_path`, so a router routes that placement
  instead of its own. The backend must declare `features.placement_from` on `layout.route`
  (`native`, `aicl-copilot-studio`); `compatible(..., placement_from=...)` then answers with a reason such as
  "routes the native placement on a fresh AICL canvas with its own devices. WARNING: native left
  no device library: ... the routed cells are not native's", or, when the design layout carries a
  device library the placement was made on, "routes the native placement on the native device
  cells (abstracts from the device library) in AICL" (AICL then imports the library's cells and
  applies each device's exact position and orientation; the same for an ALIGN placement on ALIGN's
  library). The wording comes from the backend's `layout.route` capability features
  `handoff_fallback` (what it does without the library) and `handoff_library` (what it does with
  one); a backend that declares neither is described as rebuilding from the netlist. The API lists the answers per backend:
  `GET /designs/{n}/stages/routing/backends?placement_from=...`. The web Routing stage has a
  "Placement source" select fed by `/designs/{n}/renders?stage=placing` (`placement: true` marks
  the jobs that exported one).
- **Imported GDS on the canvas.** The Cell canvas lists the layouts of the stage's succeeded jobs
  (`GET /designs/{n}/renders?stage=cell`). Uploading a GDS (`POST /designs/{n}/files`, role `gds`)
  needs no backend, so it records a finished `layout.import_gds` job (backend `upload`, tagged with
  the design and stage, a snapshot of the file in its run directory) and sets it as the cell stage's
  last job: the import is then a render, the design's `current` one, and the canvas shows it (top
  cell, cell picker, layers) like any cell result. Without that job the canvas kept showing the
  newest earlier cell render, because the Cell canvas only shows renders of jobs.
- **Lost session fallbacks.** When the layout is a session layout (an editor canvas that can
  vanish), the flow also sends what the session was made from, as generic optional request
  fields a backend may use (never a backend-name branch): `RouteRequest.fallback_placement` (the
  design's current placing job's `placement.json`, to rebuild a lost layout session from) and
  `DrcRequest/LvsRequest.fallback_gds` (the GDS saved after the session's last job, to check when
  the session is gone; `ExportLayoutRequest.fallback_gds` likewise). A backend that uses one adds
  a `warning:` message saying what it used instead (AICL: docs/backends/aicl-copilot-studio.md; the local worker, which loses its designs when it restarts:
  docs/backends/analace-kernel.md).
- **Automatic `current` handoff.** No router routes another backend's layout (not from a session,
  a plain GDS or a run's GDS preview). For `layout.route` by a backend that is not the layout's
  owner and without `placement_from`, `compatible()` therefore either answers ok with
  `placement_from="current"` (the backend declares `features.placement_from` and the design's
  placing stage is done with an exported placement made by the layout's owner; reason "routes the
  aicl-copilot-studio placement on native IHP devices (job N)"), which `FlowRunner._submit` turns into
  `placement_path` without a GDS export, or not ok with a reason (MAGICAL: "routes only its own
  placement: place with MAGICAL first, or route with native using the router magical.anaroute").
  This covers AICL, ALIGN and MAGICAL placements routed by native; the Routing backend list shows
  "(routes the current placement)". An explicit `placement_from` still wins.
- **Groups.** A backend may place several netlist devices as one cell (AICL `XM1_XM2`, an ALIGN
  differential-pair primitive `X_XM1_XM2`). `source.groups` records them. A group is *resolved*
  when per-device positions exist in `placements` (AICL: derived by `split` on a scratch copy of
  the canvas, `method: split`) and *unresolved* when only the group has a position (ALIGN: it
  gives no offsets inside a primitive). A consumer that needs per-device positions refuses an
  unresolved group with a message, or spreads the members over the group's box when asked
  (`options.group_policy=estimate`, marked in the messages). A target instance that is the placed
  group cell itself (native on ALIGN's device library: the instance is the primitive `X_XM1_XM2`)
  takes the cell's position and orientation exactly under both policies; only the member devices
  of the group are refused or estimated.
- **Position convention.** `placement.json` positions are the lower-left of the oriented box
  `[0,w]x[0,h]` from the device cell origin (margin included). AICL positions an abstract by the
  lower-left of its shapes, so native -> AICL converts with the library cell shape boxes
  (`_library_rows`), and an AICL placement of a device library is converted back at export
  (`ir.handoff.shape_box_to_origin_box`, `source.shapes_checked = true`): native -> AICL -> native
  keeps every position, and native routing of it needs no shift. For such a placement native
  checks overlaps on the device shape boxes (not the margin boxes) and legalises only if shapes
  overlap. ALIGN, MAGICAL and AICL-own-device placements are unchanged.
- **Overlaps.** Positions are the lower-left of the oriented box. Device sizes differ between
  generators, so the target's own devices can overlap after applying a foreign placement. The
  result messages count and name the overlapping pairs (`metrics.handoff_overlaps`); the native
  engine legalises (pushes right, as for its own placers), AICL does it with `options.legalize=true`.
- **Extension point.** A backend that places (MAGICAL later, a plugin) only has to write that
  `placement.json` (build it with `ir.physical.Placement` and `PlacementSource`) and add it as a
  `placement` artifact of `layout.place`; every router with `placement_from` can then take it.

Which placement can feed which router (D = per-device positions, G = grouped; live on ota5 IHP):

| placer \ router | native + maze (reference router) | AICL (ATLAS) | ALIGN |
|---|---|---|---|
| native + rows, anneal or a plugin (reference placers) | own | yes, on the native device cells (abstracts from the device library, exact positions and orientations, no overlaps) when the layout has a library; else on AICL's own devices (D; pairs map to AICL group cells when adjacent with one orientation up to a left-right flip, else `split_groups=true`) | no (ALIGN routes only its own placement run) |
| AICL | yes (D from `split`) | own | no |
| ALIGN | with `group_policy=estimate` (primitives are G, unresolved); native also places ALIGN's library cells and its maze router routes them (pins on Metal2/3 are reached directly; live on IHP ota5t: 0 unrouted, DRC 0 default deck, LVS matches when the reference uses the drawn `l`) | yes, on ALIGN's own primitives (abstracts from the device library, exact positions and orientations; real PDKs); else a fresh canvas with a warning | own |
| MAGICAL (mock flow and IHP / sky130 path) | exports `placement.json` (`source.backend = magical`) | same; on IHP (device library) on the native device cells like the native row | no |
| other plugins | extension point: export `placement.json` | same | no |

The cells need not come from a placing backend's own generator: **BAG's devices library** (one
tapped single-transistor BAG cell per distinct device, pins D G S B) is placed by native, AICL or
MAGICAL like any library and routed by the placer's own router. Live on `inv_analog` / `ota_5t`
(IHP): AICL place + route DRC 0 and strict LVS match; native `rows` + `maze` routes every net but
the router does not keep clear of the cells' own pin metal (DRC 3 / 10, LVS mismatch); MAGICAL
`ideaplace` + `anaroute` LVS match, DRC 16 (via / Metal3 sizes of anaroute).

**BAG's rows library** (rows mode, [backends/bag.md](backends/bag.md), "One cell per row": one BAG
cell per *device row* of a template, with the row's taps, rail and in-row wiring inside and the row's
outside nets as pins; multi-device entries with `members`, one instance per row, `netlist_lvs.sp` =
the template's standard netlist) is consumed the same way: the placers place the rows (the instances
are the rows, the problem's nets join them by pin name) and the routers connect the pins; the full
design is then checked against the template's own netlist. Live on IHP, strict LVS match and DRC 0 (default
and maximal deck) in every row of the table:

| Template (rows) | AICL place + route | native `rows` / `anneal` + `maze` |
|---|---|---|
| `ota_5t` (nrow, prow) | 12.70 x 7.50 um, "routed 7 terminal(s)" | 95.3 um2, 6 wires, 4 vias, 0 unrouted |
| `diff_pair` (nrow) | 12.56 x 4.36 um, "routed 6 terminal(s)" (nothing between cells) | 54.8 um2, no net to route |
| `comp_strongarm` (nrow, prow) | 16.94 x 10.22 um, "routed 9 terminal(s)" | 173.1 um2, 21 wires, 16 vias, 0 unrouted |

## Netlist converter
A generator or tool may write a netlist in its own dialect (wrapper subcircuits around the real
devices, expression parameters, CDL syntax). `ir/netlist_convert.py` is the generic converter to
**standard SPICE**: it flattens the hierarchy down to the PDK's primitive devices and writes them
in the card form the PDK's tools read (IHP: `XM1 d g s b sg13_lv_nmos w=1.2u l=0.13u ng=3 m=1`,
`w` total). `ir/expr.py` evaluates parameters (instance > `PARAMS:` defaults > enclosing scope, SI
suffixes, no `eval`).

- **Per-PDK data, not code.** `PdkDescriptor.device_cards` (`pdks/data/*.yaml`, `DeviceCardSpec`):
  model regex, card letter, terminal order, parameters and defaults, aliases (`nf` -> `ng`),
  whether `w` is total, length unit/suffix, and `lvs_card` (the letter an LVS reader wants: KLayout
  reads transistors as `M` cards, so the klayout backend rewrites the X-call form for LVS with
  `to_lvs_cards`, saying so).
- **Primitive / hierarchy rules.** A device on a PDK model is a primitive; a subcircuit defined in
  the file is inlined (internal nets `XN.n1`, a one-device wrapper chain takes the instance's name);
  `keep` leaves named subcircuits as hierarchy; a subcircuit with no primitive inside, and an
  unresolved model, stay as written. Top ports and `*.PININFO` directions become
  `*.ipin/*.opin/*.iopin`. Every lossy step (unknown parameter dropped, expression not evaluated,
  unresolved model, dropped directive, guessed top) is a `warning:`; no primitive at all is an error.
- **Extension point: `NetlistDialect`** (name, `recognises(text)`, `pdk_hint`, `primitives(pdk)`
  for models that stand for PDK models with their units / width convention, `ignored_directives`),
  registered through the `aicdo.netlist_dialects` entry-point group. A backend that writes a dialect
  declares the feature `netlist_dialect` on `netlist.from_template`; the converter itself has no
  backend names.
- **Surfaces.** Op `netlist.to_standard` (core backend; `keep`, `top`, `pdk`, `dialect`), Netlist stage
  action "Convert to SPICE" (replaces the design netlist, keeps the original in the design files and
  says so in the stage summary), and the request field `standard_spice` (default on) of
  `netlist.from_template`: a backend with a dialect writes standard SPICE as the design netlist and
  its own netlist next to it (artifacts carry `metadata.role` `standard` / `original`).

## Unconnected terminals (no-connect nodes)
SPICE needs a node name on every terminal, so a terminal that is connected to nothing (a device just
added in the schematic editor) carries the reserved placeholder node `__nc_<device>_<terminal>`
(`XM6.D` -> `__nc_XM6_D`; one node per terminal, so two open terminals never short; a legal node name
for ngspice, xschem and KLayout's SPICE reader; matched case-insensitively). A placeholder is **not a
net**. One convention, shared constant and helpers on both sides: `aicdo.ir.netlist` (`NC_PREFIX`,
`nc_node`, `is_nc_node`, `nc_terminal`, `unconnected_report`) and `web/src/lib/noconnect.ts`
(`NC_PREFIX`, `ncNode`, `isNcNode`, `ncTerminal`).

- **Schematic.** Placeholders are not listed in Nets or the net pickers, never a port or rail, never
  labelled; the pin is drawn open with a small cross (no-connect mark). Connecting the terminal (wire
  on the canvas, or Nets) replaces the placeholder; renaming the device renames its placeholders. New
  device cards get placeholders on every terminal (a MOS bulk / resistor body still goes to a rail when
  the drawing has one). The editor warns: a status note after adding, a notice in the device inspector.
- **Disconnecting.** Disconnecting a terminal in the schematic editor (the x in Nets, the pin
  inspector's Disconnect, cutting a wire) gives it the placeholder too, never a fresh `netN` net, with the
  same warnings (status note, inspector notice, no-connect mark). Cutting a wire that splits a net
  leaves each device pin on the cut-off side unconnected on its own placeholder (several pins are not
  joined to a new net); ports on that side keep their net. Undo restores the connection.
- **Check.** `parse_spice` (so `netlist.check` and the editor's diagnostics) reports one warning per
  unconnected terminal: `XM6.D is not connected`.
- **Layout / LVS refuse.** A layout from a netlist with unconnected terminals is meaningless, so
  `Engine.submit` refuses `layout.create_from_netlist` and `verify.lvs` (`UnconnectedTerminals`, HTTP
  409; a stage run fails with the message) naming every `Device.terminal`. Backends never see
  placeholders from these ops. Simulation and the other ops are not refused (the warning stands).

## Template provenance
`netlist.from_template` records how the design netlist was made: `Design.netlist_origin` (template,
params, job, backend, sha256 of the stored netlist text). Another way of writing the netlist from a
stage (import, export, to_standard) clears it; an edit in the editor leaves it and makes the hash
differ ("edited"). `core.stages.with_netlist_origin` fills a `layout.create_from_netlist` request of a
template-driven backend (feature `requires_option: template`) that names no template with the record
(`options.specs_file`, `options.params`, `options.netlist_origin` = `template` | `template-edited`);
the backend decides what an edited netlist means for its modes. An explicit different template is an
override and the result carries a `warning:`.

## Simulation: testbenches and layout sources
`aicdo.sim.testbench` generates the `sim.run` pieces (sources, elements, analyses, measures, save) from a
kind, a role per port and parameters. Kinds are grouped as generic (`op`, `dc`, `ac`, `tran`), inverter and
logic (`inv_vtc`, `inv_tran`), amplifier (`amp_open`, `amp_buffer`; `amp_ac` of earlier versions maps onto them), current mirror and bias (`mirror_iv`), comparator
(`comparator`) and oscillator (`osc_freq`). Each declares slots (the roles it needs, required or not) and
parameters with defaults. `guess_roles` reads the role from the port name. A missing required role is a
`TestbenchError` that names the role to assign. The web calls `POST /api/v1/sim/testbench`, the CLI calls
`aicdo sim --testbench KIND --role PORT=ROLE`, and the result stays an editable list of rows.

Extra ports (`ExtraPort`, the equivalent of the AICL Co-Pilot Studio's "any extra bias inputs") go beyond the
roles: a voltage or current source, a resistor, a capacitor or an inductor from any DUT port or internal net
to a reference node (ground by default). A source has a DC value, an AC magnitude and a transient waveform
(`pulse(...)`, `sin(...)`, `pwl(...)`); a current source drives its current from the reference into the node.
`generate(..., extra=[...], nets=[...])` adds them after the class's own bench, so they show up in the wiring
view (`TbPin` role `extra` or `net`) and in the generated rows, and `SimRequest.testbench.extra` records them
with the run. Clashes are `TestbenchError`s: a source on a node a role already drives (or a second voltage
source on one), a duplicate or invalid name, an unknown node, a missing value. Loads never clash. An internal
net (`GET /designs/{name}/sim/ports` lists them as `nets`) is not reachable from outside the DUT, so the
request names the nets it uses in `SimRequest.expose` and the engine writes a copy of the netlist in the run
directory with them added as ports of the top subcircuit (`sim.deck.expose_nets`); no backend needs to know.
A layout source has no such nets (the extracted netlist names its own), so the web greys them out and only
ports can be used. The web keeps the extra ports in the testbench state of the form (they survive a change
of class or roles and of page).

### Converted-model overlays (default location)

A `SimSetup` with `overlay: true` takes its paths from a converted-model root, not the PDK root.
`aicdo.pdks.resolve_overlay(settings, desc, simulator)` finds it, generically: the backend's
explicit `model_roots.<pdk>` / `model_root` always wins; otherwise the setup's `overlay_search`
(a descriptor field, `~/Workspace/tools/vacask/pdks/{pdk}` for IHP) is scanned for converted
revisions (`<rev>/<pdk>/libs.tech/<simulator>/models`). Exactly one is used, none leaves the root
unset (the caller's "set model_roots" error), several is an error listing them (never picked
silently). The result records its source (`config` or `default location <dir>`); `sim.run` writes
it to the run log (and the messages of a failed run) and the readiness check ("Device models") in its detail. Both the backend
and `api/app.py` call this one function, so neither names a backend.

### Measurement evaluation and request variants
`SimRequest.measures` (`SimMeasure`: name, analysis, `expr`, optional `variant`) are `.meas`-style
expressions. A backend with a native `.meas` (ngspice, Xyce) writes them as cards (feature
`measure_engine: "native"`). A backend without one (VACASK) declares `measure_engine: "aicdo"` and
`aicdo.sim.measure.evaluate_for_backend` evaluates them from the full-resolution `Dataset`s, before
the preview is decimated; the generic code only reads the feature, never the backend name. The
evaluator is a restricted parser (no `eval`), linear interpolation on uneven grids, and fails an
unsupported or impossible measure on its own (value `failed` plus a message, never NaN or zero).

Vocabulary (keywords case-insensitive; semantics follow the ngspice manual and are checked against
ngspice `.meas` on recorded data in `tests/unit/test_measure.py` and `tests/integration/`): `FIND <e>
AT=<x>`; `FIND <e> WHEN <e>=<v> [RISE|FALL|CROSS=n|CROSS=LAST]`; `WHEN <e>=<v> [...]`; `TRIG <e> VAL=<v>
[RISE|FALL|CROSS=n] TARG <e> VAL=<v> [...]` (also `TRIG AT=`; crossings counted from the start of the
run, as ngspice); `MAX|MIN|PP <e> [FROM= TO=]`; `PARAM='<expr>'` over other measures in dependency
order (numbers with SPICE suffixes, `+ - * / ^ **`, parentheses, `pi`, `db ph mag abs real imag sqrt ln
log10 exp sin cos tan`). Expressions over a dataset: `v(n) i(src) vdb vm vp vr vi idb im ip ir ii (n)`,
`v(a,b)`; `vp`/`ph` are radians (the amplifier measures convert: `ph_dc_rad`, `pm_deg`); an AC
expression must be real (`vdb(x)`, not `v(x)`). Not supported (the measure fails with a message):
`AVG`, `RMS`, `INTEG`, `DERIV`, `TD`, `log()`, unknown functions. Known edge differences from ngspice:
a sample exactly on the crossing level (ngspice treats a one-sample touch as a rise and a fall, a
plateau on the level is inconsistent in ngspice itself); AICDO follows the cases ngspice handles
consistently (touch, start or end on the level) and counts a plateau reached from above as no crossing.

`SimRequest.variants` (`SimVariant`: name, `overrides` of source `dc`/`ac`, `analyses`) replace the
ngspice control programs the CMRR/PSRR testbenches used to emit (`alter`, `let`, `set`, `echo`): a
variant is the base request with some sources changed, run through its own analyses; its datasets
carry `variant`, its waveform artifacts the metadata `variant`, and a `SimMeasure.variant` reads it.
Overrides are relative to the base request (`aicdo.sim.variants.plan_variants` gives the minimal
changes between runs). A PARAM measure may combine measures of several runs (`cmrr_db =
gain_db - cm_gain_db`); with native measures only those PARAMs are computed by AICDO from the
values the simulator printed. Backends: ngspice `alter` + analysis + `write` + control-mode `meas`,
then the base analysis again so the `.meas` cards report the base run; Xyce one deck per variant
analysis with the overridden source cards; VACASK `alter instance(...)` between analyses; Spectre
(Virtuoso) reports each variant as not run. Raw `control` text stays for user-written requests on
backends that accept it (ngspice, Xyce, Spectre); VACASK rejects it.

A layout is simulated in two jobs under one parent `stage.run` job (`core.simlayout`, `POST
/api/v1/designs/{name}/sim/layout`). The first extracts the netlist (`verify.lvs` of a backend with the
feature `extracts_netlist`, or `verify.pex` for parasitics), the second runs the testbench on it. Extracted
transistor cards are rewritten to the PDK's X calls first. A session layout is exported to GDS first, unless
the owning backend declares `post_layout_options` and simulates its canvas itself. `GET
/api/v1/designs/{name}/sim/sources` lists what is possible and why not, and the web greys out the rest.

## Stage parameters (what a stage form shows)

The Configuration section of every stage page has the backend (or placer / router / cell generator)
picker and, under it, one **Parameters** sub-section. Parameters holds what the selected backend,
algorithm or plugin declares for the action, and nothing else. The web code knows no backend: it
renders schemas. A second sub-section, **General**, holds the inputs of the action itself, which
are the same whichever backend runs it (the request fields of the op: a file to import, the nets
to route, the simulation setup).

Where the declarations come from:

1. **Algorithm options.** `Backend.algorithms(kind)` (`cell`, `placer`, `router`) returns
   `AlgorithmInfo.options_schema`; a plugin's schema is its `Options` model
   (`Plugin.options_schema()`).
2. **Backend options of an action without algorithms.** The capability feature `options_schema`
   of the op (`klayout` `verify.lvs`, `aicl-copilot-studio` `sim.run`); the stage backend list
   returns it as `BackendCompat.options_schema`.
3. **Request fields only some backends take.** The op marks the field in its request model with
   `json_schema_extra={"x-feature": "<capability feature>"}` (`dump_problem`, `load_solution`,
   `standard_spice`). `BackendCompat.takes` lists the marked fields whose feature the backend
   declares (`core/stages.py: feature_fields`). The form shows such a field under Parameters, for
   those backends only. `abstracts` is marked the same way: the Abstract blocks editor of the
   design is shown only with a backend that declares the `abstracts` feature.
4. **Request fields nobody is asked for.** `x-filled-by: design | engine` (`constraints`,
   `fallback_placement`): the stage runner fills them, the form never shows them. The API and the
   CLI still accept them.

**Widgets.** A schema property may ask for an editor with `x-widget`
(`web/src/lib/widgets.ts`, `web/src/components/SchemaWidgets.tsx`):

| `x-widget` | on | editor |
|---|---|---|
| `names` | a string, or an array of strings | picks one or several names of the netlist; `x-names` chooses the list (`devices`, `nets`) |
| `rows` | an array of objects | one row per record, one column per property of `items`: a name picker, several names, a choice (`enum`, labels in `x-enum-titles`), a number, text. Used as a pair table and as a group editor |
| `instance-path` | a string column of `rows` | a subcircuit instance path (`x1/x2`); the name pickers of that row then list the subcircuits' names |

Rules a `rows` schema can state: `required`, `minItems`, `pattern`, `minimum` / `exclusiveMinimum`,
`x-unique` (a value used by one row only), `x-exclusive` (a name in one row only, per instance
path). A row is passed on only when every row is valid. A choice outside the schema's `enum` (a
value another backend set) is kept and marked, never dropped.

**Constraints.** Symmetry pairs, device groups, ordering and the other kinds of
`aicdo.ir.cellspec.Constraints` stay one shared record on the design (`Design.constraints`).
`build_request` feeds it to every backend, `netlist.analyze` and scripts write it, and the request
field `constraints` overrides it for one run. A backend or plugin that consumes a kind declares
it with `aicdo.ir.constraint_schema.constraint_fields([...])` in its options schema (a plugin:
the class attribute `constraints`). The declaration is an ordinary property with a widget and
`x-bind: constraints.<kind>`. A bound field is not a request option: the form reads it from the
design and saves it with `PUT /designs/{n}/constraints` (the whole record; the cell stage and
later go stale). So one edit serves every backend that takes the kind, and a backend that does
not declare a kind never shows it. A backend still adds a `warning:` message at run time for a
constraint it gets and cannot honour (a composer style it does not build, a subcircuit path).

Worked example, the device groups of a differential pair on a backend whose cell generator
declares `constraint_fields(["matching_groups"], styles=[linear, interdigitated,
common_centroid], path=True)`:

1. The page asks `GET /backends/{name}/algorithms?kind=cell` and gets the generator's schema
   with the property `matching_groups` (`x-widget: rows`, `x-bind: constraints.matching_groups`).
2. Parameters renders the generator's options and, for that property, the rows editor: columns
   Name, Composer (the three styles), Devices (the netlist's devices), Instance path.
3. The user adds a row, picks `M1` and `M2` and the style `interdigitated`. The row is valid
   (at least 2 devices, no device in another row), so the page saves the design's constraints.
4. The user picks another backend. Its schema has no `matching_groups` property, so the editor
   is gone. The group stays on the design.
5. The stage runs. `build_request` puts the design's constraints into the request. The first
   backend builds the group as one cell; the second one warns that it does not build that style.

The values of plain options follow the selected backend too: the form keeps the options of each
backend apart, and a run sends only the keys the selected backend's schema declares.

## Capability features
Generic code (core, api, ir, cli, web) never branches on a backend's name. What differs between
backends is declared by each backend in `CapabilityInfo.features` of the op, read by core through
`stages.op_features(engine, backend, op)`; `tests/unit/test_no_backend_names.py` fails on new
`== "<backend>"` branches (with an explicit allow-list for layout kinds, which are data formats).
A backend registers the run-directory layout kind it produces with `ref`/`ref_label`.

| Feature | Op | Meaning | Declared by |
|---|---|---|---|
| `ref` | `layout.create_from_netlist` | `LayoutRef.kind` the backend produces; owner of old refs that name no backend | native, align, magical |
| `ref_label` | `layout.create_from_netlist` | name of the backend's run in messages ("continues the X run") | native, align, magical |
| `ref_no_gds` | `layout.create_from_netlist` | reason shown when another backend gets its run directory without a GDS preview | align |
| `route_hint` | `layout.route` | what to do instead when the backend cannot route another backend's layout (no `placement_from`) | magical |
| `placement_from`, `handoff_fallback`, `handoff_library` | `layout.route` | placement handoff (see above) | aicl, analace-kernel, native |
| `handoff_only_pdk`, `handoff_only_pdk_label` | `layout.route` | handoff only works on PDKs whose name contains this text (case-insensitive); the label is used in the message | native |
| `rebuild_hint` | `layout.create_from_netlist` | example cell-rebuild option named in the "could not create the cell" error | align |
| `abstracts` | any op taking `abstracts` | the backend uses the design's abstract blocks (others get a `warning:` message) | aicl, analace-kernel, native (`layout.create_from_netlist`; place and route use the blocks through `problem.json`) |
| `render_badges` | `layout.create_from_netlist` | labels next to a cell render: list of `{label, pdk?, unless_pdk?}` | align, magical, bag |
| `render_options` | `layout.create_from_netlist` | request options "Create with all backends" adds: list of `{options, design_options?, pdk?, unless_pdk?}` (`{design}` in `design_options` strings) | aicl, analace-kernel, align |
| `requires_option: "template"` | `layout.create_from_netlist` | the cell comes from a template; a render without a usable one is skipped | bag |
| `netlist_dialect` | `netlist.from_template` | name of the `NetlistDialect` the backend's netlists are written in; with `standard_spice` on (default) the design netlist is the converted standard SPICE and the original is kept | bag |
| `produces_device_library`, `produces_device_library_pdks` | `layout.create_from_netlist` | the backend writes a device library: `{option, value}` names the request option that selects it (BAG: `mode=devices`, one cell per device, for other backends to place and route), the PDKs it works on | bag, glayout |
| `produces_device_library_modes` | `layout.create_from_netlist` | every mode that writes a device library: a list of `{option, value}` (BAG: `mode=devices`, and `mode=rows` with `needs_template: true`, one cell per device row of a template, for other backends to place and route; the web keeps the template picker next to a mode whose algorithm sets `x-needs-template` in its options schema) | bag, glayout |
| `gallery` | `layout.create_from_netlist` | what the cell gallery shows: `{items: "problem"}` (a device per instance of problem.json), `{meta: {k: v}}` (GDS artifacts with that metadata), `{devices_hint: true}` (exported GDS as it is, checked against the netlist's device count) | native, align, magical, aicl, analace-kernel |
| `extracts_netlist` | `verify.lvs` | the run writes the extracted SPICE netlist as an artifact, so the Simulation stage can simulate a layout with it | klayout |
| `measure_engine` | `sim.run` | who evaluates `SimMeasure`s: `"native"` (the simulator's `.meas`/`.measure`; PARAMs over several runs still by AICDO) or `"aicdo"` (all of them, from the datasets, `aicdo.sim.measure`) | ngspice, xyce: native; vacask: AICDO |
| `variants` | `sim.run` | the backend runs `SimRequest.variants` (source overrides + analyses, results labelled per variant); without it variants are rejected or reported as not run | ngspice, xyce, vacask |
| `post_layout_options` | `sim.run` | request options per extraction mode (`devices`, `parasitics`) that make the backend simulate its own canvas after extraction | aicl-copilot-studio |

Algorithm catalogues (`Backend.algorithms`) mark options that travel as `<field>.<key>` request
options with `x-prefixed: true` in `options_schema` (aicl); the web form reads it instead of the
backend name.

## Job logs

Every job log (events of kind `log`, and `<run dir>/job.log`) has the same sections, opened by marker
lines `== Title ==` (`aicdo.core.joblog`): **Header** (job, op, stage/action, design, PDK, backend
with title and version, why the router chose it, worker command, run dir), **Inputs** (derived from
the request model, no per-op code: layout source and the job that made it, `placement_from`, abstract
blocks or "abstract blocks: none", constraint count, non-default options), **Progress** (timestamped
`ctx.progress` steps with elapsed time, and every subprocess `run_tool` starts: argv, cwd, log path,
exit code), **Result** (status, duration, layout ref, artifacts, result fields such as DRC counts per
rule, LVS verdict, metrics, messages; on failure the error and the tail of the newest tool log) and
**Warnings** (every `warning...` line again). `Engine.submit` writes them for op jobs and
`Engine.logged` for orchestration jobs (stage/flow). Lines are redacted (`redact`: bearer tokens,
`token=...`, `--password x`, and the values of secret-looking backend settings) and long values are
cut. Backends add facts through `ctx.log` / `ctx.progress` / result `messages`; subprocesses need
nothing (the `runner.tool_log` context variable carries the job's log, also inside worker hosts).
The web Console panel folds the sections and highlights the Warnings one.
