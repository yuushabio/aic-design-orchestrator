"""Parser for ASCII SPICE3 raw files (`set filetype=ascii` + `write`)."""

from __future__ import annotations

from dataclasses import dataclass, field

from aicdo.sim.data import Dataset, Number


@dataclass
class RawPlot:
    title: str = ""
    plotname: str = ""
    is_complex: bool = False
    variables: list[tuple[str, str]] = field(default_factory=list)  # (name, type)
    n_points: int = 0
    data: list[list[Number]] = field(default_factory=list)  # data[var][point]


def _num(tok: str) -> Number:
    if "," in tok:
        re_s, im_s = tok.split(",", 1)
        return complex(float(re_s), float(im_s))
    return float(tok)


def parse_ascii_raw(text: str) -> list[RawPlot]:
    """All plots in the file. Raises ValueError on a truncated or malformed file."""
    lines = text.splitlines()
    plots: list[RawPlot] = []
    i = 0
    n_vars = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        key, _, val = line.partition(":")
        key, val = key.strip().lower(), val.strip()
        if key == "title":
            plots.append(RawPlot(title=val))
            n_vars = 0
        elif not plots:
            raise ValueError(f"unexpected raw file content: {line!r}")
        elif key == "plotname":
            plots[-1].plotname = val
        elif key == "flags":
            plots[-1].is_complex = "complex" in val.lower().split()
        elif key == "no. variables":
            n_vars = int(val)
        elif key == "no. points":
            plots[-1].n_points = int(val)
        elif key == "variables":
            plot = plots[-1]
            for _ in range(n_vars):
                i += 1
                tok = lines[i].split()
                if len(tok) < 3:
                    raise ValueError(f"bad variable line: {lines[i]!r}")
                plot.variables.append((tok[1], tok[2]))
        elif key == "values":
            plot = plots[-1]
            plot.data = [[] for _ in range(n_vars)]
            toks: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].startswith("Title:"):
                toks.extend(lines[i].split())
                i += 1
            stride = n_vars + 1
            if len(toks) < plot.n_points * stride:
                raise ValueError(
                    f"raw file truncated: expected {plot.n_points * stride} values, got {len(toks)}"
                )
            for p in range(plot.n_points):
                base = p * stride + 1  # skip the point index
                for v in range(n_vars):
                    plot.data[v].append(_num(toks[base + v]))
            continue
        i += 1
    return plots


def dataset_from_plot(plot: RawPlot, analysis: str) -> Dataset:
    """Neutral `Dataset`. Operating-point plots have no sweep axis: x is a single 0."""
    if not plot.variables:
        return Dataset(analysis=analysis, x_label="", x=[])
    if "operating" in plot.plotname.lower():
        vectors = {n: plot.data[k] for k, (n, _t) in enumerate(plot.variables)}
        return Dataset(analysis=analysis, x_label="op", x=[0.0], vectors=vectors)
    xname = plot.variables[0][0]
    x = [complex(v).real for v in plot.data[0]]
    vectors = {n: plot.data[k + 1] for k, (n, _t) in enumerate(plot.variables[1:])}
    return Dataset(analysis=analysis, x_label=xname, x=x, vectors=vectors)
