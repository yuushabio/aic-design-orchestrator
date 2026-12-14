# AICL Co-Pilot Studio backend (`aicl-copilot-studio`)

Drives the AICL web layout editor through its HTTP command API (`POST /api/cmd`). AICDO never
imports `analace_kernel`; it only speaks the editor's typed command language.

Title: AICL Co-Pilot Studio. Renamed from `aicl`: the old id still resolves (requests, stored designs, `[defaults]`, `[stages.*]`) and a `[backends.aicl]` config table is still read and merged under `[backends.aicl-copilot-studio]` (which wins), each with a rename warning. `AICDO_AICL_URL` / `AICDO_AICL_TOKEN` keep working. Domains (derived from the ops): generator, layout, placing, routing, sim, verify. No netlist op is implemented.

## Serve the editor locally

Overview of the setup: [../install.md](../install.md#aicl-co-pilot-studio).

In the editor checkout (a separate project, not part of AICDO):

```
./aicl serve        # http://127.0.0.1:8781/  (admin panel on 8782, server-local)
```

The local edition starts "open": each browser gets its own workspace. Access tokens are on in the
local edition.

## Create a token

Open the editor in a browser, then Settings, Access tokens. Choose a name, scopes and an expiry
(7, 30 or 90 days). The token (`aicl_<id>_<secret>`) is shown once.

Scopes: `read` (queries), `edit` (edits, undo, canvases), `flows` (build, place, route, DRC, LVS,
export). AICDO needs `read`, `edit` and `flows`. Limits apply per account (commands a minute,
daily external time); AICDO waits out HTTP 429 `Retry-After` up to 120 s.

## Configure AICDO

```toml
[backends.aicl-copilot-studio]
url = "http://127.0.0.1:8781"   # default
token = "aicl_..."              # or env AICDO_AICL_TOKEN
timeout = 3600
```

Environment `AICDO_AICL_URL` and `AICDO_AICL_TOKEN` are used when the settings are absent.
Check with `aicdo backends probe aicl-copilot-studio` (the exact CLI spelling may differ); the version reported
is the editor's `edition` from `/api/health` (the editor exposes no version number or command
catalogue endpoint; `help` through `/api/cmd` lists the commands).

## Operations

