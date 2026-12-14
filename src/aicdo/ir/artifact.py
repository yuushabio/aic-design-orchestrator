"""Typed references to files exchanged between backends."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class ArtifactKind(StrEnum):
    GDS = "gds"
    OASIS = "oasis"
    SPICE = "spice"
    CDL = "cdl"
    XSCHEM_SCH = "xschem_sch"
    LEF = "lef"
    DEF = "def"
    DRC_REPORT = "drc_report"
    LVS_REPORT = "lvs_report"
    WAVEFORM = "waveform"
    LOG = "log"
    PNG = "png"
    PLACEMENT = "placement"
    OTHER = "other"


class Artifact(BaseModel):
    kind: ArtifactKind
    path: str
    metadata: dict[str, Any] = Field(default_factory=dict)
