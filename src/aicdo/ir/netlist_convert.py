"""Generic netlist converter: flatten a hierarchical netlist down to a PDK's primitive devices.

A generator or tool may write netlists in its own dialect: wrapper subcircuits around the real
devices, parameters as expressions (`w='w*nf'`), CDL instance syntax. `convert_netlist` turns such
a netlist into standard SPICE that every backend reads, in the card form the PDK's tools expect
(`PdkDescriptor.device_cards`, e.g. IHP: `XM1 d g s b sg13_lv_nmos w=1.2u l=0.13u ng=3 m=1`):

- subcircuit instances are inlined recursively (ports mapped, internal nets get hierarchical
  names, parameters are evaluated through instance -> `PARAMS:` defaults -> enclosing scope with
  `ir.expr`, no `eval`);
- a device on a PDK model (an `M` card or an `X` call) is a *primitive* and is written in the PDK's
  card form with its terminal order and parameter names; a dialect can declare further models
  that stand for PDK models (`NetlistDialect.primitives`);
- the top cell keeps its ports and declared directions (`*.PININFO` -> `*.ipin` / `*.opin` /
  `*.iopin`); subcircuits listed in `keep` stay as hierarchy;
- nothing is dropped silently: every lossy step is a `warning:` in the result.

Backends extend it with a `NetlistDialect` (name, how to recognise its netlists, its primitive
models and units), registered through the `aicdo.netlist_dialects` entry-point group.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from importlib.metadata import entry_points

from aicdo.ir.expr import ExprError, evaluate
from aicdo.ir.flatten import (
    FlattenError,
    MultipliedCall,
    flatten,
    library,
    multiplied_calls,
    multiplier_value,
    uses_m,
)
from aicdo.ir.netlist import (
    Device,
    Netlist,
    ParamValue,
    _split_params,
    format_value,
    header_ports,
    parse_spice,
    parse_value,
    write_spice,
)
from aicdo.pdks.model import DeviceCardSpec

NETLIST_DIALECT_GROUP = "aicdo.netlist_dialects"


class ConvertError(Exception):
    """The netlist cannot be converted at all (no top, no primitive devices)."""


# ---------------------------------------------------------------- dialects


@dataclass(frozen=True)
class PrimitiveDef:
    """A device model of a dialect that stands for a PDK model (`nshort` -> a sky130 nfet).

    `length_unit` is the metres per unit of the w / l values as the source evaluates them;
    `w_total` says whether the source `w` is the total width over the fingers (None: the same
    convention as the PDK card); `drop_params` are source parameters with no meaning on the PDK
    model (dropped without a warning).
    """

    model: str
    length_unit: float = 1.0
    w_total: bool | None = None
    drop_params: tuple[str, ...] = ()


class NetlistDialect:
    """A family of netlists a backend writes. Subclass it and register it (entry point
    `aicdo.netlist_dialects`); the defaults describe a plain netlist with nothing special."""

    name: str = ""
    description: str = ""

    def recognises(self, text: str) -> bool:  # noqa: ARG002
        """Whether `text` is a netlist of this dialect (for the automatic choice)."""
        return False

    def pdk_hint(self, text: str) -> str | None:  # noqa: ARG002
        """The PDK the netlist is for, when its device models do not say it (else None)."""
        return None

    def primitives(self, pdk: str) -> Mapping[str, PrimitiveDef]:  # noqa: ARG002
        """Lower-case model name -> the PDK model it stands for, for models the netlist itself
        does not resolve (a wrapper subcircuit defined in the file needs no entry)."""
        return {}

    def ignored_directives(self) -> tuple[str, ...]:
        """Regexes of file-level directives (`.INCLUDE ...`) dropped without a warning."""
        return ()


_dialects: dict[str, NetlistDialect] = {}
_dialects_loaded = False
dialect_load_errors: dict[str, str] = {}


def register_dialect(dialect: NetlistDialect) -> None:
    _dialects[dialect.name] = dialect


def _load_dialects() -> None:
    global _dialects_loaded
    if _dialects_loaded:
        return
    _dialects_loaded = True
    for ep in entry_points(group=NETLIST_DIALECT_GROUP):
        try:
            obj = ep.load()
            dialect = obj() if isinstance(obj, type) else obj
            _dialects.setdefault(dialect.name or ep.name, dialect)
        except Exception as exc:  # noqa: BLE001 - a broken plugin is listed, not fatal
            dialect_load_errors[ep.name] = f"{type(exc).__name__}: {exc}"


def all_dialects() -> list[NetlistDialect]:
    _load_dialects()
    return list(_dialects.values())


def get_dialect(name: str) -> NetlistDialect:
    _load_dialects()
    try:
        return _dialects[name]
    except KeyError:
        known = ", ".join(sorted(_dialects)) or "none"
        raise ConvertError(f"unknown netlist dialect {name!r}; known: {known}") from None


def detect_dialect(text: str) -> NetlistDialect | None:
    """The first registered dialect that recognises the netlist (None: a plain netlist)."""
    return next((d for d in all_dialects() if d.recognises(text)), None)


# ---------------------------------------------------------------- result


@dataclass
class ConvertResult:
    text: str
    top: str
    pdk: str
    dialect: str | None = None
    warnings: list[str] = field(default_factory=list)  # each starts with "warning: "
    primitives: int = 0
    inlined: int = 0
    kept: list[str] = field(default_factory=list)  # subcircuits left as hierarchy
    verbatim: list[str] = field(default_factory=list)  # subcircuits copied unconverted
    ports: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- helpers

_DIRECTION = {"I": "ipin", "O": "opin"}
_PININFO = re.compile(r"^\*+\s*\.pininfo\s+(.*)$", re.IGNORECASE)
_PIN_COMMENT = re.compile(r"^\*+\s*\.(ipin|opin|iopin)\s+(\S+)", re.IGNORECASE)
_SUBCKT_LINE = re.compile(r"^\s*\.subckt\s+(\S+)", re.IGNORECASE)
_ENDS_LINE = re.compile(r"^\s*\.ends\b", re.IGNORECASE)
_BAD_NET_CHARS = re.compile(r"[^A-Za-z0-9_.!<>\[\]$#]")


def port_directions(text: str) -> dict[str, dict[str, str]]:
    """Declared port directions per subcircuit (lower-case name; "" for the file root):
    `*.PININFO a:I b:O c:B` and xschem `*.ipin a` comments, as `ipin` / `opin` / `iopin`."""
    out: dict[str, dict[str, str]] = {}
    current = ""
    for raw in text.splitlines():
        line = raw.strip()
        m = _SUBCKT_LINE.match(line)
        if m:
            current = m.group(1).lower()
            continue
        if _ENDS_LINE.match(line):
            current = ""
            continue
        m = _PININFO.match(line)
        if m:
            for tok in m.group(1).split():
                pin, _, direction = tok.partition(":")
                if pin:
                    out.setdefault(current, {})[pin] = _DIRECTION.get(direction.upper(), "iopin")
            continue
        m = _PIN_COMMENT.match(line)
        if m:
            out.setdefault(current, {}).setdefault(m.group(2), m.group(1).lower())
    return out


def _global_params(root: Netlist) -> dict[str, float]:
    """`.param a=1 b='a*2'` lines at the file level, evaluated in order."""
    scope: dict[str, ParamValue] = {}
    for line in root.extra:
        body = line.strip()
        if not body.lower().startswith(".param"):
            continue
        _, params = _split_params(body.split()[1:])
        for key, val in params.items():
            try:
                scope[key.lower()] = evaluate(val, scope)
            except ExprError:
                continue
    return {k: float(v) for k, v in scope.items() if isinstance(v, float)}


def _fmt_number(value: float) -> str:
    return f"{value:.12g}"


def _fmt_param(value: ParamValue) -> str:
    return value if isinstance(value, str) else format_value(value)


@dataclass
class _Prim:
    spec: DeviceCardSpec
    model: str  # the PDK model the card is written with
    prim: PrimitiveDef | None = None


class _Converter:
    def __init__(
        self,
        root: Netlist,
        cards: list[DeviceCardSpec],
        dialect: NetlistDialect | None,
        pdk: str,
        directions: dict[str, dict[str, str]],
    ) -> None:
        self.root = root
        self.cards = [(c, re.compile(c.models, re.IGNORECASE)) for c in cards]
        self.dialect = dialect
        self.pdk = pdk
        self.directions = directions
        self.prims: Mapping[str, PrimitiveDef] = dialect.primitives(pdk) if dialect else {}
        self.subckts: dict[str, Netlist] = {}
        self._collect(root)
        self.globals = _global_params(root)
        self.warnings: list[str] = []
        self.primitives = 0
        self.inlined = 0
        self.used: set[str] = set()  # lower-case names of device cards written
        self._has_prim: dict[str, bool] = {}
        self.keep: set[str] = set()
        self.opaque_instances: set[str] = set()

    def _collect(self, nl: Netlist) -> None:
        for sub in nl.subckts:
            self.subckts.setdefault(sub.name.lower(), sub)
            self._collect(sub)

    def warn(self, message: str) -> None:
        line = f"warning: {message}"
        if line not in self.warnings:
            self.warnings.append(line)

    # ------------------------------------------------------------ primitives

    def primitive(self, model: str | None) -> _Prim | None:
        if not model:
            return None
        prim = self.prims.get(model.lower())
        target = prim.model if prim else model
        for spec, pat in self.cards:
            if pat.fullmatch(target):
                return _Prim(spec, target, prim)
        return None

    def has_primitive(self, sub: Netlist, stack: tuple[str, ...] = ()) -> bool:
        key = sub.name.lower()
        if key in self._has_prim:
            return self._has_prim[key]
        if key in stack:
            return False
        found = False
        for dev in sub.devices:
            child = self.subckts.get((dev.model or "").lower()) if dev.kind == "X" else None
            if child is not None:
                found = self.has_primitive(child, (*stack, key))
            else:
                found = self.primitive(dev.model) is not None
            if found:
                break
        self._has_prim[key] = found
        return found

    # ------------------------------------------------------------ names and nets

    @staticmethod
    def _clean(net: str) -> str:
        return _BAD_NET_CHARS.sub("_", net)

    def _net(self, net: str, netmap: Mapping[str, str], prefix: str) -> str:
        mapped = netmap.get(net.lower())
        if mapped is not None:
            return mapped
        if net == "0" or net.endswith("!") or not prefix:
            return net
        return self._clean(prefix + net)

    def _unique(self, name: str) -> str:
        base, n = name, 1
        while name.lower() in self.used:
            n += 1
            name = f"{base}_{n}"
        if name != base:
            self.warn(f"device name {base!r} was already used; renamed {name!r}")
        self.used.add(name.lower())
        return name

    # ------------------------------------------------------------ evaluation

    def _eval_params(
        self, dev_name: str, params: Mapping[str, ParamValue], scope: Mapping[str, ParamValue]
    ) -> dict[str, ParamValue]:
        out: dict[str, ParamValue] = {}
        for key, val in params.items():
            try:
                out[key.lower()] = evaluate(val, scope)
            except ExprError as exc:
                self.warn(f"{dev_name}: parameter {key}={val!r} not evaluated ({exc}); kept as is")
                out[key.lower()] = val if isinstance(val, str) else float(val)
        return out

    def _call_multiplier(
        self, dev: Device, child: Netlist, scope: Mapping[str, ParamValue], where: str
    ) -> int | None:
        """The positive integer `m` written on the call `dev` of `child` (None: it has no `m`).

        Raises `ConvertError` naming the instance when `m` is not a positive integer or cannot be
        evaluated (the devices inside cannot be multiplied by it).
        """
        key = next((k for k in dev.params if k.lower() == "m"), None)
        if key is None:
            return None
        try:
            value = evaluate(dev.params[key], scope)
        except ExprError as exc:
            raise ConvertError(
                f"{where}{dev.name}: multiplier {key}={dev.params[key]!r} on the call of "
                f"{child.name} cannot be evaluated ({exc})"
            ) from None
        cm = multiplier_value(value)
        if cm is None:
            raise ConvertError(
                f"{where}{dev.name}: multiplier {key}={dev.params[key]!r} on the call of "
                f"{child.name} is not a positive integer"
            )
        return cm

    def _child_scope(
        self,
        dev: Device,
        child: Netlist,
        scope: Mapping[str, ParamValue],
        where: str,
        m_value: int | None,
    ) -> dict[str, ParamValue]:
        """Instance values > the subcircuit's `PARAMS:` defaults > the enclosing scope.

        `m_value` is what the name `m` means inside: the call's `m` when the block applies it
        itself, 1 when it was already multiplied into the devices (so a nested `m=m` or `m` in an
        expression does not count it again), None when the call has no `m` (the inherited or
        default `m` stays).
        """
        inst = {k.lower(): v for k, v in dev.params.items()}
        inst.pop("m", None)
        new: dict[str, ParamValue] = dict(scope)
        for key, default in child.params.items():
            low = key.lower()
            val = inst.pop(low, None)
            try:
                if val is not None:
                    new[low] = evaluate(val, scope)
                else:
                    new[low] = evaluate(default, new)
            except ExprError as exc:
                self.warn(
                    f"{where}{dev.name}: parameter {key} of {child.name} not evaluated ({exc})"
                )
        for key, val in inst.items():
            try:
                new[key] = evaluate(val, scope)  # CDL: visible in the subcircuit's body
            except ExprError as exc:
                self.warn(f"{where}{dev.name}: parameter {key}={val!r} not evaluated ({exc})")
        if m_value is not None:
            new["m"] = float(m_value)
        return new

    # ------------------------------------------------------------ expansion

    def expand(
        self,
        sub: Netlist,
        own_name: str | None,
        netmap: Mapping[str, str],
        scope: Mapping[str, ParamValue],
        mult: float,
        stack: tuple[str, ...],
        lines: list[str],
    ) -> None:
        """Write the cards of `sub`'s devices (recursively) into `lines`."""
        prefix = f"{own_name}." if own_name else ""
        single = len(sub.devices) == 1
        where = f"{own_name}: " if own_name else ""
        for dev in sub.devices:
            full = own_name if own_name and single else prefix + dev.name
            nets = [self._net(n, netmap, prefix) for n in dev.terminals]
            model = (dev.model or "").lower()
            if dev.kind == "X" and model in self.subckts:
                child = self.subckts[model]
                if model in stack:
                    self.warn(f"{where}{dev.name}: recursive instance of {child.name}; kept")
                    self._instance(full, nets, dev, scope, lines)
                elif model in self.keep:
                    self._kept_instance(full, nets, dev, child, where, lines)
                elif not self.has_primitive(child):
                    self.opaque_instances.add(child.name)
                    self.warn(
                        f"{where}{dev.name}: subcircuit {child.name} has no primitive device; "
                        "kept as an instance"
                    )
                    self._instance(full, nets, dev, scope, lines)
                else:
                    if len(child.ports) != len(nets):
                        self.warn(
                            f"{where}{dev.name}: {len(nets)} nets for {len(child.ports)} ports "
                            f"of {child.name}"
                        )
                    cmap = {p.lower(): n for p, n in zip(child.ports, nets, strict=False)}
                    cm = self._call_multiplier(dev, child, scope, where)
                    cmult, m_value = mult, None
                    if cm is not None:
                        uses = [uses_m(c) for c in child.devices]
                        if any(uses):  # the block applies its call's m itself
                            if not all(uses) and cm > 1:
                                raise ConvertError(
                                    f"{where}{dev.name}: m={cm} on the call of {child.name}, "
                                    "whose lines use m in some devices and not in others: "
                                    "cannot tell what m multiplies"
                                )
                            m_value = cm
                        else:
                            cmult, m_value = mult * cm, 1
                    cscope = self._child_scope(dev, child, scope, where, m_value)
                    self.inlined += 1
                    self.expand(child, full, cmap, cscope, cmult, (*stack, model), lines)
                continue
            prim = self.primitive(dev.model)
            if prim is not None:
                lines.append(self._card(full, dev, nets, prim, scope, mult, where))
                self.primitives += 1
            else:
                self._passthrough(full, dev, nets, scope, mult, where, lines)

    def _instance(
        self,
        name: str,
        nets: list[str],
        dev: Device,
        scope: Mapping[str, ParamValue],
        lines: list[str],
    ) -> None:
        """An instance kept as it is (its subcircuit is copied unconverted, or unresolved)."""
        params = self._eval_params(name, dev.params, scope)
        lines.append(
            " ".join(
                [
                    self._unique(name if name[:1].upper() == "X" else "X" + name),
                    *nets,
                    dev.model or "",
                    *(f"{k}={_fmt_param(v)}" for k, v in params.items()),
                ]
            )
        )

    def _kept_instance(
        self,
        name: str,
        nets: list[str],
        dev: Device,
        child: Netlist,
        where: str,
        lines: list[str],
    ) -> None:
        if dev.params:
            self.warn(
                f"{where}{dev.name}: parameters {', '.join(dev.params)} of the kept subcircuit "
                f"{child.name} are not passed; its body uses the defaults"
            )
        lines.append(
            " ".join(
                [self._unique(name if name[:1].upper() == "X" else "X" + name), *nets, child.name]
            )
        )

    def _passthrough(
        self,
        name: str,
        dev: Device,
        nets: list[str],
        scope: Mapping[str, ParamValue],
        mult: float,
        where: str,
        lines: list[str],
    ) -> None:
        if dev.kind in "XMDQJ" or dev.model:
            self.warn(
                f"{where}{dev.name}: model {dev.model!r} is not a primitive of the {self.pdk} "
                "device cards nor a subcircuit of the file; kept as written"
            )
        if mult != 1:
            self.warn(f"{where}{dev.name}: multiplier {_fmt_number(mult)} of its instance dropped")
        params = self._eval_params(name, dev.params, scope)
        parts = [self._unique(name), *nets]
        if dev.model:
            parts.append(dev.model)
        if "value" in params:
            parts.append(_fmt_param(params.pop("value")))
        parts.extend(f"{k}={_fmt_param(v)}" for k, v in params.items())
        lines.append(" ".join(parts))

    # ------------------------------------------------------------ the card

    def _card(
        self,
        name: str,
        dev: Device,
        nets: list[str],
        found: _Prim,
        scope: Mapping[str, ParamValue],
        mult: float,
        where: str,
    ) -> str:
        spec, prim = found.spec, found.prim
        who = f"{where}{dev.name}"
        roles = spec.terminals
        if dev.kind != "X" and spec.spice_terminals is not None:
            roles = spec.spice_terminals
        if len(nets) > len(roles):
            self.warn(f"{who}: {len(nets) - len(roles)} extra terminal(s) dropped")
        by_role = dict(zip(roles, nets, strict=False))
        card_nets: list[str] = []
        for role in spec.terminals:
            net = by_role.get(role) or spec.terminal_defaults.get(role)
            if net is None:
                self.warn(f"{who}: no net for terminal {role!r}; written as 0")
                net = "0"
            elif role not in by_role:
                self.warn(f"{who}: terminal {role!r} not connected; tied to {net}")
            card_nets.append(net)

        values = self._eval_params(who, dev.params, scope)
        drop = {d.lower() for d in prim.drop_params} if prim else set()
        out: dict[str, ParamValue] = {}
        mname = spec.multiplier
        for key, val in values.items():
            if key in drop:
                continue
            target = spec.param_aliases.get(key, key)
            if target not in spec.params:
                self.warn(f"{who}: parameter {key!r} has no meaning on {found.model}; dropped")
                continue
            if target in out:
                if target == mname and isinstance(val, float) and isinstance(out[target], float):
                    out[target] = float(out[target]) * val
                else:
                    self.warn(f"{who}: parameter {target!r} given twice; the last one is used")
                    out[target] = val
            else:
                out[target] = val
        # lengths to metres
        for lp in spec.length_params:
            lval = out.get(lp)
            if isinstance(lval, float):
                if prim is not None and prim.length_unit != 1.0:
                    out[lp] = lval * prim.length_unit
                elif prim is None and spec.plain_length_unit != 1.0 and abs(lval) >= 1e-3:
                    out[lp] = lval * spec.plain_length_unit
        # total versus per-finger width
        src_total = spec.w_total if prim is None or prim.w_total is None else prim.w_total
        if src_total != spec.w_total and "w" in out:
            fingers: ParamValue | None = out.get(
                spec.fingers or "", spec.params.get(spec.fingers or "", 1)
            )
            w = out["w"]
            if isinstance(w, float) and isinstance(fingers, int | float) and fingers:
                out["w"] = w * fingers if spec.w_total else w / fingers
            else:
                self.warn(f"{who}: width not converted between per-finger and total")
        # instance multiplier
        if mult != 1:
            if mname and mname in spec.params:
                dflt = spec.params[mname]
                base = out.get(mname, dflt if dflt is not None else 1)
                out[mname] = float(base) * mult if isinstance(base, int | float) else base
            else:
                self.warn(f"{who}: multiplier {_fmt_number(mult)} dropped (the card has none)")
        parts = [self._unique(name if name[:1].upper() == spec.card.upper() else spec.card + name)]
        parts.extend(card_nets)
        parts.append(found.model)
        for key, default in spec.params.items():
            cur: ParamValue | None = out.get(key, default)
            if cur is None:
                self.warn(f"{who}: required parameter {key!r} is missing")
                continue
            if isinstance(cur, float | int) and key in spec.length_params:
                text = f"{_fmt_number(float(cur) / spec.length_unit)}{spec.length_suffix}"
            else:
                text = _fmt_param(cur)
            parts.append(f"{key}={text}")
        return " ".join(parts)