| AICDO op | editor commands |
|---|---|
| `generator.generate` | `build --sample ID --process P` (or `build aicdo_<name>.spice` for a custom netlist, sent in the request's `files`, below), `group A,B --as interdigitated\|common-centroid` + `place` for matching groups, `legalize`, `route`, optional `drc` / `lvs` (`options.on`), `export gds`; the GDS is downloaded into the run dir; with `abstracts`, the abstract steps first and `build --abstract NAMES` (below) |
| `generator.list_templates` | `ls samples` |
| `verify.drc` / `verify.lvs` | `[open CANVAS;] drc` / `lvs` (layout path = canvas name, or `current`), or `verify drc\|lvs --gds F [--netlist N]` for a GDS file path (attached as base64; option `on`) |
| `layout.export_gds` | `[open CANVAS;] export gds [--cell C]` |
| `layout.import_gds` | a `.json` path: `import LIBRARY_FILE.json` (stored cell/params record). A `.gds`: abstract cells, see below (`abstract scan`, then `abstract import` / `abstract bind` for the named `abstracts`) |
| `layout.create_from_netlist` | `build NETLIST --process P --no-place --into new --name aicdo_<name>` (netlist text or file sent in `files`); closes an existing canvas of that name first; returns a `session` LayoutRef; the canvas stays open |
| `layout.place` | `open CANVAS; [group A,B --as STYLE]...; place [--placer X]; legalize`; session ref in and out |
| `layout.route` | `open CANVAS; route [NETS] [--router X] [--reroute]` (+ `export gds` with `options.export_gds=true`, saved as a GDS artifact in the run dir); session ref in and out |
| `layout.release` | `close CANVAS` (nothing happens if the canvas is not open) |
| `sim.run` | `[open CANVAS;] sim [TESTBENCH] [--post] [--corner C] [--on server\|runner] ...`, or `build --sample S ...; route; sim` with `options.sample` (see Simulation) |

`generate` options: `drc`, `lvs` (run the checks), `on` (`server` or `runner`: where they run), `placer`, `router`, `process` (override the
mapped process), `boundary`, `labels` (passed to `export gds`). `ihp-sg13g2` maps to
the editor process `ihpSG13G2`. `template` is a sample id. Only the `gds` output is supported.

Each generate builds onto its own canvas (`build ... --into new --name aicdo_<name>`, or
`options.canvas`) and closes it afterwards (`close <canvas>`), also when a step fails, because an
account may hold only a few canvases at once. Pass `options.keep_canvas = true` to leave it open,
e.g. to inspect or edit it in the editor; later `verify.*` / `layout.export_gds` calls can then name
it as the layout path.

## Limits of the command API

* Custom netlists are local, client-side files. For `spec.netlist` (inline IR, written with the IR
  SPICE writer) or a local `spec.netlist_path`, the backend sends the text in the `files` object of
  the `/api/cmd` request (`{"command": "build aicdo_<name>.spice --process ...", "files":
  {"aicdo_<name>.spice": "<text>"}}`) with the `build` step only; the editor reads attached files
  before its library. Needs only URL + token (no login). Limits: the script plus files are at most
  2 MB (HTTP 413) and paths must be relative library-style names (HTTP 400). This needs an editor
  that accepts `files` on `/api/cmd`.
* The account library (Database > Your library) holds AICL parameters and cells (records, scripts),
  not netlists. `spec.netlist_path = "library:<path>"` still names an existing library file
  explicitly (nothing is sent); `layout.import_gds` reads such records.
* A local GDS cannot be imported into a canvas (`open --gds` needs an editor tab). It enters AICL
  as **abstract cells** of a top-level canvas (next section); place/route/export work on canvases.
  A GDS can be *verified* (`verify drc|lvs --gds`, see Placement handoff), and another
  backend's placement can be routed from its placement JSON.
* LVS of a canvas runs against the canvas's own netlist and ignores `netlist_path`; LVS of a GDS
  file uses `netlist_path`.
* Symmetry pairs and aspect ratio constraints are not mapped (noted in the result messages).
* Stage form: the cell generator `build` declares the device groups it builds
  (`constraint_fields(["matching_groups"])` with the styles `interdigitated` and
  `common_centroid`, no subcircuit path), so Cell creation > Parameters shows the group editor
  next to `process` and `arrange`. No other constraint kind is declared or shown.
* Newer editors add a structured `results` array to every reply (below). Older ones send only text
  lines; then DRC/LVS are parsed from `DRC clean` / `DRC: N violation(s)` / `LVS match` lines
  (no markers, no `on`/runtime).
* `export gds` returns the file base64-encoded in the reply (`files`) and also saves it in the
  library under `exports/`.

## Stage ops and canvases

The stage ops (`layout.create_from_netlist`, `layout.place`, `layout.route`) split `generate` into
separate steps on one canvas, so a design can run cell creation, placing and routing as stages.

* The canvas is `aicdo_<name>` (the design name), or `options.canvas`. The session LayoutRef
  (`kind=session, backend=aicl-copilot-studio, canvas=...`) is the only layout the editor can use: `place` and
  `route` reject a GDS or another backend's session ("needs a session ref from aicl-copilot-studio"), because the
  editor cannot load a local GDS. Other backends get a GDS from `layout.export_gds` first.
* Create options: `canvas`, `process`, `template` (an editor sample id instead of a netlist),
  `arrange` (`side by side`, the default, or `as built`). `build --no-place` piles every cell at
  the canvas origin; `side by side` then reads `ls cells` and applies one `place --from` that puts
  the cells in a wrapped, roughly square row (netlist order, 2 um gap, like native's
  `grid_instances`). No placer, no legalize; the saved preview GDS shows the arranged canvas.
  Placing re-places everything, so it is unaffected. The device-library import used by Placing and
  Routing builds `as built` (a placement follows anyway).
  Place options: `placer` (also `PlaceRequest.placer`), constraints become `group` commands.
  Route options: `router`, `reroute`, `export_gds` (plus `boundary`, `labels` for the export).
* **Saved GDS.** After every successful create / place / route the backend exports the canvas GDS
  into the job's run dir (reusing the GDS of `options.export_gds` or of the route handoff) and
  records it as the returned ref's `preview_path`. When the editor has restarted and the canvas is
  gone, `layout.export_gds` (and so DRC/LVS, preview and every other backend's export pre-step)
  falls back to that file with the message "canvas X is not open in the AICL editor; exported the
  GDS saved after job J". Without a saved GDS it fails with that reason and asks to run Placing or
  Routing with AICL again (which rebuilds the canvas). `core/flow.py` sends the file as
  `fallback_gds` and passes the backend's own message on. The saved GDS is the sign-off export
  (`export gds boundary=on labels=ports`: outline and port labels, so it can be verified; an
  editor that refuses those options gets the plain export).
* **Lost-canvas recovery.** The editor loses its canvases when it restarts, or when one is closed
  by hand. The flow keeps what is needed to go on, and the request carries it in generic fields
  (`stages.build_request`, `core/flow.py`); every recovery adds a `warning:` message.

  | Op | Lost canvas | Message |
  |---|---|---|
  | `layout.place` | rebuilt: device-library import when the layout has a library, else a fresh canvas from the netlist | `warning: canvas X is not open ...; recreated it from the netlist` / `rebuilt it from the device library` |
  | `layout.route` | rebuilt from `fallback_placement` (the design's current placing job's `placement.json`) with the route handoff (`place --from`; library cells when the layout has a library), same canvas name, then routed | `warning: canvas X was gone; rebuilt it from the placement of job J (positions as placed; AICL re-imports the cells)`. No placement: fails, "run Placing again" |
  | `verify.drc` / `verify.lvs` | run on `fallback_gds` (`verify drc\|lvs --gds`, uploaded in `files`) | `warning: canvas X is not open in the AICL editor; checked the GDS saved after job J`. No saved GDS: fails and says to rebuild or use another backend |
  | `layout.export_gds` | the saved GDS is copied | `canvas X is not open ...; exported the GDS saved after job J` |
  | `layout.release` | nothing to close | `canvas X is not open` (ok) |
  | `sim.run` on a session netlist | fails: the sim setup lives in the canvas | `canvas X is not open ...: run Routing (or Placing) with AICL again to rebuild it, then set up the sim`. The routed GDS cannot stand in: it enters a canvas only as an abstract block (pins and obstructions, no devices or sim setup) |
  | `generator.generate` | builds its own canvas (`--into new`), unaffected | none |

  LVS of the saved GDS compares the GDS top cell (the canvas) with the schematic, so the schematic
  is the design's netlist (the device library's LVS netlist when there is one) flattened, its top
  renamed to the canvas, and MOS X-cards written as M cards (the layout extraction yields
  transistors; an X card never matches). AICL's own placement round-trips through its
  `export placement` and the handoff: live on ota5t IHP, the three cells (grouped XM1_XM2,
  XM3_XM4 and XM5) came back at the same x/y (um, to 1 nm) and orientation; positions are shifted
  only when the placement's lower-left corner is not the canvas origin (no library). Live on ota5t:
  AICL cell -> AICL place -> canvas closed -> route (rebuilt) -> DRC clean, LVS match -> canvas
  closed -> DRC clean, LVS match on the saved GDS; native cell -> native place -> AICL route
  (library) -> canvas closed -> DRC clean, LVS match on the saved GDS, and a second route rebuilt
  the library canvas.
* The account holds only a few canvases (3). Create leaves its canvas open on purpose; free it with
  `layout.release`, `POST /api/v1/designs/{name}/release` (also clears `design.layout`), or by
  deleting the design (best effort: a failing release never blocks the delete).
* `place` drops existing routes; `route` without nets routes only the unrouted nets.

## Structured results

Every `/api/cmd` reply of a recent editor has `results: [...]`, one entry per check the script ran
(`drc`, `lvs`, `verify`, `sim`) with `command`, `check`, `on` (`server` | `runner`), `cell`,
`status`, `passed`, `message`, `runtime_s`. The client parses them into typed models
(`backends/aicl/results.py`) and the backend prefers them to the text lines:

* `verify.drc`: `total_violations`, `counts_by_rule`, `clean`; the message and the report
  artifact's metadata carry `on`, `backend` and `runtime_s` ("DRC: 412 violation(s) (klayout on
  runner, 5.3 s)").
