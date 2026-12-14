"""Designs from netlist templates (`aicdo.templates`): start a design from a template, and split
a subcircuit of a hierarchical design into a design of its own that the top uses as an abstract
block."""

from __future__ import annotations

from aicdo.core.design import (
    Design,
    DesignError,
    DesignStore,
    netlist_file_name,
    template_netlist_file,
)
from aicdo.ir.abstract import AbstractBlock
from aicdo.templates import RenderedTemplate, extract_subckt, render_template


def apply_template(
    store: DesignStore,
    design: Design,
    template_id: str,
    pdk: str | None = None,
    netlist_file: str | None = None,
) -> RenderedTemplate:
    """Set the design's netlist (and top) from a template rendered for its PDK (caller saves).

    The design's PDK is used; `pdk` fills in a design that has none (and becomes its PDK). The
    stages after the netlist go stale. The netlist is stored as `netlist_file` (default
    `<template id>.sp`); a name that is another file of the design raises `NetlistFileExists`.
    Raises `UnknownTemplate` / `UnsupportedPdk`.
    """
    chosen = design.pdk or pdk
    rendered = render_template(template_id, chosen)
    if not design.pdk:
        design.pdk = rendered.pdk
    file = netlist_file_name(netlist_file, template_netlist_file(template_id))
    store.set_netlist(design, rendered.text, hint=rendered.top, replace=True, file=file)
    design.top = rendered.top
    design.netlist_template = template_id
    design.netlist_origin = None  # a record of a backend template run does not describe this text
    return rendered


def split_subckt(
    store: DesignStore, design: Design, subckt: str, new_name: str | None = None
) -> Design:
    """Make subcircuit `subckt` of the design's netlist a design of its own (same PDK, its top)
    and declare it as an abstract block of `design` (``from_design``), replacing a block of the
    same cell. Returns the new design; the caller saves `design`.

    The new design is laid out by any backend (or generated from a template); the abstract is
    resolved when the cell stage runs (`stages.resolve_abstracts`). The top keeps its own copy of
    the subcircuit, which a backend binds to the abstract.
    """
    text = store.read_netlist(design)
    if not text:
        raise DesignError(f"design {design.name!r} has no netlist")
    body = extract_subckt(text, subckt)
    if body is None:
        raise DesignError(f"the netlist of {design.name!r} has no subcircuit {subckt!r}")
    if design.top and design.top.lower() == subckt.lower():
        raise DesignError(f"{subckt!r} is the top cell of {design.name!r}, not a subcircuit of it")
    name = (new_name or "").strip() or f"{design.name}_{subckt}"
    sub = store.create(name, pdk=design.pdk, top=subckt, netlist_text=body)
    block = AbstractBlock(cell=subckt, from_design=sub.name)
    store.set_abstracts(design, [b for b in design.abstracts if b.cell != subckt] + [block])
    return sub
