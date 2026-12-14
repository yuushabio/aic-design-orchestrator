<p align="center"><img src="docs/assets/icon.svg" alt="Analog IC Design Orchestrator icon" width="96" height="96"></p>

# AICDO: Analog IC Design Orchestrator

AICDO brings analog IC design tools into one web workspace, CLI and API. Import or generate
a netlist, create device cells, place and route them, then verify or simulate the result. Choose
a backend at each stage and see which handoffs it supports before running.

It is also a platform for researching and prototyping analog layout algorithms: a placer, router
or constraint finder is a plugin on a neutral problem format, runs on real devices with real
DRC/LVS, and is benchmarked against others. See [Researching algorithms with
AICDO](#researching-algorithms-with-aicdo).

## Quick start

On Linux, install Python 3.12+ and Make. Install Node.js and npm if you want the web GUI.

From the checkout:

```sh
make install
make web-install   # GUI only
make web-build     # GUI only
source .venv/bin/activate
```

Create a separate project directory and start the server:

```sh
mkdir -p ~/aicdo-demo
cd ~/aicdo-demo
aicdo init --pdk ihp-sg13g2 --local-config
aicdo serve
```

The web GUI is at http://127.0.0.1:8790 and the API reference is at
http://127.0.0.1:8790/api/docs. Use `aicdo serve --port 9000` to change the port.
The GUI and CLI start before any EDA tools are installed.

## Run your first layout

1. Install [IHP SG13G2](docs/install.md#pdks) and [KLayout](docs/install.md#klayout).
   The native IHP flow also needs the PDK's PyCell submodule.
2. Put your machine's paths in the project's `.aicdo/config.toml`. Adapt these paths to your installation:

   ```toml
   pdk_root = "~/Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"

   [backends.klayout]
   binary = "/usr/bin/klayout"
   ```

3. Run `aicdo backends list --probe`. Use `aicdo backends probe native` or
   `aicdo backends probe klayout` to diagnose an unavailable backend.
4. In the GUI, create an IHP design and import a supported SPICE netlist. Use the **Native
   layout engine** for cell creation, placing and routing (default plugins `rows` and `maze`), then **KLayout** for DRC and LVS.

Keep shared settings in `aicdo.toml`. The gitignored `.aicdo/config.toml` overrides it and is
where local paths and tokens belong. The server reloads project settings automatically. Restart
it after changing the listen address, port or server token.

## Researching algorithms with AICDO

The **native layout engine** (KLayout) builds device cells and hosts the algorithms: it turns the
netlist and cells into a `PlacementProblem` / `RoutingProblem` (`aicdo.ir.physical`), runs any
registered placer or router plugin on it, and writes the GDS. The algorithms themselves are
plugins. `rows`, `anneal` (placers), `maze` (router) and `pairs` (constraint finder) are
**reference plugins** in `src/aicdo/plugins/reference/`: baselines and worked examples that use
exactly the API of your own plugin. See [plugins.md](docs/plugins.md).

```
aicdo plugin new placer mine                          # plugins/mine.py, works as is; edit place()
aicdo stage run d placing -b native -p placer=mine -p options.gap_um=0.4
aicdo bench --placers rows,anneal,mine --routers maze --designs d --out bench/   # compare
aicdo stage run d placing -b native -p dump_problem=true       # write the problem JSON, stop
aicdo stage run d placing -b native -p load_solution=sol.json  # use a Placement solved elsewhere
```

- **Problem dump/load**: `dump_problem` writes `placement_problem.json` / `routing_problem.json`;
  solve it with any program (an external binary, a notebook) and feed the result back with
  `load_solution`. The engine still legalises, assembles the GDS and lets you run DRC/LVS.
- **Metrics**: every run returns `aicdo.plugins.metrics` numbers (HPWL, area, symmetry error,
  wirelength per layer, vias, unrouted, shorts, plus DRC and LVS from KLayout), which `bench`
  tabulates (`bench.csv`, `bench.md`).
- **Own interpreter**: `[plugins.<name>] python = "/path/venv/bin/python"` runs a plugin in a
  worker process in another venv or Python version (this is how MAGICAL's placer and router run).

## Add a backend

Install only the tools you want to use. The [installation guide](docs/install.md) gives each
tool's prerequisites, setup, configuration and probe command.

| I want to… | Start here |
|---|---|
| Generate layouts with an alternate tool | [ALIGN](docs/install.md#align), [MAGICAL](docs/install.md#magical), [AICL](docs/install.md#aicl), [ANALACE Kernel](docs/backends/analace-kernel.md) |
| Generate a parameterized analog cell or individual IHP transistor cells | [BAG](docs/backends/bag.md) |
| Generate DRC-clean SKY130 transistor cells (and current mirrors, diff pairs) for native to place and route | [gLayout](docs/backends/glayout.md) |
| Import or netlist a schematic | [xschem](docs/install.md#xschem), [Virtuoso](docs/install.md#virtuoso) |
| Verify or simulate | [KLayout](docs/install.md#klayout), [Magic/Netgen](docs/install.md#magic-and-netgen), [ngspice](docs/install.md#ngspice), [Xyce](docs/install.md#xyce) |

See [PDK compatibility](docs/pdks.md), [architecture and handoffs](docs/architecture.md),
and [plugins](docs/plugins.md).

License: Apache-2.0.
