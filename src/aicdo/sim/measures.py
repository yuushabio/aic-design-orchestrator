"""Parse `.meas` results from simulator logs."""

from __future__ import annotations

import re
from collections.abc import Iterable

_LINE = re.compile(r"^\s*([A-Za-z_][\w.$]*)\s*=\s*(\S+)(.*)$")


def _value(tok: str) -> float | str:
    try:
        return float(tok.rstrip(","))
    except ValueError:
        return tok


def parse_meas_log(text: str, names: Iterable[str] | None = None) -> dict[str, float | str]:
    """`name = value` lines of a log.

    With `names`, only those are kept (case-insensitive) and reported under the requested
    spelling. Failed measures keep the string the tool printed (e.g. 'failed').
    """
    wanted = {n.lower(): n for n in names} if names is not None else None
    out: dict[str, float | str] = {}
    for line in text.splitlines():
        m = _LINE.match(line)
        if not m:
            continue
        key = m.group(1)
        if wanted is not None:
            if key.lower() not in wanted:
                continue
            key = wanted[key.lower()]
        value = _value(m.group(2))
        # ngspice prints the measures again at the end of a run, and a `param=` measure reads
        # 'failed' there: a number printed earlier is not replaced by a failure
        if isinstance(out.get(key), float) and not isinstance(value, float):
            continue
        out[key] = value
    return out
