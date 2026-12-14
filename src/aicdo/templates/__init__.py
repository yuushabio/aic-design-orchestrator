"""Netlist templates: a backend-independent library of starting circuits (see catalogue.py)."""

from aicdo.templates.catalogue import (
    NetlistTemplate,
    RenderedTemplate,
    TemplateError,
    TemplatePort,
    UnknownTemplate,
    UnsupportedPdk,
    extract_subckt,
    get_template,
    list_templates,
    render_template,
    subckt_ports,
    supported_pdks,
)
from aicdo.templates.user import (
    TemplateExists,
    TemplateReadOnly,
    TemplatesUnsupported,
    validate_name,
)

__all__ = [
    "TemplateExists",
    "TemplateReadOnly",
    "TemplatesUnsupported",
    "validate_name",
    "NetlistTemplate",
    "RenderedTemplate",
    "TemplateError",
    "TemplatePort",
    "UnknownTemplate",
    "UnsupportedPdk",
    "extract_subckt",
    "get_template",
    "list_templates",
    "render_template",
    "subckt_ports",
    "supported_pdks",
]