* `verify.lvs`: `matched`, `verdict`, a summary of the first mismatches (`mismatches`, at most 200
  in the reply), `open_nets` and `schematic_source` in the metadata.
* Without `results` (older editors) the text parsers are used unchanged.

### DRC markers in the viewer

After a `drc` the backend writes `aicl_drc_markers.json` into the job's run directory: categories
(one per rule, `count` from `counts_by_rule`) with items whose boxes are converted from dbu to um
(`dbu_um`) as four-corner polygons. `GET /designs/{name}/layout/markers` reads a `.lyrdb` first and
falls back to this file, so the Verification stage's DRC tab shows AICL markers like KLayout ones.
The editor sends at most 2000 markers (`markers_truncated`; the category counts stay complete).

## Simulation (`sim.run`)

`sim` runs on a canvas of the editor, never on a local netlist. `SimRequest` options:

| option | meaning |
|---|---|
| `canvas` | open canvas to simulate (else `netlist_path`, as `session:<canvas>` or a bare name) |
| `sample` | an editor sample: `build --sample S; route; sim` in one script (a sample's sim setup lives only in its build's session); the canvas is closed afterwards unless `keep_canvas` |
| `testbench` | class from `sim list` (also listed in `backends probe aicl-copilot-studio` details); needed for a canvas that was not built from a sample in the same script |
| `role`, `bias` | `PORT=ROLE, ...` / `PORT=VALUE, ...` (`--role`, `--bias`) |
| `param.<name>` | testbench parameter, e.g. `param.cload=200f` |
| `post` | `--post`: LVS + KPEX + join, metrics before and after (`layout_only` for after only) |
| `parasitics` | `on` (default) \| `off` (devices only) \| `r` (wiring R only) \| `c` (C only, wiring shorted); `parasitics=<mode>`, only with `post` or `layout_only`; the reply's dropped C/fF is added to the messages |
| `on` | `runner` or `server`; without it the editor decides (its default for your account) |

`SimRequest.corner` becomes `--corner`. The result IR: `measures` holds the pre-layout metrics
under their names (`gain_db`, `ugb_hz`, `pm_deg`, `noise_in_uvrms`, `power_uw`, ...), post-layout
ones as `post_<name>`, the change as `delta_<name>`, and integrated noise totals; `waves` become
waveform datasets/CSVs (`op`, `ac`, `dc`, `tran`, `noise`; post-layout vectors end in `@post`) and
preview traces for the sim charts. Failed specs and errors of either stage fail the result. An
editor without structured `sim` results gives an error.

## Runner status and probe

`aicdo backends probe aicl-copilot-studio` (and `backends --probe`, the Backends page) adds
`GET /api/runners/status` to the probe details: `runners.paired`, `runners.online`,
`runners.checks` (where `verify` and `simulate` run: `server` or `runner`), `runners.can`, and per
runner `name`, `online`, `busy`, `version`, `platform`, `last_seen`. Editors without the endpoint
(404) report `runners.available = false` with a reason; that is not an error. The details also list
the `testbenches` of `sim list`.

## Processes

`PROCESS_MAP` (`commands.py`) maps the design PDK to the editor's process: `ihp-sg13g2` ->
`ihpSG13G2`, `sky130A` / `sky130` -> `sky130A` (`ls processes` lists them). Verified live on
sky130A (08.11.26): the 5T OTA through create, place, route (+ export), the editor's DRC (clean)
and LVS (match), KLayout DRC 0 / LVS match on the exported GDS, and `sim.run` with the `ota5`
sample (gain 46.6 dB, UGB 3.27 MHz, PM 46.9 deg).

## Placers and routers (algorithm catalogue)

`options schema` returns every placer's and router's settings as JSON. The backend turns it into
`AlgorithmInfo` entries (`GET /backends/aicl-copilot-studio/algorithms?kind=placer|router`, `aicdo backends
algorithms aicl-copilot-studio --kind router --name ATLAS_ROUTER`): choices become JSON Schema `enum`, min/max
`minimum`/`maximum`, help `description`. RCA_PLACER and ATLAS_ROUTER are the defaults. The schema
is cached for 60 s; an editor without `options schema` gives an empty list.

Choose the algorithm with `placer` / `router` (`PlaceRequest.placer`, `RouteRequest.router`, or
generate options) and give its settings as `placer.<key>` / `router.<key>` options. They are
checked against the schema (unknown key, out of range, not in the choices: refused with the
allowed values) and passed as `key=value` words, quoted for the command language, e.g.
`router.symmetric_nets = "inp,inn; outp,outn"` becomes `symmetric_nets='inp,inn; outp,outn'`,
`router.power_mode = "rail"` becomes `power_mode=rail`.

