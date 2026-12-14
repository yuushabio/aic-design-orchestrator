"""Simulator-neutral helpers shared by the ngspice, Xyce and Spectre backends.

- `deck`: `sim.run` request pieces as netlist cards (sources, DUT instance, measures).
- `data`: `Dataset` (one analysis' vectors), downsampling, preview selection, CSV writing.
- `rawfile`: ASCII SPICE3 raw-file parser.
- `measures`: `.meas` result parsing from simulator logs.
- `measure`: the measurement evaluator for backends without native `.meas` (`measure_engine`).
- `variants`: validation and source-change planning of `SimRequest.variants` (CMRR/PSRR runs).
- `result`: assemble a `SimResult` from datasets (preview + waveform CSV artifacts).
"""

from aicdo.sim.data import (
    Dataset,
    downsample,
    expand_complex,
    preview_traces,
    write_csv,
)
from aicdo.sim.deck import (
    dut_card,
    element_card,
    expose_nets,
    fmt_num,
    internal_nets,
    measure_card,
    normalize_save,
    quote_path,
    source_card,
    subckt_ports,
)
from aicdo.sim.measures import parse_meas_log
from aicdo.sim.rawfile import RawPlot, dataset_from_plot, parse_ascii_raw

__all__ = [
    "Dataset",
    "RawPlot",
    "dataset_from_plot",
    "downsample",
    "dut_card",
    "element_card",
    "expand_complex",
    "expose_nets",
    "fmt_num",
    "internal_nets",
    "measure_card",
    "normalize_save",
    "parse_ascii_raw",
    "parse_meas_log",
    "preview_traces",
    "quote_path",
    "source_card",
    "subckt_ports",
    "write_csv",
]
