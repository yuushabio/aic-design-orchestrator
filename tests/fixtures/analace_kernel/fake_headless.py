#!/usr/bin/env python3
"""A tiny stand-in for `analace-kernel-headless serve` (protocol aicl.headless/1) for unit tests.

One JSON request per line on stdin, one reply per line on stdout, logs on stderr. Every request
is appended to the file named by $FAKE_LOG (one JSON object per line), so tests can check the
mapping from aicdo ops to worker ops. Knobs (environment): FAKE_FAIL_NETS (comma list of nets
`route` fails), FAKE_DRC (violation count), FAKE_LVS (match: 1, 0 or none), FAKE_LEGACY (1: an
older worker without `abstract.release`, `design.unroute` and the `subckt` / `substrate_nodes`
arguments of `abstract.import`; `describe` says so and the ops refuse them), FAKE_SYMMETRY (JSON:
the `symmetry` of the `place` reply, as a kernel placer publishes it).

Test-only ops: `crash` (exits at once), `sleep` (sleeps `seconds`), `junk` (prints a line that is
not JSON), `noise` (writes `kb` kilobytes to stderr, then answers).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

LOG = os.environ.get("FAKE_LOG")
DESIGNS: dict[str, dict[str, Any]] = {}
ABSTRACTS: dict[str, dict[str, Any]] = {}
SESSION: dict[str, Any] = {}
FAIL_NETS = [n for n in os.environ.get("FAKE_FAIL_NETS", "").split(",") if n]
LEGACY = os.environ.get("FAKE_LEGACY") == "1"
IMPORT_ARGS = ["gds", "lef", "cells", "netlist", "library", "pin_map", "join_pins"]
if not LEGACY:
    IMPORT_ARGS += ["subckt", "substrate_nodes"]
OPS = ["describe", "version", "open", "design.from_netlist", "design.cells", "design.list",
       "design.release", "place", "route", "abstract.import", "abstract.list"]  # fmt: skip
if not LEGACY:
    OPS += ["design.unroute", "abstract.release"]
ORIENTS = ["R0", "R90", "R0_MX", "R0_MY", "R0_MX_MY", "R90_MX", "R90_MY", "R90_MX_MY"]

ENGINES = [
    {
        "name": "RCA_PLACER", "kind": "placer", "description": "fake rca", "headless": True,
        "options": [
            {"key": "quick", "label": "Quick", "kind": "bool", "default": False, "help": "",
             "choices": [], "minimum": 0.0, "maximum": 1000000.0},
            {"key": "steps", "label": "Steps", "kind": "int", "default": 10, "help": "",
             "choices": [], "minimum": 0.0, "maximum": 1000000.0},
            {"key": "engine", "label": "Engine", "kind": "choice", "default": "a", "help": "",
             "choices": ["a", "b"], "minimum": 0.0, "maximum": 1000000.0},
        ],
        "constraints": [
            {"key": "aspect", "label": "Aspect", "kind": "float", "default": 1.0, "help": "",
             "choices": [], "minimum": 0.0, "maximum": 1000000.0},
        ],
    },
    {"name": "ARC_PLACER", "kind": "placer", "description": "interactive", "headless": False,
     "options": [], "constraints": []},
    {
        "name": "ATLAS_ROUTER", "kind": "router", "description": "fake atlas", "headless": True,
        "options": [
            {"key": "power_mode", "label": "Power", "kind": "choice", "default": "none", "help": "",
             "choices": ["none", "mesh"], "minimum": 0.0, "maximum": 1000000.0},
            {"key": "symmetric_cells", "label": "Symmetric cells", "kind": "pairs",
             "default": [], "help": "", "choices": []},
            {"key": "symmetric_nets", "label": "Symmetric nets", "kind": "pairs",
             "default": [], "help": "", "choices": []},
            {"key": "symmetry_axis", "label": "Axis", "kind": "float", "default": 0.0,
             "help": "", "choices": [], "minimum": 0.0, "maximum": 1000000.0},
        ],
        "constraints": [],
    },
    {"name": "RMST_ROUTER", "kind": "router", "description": "fake rmst", "headless": True,
     "options": [], "constraints": []},
]  # fmt: skip


def log(op: str, args: dict[str, Any]) -> None:
    if LOG:
        with open(LOG, "a") as fh:
            fh.write(json.dumps({"op": op, "args": args}) + "\n")


class Err(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code, self.message = code, message


def design(name: str) -> dict[str, Any]:
    if name not in DESIGNS:
        raise Err("not_found", f"no design {name!r}; designs: {', '.join(DESIGNS) or 'none'}")
    return DESIGNS[name]


def devices_of(path: str, top: str | None) -> list[str]:
    text = Path(path).read_text()
    out: list[str] = []
    inside = top is None
    for line in text.splitlines():
        low = line.strip().lower()
        if low.startswith(".subckt"):
            inside = top is None or line.split()[1] == top
            continue
        if low.startswith(".ends"):
            inside = top is None
            continue
        if inside and line.strip() and line[0] not in ".*+":
            out.append(line.split()[0])
    return out


def cells_of(d: dict[str, Any]) -> list[dict[str, Any]]:
    return [dict(c) for c in d["cells"]]


def report(d: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"name": c["name"], "kind": c["kind"], "x": c["x"], "y": c["y"], "w": c["w"], "h": c["h"],
         "orient": c["orient"]}
        for c in d["cells"]
    ]  # fmt: skip


def size(c: dict[str, Any]) -> tuple[float, float]:
    return (c["h"], c["w"]) if c["orient"].startswith("R90") else (c["w"], c["h"])


def op_open(a: dict[str, Any]) -> dict[str, Any]:
    SESSION.update(process=a["process"], library=a.get("library"))
    DESIGNS.clear()
    ABSTRACTS.clear()
    return {"process": a["process"], "library": a.get("library")}


def op_from_netlist(a: dict[str, Any]) -> dict[str, Any]:
    if a["name"] in DESIGNS:
        raise Err("state", f"design {a['name']!r} exists: release it first, or choose another name")
    path = a.get("path")
    if not path or not Path(path).is_file():
        raise Err("not_found", f"netlist {path!r} not found")
    devs = devices_of(path, a.get("top"))
    abstracts = a.get("abstracts")
    for n in abstracts or []:
        if n not in ABSTRACTS:
            raise Err("not_found", f"abstract {n!r} not imported")
    cells: list[dict[str, Any]] = []
    grouped: set[str] = set()
    for g in a.get("groups") or []:
        cells.append(cell(g.get("name") or "_".join(g["devices"]), "TSCell", 4.0, 3.0))
        grouped.update(g["devices"])
    for dev in devs:
        if dev in grouped:
            continue
        absname = next((n for n in ABSTRACTS if dev.lower().endswith(n.lower())), None)
        w, h = (ABSTRACTS[absname]["w"], ABSTRACTS[absname]["h"]) if absname else (2.0, 3.0)
        cells.append(cell(dev, "AbstractCell" if absname else "TSCell", w, h))
    DESIGNS[a["name"]] = {"cells": cells, "routed": [], "netlist": path, "args": a}
    return {"design": a["name"], "netlist": path, "cells": report(DESIGNS[a["name"]])}


def cell(name: str, kind: str, w: float, h: float) -> dict[str, Any]:
    return {"name": name, "kind": kind, "x": 0.0, "y": 0.0, "w": w, "h": h, "orient": "R0"}


def op_place(a: dict[str, Any]) -> dict[str, Any]:
    d = design(a["name"])
    if a["placer"] not in ("RCA_PLACER",):
        raise Err("not_found", f"unknown placer {a['placer']!r}")
    x = 0.0
    for c in d["cells"]:
        c["x"], c["y"] = x, 1.0
        x += size(c)[0] + 1.0
    d["routed"] = []
    out = {"design": a["name"], "placer": a["placer"], "elapsed_s": 0.01, "overlaps": [],
           "cells": report(d)}  # fmt: skip
    if os.environ.get("FAKE_SYMMETRY"):
        out["symmetry"] = json.loads(os.environ["FAKE_SYMMETRY"])
    return out


def op_apply(a: dict[str, Any]) -> dict[str, Any]:
    d = design(a["name"])
    p = a["placement"]
    if d["routed"]:
        raise Err("state", "design is routed: reset it first")
    by = {c["name"]: c for c in d["cells"]}
    for i in p["instances"]:
        if i["name"] not in by:
            raise Err("not_found", f"no cell {i['name']!r}")
        if i["orient"] not in ORIENTS:
            raise Err("bad_request", f"orient {i['orient']!r}")
        c = by[i["name"]]
        c["orient"] = i["orient"]
        c["x"], c["y"] = i["x"] * p["dbu_um"], i["y"] * p["dbu_um"]
    return {"design": a["name"], "moved": len(p["instances"])}


def op_export_placement(a: dict[str, Any]) -> dict[str, Any]:
    d = design(a["name"])
    per = 1.0 / a.get("dbu_um", 0.001)
    return {
        "schema": "aicl.placement/1", "design": a["name"], "dbu_um": a.get("dbu_um", 0.001),
        "instances": [
            {"name": c["name"], "x": round(c["x"] * per), "y": round(c["y"] * per),
             "w": round(size(c)[0] * per), "h": round(size(c)[1] * per), "orient": c["orient"]}
            for c in d["cells"]
        ],
    }  # fmt: skip


def op_route(a: dict[str, Any]) -> dict[str, Any]:
    d = design(a["name"])
    if a["router"] not in ("ATLAS_ROUTER", "RMST_ROUTER"):
        raise Err("not_found", f"unknown router {a['router']!r}")
    if d["routed"]:
        raise Err("state", "design is already routed")
    nets = a.get("nets") or ["n1", "n2", "n3"]
    failed = [n for n in nets if n in FAIL_NETS]
    d["routed"] = [n for n in nets if n not in failed]
    return {"design": a["name"], "router": a["router"], "routed": d["routed"], "failed": failed,
            "elapsed_s": 0.01, "stats": {"nets": len(nets), "detail": {"vias": 4}}}  # fmt: skip


def op_export_gds(a: dict[str, Any]) -> dict[str, Any]:
    design(a["name"])
    out = a.get("out") or str(Path(SESSION.get("library") or ".") / f"{a['name']}.gds")
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_bytes(b"GDS:" + a["name"].encode())
    return {"design": a["name"], "gds": out, "top": a["name"]}


def op_drc(a: dict[str, Any]) -> dict[str, Any]:
    if "name" in a:
        design(a["name"])
    elif not Path(a.get("gds", "")).is_file():
        raise Err("not_found", f"gds {a.get('gds')!r} not found")
    n = int(os.environ.get("FAKE_DRC", "0"))
    return {
        "clean": n == 0, "summary": f"DRC fake: {'CLEAN' if n == 0 else n}",
        "result": {"status": "completed", "clean": n == 0, "backend": "klayout",
                   "total_violations": n,
                   "counts_by_rule": {"M1.a": n} if n else {}, "deck": "/fake/deck.drc",
                   "runtime_s": 0.5, "caveats": [], "artifacts": {}},
    }  # fmt: skip


def op_lvs(a: dict[str, Any]) -> dict[str, Any]:
    if "name" in a:
        design(a["name"])
    mode = os.environ.get("FAKE_LVS", "1")
    if mode == "none":  # the worker ran LVS but has no verdict
        return {
            "matched": None, "summary": "LVS fake: no verdict",
            "result": {"status": "completed", "verdict": "unknown", "matched": None,
                       "backend": "klayout", "mismatches": [], "artifacts": {}},
        }  # fmt: skip
    m = mode == "1"
    return {
        "matched": m, "summary": f"LVS fake: {'MATCH' if m else 'MISMATCH'}",
        "result": {"status": "completed", "verdict": "match" if m else "mismatch", "matched": m,
                   "backend": "klayout",
                   "schematic_source": "user" if "schematic" in a else "generated",
                   "mismatches": [] if m else ["net n1 differs"], "runtime_s": 0.25,
                   "artifacts": {}},
    }  # fmt: skip


def op_abstract_import(a: dict[str, Any]) -> dict[str, Any]:
    for key in a:
        if key not in IMPORT_ARGS and key != "timeout_s":
            raise Err("bad_request", f"unknown argument {key!r}; valid: {', '.join(IMPORT_ARGS)}")
    out = []
    for n in a.get("cells") or []:
        if n in ABSTRACTS:
            raise Err("failed", f"{n} imported already")
        ABSTRACTS[n] = {"w": 3.0, "h": 4.0, "args": a}
        out.append({"name": n, "subckt": n, "pins": ["A", "B"], "netlist_ports": ["A", "B"],
                    "w": 3.0, "h": 4.0})  # fmt: skip
    return {"imported": out}


def handle(op: str, a: dict[str, Any]) -> object:
    if op == "version":
        return {
            "protocol": os.environ.get("FAKE_PROTOCOL", "aicl.headless/1"),
            "analace-kernel": "0.1.0+fake",
        }
    if op == "describe":
        ops: list[dict[str, Any]] = []
        for name in OPS:
            props: dict[str, Any] = (
                {k: {} for k in IMPORT_ARGS} if name == "abstract.import" else {"timeout_s": {}}
            )
            ops.append({"name": name, "help": "", "needs_session": False,
                        "args": {"type": "object", "properties": props}})  # fmt: skip
        return {"protocol": "aicl.headless/1", "ops": ops}
    if op == "processes":
        return {"processes": ["ihpSG13G2", "sky130A"], "invalid": {"asap7": "no PDK"}}
    if op == "engines":
        return {"engines": [e for e in ENGINES if e["kind"] == a["kind"]]}
    if op == "open":
        return op_open(a)
    if op == "design.from_netlist":
        return op_from_netlist(a)
    if op == "design.list":
        return {"designs": [{"name": n, "cells": len(d["cells"]), "routed": d["routed"],
                             "netlist": d["netlist"]} for n, d in DESIGNS.items()]}  # fmt: skip
    if op == "design.cells":
        return {"design": a["name"], "cells": report(design(a["name"]))}
    if op == "design.release":
        design(a["name"])
        del DESIGNS[a["name"]]
        return {"released": a["name"]}
    if op == "place":
        return op_place(a)
    if op == "legalize":
        d = design(a["name"])
        return {"design": a["name"], "moved": [], "remaining": [], "notes": [], "cells": report(d)}
    if op == "placement.apply":
        return op_apply(a)
    if op == "placement.export":
        return op_export_placement(a)
    if op == "route":
        return op_route(a)
    if op == "export.gds":
        return op_export_gds(a)
    if op == "drc":
        return op_drc(a)
    if op == "lvs":
        return op_lvs(a)
    if op == "abstract.import":
        return op_abstract_import(a)
    if op == "abstract.release" and not LEGACY:
        if a["name"] not in ABSTRACTS:
            raise Err("not_found", f"no abstract {a['name']!r}")
        del ABSTRACTS[a["name"]]
        return {"released": a["name"]}
    if op == "design.unroute" and not LEGACY:
        design(a["name"])["routed"] = []
        return {"design": a["name"], "unrouted": True}
    if op == "abstract.list":
        return {"abstracts": list(ABSTRACTS)}
    if op == "crash":
        os._exit(3)
    if op == "sleep":
        time.sleep(float(a.get("seconds", 5)))
        return {}
    if op == "junk":
        sys.stdout.write("this is not json\n")
        sys.stdout.flush()
        return {}
    if op == "noise":
        for _ in range(int(a.get("kb", 256))):
            sys.stderr.write("x" * 1023 + "\n")
        sys.stderr.flush()
        return {"noise": True}
    raise Err("unknown_op", f"no op {op!r}")


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] != "serve":
        sys.stderr.write("usage: fake_headless.py serve\n")
        sys.exit(2)
    sys.stderr.write("fake worker started\n")
    sys.stderr.flush()
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        op, args = req.get("op", ""), req.get("args") or {}
        log(op, args)
        try:
            reply = {"id": req.get("id"), "ok": True, "result": handle(op, args)}
        except Err as exc:
            reply = {"id": req.get("id"), "ok": False,
                     "error": {"code": exc.code, "message": exc.message, "op": op}}  # fmt: skip
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
