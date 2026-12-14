# -*- coding: utf-8 -*-
"""MAGICAL driver: staged access to MAGICAL's Python components. Runs under MAGICAL's python3.8.

    run_magical.sh driver.py MODE REQUEST.json RESULT.json

This file must stay Python 3.8 compatible and must not import aicdo: it runs in MAGICAL's own
interpreter, with MAGICAL's `flow/python` and the built extension modules on the path (the
wrapper script sets that up). MAGICAL's modules are imported lazily inside the mode functions,
so the file can be imported (and tested with fake modules) anywhere.

REQUEST.json is an object whose keys depend on the mode; RESULT.json receives
``{"ok": bool, "error": str|null, "messages": [...], ...mode specific...}``. All paths in the
request are absolute; the process changes into ``run_dir`` first because MAGICAL writes relative
to ``resultDir`` ("./").

Modes
-----
devices   Parse the netlist, write the symmetry constraint files (if absent) and generate the
          device GDS files into ``gds/`` (``Flow.generateConstraints`` + ``Flow.setup``).
analyze   Only write the ``.sym``/``.symnet`` constraint files (``Flow.generateConstraints``).
place     ``Flow.implCktLayout`` (constraints, devices, IdeaPlaceEx placement) without the route
          loop. Writes ``<top>.place.gds`` (the one ``Placer.updatePlacementResult`` rewrites) and
          records the AnaroutePy calls ``PnR.runRoute`` makes into ``route_state.json``.
route     Replays ``route_state.json`` on a fresh AnaroutePy, then ``solve`` and
          ``writeLayoutGds``. Writes ``<top>.route.gds`` and ``route_metrics.json``.
check     Returns the router metrics (``evaluate()`` quantities) of the last route.
oneshot   The original one-shot ``Flow.run`` with the router wrapped to collect the same
          metrics (used to compare against the staged flow).
"""

from __future__ import print_function

import json
import os
import sys
import time
import traceback

STATE_FILE = "route_state.json"
METRICS_FILE = "route_metrics.json"
STATE_VERSION = 1
#: router length unit: LEF "DATABASE MICRONS 2000" -> 2000 router dbu per micrometre
ROUTER_DBU_PER_UM = 2000.0


class DriverError(Exception):
    pass


class StopRoute(Exception):
    """Raised by the recording router at ``solve`` (everything before it has been recorded)."""


# ---------------------------------------------------------------- recording router


class RecordingRouter(object):
    """Wraps ``anaroutePy.AnaroutePy``: forwards calls and records them in ``calls``.

    ``stop_at_solve`` makes ``solve`` raise ``StopRoute`` instead of routing. With
    ``collect_metrics`` the router's quantities are read after a successful ``solve`` and
    appended to ``RecordingRouter.collected`` (used by the ``oneshot`` mode).
    """

    instances = []  # every router created while the recorder is installed
    collected = []
    stop_at_solve = True
    collect_metrics = False
    real_class = None

    def __init__(self):
        self._real = RecordingRouter.real_class()
        self.calls = []
        self.solve_args = None
        self.circuit = ""
        RecordingRouter.instances.append(self)

    def __getattr__(self, name):
        real = getattr(self._real, name)
        if not callable(real):
            return real

        def wrapper(*args):
            if name == "solve":
                self.solve_args = list(args)
                if RecordingRouter.stop_at_solve:
                    raise StopRoute()
            else:
                if name == "setCircuitName":
                    self.circuit = args[0]
                self.calls.append([name, list(args)])
            result = real(*args)
            if name == "solve" and RecordingRouter.collect_metrics and result:
                RecordingRouter.collected.append(router_metrics(self._real, self.circuit))
            return result

        return wrapper


def router_metrics(router, circuit=""):
    """The quantities of ``AnaroutePy.evaluate()`` as numbers (lengths in micrometres)."""
    return {
        "circuit": circuit,
        "wire_length_um": router.computeTotalWireLength() / ROUTER_DBU_PER_UM,
        "sym_wire_length_um": router.computeTotalSymWireLength() / ROUTER_DBU_PER_UM,
        "via_count": int(router.computeTotalViaCnt()),
        "wire_area_um2": router.computeTotalWireArea() / (ROUTER_DBU_PER_UM ** 2),
        "total_degree_symmetry": router.computeTotalDegSym(),
        "avg_degree_symmetry": router.computeAvgDegSym(),
    }


def sum_metrics(items):
    out = {"wire_length_um": 0.0, "sym_wire_length_um": 0.0, "via_count": 0, "wire_area_um2": 0.0}
    for m in items:
        for key in out:
            out[key] += m[key]
    if len(items) == 1:
        out["avg_degree_symmetry"] = items[0]["avg_degree_symmetry"]
    out["circuits"] = len(items)
    return out


