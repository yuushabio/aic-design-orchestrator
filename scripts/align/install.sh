#!/usr/bin/env bash
# Install ALIGN-public (placer and router in C++, Python flow) for aicdo's `align` backend.
#
#   MEMCAP=8G scripts/memcap bash scripts/align/install.sh [PREFIX] [options]    # from the aicdo repo root
#
#   PREFIX            install prefix (default ~/Workspace/tools/align). Gets venv/ (own Python venv) and
#                     ALIGN-public/ (the checkout; the editable install and the C++ build tree live in
#                     it). It does not collide with a separate ~/Workspace/tools/ALIGN-public checkout.
#   --python PY       Python to build the venv from (default: the newest of python3.13 .. python3.10
#                     found on PATH or in $PYENV_ROOT/versions, ~/.pyenv/versions). ALIGN needs 3.10-3.13.
#   --jobs N          parallel C++ build jobs (default 4, env JOBS; sets CMAKE_BUILD_PARALLEL_LEVEL).
#                     Keep it small: ALIGN's C++ is memory hungry under the 8 GB cap.
#   --rev REV         commit/tag to build (default 9746c41adf984acc5f3b89585cd81ec38a644511, env ALIGN_REV)
#   --repo URL        upstream URL (default https://github.com/ALIGN-analoglayout/ALIGN-public)
#   --fork URL        second remote the pinned rev is fetched from if upstream lacks it (default
#                     https://github.com/yuushabio/ALIGN-public). The pinned rev carries build fixes for
#                     current toolchains (vendored nlohmann_json, spdlog/fmt, prebuilt ILP libs) and
#                     lives on this fork only. PDK submodules are not needed (aicdo ships the PDKs).
#   --bundled-deps    build fmt, spdlog and lp_solve into PREFIX/deps even when the system has them. Without
#                     the flag they are built there only when the system lacks fmt (CMake config) or the
#                     spdlog headers (libfmt-dev / libspdlog-dev are optional), and lp_solve only when
#                     liblpsolve55.so is missing (liblpsolve55-dev is optional): then Debian's lp-solve
#                     5.5.2.14-5 (orig tarball + debian/patches, sha256-checked, shared liblpsolve55.so
#                     linked to COLAMD) goes to PREFIX/deps/lib/lp_solve, and SuiteSparse_config 7.12.2 +
#                     COLAMD 3.3.5 are built there too if the system has no COLAMD. Needs patch and gcc. fmt 10.1.1 (static, PIC) and
#                     spdlog 1.15.3 (headers only) are fetched as GitHub tarballs, no sudo. Versions:
#                     FMT_VER / SPDLOG_VER in scripts/align/deps.sh.
#   --no-smoke        skip the smoke run
#   --force           rebuild over an existing install: removes PREFIX/venv and PREFIX/ALIGN-public
#                     (only those two paths, only inside PREFIX), then reinstalls.
#   -q, --quiet       no progress output; -v, --verbose  stream the build log to the terminal.
#
# Idempotent: finished steps are detected and skipped on a re-run. Nothing is written outside PREFIX
# (pip cache included). The build downloads boost, superlu, cbc and spdlog (and lpsolve, if not bundled) through CMake
# FetchContent, so it needs network access (plus the fmt/spdlog tarballs when they are bundled). No sudo: missing system packages are only named.
# Refuse to be sourced: set -e / exit would close the caller's terminal. Run it with bash.
(return 0 2>/dev/null) && { echo "run with bash, do not source: bash $BASH_SOURCE" >&2; return 1; }
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
. "$HERE/../lib/progress.sh"
# shellcheck disable=SC1091
. "$HERE/deps.sh"
usage() { sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//' >&2; exit 2; }
PREFIX=""; PY=""; FORCE=0; SMOKE=1; BUNDLED=0
JOBS="${JOBS:-4}"
ALIGN_REV="${ALIGN_REV:-9746c41adf984acc5f3b89585cd81ec38a644511}"
ALIGN_REPO="${ALIGN_REPO:-https://github.com/ALIGN-analoglayout/ALIGN-public}"
ALIGN_FORK="${ALIGN_FORK:-https://github.com/yuushabio/ALIGN-public}"
while [ $# -gt 0 ]; do
  case "$1" in
    --python) PY="${2:?--python needs a value}"; shift ;;
    --jobs) JOBS="${2:?--jobs needs a value}"; shift ;;
    --rev) ALIGN_REV="${2:?--rev needs a value}"; shift ;;
    --repo) ALIGN_REPO="${2:?--repo needs a value}"; shift ;;
    --fork) ALIGN_FORK="${2:?--fork needs a value}"; shift ;;
    --bundled-deps) BUNDLED=1 ;;
    --no-smoke) SMOKE=0 ;;
    --force) FORCE=1 ;;
    -h|--help) usage ;;
    -q|--quiet|-v|--verbose) pg_opt "$1" ;;
    -*) echo "unknown option: $1" >&2; usage ;;
    *) PREFIX="$1" ;;
  esac
  shift
