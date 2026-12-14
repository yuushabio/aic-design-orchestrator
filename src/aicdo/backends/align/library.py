"""ALIGN's device library: its primitives as the cells of a `DeviceLibrary`.

ALIGN's topology stage writes the primitive instances of the top subcircuit with their nets
(``1_topology/<TOP>.verilog.json``) and the primitive subcircuits with their member transistors
(``__primitives_library__.json``); the primitive stage writes one concrete cell per primitive
(``2_primitives/<name>.json`` terminals and bounding box, ``<name>.gds.json`` shapes, units nm).
This module only *describes* them to the generic `DeviceLibraryBuilder`
(`aicdo.ir.devicelib_builder`), which writes the files.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from aicdo.backends.align.ihp import AlignRules, PassiveMap, restore_bodies, restore_devices
from aicdo.ir.devicelib import DeviceLibrary, LibraryMember
from aicdo.ir.devicelib_builder import (
    CellEntry,
    DeviceLibraryBuilder,
    InstanceEntry,
    LibraryBuildError,
)
from aicdo.ir.layoutref import LayoutRef
from aicdo.ir.netlist import Netlist, parse_spice, parse_value
from aicdo.ir.physical import LayerRect, Pin, Rect, Tech

_INTERNAL_PARAMS = {"nfin", "parallel", "stack", "mult"}
_MOS_ORDER = ("D", "G", "S", "B")
_X_CARD = re.compile(r"^[xX](?P<rest>\S+)(?P<tail>\s.*\b(?:sg13_(?:lv|hv)_[np]mos)\b.*)$", re.I)
_NF = re.compile(r"(?<![\w.])nf(\s*=)", re.I)


def _find(folder: Path, name: str, suffix: str) -> Path | None:
    for f in folder.glob(f"*{suffix}"):
        if f.name.lower() == f"{name}{suffix}".lower():
            return f
    return None


def _num(v: Any) -> float | int | str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return int(f) if f.is_integer() and abs(f) < 1e6 else float(f"{f:.6g}")


def _params(el: dict[str, Any], rules: AlignRules) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in (el.get("parameters") or {}).items():
        key = str(k).lower()
        if key in _INTERNAL_PARAMS:
            continue
        if key == "nf" and rules.rename_ng:
            key = "ng"
        out[key] = _num(v)
    return out


_DEVICE_PARAM = re.compile(r"(?<![\w.])(w|l|nf|ng)(\s*=\s*)([-+0-9.eE]+[a-zA-Z]*)(?![\w.])", re.I)


def _fmt_u(metres: float) -> str:
    return f"{metres * 1e6:.6g}u"


def _lvs_device(line: str, rules: AlignRules, drawn_l: bool) -> tuple[str, str | None]:
    """One device card in LVS convention: `w` total (`w * nf`) when the PDK's LVS reads it that
    way, `l` the drawn gate length when `drawn_l`. Returns (card, warning or None)."""
    vals: dict[str, float] = {}
    for m in _DEVICE_PARAM.finditer(line):
        try:
            vals[m[1].lower()] = float(parse_value(m[3]))
        except (ValueError, TypeError):
            return line, None
    nf = vals.get("nf", vals.get("ng", 1.0))
    warning = None
    drawn = rules.drawn_l_nm * 1e-9

    def fix(m: re.Match[str]) -> str:
        nonlocal warning
        key = m[1].lower()
        if key == "w" and rules.lvs_w_total and nf > 1:
            return f"{m[1]}{m[2]}{_fmt_u(vals['w'] * nf)}"
        if key == "l" and drawn_l and abs(vals["l"] - drawn) > 5e-10:
            warning = (
                f"warning: {line.split()[0]}: LVS compares against the drawn L={_fmt_u(drawn)}, "
                f"not the netlist's l={_fmt_u(vals['l'])}: the layout does not implement the "
                "requested gate length"
            )
            return f"{m[1]}{m[2]}{_fmt_u(drawn)}"
        return m[0]

    return _DEVICE_PARAM.sub(fix, line), warning


class HierarchicalNetlist(LibraryBuildError):
    """The netlist has sub-blocks: ALIGN lays out a hierarchy, not a list of primitives."""


def lvs_netlist(
    text: str,
    rules: AlignRules,
    drawn_l: bool = False,
    bodies: dict[tuple[str, str], str] | None = None,
    passives: PassiveMap | None = None,
) -> tuple[str, list[str]]:
    """The netlist ALIGN built, spelled for LVS. Returns (text, warnings).

    ALIGN's `w` is per finger; the PDK's LVS reads the total (`rules.lvs_w_total`), so `w` becomes
    `w * nf`. IHP spells the finger count ``ng`` (ALIGN's PDK ``nf``) and KLayout's reader wants
    transistors as ``M`` cards, not ``X`` calls. With `drawn_l`, `l` is the drawn gate length (one
    warning per changed device); otherwise the netlist's `l` stays and LVS reports the mismatch.
    `bodies` (`ihp.two_pin_bodies`) puts the body node ALIGN's two-pin model dropped back on
    those resistors; `passives` puts the names and `w` / `l` / `m` of the resistors and capacitors
    sized / renamed for ALIGN back: the reference describes the real device."""
    out: list[str] = []
    warnings: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if s and s[0] not in "*.+" and rules.model_re.search(s):
            s, warn = _lvs_device(s, rules, drawn_l)
            if warn:
                warnings.append(warn)
            if rules.rename_ng:
                s = _NF.sub(r"ng\1", s)
                m = _X_CARD.match(s)
                if m:
                    rest = m["rest"]
                    s = (rest if rest[:1].lower() == "m" else "m" + rest) + m["tail"]
            line = s
        out.append(line)
    text = restore_devices("\n".join(out) + "\n", passives)
    return restore_bodies(text, bodies or {}), warnings


def _layer_map(pdk_dir: Path, tech: Tech) -> dict[str, str]:
    """ALIGN layer name -> tech routing layer name (same GDS layer number)."""
    try:
        layers = json.loads((pdk_dir / "layers.json").read_text())["Abstraction"]
    except (OSError, ValueError, KeyError):
        return {}
    by_gds = {lay.gds_layer: lay.name for lay in tech.layers}
    out: dict[str, str] = {}
    for item in layers:
        no = item.get("GdsLayerNo")
        if no in by_gds:
            out[str(item["Layer"])] = by_gds[no]
    return out


def _net_names(nl: Netlist | None) -> dict[str, str]:
    names: dict[str, str] = {}
    if nl is not None:
        for p in nl.ports:
            names.setdefault(p.lower(), p)
        for d in nl.devices:
            for t in d.terminals:
                names.setdefault(t.lower(), t)
    return names


def build_library(
    *,
    base: Path,
    workdir: Path,
    top: str,
    source_text: str,
    built_text: str,
    rules: AlignRules,
    pdk: str,
    pdk_dir: Path,
    tech: Tech,
    scale: int,
    drawn_l: bool = False,
    bodies: dict[tuple[str, str], str] | None = None,
    passives: PassiveMap | None = None,
) -> tuple[DeviceLibrary | None, list[str]]:
    """Write ``device_lib.json`` and its files into ``base``. ``(None, [reason])`` when ALIGN's
    result cannot be described (hierarchy, a black box, a primitive without pin shapes).

    A hierarchical netlist has no library, but the layout is still of the quantized / drawn-L
    netlist ALIGN got: ``netlist_lvs.sp`` is written for it all the same (in the LVS convention,
    total W) and the reason says so."""
    (base / "netlist_lvs.sp").unlink(missing_ok=True)  # never a stale one from an earlier run
    try:
        return _build(
            base,
            workdir,
            top,
            source_text,
            built_text,
            rules,
            pdk,
            pdk_dir,
            tech,
            scale,
            drawn_l,
            bodies,
            passives,
        )
    except HierarchicalNetlist as exc:
        lvs_text, warns = lvs_netlist(built_text, rules, drawn_l, bodies, passives)
        (base / "netlist_lvs.sp").write_text(lvs_text)
        return None, [
            f"no device library: {exc}",
            *warns,
            "netlist_lvs.sp: the netlist ALIGN laid out, hierarchy kept, devices in the LVS "
            "convention (total W, drawn L when asked); LVS compares against it",
        ]
    except (LibraryBuildError, OSError, ValueError, KeyError, TypeError) as exc:
        return None, [f"no device library: {exc}"]


def _build(
    base: Path, workdir: Path, top: str, source_text: str, built_text: str, rules: AlignRules,
    pdk: str, pdk_dir: Path, tech: Tech, scale: int, drawn_l: bool = False,
    bodies: dict[tuple[str, str], str] | None = None, passives: PassiveMap | None = None,
) -> tuple[DeviceLibrary | None, list[str]]:  # fmt: skip
    dbu = 1000 * scale
    if tech.dbu_per_um != dbu:
        raise LibraryBuildError(f"the tech has {tech.dbu_per_um} dbu/um, ALIGN writes {dbu}")
    topo, prims = workdir / "1_topology", workdir / "2_primitives"
    vfile = _find(topo, top, ".verilog.json")
    if vfile is None:
        raise LibraryBuildError(f"ALIGN wrote no {top}.verilog.json")
    modules = json.loads(vfile.read_text()).get("modules") or []
    mod = next((m for m in modules if str(m.get("name", "")).lower() == top.lower()), None)
    if mod is None:
        raise LibraryBuildError(f"{vfile.name} has no module {top}")
    if len(modules) > 1:
        raise HierarchicalNetlist("the netlist is hierarchical (sub-blocks are not primitives)")
    prim_lib = {
        str(e["name"]): e for e in json.loads((topo / "__primitives_library__.json").read_text())
    }
    concrete: dict[str, list[str]] = {}
    pj = prims / "__primitives__.json"
    if pj.is_file():
        for key, val in json.loads(pj.read_text()).items():
            abstract = val.get("abstract_template_name")
            if abstract:
                concrete.setdefault(str(abstract), []).append(
                    str(val.get("concrete_template_name", key))
                )
    layer_of = _layer_map(pdk_dir, tech)
    built = parse_spice(built_text)
    top_nl = built if built.name.lower() == top.lower() else built.find_subckt(top)
    names = _net_names(top_nl)
    lb = DeviceLibraryBuilder(
        producer="align", pdk=pdk, cell=top, tech=tech, dbu_per_um=dbu,
        ports=list(top_nl.ports) if top_nl else [],
    )  # fmt: skip
    for inst in mod.get("instances", []):
        abstract = str(inst["abstract_template_name"])
        entry = prim_lib.get(abstract)
        if entry is None or not entry.get("elements"):
            raise LibraryBuildError(f"{inst['instance_name']} ({abstract}) is not a primitive")
        variants = sorted(concrete.get(abstract, []))
        if not variants:
            raise LibraryBuildError(f"no generated cell for {abstract}")
        cname_s = variants[0]
        if cname_s not in lb.cells:
            lb.add_cell(_cell(cname_s, entry, prims, layer_of, tech, rules, passives))
            # the placer picks any concrete variant (X1_Y2 or X2_Y1 of the same primitive): all
            # are in the library, so a placement on another one can be routed on its own cell
            for other in variants[1:]:
                if other not in lb.cells:
                    alt = _cell(other, entry, prims, layer_of, tech, rules, passives)
                    alt.alternative = True
                    lb.add_cell(alt)
        nets = {
            str(fa["formal"]): names.get(str(fa["actual"]).lower(), str(fa["actual"]))
            for fa in inst.get("fa_map", [])
        }
        iname = (
            passives.original(str(inst["instance_name"]))
            if passives
            else str(inst["instance_name"])
        )
        lb.add_instance(InstanceEntry(name=iname, block=cname_s, nets=nets))
    if not lb.instances:
        raise LibraryBuildError("the top subcircuit has no primitive instances")
    # cell files: the converted primitive GDS of the run (primitives_gds/<name>.gds)
    gds_files = [base / "primitives_gds" / f"{c.cell}.gds" for c in lb.cells.values()]
    absent = [g.name for g in gds_files if not g.is_file()]
    if absent:
        raise LibraryBuildError(f"primitive GDS missing: {', '.join(absent)}")
    lvs_text, lvs_warnings = lvs_netlist(built_text, rules, drawn_l, bodies, passives)
    lib, msgs = lb.write(base, netlist=source_text, netlist_lvs=lvs_text, gds_files=gds_files)
    msgs = [*lvs_warnings, *msgs]
    if (base / "primitives_preview.gds").is_file():
        lib.preview = "primitives_preview.gds"
        lib.save(base)
    return lib, msgs


def _cell(
    cname: str, entry: dict[str, Any], prims: Path, layer_of: dict[str, str], tech: Tech,
    rules: AlignRules, passives: PassiveMap | None = None,
) -> CellEntry:  # fmt: skip
    meta = json.loads((prims / f"{cname}.json").read_text())
    bbox = meta["bbox"]
    if bbox[0] != 0 or bbox[1] != 0:
        raise LibraryBuildError(f"{cname}: the cell box does not start at the origin")
    terms = meta.get("terminals", [])
    pins: list[Pin] = []
    used: set[int] = set()
    order = [str(p) for p in entry["pins"]]
    for name in order:
        shapes: list[LayerRect] = []
        for i, t in enumerate(terms):
            if t.get("netName") == name and t.get("netType") == "pin" and t["layer"] in layer_of:
                r = t["rect"]
                shapes.append(
                    LayerRect(
                        layer=layer_of[t["layer"]], rect=Rect(x1=r[0], y1=r[1], x2=r[2], y2=r[3])
                    )
                )
                used.add(i)
        if not shapes:
            raise LibraryBuildError(f"{cname}: terminal {name} has no pin shape")
        pins.append(Pin(name=name, shapes=shapes))
    obs = [
        LayerRect(
            layer=layer_of[t["layer"]],
            rect=Rect(x1=t["rect"][0], y1=t["rect"][1], x2=t["rect"][2], y2=t["rect"][3]),
        )
        for i, t in enumerate(terms)
        if i not in used and t.get("netType") == "drawing" and t["layer"] in layer_of
    ]  # fmt: skip
    members = []
    for el in entry["elements"]:
        pm = el.get("pins") or {}
        keys = [k for k in _MOS_ORDER if k in pm] if set(_MOS_ORDER[:3]) <= set(pm) else list(pm)
        mname, mparams = str(el["name"]), _params(el, rules)
        if passives is not None:  # the netlist's own name and sizes of a re-sized passive
            for (_sc, new), (name, orig) in passives.real.items():
                if new == mname.lower():
                    mname = name
                    if orig:
                        mparams = {
                            **{k: v for k, v in mparams.items() if k not in ("r", "value")},
                            **{k: _num(v) for k, v in orig.items()},
                        }
        members.append(
            LibraryMember(
                name=mname, model=str(el["model"]).lower(),
                nodes=[str(pm[k]) for k in keys], params=mparams,
            )
        )  # fmt: skip
    return CellEntry(
        block=cname, cell=cname, width=bbox[2] - bbox[0], height=bbox[3] - bbox[1], pins=pins,
        obstructions=obs, pin_order=order, members=members,
    )  # fmt: skip


def library_ref(ref: LayoutRef, base: Path) -> LayoutRef:
    return ref.model_copy(update={"device_lib": str(base / "device_lib.json")})
