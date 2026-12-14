#!/usr/bin/env bash
# Install MAGICAL (magical-eda/MAGICAL, branch `docker`, with its IdeaPlaceEx / anaroute /
# ConstGen / device_generation submodules) for aicdo's `magical` backend, without sudo.
#
#   scripts/memcap bash scripts/magical/install.sh [PREFIX] [--force]     # from the aicdo repo root
#   MEMCAP=6G scripts/memcap bash scripts/magical/install.sh ...
#
#   PREFIX     install prefix (default ~/Workspace/tools/magical). Gets venv/ (conda env, py3.8),
#              src/ (the MAGICAL checkout) and run_magical.sh.
#   BUILD      build dir (default PREFIX-build, env BUILD or --build DIR): micromamba, package and
#              pip caches, Limbo, pybind11, Boost 1.74 headers, logs. Safe to delete afterwards
#              (nothing in PREFIX refers to it at run time).
#   -q, --quiet     no progress output (old behaviour); -v, --verbose  stream build logs to the terminal.
#   --force    reinstall over a prefix that already holds a working install (the existing
#              venv/ and src/ are removed first). Without it such a prefix is refused.
#
# Nothing is written to ~/.cache, ~/.config or ~/.local. Steps are idempotent: a finished step
# leaves a marker in BUILD/done and is skipped on a re-run after a failure. JOBS sets make -j.
# Sources are pinned to the revisions tested here (override with MAGICAL_REV, LIMBO_REV).
# Refuse to be sourced: set -e / exit would close the caller's terminal. Run it with bash.
(return 0 2>/dev/null) && { echo "run with bash, do not source: bash $BASH_SOURCE" >&2; return 1; }
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
. "$HERE/../lib/progress.sh"
# shellcheck disable=SC1091
. "$HERE/../lib/copytree.sh"
PREFIX=""; BUILD="${BUILD:-}"; FORCE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --force) FORCE=1 ;;
    --build) BUILD="$2"; shift ;;
    -q|--quiet|-v|--verbose) pg_opt "$1" ;;
    *) PREFIX="$1" ;;
  esac
  shift
done
PREFIX="$(realpath -m "${PREFIX:-$HOME/Workspace/tools/magical}")"
BUILD="$(realpath -m "${BUILD:-$PREFIX-build}")"
JOBS="${JOBS:-4}"
MAGICAL_REV="${MAGICAL_REV:-e40e4f311dc4939da92b7713b96697076ceae970}"   # branch docker
LIMBO_REV="${LIMBO_REV:-6c115bfb1d4dca3a92044d505ee00456aac2bd45}"
PYBIND11_TAG="v2.10.4"
V="$PREFIX/venv"; S="$PREFIX/src"

if [ -x "$V/bin/python" ] && [ -f "$PREFIX/run_magical.sh" ] && [ "$FORCE" != 1 ]; then
  echo "refusing: $PREFIX already holds an install (venv/ and run_magical.sh); use --force to redo it" >&2
  exit 2
fi
if [ "$FORCE" = 1 ]; then rm -rf "$V" "$S" "$PREFIX/run_magical.sh" "$BUILD/done" "$BUILD/limbo"; fi
mkdir -p "$PREFIX" "$BUILD"/{bin,dl,log,done,tmp,pipcache,pkgs,mamba,xdg}

# all caches into the build dir
export MAMBA_ROOT_PREFIX="$BUILD/mamba" CONDA_PKGS_DIRS="$BUILD/pkgs"
export PIP_CACHE_DIR="$BUILD/pipcache" TMPDIR="$BUILD/tmp" XDG_CACHE_HOME="$BUILD/xdg"
export PIP_DISABLE_PIP_VERSION_CHECK=1
LOG="$BUILD/log"
# step MARKER TITLE [LOG]: banner; returns 1 (and says so) if the marker shows it already ran
step() {
  pg_step "$2" "${3:-}"
  if [ -f "$BUILD/done/$1" ]; then pg_skip "already done (marker $BUILD/done/$1)"; return 1; fi
  return 0
}
done_() { touch "$BUILD/done/$1"; }

pg_begin 12 "Installing MAGICAL into $PREFIX (build dir $BUILD)"
# 1. micromamba (static binary)
pg_step "Fetching micromamba (static binary)"
if [ ! -x "$BUILD/bin/micromamba" ]; then
  pg_download https://micro.mamba.pm/api/micromamba/linux-64/latest "$BUILD/dl/mm.tar.bz2"
  tar -xjf "$BUILD/dl/mm.tar.bz2" -C "$BUILD/dl" bin/micromamba
  mv "$BUILD/dl/bin/micromamba" "$BUILD/bin/"
