# shellcheck shell=bash
# copy_noclobber SRC_ROOT DST_ROOT: read NUL-separated paths (relative to SRC_ROOT) on stdin and
# copy each into DST_ROOT, keeping its directory part; a file that already exists is left alone.
# Portable stand-in for `cp --parents --update=none` (coreutils >= 9.3 only): `-n` is deprecated
# and changes its exit status in coreutils 9.x, so an explicit test is used instead.
copy_noclobber() {
  local src="$1" dst="$2" f
  while IFS= read -r -d '' f; do
    [ -e "$dst/$f" ] && continue
    mkdir -p "$dst/$(dirname "$f")"
    cp "$src/$f" "$dst/$f"
  done
}
