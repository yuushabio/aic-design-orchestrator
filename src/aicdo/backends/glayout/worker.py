"""gLayout worker: runs in gLayout's own venv (Python 3.10/3.11, gdsfactory 7.7), not in aicdo's.

    python worker.py <info|devices|generate> request.json result.json

The script imports nothing from aicdo (the gLayout venv has no aicdo): it reads a JSON request,
calls gLayout and writes a JSON result (`ok`, `error` and the command's data). Log lines go to
stderr. aicdo's `glayout` backend starts it per call (`backends/glayout/runner.py`).

Commands:

- ``info``: gLayout and gdsfactory versions, the MappedPDKs it ships (sky130, gf180, ...) with the
  model names they draw and the generic layer -> GDS layer map of the metal stack.
- ``devices``: one single-transistor cell per entry of ``devices`` (``nmos`` / ``pmos`` of gLayout),
  written as a standalone GDS cell (origin at the lower left of its bounding box, unit 1 um,
  1 nm database unit) with, per terminal D / G / S / B, the rectangles of its metal on the pin layer
  (found from gLayout's own ports: the shapes the ``source_*``, ``drain_*``, ``gate_*`` and
  ``tie_*`` ports sit on, and the shapes that touch them), the drawn W / L measured from the gates,
  and the spacing rules of the MappedPDK between layers.
- ``generate``: one of gLayout's own cells (``current_mirror``, ``diff_pair``, ...) written whole.
"""

from __future__ import annotations

import json
import math
import re
import sys
import traceback
from collections import Counter
from pathlib import Path
from typing import Any

SOURCE_RE = re.compile(r"^(source|drain|gate)_[NESW]$")
TIE_RE = re.compile(r"^tie_[NESW]_top_met_[NESW]$")
#: terminal -> (port prefix, label)
TERMINALS = {"D": "drain", "G": "gate", "S": "source"}
EPS = 1e-4  # um


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def load_pdks() -> dict[str, Any]:
    import glayout

    out: dict[str, Any] = {}
    for name in ("sky130", "gf180", "ihp130"):
        pdk = getattr(glayout, name, None)
        if pdk is not None:
            out[name] = pdk
    return out


def point_to(pdk: Any, root: str | None, name: str) -> None:
    """Point the MappedPDK's PDK-install paths at the open_pdks install of aicdo (only the
    entries gLayout's own DRC / LVS helpers read; the cell generators do not need them)."""
    if not root or name != "sky130":
        return
    pr = Path(root)
    files = pdk.pdk_files
    if (pr / "libs.tech").is_dir():  # `root` is the sky130A directory itself
        files["pdk_root"] = pr.parent
        tech = pr / "libs.tech"
        for key, rel in (
            ("lvs_setup_tcl_file", "netgen/sky130A_setup.tcl"),
            ("magic_drc_file", "magic/sky130A.magicrc"),
        ):
            if (tech / rel).is_file():
                files[key] = tech / rel


def use_tap_layer(pdk: Any) -> str | None:
    """gLayout's sky130 MappedPDK draws its tie rings on the diffusion layer (`active_tap` is
    mapped to `diff`), but the SKY130 extraction (the KLayout and Netgen decks) only sees a well
    or substrate contact on the `tap` layer (65/44): the rings then tie nothing. Map `active_tap`
    to the PDK's own `tap` layer for this process (a run-time setting of the MappedPDK object; the
    gLayout sources are not touched). Returns a note when it changed the mapping."""
    layers, glayers = pdk.layers, pdk.glayers
    if "tap" in layers and glayers.get("active_tap") == glayers.get("active_diff"):
        glayers["active_tap"] = "tap"
        return f"active_tap mapped to the tap layer {tuple(layers['tap'])} (it is drawn on diff)"
    return None


def glayer(pdk: Any, name: str) -> tuple[int, int] | None:
    try:
        v = pdk.get_glayer(name)
    except Exception:  # noqa: BLE001 - a generic layer the PDK does not map
        return None
    if isinstance(v, tuple) and len(v) == 2 and all(isinstance(x, int) for x in v):
        return (int(v[0]), int(v[1]))
    return None


