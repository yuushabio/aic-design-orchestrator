"""Rename cells of a GDSII stream (STRNAME / SNAME records) without a layout library.

The editor names an abstract design after its GDS cell, so an abstract that gets another design
name (see ``AbstractBlock.design``) is sent with its cells renamed.
"""

from __future__ import annotations

import struct

_STRNAME = 0x0606
_SNAME = 0x1206


def _string(name: str) -> bytes:
    raw = name.encode("ascii")
    return raw + b"\x00" if len(raw) % 2 else raw


def rename_cells(data: bytes, mapping: dict[str, str]) -> bytes:
    """``data`` with cell definitions and references renamed by ``mapping`` (old -> new)."""
    if not mapping:
        return data
    out: list[bytes] = []
    pos = 0
    while pos + 4 <= len(data):
        size, rtype = struct.unpack(">HH", data[pos : pos + 4])
        if size < 4:
            out.append(data[pos:])
            return b"".join(out)
        rec = data[pos : pos + size]
        if rtype in (_STRNAME, _SNAME):
            old = rec[4:].rstrip(b"\x00").decode("ascii", errors="replace")
            if old in mapping:
                body = _string(mapping[old])
                rec = struct.pack(">HH", 4 + len(body), rtype) + body
        out.append(rec)
        pos += size
    out.append(data[pos:])
    return b"".join(out)