done
case "$JOBS" in ''|*[!0-9]*|0) echo "--jobs must be a positive integer" >&2; exit 2 ;; esac
PREFIX="$(realpath -m "${PREFIX:-$HOME/Workspace/tools/align}")"
V="$PREFIX/venv"; SRC="$PREFIX/ALIGN-public"; LOGS="$PREFIX/logs"
BIN="$V/bin/schematic2layout.py"
if [ "$FORCE" = 1 ]; then
  case "$PREFIX" in /|"$HOME") echo "refusing --force on prefix '$PREFIX'" >&2; exit 2 ;; esac
fi

# Python 3.10-3.13 with venv + ensurepip (prints its real path)
find_python() {
  local c v d cands=()
  if [ -n "$PY" ]; then cands=("$PY")
  else
    for v in 3.13 3.12 3.11 3.10; do
      cands+=("python$v")
      for d in "${PYENV_ROOT:-$HOME/.pyenv}"/versions/"$v".*/bin/python; do [ -x "$d" ] && cands+=("$d"); done
    done
  fi
  for c in "${cands[@]}"; do
    c="$(command -v "$c" 2>/dev/null || true)"; [ -n "$c" ] || continue
    # print the real interpreter (pyenv shims resolve to the version's own binary)
    if c="$("$c" -c 'import sys,venv,ensurepip; assert (3,10)<=sys.version_info[:2]<=(3,13); print(sys.executable)' 2>/dev/null)"; then
      printf '%s' "$c"; return 0
    fi
  done
  return 1
}

# system packages: only named, never installed (no sudo). cmake and ninja come from pip; boost,
# cbc, superlu and spdlog are fetched and built by ALIGN's CMake; lp_solve too unless bundled (see deps.sh).
check_system() {
  local miss=() c
  for c in g++ gcc make git patch; do command -v "$c" >/dev/null || miss+=("$c"); done
  command -v curl >/dev/null || command -v wget >/dev/null || miss+=(curl)
  if [ "${#miss[@]}" -gt 0 ]; then
    echo "missing system packages (command names): ${miss[*]}" >&2
    echo "install them with:  sudo apt install build-essential git curl patch" >&2
    exit 1
  fi
}

pg_begin 7 "Installing ALIGN into $PREFIX"

# 1. system check, Python, --force cleanup
pg_step "Checking system packages and Python"
check_system
PYTHON="$(find_python)" || {
  echo "no usable Python 3.10-3.13 with venv/ensurepip found (tried ${PY:-python3.13..python3.10 on PATH and ~/.pyenv})." >&2
  echo "pass one with --python /path/to/python3.1x, or: sudo apt install python3.12-venv python3.12-dev" >&2
  exit 1
}
pg_note "python: $PYTHON ($("$PYTHON" -c 'import sys;print(sys.version.split()[0])'))"
if [ "$FORCE" = 1 ]; then
  for d in "$V" "$SRC"; do
    if [ -e "$d" ]; then pg_note "--force: removing $d"; rm -rf -- "$d"; fi
  done
fi
mkdir -p "$PREFIX" "$LOGS"

# 2. sources: shallow fetch of the pinned rev (the full upstream history is ~350 MB and very slow
#    to clone). Tried on upstream first, then on the fork, which carries the pinned build-fix commit.
pg_step "Fetching ALIGN-public at ${ALIGN_REV:0:12} (shallow)" "$LOGS/clone.log"
mkdir -p "$SRC"; cd "$SRC"
[ -d .git ] || git init -q .
git remote get-url origin >/dev/null 2>&1 || git remote add origin "$ALIGN_REPO"
git remote get-url fork >/dev/null 2>&1 || git remote add fork "$ALIGN_FORK"
if [ "$(git rev-parse -q --verify HEAD 2>/dev/null || echo none)" = "$(git rev-parse -q --verify "${ALIGN_REV}^{commit}" 2>/dev/null || echo none)" ] \
   && [ -f setup.py ]; then
  pg_skip "ALIGN-public already at ${ALIGN_REV:0:12}"
else
  if ! git rev-parse -q --verify "${ALIGN_REV}^{commit}" >/dev/null; then
    fetch_rev() { git fetch --depth 1 origin "$ALIGN_REV" || git fetch --depth 1 fork "$ALIGN_REV"; }
    pg_run "$LOGS/clone.log" fetch_rev
  fi
  pg_run -a "$LOGS/clone.log" git checkout -q -f "$ALIGN_REV"
  pg_note "ALIGN-public at $(git rev-parse --short=12 HEAD)"
fi

# 3. venv (self-contained, under the prefix)
pg_step "Creating the venv"
if [ -x "$V/bin/python" ]; then pg_skip "venv already exists ($V)"
else "$PYTHON" -m venv "$V"; fi
export PIP_CACHE_DIR="$PREFIX/cache/pip" PIP_DISABLE_PIP_VERSION_CHECK=1
export PATH="$V/bin:$PATH"
unset PYTHONPATH PYTHONHOME VIRTUAL_ENV

# 4. build requirements (install_deps.sh minus the test-only packages)
pg_step "Installing build requirements (pip)" "$LOGS/pip-deps.log"
if "$V/bin/python" -c 'import skbuild, pybind11, ninja, cmake, z3, mip, dash' 2>/dev/null; then
  pg_skip "build requirements already installed"
