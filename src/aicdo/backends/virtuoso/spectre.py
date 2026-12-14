"""Spectre simulation for the Virtuoso backend: deck writer, binary lookup, PSF parser.

Self-contained on purpose: a simulator-neutral layer may later replace the generic parts
(`downsample`, `write_csv`, `spice_number`); the Spectre-specific parts are `build_deck`,
`parse_psf_ascii` and `find_spectre`.

The deck mixes two languages. Spectre accepts ``simulator lang=spice`` sections, so the design
netlist (SPICE), SPICE model libraries and the voltage sources are written in SPICE syntax,
while analyses and options use native Spectre syntax. That avoids translating the user's netlist
and waveform strings.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aicdo.core.binaries import expand_path
from aicdo.ir.netlist import Netlist
from aicdo.ops.catalogue import (
    AcAnalysis,
    DcAnalysis,
    OpAnalysis,
    SimRequest,
    TranAnalysis,
)

MAX_POINTS = 400
MAX_TRACES_PER_ANALYSIS = 16

# ---------------------------------------------------------------- binary lookup


def find_spectre(setting: str | None) -> str | None:
    """`spectre_binary` setting, else $AICDO_SPECTRE_BIN, else PATH."""
    for cand in (setting, os.environ.get("AICDO_SPECTRE_BIN")):
        if cand:
            cand = expand_path(cand)
            found = shutil.which(cand)
            if found:
                return found
            return cand if Path(cand).is_file() else None
    return shutil.which("spectre")


# ---------------------------------------------------------------- numbers

_SUFFIX = {
    "t": 1e12,
    "g": 1e9,
    "k": 1e3,
    "m": 1e-3,
    "u": 1e-6,
    "n": 1e-9,
    "p": 1e-12,
    "f": 1e-15,
    "a": 1e-18,
}
_NUM = re.compile(r"^([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)\s*([a-z]*)$", re.I)


def spice_number(value: float | str) -> float:
    """SPICE value ('1meg', '10n', 1e-9) to float. Spectre reads 'M' as milli, so SPICE
    suffixes are never passed through."""
    if isinstance(value, int | float):
        return float(value)
    m = _NUM.match(value.strip())
    if not m:
        raise ValueError(f"not a number: {value!r}")
    mant, suf = float(m.group(1)), m.group(2).lower()
    if not suf:
        return mant
    if suf.startswith("meg"):
        return mant * 1e6
    if suf.startswith("mil"):
        return mant * 25.4e-6
    if suf[0] in _SUFFIX:
        return mant * _SUFFIX[suf[0]]
    raise ValueError(f"unknown unit suffix in {value!r}")


def _n(value: float | str) -> str:
    return repr(spice_number(value))


# ---------------------------------------------------------------- deck


@dataclass
class ModelFile:
    path: str
    section: str | None = None


@dataclass
class Deck:
    text: str = ""
    analyses: list[tuple[str, str]] = field(default_factory=list)  # (name, type)
    unsupported: list[str] = field(default_factory=list)


def model_files(
    request: SimRequest, pdk_sim: Any = None, pdk_root: str | None = None
) -> list[ModelFile]:
    """Model includes from `request.options['model_files']`, else the PDK `sim.spectre` field.

    Accepted shapes: a list of ``[path, section]`` pairs, bare paths or ``{path, section}``
    dicts (an option may carry them as a JSON string). A missing section falls back to the
    request's corner; ``{corner}`` in a section is replaced by it.
    """
    raw: Any = request.options.get("model_files")
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not raw and pdk_sim is not None:
        spectre = (
            pdk_sim.get("spectre")
            if isinstance(pdk_sim, dict)
            else getattr(pdk_sim, "spectre", None)
        )
        if isinstance(spectre, dict):
            raw = spectre.get("libs") or spectre.get("model_files")
        else:
            raw = getattr(spectre, "libs", None) or getattr(spectre, "model_files", None)
    out: list[ModelFile] = []
    for item in raw or []:
        if isinstance(item, str):
            path, section = item, None
        elif isinstance(item, dict):
            path, section = str(item["path"]), item.get("section")
        else:
            path, section = str(item[0]), (item[1] if len(item) > 1 else None)
        if section and "{corner}" in section:
            section = section.replace("{corner}", request.corner or "tt")
        section = section or request.corner
        if pdk_root and not Path(path).is_absolute():
            path = str(Path(pdk_root) / path)
        out.append(ModelFile(path, section or None))
    return out


def prepare_netlist(text: str) -> str:
    """Drop `.end` lines: the file is `.include`d, not run on its own."""
    return "\n".join(ln for ln in text.splitlines() if ln.strip().lower() != ".end") + "\n"


def _source_line(s: Any) -> str:
    parts = [f"{s.kind.upper()}{s.name}", s.node, s.ref]
    if s.dc is not None:
        parts += ["dc", _n(s.dc)]
    if s.ac is not None:
        parts += ["ac", _n(s.ac)]
    if s.wave:
        parts.append(s.wave)
    return " ".join(parts)


def build_deck(
    request: SimRequest, netlist_text: str, netlist_file: str, models: list[ModelFile]
) -> Deck:
    """The Spectre deck for `request`. `netlist_file` is the path the deck `.include`s."""
    native: list[str] = []
    spice: list[str] = []
    for m in models:
        if m.path.endswith((".scs", ".spectre")):
            sec = f" section={m.section}" if m.section else ""
            native.append(f'include "{m.path}"{sec}')
        elif m.section:
            spice.append(f'.lib "{m.path}" {m.section}')
        else:
            spice.append(f'.include "{m.path}"')
    lines = ["// aicdo Spectre deck", "simulator lang=spectre", *native]
    lines += ["simulator lang=spice", *spice, f'.include "{netlist_file}"']
    if request.top:
        sub = Netlist.from_spice(netlist_text).find_subckt(request.top)
        if sub is not None:
            lines.append(f"xdut {' '.join(sub.ports)} {sub.name}")
    lines += [_source_line(s) for s in request.sources]
    lines += [f"{e.kind.upper()}{e.name} {e.node} {e.ref} {_n(e.value)}" for e in request.elements]
    lines.append("simulator lang=spectre")
    if request.temperature is not None:
        lines.append(f"options1 options temp={request.temperature!r}")
    deck = Deck()
    for i, a in enumerate(request.analyses, 1):
        if isinstance(a, OpAnalysis):
            lines.append(f"op{i} dc")
            deck.analyses.append((f"op{i}", "dc"))
        elif isinstance(a, DcAnalysis):
            lines.append(
                f"dc{i} dc dev=V{a.source} param=dc start={_n(a.start)} stop={_n(a.stop)}"
                f" step={_n(a.step)}"
            )
            deck.analyses.append((f"dc{i}", "dc"))
        elif isinstance(a, AcAnalysis):
            f0, f1 = spice_number(a.fstart), spice_number(a.fstop)
            if a.sweep == "oct":  # Spectre has no per-octave sweep: use a log point count
                sweep = f"log={max(2, round(math.log2(f1 / f0) * a.points) + 1)}"
            else:
                sweep = f"{a.sweep}={a.points}"
            lines.append(f"ac{i} ac start={f0!r} stop={f1!r} {sweep}")
            deck.analyses.append((f"ac{i}", "ac"))
        elif isinstance(a, TranAnalysis):
            line = f"tran{i} tran stop={_n(a.tstop)} step={_n(a.tstep)}"
            if spice_number(a.tstart):
                line += f" start={_n(a.tstart)}"
            if a.uic:
                line += " ic=node"
            lines.append(line)
            deck.analyses.append((f"tran{i}", "tran"))
    if request.save:
        lines.append("save " + " ".join(request.save))
    if request.control:
        lines.append(request.control.rstrip())
    deck.unsupported = [
        f"measure {m.name!r} not evaluated: the Spectre backend has no .meas support "
        f"(expr: {m.expr})"
        for m in request.measures
    ]
    deck.unsupported += [
        f"variant {v.name!r} not run: the Spectre backend does not implement request variants"
        for v in request.variants
    ]
    deck.text = "\n".join(lines) + "\n"
    return deck


# ---------------------------------------------------------------- PSF ASCII

_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|\(([^)]*)\)|(\S+)')
_SECTIONS = ("HEADER", "TYPE", "SWEEP", "TRACE", "VALUE")


@dataclass
class PsfData:
    analysis: str = ""  # analysis name, e.g. tran1
    kind: str = ""  # analysis type: tran, ac, dc, ...
    sweep: str | None = None  # sweep variable name (None for a single-point result)
    x: list[float] = field(default_factory=list)
    series: dict[str, list[complex]] = field(default_factory=dict)
    complex_data: bool = False
    header: dict[str, str] = field(default_factory=dict)


def _value(tok: tuple[Any, ...]) -> complex | None:
    _quoted, paren, bare = tok
    if paren is not None:
        parts = paren.split()
        try:
            return complex(float(parts[0]), float(parts[1])) if len(parts) == 2 else None
        except ValueError:
            return None
    if bare:
        try:
            return complex(float(bare), 0.0)
        except ValueError:
            return None
    return None


def parse_psf_ascii(text: str) -> PsfData:
    """Parse one PSF ASCII file (HEADER, TYPE, SWEEP, TRACE, VALUE sections, END).

    Complex values are written ``(re im)``. A sweep point starts at each occurrence of the
    sweep variable in VALUE; results without a SWEEP section hold a single point.
    """
    d = PsfData()
    section = ""
    prop_depth = 0
    sweep_name: str | None = None
    point: dict[str, complex] = {}
    points: list[dict[str, complex]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line in _SECTIONS:
            section = line
            continue
        if line == "END":
            break
        toks = [m.groups() for m in _TOKEN.finditer(line)]
        if section == "HEADER":
            if len(toks) >= 2 and toks[0][0] is not None:
                val = toks[1][0] if toks[1][0] is not None else (toks[1][2] or "")
                d.header[toks[0][0]] = val
        elif section in ("TYPE", "SWEEP", "TRACE"):
            if prop_depth:  # inside a multi-line PROP( ... ) block
                prop_depth += line.count("(") - line.count(")")
                continue
            if section == "SWEEP" and sweep_name is None and toks and toks[0][0] is not None:
                sweep_name = toks[0][0]
            prop_depth = max(0, line.count("(") - line.count(")"))
        elif section == "VALUE":
            if len(toks) < 2 or toks[0][0] is None:
                continue
            val = _value(toks[1])
            if val is None:
                continue  # GROUP headers, string values
            name = toks[0][0]
            if name == sweep_name and point:
                points.append(point)
                point = {}
            point[name] = val
    if point:
        points.append(point)
    d.analysis = d.header.get("analysis name", "")
    d.kind = d.header.get("analysis type", "")
    d.sweep = sweep_name
    names: list[str] = []
    for p in points:
        for k in p:
            if k != sweep_name and k not in names:
                names.append(k)
    if sweep_name is None:
        d.x = [0.0]
        rows = points[:1]
    else:
        rows = [p for p in points if sweep_name in p]
        d.x = [p[sweep_name].real for p in rows]
    for k in names:
        col = [p.get(k, complex("nan")) for p in rows]
        d.series[k] = col
        if any(v.imag != 0.0 for v in col):
            d.complex_data = True
    return d


def read_psf_dir(raw_dir: Path) -> list[PsfData]:
    """Every PSF ASCII result file in a Spectre raw directory (detected by its HEADER line)."""
    out: list[PsfData] = []
    for f in sorted(raw_dir.iterdir()):
        if not f.is_file():
            continue
        try:
            text = f.read_text(errors="replace")
        except OSError:
            continue
        if not text.lstrip().startswith("HEADER"):
            continue
        data = parse_psf_ascii(text)
        data.kind = data.kind or f.suffix.lstrip(".")
        data.analysis = data.analysis or f.stem
        if data.series:
            out.append(data)
    return out


# ---------------------------------------------------------------- traces and CSV


def downsample(
    x: list[float], y: list[float], limit: int = MAX_POINTS
) -> tuple[list[float], list[float]]:
    """Evenly strided decimation keeping the first and last point."""
    n = len(x)
    if n <= limit:
        return list(x), list(y)
    idx = sorted({round(i * (n - 1) / (limit - 1)) for i in range(limit)})
    return [x[i] for i in idx], [y[i] for i in idx]


def columns(d: PsfData) -> dict[str, list[float]]:
    """Real columns: complex series become `<name>` (magnitude) and `<name>:phase` (degrees)."""
    cols: dict[str, list[float]] = {}
    for k, vals in d.series.items():
        if d.complex_data:
            cols[k] = [abs(v) for v in vals]
            cols[f"{k}:phase"] = [math.degrees(math.atan2(v.imag, v.real)) for v in vals]
        else:
            cols[k] = [v.real for v in vals]
    return cols


def write_csv(d: PsfData, path: Path) -> int:
    """Full-resolution CSV, sweep column first. Returns the row count."""
    cols = columns(d)
    rows = [",".join([d.sweep or "index", *cols])]
    for i, xv in enumerate(d.x):
        rows.append(",".join(repr(v) for v in [xv, *(c[i] for c in cols.values())]))
    path.write_text("\n".join(rows) + "\n")
    return len(d.x)


def pick_names(d: PsfData, save: list[str], limit: int = MAX_TRACES_PER_ANALYSIS) -> list[str]:
    """Columns to preview: those named in `save`, else node voltages before branch currents."""
    names = list(columns(d))
    wanted = [n for n in names if n in save or n.split(":")[0] in save]
    if wanted:
        return wanted[:limit]
    nodes = [n for n in names if ":" not in n]
    return (nodes + [n for n in names if n not in nodes])[:limit]
