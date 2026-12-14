"""Abstract blocks: a layout made elsewhere that a placer/router treats as one fixed cell."""

from __future__ import annotations

from typing import Self

from pydantic import BaseModel, Field, model_validator


class AbstractBlock(BaseModel):
    """A GDS cell (with its netlist) that a top level instances as an opaque block.

    Give the cell either as files (``gds_path`` and usually ``netlist_path``) or as another aicdo
    design (``from_design``: its GDS layout and netlist are used once resolved, see
    ``aicdo.core.stages``).
    """

    cell: str = Field(description="Cell name in the GDS (also the abstract's design name)")
    subckt: str | None = Field(
        None, description="Subcircuit the cell stands for, when its name differs from the cell"
    )
    gds_path: str | None = Field(None, description="GDS file holding the cell")
    netlist_path: str | None = Field(
        None, description="SPICE/CDL file with the subcircuit (its ports must match the GDS pins)"
    )
    ports: dict[str, str] = Field(
        default_factory=dict,
        description="Subcircuit port -> GDS pin label, for ports whose names differ",
    )
    from_design: str | None = Field(
        None, description="Take the GDS layout and netlist from this aicdo design instead"
    )
    replace: bool = Field(
        False, description="Replace an abstract of the same name (a regenerated cell)"
    )
    design: str | None = Field(
        None,
        description="Name of the abstract design in the AICL editor (its GDS cell is renamed to "
        "it); default from the backend's `abstract_name` pattern (cell + process suffix), "
        "because the editor shares one design namespace per account across processes",
    )
    taps: bool | None = Field(
        None,
        description="Whether the cell holds its own substrate/well taps (None: unknown). An "
        "abstract of transistors without taps cannot match the hierarchical AICL LVS",
    )

    substrate_nodes: list[str] = Field(
        default_factory=list,
        description="Nodes of the cell's subcircuit that are the process substrate: a body node "
        "with no GDS pin (a resistor's `B`), or a port that ties the substrate (an NMOS bulk "
        "with a guard ring). Opt-in, nothing is inferred; a backend whose AICL cannot bind them "
        "says so. For a device library they come from `substrate_nodes_of`",
    )

    @model_validator(mode="after")
    def _source(self) -> Self:
        if (self.gds_path is None) == (self.from_design is None):
            raise ValueError("give exactly one of gds_path and from_design")
        return self

    @property
    def design_name(self) -> str:
        """The editor design name (``design``, else the cell name)."""
        return self.design or self.cell

    @property
    def subckt_name(self) -> str:
        return self.subckt or self.cell