else
  pg_run "$LOGS/pip-deps.log" "$V/bin/pip" install setuptools wheel pybind11 scikit-build 'cmake>=3.26,<4.0' ninja \
    'networkx>=2.4' python-gdsii gdspy pyyaml 'pydantic>=1.9.2,<=1.20' z3-solver mip more-itertools \
    colorlog plotly numpy pandas werkzeug dash memory_profiler flatdict
fi

# 5. fmt, spdlog and lp_solve: ALIGN's PnR build needs fmt (CMake config) and the spdlog headers; with
#    only one of them it falls back to a spdlog without fmt::fmt and the link fails. A missing
#    lp_solve would be fetched by ALIGN's CMake as 5.5.2.11 from SourceForge; the reference machine
#    uses Debian's 5.5.2.14-5, so that is built from the Debian source package instead (with COLAMD).
#    Use the system ones when present, else build them into PREFIX/deps (no sudo) and point CMake at them.
pg_step "Checking fmt, spdlog and lp_solve (system, else bundled into $PREFIX/deps)" "$LOGS/deps.log"
DEPS="$PREFIX/deps"
align_deps_detect "$V/bin/cmake"
if [ "$BUNDLED" = 1 ]; then WHAT="fmt spdlog lpsolve"; else WHAT="$(align_deps_what)"; fi
if [ -n "$WHAT" ]; then
  if [ "$BUNDLED" = 1 ]; then pg_note "--bundled-deps: not using system fmt/spdlog/lp_solve"
  else pg_note "system is missing: $ALIGN_DEPS_MISSING"; fi
  if align_deps_present "$DEPS" "$WHAT"; then pg_skip "bundled $WHAT already in $DEPS"
  else
    align_deps_build "$DEPS" "$LOGS/deps.log" "$PREFIX/cache/deps-src" "$WHAT"   # runs its own pg_run steps
  fi
  align_deps_env "$DEPS"
  pg_note "bundled in $DEPS: $WHAT (fmt $FMT_VER, spdlog $SPDLOG_VER, lp_solve Debian $LPSOLVE_DEB_VER)"
else
  pg_note "fmt/spdlog/lp_solve source: system (fmt CMake config, spdlog headers and liblpsolve55 found)"
  pg_skip "no bundled fmt/spdlog/lp_solve needed"
fi

# 6. editable install: builds the C++ placer and router through scikit-build/CMake. This is the
#    README's `python setup.py develop -v`; a PEP 660 `pip install -e .` skips the CMake build and
#    yields a Python-only install without the PnR module.
pg_step "Building ALIGN (setup.py develop, C++ placer and router, the long step; $JOBS jobs)" "$LOGS/build.log"
if ls "$SRC"/align/PnR*.so >/dev/null 2>&1 && [ -f "$BIN" ] && "$BIN" --version >/dev/null 2>&1; then
  pg_skip "ALIGN already installed (editable, $BIN)"
else
  export CMAKE_BUILD_PARALLEL_LEVEL="$JOBS" MAKEFLAGS="-j$JOBS"
  export CMAKE_GENERATOR=Ninja CMAKE_POLICY_VERSION_MINIMUM=3.5
  build_align() { cd "$SRC" && "$V/bin/python" setup.py develop -v; }
  pg_run "$LOGS/build.log" build_align
fi

# 7. verify
pg_step "Verifying: schematic2layout.py --version and a smoke run" "$LOGS/smoke.log"
[ -x "$BIN" ] || { echo "missing $BIN after the install" >&2; exit 1; }
VER="$("$BIN" --version)"
pg_note "$VER"
if [ "$SMOKE" = 1 ]; then
  SM="$PREFIX/smoke"; rm -rf "$SM"; mkdir -p "$SM/work"
  # ALIGN example on its mock FinFET PDK, placement only, in a scratch dir inside PREFIX (needs ~6 GB RAM: the placer is memory hungry even for tiny cells; telescopic_ota exceeds an 8 GB cap)
  ( cd "$SM" && pg_run "$LOGS/smoke.log" "$BIN" "$SRC/examples/inverter_v1" \
      -p "$SRC/pdks/FinFET14nm_Mock_PDK" -w "$SM/work" --flow_stop 3_pnr:place )
  if find "$SM/work" -name '*placement_verilog.json' 2>/dev/null | grep -q .; then
    pg_note "smoke run produced placement output"
  else echo "smoke run finished but produced no placement output (see $LOGS/smoke.log)" >&2; exit 1; fi
  rm -rf "$SM"
else pg_note "smoke run skipped (--no-smoke)"; fi
pg_finish

cat <<MSG

ALIGN installed: $PREFIX  ($VER)

Add this to <project>/.aicdo/config.toml:

[backends.align]
binary = "$BIN"
align_home = "$SRC"

The IHP SG13G2 and SKY130 ALIGN PDKs ship in the aicdo repo (src/aicdo/backends/align/pdks/),
so no PDK install is needed. Check: aicdo backends probe align
MSG