# ---------------------------------------------------------------- entry point


def _ports_comments(ports: Iterable[str], dirs: Mapping[str, str]) -> list[str]:
    return [f"*.{dirs.get(p, 'iopin')} {p}" for p in ports]


def _pick_top(root: Netlist, wanted: str | None) -> tuple[Netlist | None, str | None]:
    """The top subcircuit and, when the choice was a guess, a warning saying so.

    Without `wanted`: the subcircuits nothing calls; of those, ones that instantiate other
    subcircuits of the file come first (a generator's primitive wrappers are called by nobody
    but are leaves); the last one is taken."""
    if wanted:
        found = root.find_subckt(wanted)
        if found is None:
            names = ", ".join(s.name for s in root.subckts) or "none"
            raise ConvertError(f"top subcircuit {wanted!r} not found; the file has: {names}")
        return found, None
    if not root.subckts:
        return None, None
    defined = {s.name.lower() for s in root.subckts}
    called = {(d.model or "").lower() for s in root.subckts for d in s.devices if d.kind == "X"}
    called |= {(d.model or "").lower() for d in root.devices if d.kind == "X"}
    free = [s for s in root.subckts if s.name.lower() not in called] or root.subckts[-1:]
    hier = [s for s in free if any((d.model or "").lower() in defined for d in s.devices)]
    chosen = (hier or free)[-1]
    many = len(hier) > 1 or (not hier and len(free) > 1)
    why = f"several top-level subcircuits; converting {chosen.name!r} (use top=)"
    return chosen, why if many else None