How the editor's option kinds appear in the form schema (checked live against ATLAS_ROUTER, 35
options, and RCA_PLACER, 26): `bool` is a boolean (checkbox), `choice` an `enum`, `int` / `float` a
bounded number, `pairs` one string (`a,b; c,d`), `list` / `layers` a string array. A choice of
`[true, false, "observe"]` (`matched_symmetric_nets`) is the enum `on|off|observe`; a choice of
just `[true, false]` is a boolean. A request option may be an array (`router.layers =
["Metal4", "Metal5"]` becomes `layers=Metal4,Metal5`) or, for `pairs`, an array of pairs; the
request `options` accept scalars and lists of scalars. The web form groups the options into
General / Power rails / Symmetry / Vias / Metals / Advanced from the editor's `section` and the key.

`layout.create_from_netlist` with `options.export_gds=true` also exports the new (unplaced) canvas
as GDS (an artifact); "Create with all backends" uses it, with its own canvas `aicdo_<design>_cells`
so the design's canvas stays, to show the devices as the editor builds them.

## Placement handoff

**Export.** After `layout.place` the backend runs `export placement` (`aicl.placement/1`, dbu) and
converts it to `placement.json` (artifact kind `placement`; `source.backend = aicl-copilot-studio`). AICL cells can
group devices (`XM1_XM2`, a differential pair or mirror built by `build`), and neither the export
nor `ls cells` gives per-device offsets. The backend gets them with `duplicate CANVAS CANVAS_split;
split GROUP; ls cells; close CANVAS_split` (the working canvas is untouched): the members come out
left to right, each at its own width, starting at the group's corner. Those positions are what
`split` makes, not the group's internal layout (the group is narrower: shared diffusion), so
`source.groups[].method = "split"` and the note says so. If `split` fails the group stays one entry,
`resolved: false`.

**Route a foreign placement** (`layout.route` with `placement_path`, stage param
`placement_from`): `build ... --no-place --into new` on a fresh canvas `aicdo_<design>_ho`
(`options.canvas`), `ls cells`, then each cell gets a position from the per-device ones
(`ir.handoff.group_positions`): a group cell takes the lower-left corner of its members' union box
when they share one orientation (up to a left-right flip), touch within `options.adjacency_um`
(0.5) and form a compact block; otherwise the stage fails with the reason, and
`options.split_groups=true` splits the groups into one cell per device first. Then
`place --from aicdo_placement.json` (rows `name, x, y, orient`, shifted so the lower-left is 0,0),
`ls cells` for the overlap check (reported as `WARNING: n overlapping AICL cell pair(s)`, since
native/ALIGN device sizes differ from AICL cells), optional `legalize` (`options.legalize=true`),
`route` (`router`, `router.*`), optional `drc` / `lvs` (`options.drc`, `options.lvs`) and
`options.export_gds`. The canvas stays open (release it as usual); a refusal closes it.

**Route on the producer's device cells (device library).** When the request's layout carries a
device library (`req.layout.device_lib`; native and MAGICAL on IHP produce one, and the flow passes
`design.layout` with `placement_path`) and the placement was made on those cells
(`ir.handoff.library_fits`: every library instance has an entry of its own whose box size is the
library block's), the handoff does not rebuild devices. It imports the library's device cells as
abstract cells (`_import_library`, shared with `_place_library` for Placing: one abstract and
one-device subcircuit per distinct device, `devices_pins.gds`), builds the canvas from the library's
top netlist, and puts **each device at the producer's exact position and orientation** with one
`place --from` row per cell (no group mapping, no shift to 0,0, no overlaps unless the producer has
them). Then `route` and the rest as above. Messages: "routes the native placement on the native
device cells (abstracts from the device library) in AICL canvas ...". ALIGN produces a library too (primitives as multi-device cells, see [align.md](align.md)), so an
ALIGN placement is routed on ALIGN's own cells (`routes the align placement on the align device
cells ...`; one cell per library instance, e.g. `X_XMN2_XMN3`). Without a library (BAG, the mock
PDKs, old designs) or when the placement is not on the library's cells (an ALIGN placement on a
design whose layout has another producer's library), the behaviour is the fresh-canvas one above,
with a `warning: <producer> left no device library (or: the placement does not fit the device
library): AICL rebuilds the cells with its own devices and copies the positions; the routed cells
are not <producer>'s` message and the same `WARNING:` in the Routing backend list reason. The Routing backend list shows the same wording
(`core/stages.py: _HANDOFF_WHAT_LIB`).

Positions line up with the producer's GDS: a placement entry's x, y is the lower-left of the
oriented box `[0, w] x [0, h]` taken from the device cell's *origin* (the box includes a margin
around the shapes: native NMOS shapes span 150..3110, box 3260), while AICL positions an abstract
by the lower-left of its *shapes*. The row is therefore the lower-left of the placed shape box
(`ir.physical.transform_rect` of the cell's shape box, read with `ir.gdsbbox` from the library
GDS). Checked live on ota5 IHP (native rows and MAGICAL IdeaPlaceEx, plus a hand-set MX / MY / R180
placement): the instance transforms in the exported AICL GDS equal those in the producer's
`placed.gds` (`r0 3260,0`, `m0 1880,8705`, `m90 5575,9200`, `r180 7020,21865`); the shapes of the
device cells are identical, AICL adds only routing. The device sizes are the producer's, so no
overlap warnings. A size mismatch between the AICL cell and the shapes is reported as a warning.

