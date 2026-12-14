"""IHP SG13G2 and SKY130A support for the ALIGN backend: PDK resolution and netlist checks.

Both PDKs are forks of ALIGN's `SKY130_PDK` abstraction with the same generator limits (virtual
fin pitch, a 28-fin unit cell, an even finger count); `AlignRules` holds the numbers of each, and
`IHP_RULES` is the default of every function. SKY130A (`pdks/SKY130A/`, fin pitch 210 nm, 150 nm
gates) additionally takes plain-micrometre `w` / `l` numbers (`w=4`) in its netlists, which are
rewritten to metres first (`to_si`).

The PDK is the in-repo fork in `pdks/IHP_SG13G2/` (see its NOTICE). Its `models.sp` accepts the
IHP model names (`sg13_lv_nmos`, ...) natively. The one spelling difference is the finger count:
the PDK expects `nf`, IHP netlists say `ng`, so `ng=` is renamed on SG13G2 device lines.

The PDK's generator has hard limits that ALIGN reports only as bare assertion failures. They are
checked here first so the user gets an actionable message:

* `w` must be a multiple of 260 nm (the virtual fin pitch);
* `w` is at most 12 fins (3.12 um) per device, since the 28-fin unit cell needs 8 dummy fins per
  side; use `m` or `nf` for more width;
* `nf` must be set and even (each unit cell holds two fingers).

`quantize_netlist` (opt-in: ``options.quantize=true``) rewrites a netlist so it passes those checks:
it keeps the total width `w * nf * m` as close as the rules allow and reports each change.

The drawn gate length is fixed at 130 nm whatever `l` says; that is reported as a warning.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aicdo.ir.netlist import device_table, parse_spice, parse_value, patch_device

BUNDLED_PDK = Path(__file__).resolve().parent / "pdks" / "IHP_SG13G2"
BUNDLED_SKY130 = Path(__file__).resolve().parent / "pdks" / "SKY130A"
#: Fin pitch of the PDK abstraction: the quantum of the transistor width, in nm.
W_QUANTUM_NM = 260
#: Largest fin count the 28-fin unit cell supports (28 - 2 * 8 dummy fins).
MAX_FINS = 12
#: Gate length the generator draws, in nm.
DRAWN_L_NM = 130

_SETTING = "ihp_pdk_dir"
_MODEL_RE = re.compile(r"sg13_(?:lv|hv)_[np]mos", re.I)
_NG_RE = re.compile(r"(?<![\w.])ng(\s*=)", re.I)


@dataclass(frozen=True)
class AlignRules:
    """Limits of one ALIGN PDK fork and how its netlists are spelled."""

    key: str
    label: str
    model_re: re.Pattern[str]
    w_quantum_nm: int
    max_fins: int
    drawn_l_nm: int
    bundled: Path
    setting: str
    rename_ng: bool  # the netlist says `ng`, the PDK expects `nf`
    um_numbers: bool  # plain numbers in w / l are micrometres
    #: the PDK's LVS reads `w` as the total width (w_finger * nf), not per finger like ALIGN
    #: (IHP: the KLayout deck's MOS extraction and schematic reader; sky130: the deck copies the
    #: schematic card's W as it is and ignores nf)
    lvs_w_total: bool = True
    min_fins: int = 2
    #: the PDK's own netlists give `w` as the total width, so ALIGN's input gets `w / nf`
    #: (IHP: confirmed by its PCells and LVS deck; sky130: not established, left as it is)
    netlist_w_total: bool = False
    #: sheet resistance (ohm/square) of the PDK's resistors by model: ALIGN's resistor generator
    #: sizes a resistor from `R` only, so `w` / `l` are turned into `R = rsh * l / w`
    res_sheet: dict[str, float] = field(default_factory=dict)
    #: capacitor models whose `w` / `l` (the plate size) the generator reads; their minimum side
    cap_models: frozenset[str] = frozenset()
    cap_min_nm: float = 0.0


IHP_RULES = AlignRules(
    "ihp-sg13g2", "IHP SG13G2", _MODEL_RE, W_QUANTUM_NM, MAX_FINS, DRAWN_L_NM, BUNDLED_PDK,
    _SETTING, True, False, netlist_w_total=True,
    # typical corner of the IHP ngspice models (cornerRES.lib: rsh_rsil / rsh_rppd / rsh_rhigh);
    # MIM.a: the smallest MIM plate side is 1.14 um
    res_sheet={"rsil": 7.0, "rppd": 260.0, "rhigh": 1360.0},
    cap_models=frozenset({"cap_cmim"}), cap_min_nm=1140.0,
)  # fmt: skip
SKY130_RULES = AlignRules(
    "sky130A", "SKY130A", re.compile(r"sky130_fd_pr__[np]fet_01v8", re.I), 210, MAX_FINS, 150,
    BUNDLED_SKY130, "sky130_pdk_dir", False, True,
)  # fmt: skip
_VALUE_RE = re.compile(r"(?<![\w.])([wl])(\s*=\s*)([-+0-9.eE]+[a-zA-Z]*)(?![\w.])", re.I)


class IhpPdkError(ValueError):
    """The netlist cannot be generated on the IHP PDK, or the PDK dir is unusable."""


def is_ihp_name(name: str | None) -> bool:
    """True for `ihp-sg13g2` and spellings of it (`IHP_SG13G2`, `ihpsg13g2`)."""
    return bool(name) and re.sub(r"[^a-z0-9]", "", str(name).lower()) in {"ihpsg13g2", "sg13g2"}


def is_sky130_name(name: str | None) -> bool:
    """True for `sky130A` and spellings of it (`sky130`, `SKY130_PDK`)."""
    return bool(name) and re.sub(r"[^a-z0-9]", "", str(name).lower()) in {
        "sky130a", "sky130", "sky130pdk",
    }  # fmt: skip


def rules_for_name(name: str | None) -> AlignRules | None:
    if is_ihp_name(name):
        return IHP_RULES
    if is_sky130_name(name):
        return SKY130_RULES
    return None


def rules_for_dir(pdk_dir: Path) -> AlignRules | None:
    """The rules of a PDK dir that declares the IHP or the sky130 device models."""
    models = pdk_dir / "models.sp"
    try:
        text = models.read_text(errors="replace") if models.is_file() else ""
    except OSError:
        return None
    if "sg13_lv_nmos" in text:
        return IHP_RULES
    # the original SKY130_PDK lists sky130 models too; only the in-repo fork is a sky130 profile
    if "sky130_fd_pr__nfet_01v8" in text and pdk_dir.resolve() == BUNDLED_SKY130.resolve():
        return SKY130_RULES
    return None


def is_ihp_pdk_dir(pdk_dir: Path) -> bool:
    """True if an ALIGN PDK dir declares the IHP device models."""
    return rules_for_dir(pdk_dir) is IHP_RULES


def resolve_pdk_dir(settings: dict[str, Any], rules: AlignRules = IHP_RULES) -> Path:
    """The PDK dir: `settings[<rules.setting>]` if given, else the in-repo fork."""
    custom = settings.get(rules.setting)
    path = Path(str(custom)).expanduser() if custom else rules.bundled
    if not (path / "layers.json").is_file():
        origin = f"settings.{rules.setting}" if custom else f"the bundled {rules.label} PDK"
        raise IhpPdkError(f"ALIGN PDK dir from {origin} has no layers.json: {path}")
    return path


def to_si(text: str) -> str:
    """Rewrite plain-micrometre `w=` / `l=` numbers (>= 1e-3) to metres (ALIGN reads SI)."""

    def fix(m: re.Match[str]) -> str:
        try:  # `4`, `0.15` and what write_spice makes of 0.15 (`150m`): micrometres
            v = float(parse_value(m.group(3)))
        except (ValueError, TypeError):
            return m.group(0)
        return m.group(0) if abs(v) < 1e-3 else f"{m.group(1)}{m.group(2)}{v * 1e-6:.6g}"

    out: list[str] = []
    in_device = False
    for line in text.splitlines():
        if line.lstrip()[:1].upper() in {"X", "M"} and "sky130_fd_pr__" in line.lower():
            in_device = True
        elif not line.lstrip().startswith("+"):
            in_device = False
        out.append(_VALUE_RE.sub(fix, line) if in_device else line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def rename_ng(text: str) -> str:
    """Rename `ng=` to `nf=` on SG13G2 device lines (and their `+` continuations)."""
    out: list[str] = []
    in_device = False
    for line in text.splitlines():
        if _MODEL_RE.search(line):
            in_device = True
        elif not line.lstrip().startswith("+"):
            in_device = False
        out.append(_NG_RE.sub(r"nf\1", line) if in_device else line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def _nm(value: Any) -> float | None:
    return float(value) * 1e9 if isinstance(value, int | float) else None


def check_text(text: str, rules: AlignRules = IHP_RULES) -> tuple[list[str], list[str]]:
    """(errors, warnings) for the PDK's devices of a SPICE netlist (w, l in metres)."""
    try:
        netlist = parse_spice(text)
    except Exception:
        return [], []  # not parseable here; let ALIGN report it
    errors: list[str] = []
    warnings: list[str] = []
    for row in device_table(netlist):
        if not (row.model and rules.model_re.fullmatch(row.model)):
            continue
        who = f"{row.name} ({row.model})"
        params = {k.lower(): v for k, v in row.params.items()}
        w = _nm(params.get("w"))
        if w is None:
            errors.append(f"{who}: w is missing or not a number")
        else:
            q = rules.w_quantum_nm
            units = round(w / q)
            if abs(w - units * q) > 0.5:
                lo = max(int(w // q), 1)
                errors.append(
                    f"{who}: w={w:g} nm is not a multiple of {q} nm "
                    f"(nearest valid: {lo * q} or {(lo + 1) * q} nm)"
                )
            elif units > rules.max_fins:
                errors.append(
                    f"{who}: w={w:g} nm is too wide; the {rules.label} ALIGN PDK allows at most "
                    f"{rules.max_fins * q} nm per device (use m or nf for more width)"
                )
            elif units < rules.min_fins:
                errors.append(f"{who}: w={w:g} nm is too narrow (minimum {rules.min_fins * q} nm)")
        nf = params.get("nf", params.get("ng"))
        if not isinstance(nf, int | float) or isinstance(nf, bool) or nf != int(nf) or nf < 2:
            errors.append(
                f"{who}: nf (finger count, also spelled ng) must be an even integer >= 2, "
                f"got {nf!r}"
            )
        elif int(nf) % 2:
            errors.append(f"{who}: nf={int(nf)} must be even (two fingers per unit cell)")
        length = _nm(params.get("l"))
        if length is not None and abs(length - rules.drawn_l_nm) > 0.5:
            warnings.append(
                f"{who}: l={length:g} nm is ignored; the ALIGN {rules.label} PDK always draws "
                f"{rules.drawn_l_nm} nm gates (set 'LVS uses the drawn L' to compare against the "
                "drawn gate)"
            )
    return errors, warnings


#: Prefix of the warnings `quantize_netlist` reports (the render badge keys on it).
ADJUSTED = "widths adjusted: "
_MIN_FINS = 2
_MAX_NF = 64
_MAX_M = 256
#: How much worse than the closest total (as a share of the total) a simpler split may be.
_SLACK = 0.02


def quantize_widths(
    w_nm: float, nf: int, m: int, rules: AlignRules = IHP_RULES
) -> tuple[int, int, int]:
    """(w nm, nf, m) valid on the ALIGN PDK with the total width `w * nf * m` closest to the
    original. Among the results within `_SLACK` of the best total, the one that changes the
    device least wins (nf first, then m, then w), so 8 um becomes 2 x 2.08 um, not 3 x 1.3 um."""
    total = w_nm * nf * m
    cands: list[tuple[float, int, int, int]] = []
    for new_nf in range(2, _MAX_NF + 1, 2):
        for new_m in range(1, _MAX_M + 1):
            ideal = total / (new_nf * new_m * rules.w_quantum_nm)  # fin count that fits best
            for fins in {
                max(_MIN_FINS, min(rules.max_fins, f)) for f in (int(ideal), int(ideal) + 1)
            }:
                new_w = fins * rules.w_quantum_nm
                cands.append((abs(new_w * new_nf * new_m - total), new_w, new_nf, new_m))
    limit = min(c[0] for c in cands) + _SLACK * total
    err, new_w, new_nf, new_m = min(
        (c for c in cands if c[0] <= limit),
        key=lambda c: (abs(c[2] - nf), abs(c[3] - m), c[0], abs(c[1] - w_nm)),
    )
    return new_w, new_nf, new_m


def _um(nm: float) -> str:
    return f"{nm / 1000:.4g}u"


def quantize_netlist(text: str, rules: AlignRules = IHP_RULES) -> tuple[str, list[str]]:
    """Round `w` to a valid multiple and split wide devices through `nf` / `m`.

    SG13G2 devices that already pass the PDK rules are left alone. Returns (text, warnings), one
    ``widths adjusted: ...`` warning per changed device with the old and new total width. Call
    after `rename_ng` (the finger count is `nf`).
    """
    try:
        netlist = parse_spice(text)
    except Exception:
        return text, []
    warnings: list[str] = []
    for row in device_table(netlist):
        if not (row.model and rules.model_re.fullmatch(row.model)):
            continue
        params = {k.lower(): v for k, v in row.params.items()}
        w = _nm(params.get("w"))
        if w is None:
            continue
        nf_raw = params.get("nf", params.get("ng", 1))
        m_raw = params.get("m", 1)
        nf = int(nf_raw) if isinstance(nf_raw, int | float) and nf_raw >= 1 else 1
        m = int(m_raw) if isinstance(m_raw, int | float) and m_raw >= 1 else 1
        fins = w / rules.w_quantum_nm
        ok = (
            abs(fins - round(fins)) * rules.w_quantum_nm <= 0.5
            and _MIN_FINS <= round(fins) <= rules.max_fins
            and nf >= 2
            and nf % 2 == 0
        )
        if ok:
            continue
        new_w, new_nf, new_m = quantize_widths(w, nf, m, rules)
        try:
            text = patch_device(
                text,
                row.name,
                {"params": {"w": new_w * 1e-9, "nf": new_nf, "m": new_m}},
                row.scope or None,
            )
        except (KeyError, ValueError):
            continue
        old_total, new_total = w * nf * m, new_w * new_nf * new_m
        delta = (new_total - old_total) / old_total * 100
        warnings.append(
            f"{ADJUSTED}{row.name} ({row.model}) w={_um(w)} nf={nf} m={m} -> "
            f"w={_um(new_w)} nf={new_nf} m={new_m}; total width {_um(old_total)} -> "
            f"{_um(new_total)} ({delta:+.1f}%)"
        )
    return text, warnings


def finger_widths(text: str, rules: AlignRules = IHP_RULES) -> tuple[str, list[str]]:
    """The PDK netlist's total `w` as ALIGN's per-finger `w` (`w / nf`), for a PDK whose netlists
    give the total width (`rules.netlist_w_total`; the LVS netlist converts back). Call after
    `rename_ng` / `to_si` (`nf`, metres). Returns (text, notes), one note when anything changed."""
    if not rules.netlist_w_total:
        return text, []
    try:
        netlist = parse_spice(text)
    except Exception:
        return text, []
    changed: list[str] = []
    for row in device_table(netlist):
        if not (row.model and rules.model_re.fullmatch(row.model)):
            continue
        params = {k.lower(): v for k, v in row.params.items()}
        w, nf_raw = params.get("w"), params.get("nf", params.get("ng", 1))
        if not isinstance(w, int | float) or not isinstance(nf_raw, int | float) or nf_raw <= 1:
            continue
        try:
            text = patch_device(
                text, row.name, {"params": {"w": float(w) / int(nf_raw)}}, row.scope or None
            )
        except (KeyError, ValueError):
            continue
        changed.append(f"{row.name} {_um(float(w) * 1e9)}/{int(nf_raw)}")
    if not changed:
        return text, []
    return text, [
        f"w is the total width in {rules.label} netlists; ALIGN draws w per finger, so it gets "
        f"w/nf: {', '.join(changed)}"
    ]


_BODY_RE = re.compile(r"^(\s*\S+\s+\S+\s+\S+\s+)(\S+)(\s*)")
_TWO_RE = re.compile(r"^(\s*\S+\s+\S+\s+\S+)")


def _body_rows(text: str, two_pin: set[str]) -> list[Any]:
    """Rows of the two-pin models (resistor, capacitor) that carry a third (body) node."""
    try:
        netlist = parse_spice(text)
    except Exception:
        return []
    return [
        r
        for r in device_table(netlist)
        if r.model and r.model.lower() in two_pin and len(r.terminals) == 3 and r.line
    ]


def two_pin_bodies(text: str, two_pin: set[str]) -> dict[tuple[str, str], str]:
    """(subckt, device) -> body node of every three-terminal device of a two-pin ALIGN model
    (names lower case): IHP `rppd` / `rsil` / `rhigh` carry the substrate as a third node."""
    return {(r.scope.lower(), r.name.lower()): r.terminals[2] for r in _body_rows(text, two_pin)}


def drop_two_pin_bodies(text: str, two_pin: set[str]) -> tuple[str, list[str]]:
    """Give three-terminal devices of a two-pin ALIGN model (IHP resistors with a body node) the
    two pins ALIGN's model declares (it asserts on the third net). One note per device naming the
    dropped node; `restore_bodies` puts the node back into the LVS netlist."""
    lines = text.split("\n")
    notes: list[str] = []
    for r in _body_rows(text, two_pin):
        assert r.line is not None
        m = _BODY_RE.match(lines[r.line - 1])
        if m is None or m[2] != r.terminals[2]:
            continue  # body node not on the card's first line: leave it to ALIGN's message
        lines[r.line - 1] = m[1] + lines[r.line - 1][m.end(2) :].lstrip()
        notes.append(
            f"warning: {r.name} ({r.model}): ALIGN's model has two pins, the body terminal "
            f"{r.terminals[2]} is dropped for ALIGN (the LVS netlist keeps it)"
        )
    return "\n".join(lines), notes


def restore_bodies(text: str, bodies: dict[tuple[str, str], str]) -> str:
    """Put the body nodes `two_pin_bodies` found back on the two-terminal cards of an LVS netlist,
    so the reference describes the real three-terminal device."""
    if not bodies:
        return text
    try:
        rows = device_table(parse_spice(text))
    except Exception:
        return text
    lines = text.split("\n")
    for r in rows:
        body = bodies.get((r.scope.lower(), r.name.lower()))
        if body is None or not r.line or len(r.terminals) != 2:
            continue
        m = _TWO_RE.match(lines[r.line - 1])
        if m:
            lines[r.line - 1] = m[1] + " " + body + lines[r.line - 1][m.end(1) :]
    return "\n".join(lines)


#: Name of the file a run writes next to its netlist: what `prepare_netlist` changed on the
#: resistors / capacitors, for the places that must describe the real devices again.
PASSIVES_FILE = "passives.json"


@dataclass
class PassiveMap:
    """Devices `prepare_netlist` renamed or re-sized for ALIGN: ``(scope, ALIGN name)`` (lower
    case) -> the netlist's own name and parameters (SI values)."""

    real: dict[tuple[str, str], tuple[str, dict[str, Any]]] = field(default_factory=dict)

    def save(self, folder: Path) -> None:
        rows = [
            {"scope": sc, "align": new, "name": name, "params": params}
            for (sc, new), (name, params) in self.real.items()
        ]
        (folder / PASSIVES_FILE).write_text(json.dumps(rows, indent=1))

    @classmethod
    def load(cls, folder: Path) -> PassiveMap:
        try:
            rows = json.loads((folder / PASSIVES_FILE).read_text())
            return cls({(r["scope"], r["align"]): (r["name"], dict(r["params"])) for r in rows})
        except (OSError, ValueError, KeyError, TypeError):
            return cls()

    def names(self) -> dict[str, str]:
        """ALIGN name (upper case) -> the netlist's name, for the renamed devices."""
        return {
            new.upper(): name for (_sc, new), (name, _p) in self.real.items() if name.lower() != new
        }

    def aliases(self) -> dict[str, str]:
        """The netlist's name (upper case) -> ALIGN's, for the renamed devices."""
        return {
            name.upper(): new.upper()
            for (_sc, new), (name, _p) in self.real.items()
            if name.lower() != new
        }

    def original(self, text: str) -> str:
        """`text` (an ALIGN instance / device name, possibly joined: ``X_R0_R1``) with the
        renamed devices spelled as in the netlist."""
        for new, name in self.names().items():
            text = re.sub(
                rf"(?<![A-Za-z0-9]){re.escape(new)}(?![A-Za-z0-9])", name, text, flags=re.I
            )
        return text


def _even_nm(metres: float) -> float:
    """`metres` rounded to the nearest even number of nm (in metres)."""
    return 2 * round(metres * 1e9 / 2) * 1e-9


def _finite(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and abs(v) < float("inf")


def translate_passives(
    text: str, rules: AlignRules, info: PassiveMap | None = None
) -> tuple[str, list[str]]:
    """Give ALIGN's resistor and capacitor generators what they read, one warning per device.

    The fork's resistor generator sizes a resistor from `R` only (`w` / `l` are not read), so an
    IHP ``rppd`` / ``rsil`` / ``rhigh`` of `w`, `l`, `m` becomes ``R = rsh * l / w / m`` (sheet
    resistance `rules.res_sheet`); it draws a mock metal resistor of that value, not the poly
    one. Its capacitor generator reads `w` / `l` (the MIM plate) and no multiplier, so `m > 1`
    becomes ``l * m`` (the same area). `info` records the real values for the LVS reference. A
    device that cannot be translated (no or non-positive `w` / `l`, a non-integer `m`, a MIM
    plate under the minimum) is refused with `IhpPdkError`."""
    if not rules.res_sheet and not rules.cap_models:
        return text, []
    try:
        netlist = parse_spice(text)
    except Exception:
        return text, []
    notes: list[str] = []
    for row in device_table(netlist):
        model = (row.model or "").lower()
        is_res, is_cap = model in rules.res_sheet, model in rules.cap_models
        if not (is_res or is_cap):
            continue
        params: dict[str, Any] = {k.lower(): v for k, v in row.params.items()}
        who = f"{row.name} ({row.model})"
        w_raw, l_raw = params.get("w"), params.get("l")
        m_raw = params.get("m", 1)
        w = float(w_raw) if isinstance(w_raw, int | float) and _finite(w_raw) else 0.0
        length = float(l_raw) if isinstance(l_raw, int | float) and _finite(l_raw) else 0.0
        if not (w > 0 and length > 0):
            raise IhpPdkError(
                f"netlist not valid for the ALIGN {rules.label} PDK: {who} needs w and l "
                f"(positive numbers) to be drawn, got w={w_raw!r} l={l_raw!r}"
            )
        if not (_finite(m_raw) and m_raw >= 1 and abs(m_raw - round(m_raw)) < 1e-9):
            raise IhpPdkError(
                f"netlist not valid for the ALIGN {rules.label} PDK: {who} m={m_raw!r} must be a "
                "positive integer"
            )
        m = round(m_raw)
        orig: dict[str, Any] = {k: params[k] for k in ("w", "l", "m") if k in params}
        if is_res:
            rsh = rules.res_sheet[model]
            r = rsh * length / w / m
            changes: dict[str, Any] = {"r": r, "w": None, "l": None, "m": None}
            notes.append(
                f"warning: {who}: ALIGN's resistor generator sizes a resistor from R only, so "
                f"w={w * 1e6:g}u l={length * 1e6:g}u m={m} became R={r:.6g} ohm ({rsh:g} ohm/sq "
                f"* l / w / m); it draws a mock metal resistor of that value, not the {model} "
                "poly resistor (the LVS netlist keeps the real device)"
            )
        else:
            if min(w, length) * 1e9 < rules.cap_min_nm - 0.5:
                raise IhpPdkError(
                    f"netlist not valid for the ALIGN {rules.label} PDK: {who} w={w * 1e6:g}u "
                    f"l={length * 1e6:g}u is under the minimum plate side "
                    f"{rules.cap_min_nm / 1000:g}u"
                )
            # the generator's 2 nm MIM grid asserts on an odd plate side (`width % 2`): snap each
            # side (after the m fold) to an even number of nm
            new_w, new_l = _even_nm(w), _even_nm(length * m)
            snapped = abs(new_w - w) > 1e-12 or abs(new_l - length * m) > 1e-12
            if m == 1 and not snapped:
                continue
            changes = {"l": new_l, "m": None}
            if abs(new_w - w) > 1e-12:
                changes["w"] = new_w
            if m > 1:
                notes.append(
                    f"warning: {who}: ALIGN's capacitor generator has no multiplier, so m={m} "
                    f"became l={length * m * 1e6:g}u (w={w * 1e6:g}u, the same area as {m} "
                    "capacitors in parallel); the LVS netlist keeps the real device"
                )
            if snapped:
                notes.append(
                    f"warning: {who}: ALIGN's capacitor generator needs an even plate side in nm, "
                    f"so w={w * 1e6:g}u l={length * m * 1e6:g}u became w={new_w * 1e6:g}u "
                    f"l={new_l * 1e6:g}u ({(new_w * new_l / (w * length * m) - 1) * 100:+.3f}% "
                    "area); the LVS netlist keeps the real device"
                )
        try:
            text = patch_device(text, row.name, {"params": changes}, row.scope or None)
        except (KeyError, ValueError):
            notes.pop()
            continue
        if info is not None:
            info.real[(row.scope.lower(), row.name.lower())] = (row.name, orig)
    return text, notes


def _rename_cards(text: str, renames: dict[tuple[str, str], str]) -> str:
    """Swap the first token (the name) of device cards: ``(scope, old name lower)`` -> new name.
    The card keeps its other tokens; the name decides the card letter, so ``XR0`` -> ``R0`` makes
    it a resistor card (which is what ALIGN's reader wants of a resistor model)."""
    if not renames:
        return text
    try:
        rows = device_table(parse_spice(text))
    except Exception:
        return text
    lines = text.split("\n")
    for r in rows:
        new = renames.get((r.scope.lower(), r.name.lower()))
        if new is None or not r.line:
            continue
        m = re.match(r"^(\s*)(\S+)", lines[r.line - 1])
        if m and m[2] == r.name:
            lines[r.line - 1] = m[1] + new + lines[r.line - 1][m.end() :]
    return "\n".join(lines)


def prefix_names(
    text: str, prefixes: dict[str, str], info: PassiveMap | None = None
) -> tuple[str, list[str]]:
    """Rename the devices of ALIGN's resistor / capacitor models whose name does not start with
    the model's prefix (`mapping.model_prefixes`): ALIGN's `Instance` refuses ``XR0`` of a
    resistor model (``R0`` passes). ``XR0`` becomes ``R0`` (the ``X`` dropped), else the prefix
    is put in front; a name already taken stays unique. One note lists the renames; `info`
    records them so the LVS netlist and the placement carry the netlist's names."""
    if not prefixes:
        return text, []
    try:
        netlist = parse_spice(text)
    except Exception:
        return text, []
    rows = device_table(netlist)
    taken: dict[str, set[str]] = {}
    for r in rows:
        taken.setdefault(r.scope.lower(), set()).add(r.name.lower())
    renamed: list[str] = []
    todo: dict[tuple[str, str], str] = {}
    for r in rows:
        prefix = prefixes.get((r.model or "").lower())
        if not prefix or r.name.upper().startswith(prefix):
            continue
        bare = r.name[1:] if r.name[:1].upper() == "X" and r.name[1:2].upper() == prefix else None
        scope = taken[r.scope.lower()]
        cands = (bare, prefix + r.name, f"{prefix}_{r.name}")
        new = next((c for c in cands if c and c.lower() not in scope), None)
        if new is None:
            continue
        todo[(r.scope.lower(), r.name.lower())] = new
        scope.add(new.lower())
        renamed.append(f"{r.name} -> {new}")
        if info is not None:
            sc = r.scope.lower()
            prev = info.real.pop((sc, r.name.lower()), None)
            info.real[(sc, new.lower())] = prev if prev else (r.name, {})
    if not renamed:
        return text, []
    text = _rename_cards(text, todo)
    return text, [
        "ALIGN names resistor / capacitor instances with the prefix of their model (R / C); "
        f"renamed {', '.join(renamed)} for ALIGN (the LVS netlist and the placement keep the "
        "netlist's names)"
    ]


def restore_devices(text: str, info: PassiveMap | None) -> str:
    """Put the netlist's own names and `w` / `l` / `m` back on the resistors and capacitors
    `translate_passives` / `prefix_names` changed, in an LVS netlist built from the ALIGN input:
    the reference describes the real device."""
    if info is None or not info.real:
        return text
    try:
        rows = device_table(parse_spice(text))
    except Exception:
        return text
    todo: dict[tuple[str, str], str] = {}
    for r in rows:
        hit = info.real.get((r.scope.lower(), r.name.lower()))
        if hit is None:
            continue
        name, orig = hit
        if orig:
            have = {k.lower() for k in r.params}
            params: dict[str, Any] = {k: None for k in ("r", "value") if k in have}
            params.update(orig)
            try:
                text = patch_device(text, r.name, {"params": params}, r.scope or None)
            except (KeyError, ValueError):
                continue
        if name != r.name:
            todo[(r.scope.lower(), r.name.lower())] = name
    return _rename_cards(text, todo)


def unsupported_devices(text: str, known: set[str], rules: AlignRules = IHP_RULES) -> list[str]:
    """Devices whose model neither the ALIGN PDK (`known`: its ``models.sp``) nor the netlist
    itself (a ``.subckt`` / ``.model``) defines: ALIGN would stop on them with an assertion."""
    if re.search(r"^\s*\.(?:include|inc|lib)\b", text, re.I | re.M):
        return []  # models may come from files this check cannot see
    try:
        netlist = parse_spice(text)
    except Exception:
        return []
    defined = {m.lower() for m in re.findall(r"^\s*\.(?:subckt|model)\s+(\S+)", text, re.I | re.M)}
    bad: list[str] = []
    for row in device_table(netlist):
        if not row.model or row.kind not in "XRCM":
            continue
        low = row.model.lower()
        if low in known or low in defined or rules.model_re.fullmatch(row.model):
            continue
        bad.append(f"{row.name} ({row.model})")
    return bad


def drop_unsupported_params(
    text: str, allowed: dict[str, set[str]], rules: AlignRules = IHP_RULES
) -> tuple[str, list[str]]:
    """Remove instance parameters ALIGN's model does not accept (it asserts on them).

    `allowed` maps a lower-case model name to the parameter names its ``.model`` line in the PDK's
    ``models.sp`` declares (`mapping.model_params`; for the IHP fork `w l nf m mult stack
    parallel`), so the list lives in the PDK, not here. Non-geometry parameters such as ``mm_ok``
    are dropped. Returns (text, notes): one note naming what was dropped on which device.
    """
    try:
        netlist = parse_spice(text)
    except Exception:
        return text, []
    dropped: list[str] = []
    for row in device_table(netlist):
        ok = allowed.get(row.model.lower()) if row.model else None
        if not (row.model and ok and (rules.model_re.fullmatch(row.model) or row.kind in "XRC")):
            continue
        gone = [k for k in row.params if k.lower() not in ok and k.lower() != "value"]
        if not gone:
            continue
        try:
            text = patch_device(text, row.name, {"params": dict.fromkeys(gone)}, row.scope or None)
        except (KeyError, ValueError):
            continue
        dropped.append(f"{row.name} ({', '.join(sorted(k.lower() for k in gone))})")
    if not dropped:
        return text, []
    return text, [
        f"dropped instance parameters the {rules.label} ALIGN model does not accept: "
        + "; ".join(dropped)
    ]


def prepare_netlist(
    text: str,
    quantize: bool = False,
    rules: AlignRules = IHP_RULES,
    allowed_params: dict[str, set[str]] | None = None,
    two_pin: set[str] | None = None,
    prefixes: dict[str, str] | None = None,
    info: PassiveMap | None = None,
) -> tuple[str, list[str]]:
    """Make a netlist acceptable to the ALIGN PDK. Returns (text, warnings).

    IHP: renames `ng` to `nf`. sky130: rewrites micrometre `w` / `l` to metres. Raises
    `IhpPdkError` listing every rule the netlist breaks; `quantize=True` first fixes widths and
    finger counts (`quantize_netlist`). `allowed_params` (the PDK's `mapping.model_params`) drops
    parameters ALIGN's model rejects, e.g. ``mm_ok``. `two_pin` (`mapping.two_pin_models`) maps
    three-terminal resistors to ALIGN's two-pin model by dropping the body node (one warning per
    device; a device whose model the PDK does not know is refused with a list of them.
    Resistors and capacitors are sized the way the PDK's generators read them
    (`translate_passives`) and renamed to ALIGN's ``R`` / ``C`` prefix when `prefixes`
    (`mapping.model_prefixes`) is given; `info` records what was changed (`PassiveMap`).
    """
    if rules.rename_ng:
        text = rename_ng(text)
    if rules.um_numbers:
        text = to_si(text)
    text, notes = finger_widths(text, rules)
    if two_pin:
        text, bodies = drop_two_pin_bodies(text, two_pin)
        notes = [*notes, *bodies]
    text, sized = translate_passives(text, rules, info)
    notes = [*notes, *sized]
    if prefixes:
        text, named = prefix_names(text, prefixes, info)
        notes = [*notes, *named]
    if allowed_params:
        bad = unsupported_devices(text, set(allowed_params), rules)
        if bad:
            raise IhpPdkError(
                f"netlist not valid for the ALIGN {rules.label} PDK: no device model for "
                f"{', '.join(bad)}; its models are {', '.join(sorted(allowed_params))}"
            )
    if allowed_params:
        text, dropped = drop_unsupported_params(text, allowed_params, rules)
        notes = [*notes, *dropped]
    adjusted: list[str] = []
    if quantize:
        text, adjusted = quantize_netlist(text, rules)
    errors, warnings = check_text(text, rules)
    if errors:
        raise IhpPdkError(
            f"netlist not valid for the ALIGN {rules.label} PDK: "
            + "; ".join(errors)
            + (
                ""
                if quantize
                else ". Turn on 'Snap devices to the grid' (options.quantize=true) to fix the sizes"
            )
        )
    return text, [*notes, *adjusted, *warnings]