def convert_netlist(
    text: str,
    *,
    cards: list[DeviceCardSpec],
    pdk: str,
    dialect: NetlistDialect | None = None,
    top: str | None = None,
    keep: Iterable[str] = (),
    source: str = "",
) -> ConvertResult:
    """Flatten `text` down to the PDK's primitive devices (see the module docstring).

    `cards` are the PDK's device cards. `keep` lists subcircuits that stay as hierarchy (each is
    converted inside, instances of it stay instances). Raises `ConvertError` for an unknown top
    or a netlist without a single primitive device.
    """
    if not cards:
        raise ConvertError(f"PDK {pdk} declares no device cards (`device_cards` in its descriptor)")
    root = parse_spice(text)
    conv = _Converter(root, cards, dialect, pdk, port_directions(text))
    top_sub, guess = _pick_top(root, top)
    if guess:
        conv.warn(guess)
    if top_sub is None:
        name, ports = header_ports(text)
        top_sub = Netlist(name=top or name or "top", ports=ports, devices=list(root.devices))
        if not top_sub.devices:
            raise ConvertError("the netlist has no subcircuit and no devices")
        conv.warn(f"no .subckt in the netlist: the devices became subcircuit {top_sub.name!r}")

    keep_names = []
    for name in keep:
        sub = conv.subckts.get(name.lower())
        if sub is None:
            conv.warn(f"keep: no subcircuit {name!r} in the netlist; ignored")
        elif sub is top_sub:
            continue
        else:
            keep_names.append(sub.name)
            conv.keep.add(sub.name.lower())

    patterns = dialect.ignored_directives() if dialect else ()
    ignored = [re.compile(p, re.IGNORECASE) for p in patterns]
    for line in root.extra:
        body = line.strip()
        if body.lower().startswith(".param") or any(p.match(body) for p in ignored):
            continue
        conv.warn(f"directive dropped: {body[:60]}")

    def emit(sub: Netlist, dirs: Mapping[str, str]) -> list[str]:
        conv.used.clear()
        scope: dict[str, ParamValue] = dict(conv.globals)
        for key, default in sub.params.items():
            try:
                scope[key.lower()] = evaluate(default, scope)
            except ExprError as exc:
                conv.warn(f"{sub.name}: parameter {key} not evaluated ({exc})")
        body: list[str] = []
        conv.expand(sub, None, {}, scope, 1.0, (sub.name.lower(),), body)
        out = [f".subckt {sub.name} {' '.join(sub.ports)}".rstrip()]
        out.extend(_ports_comments(sub.ports, dirs))
        out.extend(body)
        out.append(".ends")
        return out

    dirs_all = conv.directions
    body_lines: list[str] = []
    kept_lines: list[str] = []
    for name in keep_names:
        sub = conv.subckts[name.lower()]
        if conv.has_primitive(sub):
            kept_lines += emit(sub, dirs_all.get(name.lower(), {}))
        else:
            conv.warn(f"keep: {name} has no primitive device; copied unconverted")
            conv.opaque_instances.add(name)
    body_lines += emit(top_sub, dirs_all.get(top_sub.name.lower(), {}))

    # subcircuits copied as they are (no primitive inside) and what they call
    verbatim: list[str] = []
    pending = [n for n in conv.opaque_instances]
    done: set[str] = set()
    while pending:
        n = pending.pop(0)
        if n.lower() in done or n.lower() not in conv.subckts:
            continue
        done.add(n.lower())
        sub = conv.subckts[n.lower()]
        verbatim += write_spice(Netlist(subckts=[sub])).splitlines()
        pending += [d.model for d in sub.devices if d.kind == "X" and d.model]
    if conv.primitives == 0:
        raise ConvertError(
            f"no primitive device of PDK {pdk} found; nothing to convert "
            f"(device cards: {', '.join(c.models for c in cards)})"
        )
    for name in sorted(done):
        conv.warn(f"subcircuit {conv.subckts[name].name} copied unconverted (no primitive device)")
    header = f"* standard SPICE by aicdo netlist converter ({pdk}"
    header += f", dialect {dialect.name})" if dialect else ")"
    if source:
        header += f"; source {source}"
    lines = [header, *verbatim, *kept_lines, *body_lines]
    return ConvertResult(
        text="\n".join(lines) + "\n",
        top=top_sub.name,
        pdk=pdk,
        dialect=dialect.name if dialect else None,
        warnings=conv.warnings,
        primitives=conv.primitives,
        inlined=conv.inlined,
        kept=keep_names,
        verbatim=[conv.subckts[n].name for n in sorted(done)],
        ports=list(top_sub.ports),
    )


