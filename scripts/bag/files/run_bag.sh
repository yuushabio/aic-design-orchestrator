#!/usr/bin/env bash
# BAG3 launcher used by aicdo (settings.bag_home/run_bag.sh).
#   run_bag.sh [--tech sky130|ihp] BAG_framework/run_scripts/gen_cell.py specs.yaml -raw ...
#   run_bag.sh -c "import bag"
# Runs the env python from inside the workspace, so relative script paths like
# BAG_framework/run_scripts/gen_cell.py resolve there. Pass absolute paths for specs files.
#
# Tech plugin / workspace: `--tech ihp` (or AICDO_BAG_TECH=ihp) selects the IHP SG13G2 plugin
# and ws_ihp/; the default (sky130) selects the SkyWater plugin and ws/. aicdo's bag backend
# passes --tech from the design PDK (ihp-sg13g2 -> ihp, sky130A -> sky130).
BAG_HOME="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export BAG_HOME
TECH="${AICDO_BAG_TECH:-sky130}"
if [ "${1:-}" = "--tech" ]; then
  TECH="$2"
  shift 2
fi
case "$TECH" in
  sky130 | sky130A) WS=ws PLUGIN=sky130_bag3_pr ;;
  ihp | ihp-sg13g2) WS=ws_ihp PLUGIN=bag3_ihp_sg13g2_pr ;;
  *) echo "run_bag.sh: unknown tech '$TECH' (sky130 or ihp)" >&2; exit 2 ;;
esac
export AICDO_BAG_TECH="$TECH"
export BAG_WORK_DIR="$BAG_HOME/$WS"
export BAG_TEMP_DIR="${BAG_TEMP_DIR:-$BAG_HOME/tmp}"
export BAG_CONFIG_PATH="$BAG_WORK_DIR/bag_config.yaml"
export BAG_TECH_CONFIG_DIR="$BAG_WORK_DIR/tech"
mkdir -p "$BAG_TEMP_DIR"
S="$BAG_HOME/src"
export PYTHONPATH="$S/BAG_framework/src:$S/BAG_framework/pybag/_build/lib:$S/xbase/src:$S/bag3_digital/src:$S/bag3_testbenches/src:$S/$PLUGIN/src:$BAG_WORK_DIR${PYTHONPATH:+:$PYTHONPATH}"
export MPLCONFIGDIR="$BAG_HOME/cache/mpl"
export PYTHONDONTWRITEBYTECODE=1
cd "$BAG_WORK_DIR" || exit 1
exec "$BAG_HOME/env/bin/python" "$@"
