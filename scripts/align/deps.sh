#!/usr/bin/env bash
# fmt, spdlog and lp_solve for ALIGN's PnR build (sourced by install.sh and the unit test; do not run it).
#
# ALIGN's PlaceRouteHierFlow/thirdparty/spdlog.cmake uses header-only spdlog plus an external fmt when
# find_path(spdlog/spdlog.h) and find_package(fmt CONFIG) both succeed; otherwise it fetches spdlog 1.9.2,
# which has no fmt::fmt target, and the PnR link fails. align_deps_detect reports what the system has,
# align_deps_build builds the missing pieces into PREFIX/deps without sudo, align_deps_env exports the
# search paths so that ALIGN's CMake finds them.
#
# lp_solve: ALIGN's PlaceRouteHierFlow/thirdparty/lpsolve.cmake uses a system liblpsolve55.so (find_library
# with the suffixes lpsolve and lp_solve) and otherwise builds lp_solve 5.5.2.11 from SourceForge. The
# reference machine uses Debian's lp-solve 5.5.2.14-5 (patched, linked against SuiteSparse COLAMD), so a
# missing lp_solve is built here from that Debian source package instead: PREFIX/deps/lib/lp_solve/
# liblpsolve55.so and PREFIX/deps/include/lpsolve, which ALIGN's CMake finds through CMAKE_PREFIX_PATH.
# When COLAMD is also missing, SuiteSparse_config and COLAMD are built from the SuiteSparse release.

FMT_VER="${FMT_VER:-10.1.1}"
SPDLOG_VER="${SPDLOG_VER:-1.15.3}"
FMT_URL="${FMT_URL:-https://github.com/fmtlib/fmt/archive/refs/tags/$FMT_VER.tar.gz}"
SPDLOG_URL="${SPDLOG_URL:-https://github.com/gabime/spdlog/archive/refs/tags/v$SPDLOG_VER.tar.gz}"

# Debian lp-solve 5.5.2.14-5 source package. Each file: sha256 and URLs tried in order (deb.debian.org
# keeps only current versions; snapshot.debian.org/file/<sha1> is content-addressed and permanent).
LPSOLVE_DEB_VER="5.5.2.14-5"
LPSOLVE_ORIG_SHA256="a4bbdc881128bdbe920a38e134c9add5db47f9aa814a0a018ba940b0f3c278c3"
LPSOLVE_ORIG_URLS="${LPSOLVE_ORIG_URLS:-https://deb.debian.org/debian/pool/main/l/lp-solve/lp-solve_5.5.2.14.orig.tar.gz https://snapshot.debian.org/file/05c220bba401ca7c9255fee0f5fd348c698d4814}"
LPSOLVE_DEBIAN_SHA256="54670b5ad9ebd480da69036cdb4c8458c4db807f1d22cfff355e2d5bfb6c0b85"
LPSOLVE_DEBIAN_URLS="${LPSOLVE_DEBIAN_URLS:-https://deb.debian.org/debian/pool/main/l/lp-solve/lp-solve_5.5.2.14-5.debian.tar.xz https://snapshot.debian.org/file/038c407dbeba421f59498800572388e556085b13}"
# SuiteSparse 7.12.2 (SuiteSparse_config 7.12.2, COLAMD 3.3.5, the versions of the reference machine)
SUITESPARSE_VER="${SUITESPARSE_VER:-7.12.2}"
SUITESPARSE_SHA256="679412daa5f69af96d6976595c1ac64f252287a56e98cc4a8155d09cc7fd69e8"
SUITESPARSE_URLS="${SUITESPARSE_URLS:-https://github.com/DrTimothyAldenDavis/SuiteSparse/archive/refs/tags/v$SUITESPARSE_VER.tar.gz}"

# fmt through CMake's own config search (CMAKE_PREFIX_PATH included): the same call ALIGN makes.
align_deps_have_fmt() { # [CMAKE]
  local cm="${1:-cmake}" d rc
  command -v "$cm" >/dev/null 2>&1 || return 1
  d="$(mktemp -d)"
  printf 'cmake_minimum_required(VERSION 3.5)\nproject(p LANGUAGES NONE)\nfind_package(fmt CONFIG QUIET)\nif(NOT fmt_FOUND)\n  message(FATAL_ERROR "no fmt")\nendif()\n' >"$d/CMakeLists.txt"
  "$cm" -S "$d" -B "$d/b" >/dev/null 2>&1 && rc=0 || rc=1
  rm -rf "$d"; return $rc
}

