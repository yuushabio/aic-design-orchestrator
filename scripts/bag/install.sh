#!/usr/bin/env bash
# Install BAG3 (public bluecheetah repos + google sky130 tech plugin + the IHP SG13G2
# plugin written for aicdo, see install_ihp.sh) into $BAG_TOOLS,
# OpenAccess-free, raw mode only (gen_cell.py -raw -> GDS + CDL).
#
#   scripts/memcap bash scripts/bag/install.sh          # from the aicdo repo root
#
# Everything (env, sources, caches) stays under $BAG_TOOLS; nothing is written to ~/.cache,
# ~/.config or ~/.local. The steps below are the ones that were run by hand and verified; the
# script itself has not been run end to end as one piece.
#
# Options: -q/--quiet (no progress output), -v/--verbose (stream the build log to the terminal).
# Refuse to be sourced: set -e / exit would close the caller's terminal. Run it with bash.
(return 0 2>/dev/null) && { echo "run with bash, do not source: bash $BASH_SOURCE" >&2; return 1; }
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
. "$HERE/../lib/progress.sh"
for a in "$@"; do pg_opt "$a" || { echo "usage: $0 [-q|--quiet] [-v|--verbose]" >&2; exit 2; }; done
export BAG_TOOLS="${BAG_TOOLS:-$HOME/Workspace/tools/bag}"
JOBS="${JOBS:-4}"
mkdir -p "$BAG_TOOLS"/{bin,cache,src,patches,ws}
pg_begin 9 "Installing BAG into $BAG_TOOLS"

