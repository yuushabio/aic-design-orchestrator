# Installing the tools behind the backends

Install AICDO and initialise a project using the [README quick start](../README.md#quick-start).
Then add the tools needed by your flow:

1. Install your [PDK](#pdks). For a first IHP layout, install [KLayout](#klayout) and the IHP
   PyCell submodule. This enables native cell generation, placement, routing and KLayout checks.
2. Install the optional tools you want to run. [ALIGN](#align), [MAGICAL](#magical) and
   [BAG](#bag) and [gLayout](#glayout) each run in their own environment.
3. Edit the existing tables in your project's `.aicdo/config.toml`. Put `pdk_root` before
   the first TOML table and declare each `[backends.<name>]` table once.
4. From the project directory, run `aicdo backends list --probe`. Probe a single backend
   with `aicdo backends probe <name>` to see its resolved paths and availability.

Facts below come from what was installed and run on the development machine (Linux x86-64, no
sudo, everything under `~/Workspace/tools/`). Where something was not done or verified there, it
says so. Versions given as "tested with" are the ones the integration tests ran against.

**Common to all tools**

- Check a backend: `aicdo backends list --probe` (all, with the reason a backend is unavailable) and
  `aicdo backends probe <name>` (version and resolved paths).
- Binary resolution: the backend's `binary` setting, then `PATH`, then a known location under
  `~/Workspace/tools/` (given per tool below). Put machine-local paths in
  `<project>/.aicdo/config.toml` (gitignored), not in the committed `aicdo.toml`.
- Integration tests (`tests/integration/<file>`) run against the real tool and skip when it is
  missing (`requires_*` markers): `.venv/bin/pytest tests/integration/test_klayout.py`.
- Memory: build and run heavy tools through `scripts/memcap <cmd>` (capped systemd user slice, 12 GB
  total, `MEMCAP=8G` for a lower per-run cap). Needs systemd user sessions; on another machine
  run the commands directly if you have enough RAM.
- Without sudo: distribution packages can be unpacked (`dpkg -x`) or replaced by conda-forge
  packages (micromamba, a single static binary) or source builds.

| Tool | Backend | Effort | Disk (this machine) | Test file |
|---|---|---|---|---|
| [PDKs](#pdks) | all | minutes (git clone, one pip package) | IHP-Open-PDK 1.8 GB, sky130 via volare 2.2 GB (measured) | `test_sky130.py`, most others |
| [KLayout](#klayout) | `klayout`, `native` | package install | small | `test_klayout.py`, `test_native.py` |
| [Magic and Netgen](#magic-and-netgen) | `magic` | package or AppImage | small | `test_magic.py` |
| [xschem](#xschem) | `xschem` | package or build | small | `test_xschem.py` |
| [ngspice](#ngspice) | `ngspice` | package install | small | `test_ngspice.py` |
| [Xyce](#xyce) | `xyce` | long source build (Trilinos), patches | 2.7 GB, mostly `cache/`, safe to delete | `test_xyce.py` |
| [ALIGN](#align) | `align` | long source build (C++ via pip), Python 3.13 here | 3.0 GB incl. build tree (measured) | `test_align.py`, `test_align_ihp.py` |
| [MAGICAL](#magical) | `magical` | one script, 11.5 minutes measured on this machine (fresh prefix, 6 GB cap) | 3.2 GB installed, 1.3 GB build dir (measured) | `test_magical.py`, `test_magical_ihp.py`, `test_magical_plugins.py` |
| [BAG](#bag) | `bag` | one script, long C++ build (pybag/cbag) | 2.0 GB (measured) | `test_bag.py` |
| [gLayout](#glayout) | `glayout` | one script, binary wheels only (pip), no compiler | 1.0 GB (measured, 0.2 GB of it the pip cache) | `test_glayout.py` |
| [AICL Co-Pilot Studio](#aicl-co-pilot-studio) | `aicl-copilot-studio` | a separate project, served editor and a token | n/a | `test_aicl.py` |
| [ANALACE Kernel](#analace-kernel-worker) | `analace-kernel` | the same project's headless worker (`analace-kernel-headless`), no editor, no token | n/a | `test_analace_kernel.py` |
| [Virtuoso](#virtuoso) | `virtuoso` | commercial Cadence install, not available here | n/a | none (unit tests with fakes only) |

## PDKs

Used by every backend that touches real geometry or models. Two are supported: IHP SG13G2
(`ihp-sg13g2`) and SkyWater SKY130A (`sky130A`); AICDO reads them in place and never copies them
(see [pdks.md](pdks.md)).

**IHP-Open-PDK** (git clone, 1.8 GB here):

```
mkdir -p ~/Workspace/tools/PDKs && cd ~/Workspace/tools/PDKs
git clone https://github.com/IHP-GmbH/IHP-Open-PDK
```

The root is the `ihp-sg13g2` directory inside it. Here it is the checkout at commit `f658ac22`
(6 Nov 2026), which also holds the prebuilt OSDI models (`ihp-sg13g2/libs.tech/ngspice/osdi/`,
PSP103 etc.) that ngspice needs, so no OpenVAF build is required. The repo's `versions.txt` lists
the tool versions IHP itself tests with (ngspice 43, Xyce 7.8, KLayout 0.30.5, Magic 8.3.589).

For native IHP device generation, initialise the PyCell dependencies from the checkout:

```sh
git -C ~/Workspace/tools/PDKs/IHP-Open-PDK submodule update --init --recursive
```

**SKY130A** (volare, a pip package that downloads a pinned PDK build):

```
python3 -m venv ~/Workspace/tools/PDKs/.volare-venv
~/Workspace/tools/PDKs/.volare-venv/bin/pip install volare
~/Workspace/tools/PDKs/.volare-venv/bin/volare enable --pdk sky130 \
    --pdk-root ~/Workspace/tools/PDKs/volare c6d73a35f524070e85faff4a6a9eef49553ebc2b
ln -s volare/sky130/versions/c6d73a35f524070e85faff4a6a9eef49553ebc2b/sky130A ~/Workspace/tools/PDKs/sky130A
```

The root is the `sky130A` directory (a symlink here into the volare tree). The version above is
the open_pdks build installed here; the exact `volare` invocation used is logged in
`~/Workspace/tools/PDKs/volare_sky130.log` (the venv name and symlink are this machine's choice,
the `volare enable` form is what is documented by volare). If you pass another `--pdk-root`,
point AICDO at the `sky130A` directory inside it.

**Settings** (`aicdo.toml` or `.aicdo/config.toml`):

```toml
pdk_root = "~/Workspace/tools/PDKs"       # serves both: <root>/sky130A and <root>/IHP-Open-PDK/ihp-sg13g2
# or per PDK:
[pdk_roots]
ihp-sg13g2 = "~/Workspace/tools/PDKs/IHP-Open-PDK/ihp-sg13g2"
sky130A = "~/Workspace/tools/PDKs/sky130A"
```

Resolution order is in [pdks.md](pdks.md). Check: `aicdo backends probe klayout` after setting a
PDK, or run `tests/integration/test_sky130.py` (SKY130A) and `test_klayout.py` (IHP).
Other directories under `~/Workspace/tools/PDKs` here (asap7, PTM-Mock, sky130B, sky130A_el) are
not needed by the supported flows.

## KLayout

GDS export/import, DRC and LVS with the PDK decks (`klayout -b`), and the engine of the `native`
backend. Tested with KLayout 0.30.12 (`/usr/bin/klayout`, distribution package); the IHP decks
need 0.30 or newer. The `native` backend on IHP also needs the PDK's `sg13g2_pycell_lib`
(inside the IHP-Open-PDK checkout).

Install: your package manager, or the KLayout release for your distribution. No build here.
Settings: `[backends.klayout] binary = "/usr/bin/klayout"` (default `klayout` on `PATH`).
Check: `aicdo backends probe klayout`. Tests: `tests/integration/test_klayout.py`, `test_native.py`.

## Magic and Netgen

`magic` backend: DRC, extraction, Netgen LVS. Here: Magic 8.3.683 as an unpacked AppImage under
`~/Workspace/tools/magic/8.3.683/bin/magic`, Netgen at `~/Workspace/tools/netgen/bin/netgen`
(how Netgen was obtained was not recorded; any recent Netgen works as a package install). Both are
found by `PATH` or those locations (`~/Workspace/tools/magic/*/bin/magic`).
Settings: `[backends.magic] binary = ..., netgen_binary = ...`. Check `aicdo backends probe magic`.
Tests: `tests/integration/test_magic.py`. For SKY130A the Magic rc reads `$PDK_ROOT`
([pdks.md](pdks.md)).

## xschem

Schematics, netlisting and the schematic viewer. Here: xschem 3.4.7 under
`~/Workspace/tools/xschem/3.4.7/` (the PDK's xschem rc is used through AICDO). AICDO finds
`xschem` on `PATH` or at `~/Workspace/tools/xschem/env/bin/xschem`; with another layout set
`[backends.xschem] binary = "/home/you/Workspace/tools/xschem/3.4.7/bin/xschem"`.
`sandbox_home` (default true) runs xschem with a private `$HOME` in the job's run dir.
Check: `aicdo backends probe xschem`. Tests: `tests/integration/test_xschem.py`.
Build steps for xschem here were not recorded; a distribution package is the simple route.

## ngspice

`sim.run`. OSDI support is required for the IHP PDK (its PSP103 MOS models are OSDI binaries).
Tested with ngspice 45.2: `~/Workspace/tools/ngspice/bin/ngspice` here (a wrapper around
`ngspice.real`), unpacked from the Debian package `ngspice_45.2+ds-1_amd64.deb` with `dpkg -x`
(no sudo needed). Any build with OSDI support (42 or newer) should work.
The OSDI files come from the IHP PDK (`libs.tech/ngspice/osdi/*.osdi`), so OpenVAF is not needed to
use the PDK as shipped. An OpenVAF-reloaded build is unpacked in `~/Workspace/tools/openvaf`
but no AICDO path uses it (it would be needed only to recompile the `.va` sources into `.osdi`).

Settings: `[backends.ngspice] binary = "~/Workspace/tools/ngspice/bin/ngspice"` (default: `PATH`,
then that location). Check: `aicdo backends probe ngspice`. Tests: `tests/integration/test_ngspice.py`.

## Xyce

`sim.run` with Xyce. Tested with Xyce 7.10.0 (serial). SKY130A needs nothing more; the IHP MOS models
(PSP103, Verilog-A) need a Xyce plugin built from the PDK's Verilog-A source.

What it involves: building Trilinos 14.4.0 and Xyce 7.10.0 from source (the long part; the disk
use is almost all in `cache/`), plus ADMS (Qucs, release 2.3.7) for the plugin. On this machine
(gcc 15, system BLAS/LAPACK/SuiteSparse) three things needed patching: ADMS's CMake policy
(`CMP0048 NEW`, `-DCMAKE_POLICY_VERSION_MINIMUM=3.5`, `-std=gnu11` since gcc 15 defaults to C23), and
one missing `int sort_option = -1;` member in Trilinos
`kokkos-kernels/sparse/src/KokkosSparse_spadd_handle.hpp`. It was built without FFT (no FFTW headers) with
`-j6` under `scripts/memcap`. The full step list is in `~/Workspace/tools/xyce/INSTALL.md` (outside
this repo; the short form: sources, ADMS, Trilinos with `trilinos-base.cmake`, Xyce with
`-DXyce_PLUGIN_SUPPORT=ON`, then `buildxyceplugin.sh -o Xyce_Plugin_PSP103_VA psp103.va <dir>` on a
copy of the PDK's `libs.tech/verilog-a/psp103/`). There is no script for it in this repo.

Settings: `[backends.xyce] binary = ..., plugins = ["/path/libXyce_Plugin_PSP103_VA.so"]`
(default binary `~/Workspace/tools/xyce/install-plugin/bin/Xyce`, default plugin
`~/Workspace/tools/xyce/plugins/libXyce_Plugin_PSP103_VA.so`; also `AICDO_XYCE_BIN`).
Check: `aicdo backends probe xyce`. Tests: `tests/integration/test_xyce.py`.
Details: [backends/xyce.md](backends/xyce.md).

## ALIGN

`align` backend: ALIGN's `schematic2layout.py` (generate), staged analyze, place, route. ALIGN ships
only mock PDKs; the IHP SG13G2 and SKY130A ALIGN PDKs for AICDO are in this repo
(`src/aicdo/backends/align/pdks/`). Details: [backends/align.md](backends/align.md).

What it involves: ALIGN-public builds C++ (placer, router) through scikit-build/CMake during the
pip install, so it needs a C++ toolchain, CMake and a modern Python. Here:

- Source: the checkout `~/Workspace/tools/ALIGN-public` (remotes `origin` =
  `ALIGN-analoglayout/ALIGN-public`, plus a personal fork carrying the SKY130 and IHP PDK
  submodules and the `ota5`-style examples). HEAD 9746c41a.
- Python: pyenv 3.13.7 (the global pyenv Python, no venv), ALIGN installed editable into it, so
  `schematic2layout.py` is the pyenv shim `~/.pyenv/shims/schematic2layout.py`. The build tree is
  `ALIGN-public/_skbuild/linux-x86_64-3.13`. `pip list` shows `align-analoglayout 0.9.8` editable
  at the checkout, with pydantic 1.10.26, z3-solver 4.16, mip 1.17.6.
- Steps (reconstructed from the ALIGN README, the checkout's `install_deps.sh` and the pip
  state above; the exact shell history was not kept): clone, `git submodule update --init` as
  needed, run `install_deps.sh`'s pip line (setuptools, wheel, pybind11, scikit-build, cmake,
  ninja, networkx, python-gdsii, gdspy, pyyaml, pydantic<=1.20, z3-solver, mip, ...), then
  `pip install -e .` in the checkout.
- Logs: ALIGN writes `LOG/align.log` in the directory it is run from (rotated to `align.log.N`);
  `~/Workspace/tools/ALIGN-public/LOG` and `.../bin/LOG` exist from past runs and can be deleted.
- Memory: ALIGN can OOM the host. Run it, and its tests, under `MEMCAP=8G scripts/memcap ...`
  (the routed IHP OTA test needs `MEMCAP=10G`; see [backends/align.md](backends/align.md)).

Scripted install: `scripts/align/install.sh` does the same into its own prefix, without touching
the checkout above or the pyenv Python. Always start it with `bash` as shown and never `source` it
or `.` it: its `set -e` and `exit` would close your terminal. All five install scripts
(`align`, `bag`, `bag/install_ihp`, `glayout`, `magical`) refuse to be sourced and print a message instead.

```
MEMCAP=8G scripts/memcap bash scripts/align/install.sh [PREFIX] [--python PY] [--jobs N] [--bundled-deps] [--force]
```

- `PREFIX` (default `~/Workspace/tools/align`) gets `venv/` (a self-contained venv) and
  `ALIGN-public/` (clone, editable install and C++ build tree); logs go to `PREFIX/logs/`, the pip
  cache to `PREFIX/cache`. Nothing is written outside the prefix.
- `--python PY`: interpreter for the venv. Default: the newest of python3.13 .. python3.10 on `PATH`
  or in `~/.pyenv/versions` (ALIGN supports 3.10 to 3.13; the system python3.14 is not usable).
- `--jobs N` (default 4, env `JOBS`): parallel C++ build jobs (`CMAKE_BUILD_PARALLEL_LEVEL`); keep it
  small under the memory cap. `--rev`, `--repo`, `--fork`: pinned commit (default 9746c41a, the one
  above), upstream URL, and the fork the pinned commit is fetched from (it carries build fixes and the
  examples and exists only there). `--no-smoke` skips the smoke run. `-q`/`-v`: see
  [Setup script output](#setup-script-output).
- Steps: system check (needs `g++`, `gcc`, `make`, `git`, `patch`, `curl`; it names the apt packages
  and stops if one is missing, never runs sudo; cmake and ninja come from pip, boost, cbc,
  superlu and spdlog (and lpsolve, when not bundled) are fetched and built by ALIGN's CMake, so the build needs network access),
  shallow fetch of the pinned commit, venv, build requirements (`install_deps.sh` without the test packages),
  `python setup.py develop -v` (the README build; a PEP 660 `pip install -e .` skips the C++ build), then `schematic2layout.py --version` and a placement-only
  smoke run of the `inverter_v1` example (about 6 GB RAM peak, 5 s) on the mock FinFET14nm PDK.
- fmt and spdlog: ALIGN's PnR build needs fmt (CMake config) and the spdlog headers, and falls back to
  a spdlog without `fmt::fmt` (link failure) when either is missing. The script checks for them
  (`find_package(fmt CONFIG)`, `spdlog/spdlog.h`; `libfmt-dev` and `libspdlog-dev` are optional) and
  prints `fmt/spdlog source: system` or `bundled`. If one is missing, or with `--bundled-deps`, it
  builds fmt 10.1.1 (static) and fetches the spdlog 1.15.3 headers into `PREFIX/deps` without sudo and
  points CMake at them for the build (pins: `scripts/align/deps.sh`). The build manifest records the
  build's `fmt_DIR`/`SPDLOG_INCLUDE_DIR` and their versions, and the Boost, nlohmann_json, lp_solve,
  BLAS and CBC entries of the CMake cache (`align_build`).
- lp_solve: without a system `liblpsolve55.so` (`liblpsolve55-dev` is optional) ALIGN's CMake would build
  lp_solve 5.5.2.11 from SourceForge. The reference machine uses Debian's lp-solve 5.5.2.14-5 (patched,
  linked to SuiteSparse COLAMD), so the script builds that instead: the Debian orig tarball with
  `debian/patches` applied in series order (sha256-checked; deb.debian.org with a snapshot.debian.org
  fallback), as a shared `liblpsolve55.so` in `PREFIX/deps/lib/lp_solve` and the headers in
  `PREFIX/deps/include/lpsolve`; ALIGN's `find_library`/`find_path` find them through `CMAKE_PREFIX_PATH`.
  If the system has no COLAMD (`libcolamd-dev`), SuiteSparse_config 7.12.2 and COLAMD 3.3.5 are built from
  the SuiteSparse 7.12.2 release into `PREFIX/deps` too (the library gets a RUNPATH to it). `--bundled-deps`
  builds all three. Needs no sudo. Not byte-identical to Debian's package (no dpkg hardening flags, not
  stripped).
- Idempotent: a re-run skips the finished steps. `--force` deletes `PREFIX/venv` and
  `PREFIX/ALIGN-public` (only those) and rebuilds.
- It ends by printing the config snippet for `<project>/.aicdo/config.toml` (absolute paths):

```toml
[backends.align]
binary = "<PREFIX>/venv/bin/schematic2layout.py"
align_home = "<PREFIX>/ALIGN-public"
```

  The IHP and SKY130 ALIGN PDKs ship in this repo, so no PDK install is needed.

Settings: `[backends.align] binary = "/path/to/schematic2layout.py"`, `align_home` (the source tree
with `pdks/`), `pdk_dir` (a custom ALIGN PDK dir). AICDO resolves pyenv shims and symlinks and
looks in `align_home`, next to the resolved venv, in the interpreter's `align` package, then
`~/Workspace/tools/ALIGN-public` ("Locating the install" in align.md).
Check: `aicdo backends probe align`. Tests: `MEMCAP=8G scripts/memcap .venv/bin/pytest
tests/integration/test_align.py tests/integration/test_align_ihp.py`.

## gLayout

`glayout` backend: OpenFASOC's gdsfactory-based analog layout generator (PyPI `glayout`), used as a
producer of DRC-clean SKY130A transistor cells that the native engine (or MAGICAL, AICL) places and
routes, and for its own cells drawn whole. Details: [backends/glayout.md](backends/glayout.md).

What it involves: `glayout` 0.2.0 pins `gdsfactory<=7.7.0` and `numpy<=1.24.0`, which have binary
wheels for Python 3.10 and 3.11 only (this machine has pyenv 3.13.7), so gLayout gets its own venv on
a Python 3.11. Everything is a binary wheel: no compiler, no build tree. gLayout's MappedPDKs
(sky130, gf180, ihp130) are inside the package; it needs no PDK install of its own, and aicdo's
SKY130A install (`pdk_root`) is only passed to the worker (nothing is copied).

```
MEMCAP=8G scripts/memcap bash scripts/glayout/install.sh [PREFIX] [--python PY] [--version V] [--pdk-root DIR] [--no-smoke] [--force]
```

- `PREFIX` (default `~/Workspace/tools/glayout`) gets `venv/`, `logs/`, `cache/` (pip and uv caches),
  and, when no Python 3.10 / 3.11 is on the machine, `python/` and `uv/`: the script then installs
  `uv` into `PREFIX/uv` and downloads a standalone CPython 3.11 into `PREFIX/python` (nothing is
  written outside `PREFIX`, not even uv's `~/.local/bin` shim).
- Steps: Python, venv, `pip install glayout==0.2.0`, locate the SKY130A PDK (printed only), then a
  smoke run that draws an `nmos` and a `pmos` on sky130 and gf180 to GDS.
- Idempotent: a re-run skips every finished step. `--force` removes only `PREFIX/venv` and rebuilds.
- Measured: 1m16s with the first run (Python 3.11 found, cold pip cache), 41 s with `--force` through
  the uv bootstrap (warm pip cache); 991 MB in total (venv 675 MB, Python 96 MB, uv 50 MB, caches
  171 MB); glayout 0.2.0, gdsfactory 7.7.0, numpy 1.24.0, klayout 0.28.17, pandas 2.3.0.
- Requires: network access to PyPI (and github.com, for the standalone Python), `python3` with `venv`
  for the uv bootstrap. No sudo.

Settings: `[backends.glayout] python = "<PREFIX>/venv/bin/python"` (default
`~/Workspace/tools/glayout/venv/bin/python`; or `glayout_home = "<PREFIX>"`), `timeout` (seconds per
worker call, default 900). Check: `aicdo backends probe glayout`. Tests:
`MEMCAP=8G scripts/memcap .venv/bin/pytest tests/integration/test_glayout.py` (also needs KLayout and
the SKY130A PDK).

## MAGICAL

`magical` backend: IdeaPlaceEx placement, Anaroute routing, ConstGen symmetry detection and MAGICAL's
own device generator, plus the `magical.ideaplace` / `magical.anaroute` plugins. MAGICAL ships only
a mock 40 nm PDK; on IHP SG13G2 and SKY130A only its placer and router run, on the native
engine's real devices ([backends/magical.md](backends/magical.md)).

What it involves: a 2019-era C++ code base (Python 3.8, boost, lemon, lpsolve, Limbo, Anaroute) that
does not build with current toolchains out of the box. `scripts/magical/install.sh` automates what
was done by hand on this machine:

```
scripts/memcap bash scripts/magical/install.sh [PREFIX] [--force]     # default PREFIX ~/Workspace/tools/magical
MEMCAP=6G scripts/memcap bash scripts/magical/install.sh ~/tools/magical
```

- Takes the prefix as the first argument; the build dir is `PREFIX-build` (or `--build DIR` /
  `BUILD`). It refuses a prefix that already holds a working install unless `--force`.
- micromamba env (Python 3.8, gcc 11, boost, lemon, eigen, sparsehash, lpsolve, cmake, ...) in
  `PREFIX/venv`; `pip install future` and the `jayl940712/gdspy` fork; a clone of
  `magical-eda/MAGICAL` (branch `docker`, pinned commit, with submodules) in `PREFIX/src`;
  Limbo built with the new C++ ABI; pybind11 2.10.4 and Boost 1.74 headers (anaroute does not
  compile against newer Boost); then five `pip install`s (device_generation, ConstGen,
  IdeaPlaceEx, anaroute, flow/cpp/magical_flow) with `LIMBO_DIR`, `LEMON_DIR`, `EIGEN_INC`,
  `PYBIND11_DIR`, `LPSOLVE_DIR`, `CPATH` set; and writes `PREFIX/run_magical.sh`.
- Patches to the MAGICAL sources are in `scripts/magical/patches/` and applied by the script (the
  reasons are listed in [backends/magical.md](backends/magical.md#install)).
- All caches (conda packages, pip, tmp, XDG) go into the build dir. The script ends with
  `run_magical.sh` importing the built modules. The build dir is only needed during the build
  and can be deleted.
- Progress output and `-q`/`-v` flags: see [Setup script output](#setup-script-output) below.
- Requires: Linux x86-64, `curl`, `git`, `tar` with bzip2, network access to conda-forge, GitHub and
  archives.boost.io, about 5 GB of free disk during the build (measured: 3.2 GB prefix plus 1.3 GB build dir). No root, no system compiler needed.

Settings: `[backends.magical] magical_home = "~/Workspace/tools/magical"` (default; also
`AICDO_MAGICAL_HOME`), optional `tech_dir`, `model_map`. Check: `aicdo backends probe magical`.
Tests: `tests/integration/test_magical.py`, `test_magical_ihp.py`, `test_magical_plugins.py`
(the last two also need KLayout and the IHP PDK).

### Setup script output

`scripts/bag/install.sh`, `scripts/bag/install_ihp.sh`, `scripts/glayout/install.sh`, `scripts/magical/install.sh` and `scripts/align/install.sh` share
`scripts/lib/progress.sh` and print a numbered banner per step (`[3/9] Building pybag (C++
extension), log: <path>`), the elapsed time when the step ends, explicit `skipped: ...` lines for
idempotent steps, and a final summary with the total time. Git clones show git's progress on a
terminal (else `cloning X ... done` / `already present, skipped`), conda/micromamba output is
visible (BAG) or goes to the logged build dir (MAGICAL), and long builds that write to a log show a
live spinner with the last log line and elapsed time. When stdout is not a terminal there is no
animation: plain lines, plus a heartbeat line about every minute for a long build.

- `-q`, `--quiet`: no progress output (the previous behaviour); failures are still reported.
- `-v`, `--verbose`: stream build output to the terminal as well as to the log.
- On failure: the failed step, the exit code, the log path and the last 30 lines of that log.
- MAGICAL's Limbo build now writes one log, `limbo-make.log` (cmake, make and install), instead of
  three. Tests for the helpers: `tests/unit/test_progress_sh.py`.

## BAG

`bag` backend: BAG3 parameterized generators (xbase, bag3_digital templates) to netlists and
layouts, on a sky130 tech plugin and an IHP SG13G2 plugin written for aicdo. OpenAccess-free,
raw mode only. Details: [backends/bag.md](backends/bag.md).

What it involves: `scripts/bag/install.sh` creates a micromamba env (Python 3.10, gcc 11, boost 1.72,
fmt 8, spdlog 1.9) under `~/Workspace/tools/bag`, clones the public bluecheetah repos and the
google sky130 BAG plugin, applies `scripts/bag/patches/`, builds pybag/cbag (the long step),
sets up the sky130 and IHP workspaces and the `run_bag.sh` launcher.

```
scripts/memcap bash scripts/bag/install.sh          # BAG_TOOLS=/other/dir to relocate
```

Both BAG scripts (`install.sh`, `install_ihp.sh`) take `-q`/`-v` (see
[Setup script output](#setup-script-output)). `install.sh` has 9 steps; the pybag build log is
`$BAG_TOOLS/cache/pybag-build.log`.

As the script's header says, its steps were run and verified by hand but the script has not been run
end to end as one piece. Settings: `[backends.bag] bag_home = "~/Workspace/tools/bag"` (default),
`bag_tech`. Check: `aicdo backends probe bag`. Tests: `tests/integration/test_bag.py`.

## AICL Co-Pilot Studio

`aicl-copilot-studio` backend: cell generation, place, route, DRC, LVS, simulation and abstract cells in the AICL
web editor, driven through its HTTP command API (`POST /api/cmd`, bearer token). The editor is a
separate project; AICDO never imports it. Details: [backends/aicl-copilot-studio.md](backends/aicl-copilot-studio.md).

1. Serve the editor from its checkout (`./aicl serve`, default `http://127.0.0.1:8781`).
   The editor needs a build that accepts `files` in `/api/cmd`; on this machine that is the
   `dev` build (client-runner merged into dev) on port 8796 (served by the AICL Web Editor manager), not the older
   instances on 8781/8790/8792/8794. DRC and LVS run on the paired AICL Runner.
2. In the editor: Settings, Access tokens, create a token with the scopes `read`, `edit`,
   `flows` (shown once).
3. Put it in the gitignored config:

```toml
[backends.aicl-copilot-studio]
url = "http://127.0.0.1:8796"
token = "aicl_..."          # or AICDO_AICL_URL / AICDO_AICL_TOKEN
```

Check: `aicdo backends probe aicl-copilot-studio`. Tests: `tests/integration/test_aicl.py` (needs the served
editor and token).

### ANALACE Kernel worker

`analace-kernel` backend: the same AICL, without the editor: AICDO starts `analace-kernel-headless serve`
as a subprocess and speaks its stdio protocol (`aicl.headless/1`). Details:
[backends/analace-kernel.md](backends/analace-kernel.md).

1. Have the worker: `analace-kernel-headless` on `PATH` (pip install of ANALACE Kernel (`analace-kernel`)), or a checkout with a
   venv (`<work_dir>/.venv`); no install by aicdo.
2. Point AICDO at it, and give it the PDK and KLayout through the worker's `setup/config.env`
   (or `env`):

```toml
[backends.analace-kernel]
work_dir = "/path/to/analace-kernel"
```

Check: `aicdo backends probe analace-kernel`. Tests: `tests/integration/test_analace_kernel.py` (marker
`requires_analace_kernel`, skipped without the worker command).

## Virtuoso

`virtuoso` backend: layout and schematic through skillbridge, netlist and GDS export with Cadence's
CLI tools, PVS or Calibre verification, Spectre simulation. It needs a licensed Cadence install,
which is not available on the development machine: the backend is tested with fakes only
(`tests/unit/test_virtuoso*.py`) and has not run against a real Virtuoso. See
[backends/virtuoso.md](backends/virtuoso.md) for what still needs validating.

1. `pip install -e '.[virtuoso]'` (skillbridge >= 1.7).
2. In the Virtuoso CIW load skillbridge's server (`skillbridge path` prints the file;
   `load("<path>/python_server.il")`, then `pyStartServer`).
3. Make sure the target library is in `cds.lib` and set `cds_lib_dir`; set `strmout_binary`,
   `si_binary`, `spectre_binary`, `pvs_binary` or `calibre_binary` if they are not on `PATH`.

Settings: the table in [backends/virtuoso.md](backends/virtuoso.md#settings). Check:
`aicdo backends probe virtuoso`.