# spdlog/spdlog.h on the include paths CMake's find_path searches (plus the compiler's env paths)
align_deps_have_spdlog() {
  local d p mach
  mach="$(gcc -dumpmachine 2>/dev/null || echo x86_64-linux-gnu)"
  local IFS=:
  for d in ${CPATH:-} ${C_INCLUDE_PATH:-} ${CPLUS_INCLUDE_PATH:-} ${CMAKE_INCLUDE_PATH:-}; do
    [ -f "$d/spdlog/spdlog.h" ] && return 0
  done
  for p in ${CMAKE_PREFIX_PATH:-}; do [ -f "$p/include/spdlog/spdlog.h" ] && return 0; done
  for d in /usr/include /usr/local/include "/usr/include/$mach"; do
    [ -f "$d/spdlog/spdlog.h" ] && return 0
  done
  return 1
}

# lp_solve through CMake's own search, with the calls ALIGN's lpsolve.cmake makes (library and header).
align_deps_have_lpsolve() { # [CMAKE]
  local cm="${1:-cmake}" d rc
  command -v "$cm" >/dev/null 2>&1 || return 1
  d="$(mktemp -d)"
  cat >"$d/CMakeLists.txt" <<'EOF'
cmake_minimum_required(VERSION 3.5)
project(p LANGUAGES NONE)
find_library(lpsolve_lib NAMES lpsolve55 liblpsolve55.so PATH_SUFFIXES lpsolve lp_solve)
find_path(lpsolve_include_dir NAMES lp_lib.h PATH_SUFFIXES lpsolve lp_solve)
if(NOT lpsolve_lib OR NOT lpsolve_include_dir)
  message(FATAL_ERROR "no lp_solve")
endif()
EOF
  "$cm" -S "$d" -B "$d/b" >/dev/null 2>&1 && rc=0 || rc=1
  rm -rf "$d"; return $rc
}

# COLAMD (header and linkable library) as lp_solve's Debian build uses it: compile and link a probe.
# Optional DEPS_DIR: also look in a bundled prefix.
align_deps_have_colamd() {
  local d rc inc="" lib=""
  d="$(mktemp -d)"
  if [ -n "${1:-}" ]; then inc="-I$1/include -I$1/include/suitesparse"; lib="-L$1/lib"; fi
  printf '#include <colamd.h>\nint main(void){double k[COLAMD_KNOBS]; colamd_set_defaults(k); return 0;}\n' >"$d/p.c"
  # shellcheck disable=SC2086
  gcc $inc -I/usr/include/suitesparse "$d/p.c" -o "$d/p" $lib -lcolamd >/dev/null 2>&1 && rc=0 || rc=1
  rm -rf "$d"; return $rc
}

# Sets ALIGN_DEPS_MISSING to the missing parts (fmt spdlog lpsolve), possibly empty.
align_deps_detect() { # [CMAKE]
  ALIGN_DEPS_MISSING=""
  align_deps_have_fmt "${1:-cmake}" || ALIGN_DEPS_MISSING="fmt"
  align_deps_have_spdlog || ALIGN_DEPS_MISSING="${ALIGN_DEPS_MISSING:+$ALIGN_DEPS_MISSING }spdlog"
  align_deps_have_lpsolve "${1:-cmake}" || ALIGN_DEPS_MISSING="${ALIGN_DEPS_MISSING:+$ALIGN_DEPS_MISSING }lpsolve"
  return 0
}

# DEPS_DIR [what: default "fmt spdlog"]: those parts are already built there
align_deps_present() {
  local w
  for w in ${2:-fmt spdlog}; do
    case "$w" in
      fmt) [ -f "$1/lib/cmake/fmt/fmt-config.cmake" ] || return 1 ;;
      spdlog) [ -f "$1/include/spdlog/spdlog.h" ] || return 1 ;;
      lpsolve) { [ -f "$1/lib/lp_solve/liblpsolve55.so" ] && [ -f "$1/include/lpsolve/lp_lib.h" ]; } || return 1 ;;
    esac
  done
  return 0
}