def standardize(
    text: str,
    *,
    pdk: str | None = None,
    dialect: NetlistDialect | str | None = None,
    top: str | None = None,
    keep: Iterable[str] = (),
    source: str = "",
) -> ConvertResult:
    """`convert_netlist` with the PDK and the dialect found when not given.

    `dialect`: an object, a registered name, "none" (a plain netlist) or None (recognise it from
    the text). The PDK is the one the device models of the netlist name
    (`pdks.names.detect_pdk`, else the dialect's hint), else `pdk`; a different `pdk` is
    reported as a warning; with none of them it is an error.
    """
    from aicdo.pdks.model import load_pdk
    from aicdo.pdks.names import canonical_pdk, detect_pdk

    if isinstance(dialect, str):
        dia = None if dialect.lower() == "none" else get_dialect(dialect)
    else:
        dia = dialect if dialect is not None else detect_dialect(text)
    given = canonical_pdk(pdk)
    found = detect_pdk(text) or (dia.pdk_hint(text) if dia else None)
    name = found or given
    if not name:
        raise ConvertError(
            "cannot tell the PDK from the device models; give pdk= (the PDK whose device cards "
            "the converted netlist is written in)"
        )
    note = (
        f"warning: the device models of the netlist belong to {found}, not {given}; "
        f"converted for {found}"
        if found and given and found.lower() != given.lower()
        else None
    )
    try:
        desc = load_pdk(name)
    except FileNotFoundError as exc:
        raise ConvertError(str(exc)) from None
    res = convert_netlist(
        text, cards=desc.device_cards, pdk=desc.name, dialect=dia, top=top, keep=keep, source=source
    )
    if note:
        res.warnings.insert(0, note)
    return res