# ---------------------------------------------------------------- MAGICAL access


def _load_flow(req):
    """Parse the flow json and the netlist. Returns (MagicalDB, Flow)."""
    import Flow
    import MagicalDB
    import Params

    params = Params.Params()
    params.load(req["flow"])
    if not params.resultDir:
        params.resultDir = "./"
    db = MagicalDB.MagicalDB(params)
    db.parse()
    flow = Flow.Flow(db)
    flow.resultName = params.resultDir
    if not os.path.isdir(os.path.join(params.resultDir, "gds")):
        os.makedirs(os.path.join(params.resultDir, "gds"))
    return db, flow


def _circuits(flow):
    """(index, name, is_leaf_device, is_stdcell) of every circuit in the design database."""
    import magicalFlow

    out = []
    for idx in range(flow.dDB.numCkts()):
        ckt = flow.dDB.subCkt(idx)
        out.append((idx, ckt.name, bool(magicalFlow.isImplTypeDevice(ckt.implType)),
                    bool(flow.isCktStdCells(idx))))  # fmt: skip
    return out


def _top_name(db):
    return db.designDB.db.subCkt(db.topCktIdx()).name


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def _files(patterns):
    import glob

    found = []
    for pat in patterns:
        found.extend(sorted(glob.glob(pat)))
    return [os.path.abspath(p) for p in found]


# ---------------------------------------------------------------- modes


def mode_analyze(req):
    db, flow = _load_flow(req)
    flow.generateConstraints()
    return {
        "top": _top_name(db),
        "circuits": [c[1] for c in _circuits(flow) if not c[2] and not c[3]],
        "sym": _files(["*.sym"]),
        "symnet": _files(["*.symnet"]),
    }


def _abstract_problem(db, flow):
    """Unflipped device abstracts and the connectivity of the flat top circuit, as plain data.

    Pin shapes are in nm in the device's own coordinates (origin = lower-left of its bounding
    box is *not* assumed: `bbox_nm` is given); `layer` is MAGICAL's 1-based metal index. Returns
    None when the top circuit is hierarchical.
    """
    import Device_generator

    top_idx = db.topCktIdx()
    top = flow.dDB.subCkt(top_idx)
    out_dir = os.path.join(flow.resultName, "gds_abstract") + os.sep
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    gen = Device_generator.Device_generator(db)
    blocks = {}
    instances = []
    for n in range(top.numNodes()):
        node = top.node(n)
        sub_idx = node.graphIdx
        sub = flow.dDB.subCkt(sub_idx)
        if not _is_device(sub):
            return None
        if sub.name not in blocks:
            gen.generateDevice(sub_idx, out_dir, False)
            bbox = sub.gdsData().bbox()
            pins = []
            for k in range(sub.numNets()):
                net = sub.net(k)
                if net.numIoPins() == 0:
                    continue
                shape = net.ioPinShape(0)
                pins.append({
                    "index": k,
                    "name": net.name,
                    "layer": int(net.ioPinMetalLayer(0)),
                    "rect": [shape.xLo, shape.yLo, shape.xHi, shape.yHi],
                })  # fmt: skip
            blocks[sub.name] = {
                "name": sub.name,
                "bbox_nm": [bbox.xLo, bbox.yLo, bbox.xHi, bbox.yHi],
                "pins": pins,
                "gds": os.path.abspath(out_dir + sub.name + ".gds"),
            }
        instances.append({"name": node.name, "block": sub.name})
    nets = []
    for k in range(top.numNets()):
        net = top.net(k)
        refs = []
        for j in range(net.numPins()):
            pin = top.pin(net.pinIdx(j))
            if not pin.valid:
                continue
            node = top.node(pin.nodeIdx)
            dev = flow.dDB.subCkt(node.graphIdx)
            refs.append({"instance": node.name, "pin": dev.net(pin.intNetIdx).name})
        nets.append({
            "name": net.name,
            "pins": refs,
            "power": bool(net.isVdd()),
            "ground": bool(net.isVss()),
        })  # fmt: skip
    return {"name": top.name, "blocks": blocks, "instances": instances, "nets": nets}


def _is_device(ckt):
    import magicalFlow

    return bool(magicalFlow.isImplTypeDevice(ckt.implType))


