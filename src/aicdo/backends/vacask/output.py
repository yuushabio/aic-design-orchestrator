"""VACASK output: log errors and raw-file normalization to aicdo's (ngspice) vector names."""

from __future__ import annotations

import re

from aicdo.sim.data import Dataset
from aicdo.sim.rawfile import RawPlot

__all__ = ["dataset_from_raw", "normalize_name", "parse_errors"]

# banner and progress lines of a VACASK run that are not diagnostics
_NOISE = re.compile(
    r"^(this is vacask|\(c\)|https?://|openmp|superlu|cadnip|available cpus|cpus used|"
    r"openblas cpus|simulating:|running analysis|elapsed time)",
    re.IGNORECASE,
)


def parse_errors(log: str) -> list[str]:
    """Diagnostic lines of a VACASK log (everything that is not the banner or a progress line),
    with the source location lines that follow a message kept next to it."""
    out: list[str] = []
    block: list[str] = []
    for ln in log.splitlines():
        s = ln.strip()
        if not s or _NOISE.match(s):
            if block:
                out.append(" | ".join(block))
                block = []
            continue
        block.append(s)
    if block:
        out.append(" | ".join(block))
    return out


_FLOW = re.compile(r"^(.*):flow\((\w+)\)$")


def normalize_name(raw: str) -> str:
    """ngspice-style vector name: node `out` -> `v(out)`, `vin:flow(br)` -> `i(vin)`; the
    hierarchy separator `:` becomes `.` (`xdut:mid` -> `v(xdut.mid)`). Other flows of a device
    (`x1:m1:flow(noii)`) become `i(x1.m1#noii)`."""
    m = _FLOW.match(raw)
    if m:
        path, what = m.group(1).replace(":", "."), m.group(2)
        return f"i({path})" if what == "br" else f"i({path}#{what})"
    return f"v({raw.replace(':', '.')})"


def dataset_from_raw(plot: RawPlot, kind: str, x_label: str, sweep: str | None) -> Dataset:
    """A neutral `Dataset` from one VACASK plot.

    The analysis kind comes from the request: a VACASK DC sweep is an `op` analysis run
    repeatedly, so its plot is named "Operating Point" too. `op` has no axis (x = [0], label
    "op"); `dc`, `ac` and `tran` start with the sweep vector (`dcsweep`, `frequency`, `time`).
    Raises ValueError for a plot without data."""
    if not plot.variables or plot.n_points < 1 or not plot.data or not plot.data[0]:
        raise ValueError("raw file holds no data points")
    names = [n for n, _t in plot.variables]
    if kind == "op":
        if plot.n_points != 1:
            raise ValueError(f"operating point has {plot.n_points} points")
        vectors = {normalize_name(n): plot.data[k] for k, n in enumerate(names)}
        return Dataset(analysis="op", x_label="op", x=[0.0], vectors=vectors)
    expect = sweep or {"ac": "frequency", "tran": "time"}.get(kind, "")
    if names[0] != expect:
        raise ValueError(f"expected sweep vector {expect!r} first, found {names[0]!r}")
    x = [complex(v).real for v in plot.data[0]]
    vectors = {normalize_name(n): plot.data[k + 1] for k, n in enumerate(names[1:])}
    return Dataset(analysis=kind, x_label=x_label, x=x, vectors=vectors)
