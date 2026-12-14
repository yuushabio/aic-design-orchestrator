#!/usr/bin/env bash
# Progress and status helpers for the aicdo setup scripts. Source it, do not run it.
#
#   . "$HERE/../lib/progress.sh"
#   pg_opt "$1" || ...      # consume --quiet/-q, -v/--verbose (returns 0 if $1 was one of them)
#   pg_begin 9 "Installing BAG"
#   pg_step "Building pybag, C++ extension" "$LOG"   # numbered banner; closes the previous step
#   pg_run "$LOG" cmd args...     # long command, full output to $LOG, live status line
#   pg_skip "already built"       # end the current step as skipped (explicit)
#   pg_note "text"                # indented info line
#   pg_clone URL DIR [git args]   # clone with progress, or "already present, skipped"
#   pg_download URL OUT           # curl with progress bar on a TTY
#   pg_finish                     # summary with the total time
#
# Modes (PG_MODE, exported so nested scripts inherit it):
#   normal   banners, live status for log-redirected commands (spinner + last log line on a TTY,
#            plain heartbeat lines otherwise)
#   verbose  (-v) build output is streamed fully to the terminal (and still written to the log)
#   quiet    (-q) no banners or status; commands run as they did before this library existed.
#            Failures are still reported on stderr.
# A failure (set -e, any non-zero exit) prints the failed step, the exit code, the log path and
# the last 30 lines of that log. PG_NESTED=1 (set by a parent script) indents the banners as
# sub-steps and skips the summary.

PG_MODE="${PG_MODE:-normal}"
PG_TAG=""; PG_INDENT=""
PG_N=0; PG_I=0; PG_TITLE=""; PG_LOG=""; PG_STEP_T0=0; PG_STEP_OPEN=0; PG_SKIPPED=0
PG_T0=$SECONDS; PG_PID=""; PG_TOTAL_TITLE=""; PG_ERR_LINE=""
if [ -t 1 ]; then PG_TTY=1; else PG_TTY=0; fi

pg_opt() {
  case "$1" in
    -q|--quiet) PG_MODE=quiet ;;
    -v|--verbose) PG_MODE=verbose ;;
    *) return 1 ;;
  esac
  export PG_MODE
}

pg_dur() { # seconds -> 1h02m03s / 2m03s / 5s
  local s=$1
  if [ "$s" -ge 3600 ]; then printf '%dh%02dm%02ds' $((s/3600)) $((s%3600/60)) $((s%60))
  elif [ "$s" -ge 60 ]; then printf '%dm%02ds' $((s/60)) $((s%60))
  else printf '%ds' "$s"; fi
}

pg_out() { [ "$PG_MODE" = quiet ] || printf '%s\n' "$*"; }
pg_note() { pg_out "$PG_INDENT    $*"; }

pg_begin() { # TOTAL TITLE
  PG_N=$1; PG_TOTAL_TITLE="${2:-}"; PG_I=0
  if [ "${PG_NESTED:-0}" = 1 ]; then PG_INDENT="    "; PG_TAG="${PG_NEST_TAG:-sub} "; fi
  set -E
  trap 'PG_ERR_LINE=$LINENO' ERR
  trap pg_on_exit EXIT
  trap 'exit 130' INT TERM
  if [ -n "$PG_TOTAL_TITLE" ] && [ "${PG_NESTED:-0}" != 1 ]; then pg_out "== $PG_TOTAL_TITLE ($PG_N steps)"; fi
  return 0
}

pg_step_end() {
  [ "$PG_STEP_OPEN" = 1 ] || return 0
  PG_STEP_OPEN=0
  pg_out "$PG_INDENT    done in $(pg_dur $((SECONDS - PG_STEP_T0)))"
}

pg_step() { # TITLE [LOGFILE]
  pg_step_end
  PG_I=$((PG_I + 1)); PG_TITLE="$1"; PG_LOG="${2:-}"; PG_STEP_T0=$SECONDS; PG_STEP_OPEN=1
  pg_out "$PG_INDENT[$PG_TAG$PG_I/$PG_N] $1${2:+, log: $2}"
}

pg_skip() { # REASON: end the current step as skipped
  PG_SKIPPED=$((PG_SKIPPED + 1)); PG_STEP_OPEN=0
  pg_out "$PG_INDENT    skipped: $1"
}

pg_finish() {
  pg_step_end
  [ "${PG_NESTED:-0}" = 1 ] && return 0
  pg_out "== Finished $PG_N steps in $(pg_dur $((SECONDS - PG_T0))) ($PG_SKIPPED skipped)"
}

pg_lastline() { # last non-empty line of a log, control chars stripped, cut to the terminal width
  local w="${COLUMNS:-$(tput cols 2>/dev/null || echo 100)}" l
  l="$(tail -c 4096 "$1" 2>/dev/null | tr '\r' '\n' | tr -d '\000-\010\013-\037' | grep -v '^[[:space:]]*$' | tail -n 1)" || true
  printf '%s' "${l:0:$((w > 24 ? w - 20 : 40))}"
}