def mode_devices(req):
    db, flow = _load_flow(req)
    flow.generateConstraints()
    abstract = None
    if req.get("abstract"):
        abstract = _abstract_problem(db, flow)
    devices = []
    for idx, name, is_device, is_std in _circuits(flow):
        if is_device or is_std:
            continue
        flow.symDict = flow.constraint.parseSym(idx, flow.resultName)
        flow.setup(idx)  # generates the device GDS of every leaf (flipped for the right half)
    for idx, name, is_device, _std in _circuits(flow):
        if is_device:
            bbox = flow.dDB.subCkt(idx).gdsData().bbox()
            devices.append({
                "name": name,
                "gds": os.path.abspath(os.path.join(flow.resultName, "gds", name + ".gds")),
                "bbox_nm": [bbox.xLo, bbox.yLo, bbox.xHi, bbox.yHi],
            })  # fmt: skip
    return {
        "top": _top_name(db),
        "devices": devices,
        "sym": _files(["*.sym"]),
        "symnet": _files(["*.symnet"]),
        "abstract": abstract,
    }


def _hpwl_and_area(pnr, ckt_idx, ckt):
    """HPWL (um, sum over nets of the pin-shape bounding boxes) and bbox of the placed cell."""
    hpwl = 0.0
    for net_idx in range(ckt.numNets()):
        box = [1e30, 1e30, -1e30, -1e30]

        def union(shape, _guard, box=box):
            cx, cy = (shape[0] + shape[2]) / 2.0, (shape[1] + shape[3]) / 2.0
            box[0], box[1] = min(box[0], cx), min(box[1], cy)
            box[2], box[3] = max(box[2], cx), max(box[3], cy)

        pnr.iterateNetPinShapes(ckt_idx, net_idx, union)
        if box[2] >= box[0]:
            hpwl += (box[2] - box[0]) + (box[3] - box[1])
    b = ckt.layout().boundary()
    return hpwl / 1000.0, [b.xLo, b.yLo, b.xHi, b.yHi]


def _node_positions(ckt, dDB):
    """Position of every child of a placed circuit: name, lower-left (nm), flip, size (nm).

    `node.offset()` is where the child's layout was inserted (`Placer.updatePlacementResult`);
    the child's own boundary may not start at the origin, so the lower-left is offset + boundary.
    """
    out = []
    try:
        for n in range(ckt.numNodes()):
            node = ckt.node(n)
            sub = dDB.subCkt(node.graphIdx)
            b = sub.layout().boundary()
            out.append({
                "name": node.name,
                "block": sub.name,
                "x": int(node.offset().x) + int(b.xLo),
                "y": int(node.offset().y) + int(b.yLo),
                "w": int(b.xHi - b.xLo),
                "h": int(b.yHi - b.yLo),
                "flip": bool(node.flipVertFlag),
            })  # fmt: skip
    except Exception:  # the placement stays usable without positions
        return []
    return out


def mode_place(req):
    import anaroutePy

    db, flow = _load_flow(req)
    RecordingRouter.real_class = anaroutePy.AnaroutePy
    RecordingRouter.instances = []
    RecordingRouter.stop_at_solve = True
    RecordingRouter.collect_metrics = False
    anaroutePy.AnaroutePy = RecordingRouter  # PnR.runRoute builds its router from this name
    try:
        t0 = time.time()
        flow.implCktLayout(db.topCktIdx())
        place_seconds = time.time() - t0
        circuits = []
        for pnr in flow.pnrs:
            # as in PnR.routeOnly: re-assemble the layout (children routed first), write place.gds
            pnr.p.updatePlacementResult()
            ckt = flow.dDB.subCkt(pnr.cktIdx)
            before = len(RecordingRouter.instances)
            try:
                pnr.runRoute(pnr.cktIdx, pnr.dirname)
            except StopRoute:
                pass
            if len(RecordingRouter.instances) == before:
                raise DriverError("PnR.runRoute did not create a router for " + ckt.name)
            rec = RecordingRouter.instances[-1]
            if rec.solve_args is None:
                raise DriverError("PnR.runRoute never reached solve for " + ckt.name)
            hpwl_um, bbox = _hpwl_and_area(pnr, pnr.cktIdx, ckt)
            place_gds = os.path.abspath(pnr.dirname + ckt.name + ".place.gds")
            circuits.append({
                "name": ckt.name,
                "place_gds": place_gds,
                "route_gds": os.path.abspath(pnr.dirname + ckt.name + ".route.gds"),
                "io_pin_file": os.path.abspath(pnr.dirname + ckt.name + ".ioPin"),
                "calls": rec.calls,
                "solve_args": rec.solve_args,
                "hpwl_um": hpwl_um,
                "bbox_nm": bbox,
                "placer_runtime_s": pnr.runtime,
                "nodes": _node_positions(ckt, flow.dDB),
            })  # fmt: skip
    finally:
        anaroutePy.AnaroutePy = RecordingRouter.real_class
    top = _top_name(db)
    state = {"version": STATE_VERSION, "top": top, "circuits": circuits}
    _write_json(STATE_FILE, state)
    topc = [c for c in circuits if c["name"] == top] or circuits[-1:]
    b = topc[0]["bbox_nm"]
    w, h = (b[2] - b[0]) / 1000.0, (b[3] - b[1]) / 1000.0
    metrics = {
        "hpwl_um": sum(c["hpwl_um"] for c in circuits if c["name"] == top),
        "width_um": w,
        "height_um": h,
        "area_um2": w * h,
        "placer_runtime_s": sum(c["placer_runtime_s"] for c in circuits),
        "place_seconds": place_seconds,
        "circuits": len(circuits),
    }
    msgs = []
    if len(circuits) > 1:
        msgs.append(
            "hierarchical design: parent place.gds embeds unrouted children, so the routed result "
            "may differ from the one-shot flow"
        )
    return {
        "top": top,
        "place_gds": topc[0]["place_gds"],
        "state": os.path.abspath(STATE_FILE),
        "metrics": metrics,
        "nodes": topc[0].get("nodes", []),
        "messages": msgs,
    }


