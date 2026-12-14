"""BAG3 technology plugin for the IHP SG13G2 open PDK (written for aicdo)."""

import os
import pkg_resources

from bag.io import read_yaml

config_fname = pkg_resources.resource_filename(__name__, os.path.join('data', 'tech_params.yaml'))

config = read_yaml(config_fname)