Live on ota5 IHP (library path): native rows placement -> AICL ATLAS and MAGICAL IdeaPlaceEx
placement -> AICL ATLAS: "routed 8 terminal(s) with ATLAS_ROUTER", no overlaps, KLayout DRC 0
violations, AICL LVS match (klayout LVS of the exported GDS maps the canvas top cell name to the
schematic's, see docs/pdks.md "Top cell names").

Live on ota5 IHP: native anneal placement -> AICL ATLAS: 2 overlapping pairs before `legalize`,
none after; AICL DRC clean, LVS match; `export gds` then KLayout DRC 0 and LVS match. ALIGN
placement -> AICL: 1 overlap (XM3_XM4/XM5) before `legalize`, DRC clean, LVS match.

**Verify any GDS.** `verify.drc` / `verify.lvs` accept a GDS file path (`layout_path`): the file is
attached as base64 (`files: {"aicdo_x.gds": {"encoding": "base64", "data": ...}}`, 16 MB in all)
and run as `verify drc --gds F [--top CELL] [--process P] [--on server|runner]`; LVS also attaches
`netlist_path` (`--netlist`; use the native `netlist_lvs.sp` with M cards) and needs the device
recognition layers plus port labels on the pin layers. `options.on` picks the side. DRC markers
go through `aicl_drc_markers.json` as before. Native-routed ota5 GDS: AICL LVS match (klayout on
runner), DRC 12 against 5 from the klayout backend: the same M2.b 4 / V2.b 1 plus M2.d 6 and
M3.d 1 (minimum metal area), which are in `sg13g2_maximal.drc`; the runner uses the extended deck,
the AICDO default deck does not. A GDS cannot be imported into a canvas for AICL routing; the
handoff uses the placement JSON instead (or, for a finished cell, an abstract block, below).

## This machine ("s", 08.11.26)

The installed editor services here (8781, 8790, 8792, 8794) run older builds without `files` or the
AICL Runner. Use the editor's `dev` build (client-runner merged into dev), served by the AICL Web Editor manager session:

```toml
[backends.aicl-copilot-studio]
url = "http://127.0.0.1:8796"   # test instance, may restart briefly on deploys
token = "aicl_..."              # scopes read/edit/flows; keep it in the gitignored project config
```

* `/api/cmd` accepts `files` (2 MB total; library-style relative names, at most 4 folders deep).
* `drc` / `lvs` run on the paired AICL Runner (`aicl-runner serve`) and reply with the same
  `DRC clean` / `DRC: N violation(s)` / `LVS match` lines; `drc|lvs|verify --on server|runner` picks
  the side explicitly.
* Channel dev: no canvas, session or rate limits. Hosted tiers: basic 3 canvases / 60 cmd/min,
  standard 4 / 90, pro 6 / 120; one request at a time per token.
* Verified 08.11.26: `tests/integration/test_aicl.py` 5 passed; ota5 staged through AICL
  cell/place/route, KLayout DRC 0 violations, AICL LVS match, shown in the layout viewer.
* The editor repo is not modified from this workspace; requests go to the AICL Web Editor manager.

## Abstract cells: layouts made elsewhere

AICL places and routes GDS cells produced by the native engine, BAG, ALIGN, KLayout or a standard-cell
library as fixed **abstract cells** (pins and obstructions come from the GDS). The top netlist
instances their subcircuits; AICL places the blocks and routes the nets between them.

An abstract block (`aicdo.ir.abstract.AbstractBlock`) names:

| field | meaning |
|---|---|
| `cell` | the cell in the GDS |
| `design` | the abstract's design name in the editor account; default from the `abstract_name` setting, `{cell}__{process}` (see "Design names") |
| `taps` | `false` when the cell holds transistors but no substrate/well taps of its own: `lvs_mode=auto` then goes straight to flat LVS (default: unknown) |
| `gds_path`, `netlist_path` | the GDS and the SPICE/CDL file holding the subcircuit (the whole library file is fine; pick cells by name) |
| `subckt` | the subcircuit the cell stands for, when its name differs from `cell` (`CELL=SUBCKT`) |
| `ports` | `{subckt port: GDS pin label}` for ports that differ (`abstract bind`) |
| `from_design` | instead of files: another AICDO design (its GDS layout and netlist) |
| `replace` | import again when an abstract design of that name exists (a regenerated cell) |
| `substrate_nodes` | subcircuit nodes that are the process substrate: a body node with no GDS pin (a resistor's `B`), or a port that ties the substrate (an NMOS bulk with a guard ring). Opt-in, nothing inferred. Sent as `abstract import ... --substrate B` (cells with the same list share one command) and `abstract bind NAME --substrate NODES` for a reused cell whose nodes differ, only when `help abstract` lists `--substrate`; otherwise a `warning:` says the body nodes cannot be bound. The flag name is provisional until approved: the gate is `AiclBackend._has_substrate`, the builders are `commands.substrate_flag` / `bind_substrate_command` |

Where a design declares them:

* `abstracts` on `generator.generate` and `layout.create_from_netlist` (a typed list, not an
  `options` entry: `options` only holds scalars). The backend prepares the blocks, then builds with
  `--abstract NAMES`, so exactly those designs are bound (without blocks `build` still picks
  matching abstract designs of the account on its own). The `layout.route` placement handoff
  (`placement_from`) builds its fresh canvas without abstracts.
* `layout.import_gds` with a `.gds` path: `abstracts` (or `top_cell`, one cell) imports them;
  with neither, it only **scans**: `cells` lists the GDS top cells and a `warning: no matching
  .subckt` message names those the `netlist_path` lacks. Nothing is built; the abstracts live in the
  editor account (`ls designs`), not in the design's layout, so the stage action `cell:import_gds`
  is not used for this.
* `Design.abstracts`: the stage runner passes them to the cell (`from_netlist`) and generation
  stages. Declare them with `aicdo design abstract NAME --cell C --gds F --netlist N [--subckt S]
  [--port SUBCKT_PORT=GDS_PIN] [--replace]`, `... --from-design OTHER`, `--clear`, or
  `PUT /api/v1/designs/{name}/abstracts` (also `AicdoClient.set_abstracts`). A block `from_design`
  uses that design's `gds` layout and netlist (`top` as the subcircuit when it differs from the
  cell) and always replaces an older import; the other design must have a GDS layout (a native,
  BAG, ALIGN or KLayout result, or an AICL canvas exported with `export_gds`).

Per group of blocks sharing a GDS and netlist the backend runs:

1. `abstract scan --gds G --netlist N --process P` (the files travel in `files` of the request: the GDS
   as `{"encoding": "base64", "data": ...}`, the netlist as plain text; the editor now also reads a
   netlist sent as base64 text, which AICDO does not need). A cell missing in the GDS, or a subcircuit missing in the netlist, is an error
   naming the cells or subcircuits that exist.
2. `ls designs`; an existing abstract design is reused (a note says so) unless `replace`, which runs
   `design delete DESIGN` first. A non-abstract design with the same name is an error.
3. `abstract import DESIGN=SUBCKT ... --gds G --netlist N --process P`, then `abstract bind DESIGN SUBCKT
   PORT=PIN ...` for blocks with `ports`.
4. `ls designs` again to compare the abstract's terminals with the subcircuit's ports (after the
   port map). A port without a GDS pin is an error (`subcircuit ports without a GDS pin label (IN ->
   IN) ... Map them with ports`), a GDS pin without a port a warning. A `build` that still fails
   with "nets name terminals their cells do not have" is reported with a hint that the abstracts did
   not bind.

Then `build ... --abstract NAMES`, `legalize`, `route`, optional `drc` / `lvs` (`options.on =
runner` runs them on the runner, the same `on` as `verify.drc` / `verify.lvs`), `export gds`, as for
any generate. The export holds the abstract cells' GDS inside the top cell (named after the canvas,
`aicdo_<design>`).

