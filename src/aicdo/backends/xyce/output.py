"""Parse Xyce output: `.print format=csv` files, `.measure` files and error messages."""

from __future__ import annotations

import csv
import io
import re

from aicdo.sim import Dataset
from aicdo.sim.data import Number

_X_LABEL = {"ac": "frequency", "tran": "time"}
_REIM = re.compile(r"^(re|im)\((.*)\)$", re.IGNORECASE)


def parse_csv(text: str, kind: str) -> Dataset:
    """Dataset from a Xyce CSV. Names are lower-cased (`v(out)`). AC `Re(V(X))`/`Im(V(X))`
    column pairs become one complex vector `v(x)`. The first column is the sweep axis, except
    for `op` (single point, `x_label = "op"`)."""
    rows = [r for r in csv.reader(io.StringIO(text)) if r and any(c.strip() for c in r)]
    if not rows:
        raise ValueError("empty Xyce output")
    header = [h.strip() for h in rows[0]]
    data: list[list[float]] = []
    for r in rows[1:]:
        try:
            data.append([float(c) for c in r[: len(header)]])
        except ValueError:
            continue  # trailing banner lines
    if not data:
        raise ValueError("Xyce output has no data rows")
    cols: dict[str, list[float]] = {h: [row[j] for row in data] for j, h in enumerate(header)}
    if kind == "op":
        x_label, x, first = "op", [0.0], 0
    else:
        label = _X_LABEL.get(kind) or header[0].lower()
        x_label, x, first = label, cols[header[0]], 1
    vectors: dict[str, list[Number]] = {}
    parts: dict[str, dict[str, list[float]]] = {}
    for h in header[first:]:
        m = _REIM.match(h) if kind == "ac" else None
        if m:
            parts.setdefault(m.group(2).lower(), {})[m.group(1).lower()] = cols[h]
        else:
            vectors[h.lower()] = list(cols[h])
    for name, p in parts.items():
        re_, im = p.get("re"), p.get("im")
        if re_ is not None and im is not None:
            vectors[name] = [complex(a, b) for a, b in zip(re_, im, strict=True)]
        else:
            vectors[name] = list(re_ if re_ is not None else im or [])
    return Dataset(analysis=kind, x_label=x_label, x=list(x), vectors=vectors)


_ERR_HEAD = re.compile(
    r"^(netlist error|error\b|.*\bfatal\b|.*\bxyce error\b|dev fatal|.*timestep too small|"
    r".*singular matrix|.*could not open|.*cannot open|.*not found)",
    re.IGNORECASE,
)
_SKIP = re.compile(r"^(\*\*\* xyce abort|simulation aborted due to error)", re.IGNORECASE)


def parse_errors(log: str) -> list[str]:
    """Failure messages from Xyce output. A `Netlist error ... at or near line N` header is
    joined with the detail line after it; the generic abort banners are used only when nothing
    more specific was printed."""
    lines = log.splitlines()
    out: list[str] = []
    generic: list[str] = []
    for i, line in enumerate(lines):
        s = line.strip()
        if not s or s.startswith("*****"):
            continue
        if _SKIP.match(s):
            if s not in generic:
                generic.append(s)
            continue
        if not _ERR_HEAD.match(s) or s.lower().startswith("netlist warning"):
            continue
        msg = s
        if s.lower().startswith("netlist error"):
            # Xyce wraps long headers and puts the detail on indented continuation lines
            cont = []
            for nxt in lines[i + 1 :]:
                if not nxt.startswith(" ") or not nxt.strip():
                    break
                cont.append(nxt.strip())
            if cont:
                msg = f"{s} {cont[0]}" if cont[0].startswith("at or near") else s
                msg += ": " + " ".join(cont[1:] if cont[0].startswith("at or near") else cont)
                msg = msg.rstrip(": ")
        if msg not in out:
            out.append(msg)
    return out or generic[:1]