def _logical_blocks(text: str) -> list[list[str]]:
    """The lines of `text`, a `+` continuation line kept with the line it continues."""
    blocks: list[list[str]] = []
    for line in text.splitlines():
        if blocks and line.lstrip().startswith("+"):
            blocks[-1].append(line)
        else:
            blocks.append([line])
    return blocks


def _block_words(block: list[str]) -> list[str]:
    return " ".join(b.strip().lstrip("+") if k else b.strip() for k, b in enumerate(block)).split()


def _card_of(words: list[str], cards: list[DeviceCardSpec]) -> DeviceCardSpec | None:
    """The device card whose model the (card) line `words` is written with."""
    pos = [t for t in words[1:] if "=" not in t]
    if not pos:
        return None
    return next((c for c in cards if re.fullmatch(c.models, pos[-1], re.IGNORECASE)), None)


def _number(text: str) -> float | None:
    val = parse_value(text)
    return None if isinstance(val, bool) or not isinstance(val, int | float) else float(val)


def _fold_multiplier(words: list[str], spec: DeviceCardSpec) -> list[str]:
    """`words` with the card's own multiplier (sky130 `mult`, and its alias `m`) written as `m`
    alone, the one multiplier KLayout's reader applies and Netgen counts as a device multiple
    (it deletes `mult`). Only when the product is not 1 and every value is a plain number."""
    key = (spec.multiplier or "m").lower()
    if key == "m":
        return words
    names = {key} | {a.lower() for a, t in spec.param_aliases.items() if t.lower() == key}
    total = 1.0
    first = -1
    for i, tok in enumerate(words):
        name, eq, val = tok.partition("=")
        if eq and name.lower() in names:
            num = _number(val)
            if num is None:
                return words
            total *= num
            first = first if first >= 0 else i
    if first < 0 or total == 1.0:
        return words
    text = f"m={round(total)}" if abs(total - round(total)) < 1e-9 else f"m={_fmt_number(total)}"
    out: list[str] = []
    for i, tok in enumerate(words):
        if "=" in tok and tok.partition("=")[0].lower() in names:
            if i == first:
                out.append(text)
        else:
            out.append(tok)
    return out