# pg_run [-a] LOGFILE cmd...: run cmd with stdout+stderr to LOGFILE (-a appends), exit status
# preserved. normal: live status; verbose: output streamed to the terminal and the log; quiet: silent.
pg_run() {
  local append=0 log rc=0 t0=$SECONDS n=0 spin='|/-\' last
  if [ "$1" = -a ]; then append=1; shift; fi
  log="$1"; shift
  PG_LOG="$log"
  mkdir -p "$(dirname "$log")"
  [ "$append" = 1 ] || : > "$log"
  if [ "$PG_MODE" = verbose ]; then
    "$@" 2>&1 | tee -a "$log" || rc=$?
    return "$rc"
  fi
  "$@" >> "$log" 2>&1 &
  PG_PID=$!
  while kill -0 "$PG_PID" 2>/dev/null; do
    if [ "$PG_MODE" != quiet ]; then
      if [ "$PG_TTY" = 1 ]; then
        last="$(pg_lastline "$log")"
        printf '\r\033[K%s    %s %s  %s' "$PG_INDENT" "${spin:$((n % 4)):1}" "$(pg_dur $((SECONDS - t0)))" "$last"
      elif [ $((n % 300)) -eq 299 ]; then  # plain heartbeat line about every 60 s
        printf '%s    ... still running (%s): %s\n' "$PG_INDENT" "$(pg_dur $((SECONDS - t0)))" "$(pg_lastline "$log")"
      fi
    fi
    n=$((n + 1)); sleep 0.2
  done
  wait "$PG_PID" || rc=$?
  PG_PID=""
  if [ "$PG_MODE" != quiet ] && [ "$PG_TTY" = 1 ]; then printf '\r\033[K'; fi
  return "$rc"
}

pg_clone() { # URL DIR [extra git clone args]  (a clone log can be set in PG_CLONE_LOG)
  local url="$1" dir="$2" t0=$SECONDS rc=0; shift 2
  if [ -d "$dir/.git" ]; then pg_out "$PG_INDENT    $(basename "$dir") already present, skipped"; return 0; fi
  if [ "$PG_MODE" = quiet ] || { [ "$PG_TTY" = 0 ] && [ "$PG_MODE" != verbose ]; }; then
    [ "$PG_MODE" = quiet ] || printf '%s    cloning %s ... ' "$PG_INDENT" "$url"
    if [ -n "${PG_CLONE_LOG:-}" ]; then
      PG_LOG="$PG_CLONE_LOG"
      git clone -q "$@" "$url" "$dir" >> "$PG_CLONE_LOG" 2>&1 || rc=$?
    else git clone -q "$@" "$url" "$dir" || rc=$?; fi
    if [ "$rc" != 0 ]; then [ "$PG_MODE" = quiet ] || echo failed; return "$rc"; fi
    [ "$PG_MODE" = quiet ] || echo "done ($(pg_dur $((SECONDS - t0))))"
  else  # TTY or verbose: git's own progress
    pg_out "$PG_INDENT    cloning $url"
    if [ -n "${PG_CLONE_LOG:-}" ]; then
      PG_LOG="$PG_CLONE_LOG"
      git clone --progress "$@" "$url" "$dir" 2>&1 | tee -a "$PG_CLONE_LOG" || rc=$?
    else git clone --progress "$@" "$url" "$dir" || rc=$?; fi
    [ "$rc" = 0 ] || return "$rc"
    pg_out "$PG_INDENT    cloned $(basename "$dir") in $(pg_dur $((SECONDS - t0)))"
  fi
}

pg_download() { # URL OUT
  if [ "$PG_MODE" != quiet ] && [ "$PG_TTY" = 1 ]; then curl -L --progress-bar "$1" -o "$2"
  else pg_note "downloading $1"; curl -sL "$1" -o "$2"; fi
}

pg_on_exit() {
  local rc=$?
  trap - EXIT
  if [ -n "$PG_PID" ]; then kill "$PG_PID" 2>/dev/null || true; fi
  [ "$rc" -eq 0 ] && return 0
  if [ "$PG_TTY" = 1 ] && [ "$PG_MODE" != verbose ]; then printf '\r\033[K' >&2; fi
  {
    echo
    echo "${PG_INDENT}FAILED: step ${PG_I}/${PG_N} \"${PG_TITLE}\" (exit code $rc${PG_ERR_LINE:+, line $PG_ERR_LINE})"
    if [ -n "$PG_LOG" ] && [ -f "$PG_LOG" ]; then
      echo "${PG_INDENT}log: $PG_LOG"
      echo "${PG_INDENT}--- last 30 lines of the log ---"
      tail -n 30 "$PG_LOG"
      echo "${PG_INDENT}--- end of log ---"
    else
      echo "${PG_INDENT}(no log file for this step; its output is above)"
    fi
  } >&2
  exit "$rc"
}
