#!/usr/bin/env bash
# Install gLayout (OpenFASOC's gdsfactory-based analog layout generator, PyPI `glayout`) for
# aicdo's `glayout` backend.
#
#   MEMCAP=8G scripts/memcap bash scripts/glayout/install.sh [PREFIX] [options]   # from the aicdo repo root
#
#   PREFIX            install prefix (default ~/Workspace/tools/glayout). Gets venv/ (own Python venv),
#                     and, when no usable system Python exists, python/ (a standalone CPython) and
#                     uv/ (the helper that fetched it).
#   --python PY       Python to build the venv from (default: python3.11 or python3.10 found on PATH or
#                     in $PYENV_ROOT/versions, ~/.pyenv/versions). glayout 0.2.0 pins gdsfactory<=7.7.0
#                     and numpy<=1.24.0, which have wheels for Python 3.10 and 3.11 only. If none is
#                     found, a standalone CPython 3.11 is downloaded with `uv` into PREFIX/python.
#   --version V       glayout version from PyPI (default 0.2.0, env GLAYOUT_VERSION)
#   --pdk-root DIR    the open_pdks install that holds sky130A (default: the first of $PDK_ROOT,
#                     ~/Workspace/tools/PDKs that has a sky130A directory). Only checked and printed:
#                     gLayout carries its own sky130 / gf180 MappedPDK rules and needs no PDK install;
#                     aicdo passes the PDK root to the worker at run time.
#   --no-smoke        skip the smoke run (an nmos and a pmos written to GDS)
#   --force           rebuild over an existing install: removes PREFIX/venv (only that path, only
#                     inside PREFIX), then reinstalls.
#   -q, --quiet       no progress output; -v, --verbose  stream the pip log to the terminal.
#
# Idempotent: finished steps are detected and skipped on a re-run. Nothing is written outside PREFIX
# (pip and uv caches included). Needs network access (PyPI, and python-build-standalone when no
# Python 3.10/3.11 exists). No sudo, no compiler: every dependency has a binary wheel.
# Refuse to be sourced: set -e / exit would close the caller's terminal. Run it with bash.
(return 0 2>/dev/null) && { echo "run with bash, do not source: bash $BASH_SOURCE" >&2; return 1; }
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
. "$HERE/../lib/progress.sh"
usage() { sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//' >&2; exit 2; }
PREFIX=""; PY=""; FORCE=0; SMOKE=1; PDK_ROOT_ARG=""
GLAYOUT_VERSION="${GLAYOUT_VERSION:-0.2.0}"
while [ $# -gt 0 ]; do
  case "$1" in
    --python) PY="${2:?--python needs a value}"; shift ;;
    --version) GLAYOUT_VERSION="${2:?--version needs a value}"; shift ;;
    --pdk-root) PDK_ROOT_ARG="${2:?--pdk-root needs a value}"; shift ;;
    --no-smoke) SMOKE=0 ;;
    --force) FORCE=1 ;;
    -h|--help) usage ;;
    -q|--quiet|-v|--verbose) pg_opt "$1" ;;
    -*) echo "unknown option: $1" >&2; usage ;;
    *) PREFIX="$1" ;;
  esac
  shift
done
PREFIX="$(realpath -m "${PREFIX:-$HOME/Workspace/tools/glayout}")"
V="$PREFIX/venv"; LOGS="$PREFIX/logs"
if [ "$FORCE" = 1 ]; then
  case "$PREFIX" in /|"$HOME") echo "refusing --force on prefix '$PREFIX'" >&2; exit 2 ;; esac
fi

# Python 3.10 or 3.11 with venv + ensurepip (prints its real path)
find_python() {
  local c v d cands=()
  if [ -n "$PY" ]; then cands=("$PY")
  else
    for v in 3.11 3.10; do
      cands+=("$PREFIX/python/cpython-$v-linux-x86_64-gnu/bin/python$v" "python$v")
      for d in "${PYENV_ROOT:-$HOME/.pyenv}"/versions/"$v".*/bin/python; do [ -x "$d" ] && cands+=("$d"); done
    done
  fi
  for c in "${cands[@]}"; do
    c="$(command -v "$c" 2>/dev/null || true)"; [ -n "$c" ] || continue
    if c="$("$c" -c 'import sys,venv,ensurepip; assert (3,10)<=sys.version_info[:2]<=(3,11); print(sys.executable)' 2>/dev/null)"; then
      printf '%s' "$c"; return 0
    fi
  done
  return 1
}

# the PDK root holding sky130A (printed, never modified)
find_pdk_root() {
  local d
  for d in "$PDK_ROOT_ARG" "${PDK_ROOT:-}" "$HOME/Workspace/tools/PDKs"; do
    [ -n "$d" ] && [ -d "$d/sky130A" ] && { printf '%s' "$d"; return 0; }
  done
  return 1
}