def _si_lengths(words: list[str], spec: DeviceCardSpec) -> list[str]:
    """`words` with a length written as a bare number in the PDK's plain unit (sky130: `w=4` is
    4 um, `plain_length_unit`) spelled in SI (`w=4u`): a SPICE reader takes a bare number as
    metres, so KLayout would compare 4 m against the layout's 4 um. Other values are kept."""
    out = []
    for tok in words:
        name, eq, val = tok.partition("=")
        num = _number(val) if eq and name.lower() in spec.length_params else None
        if (
            num is not None
            and spec.plain_length_unit != 1.0
            and abs(num) >= 1e-3
            and not re.search(r"[a-z]", val, re.IGNORECASE)
        ):
            tok = f"{name}={_fmt_number(num * spec.plain_length_unit / 1e-6)}u"
        out.append(tok)
    return out


def to_lvs_cards(text: str, cards: list[DeviceCardSpec]) -> tuple[str, int]:
    """Rewrite the PDK devices written as X calls (the standard form) to the card letter an LVS
    reader wants (`DeviceCardSpec.lvs_card`, e.g. `M`); other lines are kept as they are.
    Bare-number lengths of a PDK that writes them in micrometres become SI (`w=4` -> `w=4u`).
    A device whose card names another multiplier than `m` (sky130 `mult`) gets it written as `m`
    (KLayout's reader applies only `m`; `apply_call_multipliers` has folded it already when it
    flattened, so it is never counted twice). Returns (text, number of devices rewritten)."""
    lvs = [c for c in cards if c.lvs_card]
    if not lvs:
        return text, 0
    letters = {c.lvs_card.upper() for c in lvs if c.lvs_card}
    out: list[str] = []
    count = 0
    for block in _logical_blocks(text):
        words = _block_words(block)
        spec = _card_of(words, lvs) if words else None
        if spec is not None and spec.lvs_card:
            head = words[0][0].upper()
            if head == "X":
                rest = _fold_multiplier(_si_lengths(words[1:], spec), spec)
                new = [spec.lvs_card + words[0][1:], *rest]
                out.append(" ".join(new))
                count += 1
                continue
            if head in letters:  # already a plain card: only the multiplier is read wrong
                folded = _fold_multiplier(_si_lengths(words[1:], spec), spec)
                if folded != words[1:]:
                    out.append(" ".join([words[0], *folded]))
                    count += 1
                    continue
        out.extend(block)
    return "\n".join(out) + ("\n" if text.endswith("\n") else ""), count


