"""Analysis data: complex expansion, downsampling, preview selection and CSV output."""

from __future__ import annotations

import cmath
import csv
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from aicdo.ops.catalogue import Trace

MAX_PREVIEW_POINTS = 400
MAX_PREVIEW_TRACES = 8

Number = float | complex


@dataclass
class Dataset:
    """One analysis result: a sweep axis and named vectors (complex for AC)."""

    analysis: str
    x_label: str
    x: list[float]
    vectors: dict[str, list[Number]] = field(default_factory=dict)
    #: name of the `SimVariant` the run belongs to ("" for the base run)
    variant: str = ""

    @property
    def n_points(self) -> int:
        return len(self.x)


def downsample(
    x: list[float], y: list[float], max_points: int = MAX_PREVIEW_POINTS
) -> tuple[list[float], list[float]]:
    """Evenly spaced subset of at most `max_points`, keeping the first and last point."""
    n = min(len(x), len(y))
    if n <= max_points or max_points < 2:
        return list(x[:n]), list(y[:n])
    idx = sorted({round(i * (n - 1) / (max_points - 1)) for i in range(max_points)})
    return [x[i] for i in idx], [y[i] for i in idx]


_FUNC = re.compile(r"^([A-Za-z]+)\((.*)\)$")


def _derived_names(name: str) -> tuple[str, str]:
    """('vdb(out)', 'vp(out)') for 'v(out)'; ('name_db', 'name_ph') otherwise."""
    m = _FUNC.match(name)
    if m:
        return f"{m.group(1)}db({m.group(2)})", f"{m.group(1)}p({m.group(2)})"
    return f"{name}_db", f"{name}_ph"


def expand_complex(name: str, values: list[Number]) -> list[tuple[str, list[float]]]:
    """Real vectors pass through; a complex one becomes magnitude in dB and phase in degrees."""
    if not any(isinstance(v, complex) for v in values):
        return [(name, [float(v.real) for v in map(complex, values)])]
    db_name, ph_name = _derived_names(name)
    db = [20 * math.log10(abs(v)) if abs(v) > 0 else -400.0 for v in values]
    ph = [math.degrees(cmath.phase(complex(v))) for v in values]
    return [(db_name, db), (ph_name, ph)]


def _is_internal(name: str) -> bool:
    return "#" in name or "." in name or ":" in name or name.startswith("@")


def _norm(name: str) -> str:
    return name.lower().replace(" ", "")


def select_vectors(
    ds: Dataset, save: list[str] | None = None, limit: int = MAX_PREVIEW_TRACES
) -> list[str]:
    """Vector names for the preview: requested ones first, else top-level voltages, then
    branch currents. Internal nodes (subcircuit-local, device pins) are left out."""
    names = list(ds.vectors)
    if save:
        by_norm = {_norm(n): n for n in names}
        picked = [
            by_norm[w] for w in (_norm(s if "(" in s else f"v({s})") for s in save) if w in by_norm
        ]
        if picked:
            return picked[:limit]
    cands = [n for n in names if not _is_internal(n)]
    cands.sort(key=lambda n: 0 if n.lower().startswith("v(") else 1)
    return cands[:limit]


def preview_traces(
    ds: Dataset,
    save: list[str] | None = None,
    max_traces: int = MAX_PREVIEW_TRACES,
    max_points: int = MAX_PREVIEW_POINTS,
) -> list[Trace]:
    """Downsampled traces. Complex vectors give dB first; phases fill the remaining budget."""
    mags: list[Trace] = []
    phases: list[Trace] = []
    for name in select_vectors(ds, save, max_traces):
        for i, (tname, y) in enumerate(expand_complex(name, ds.vectors[name])):
            xs, ys = downsample(ds.x, y, max_points)
            t = Trace(name=tname, analysis=ds.analysis, x_label=ds.x_label, x=xs, y=ys)
            (mags if i == 0 else phases).append(t)
    return (mags + phases)[:max_traces]


def write_csv(ds: Dataset, path: Path) -> int:
    """Write every vector (complex ones as dB + phase); returns the row count."""
    cols: list[tuple[str, list[float]]] = []
    for name, vals in ds.vectors.items():
        cols.extend(expand_complex(name, vals))
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow([ds.x_label or "x", *[c[0] for c in cols]])
        for i, xv in enumerate(ds.x):
            w.writerow([repr(xv), *[repr(c[1][i]) if i < len(c[1]) else "" for c in cols]])
    return len(ds.x)