pg_begin 5 "Installing gLayout $GLAYOUT_VERSION into $PREFIX"
export PIP_CACHE_DIR="$PREFIX/cache/pip" PIP_DISABLE_PIP_VERSION_CHECK=1 UV_CACHE_DIR="$PREFIX/cache/uv"
export UV_PYTHON_INSTALL_DIR="$PREFIX/python" UV_PYTHON_BIN_DIR="$PREFIX/python/bin"
unset PYTHONPATH PYTHONHOME VIRTUAL_ENV

# 1. Python (system 3.10/3.11, else a standalone CPython 3.11 through uv)
pg_step "Checking Python 3.10/3.11"
mkdir -p "$PREFIX" "$LOGS"
if [ "$FORCE" = 1 ] && [ -e "$V" ]; then pg_note "--force: removing $V"; rm -rf -- "$V"; fi
if PYTHON="$(find_python)"; then
  pg_skip "using $PYTHON ($("$PYTHON" -c 'import sys;print(sys.version.split()[0])'))"
else
  [ -z "$PY" ] || { echo "$PY is not a usable Python 3.10/3.11 with venv and ensurepip." >&2; exit 1; }
  pg_note "no Python 3.10/3.11 on this machine: fetching a standalone CPython 3.11 with uv"
  boot_uv() {
    [ -x "$PREFIX/uv/bin/uv" ] || { python3 -m venv "$PREFIX/uv" && "$PREFIX/uv/bin/pip" install uv; }
    "$PREFIX/uv/bin/uv" python install 3.11
  }
  pg_run "$LOGS/python.log" boot_uv
  PYTHON="$(find_python)" || { echo "the standalone Python 3.11 was not found under $PREFIX/python after uv ran." >&2; exit 1; }
  pg_note "python: $PYTHON"
fi

# 2. venv
pg_step "Creating the venv"
if [ -x "$V/bin/python" ]; then pg_skip "venv already exists ($V)"
else "$PYTHON" -m venv "$V"; fi

# 3. glayout and its pinned dependencies (gdsfactory 7.7.0, numpy 1.24.0, klayout 0.28, pandas, ...)
pg_step "Installing glayout==$GLAYOUT_VERSION (pip)" "$LOGS/pip.log"
if [ "$("$V/bin/python" -c 'from importlib.metadata import version;print(version("glayout"))' 2>/dev/null || true)" = "$GLAYOUT_VERSION" ]; then
  pg_skip "glayout $GLAYOUT_VERSION already installed"
else
  pg_run "$LOGS/pip.log" "$V/bin/pip" install "glayout==$GLAYOUT_VERSION"
fi
GDSF="$("$V/bin/python" -c 'from importlib.metadata import version;print(version("gdsfactory"))')"
pg_note "gdsfactory $GDSF"

# 4. PDK: gLayout's sky130 / gf180 MappedPDKs are bundled; the SKY130 PDK install is only located
pg_step "Locating the SKY130 PDK"
if PDKR="$(find_pdk_root)"; then pg_note "sky130A under $PDKR (aicdo passes it to the worker; nothing is copied)"
else pg_note "no sky130A found (set --pdk-root or \$PDK_ROOT): device generation does not need it, DRC and LVS do"; fi

# 5. verify
pg_step "Verifying: import and a smoke run (nmos, pmos to GDS)" "$LOGS/smoke.log"
VER="$("$V/bin/python" -c 'from importlib.metadata import version;print(version("glayout"))')"
if [ "$SMOKE" = 1 ]; then
  SM="$PREFIX/smoke"; rm -rf "$SM"; mkdir -p "$SM"
  smoke() {
    cd "$SM" && MPLBACKEND=Agg "$V/bin/python" - <<'PY'
from glayout import sky130, gf180, nmos, pmos
for name, pdk in (("sky130", sky130), ("gf180", gf180)):
    for kind, fn in (("nmos", nmos), ("pmos", pmos)):
        c = fn(pdk, width=1.0, fingers=2)
        c.name = f"{name}_{kind}"
        c.write_gds(f"{name}_{kind}.gds")
print("smoke ok")
PY
  }
  pg_run "$LOGS/smoke.log" smoke
  for f in sky130_nmos sky130_pmos gf180_nmos gf180_pmos; do
    [ -s "$SM/$f.gds" ] || { echo "smoke run did not write $f.gds (see $LOGS/smoke.log)" >&2; exit 1; }
  done
  pg_note "smoke run wrote sky130 and gf180 nmos / pmos GDS"
  rm -rf "$SM"
else pg_note "smoke run skipped (--no-smoke)"; fi
pg_finish

cat <<MSG

gLayout installed: $PREFIX  (glayout $VER, gdsfactory $GDSF)

Add this to <project>/.aicdo/config.toml:

[backends.glayout]
python = "$V/bin/python"

Check: aicdo backends probe glayout
MSG