def _length_text(token: str, spec: DeviceCardSpec) -> str | None:
    """A length of a PDK whose tools write plain micrometres (`plain_length_unit`, sky130
    `w=2.5`) in that form: the extractor's `w=2.5` is 2.5 for Netgen while `2.5u` is 2.5e-6, so
    the reference's SI spelling (`2.5u`, `500n`, `2.5e-06`) becomes plain. A bare number is
    already plain. A PDK whose tools write SI lengths reads any spelling alike: None (leave)."""
    name, _, val = token.partition("=")
    num = _number(val)
    if num is None or spec.plain_length_unit == 1.0:
        return None
    if abs(num) >= 1e-3 and not re.search(r"[a-z]", val, re.IGNORECASE):
        return None
    return f"{name}={_fmt_number(num / spec.plain_length_unit)}{spec.length_suffix}"


def to_pdk_form(text: str, cards: list[DeviceCardSpec]) -> tuple[str, int]:
    """The reference `text` with its PDK devices written the way the PDK's own tools write them,
    for an LVS reader that compares what the extractor wrote against it (Netgen): the X call
    (`from_lvs_cards`), `w` / `l` as plain micrometres where the PDK's extraction writes them so
    (`plain_length_unit`: sky130 `w=2`; IHP writes SI lengths, any spelling of which reads the
    same) and the card's own multiplier written as `m`. Lines in that form are kept byte for
    byte, so a reference already in the PDK's form comes back unchanged. Returns (text,
    devices changed)."""
    cards = [c for c in cards if c.models]
    if not cards:
        return text, 0
    out: list[str] = []
    count = 0
    for block in _logical_blocks(text):
        words = _block_words(block)
        spec = _card_of(words, cards) if words else None
        letter = words[0][0].upper() if words else ""
        if spec is None or letter not in {spec.card.upper(), (spec.lvs_card or "").upper()}:
            out.extend(block)
            continue
        name = words[0]
        if letter != spec.card.upper():
            nets = [t for t in words[1:] if "=" not in t][:-1]
            if len(nets) != len(spec.terminals):  # e.g. a two-terminal R card of a 3-pin X model
                out.extend(block)
                continue
            name = spec.card + words[0].replace("$", "_")
        toks = words[1:]
        for i, tok in enumerate(toks):
            if "=" in tok and tok.partition("=")[0].lower() in spec.length_params:
                new = _length_text(tok, spec)
                if new is not None:
                    toks[i] = new
        toks = _fold_multiplier(toks, spec)
        new_words = [name, *toks]
        if new_words != words:
            out.append(" ".join(new_words))
            count += 1
        else:
            out.extend(block)
    return "\n".join(out) + ("\n" if text.endswith("\n") else ""), count