else pg_skip "micromamba already present"; fi

# 2. conda-forge env (python 3.8; gcc 11 for the 2019-era C++; boost/lemon/eigen/lpsolve/sparsehash)
if step env "Creating the conda-forge env (python 3.8, gcc 11, boost, lemon, ...) and pip deps" "$LOG/env.log"; then
  pg_run "$LOG/env.log" "$BUILD/bin/micromamba" create -y -p "$V" -c conda-forge --override-channels \
    python=3.8 numpy scipy matplotlib networkx cython pybind11 libboost-devel lemon eigen \
    sparsehash lpsolve55 cmake bison flex "gxx_linux-64=11" make zlib libxcrypt pyparsing pip
  export PATH="$V/bin:$PATH"
  pg_note "pip deps, log: $LOG/deps.log"
  pg_run "$LOG/deps.log" pip install future "git+https://github.com/jayl940712/gdspy.git"
  done_ env
fi

# 3. sources: MAGICAL (docker branch, pinned) with submodules; Limbo; pybind11 2.10 (the
#    submodules' CMake uses its pybind11_add_module with NO_EXTRAS); Boost 1.74 headers
if step src "Fetching sources (MAGICAL + submodules, Limbo, pybind11, Boost 1.74 headers)" "$LOG/clone.log"; then
  export PG_CLONE_LOG="$LOG/clone.log"
  pg_clone https://github.com/magical-eda/MAGICAL.git "$S" --recursive -b docker
  git -C "$S" checkout -q "$MAGICAL_REV"
  pg_run -a "$LOG/clone.log" git -C "$S" submodule update -q --init --recursive
  pg_clone https://github.com/limbo018/Limbo.git "$BUILD/Limbo"
  git -C "$BUILD/Limbo" checkout -q "$LIMBO_REV"
  pg_clone https://github.com/pybind/pybind11.git "$BUILD/pybind11" -b "$PYBIND11_TAG" --depth 1
  if [ ! -d "$BUILD/boost174/boost" ]; then
    pg_download https://archives.boost.io/release/1.74.0/source/boost_1_74_0.tar.bz2 "$BUILD/dl/boost_1_74_0.tar.bz2"
    tar -xjf "$BUILD/dl/boost_1_74_0.tar.bz2" -C "$BUILD/dl" boost_1_74_0/boost
    mkdir -p "$BUILD/boost174" && mv "$BUILD/dl/boost_1_74_0/boost" "$BUILD/boost174/boost"
    rm -rf "$BUILD/dl/boost_1_74_0" "$BUILD/dl/boost_1_74_0.tar.bz2"
  else pg_note "Boost 1.74 headers already present, skipped"; fi
  done_ src
fi

# 4. patches (each applies to the pinned checkout; skipped if already applied). Paths inside a
#    patch are relative to the directory given here (git diff -p1).
if step patch "Applying patches to the MAGICAL sources"; then
  ap() { # dir patch
    if patch -p1 -N -s --dry-run -d "$1" < "$HERE/patches/$2" > /dev/null 2>&1; then
      patch -p1 -N -s -d "$1" < "$HERE/patches/$2"
    elif patch -p1 -R -s --dry-run -d "$1" < "$HERE/patches/$2" > /dev/null 2>&1; then
      pg_note "$2 already applied, skipped"
    else
      echo "patch $2 does not apply to $1" >&2; exit 1
    fi
  }
  ap "$S"             magical_flow-cxx-abi.patch          # CMAKE_CXX_ABI default 0 -> 1
  ap "$S/IdeaPlaceEx" ideaplaceex-cxx-abi.patch           # same
  ap "$S/ConstGen"    constgen-build-and-selfsym.patch    # ABI, -O2, NO_EXTRAS, addSelfSym crash
  ap "$S/anaroute"    anaroute-cmake.patch                # ABI, -O1, NO_EXTRAS, Boost 1.74 first
  ap "$S/anaroute"    anaroute-using-namespace.patch      # `using namespace std` below includes
  done_ patch
fi