# 1. config and wrappers (hand-written, see scripts/bag/files)
pg_step "Copying config, wrappers and patches"
cp "$HERE/files/env.sh" "$HERE/files/condarc" "$BAG_TOOLS/"
cp "$HERE/files/run_bag.sh" "$BAG_TOOLS/run_bag.sh"
chmod +x "$BAG_TOOLS/run_bag.sh"
cp "$HERE"/patches/*.patch "$BAG_TOOLS/patches/"
sed -i "s|^export BAG_TOOLS=.*|export BAG_TOOLS=$BAG_TOOLS|" "$BAG_TOOLS/env.sh"
# shellcheck disable=SC1091
source "$BAG_TOOLS/env.sh"

# 2. micromamba (static binary)
pg_step "Fetching micromamba (static binary)"
if [ ! -x "$BAG_TOOLS/bin/micromamba" ]; then
  mkdir -p "$BAG_TOOLS/dl"
  pg_download https://micro.mamba.pm/api/micromamba/linux-64/latest "$BAG_TOOLS/dl/mm.tar.bz2"
  tar -xjf "$BAG_TOOLS/dl/mm.tar.bz2" -C "$BAG_TOOLS/dl" bin/micromamba
  mv "$BAG_TOOLS/dl/bin/micromamba" "$BAG_TOOLS/bin/"
else pg_skip "micromamba already present"; fi

# 3. conda-forge env. cbag is C++17-era code: it needs gcc 11 (gcc 16 breaks), boost 1.72
#    (newer boost.geometry breaks), fmt 8 and spdlog 1.9.
pg_step "Creating the conda-forge env (solve and install, output below)"
if [ ! -x "$BAG_TOOLS/env/bin/python" ]; then
  micromamba create -y -p "$BAG_TOOLS/env" -c conda-forge --override-channels \
    python=3.10 cmake ninja make "gxx_linux-64=11" "gcc_linux-64=11" "boost-cpp=1.72" \
    "fmt=8" "spdlog=1.9" yaml-cpp numpy scipy ruamel.yaml jinja2 pexpect pyzmq matplotlib \
    h5py lark-parser sortedcontainers pyyaml pip "setuptools=68" networkx
else pg_skip "env already exists ($BAG_TOOLS/env)"; fi

# 4. sources (https URLs: the .gitmodules of these repos use ssh, so no --recurse-submodules)
pg_step "Cloning sources (10 repos)"
clone() { pg_clone "$1" "$2"; }
S="$BAG_TOOLS/src"
clone https://github.com/bluecheetah/bag "$S/BAG_framework"
clone https://github.com/bluecheetah/pybag "$S/BAG_framework/pybag"
clone https://github.com/bluecheetah/cbag "$S/BAG_framework/pybag/cbag"
clone https://github.com/bluecheetah/cbag_polygon "$S/BAG_framework/pybag/cbag/cbag_polygon"
clone https://github.com/bluecheetah/pybind11_generics "$S/BAG_framework/pybag/pybind11_generics"
clone https://github.com/bluecheetah/pybind11 "$S/BAG_framework/pybag/pybind11_generics/pybind11"
clone https://github.com/bluecheetah/xbase "$S/xbase"
clone https://github.com/bluecheetah/bag3_digital "$S/bag3_digital"
clone https://github.com/bluecheetah/bag3_testbenches "$S/bag3_testbenches"
clone https://github.com/google/skywater-pdk-libs-sky130_bag3_pr "$S/sky130_bag3_pr"

# 5. patches (each applies to a pristine checkout; skipped if already applied)
pg_step "Applying patches"
P="$BAG_TOOLS/patches"
ap() {
  if patch -R -s -f --dry-run "$1" < "$P/$2" > /dev/null 2>&1; then pg_note "$2 already applied, skipped"
  elif patch -N -s "$1" < "$P/$2"; then pg_note "applied $2"
  else pg_note "WARNING: $2 did not apply (ignored, as before)"; fi
}
PB="$S/BAG_framework/pybag"
ap "$PB/cbag/CMakeLists.txt" cbag-CMakeLists.patch                 # shared boost, no tests dir
ap "$PB/cbag/cbag_polygon/CMakeLists.txt" cbag_polygon-CMakeLists.patch
ap "$PB/cbag/include/cbag/spirit/range_def.h" cbag-spirit-range_def.patch
ap "$PB/cbag/include/cbag/spirit/name_unit_def.h" cbag-spirit-name_unit_def.patch
ap "$PB/CMakeLists.txt" pybag-CMakeLists-no-oa.patch               # no OpenAccess
ap "$PB/src/pybag/core.cpp" pybag-core-no-oa.patch
ap "$S/BAG_framework/src/bag/util/immutable.py" bag-collections-abc.patch   # python >= 3.10
ap "$S/sky130_bag3_pr/src/templates_skywater130/tech.py" sky130-no-mim.patch
ap "$S/sky130_bag3_pr/src/templates_skywater130/mos/tech.py" sky130-mos-no-guard-ring-col.patch

# 6. build pybag (Release, OpenAccess-free)
pg_step "Building pybag (C++ extension, the long step)" "$BAG_TOOLS/cache/pybag-build.log"
build_pybag() {
  cd "$PB" && rm -rf build _build &&
    "$BAG_TOOLS/env/bin/python" setup.py build_ext --build-type Release --parallel "$JOBS"
}
if [ ! -f "$PB/_build/lib/pybag/core.pyi" ]; then
  export CC="$BAG_TOOLS/env/bin/x86_64-conda-linux-gnu-gcc" CXX="$BAG_TOOLS/env/bin/x86_64-conda-linux-gnu-g++"
  export PATH="$BAG_TOOLS/env/bin:$PATH" CMAKE_PREFIX_PATH="$BAG_TOOLS/env"
  export CMAKE_POLICY_VERSION_MINIMUM=3.5
  export CXXFLAGS="-include limits -include cstdint -include optional -include string -include memory -include vector -include variant -include stdexcept -include algorithm -include functional"
  unset OA_LINK_DIR OA_INCLUDE_DIR
  pg_run "$BAG_TOOLS/cache/pybag-build.log" build_pybag
  cp "$PB/src/pybag/__init__.py" "$PB/src/pybag/enum.py" "$PB/_build/lib/pybag/"
  rm -rf "$PB/_build/temp"
else pg_skip "pybag already built ($PB/_build/lib/pybag/core.pyi)"; fi

# 7. workspace
pg_step "Setting up the sky130 workspace"
WS="$BAG_TOOLS/ws"
mkdir -p "$WS/tech/gds_setup" "$WS/tech/calibre_setup" "$WS/BagModules" "$WS/gen_libs"
ln -sfn ../src/BAG_framework "$WS/BAG_framework"
ln -sfn tech "$WS/skywater130"       # netlist_setup.yaml prim_files are relative to the ws
cp "$HERE/files/bag_config.yaml" "$HERE/files/aicdo_bag_db.py" "$WS/"
printf 'BAG_prim\nxbase\nbag3_digital\n' > "$WS/bag_libs.def"
cp "$HERE/files/gds.layermap" "$WS/tech/gds_setup/gds.layermap"
: > "$WS/tech/gds_setup/gds.objectmap"
cp "$HERE/files/source.added" "$WS/tech/calibre_setup/source.added"
for f in tech_config.yaml corners_setup.yaml netlist_setup; do
  ln -sfn "../../src/sky130_bag3_pr/$f" "$WS/tech/$f"
done
mkdir -p "$WS/data/bag3_digital/specs_gen"
cp -r "$HERE/files/specs/inv" "$HERE/files/specs/inv_sch" "$WS/data/bag3_digital/specs_gen/"

# 8. smoke test
pg_step "Smoke test: import pybag.core, bag"
"$BAG_TOOLS/run_bag.sh" -c "import pybag.core, bag; print('BAG import OK')"

# 9. IHP SG13G2 tech plugin and workspace (ws_ihp); also refreshes the tech-selecting launcher
pg_step "Installing the IHP SG13G2 plugin and workspace (install_ihp.sh)"
PG_NESTED=1 PG_NEST_TAG=ihp "$HERE/install_ihp.sh"
rm -rf "$BAG_TOOLS/cache/conda-pkgs"
pg_finish
echo "done: $BAG_TOOLS"