def from_lvs_cards(text: str, cards: list[DeviceCardSpec]) -> tuple[str, int]:
    """The inverse of `to_lvs_cards`: devices an extractor wrote as plain cards (`M$1 d g s b
    sg13_lv_nmos L=... W=...`) become the X calls the PDK's simulator models need (`XM_1 ...`).
    Other lines are kept as they are. Returns (text, number of devices rewritten)."""
    pats = [(re.compile(c.models, re.IGNORECASE), c.lvs_card.upper()) for c in cards if c.lvs_card]
    if not pats:
        return text, 0
    out: list[str] = []
    count = 0
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        block = [lines[i]]
        while i + 1 < len(lines) and lines[i + 1].lstrip().startswith("+"):
            i += 1
            block.append(lines[i])
        i += 1
        words = " ".join(
            b.strip().lstrip("+") if k else b.strip() for k, b in enumerate(block)
        ).split()
        if words and words[0][0].upper() in {letter for _, letter in pats}:
            pos = [t for t in words[1:] if "=" not in t]
            if pos and any(
                pat.fullmatch(pos[-1]) and words[0][0].upper() == letter for pat, letter in pats
            ):
                name = "X" + words[0].replace("$", "_")
                out.append(" ".join([name, *words[1:]]))
                count += 1
                continue
        out.extend(block)
    return "\n".join(out) + ("\n" if text.endswith("\n") else ""), count


_SUBCKT_BLOCK_LINE = re.compile(r"^\s*\.(subckt|ends)\b", re.IGNORECASE)


def apply_call_multipliers(
    text: str,
    top: str,
    cards: list[DeviceCardSpec],
    device_models: Iterable[str] = (),
) -> tuple[str, list[MultipliedCall]]:
    """The reference `text` with the multiplier `m` of the calls under `top` applied to the devices.

    An LVS reader that reads a hierarchical reference (KLayout's) ignores the `m` written on a
    subcircuit call, so a layout with the right number of devices does not match and one with too
    few does. When a call reachable from `top` has an effective `m` above 1, the hierarchy under
    `top` is flattened with `m` multiplied into the devices (`ir.flatten.flatten`), through every
    nesting level, a block that applies its call's `m` itself (`m=m`) counted once. The text
    outside the subcircuits (title, `.include`, `.global`) is kept. A device whose PDK card names
    another multiplier than `m` (sky130 `mult`) has it folded into `m`, the only one the reader
    applies, so it is counted once.

    `cards` and `device_models` say which X calls are devices (their `m` is their own); any other
    undefined model is an abstract block. Returns (text, the calls with `m` above 1); a reference
    without such a call comes back as it is. Raises `FlattenError` when an `m` cannot be applied
    (not a positive integer, a block the reference does not define, a recursive hierarchy).
    """
    subs = library(text)
    if top.lower() not in subs:
        return text, []
    pats = [re.compile(c.models, re.IGNORECASE) for c in cards]
    known = {m.lower() for m in device_models}

    def is_device(model: str) -> bool:
        return model.lower() in known or any(p.fullmatch(model) for p in pats)

    calls = multiplied_calls(subs, top, is_device)
    if not calls:
        return text, []
    undefined = [c for c in calls if not c.defined]
    if undefined:
        raise FlattenError(
            "; ".join(
                f"{c.path}: m={c.m} on the call of {c.block}, which the reference does not "
                "define (the devices m stands for are unknown)"
                for c in undefined
            )
        )
    flat = flatten(subs, top)
    for d in flat.devices:
        card = next((c for c in cards if d.model and re.fullmatch(c.models, d.model, re.I)), None)
        key = (card.multiplier or "m").lower() if card else "m"
        if key == "m":
            continue
        k = next((k for k in d.params if k.lower() == key), None)
        own = d.params.get(k) if k else None
        if k is None or isinstance(own, bool) or not isinstance(own, int | float):
            continue
        mk = next((k2 for k2 in d.params if k2.lower() == "m"), "m")
        m_now = d.params.get(mk, 1)
        if isinstance(m_now, bool) or not isinstance(m_now, int | float):
            continue
        total = m_now * own
        del d.params[k]
        d.params[mk] = round(total) if abs(total - round(total)) < 1e-9 else total
    outside: list[str] = []
    depth = 0
    has_end = False
    for line in text.splitlines():
        m = _SUBCKT_BLOCK_LINE.match(line)
        if m:
            depth += 1 if m.group(1).lower() == "subckt" else -1
            depth = max(depth, 0)
        elif not depth:
            if line.strip().lower() == ".end":
                has_end = True
            else:
                outside.append(line)
    body = write_spice(flat).rstrip("\n")
    return "\n".join([*outside, body, *([".end"] if has_end else [])]) + "\n", calls
