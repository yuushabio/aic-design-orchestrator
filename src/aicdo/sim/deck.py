"""Request -> netlist cards, independent of the simulator."""

from __future__ import annotations

import re

from aicdo.ops.catalogue import SimElement, SimMeasure, SimSource


def fmt_num(v: float | str) -> str:
    """A number as netlist text; strings such as '1meg' pass through."""
    return v if isinstance(v, str) else repr(float(v)).removesuffix(".0")


def quote_path(p: str) -> str:
    """Quote a path for `.include`/`.lib` when needed."""
    return f'"{p}"' if re.search(r"\s", p) else p


def source_card(src: SimSource) -> str:
    """`V<name> node ref [dc X] [ac Y] [wave]` (dc 0 when nothing is given), `I` for current."""
    parts = [f"{src.kind.upper()}{src.name}", src.node, src.ref]
    if src.dc is not None:
        parts += ["dc", fmt_num(src.dc)]
    if src.ac is not None:
        parts += ["ac", fmt_num(src.ac)]
    if src.wave:
        parts.append(src.wave)
    if len(parts) == 3:
        parts += ["dc", "0"]
    return " ".join(parts)


def element_card(e: SimElement) -> str:
    """`C|R|L<name> node ref value`; `E<name> node ref ctrl+ ctrl- gain` (value "c+ c- gain")."""
    return f"{e.kind.upper()}{e.name} {e.node} {e.ref} {fmt_num(e.value)}"


def measure_card(m: SimMeasure, default_analysis: str) -> str:
    """`.meas <analysis> <name> <expr>`."""
    return f".meas {m.analysis or default_analysis} {m.name} {m.expr}"


def normalize_save(name: str) -> str:
    """'out' -> 'v(out)'; 'v(out)' and 'i(vdd)' are kept."""
    return name if "(" in name else f"v({name})"


def _logical_lines(text: str) -> list[str]:
    out: list[str] = []
    for raw in text.splitlines():
        if raw.lstrip().startswith("+") and out:
            out[-1] += " " + raw.lstrip()[1:]
        else:
            out.append(raw)
    return out


def subckt_ports(text: str, top: str) -> list[str] | None:
    """Ports of `.subckt <top>` in the netlist text, or None if `top` is not a subcircuit."""
    for line in _logical_lines(text):
        tok = line.split(";")[0].split()
        if len(tok) >= 2 and tok[0].lower() == ".subckt" and tok[1].lower() == top.lower():
            ports: list[str] = []
            for t in tok[2:]:
                if "=" in t or t.lower() == "params:":
                    break
                ports.append(t)
            return ports
    return None


def dut_card(top: str, ports: list[str], inst: str = "Xdut") -> str:
    """Instantiate the DUT with nets named after its ports."""
    return " ".join([inst, *ports, top])


def internal_nets(text: str, top: str) -> list[str]:
    """Nets of subcircuit `top` that are not its ports (ground `0` and unconnected-terminal
    placeholders left out), in order of appearance: the nodes a testbench can attach an extra
    source or load to once they are exposed (`expose_nets`)."""
    from aicdo.ir.netlist import is_nc_node, parse_spice

    sub = parse_spice(text).find_subckt(top)
    if sub is None:
        return []
    seen = {p.lower() for p in sub.ports} | {"0"}
    out: list[str] = []
    for dev in sub.devices:
        for node in dev.terminals:
            if node.lower() in seen or is_nc_node(node):
                continue
            seen.add(node.lower())
            out.append(node)
    return out


def expose_nets(text: str, top: str, nets: list[str]) -> str:
    """The netlist with `nets` (internal nets of `.subckt <top>`) added as ports of it, so a
    testbench can connect to them from outside. Nets that already are ports are skipped."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        tok = line.split(";")[0].split()
        if len(tok) >= 2 and tok[0].lower() == ".subckt" and tok[1].lower() == top.lower():
            end = i + 1
            while end < len(lines) and lines[end].lstrip().startswith("+"):
                end += 1
            toks = " ".join([line, *[ln.lstrip()[1:] for ln in lines[i + 1 : end]]]).split()
            stops = (k for k, t in enumerate(toks) if "=" in t or t.lower() == "params:")
            cut = next(stops, len(toks))
            have = {t.lower() for t in toks[:cut]}
            add = [n for n in dict.fromkeys(nets) if n.lower() not in have]
            lines[i:end] = [" ".join([*toks[:cut], *add, *toks[cut:]])]
            return "\n".join(lines) + ("\n" if text.endswith("\n") else "")
    raise ValueError(f"no .subckt {top} in the netlist: cannot expose its nets")
