"""Write a netlist as standard SPICE (PDK primitives only) next to the original."""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from aicdo.ir.artifact import Artifact, ArtifactKind
from aicdo.ir.netlist_convert import ConvertResult, NetlistDialect, standardize

_CDL_HINT = re.compile(r"^\s*(?:x\S*\s.*\s/\s|\*\.pininfo)", re.IGNORECASE | re.MULTILINE)


@dataclass
class StandardFiles:
    result: ConvertResult
    converted: Artifact  # the standard SPICE (kind spice)
    original: Artifact  # the netlist that was converted, kept (metadata role=original)


def write_standard(
    src: Path,
    dest: Path,
    *,
    pdk: str | None = None,
    dialect: NetlistDialect | str | None = None,
    top: str | None = None,
    keep: list[str] | None = None,
    original_to: Path | None = None,
) -> StandardFiles:
    """Convert `src` to `dest` (`ir.netlist_convert.standardize`) and keep `src` as it was.

    The original is copied to `original_to` (default: `<dest stem>_original` with the source's
    suffix, `.cdl` for a CDL text) unless `src` already is that file. Raises `ConvertError`.
    """
    text = src.read_text()
    res = standardize(
        text, pdk=pdk, dialect=dialect, top=top, keep=keep or (), source=src.name
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(res.text)
    if original_to is None:
        suffix = ".cdl" if _CDL_HINT.search(text) else (src.suffix or ".sp")
        original_to = dest.with_name(f"{dest.stem}_original{suffix}")
    if original_to.resolve() != src.resolve():
        original_to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, original_to)
    kind = ArtifactKind.CDL if original_to.suffix.lower() == ".cdl" else ArtifactKind.SPICE
    meta = {"cell": res.top, "pdk": res.pdk, "dialect": res.dialect}
    return StandardFiles(
        result=res,
        converted=Artifact(
            kind=ArtifactKind.SPICE, path=str(dest), metadata={**meta, "role": "standard"}
        ),
        original=Artifact(kind=kind, path=str(original_to), metadata={**meta, "role": "original"}),
    )
