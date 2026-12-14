# Plugins: placers, routers and constraint finders

A plugin is a small Python class that AICDO discovers, shows in the CLI/API/UI and runs on a
neutral data format. Write a placer, drop it into `<project>/plugins/`, and it runs on real
designs and is compared with other placers by `aicdo bench`. This is aicdo's research use: the
[native layout engine](backends/native.md) turns a design into a problem (`PlacementProblem`,
`RoutingProblem` in `aicdo.ir.physical`) and runs *any* registered plugin on it; the algorithms
are not part of any backend. The reference plugins (`rows`, `anneal`, `maze`, `pairs`) are
ordinary plugins that ship with AICDO to copy from.

```
aicdo plugin new placer myplacer     # writes plugins/myplacer.py (works as is)
aicdo plugins list                   # myplacer shows up, with any load error
```

## Kinds

| kind | method | input -> output | stage |
|------|--------|-----------------|-------|
| `placer` | `place(problem, options, ctx)` | `PlacementProblem` -> `Placement` | placing |
| `router` | `route(problem, options, ctx)` | `RoutingProblem` -> `Routing` | routing |
| `constraint_finder` | `find(netlist, ctx)` | `Netlist` -> `Constraints` | netlist |

Every plugin has `name`, `version`, `title`, `description`, an optional `provider` (who offers it in
the Backend select of Placing / Routing: a backend id such as `magical`, which then merges with that
backend's own engines, or a name such as `aicdo`; default: its group), an optional `group` (the picker
group; default by origin: "Project plugins", "Config plugins", "Installed plugins", "Worker
plugins") and a pydantic `Options` model (the UI builds
its form from the model's JSON schema). Constraint finders take no `options` argument; their
options are `ctx.options`. `PluginContext` carries `project_root`, `run_dir`, `pdk`,
`pdk_root`, `settings`, `options`, and `log(line)` / `progress(fraction, message)`.

## Where plugins come from

Later sources shadow earlier ones with the same kind and name.

1. **Entry points** in the groups `aicdo.placers`, `aicdo.routers`,
   `aicdo.constraint_finders` (name = entry point name, value = class).
2. **Config paths**: `[plugins] paths = ["/shared/plugins", "/x/one.py"]` in `aicdo.toml`
   (files or directories of `*.py`).
3. **Project files**: `<project>/plugins/*.py`, using the decorators `@placer("name")`,
   `@router("name")`, `@constraint_finder("name")`. Files starting with `_` are skipped. A file
   is re-imported when its modification time changes, so saving is enough (or
   `aicdo plugins reload`, `POST /api/v1/plugins/reload`).
4. **Workers**, for code that needs another interpreter (an old Python, a research venv):

   ```toml
   [plugins.magical-ideaplace]
   python = "/opt/magical/venv/bin/python"
   kind = "placer"                       # optional; learned from the worker otherwise
   factory = "my_pkg.mod:IdeaPlace"      # or: file = "/path/plugin.py"
                                         # (neither: the name is looked up in that
                                         #  interpreter's entry points)
   ```

   AICDO starts `python -m aicdo.plugins.host` there and speaks the worker JSON-RPC of
   `aicdo.core.worker` (methods `describe`, `run`, `shutdown`; `log`/`progress`
   notifications). That interpreter must be able to `import aicdo` (Python >= 3.11, pydantic
   v2). For an older interpreter, write your own host that speaks the same four methods and
   exchanges the JSON of the IR models. `WorkerClient(command=[...])` starts such a host
   (MAGICAL's py3.8 host: `docs/backends/magical.md`, plugins `magical.ideaplace` and
   `magical.anaroute`).

Discovery is lazy and fault tolerant. A broken plugin (syntax error, failing import, failing
constructor, dead worker) is listed with its `error` and the rest keep working. A broken file
whose kind is unknown is listed under every kind filter.

Listing: `aicdo plugins list [--kind placer] [--json]`, `GET /api/v1/plugins?kind=` (name,
kind, origin = `entry_point | project_file | config_path | worker`, version, description,
`options_schema`, `error`, `source`), and the client methods `plugins(kind)` /
`reload_plugins()`.

## Obtaining and running a plugin from code (backends)

```python
from aicdo.plugins import PluginContext, get_plugin_registry

reg = get_plugin_registry(ctx.project_root)          # the engine's registry for the project
plugin = reg.get("placer", "rows")                   # raises PluginNotFound / PluginLoadError
placement = reg.place("rows", problem, {"gap_um": 1.0}, PluginContext.from_backend(ctx))
routing = reg.route("maze", routing_problem, {}, plugin_ctx)
constraints = reg.find("pairs", netlist, None, plugin_ctx)
```

`reg.run(kind, name, request, options, ctx)` works for any kind (custom ones too): it parses
`options` with the plugin's `Options` model, calls the kind's method and validates the result.

## The physical IR (`aicdo.ir.physical`)

All coordinates are integers in database units: `Tech.dbu_per_um` per micrometre (1000 for
IHP SG13G2). Models are plain pydantic; `model_dump(mode="json")` is the wire format, and
`aicdo.ir.physical.export_schemas()` / `write_schemas(dir)` give the JSON schemas
(`Tech`, `Block`, `PlacementProblem`, `Placement`, `RoutingProblem`, `Routing`, `Constraints`).

- `Tech`: `dbu_per_um`, `manufacturing_grid`, `layers` (bottom to top: `name`, `gds_layer`,
  `gds_datatype`, `direction`, `pitch`, `track_pitch`, `width`, `spacing`, `offset`), `vias`
  (`name`, `lower`, `upper`, GDS numbers, cut size/spacing/enclosures), `boundary_layer`,
  `mock`. `layers` also carry `spacing_table` (width-dependent spacing), `max_width`, `min_cut_width`. `pitch` is the first pitch value of the tech LEF; `track_pitch` is the distance
  between adjacent tracks of the layer. Build it with
  `tech_from_pdk(load_pdk("ihp-sg13g2", pdk_root))` (reads the descriptor's `tech_lef` and
  `layer_map`) or `tech_from_lef(name, parse_tech_lef(text), parse_layer_map(text))`.
- `Block` (alias `Abstract`): `name`, `width`, `height` (bbox from 0,0), `pins`
  (`Pin(name, shapes=[LayerRect(layer, rect)], direction, use)`), `obstructions`,
  `orientations`, `gds_path`, `cell`.
- `PlacementProblem`: `tech`, `blocks` (name -> `Block`), `instances` (`InstanceDef(name,
  block, params)`), `nets` (`Net(name, pins=[PinRef(instance, pin)], kind)`), `constraints`
  (`aicdo.ir.cellspec.Constraints`), `region`, `spacing`.
- `Placement`: `placements=[PlacedInstance(name, x, y, orient)]`, `metrics`, `messages`. `(x, y)`
  is the lower-left corner of the placed (oriented) bbox. Orientations: `R0 R90 R180 R270 MX MY
  MXR90 MYR90`; the orientation is applied about the block origin and the result shifted so the
  oriented bbox sits at `(x, y)`. `transform_rect` does exactly this.
- `RoutingProblem`: `tech`, `instances` (`PlacedBlock` with pins and obstructions already in
  layout coordinates), `nets` (`RoutingNet`: pins, `width`, `min_layer`, `max_layer`,
  `symmetric_with`, `self_symmetric`), `region`, `obstructions`, `symmetry_axis`, `notes`.
  `build_routing_problem(problem, placement)` makes one from a solved placement, filling the
  per-net fields and the axis from `Constraints` (`net_constraints`, `symmetric_nets`,
  `self_symmetric_nets`, `symmetry_pairs`); a router honours what it can and reports the rest
  per net (see "Routing constraints" in [backends/native.md](backends/native.md)).
- `Routing`: `wires` (`Wire(net, layer, points, width)`, Manhattan centre-line), `vias`
  (`ViaInst(net, via, x, y)`), `unrouted` (net names), `metrics`, `messages`.
- `Constraints`: `symmetry_pairs`, `self_symmetric` (instances on the symmetry axis), `matching_groups` (each: `name`, `devices`, `style` = `none`/`linear`/`interdigitated`/`common_centroid`, `path` = subcircuit instance path, empty for the top level; a backend that cannot honour a style or a path adds a `warning:` message), `aspect_ratio` (+ `aspect_tolerance`),
  `alignment` (`devices`, `edge`), `ordering` (`devices`, `direction`), `fixed`
  (`device`, `x_um`, `y_um`, `orient`; micrometres), `boundary` (`width_um`, `height_um`),
  `symmetric_nets`, `self_symmetric_nets`, `net_constraints` (`net`, `width_um`, `min_layer`,
  `max_layer`): the routing constraints.

## Worked example: a placer

```python
# plugins/diagonal.py
from pydantic import BaseModel, Field
from aicdo.ir.physical import PlacedInstance, Placement, PlacementProblem
from aicdo.plugins import Placer, PluginContext, placer
from aicdo.plugins.metrics import placement_metrics


class Options(BaseModel):
    gap_um: float = Field(0.2, ge=0)


@placer("diagonal")
class Diagonal(Placer):
    version = "0.1.0"
    description = "Staircase; symmetric pairs mirrored"
    Options = Options

    def place(self, problem: PlacementProblem, options: Options, ctx: PluginContext) -> Placement:
        gap = problem.tech.snap(problem.tech.to_dbu(options.gap_um))
        x = y = 0
        out = []
        for inst in problem.instances:
            blk = problem.blocks[inst.block]
            out.append(PlacedInstance(name=inst.name, x=x, y=y))
            x += blk.width + gap
            y += blk.height + gap
        result = Placement(placements=out)
        result.metrics = placement_metrics(problem, result).flat()
        return result
```

Then `aicdo plugins list`, and `aicdo stage run <design> placing -b native -p placer=diagonal
-p options.gap_um=0.4`: the [native backend](backends/native.md) hosts plugins. A router is the same with `route(problem, options, ctx) -> Routing`; a constraint
finder returns a `Constraints`. `aicdo plugin new router NAME` and `... constraint_finder NAME`
write working, commented templates.

## Reference plugins and a full run on IHP

The pickers show plugins grouped by origin: **Reference (AICDO)**, **Project plugins**,
**MAGICAL**, ... Each reference plugin is a worked example; copy its source:

| plugin | source | demonstrates |
|---|---|---|
| `rows` | `src/aicdo/plugins/reference/rows.py` | row-based placer, a minimal reference (symmetric pairs, rows by device polarity) |
| `anneal` | `src/aicdo/plugins/reference/anneal.py` | simulated annealing over HPWL + area + symmetry |
| `maze` | `src/aicdo/plugins/reference/maze.py` | grid maze router, reference implementation (A*, rip-up, pins on any layer) |
| `pairs` | `src/aicdo/plugins/reference/pairs.py` | structural symmetry finder |

**The problem IR.** A placer gets a `PlacementProblem`: `tech` (layers, via rules, `dbu_per_um`),
`blocks` (device abstracts: size, pins, allowed orientations), `instances`, `nets`, `constraints`
(symmetry pairs, matching groups) and an optional region; it returns a `Placement` (`x`, `y`,
`orient` per instance, integer dbu). A router gets a `RoutingProblem` (the tech, the placed pin
shapes, obstructions, nets) and returns a `Routing` (`wires`, `vias`, `unrouted`). **Metrics**
(`aicdo.plugins.metrics`, below) are computed from the problem and the solution, so every plugin
is measured the same way, and DRC/LVS then check the assembled GDS.

The `aicdo.plugins.reference` package ships four plugins that are both baselines and worked
examples (entry points in `pyproject.toml`):

| plugin | kind | what it does | options |
|---|---|---|---|
| `rows` | placer | deterministic rows; symmetric pairs one unit (left R0, right MY, abutting); rows grouped by the `polarity` device parameter; pair axes aligned | `gap_um`, `aspect`, `row_width_um`, `group_by`, `flip_rows` |
| `anneal` | placer | simulated annealing on HPWL + area + symmetry, packing into rows; seeded, so deterministic | `seed`, `iterations`, `t_start`, `t_end`, `*_weight`, `aspect`, `gap_um`, `max_instances` |
| `maze` | router | A* on a track mesh over Metal2..Metal4 with vias, pins on any layer (reached directly on a routing layer), every foreign pin and obstruction metal an obstacle at the layer spacing, net ordering, spacing halos, rip-up and retry with history costs; per-net width, layer range and mirror symmetry; unroutable nets and constraints it cannot honour are reported, never half-drawn or dropped | `layers`, `pitch_um`, `via_cost`, `max_ripups`, `order`, `history`, `max_nodes`, `symmetry` |
| `pairs` | constraint finder | differential pairs (same size, common source, different gates and drains) and current mirrors / matched loads (common gate and source) | none |

Run on the 5T OTA (`tests/fixtures/xschem/ota5t.spice`), from a project with `pdk_root` set:

```
aicdo design new ota5 -n ota5t.spice --top ota5t
aicdo stage run ota5 netlist -a analyze -b native    # pairs: XM1/XM2 diff pair, XM3/XM4 mirror
aicdo stage run ota5 cell -b native                  # IHP PCells, abstracts, problem.json
aicdo bench --placers rows,anneal --routers maze --designs ota5 --out bench/
```

`aicdo bench` output (`bench/bench.md`, shortened to the interesting columns; runtime in s):

| design | placer | router | ok | runtime_s | hpwl_um | bbox_area_um2 | symmetry_error | unrouted | shorts | wirelength_um | vias |
|---|---|---|---|---|---|---|---|---|---|---|---|
| ota5 | rows | maze | True | 2.83 | 39.42 | 96.7246 | 0.0 | 0 | 0 | 38.95 | 34 |
| ota5 | anneal | maze | True | 2.741 | 30.21 | 96.7246 | 0.0 | 0 | 0 | 27.01 | 35 |

(The bench columns also have the per-layer wirelength, plugin runtimes and `ripups`.) The routed
layouts of both runs pass the IHP KLayout DRC with 0 violations and LVS matches (see
`tests/integration/test_native.py`, which runs create, place, route, DRC and LVS for both
placers). Wirelength and vias differ a little between a `bench` run and the integration test,
because bench copies the netlist only, not the design's constraints (see Benchmarking).

To write your own, copy `rows.py` or `maze.py` (`aicdo plugin new` writes a smaller starting
point that points to them): the reference plugins use only the public IR and import no backend
code (`tests/unit/test_reference_isolation.py`). Compare yours with them:
`aicdo bench --placers rows,anneal,mine --routers maze,myrouter`. To run a solver you cannot
write as a plugin, use `-p dump_problem=true` and `-p load_solution=<file>` (see
[backends/native.md](backends/native.md)); to run one in its own interpreter, see Workers above.

## Metrics (`aicdo.plugins.metrics`)

- `placement_metrics(problem, placement, tolerance=0) -> PlacementMetrics`: `hpwl`, `bbox_*`,
  `aspect` (width/height), `utilization`, `overlap_area`/`overlap_pairs`, `symmetry_error`
  (sum over symmetry pairs of the centre mismatch across the axis plus the distance of the pair
  midpoint from the shared axis), `unplaced`, and `violations` (alignment, ordering, fixed,
  boundary, aspect, region, spacing, symmetry beyond `tolerance`). `.flat()` gives the scalars
  for `Placement.metrics`.
- `routing_metrics(problem, routing) -> RoutingMetrics`: wirelength per layer, via count,
  unrouted nets (declared, or nets with 2+ pins and no geometry) and shorts. A short is a pair of
  different nets whose shapes touch on one layer (wire vs wire, or wire vs the pin of another
  net). Minimum spacing is not checked here; real DRC/LVS stay in the verify backends.

## Benchmarking

`aicdo bench --placers rows,anneal --routers maze --designs ota5,diffpair --out bench/` runs the
matrix (designs x placers x routers; no routers means placement only; no placers given means all
registered ones, no designs given means all designs) and writes `bench.csv` and `bench.md` with
one row per combination: design, placer, router, ok, runtime, error and every metric the run
returned. `--placer-opt NAME.key=value` and `--router-opt NAME.key=value` pass options. Exit code
1 when a combination failed. An empty matrix produces header-only tables and exit code 0.

The default runner works on a scratch copy of the design for every combination (a throw-away
design `bench-<timestamp>-<n>` with the same PDK, top and netlist, deleted afterwards), so the real
design is never modified. It runs `cell`, `placing` and (with a router) `routing` on the `native`
backend (`-b` to change) and reads `metrics` from each stage result. Constraints found by
`netlist analyze` are not copied.

`--verify` / `--no-verify` adds the columns `drc_violations` and `lvs_match` for routed
combinations, from the klayout backend (`verify.drc`, `verify.lvs`; for native, LVS reads the
run's `netlist_lvs.sp`). Default: on when klayout is available. A failing check leaves its column
empty and fills `verify_error`. The runner is a function you can replace:

```python
from aicdo.plugins.bench import BenchCase, run_matrix

def run_one(case: BenchCase) -> dict:         # may be async; raise or return {"error": ...} to fail
    ...                                       # case.design, .placer, .router, .placer_options, ...
    return {"hpwl_um": 12.5, "shorts": 0}

report = await run_matrix(["rows"], ["maze"], ["ota5"], run_one)
report.write("bench/")                        # report.to_csv(), report.to_markdown()
```

## Constraints on the design

`netlist.analyze` (a constraint finder, via a backend that supports it) writes
`design.constraints`. `build_request` feeds them into the `layout.place`, `layout.route`,
`layout.create_from_netlist` and `generator.generate` requests unless the stage params give
`constraints` themselves. `netlist.from_template` and `layout.check` (a tool's internal checks)
are the other new ops.

## Declaring options and constraint widgets

The stage pages show, under Configuration > Parameters, only what the selected backend, algorithm
or plugin declares (see "Stage parameters" in [architecture.md](architecture.md)). A plugin
declares two things.

1. **Options**: the fields of its pydantic `Options` model. They travel as `options.<key>`.
   A field may ask for a widget with `json_schema_extra`:

   ```python
   class Options(BaseModel):
       gap_um: float = Field(0.2, ge=0)
       anchor: str | None = Field(
           None, title="Anchor device",
           json_schema_extra={"x-widget": "names", "x-names": "devices"},   # a device picker
       )
   ```

2. **Constraints it consumes**: the class attribute `constraints`, a tuple of kinds of
   `aicdo.ir.constraint_schema.KINDS` (`symmetry_pairs`, `self_symmetric`, `matching_groups`,
   `alignment`, `ordering`, `symmetric_nets`, `self_symmetric_nets`, `net_constraints`).
   `Plugin.options_schema()` adds one field per kind, bound to the design's shared constraints
   (`x-bind: constraints.<kind>`). `matching_styles` lists the composer styles the plugin builds
   groups with (default: `none`, the group is only kept together).

   ```python
   @placer("diagonal")
   class Diagonal(Placer):
       Options = Options
       constraints = ("symmetry_pairs", "matching_groups")
   ```

   The plugin reads the values from the problem (`problem.constraints`), not from its options.
   A kind it does not list is never shown with it.

A backend does the same in the schema it returns from `Backend.algorithms(kind)` or in the
capability feature `options_schema`:

```python
from aicdo.ir.constraint_schema import constraint_fields

options_schema = {
    "type": "object",
    "properties": {
        "size_scale": {"type": "number", "default": 1.0, "title": "Size scale"},
        **constraint_fields(["matching_groups"], styles=["linear", "common_centroid"], path=True),
    },
}
```

Declared today: `rows` (symmetry pairs, matching groups), `anneal` (symmetry pairs), `maze`
(symmetric nets, self-symmetric nets, net constraints), `magical.ideaplace` (symmetry pairs,
self-symmetric devices), and the cell generators of `analace-kernel`, `aicl-copilot-studio`
(matching groups with their composer styles) and `align` (symmetry pairs, matching groups,
symmetric nets). `aicdo placers list --show NAME` lists a declared kind as type `constraint`.

## Layout refs of run directories

`LayoutRef` kinds: `gds` (`path`), `session` (`canvas`, `backend`), `align_run`, `native` and
`magical_run` (`run_dir`, optional `cell`, `backend`, `preview_path`). Only the owning backend
continues a run-directory layout; any other backend needs a GDS, which is the run's
`preview_path` (checked by `LayoutRef.gds_path()`; `build_request` fills `layout_path` with it).

## Mock PDKs

`aicdo.ir.modelmap` maps IHP transistors (`sg13_lv_nmos` -> `n` / `nch`, `sg13_lv_pmos` -> `p` /
`pch`, `ng` <-> `nf`, optional unit rescale) with `to_mock(netlist, ALIGN_MOCK | MAGICAL_MOCK)`
and `to_ihp`. Results computed on a mock tech must carry `mock_message(pdk)`:
"<pdk>: mock PDK, not manufacturable".

## Adding a plugin kind or a stage

A new kind, from your package:

```python
from aicdo.plugins import PluginKind, register_kind

register_kind(PluginKind("legalizer", Placement, Placement, "placing",
                         "Legalize a placement", method="legalize"))
```

Plugins of that kind subclass `Plugin` with `kind = "legalizer"` (or use `@plugin("legalizer",
"name")`), implement `legalize(request, options, ctx)` and are found through the entry point
group `aicdo.legalizers`, project files, config paths and workers like any other. Backends call
`registry.run("legalizer", name, request, options, ctx)`.

A new stage: publish a `StageDef` (or a callable returning one or a list) under the entry-point
group `aicdo.stages`, or call `aicdo.core.stages.register_stage(...)`. It is appended after the
built-in stages and shows up in `GET /api/v1/stages` and the design stage status; its action ops
must exist in the op catalogue (`aicdo.ops.catalogue`) and be supported by a backend.

## Placers and routers in the stages and the CLI

Placing and Routing show two selects: **Backend** (the providers: `aicdo` for the reference
plugins, ANALACE Kernel, MAGICAL, AICL, ALIGN, one per plugin origin such as "Project plugins")
and **Router** / **Placer** (that provider's algorithms, plugins and the backend's own engines).
A plugin runs on the backend that hosts plugins of its kind (capability feature
`plugins: placer | router` of `layout.place` / `layout.route`; the native layout engine today);
the stage shows "runs in: ...". `GET /designs/{name}/stages/{stage}/algorithms` (and
`GET /stages/{stage}/algorithms` without a design) returns `{providers, entries}`; an entry has
`id, title, group, kind (plugin | engine), field, backend, host, provider, provider_title,
available, reason, compatible, compat_reason, default, options_schema`.

Ids (CLI, bench): a plugin is its name (`maze`); an engine is `<name>@<backend>`
(`ATLAS_ROUTER@analace-kernel`); a backend with no engine list is `@<backend>`. The engine name
also matches in any case, without `_ROUTER` / `_PLACER`, and without `@<backend>` when unique
(`atlas@analace-kernel`, `atlas`).

```
aicdo routers list [--design D] [--placement-from current] [--show atlas@analace-kernel]
aicdo placers list
aicdo stage run D routing --router atlas@analace-kernel
aicdo run layout.place --placer rows -p layout_path=...
aicdo bench --placers rows,rca@analace-kernel --routers maze,atlas@analace-kernel
```

`--router` / `--placer` pick the backend that runs the algorithm; combine with `--backend` only
when it agrees. In `bench`, `--backend` forces plain plugin names onto that backend; each case
step runs on its algorithm's backend. Old requests (`backend=native` + `router=maze`) map to the
`maze` entry; the job request sent to the backend does not change shape.
