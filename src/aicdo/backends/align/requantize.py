"""Re-quantise primitive groups whose devices got different fin counts (ALIGN IHP / SKY130 forks).

`ihp.quantize_netlist` sizes each MOS on its own, as (w per finger in fins, even nf, m). ALIGN's
topology then groups mirror / pair devices into one primitive (``SCM_*``, ``DP_*``, ``CMB_*``), and
the PDK generator (``gen_param.py``) asserts that every device of a primitive has the same NFIN.
This module repairs such groups after the topology step, as narrowly as possible:

1. For every primitive group (ALIGN's own grouping, read from ``1_topology``) whose devices'
   NFIN differ, find the common fin units ``U`` with ``2 <= U <= max_fins`` such that every
   device's current drawn total ``T = NFIN * NF * M`` (in fins) equals ``U * NF' * M'`` with
   ``NF'`` even and ``>= 2`` and ``M' >= 1``. Each device's drawn total stays exactly the same.
2. When no such ``U`` exists nothing is changed; the run then fails on the upstream assert as
   before (e.g. 18 and 16 fins need ``U = 1``).
3. ``U`` is the one minimising ``sum(|U - NFIN_i|)`` over the group; a tie goes to the larger U.
4. Per device, ``NF'`` is the even divisor of ``T / U`` nearest the device's current NF, with
   ``M' = T / (U * NF')``; a tie goes to the larger ``NF'``.

Groups whose NFIN already agree, and every device outside such a group, are not touched.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aicdo.backends.align import ihp
from aicdo.ir.netlist import device_table, parse_spice, patch_device

#: Largest finger count / multiplier the quantizer itself draws (see `ihp`).
_MAX_NF = 64
_MAX_M = 256
_LOCAL = re.compile(r"m(\d+)$", re.I)


@dataclass(frozen=True)
class Dev:
    """One MOS of a group: its netlist name and current (NFIN, NF, M)."""

    name: str
    nfin: int
    nf: int
    m: int

    @property
    def total(self) -> int:
        return self.nfin * self.nf * self.m


def _nf_for(total_per_unit: int, nf_now: int) -> int | None:
    """Even NF' dividing `total_per_unit` (the NF'*M' product) nearest `nf_now`; tie: larger."""
    cands = [
        nf
        for nf in range(2, min(_MAX_NF, total_per_unit) + 1, 2)
        if total_per_unit % nf == 0 and total_per_unit // nf <= _MAX_M
    ]
    return min(cands, key=lambda nf: (abs(nf - nf_now), -nf)) if cands else None