def spacing_rules(pdk: Any) -> list[list[Any]]:
    """`min_separation` rules of the MappedPDK as ``[[layer, dt], [layer, dt], um]``, between layers
    that have a GDS layer (pin and label layers left out)."""
    out: list[list[Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for a, row in pdk.grules.items():
        if "pin" in a or "label" in a or "bjt" in a:
            continue
        for b, rule in row.items():
            if not isinstance(rule, dict) or "min_separation" not in rule:
                continue
            if "pin" in b or "label" in b or "bjt" in b:
                continue
            la, lb = glayer(pdk, a), glayer(pdk, b)
            if la is None or lb is None:
                continue
            val = float(rule["min_separation"])
            key = (tuple(sorted([la, lb])), val)
            if key in seen:
                continue
            seen.add(key)
            out.append([list(la), list(lb), val])
    return out


def cmd_info(req: dict[str, Any]) -> dict[str, Any]:
    from importlib.metadata import version

    pdks: dict[str, Any] = {}
    for name, pdk in load_pdks().items():
        metals = {}
        for g in ("met1", "met2", "met3", "met4", "met5", "via1", "via2", "mcon", "poly",
                  "active_diff", "active_tap", "nwell", "n+s/d", "p+s/d"):  # fmt: skip
            gl = glayer(pdk, g)
            if gl:
                metals[g] = list(gl)
        pdks[name] = {"models": dict(pdk.models), "glayers": metals}
    return {
        "glayout": version("glayout"),
        "gdsfactory": version("gdsfactory"),
        "python": sys.version.split()[0],
        "pdks": pdks,
    }


# ---------------------------------------------------------------- geometry helpers


def polygons(comp: Any) -> dict[tuple[int, int], list[Any]]:
    """Flattened polygons of a component by (layer, datatype), as shapely polygons."""
    from shapely.geometry import Polygon

    out: dict[tuple[int, int], list[Any]] = {}
    for spec, polys in comp.get_polygons(by_spec=True).items():
        spec = (int(spec[0]), int(spec[1]))
        for p in polys:
            poly = Polygon(p)
            if poly.is_valid and poly.area > 0:
                out.setdefault(spec, []).append(poly)
    return out


def rects_of(poly: Any) -> list[tuple[float, float, float, float]]:
    """Rectangles that make up a Manhattan polygon (the polygon itself when it is one)."""
    x1, y1, x2, y2 = poly.bounds
    if abs(poly.area - (x2 - x1) * (y2 - y1)) < 1e-9:
        return [(x1, y1, x2, y2)]
    from shapely.geometry import box

    ys = sorted({round(c[1], 6) for c in poly.exterior.coords})
    slabs: list[tuple[float, float, float, float]] = []
    for ya, yb in zip(ys, ys[1:], strict=False):
        mid = (ya + yb) / 2
        strip = poly.intersection(box(x1 - 1, mid - EPS, x2 + 1, mid + EPS))
        parts = list(strip.geoms) if hasattr(strip, "geoms") else [strip]
        for part in parts:
            if part.is_empty or part.area <= 0:
                continue
            px1, _, px2, _ = part.bounds
            slabs.append((px1, ya, px2, yb))
    return slabs


def terminal_shapes(
    comp: Any, layer: tuple[int, int], polys: dict[tuple[int, int], list[Any]]
) -> dict[str, list[tuple[float, float, float, float]]]:
    """Rectangles on `layer` of every terminal: the shapes under the terminal's ports and all
    shapes of the layer that touch them."""
    from shapely.geometry import Point
    from shapely.ops import unary_union

    shapes = polys.get(layer, [])
    seeds: dict[str, list[Point]] = {t: [] for t in ("D", "G", "S", "B")}
    for name, port in comp.ports.items():
        if tuple(port.layer) != layer:
            continue
        term = None
        m = SOURCE_RE.match(name)
        if m:
            term = {v: k for k, v in TERMINALS.items()}[m.group(1)]
        elif TIE_RE.match(name):
            term = "B"
        if term is None:
            continue
        ang = math.radians(float(port.orientation))
        # one database unit inside the shape the port sits on the edge of
        cx = float(port.center[0]) - math.cos(ang) * 0.001
        cy = float(port.center[1]) - math.sin(ang) * 0.001
        seeds[term].append(Point(cx, cy))
    out: dict[str, list[tuple[float, float, float, float]]] = {}
    for term, pts in seeds.items():
        if not pts:
            continue
        hit = {i for i, s in enumerate(shapes) if any(s.buffer(EPS).contains(p) for p in pts)}
        todo = list(hit)
        while todo:  # shapes of the layer touching the ones found
            cur = shapes[todo.pop()]
            for j, other in enumerate(shapes):
                if j not in hit and other.intersects(cur):
                    hit.add(j)
                    todo.append(j)
        rects: list[tuple[float, float, float, float]] = []
        merged = unary_union([shapes[i] for i in sorted(hit)])  # touching pads become one bar
        for part in merged.geoms if hasattr(merged, "geoms") else [merged]:
            rects += rects_of(part)
        if rects:
            out[term] = rects
    return out


def drawn_size(polys: dict[tuple[int, int], list[Any]], pdk: Any) -> dict[str, Any]:
    """W and L of the gates: the most common size of poly over diffusion."""
    from shapely.ops import unary_union

    poly, diff = glayer(pdk, "poly"), glayer(pdk, "active_diff")
    if not poly or not diff or poly not in polys or diff not in polys:
        return {}
    gates = unary_union(polys[poly]).intersection(unary_union(polys[diff]))
    parts = list(gates.geoms) if hasattr(gates, "geoms") else [gates]
    sizes = Counter()
    for g in parts:
        if g.is_empty or g.area <= 0:
            continue
        x1, y1, x2, y2 = g.bounds
        sizes[(round(x2 - x1, 3), round(y2 - y1, 3))] += 1
    if not sizes:
        return {}
    (length, width), _ = sizes.most_common(1)[0]
    return {"l": length, "w": width, "gates": sum(sizes.values())}


def write_cell(comp: Any, name: str, out: Path) -> tuple[float, float, float, float]:
    """Write `comp` as the cell `name` with its lower left corner on the origin (a multiple of 5 nm
    so the shapes stay on the grid); returns the move (ox, oy) and the upper right corner (x2, y2)
    the box had before it."""
    import warnings

    import gdsfactory as gf

    warnings.filterwarnings("ignore", message="Unnamed cells")

    (x1, y1), (x2, y2) = comp.bbox
    ox = math.floor(float(x1) / 0.005 + 1e-6) * 0.005
    oy = math.floor(float(y1) / 0.005 + 1e-6) * 0.005
    top = gf.Component(name)
    ref = top << comp
    ref.move((-ox, -oy))
    top.write_gds(str(out), unit=1e-6, precision=1e-9)
    return ox, oy, float(x2), float(y2)


# ---------------------------------------------------------------- devices


def make_fet(pdk: Any, d: dict[str, Any]) -> Any:
    from glayout import nmos, pmos

    want = pdk.models["nfet" if d["kind"] == "nmos" else "pfet"]
    if d.get("model") and d["model"].lower() != want.lower():
        raise RuntimeError(f"gLayout draws {want} for an {d['kind']} on this PDK, not {d['model']}")

    common = {
        "width": float(d["width"]),
        "length": float(d["length"]),
        "fingers": int(d["fingers"]),
        "multipliers": int(d.get("multipliers", 1)),
        "with_tie": bool(d.get("tie", True)),
        "with_dummy": bool(d.get("dummy", False)),
        "with_substrate_tap": bool(d.get("substrate_tap", False)),
        "sd_route_topmet": d.get("sd_top", "met2"),
        "gate_route_topmet": d.get("gate_top", "met2"),
    }
    if d["kind"] == "nmos":
        return nmos(pdk, with_dnwell=bool(d.get("dnwell", False)), **common)
    return pmos(pdk, dnwell=bool(d.get("dnwell", False)), **common)


def cmd_devices(req: dict[str, Any]) -> dict[str, Any]:
    pdks = load_pdks()
    name = req["pdk"]
    if name not in pdks:
        return {"ok": False, "error": f"gLayout has no PDK {name!r} (it ships: {', '.join(pdks)})"}
    pdk = pdks[name]
    point_to(pdk, req.get("pdk_root"), name)
    note = use_tap_layer(pdk) if req.get("tap_layer", True) else None
    out_dir = Path(req["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    cells: dict[str, Any] = {}
    for d in req["devices"]:
        block = d["block"]
        log(f"device {block}")
        try:
            comp = make_fet(pdk, d)
            polys = polygons(comp)
            sd = glayer(pdk, d.get("sd_top", "met2"))
            gt = glayer(pdk, d.get("gate_top", "met2"))
            if sd is None or gt is None:
                raise RuntimeError("the pin layer has no GDS layer in this PDK")
            ox, oy, x2, y2 = write_cell(comp, block, out_dir / f"{block}.gds")
            pins: dict[str, Any] = {}
            for layer in {sd, gt}:
                for term, rects in terminal_shapes(comp, layer, polys).items():
                    if (term in ("D", "S") and layer != sd) or (term == "G" and layer != gt):
                        continue
                    pins.setdefault(term, []).extend(
                        [[layer[0], layer[1], x1 - ox, y1 - oy, x2_ - ox, y2_ - oy]
                         for x1, y1, x2_, y2_ in rects]
                    )  # fmt: skip
            cells[block] = {
                "ok": True,
                "gds": str(out_dir / f"{block}.gds"),
                "box": [round(x2 - ox, 6), round(y2 - oy, 6)],
                "pins": pins,
                "drawn": drawn_size(polys, pdk),
            }
        except Exception as exc:  # noqa: BLE001 - one device's failure is reported by name
            log(traceback.format_exc())
            cells[block] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return {
        "ok": True, "cells": cells, "rules": spacing_rules(pdk), "models": dict(pdk.models),
        "notes": [note] if note else [],
    }


# ---------------------------------------------------------------- whole cells


def tuples(v: Any) -> Any:
    """JSON lists back to the tuples gLayout's signatures take."""
    if isinstance(v, list):
        return tuple(tuples(x) for x in v)
    return v


def generator_functions() -> dict[str, Any]:
    from glayout import nmos, pmos

    funcs: dict[str, Any] = {"nmos": nmos, "pmos": pmos}
    from glayout.cells.composite.opamp.opamp import opamp
    from glayout.cells.elementary.current_mirror.current_mirror import current_mirror
    from glayout.cells.elementary.diff_pair.diff_pair import diff_pair
    from glayout.cells.elementary.FVF.fvf import flipped_voltage_follower

    funcs.update(
        current_mirror=current_mirror,
        diff_pair=diff_pair,
        flipped_voltage_follower=flipped_voltage_follower,
        opamp=opamp,
    )
    return funcs


def cmd_generate(req: dict[str, Any]) -> dict[str, Any]:
    pdks = load_pdks()
    name = req["pdk"]
    if name not in pdks:
        return {"ok": False, "error": f"gLayout has no PDK {name!r} (it ships: {', '.join(pdks)})"}
    pdk = pdks[name]
    point_to(pdk, req.get("pdk_root"), name)
    note = use_tap_layer(pdk) if req.get("tap_layer", True) else None
    funcs = generator_functions()
    fn = funcs.get(req["func"])
    if fn is None:
        return {"ok": False, "error": f"no gLayout generator {req['func']!r} ({', '.join(funcs)})"}
    params = {k: tuples(v) for k, v in (req.get("params") or {}).items()}
    comp = fn(pdk, **params)
    out = Path(req["out_gds"])
    out.parent.mkdir(parents=True, exist_ok=True)
    ox, oy, x2, y2 = write_cell(comp, req["cell"], out)
    ports = [
        {"name": n, "layer": list(map(int, p.layer)), "x": float(p.center[0]) - ox,
         "y": float(p.center[1]) - oy}
        for n, p in comp.ports.items()
        if "_array_" not in n and not n.startswith("multiplier_")
    ]  # fmt: skip
    return {
        "ok": True, "gds": str(out), "box": [x2 - ox, y2 - oy], "ports": ports,
        "notes": [note] if note else [],
    }


COMMANDS = {"info": cmd_info, "devices": cmd_devices, "generate": cmd_generate}


def main(argv: list[str]) -> int:
    if len(argv) != 4 or argv[1] not in COMMANDS:
        print(f"usage: worker.py <{'|'.join(COMMANDS)}> request.json result.json", file=sys.stderr)
        return 2
    import matplotlib

    matplotlib.use("Agg")
    req = json.loads(Path(argv[2]).read_text())
    try:
        res = COMMANDS[argv[1]](req)
        res.setdefault("ok", True)
    except Exception as exc:  # noqa: BLE001 - reported to aicdo as the call's error
        log(traceback.format_exc())
        res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    Path(argv[3]).write_text(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
