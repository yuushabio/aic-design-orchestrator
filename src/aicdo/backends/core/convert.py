"""Text-level SPICE <-> CDL conversion that keeps comments and line order."""

from __future__ import annotations

import re


def _join_continuations(text: str) -> list[str]:
    out: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.lstrip().startswith("+") and out and not out[-1].lstrip().startswith("*"):
            out[-1] += " " + line.lstrip()[1:].strip()
        else:
            out.append(line)
    return out


def _split_comment(line: str) -> tuple[str, str]:
    m = re.search(r"\s\$|;", line)
    if not m:
        return line, ""
    cut = m.start() if line[m.start()] == ";" else m.start() + 1
    return line[:cut].rstrip(), " " + line[cut:]


def spice_to_cdl(text: str) -> str:
    """X lines get ``/`` before the subcircuit name; subckts get ``*.PININFO`` lines."""
    out: list[str] = []
    for line in _join_continuations(text):
        body, comment = _split_comment(line)
        toks = body.split()
        if not toks or body.lstrip().startswith("*"):
            out.append(line)
        elif toks[0].lower() == ".subckt":
            out.append(line)
            ports = [t for t in toks[2:] if "=" not in t]
            if ports:
                out.append("*.PININFO " + " ".join(f"{p}:B" for p in ports))
        elif toks[0][0] in "xX" and "/" not in toks:
            idx = max((i for i, t in enumerate(toks) if i > 0 and "=" not in t), default=0)
            if idx > 1:
                toks.insert(idx, "/")
            out.append(" ".join(toks) + comment)
        else:
            out.append(line)
    return "\n".join(out) + "\n"


def cdl_to_spice(text: str) -> str:
    out: list[str] = []
    for line in _join_continuations(text):
        if line.lstrip().upper().startswith("*.PININFO"):
            continue
        body, comment = _split_comment(line)
        toks = body.split()
        if toks and toks[0][0] in "xX" and "/" in toks and not body.lstrip().startswith("*"):
            out.append(" ".join(t for t in toks if t != "/") + comment)
        else:
            out.append(line)
    return "\n".join(out) + "\n"