# build environment (also kept as BUILD/env.sh for manual rebuilds)
cat > "$BUILD/env.sh" <<ENVEOF
export V="$V"
export PATH="\$V/bin:\$PATH"
export CC="\$V/bin/x86_64-conda-linux-gnu-gcc" CXX="\$V/bin/x86_64-conda-linux-gnu-g++"
export CMAKE_PREFIX_PATH="\$V" CMAKE_POLICY_VERSION_MINIMUM=3.5
export LIMBO_DIR="$BUILD/limbo" LIMBO_INC="$BUILD/limbo/include"
export LEMON_DIR="\$V" EIGEN_INC="\$V/include/eigen3" PYBIND11_DIR="$BUILD/pybind11"
export LPSOLVE_DIR="\$V/lib" SPARSE_HASH_DIR="\$V" BOOST_ROOT="\$V"
export BOOST174_DIR="$BUILD/boost174"
export CPATH="\$V/include/lpsolve:\$V/include"
export LD_LIBRARY_PATH="\$V/lib\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}"
export MAMBA_ROOT_PREFIX="$BUILD/mamba" CONDA_PKGS_DIRS="$BUILD/pkgs"
export PIP_CACHE_DIR="$BUILD/pipcache" TMPDIR="$BUILD/tmp" XDG_CACHE_HOME="$BUILD/xdg"
ENVEOF
# shellcheck disable=SC1091
. "$BUILD/env.sh"

# 5. Limbo (needs the new std::string ABI; solvers/algorithms are header-only, so their headers
#    are copied next to the installed ones)
build_limbo() {
  cd "$BUILD/Limbo" && rm -rf build && mkdir -p build && cd build &&
    cmake .. -DCMAKE_POLICY_VERSION_MINIMUM=3.5 -DCMAKE_INSTALL_PREFIX="$LIMBO_DIR" \
      -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_ABI=1 -DBOOST_ROOT="$V" -DCMAKE_CXX_FLAGS="-fPIC" \
      -DALGORITHMS=OFF -DSOLVERS=OFF -DGENERATE_DOCS=OFF -DENABLE_TEST=OFF &&
    make -j"$JOBS" && make install
}
if step limbo "Building Limbo (C++, new std::string ABI)" "$LOG/limbo-make.log"; then
  pg_run "$LOG/limbo-make.log" build_limbo
  mkdir -p "$LIMBO_DIR/include"
  (cd "$BUILD/Limbo" && find limbo \( -name '*.h' -o -name '*.hpp' -o -name '*.tcc' \) -print0 |
    copy_noclobber "$BUILD/Limbo" "$LIMBO_DIR/include")
  done_ limbo
fi

# 6. the five pip installs (each runs its own CMake build). wnlib is not needed: IdeaPlaceEx
#    builds with it disabled.
for pkg in device_generation ConstGen IdeaPlaceEx anaroute flow/cpp/magical_flow; do
  name="$(echo "$pkg" | tr / _)"
  if step "pip-$name" "pip install $pkg (CMake build)" "$LOG/pip-$name.log"; then
    export CMAKE_BUILD_PARALLEL_LEVEL="$JOBS"
    pg_run "$LOG/pip-$name.log" pip install "$S/$pkg/"
    done_ "pip-$name"
  fi
done

pg_step "Writing the run_magical.sh wrapper"
# 7. wrapper: run_magical.sh flow.json (one-shot flow) | script.py args... (in MAGICAL's python)
cat > "$PREFIX/run_magical.sh" <<'EOF'
#!/bin/sh
# MAGICAL wrapper (written by scripts/magical/install.sh, see docs/install.md).
#   run_magical.sh flow.json              one-shot flow (Magical.py)
#   run_magical.sh script.py [args...]    run a script (e.g. aicdo's driver.py) in MAGICAL's python
HOME_DIR=$(cd "$(dirname "$0")" && pwd)
PY="$HOME_DIR/venv/bin/python"
export LD_LIBRARY_PATH="$HOME_DIR/venv/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export PYTHONPATH="$HOME_DIR/src/flow/python${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONUNBUFFERED=1
case "$1" in
  *.py) exec "$PY" "$@" ;;
  *) mkdir -p gds; exec "$PY" "$HOME_DIR/src/flow/python/Magical.py" "$@" ;;
esac
EOF
chmod +x "$PREFIX/run_magical.sh"

# 8. final check: import every built module through the wrapper
pg_step "Final check: import every built module"
cat > "$BUILD/check.py" <<'EOF'
import sys
import anaroutePy, ConstGenPy, IdeaPlaceExPy, device_generation, gdspy  # noqa: F401
import magicalFlow  # noqa: F401
print("MAGICAL import OK (python %d.%d)" % sys.version_info[:2])
EOF
"$PREFIX/run_magical.sh" "$BUILD/check.py"
pg_finish
echo "done: $PREFIX  (build dir $BUILD can be deleted)"