# The parts to build for a detect result (default ALIGN_DEPS_MISSING): a missing fmt or spdlog builds
# both (as before), a missing lp_solve builds lp_solve. Prints e.g. "fmt spdlog lpsolve".
align_deps_what() { # [MISSING]
  local m=" ${1-$ALIGN_DEPS_MISSING} " out=""
  case "$m" in *" fmt "*|*" spdlog "*) out="fmt spdlog" ;; esac
  case "$m" in *" lpsolve "*) out="${out:+$out }lpsolve" ;; esac
  printf '%s' "$out"
}

align_deps_env() { # DEPS_DIR
  export CMAKE_PREFIX_PATH="$1${CMAKE_PREFIX_PATH:+:$CMAKE_PREFIX_PATH}"
  export CPATH="$1/include${CPATH:+:$CPATH}"
  export CMAKE_INCLUDE_PATH="$1/include${CMAKE_INCLUDE_PATH:+:$CMAKE_INCLUDE_PATH}"
  # a bundled lp_solve (lib/lp_solve, include/lpsolve) is found by ALIGN's find_library/find_path
  # through CMAKE_PREFIX_PATH
}

# Download with a sha256 check: align_deps_fetch SHA256 OUT URL... (tries the URLs in order; needs pg_download)
align_deps_fetch() {
  local sha="$1" out="$2" u; shift 2
  for u in "$@"; do
    pg_download "$u" "$out" || continue
    [ "$(sha256sum "$out" | cut -d' ' -f1)" = "$sha" ] && return 0
    pg_note "sha256 mismatch for $u"
  done
  echo "could not download $out with sha256 $sha from: $*" >&2
  return 1
}

# SuiteSparse_config and COLAMD (shared) into DEPS. Args: DEPS LOG WORKDIR
align_deps_build_colamd() {
  local deps="$1" log="$2" work="$3" jobs="${JOBS:-4}" ss
  ss="$work/suitesparse"
  rm -rf "$ss"; mkdir -p "$ss"
  # shellcheck disable=SC2086
  align_deps_fetch "$SUITESPARSE_SHA256" "$work/suitesparse.tar.gz" $SUITESPARSE_URLS
  tar -xzf "$work/suitesparse.tar.gz" -C "$ss" --strip-components=1 --wildcards '*/SuiteSparse_config' '*/COLAMD'
  rm -rf "$ss/SuiteSparse_config/build" "$ss/COLAMD/build"
  pg_run -a "$log" cmake -S "$ss/SuiteSparse_config" -B "$ss/SuiteSparse_config/build" -DCMAKE_BUILD_TYPE=Release \
    -DBUILD_SHARED_LIBS=ON -DBUILD_STATIC_LIBS=OFF -DSUITESPARSE_USE_OPENMP=OFF \
    -DCMAKE_INSTALL_PREFIX="$deps" -DCMAKE_INSTALL_LIBDIR=lib
  pg_run -a "$log" cmake --build "$ss/SuiteSparse_config/build" -j "$jobs"
  pg_run -a "$log" cmake --install "$ss/SuiteSparse_config/build"
  pg_run -a "$log" cmake -S "$ss/COLAMD" -B "$ss/COLAMD/build" -DCMAKE_BUILD_TYPE=Release \
    -DBUILD_SHARED_LIBS=ON -DBUILD_STATIC_LIBS=OFF -DSUITESPARSE_USE_OPENMP=OFF \
    -DCMAKE_PREFIX_PATH="$deps" -DCMAKE_INSTALL_PREFIX="$deps" -DCMAKE_INSTALL_LIBDIR=lib
  pg_run -a "$log" cmake --build "$ss/COLAMD/build" -j "$jobs"
  pg_run -a "$log" cmake --install "$ss/COLAMD/build"
}