def _replay(circuit):
    import anaroutePy

    router = anaroutePy.AnaroutePy()
    for name, args in circuit["calls"]:
        getattr(router, name)(*args)
    return router


def mode_route(req):
    if not os.path.isfile(STATE_FILE):
        raise DriverError(STATE_FILE + " not found: run the place mode first")
    with open(STATE_FILE) as f:
        state = json.load(f)
    if state.get("version") != STATE_VERSION:
        raise DriverError("unsupported route_state.json version")
    collected = []
    t0 = time.time()
    for circ in state["circuits"]:
        router = _replay(circ)
        if not router.solve(*circ["solve_args"]):
            raise DriverError("routing failed for circuit " + circ["name"])
        router.evaluate()
        collected.append(router_metrics(router, circ["name"]))
        router.writeLayoutGds(circ["place_gds"], circ["route_gds"], True)
        router.writeDumb(circ["place_gds"], circ["io_pin_file"])
    top = state["top"]
    topc = [c for c in state["circuits"] if c["name"] == top] or state["circuits"][-1:]
    metrics = sum_metrics(collected)
    metrics["route_seconds"] = time.time() - t0
    _write_json(METRICS_FILE, {"top": top, "metrics": metrics, "per_circuit": collected})
    return {
        "top": top,
        "route_gds": topc[0]["route_gds"],
        "metrics": metrics,
        "per_circuit": collected,
    }


def mode_check(req):
    if not os.path.isfile(METRICS_FILE):
        raise DriverError(METRICS_FILE + " not found: run the route mode first")
    with open(METRICS_FILE) as f:
        data = json.load(f)
    data["metrics_file"] = os.path.abspath(METRICS_FILE)
    return data


def mode_oneshot(req):
    import anaroutePy

    db, flow = _load_flow(req)
    RecordingRouter.real_class = anaroutePy.AnaroutePy
    RecordingRouter.instances = []
    RecordingRouter.collected = []
    RecordingRouter.stop_at_solve = False
    RecordingRouter.collect_metrics = True
    anaroutePy.AnaroutePy = RecordingRouter
    try:
        t0 = time.time()
        flow.run()
        seconds = time.time() - t0
    finally:
        anaroutePy.AnaroutePy = RecordingRouter.real_class
    top = _top_name(db)
    metrics = sum_metrics(RecordingRouter.collected)
    metrics["total_seconds"] = seconds
    return {
        "top": top,
        "route_gds": os.path.abspath(os.path.join(flow.resultName, top + ".route.gds")),
        "metrics": metrics,
        "per_circuit": RecordingRouter.collected,
    }


MODES = {
    "devices": mode_devices,
    "analyze": mode_analyze,
    "place": mode_place,
    "route": mode_route,
    "check": mode_check,
    "oneshot": mode_oneshot,
}


def run_mode(mode, req):
    """Run one mode in the current process. Returns the result object (never raises)."""
    try:
        if mode not in MODES:
            raise DriverError("unknown mode %r (have: %s)" % (mode, ", ".join(sorted(MODES))))
        run_dir = req.get("run_dir")
        if run_dir:
            os.chdir(run_dir)
        result = MODES[mode](req)
        out = {"ok": True, "error": None, "messages": []}
        out.update(result)
        return out
    except Exception as exc:  # reported to the caller, which owns the error handling
        return {
            "ok": False,
            "error": "%s: %s" % (type(exc).__name__, exc),
            "messages": [],
            "traceback": traceback.format_exc(),
        }


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 3:
        sys.stderr.write("usage: driver.py MODE REQUEST.json RESULT.json\n")
        return 2
    mode, request_path, result_path = argv
    request_path, result_path = os.path.abspath(request_path), os.path.abspath(result_path)
    with open(request_path) as f:
        req = json.load(f)
    result = run_mode(mode, req)
    _write_json(result_path, result)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
