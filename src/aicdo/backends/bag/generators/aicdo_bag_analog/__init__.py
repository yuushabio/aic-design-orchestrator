# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.
"""aicdo_bag_analog: small analog BAG3 generators written for aicdo.

Layout classes on xbase's `MOSBase` (`aicdo_bag_analog.layout.*`), their schematic classes
(`aicdo_bag_analog.schematic.*`, with the YAML netlist info under `schematic/netlist_info`,
written by `scripts/bag/make_netlist_info.py`) and specs files (`specs_gen/*/gen.yaml`).

aicdo's BAG backend puts this package's parent directory on BAG's `PYTHONPATH` for every BAG
run (see `aicdo.backends.bag.runenv`), so BAG finds the classes without any change to the BAG
install or its workspaces.
"""