# lp_solve 5.5.2.14 as Debian builds it: the orig tarball with debian/patches applied in series order,
# lpsolve55/ccc run as in debian/rules (static, PIC and shared library), liblpsolve55.so linked to
# COLAMD (the system's, else one built into DEPS). Needs patch and gcc. Args: DEPS LOG WORKDIR
align_deps_build_lpsolve() {
  local deps="$1" log="$2" work="$3" cflags="" libs="" p so src
  if ! align_deps_have_colamd; then
    align_deps_have_colamd "$deps" || align_deps_build_colamd "$deps" "$log" "$work"
    cflags="-I$deps/include -I$deps/include/suitesparse"
    libs="$deps/lib"   # link against it, and record it as RUNPATH so the .so finds the bundled COLAMD
  fi
  rm -rf "$work/lpsolve"; mkdir -p "$work/lpsolve"
  # shellcheck disable=SC2086
  align_deps_fetch "$LPSOLVE_ORIG_SHA256" "$work/lpsolve/orig.tar.gz" $LPSOLVE_ORIG_URLS
  # shellcheck disable=SC2086
  align_deps_fetch "$LPSOLVE_DEBIAN_SHA256" "$work/lpsolve/debian.tar.xz" $LPSOLVE_DEBIAN_URLS
  src="$work/lpsolve/src"; mkdir -p "$src"
  tar -xzf "$work/lpsolve/orig.tar.gz" -C "$src" --strip-components=1
  tar -xJf "$work/lpsolve/debian.tar.xz" -C "$work/lpsolve"
  while read -r p _; do
    case "$p" in ''|'#'*) continue ;; esac
    pg_run -a "$log" patch -p1 -d "$src" -i "$work/lpsolve/debian/patches/$p"
  done <"$work/lpsolve/debian/patches/series"
  lpsolve_ccc() {
    cd "$src/lpsolve55" || return 1
    if [ -n "$libs" ]; then
      CC=gcc CFLAGS="$cflags" LIBRARY_PATH="$libs${LIBRARY_PATH:+:$LIBRARY_PATH}" LD_RUN_PATH="$libs" bash -e ccc
    else
      CC=gcc bash -e ccc
    fi
  }
  pg_run -a "$log" lpsolve_ccc
  so="$(ls "$src"/lpsolve55/bin/*/liblpsolve55.so)"
  install -D -m 755 "$so" "$deps/lib/lp_solve/liblpsolve55.so"
  install -d "$deps/include/lpsolve"
  install -m 644 "$src"/lp_*.h "$src"/shared/*.h "$deps/include/lpsolve/"
}

# Needs pg_download and pg_run from progress.sh. Args: DEPS_DIR LOG WORKDIR [what: "fmt spdlog lpsolve"]
align_deps_build() {
  local deps="$1" log="$2" work="$3" what="${4:-fmt spdlog}" jobs="${JOBS:-4}"
  mkdir -p "$deps" "$work"
  case " $what " in *" fmt "*)
    if [ ! -f "$deps/lib/cmake/fmt/fmt-config.cmake" ]; then
      rm -rf "$work/fmt"; mkdir -p "$work/fmt"
      pg_download "$FMT_URL" "$work/fmt.tar.gz"
      tar -xzf "$work/fmt.tar.gz" -C "$work/fmt" --strip-components=1
      pg_run "$log" cmake -S "$work/fmt" -B "$work/fmt/build" -DCMAKE_BUILD_TYPE=Release \
        -DBUILD_SHARED_LIBS=OFF -DCMAKE_POSITION_INDEPENDENT_CODE=ON -DFMT_TEST=OFF -DFMT_DOC=OFF \
        -DCMAKE_INSTALL_PREFIX="$deps" -DCMAKE_INSTALL_LIBDIR=lib
      pg_run -a "$log" cmake --build "$work/fmt/build" -j "$jobs"
      pg_run -a "$log" cmake --install "$work/fmt/build"
    fi ;;
  esac
  case " $what " in *" spdlog "*)
    if [ ! -f "$deps/include/spdlog/spdlog.h" ]; then
      rm -rf "$work/spdlog"; mkdir -p "$work/spdlog"
      pg_download "$SPDLOG_URL" "$work/spdlog.tar.gz"
      tar -xzf "$work/spdlog.tar.gz" -C "$work/spdlog" --strip-components=1
      mkdir -p "$deps/include"
      cp -r "$work/spdlog/include/spdlog" "$deps/include/"
    fi ;;
  esac
  case " $what " in *" lpsolve "*)
    align_deps_present "$deps" lpsolve || align_deps_build_lpsolve "$deps" "$log" "$work" ;;
  esac
  rm -rf "$work"
}