def choose_group(
    devs: list[Dev], max_fins: int, min_fins: int = 2
) -> list[tuple[int, int, int]] | None:
    """New ``(NFIN, NF', M')`` per device of a group, or None when the group needs no change or
    has no common unit. Rules (documented in the module docstring): every drawn total is kept;
    U minimises ``sum |U - NFIN_i|`` (tie: larger U); NF' is the even divisor of ``T / U``
    nearest the current NF (tie: larger NF')."""
    if len(devs) < 2 or len({d.nfin for d in devs}) == 1:
        return None
    best: tuple[int, int] | None = None  # (cost, -U) minimal
    plan: list[tuple[int, int, int]] = []
    for unit in range(min_fins, max_fins + 1):
        if any(d.total % unit for d in devs):
            continue
        picks = [_nf_for(d.total // unit, d.nf) for d in devs]
        if any(p is None for p in picks):
            continue
        key = (sum(abs(unit - d.nfin) for d in devs), -unit)
        if best is None or key < best:
            best = key
            plan = [
                (unit, int(nf), d.total // unit // int(nf))  # type: ignore[arg-type]
                for d, nf in zip(devs, picks, strict=True)
            ]
    return plan if best is not None else None


def _split_names(rest: str, known: dict[str, str]) -> list[str] | None:
    """`rest` ('XM21_XM9') as a sequence of known device names joined by '_' (upper-case keys)."""
    if not rest:
        return []
    for end in range(len(rest), 0, -1):
        head = rest[:end]
        if head.upper() in known and (end == len(rest) or rest[end] == "_"):
            tail = _split_names(rest[end + 1 :], known) if end < len(rest) else []
            if tail is not None:
                return [known[head.upper()], *tail]
    return None


def _tokens(inst: str, parent: list[str], top: bool, known: dict[str, str]) -> list[str] | None:
    """Device names an instance ``X_<a>_<b>...`` stands for. At the top level the tokens are the
    netlist's device names; inside a hierarchy module they are ``M<k>``, the k-th (0-based)
    device of the parent group."""
    body = inst[2:] if inst.upper().startswith("X_") else inst
    if top:
        return _split_names(body, known)
    out: list[str] = []
    for tok in body.split("_"):
        hit = _LOCAL.match(tok)
        if not hit or int(hit.group(1)) >= len(parent):
            return None
        out.append(parent[int(hit.group(1))])
    return out


def primitive_groups(
    workdir: Path, top: str, names: dict[str, str]
) -> list[tuple[str, list[str], list[tuple[float, int, int]]]]:
    """``(primitive name, [device names in element order], [(W m, NF, M) per element])`` of every
    leaf primitive of ALIGN's topology result (``1_topology``). `names` maps upper-case device
    names to the netlist's."""
    topo = workdir / "1_topology"
    vfile = next(
        (
            p
            for p in topo.glob("*.verilog.json")
            if p.stem[: -len(".verilog")].lower() == top.lower()
        ),
        None,
    )
    lib_file = topo / "__primitives_library__.json"
    if vfile is None or not lib_file.is_file():
        return []
    modules = {
        str(m["name"]).upper(): m for m in json.loads(vfile.read_text()).get("modules") or []
    }
    leaves = {
        str(e["name"]).upper(): e for e in json.loads(lib_file.read_text()) if e.get("elements")
    }
    out: list[tuple[str, list[str], list[tuple[float, int, int]]]] = []

    def walk(mod: str, devices: list[str], is_top: bool) -> None:
        for inst in modules[mod].get("instances") or []:
            tmpl = str(inst["abstract_template_name"]).upper()
            devs = _tokens(str(inst["instance_name"]), devices, is_top, names)
            if devs is None:
                continue
            if tmpl in modules:
                walk(tmpl, devs, False)
            elif tmpl in leaves and len(leaves[tmpl]["elements"]) == len(devs):
                els = []
                for e in leaves[tmpl]["elements"]:
                    p = e.get("parameters") or {}
                    try:
                        els.append((float(p["W"]), int(float(p["NF"])), int(float(p["M"]))))
                    except (KeyError, TypeError, ValueError):
                        els.append((0.0, 0, 0))
                out.append((str(leaves[tmpl]["name"]), devs, els))

    if top.upper() in modules:
        walk(top.upper(), [], True)
    return out


def _um(nm: float) -> str:
    return f"{nm / 1000:.4g}u"


def requantize_groups(
    text: str, workdir: Path, top: str, rules: ihp.AlignRules
) -> tuple[str, list[str]]:
    """Re-quantise the primitive groups of ALIGN's topology result (`workdir/1_topology`) whose
    NFIN differ, in the netlist `text` ALIGN got. Returns ``(text, messages)``; the text is
    byte-identical when nothing changes. See the module docstring for the rules."""
    try:
        rows = device_table(parse_spice(text))
    except Exception:
        return text, []
    q = rules.w_quantum_nm
    info: dict[str, tuple[str, str, dict[str, Any]]] = {}
    for row in rows:
        if row.model and rules.model_re.fullmatch(row.model):
            params = {k.lower(): v for k, v in row.params.items()}
            info[row.name.upper()] = (row.name, row.scope or "", params)
    names = {k: v[0] for k, v in info.items()}
    msgs: list[str] = []
    for prim, devnames, els in primitive_groups(workdir, top, names):
        devs: list[Dev] = []
        for n in devnames:
            if n.upper() not in info:
                break
            params = info[n.upper()][2]
            w = params.get("w")
            if not isinstance(w, int | float):
                break
            nf_raw, m_raw = params.get("nf", 1), params.get("m", 1)
            if not (isinstance(nf_raw, int | float) and isinstance(m_raw, int | float)):
                break
            fins = float(w) * 1e9 / q
            if abs(fins - round(fins)) * q > 0.5:
                break
            devs.append(Dev(n, round(fins), int(nf_raw), int(m_raw)))
        else:
            # ALIGN's element sizes must be the netlist's: otherwise the mapping is not trusted
            if any(
                abs(ew * 1e9 - d.nfin * q) > 0.5 or (enf, em) != (d.nf, d.m)
                for d, (ew, enf, em) in zip(devs, els, strict=True)
            ):
                continue
            plan = choose_group(devs, rules.max_fins, rules.min_fins)
            if plan is None:
                continue
            kind = prim.split("_")[0]
            for d, (unit, nf, m) in zip(devs, plan, strict=True):
                if (unit, nf, m) == (d.nfin, d.nf, d.m):
                    continue
                try:
                    text = patch_device(
                        text,
                        d.name,
                        {"params": {"w": unit * q * 1e-9, "nf": nf, "m": m}},
                        info[d.name.upper()][1] or None,
                    )
                except (KeyError, ValueError):
                    continue
                msgs.append(
                    f"{ihp.ADJUSTED}{kind} group re-quantised: {d.name} w={_um(d.nfin * q)} "
                    f"nf={d.nf} m={d.m} -> w={_um(unit * q)} nf={nf} m={m} "
                    f"(total {_um(d.total * q)} unchanged)"
                )
    return text, msgs
