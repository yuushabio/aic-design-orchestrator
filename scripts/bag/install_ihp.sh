#!/usr/bin/env bash
# Install the IHP SG13G2 BAG3 tech plugin and workspace (ws_ihp) next to the sky130 setup.
#
#   scripts/memcap bash scripts/bag/install_ihp.sh      # needs the base install (scripts/bag/install.sh)
#
# Copies scripts/bag/files/ihp/bag3_ihp_sg13g2_pr (the plugin, written from scratch for aicdo)
# to $BAG_TOOLS/src, refreshes the launcher (run_bag.sh --tech ihp) and builds $BAG_TOOLS/ws_ihp.
# Idempotent; install.sh calls it as its last step. Options: -q/--quiet, -v/--verbose.
# Refuse to be sourced: set -e / exit would close the caller's terminal. Run it with bash.
(return 0 2>/dev/null) && { echo "run with bash, do not source: bash $BASH_SOURCE" >&2; return 1; }
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
. "$HERE/../lib/progress.sh"
for a in "$@"; do pg_opt "$a" || { echo "usage: $0 [-q|--quiet] [-v|--verbose]" >&2; exit 2; }; done
export BAG_TOOLS="${BAG_TOOLS:-$HOME/Workspace/tools/bag}"
S="$BAG_TOOLS/src"
WS="$BAG_TOOLS/ws_ihp"
[ -d "$S/BAG_framework" ] || { echo "base BAG install missing under $BAG_TOOLS" >&2; exit 1; }

pg_begin 3 "Installing the IHP SG13G2 BAG plugin into $BAG_TOOLS"
# 1. plugin sources and the tech-selecting launcher
pg_step "Copying plugin sources and refreshing the launcher"
rm -rf "$S/bag3_ihp_sg13g2_pr"
cp -r "$HERE/files/ihp/bag3_ihp_sg13g2_pr" "$S/bag3_ihp_sg13g2_pr"
cp "$HERE/files/run_bag.sh" "$BAG_TOOLS/run_bag.sh"
chmod +x "$BAG_TOOLS/run_bag.sh"

# 2. workspace
pg_step "Building the ws_ihp workspace"
mkdir -p "$WS/tech/gds_setup" "$WS/tech/calibre_setup" "$WS/BagModules" "$WS/gen_libs"
ln -sfn ../src/BAG_framework "$WS/BAG_framework"
ln -sfn tech "$WS/ihp_sg13g2"      # netlist_setup.yaml prim_files are relative to the ws
cp "$HERE/files/ihp/ws/bag_config.yaml" "$HERE/files/aicdo_bag_db.py" "$WS/"
printf 'BAG_prim\nxbase\nbag3_digital\n' > "$WS/bag_libs.def"
cp "$HERE/files/ihp/ws/gds.layermap" "$WS/tech/gds_setup/gds.layermap"
: > "$WS/tech/gds_setup/gds.objectmap"
echo '* aicdo: placeholder (no Calibre LVS include for IHP)' > "$WS/tech/calibre_setup/source.added"
for f in tech_config.yaml corners_setup.yaml netlist_setup; do
  ln -sfn "../../src/bag3_ihp_sg13g2_pr/$f" "$WS/tech/$f"
done
mkdir -p "$WS/data/bag3_digital/specs_gen"
cp -r "$HERE"/files/ihp/ws/specs/* "$WS/data/bag3_digital/specs_gen/"

# 3. smoke test
pg_step "Smoke test: import templates_ihp_sg13g2, BAG_prim"
"$BAG_TOOLS/run_bag.sh" --tech ihp -c "import templates_ihp_sg13g2, BAG_prim; print('IHP plugin import OK')"
pg_finish
echo "done: $WS"
