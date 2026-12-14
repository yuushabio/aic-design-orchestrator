"""SPICE-level circuit IR with a minimal reader/writer (M, R, C, X lines)."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field

ParamValue = float | str

_SCALES: dict[str, float] = {
    "t": 1e12,
    "g": 1e9,
    "meg": 1e6,
    "k": 1e3,
    "m": 1e-3,
    "u": 1e-6,
    "n": 1e-9,
    "p": 1e-12,
    "f": 1e-15,
}
_NUM_RE = re.compile(r"^([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)(meg|[tgkmunpf])?[a-z]*$", re.I)


def parse_value(text: str) -> ParamValue:
    """Parse '2u', '180n', '1.5k', '1e-6' to float; anything else is returned unchanged."""
    m = _NUM_RE.match(text.strip())
    if not m:
        return text
    num = float(m.group(1))
    suffix = (m.group(2) or "").lower()
    return num * _SCALES[suffix] if suffix else num


def format_value(value: ParamValue) -> str:
    if isinstance(value, str):
        return value
    if value == 0:
        return "0"
    mag = abs(value)
    for suffix, scale in (
        ("t", 1e12),
        ("g", 1e9),
        ("meg", 1e6),
        ("k", 1e3),
        ("", 1.0),
        ("m", 1e-3),
        ("u", 1e-6),
        ("n", 1e-9),
        ("p", 1e-12),
        ("f", 1e-15),
    ):
        if mag >= scale * 0.9999999:
            return f"{value / scale:.12g}{suffix}"
    return f"{value:.12g}"


class Device(BaseModel):
    name: str
    model: str | None = None
    terminals: list[str]
    params: dict[str, ParamValue] = Field(default_factory=dict)
    #: 1-based source line range (set by `parse_spice`); not part of equality or dumps.
    line: int | None = Field(default=None, exclude=True)
    end_line: int | None = Field(default=None, exclude=True)

    @property
    def kind(self) -> str:
        return self.name[:1].upper()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Device):
            return NotImplemented
        return (self.name, self.model, self.terminals, self.params) == (
            other.name,
            other.model,
            other.terminals,
            other.params,
        )

    __hash__ = None  # type: ignore[assignment]


# ---------------------------------------------------------------- unconnected terminals

#: A terminal connected to nothing carries the placeholder node `__nc_<device>_<terminal>` (SPICE
#: needs a node name on every terminal). A placeholder is not a net. Twin of
#: `web/src/lib/noconnect.ts`; keep them in step.
NC_PREFIX = "__nc_"


def nc_node(device: str, terminal: str) -> str:
    """The placeholder node of one terminal of a device."""
    return f"{NC_PREFIX}{device}_{terminal}"


def is_nc_node(node: str) -> bool:
    """True for a placeholder node (SPICE names are case-insensitive)."""
    return node.lower().startswith(NC_PREFIX)


def nc_terminal(device: str, node: str) -> str | None:
    """The terminal name encoded in `node` when it is a placeholder of `device`, else None."""
    head = f"{NC_PREFIX}{device}_".lower()
    if node.lower().startswith(head) and len(node) > len(head):
        return node[len(head) :]
    return None


def unconnected_terminals(dev: Device) -> list[str]:
    """Labels of the unconnected terminals (name in the placeholder, else 1-based position)."""
    out: list[str] = []
    for i, node in enumerate(dev.terminals):
        if is_nc_node(node):
            out.append(nc_terminal(dev.name, node) or str(i + 1))
    return out


def unconnected_report(nl: Netlist) -> list[str]:
    """`"XM6.D"` for every unconnected terminal of every device in the netlist (all scopes)."""
    return [f"{d.name}.{t}" for _, d in _walk(nl) for t in unconnected_terminals(d)]


class Diagnostic(BaseModel):
    """A problem found while reading a netlist. `line` and `col` are 1-based."""

    line: int
    col: int = 1
    severity: Literal["error", "warning"] = "error"
    message: str


class DeviceRow(BaseModel):
    """One row of the device table shown next to the netlist text."""

    name: str
    kind: str
    scope: str = Field(default="", description="Enclosing subckt name ('' for the file root)")
    terminals: list[str]
    model: str | None = None
    params: dict[str, ParamValue] = Field(default_factory=dict)
    line: int | None = None


class Netlist(BaseModel):
    """A subcircuit (or, with an empty name, the file root) with devices and nested subckts."""

    name: str = ""
    ports: list[str] = Field(default_factory=list)
    params: dict[str, ParamValue] = Field(default_factory=dict)
    devices: list[Device] = Field(default_factory=list)
    subckts: list[Netlist] = Field(default_factory=list)
    extra: list[str] = Field(default_factory=list, description="Unparsed lines kept verbatim")

    def find_subckt(self, name: str) -> Netlist | None:
        for s in self.subckts:
            if s.name.lower() == name.lower():
                return s
            found = s.find_subckt(name)
            if found:
                return found
        return None

    @classmethod
    def from_spice(cls, text: str) -> Netlist:
        return parse_spice(text)

    def to_spice(self) -> str:
        return write_spice(self)


def _logical_lines(text: str) -> list[str]:
    return [raw for _, _, _, raw in _numbered_lines(text)]


def _numbered_lines(text: str) -> list[tuple[int, int, str, str]]:
    """Logical lines as (first, last, text, raw), 1-based; `+` lines joined, comments dropped.

    `text` also has inline ``;`` / `` $`` comments removed; `raw` keeps them.
    """
    out: list[tuple[int, int, str, str]] = []
    for no, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip()
        if not line.strip():
            continue
        if line.lstrip().startswith("*"):
            continue
        if line.lstrip().startswith("+") and out:
            first, _, prev, prev_raw = out[-1]
            cont = line.lstrip()[1:].strip()
            out[-1] = (
                first,
                no,
                (prev + " " + _strip_comment(cont)).rstrip(),
                prev_raw + " " + cont,
            )
            continue
        line = line.strip()
        out.append((no, no, _strip_comment(line), line))
    return out


_COMMENT_SUBCKT = re.compile(r"^\*+\s*\.subckt\s+(\S+)(.*)$", re.IGNORECASE)
_COMMENT_PIN = re.compile(r"^\*+\s*\.(?:iopin|ipin|opin)\s+(\S+)", re.IGNORECASE)


def header_ports(text: str) -> tuple[str | None, list[str]]:
    """Name and ports of a top cell that has no `.subckt`, from xschem-style header comments.

    Preferred: the commented ``**.subckt NAME P1 P2 ...`` line. Otherwise the ports come from the
    ``*.iopin`` / ``*.ipin`` / ``*.opin`` comments (name None). ``(None, [])`` when there is
    nothing. Real (uncommented) `.subckt` lines are not looked at."""
    pins: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        m = _COMMENT_SUBCKT.match(line)
        if m:
            tokens = [tok for tok in m.group(2).split() if "=" not in tok]
            if tokens:
                return m.group(1), tokens
            continue
        m = _COMMENT_PIN.match(line)
        if m and m.group(1) not in pins:
            pins.append(m.group(1))
    return None, pins


def _strip_comment(line: str) -> str:
    return re.split(r"\s\$|;", line, maxsplit=1)[0].rstrip()


def _split_params(tokens: list[str]) -> tuple[list[str], dict[str, ParamValue]]:
    pos: list[str] = []
    params: dict[str, ParamValue] = {}
    # Re-join "k = v" spacing.
    joined: list[str] = []
    for tok in tokens:
        if tok == "=" and joined:
            joined[-1] += "="
        elif joined and joined[-1].endswith("=") or tok.startswith("=") and joined:
            joined[-1] += tok
        else:
            joined.append(tok)
    for tok in joined:
        if "=" in tok:
            k, v = tok.split("=", 1)
            params[k] = parse_value(v)
        else:
            pos.append(tok)
    return pos, params


def _is_numeric_token(tok: str) -> bool:
    """A value token of an R/C card: a number with an engineering suffix, or `{expr}` / `'expr'`."""
    return isinstance(parse_value(tok), float) or tok.startswith(("{", "'"))


def _parse_device(line: str) -> Device | None:
    tokens = line.split()
    name = tokens[0]
    kind = name[0].upper()
    pos, params = _split_params(tokens[1:])
    if kind == "M" and len(pos) >= 5:
        return Device(name=name, terminals=pos[:4], model=pos[4], params=params)
    if kind in "RC" and len(pos) >= 2:
        terms, rest = pos[:2], pos[2:]
        model: str | None = None
        # `R1 a b sub rppd w=..`: a PDK resistor with a body node. Several non-numeric positional
        # tokens: the last is the model, the ones before it are further nodes (the parser has no
        # PDK, so it cannot tell a body node from anything else, but a model is always last).
        word_at = [i for i, t in enumerate(rest) if not _is_numeric_token(t)]
        if len(word_at) > 1:
            terms = [*terms, *(rest[i] for i in word_at[:-1])]
            rest = [t for i, t in enumerate(rest) if i not in word_at[:-1]]
        for tok in rest:
            val = parse_value(tok)
            if "value" not in params and _is_numeric_token(tok):
                params = {"value": val, **params}
            elif model is None:
                model = tok
            else:
                params = {"value": tok, **params}
        return Device(name=name, terminals=terms, model=model, params=params)
    if kind == "X":
        # CDL: `X1 a b c / subckt params` (or `/subckt`): the slash ends the nets
        slash = next((i for i, t in enumerate(pos) if t.startswith("/")), None)
        if slash is not None:
            tok = pos[slash][1:]
            model = tok or (pos[slash + 1] if slash + 1 < len(pos) else "")
            if pos[:slash] and model:
                return Device(name=name, terminals=pos[:slash], model=model, params=params)
            return None
        if len(pos) >= 2:
            return Device(name=name, terminals=pos[:-1], model=pos[-1], params=params)
    return None


_KNOWN_KINDS = frozenset("RCLDQMXVIEFGHBJKSTWUOAPYZN")
_NEEDS: dict[str, str] = {
    "M": "needs 4 nodes and a model",
    "R": "needs 2 nodes",
    "C": "needs 2 nodes",
    "X": "needs at least 1 node and a subcircuit name",
}


def parse_spice(text: str, diagnostics: list[Diagnostic] | None = None) -> Netlist:
    """Parse SPICE text. When `diagnostics` is given, problems are appended to it."""
    diags = diagnostics if diagnostics is not None else []
    root = Netlist()
    stack: list[Netlist] = [root]
    opened: list[int] = []  # line of each open .subckt
    seen: list[dict[str, int]] = [{}]
    for first, last, line, raw in _numbered_lines(text):
        if not line:
            continue
        cur = stack[-1]
        low = line.lower()
        if low.startswith(".subckt"):
            # `PARAMS:` (HSPICE / CDL) only introduces the default parameters
            tokens = [t for t in line.split()[1:] if t.lower() != "params:"]
            pos, params = _split_params(tokens)
            if not pos:
                diags.append(Diagnostic(line=first, message=".subckt needs a name"))
                continue
            sub = Netlist(name=pos[0], ports=pos[1:], params=params)
            cur.subckts.append(sub)
            stack.append(sub)
            opened.append(first)
            seen.append({})
        elif low.startswith(".ends"):
            if len(stack) > 1:
                stack.pop()
                opened.pop()
                seen.pop()
            else:
                diags.append(Diagnostic(line=first, message=".ends without a matching .subckt"))
        elif low.startswith(".end"):
            continue
        elif line[0] == "+":
            diags.append(
                Diagnostic(line=first, message="continuation line with nothing to continue")
            )
            cur.extra.append(raw)
        elif line[0].isalpha():
            kind = line[0].upper()
            dev = _parse_device(line)
            if dev is None:
                if kind in _NEEDS:
                    diags.append(
                        Diagnostic(line=first, message=f"{line.split()[0]}: {_NEEDS[kind]}")
                    )
                elif kind not in _KNOWN_KINDS:
                    diags.append(
                        Diagnostic(
                            line=first,
                            severity="warning",
                            message=f"unknown device letter {kind!r} in {line.split()[0]!r}",
                        )
                    )
                cur.extra.append(raw)
                continue
            dev.line, dev.end_line = first, last
            key = dev.name.lower()
            if key in seen[-1]:
                diags.append(
                    Diagnostic(
                        line=first,
                        message=f"duplicate device name {dev.name!r} "
                        f"(first defined on line {seen[-1][key]})",
                    )
                )
            else:
                seen[-1][key] = first
            if dev.kind == "X" and dev.model and not dev.model[0].isalpha() and dev.model[0] != "_":
                diags.append(
                    Diagnostic(line=first, message=f"{dev.name}: bad subcircuit name {dev.model!r}")
                )
            for term in unconnected_terminals(dev):
                diags.append(
                    Diagnostic(
                        line=first,
                        severity="warning",
                        message=f"{dev.name}.{term} is not connected",
                    )
                )
            cur.devices.append(dev)
        elif line[0] == ".":
            cur.extra.append(raw)
        else:
            diags.append(Diagnostic(line=first, message=f"unrecognized line {line[:30]!r}"))
            cur.extra.append(raw)
    for line_no, sub in zip(opened, stack[1:], strict=True):
        diags.append(Diagnostic(line=line_no, message=f".subckt {sub.name} is never closed"))
    diags.sort(key=lambda d: (d.line, d.col))
    return root


def check_spice(text: str) -> list[Diagnostic]:
    diags: list[Diagnostic] = []
    parse_spice(text, diags)
    return diags


def _walk(nl: Netlist, scope: str = "") -> list[tuple[str, Device]]:
    out = [(scope, d) for d in nl.devices]
    for s in nl.subckts:
        out.extend(_walk(s, s.name))
    return out


def device_table(nl: Netlist) -> list[DeviceRow]:
    """Flat device table (file root first, then each subckt), sorted by source line."""
    rows = [
        DeviceRow(
            name=d.name,
            kind=d.kind,
            scope=scope,
            terminals=list(d.terminals),
            model=d.model,
            params=dict(d.params),
            line=d.line,
        )
        for scope, d in _walk(nl)
    ]
    rows.sort(key=lambda r: (r.line is None, r.line or 0))
    return rows


# ---------------------------------------------------------------- line patching

_Span = tuple[int, int, str]  # start, end, text


def _mask(text: str) -> str:
    """Same-length copy of a device statement with comments and `+` markers blanked."""
    lines = text.split("\n")
    out: list[str] = []
    for i, ln in enumerate(lines):
        if i > 0:
            stripped = ln.lstrip()
            if stripped.startswith("+"):
                pad = len(ln) - len(stripped)
                ln = " " * (pad + 1) + stripped[1:]
        m = re.search(r"\s\$|;", ln)
        if m:
            cut = m.start() if ln[m.start()] == ";" else m.start() + 1
            ln = ln[:cut] + " " * (len(ln) - cut)
        out.append(ln)
    return "\n".join(out)


def _tokens(masked: str) -> list[_Span]:
    """Whitespace tokens with `k = v` spacing merged into one `k=v` token."""
    raw = [(m.start(), m.end()) for m in re.finditer(r"\S+", masked)]
    merged: list[tuple[int, int]] = []
    for st, en in raw:
        tok = masked[st:en]
        if merged:
            pst, pen = merged[-1]
            prev = masked[pst:pen]
            if tok.startswith("=") or prev.endswith("="):
                merged[-1] = (pst, en)
                continue
        merged.append((st, en))
    return [(st, en, masked[st:en]) for st, en in merged]


def _fmt(v: ParamValue) -> str:
    return format_value(v)


def _is_value_token(tok: str) -> bool:
    return isinstance(parse_value(tok), float) or tok.startswith(("{", "'"))


def patch_device(
    text: str, name: str, changes: dict[str, Any], scope: str | None = None
) -> str:
    """Edit one device line (and its `+` continuations) in place, keeping everything else.

    `changes` keys: ``name`` (rename), ``model``, ``terminals`` (same length), ``params``
    (``{param: value}``; ``None`` removes it; ``value`` is the positional value of R/C).
    Raises KeyError for an unknown device and ValueError for an invalid change.
    """
    nl = parse_spice(text)
    found = [d for sc, d in _walk(nl) if d.name.lower() == name.lower() and scope in (None, sc)]
    if not found or found[0].line is None or found[0].end_line is None:
        raise KeyError(f"no device {name!r}" + (f" in {scope!r}" if scope else ""))
    dev = found[0]
    assert dev.line is not None and dev.end_line is not None
    src = text.split("\n")
    block = "\n".join(src[dev.line - 1 : dev.end_line])
    # comment lines between a device and its continuation make the block longer than logical
    toks = _tokens(_mask(block))
    if not toks:
        raise ValueError("empty device line")
    kind = dev.kind
    positional = [t for t in toks[1:] if "=" not in t[2]]
    nterm = len(dev.terminals)
    edits: list[_Span] = []

    def replace(tok: _Span, new: str) -> None:
        edits.append((tok[0], tok[1], new))

    end_of_last = toks[-1][1]

    def insert_at(pos: int, new: str) -> None:
        edits.append((pos, pos, new))

    if "terminals" in changes:
        new_t = [str(t) for t in changes["terminals"]]
        if len(new_t) != nterm:
            raise ValueError(f"{dev.name} has {nterm} terminals, got {len(new_t)}")
        for tok, val in zip(positional[:nterm], new_t, strict=True):
            replace(tok, val)
    if "model" in changes and changes["model"] is not None:
        model = str(changes["model"])
        if kind == "M":
            replace(positional[nterm], model)
        elif kind == "X":
            replace(positional[-1], model)
        else:
            rest = positional[nterm:]
            mtok = next((t for t in rest if not _is_value_token(t[2])), None)
            if mtok:
                replace(mtok, model)
            else:
                insert_at(positional[nterm - 1][1], " " + model)
    pchanges: dict[str, Any] = dict(changes.get("params") or {})
    if "value" in pchanges and kind in "RC":
        v = pchanges.pop("value")
        rest = positional[nterm:]
        vtok = next((t for t in rest if _is_value_token(t[2])), None)
        if v is None:
            if vtok:
                edits.append((vtok[0] - 1, vtok[1], ""))
        elif vtok:
            replace(vtok, _fmt(v))
        else:
            insert_at(rest[-1][1] if rest else positional[nterm - 1][1], " " + _fmt(v))
    for key, val in pchanges.items():
        ptok = next(
            (t for t in toks[1:] if "=" in t[2] and t[2].split("=", 1)[0].lower() == key.lower()),
            None,
        )
        if val is None:
            if ptok:
                edits.append((ptok[0] - 1, ptok[1], ""))
        elif ptok:
            replace(ptok, f"{ptok[2].split('=', 1)[0].strip()}={_fmt(val)}")
        else:
            insert_at(end_of_last, f" {key}={_fmt(val)}")
    if "name" in changes and changes["name"]:
        new_name = str(changes["name"])
        if new_name[0].upper() != dev.name[0].upper():
            raise ValueError("renaming must keep the device letter")
        replace(toks[0], new_name)
    for st, en, new in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
        block = block[:st] + new + block[en:]
    src[dev.line - 1 : dev.end_line] = block.split("\n")
    return "\n".join(src)


def _write_device(d: Device) -> str:
    parts = [d.name, *d.terminals]
    params = dict(d.params)
    kind = d.kind
    if kind == "X" or kind == "M":
        if d.model:
            parts.append(d.model)
    else:
        if d.model:
            parts.append(d.model)
        if "value" in params:
            parts.append(format_value(params.pop("value")))
    parts.extend(f"{k}={format_value(v)}" for k, v in params.items())
    return " ".join(parts)


def _write(nl: Netlist, lines: list[str]) -> None:
    for s in nl.subckts:
        head = ".subckt " + " ".join(
            [s.name, *s.ports, *(f"{k}={format_value(v)}" for k, v in s.params.items())]
        )
        lines.append(head)
        _write(s, lines)
        lines.append(".ends " + s.name)
    lines.extend(nl.extra)
    lines.extend(_write_device(d) for d in nl.devices)


def write_spice(nl: Netlist) -> str:
    """Write a netlist. A nameless root writes its children; a named one writes one .subckt."""
    lines: list[str] = []
    if nl.name:
        wrapper = Netlist(subckts=[nl])
        _write(wrapper, lines)
    else:
        _write(nl, lines)
    return "\n".join(lines) + "\n"


def netlist_dump(nl: Netlist) -> dict[str, Any]:
    return nl.model_dump(mode="json")