**Open nets fail the route.** A `route` reply that says `not routed: VDD, N1` makes the result
`ok=False` (`aicl route failed: N net(s) not routed: ...`, `metrics.unrouted`); the canvas and GDS
are kept (`parsers.unrouted_nets`; `_route`, `_route_handoff`).

## Placing a device library

**Position convention of the exported placement.** AICL reports an abstract's position as the
lower-left of its *shapes*, but a library producer's `placement.json` (native, MAGICAL) means the
lower-left of the oriented box `[0,w]x[0,h]` from the device cell origin (margin included: NMOS
shapes 150..3110 in a box of 3260). So `_place_library` rewrites the exported file with
`ir.handoff.shape_box_to_origin_box` (inverse of the `_library_rows` rows of the route handoff; sizes
become the library block's, `source.shapes_checked = true`). Native routing of it then needs no
shift, and native -> AICL -> native keeps every position. Without it, every device was shifted by its
margin (live on ota5 IHP: +150 nm NMOS, +310 nm PMOS; native legalise then moved 3 of 5 devices by
several um). Native judges such a placement by the device *shape* boxes (AICL's placer already
keeps the shapes apart; its margin boxes may overlap) and legalises only when shapes overlap.

`layout.place` on a layout that carries a device library (made by the native engine or MAGICAL, see
"Device library" in [../architecture.md](../architecture.md)) needs no AICL cell: the library is
imported as abstract cells and AICL places it with its own placers.

1. A subcircuit per distinct device cell is written from the library (`device_abstracts.sp`:
   `.subckt <device cell> D G S [B]` with the device card; a tied device has no `B` pin, its bulk
   card node is the source; a multi-device cell, e.g. an ALIGN differential pair, has one card per
   member of `LibraryDevice.members`). The terminal names are the abstract's pin labels.
2. The labelled GDS of the library (`devices_pins.gds`: the same cells with a text label on every
   pin shape, written at cell creation; the plain `devices.gds` has no labels) is imported with the
   usual machinery: one `AbstractBlock` per device cell, per-process design names
   (`<cell>__<process>`), `pin_join = must_join` for pins that sit on several metal pieces.
3. The top netlist (`device_library_top.spice`) calls those subcircuits with the library's
   instance names and nets; `build ... --no-place --abstract NAMES` builds the canvas
   `aicdo_<design>`, then `place` / `legalize` run as for any AICL placement and the placement is
   exported (`placement.json`, converted to the producer's convention, see below). The result is an ordinary AICL session layout (still carrying
   `device_lib`), so route / export / verify continue as usual and a later native or MAGICAL place
   still places the library.

Verified live (the AICL test instance, IHP `ota5t`; sky130A not tried): native create, AICL place (3 device
cells, 5 instances, no cell rebuilt), AICL route with `export_gds`, KLayout DRC 0 violations, KLayout
LVS match (the klayout backend renames a copy of the LVS netlist's top subcircuit to the canvas
name `aicdo_ota5t`, which is the GDS top cell), AICL LVS match (`tests/integration/test_aicl.py::test_place_and_route_a_native_device_library`).
Routing a placement onto the library's cells (`placement_from`) is the library path described under
"Route on the producer's device cells" above; a placement that does not fit the library falls back
to AICL's own cells with a warning.

### Flattened abstract netlists (`flatten_abstract_netlists`, fallback)

Editors older than aicl 7acff64b took an abstract's reference subcircuit as only the named
`.subckt` block: the subcircuits it instances (BAG's `nmos4_standard_w80_l26_seg2`, ...) were not
copied in, so the hierarchical LVS mismatched. aicl 7acff64b and later copy every child subcircuit
transitively; for a `CELL=SUBCKT` import (the cell named differently from its subcircuit, which is
what aicdo's per-process names do) the editor needs 08.11.26.40 or later. Abstracts imported on an
older editor need one `abstract bind <design> <subckt>` (or `replace`) to rewrite their netlist.
With those, the setting is **off by default** (verified live on a nested inverter, hier LVS match). With `flatten_abstract_netlists = true` in
`[backends.aicl-copilot-studio]` (or the request option of that name) AICDO flattens such a subcircuit to leaf
devices (parameters evaluated, `'w*nf'`) in a copy of the netlist under the run directory
(`flat_abstracts/`) before the `abstract import` / `bind`, the build and the flat-LVS netlist, for
every abstract, split or not. A flat subcircuit and its file are sent byte-identical, the source
netlist is never touched and the other subcircuits of the file stay. A message reports it
("abstract <cell>: flattened nested subckts (aicl workaround)"). Remove the option once the older
editors are gone. Cells relabelled by `pin_join = relabel` (below) are always flattened, whatever
this option says: their bulk terminals sit inside the child subcircuits.

### Same-named pins on separate metal (`pin_join`)

Some cells (BAG's) tie same-named supply pins by label only: the VDD rail and the VDD tap wires
all carry the label `VDD` and no metal joins them. `abstract import` makes one terminal per label
name, so the router treated it as connected, landed on one piece and left the taps open. The
setting `pin_join` (`[backends.aicl-copilot-studio]` or the request option) picks the remedy:

| `pin_join` | what happens |
|---|---|
| `must_join` (default) | the editor joins the pieces inside the cell (`--must-join`, below) |
| `relabel` | AICDO relabels the extra pieces itself (the older workaround, below) |
| `off` | nothing; the tap pieces stay apart (LVS mismatches for BAG cells) |

`split_label_pins = false` (the old setting) is an alias for `off`; `split_label_pins = true`
leaves the default. `pin_join` wins when both are given, and a request option wins over the
backend setting. Both modes need KLayout and the PDK root to find the pins (otherwise a note says
they were not checked and the cells are imported plainly).

**`must_join`.** Per abstract block AICDO runs the same KLayout analysis as for `relabel`
(`layout.pin_pieces`: the cell's connectivity on the PDK's routing layers and vias, listing each
label name whose labels sit on more than one piece), but changes no file: no relabelled GDS, no
extra ports, no top-netlist rewrite, and the netlist is sent as it is (apart from the optional
`flatten_abstract_netlists`). The names go to the editor:

* `abstract import CELLS --gds F --netlist N --process P --must-join VDD,VSS` (one import per
  distinct set of pins);
* an already-imported (reused) abstract is compared with the `must-join` column of `ls designs` (`join_pins` on older editors; both are read)
  and gets `abstract bind NAME --must-join VDD,VSS` when they differ (`none` clears them), so
  `replace` is not needed to change this. When `ls designs` lists neither
  (aicl 71f91651 does not, see the issues below) the pins are unknown and AICDO binds whenever
  pins are wanted, and clears them (`--must-join none`) when a design known to have some is no
  longer wanted.

The editor answers one line per pin. AICDO turns them into messages: "abstract NAME: pin(s) VSS
joined inside the cell (must-join)", or for the warn-level "Abstract cell (NAME): join_pins VDD:
N groups of its pieces could not be joined inside the cell ..." the message
"warning: abstract NAME: pin VDD: N groups ... could not be joined ...". The editor repeats the
warning on every `build`; AICDO reports it once. A pin the editor cannot join falls back to
`relabel` for that pin, automatically ("note: falling back to pin_join = relabel for NAME (VDD)"):
the extra pieces of just that pin are relabelled in a copy, its ports are added, the cell is
imported again with `replace` and `--must-join` for the pins that did join, and the top netlist
gets the extra ports. If relabelling is impossible too, a warning says which pins stay apart.

`abstract import` answers `ok: false` when any cell fails, with "N cell(s) not imported: X, Y" as
the last line (cells that did import stay imported). AICDO raises an error that names the failed
cells (and the ones that did import); the client returns such a reply as it is, so the lines are
read. An older editor answers ok with an error line instead, which is handled the same way. A
skipped cell (its design exists) is a warning, not a failure.

An editor without must-join (its `help abstract` lacks `--must-join`, or `abstract import` answers
"unknown option --must-join") gets `relabel` for all pins, with a note. Only when pins are to be
joined: a cell without split pins never asks the editor.

Forced flattening: `relabel` flattens the subcircuit because the bulk terminals to move sit inside
child subcircuits. `must_join` moves nothing, so it never flattens by itself (only
`flatten_abstract_netlists` does); the relabel fallback of a pin still flattens that cell.

**`relabel`** (workaround for editors without must-join). Per abstract block, from aicdo's
copies only (the source GDS and netlist are never touched):

1. The KLayout analysis above finds the label names with several pieces.
2. The piece with a label on the topmost metal (the rail) keeps the name; the labels of the others
   become `NAME__1`, `NAME__2`, ... in a copy of the GDS under the run directory
   (`split_pins/`; the cell is flattened there).
3. The subcircuit text sent to AICL gains the ports `NAME__k`. A subcircuit that instances other
   subcircuits (BAG's `XN ... / nmos4_...`) is flattened to leaf devices with parameters evaluated
   (`'w*nf'`), always: the bulk terminals to move sit inside the child subcircuits (with aicl
   f60715b1 an unflattened split cell's hierarchical LVS still mismatches). The bulk
   (4th) terminal of each MOS device on `NAME` moves to `NAME__1` (the tap wires contact the
   well/substrate; source and drain stay on `NAME`). Geometry of the device layers is not looked
   at, so with several tap pieces all bulks go to `NAME__1` and the other added ports have no
   device (LVS accepts that). Pins that are no port of the subcircuit are not split (a warning).
4. In the top netlist AICDO sends, every instance of the cell gets `NAME__k` connected to the net
   of `NAME`, so the router sees several pins on that net and joins them. The flat LVS netlist uses
   the same rewritten texts.

A message per split pin reports it ("abstract aicdo_inv_tap_ihp: split VDD into 3 pins (VDD,
VDD__1, VDD__2)"). Cells whose labels are all connected (IHP std cells, native ota5) are not
changed. An abstract design already in the account from before the split is not reused: the
error says to set `replace`. Not handled: a top netlist that is not a local file or inline netlist
(a `library:` file or a sample) gets a warning; pieces tied only through diffusion or poly (not
metal) count as separate.

### Design names

The editor keeps **one design namespace per account, shared by all processes**: an IHP-imported
`ota5t` was picked up by a sky130A build of another `ota5t`. Builds now refuse an abstract of
another process ("ota5t is an abstract cell of ihpSG13G2, not sky130A", reported by AICDO with a
hint), and the automatic pick skips them. So every abstract gets a per-process design name:
`{cell}__{process}` (`ota5t__sky130A`, `sg13g2_inv_1__ihpSG13G2`). The scheme is the backend setting
`abstract_name` (`[backends.aicl-copilot-studio]`, fields `{cell}`, `{subckt}`, `{process}`; `"{cell}"` restores plain names)
and a block's `design` overrides it. The GDS cells are renamed to the design names in the copy that
is sent (the file on disk is not touched), the import is always `DESIGN=SUBCKT` so the subcircuit
still binds, and `replace` deletes that design name only. Designs of the old plain names that earlier
versions imported stay in the account; nothing deletes them.

### LVS mode (`options.lvs_mode`)

With `lvs: true` on `generator.generate`, `lvs_mode` selects:

* `hier`: the runner's `lvs` on the canvas (as before).
* `flat`: AICDO flattens the top netlist plus the abstracts' subcircuits to transistors
  (`flat_lvs.spice` in the run dir; internal nets `inst.net`, devices keep their letter, e.g.
  `MX1.1`) and runs `verify lvs --gds <exported GDS> --netlist <flat netlist> --top <canvas>`, which
  needs no open canvas.
* `auto` (default): hierarchical, and flat when it mismatches or when a block says `taps: false`.

The result messages end with `LVS mode: hier|flat`, and the artifacts' metadata has `lvs_mode`. When
auto falls back, a message `hierarchical LVS <verdict>; retrying flat` precedes it. Flat needs a
local top netlist (or inline netlist) and a netlist for every abstract; otherwise a message says
flat LVS was not possible. Flat checks only connectivity of the layout; use it when the hierarchical
check cannot work because a cell has no substrate/well taps of its own: AICL joins the bulks only
one level up, so such an abstract does not match hierarchically (flat does). The sky130 deck now
flattens an abstract whose layout has more pins than its subcircuit; the IHP deck does not yet, so
an IHP abstract needs its taps inside, which the native cells have (the newer editor, aicl e0994b5d, flattens IHP abstracts as sky130 does).

Live results (editor 9d11c41 / aicl 5c66ccbf on 8799, `tests/integration/test_aicl.py`; "AICL" = the runner's own
check, "KLayout" = aicdo's KLayout backend, default deck, on the exported GDS):

| top | abstracts | AICL DRC / LVS | KLayout DRC / LVS |
|---|---|---|---|
| IHP, 3 instances | `sg13g2_inv_1`, `sg13g2_nand2_1` (PDK GDS and CDL) | clean / match (hier) | 0 / - |
| IHP, 2 instances | `sg13g2_inv_1` bound as `myinv` with `ports IN=A OUT=Y` | clean / match (hier) | - |
| sky130A, 2 instances | native-generated ota5 (routed GDS, `netlist_lvs.sp`) | clean / match (hier) | 0 / match |
| IHP, 2 instances | native-generated ota5 | 6 (density rules M2.d 4, M3.d 2, also for the cell alone) / match (hier; flat too) | 0 / match |
| IHP, 2 instances | BAG tapped inverter (GDS and CDL), `pin_join = must_join` (VDD and VSS joined by the editor, aicl 7e7287fe+; before it VDD fell back to relabel) | clean / match (hier) | 0 / match (no `implicit_nets`) |
| IHP, 2 instances | BAG tapped inverter, `pin_join = relabel` | clean / match (hier) | 0 / match (no `implicit_nets`) |
| IHP, 2 instances | BAG tapped inverter, `pin_join = off` (or `split_label_pins = false`) | clean / mismatch (hier and flat) | - |

Limits seen:

* Native cells: the port labels used to sit on the first-metal pin strip of the first pin, under the
  cell's own Metal2-4 routing, and every internal net was labelled too (IHP). The router of the
  enclosing layout found no access to `vss` (`not routed: vss`, `port ... <-> VSS: NoLayoutPin`)
  and both LVS mismatched. The native engine now labels only the circuit's ports, each on its
  topmost routed metal (see `docs/backends/native.md`); that alone made the IHP pair route and match.
  Missing taps were not the cause: every native device carries its own bulk tap, wired to the net.
* IHP native ota5, AICL DRC: the runner's IHP deck reports 6 density violations (M2.d, M3.d) on
  these small cells, the cell alone too; aicdo's KLayout deck finds 0.
* BAG's IHP cells tie `VDD`/`VSS` by label name only; `pin_join` (above) makes the
  tapped-inverter pair route, and match LVS (table). With `pin_join = off`
  the AICL LVS mismatches (hier and flat), also on editor aicl e0994b5d where IHP LVS flattens
  abstracts with more layout pins than subcircuit ports.
* The sky130A runner deck used to read X-card W/L in metres, so `XM... w=4u` never matched; fixed in
  aicl 5c66ccbf (no `M`-card rewriting in AICDO).
* A renamed abstract (`CELL=SUBCKT` plus `ports`) keeps LVS (match above).
* Pins come from the GDS pin labels only. The request body carries the whole GDS and netlist
  (base64), so a very large library file is slow to send; export just the cells you need
  (`layout.export_gds` with `cell` on the KLayout backend writes one cell).

UI: the web UI does not yet offer abstract blocks (follow-up: a block editor on the Cell stage page
next to the Routing "Placement source" picker); declare the blocks with the CLI or the API.
