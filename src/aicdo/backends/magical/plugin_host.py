# -*- coding: utf-8 -*-
"""Standalone plugin host for MAGICAL's IdeaPlaceEx placer and Anaroute router (python3.8).

    run_magical.sh plugin_host.py --name magical.ideaplace|magical.anaroute

Speaks the same newline-delimited JSON-RPC 2.0 as `aicdo.plugins.host` (methods `describe`,
`run`, `shutdown`; `log`/`progress` notifications), but without importing aicdo or pydantic:
requests and results are the plain JSON of the neutral IR (`PlacementProblem` -> `Placement`,
`RoutingProblem` -> `Routing`, see aicdo/ir/physical.py). Python 3.8 compatible.

All IR coordinates are integers in the tech's database units (`tech.dbu_per_um`). MAGICAL works
in nanometres (placer) and half-nanometres (router), so lengths are scaled on the way in/out.
"""

from __future__ import print_function

import json
import os
import sys
import time
import traceback

VERSION = "0.1.0"
DEFAULT_GRID_NM = 200  # MAGICAL's own placement/routing grid on its mock tech (PnR.gridStep)
ROUTER_SCALE = 2  # router dbu per GDS nm ("GDS and LEF unit mismatch, multiply by 2")
MOCK_NOTE = "magical-mock: mock PDK, not manufacturable"
IHP_NOTE = "magical-ihp: IHP SG13G2 geometry (native devices), checked by KLayout DRC/LVS"


class HostError(Exception):
    pass


# ---------------------------------------------------------------- helpers


def _note(tech):
    if tech.get("mock", True):
        return MOCK_NOTE
    name = tech.get("name", "")
    if name == "ihp-sg13g2":
        return IHP_NOTE
    return "magical-%s: %s geometry (native devices), checked by KLayout DRC/LVS" % (name, name)


def _nm(tech, v):
    return int(round(v * 1000.0 / tech["dbu_per_um"]))


def _from_nm(tech, v):
    return int(round(v * tech["dbu_per_um"] / 1000.0))


def pin_access_blockers(problem, grid, offset_x, offset_y, endcap=0, cuts=(1, 1)):
    """Pins Anaroute can never reach: {(instance, pin): reason}. All lengths in nm.

    Anaroute lands on a pin at a routing-grid point inside one of its first-layer shapes and puts
    a via there. It rejects the via when its lower-metal pad (cut + enclosure each side), grown by
    the layer spacing, touches the metal of any other pin. A pin with no such grid point makes the
    whole net, and in the end the whole problem, unroutable ("Route net X failed" on every
    retry), so those nets are found here and reported with the reason instead.
    """
    tech = problem["tech"]
    lay = tech["layers"][0]
    first = lay["name"]
    via = next((v for v in tech["vias"] if v["lower"] == first), None)
    if via is None:
        return {}
    # Anaroute draws the pad around the cut array with the larger of the enclosure and the via
    # end cap (dbu) on every side; the array is `cuts` = (rows, columns) cuts, columns along x
    cut = via.get("cut_width") or lay["width"]
    gap = via.get("cut_spacing") or lay.get("spacing") or 0
    enc = max(via.get("enclosure_lower") or 0, endcap)
    rows, cols = cuts
    half_x = _nm(tech, (cols * cut + (cols - 1) * gap) / 2.0 + enc)
    half_y = _nm(tech, (rows * cut + (rows - 1) * gap) / 2.0 + enc)
    space = _nm(tech, lay.get("spacing") or 0)
    nets = {}
    for net in problem["nets"]:
        for ref in net.get("pins", []):
            nets[(ref["instance"], ref["pin"])] = net["name"]
    shapes = []  # (owner, rect nm)
    for inst in problem["instances"]:
        for pin in inst.get("pins", []):
            key = (inst["name"], pin["name"])
            for sh in pin["shapes"]:
                if sh["layer"] == first:
                    shapes.append((key, _rect_nm(tech, sh["rect"])))
        for sh in inst.get("obstructions", []):
            if sh["layer"] == first:
                shapes.append((None, _rect_nm(tech, sh["rect"])))
    for sh in problem.get("obstructions", []):
        if sh["layer"] == first:
            shapes.append((None, _rect_nm(tech, sh["rect"])))
    out = {}
    for key in sorted(set(k for k, _r in shapes if k is not None and nets.get(k))):
        own = [r for k, r in shapes if k == key]
        foreign = [
            (k, r) for k, r in shapes if k != key and not (k and nets.get(k) == nets.get(key))
        ]
        # only shapes within `space` of a pad that can sit on this pin matter (a pad is inside the
        # pin's box grown by the pad half-size), which keeps the grid-origin search cheap
        box = (
            min(r[0] for r in own) - half_x - space + 1, min(r[1] for r in own) - half_y - space + 1,
            max(r[2] for r in own) + half_x + space - 1, max(r[3] for r in own) + half_y + space - 1,
        )  # fmt: skip
        foreign = [(k, r) for k, r in foreign
                   if r[0] <= box[2] and box[0] <= r[2] and r[1] <= box[3] and box[1] <= r[3]]  # fmt: skip
        best = None  # (clearance, owner) of the best landing site, for the message
        ok = False
        for x1, y1, x2, y2 in own:
            gx = -((offset_x - x1) // grid)  # first grid index at or after x1
            gy = -((offset_y - y1) // grid)
            x = offset_x + gx * grid
            while x <= x2:
                y = offset_y + gy * grid
                while y <= y2:
                    gap, who = _pad_clearance(
                        (x - half_x, y - half_y, x + half_x, y + half_y), foreign
                    )
                    if gap >= space:
                        ok = True
                        break
                    if best is None or gap > best[0]:
                        best = (gap, who)
                    y += grid
                if ok:
                    break
                x += grid
            if ok:
                break
        if not ok:
            if best is None:
                out[key] = "no routing-grid point inside the pin (grid %d nm)" % grid
            else:
                who = "%s.%s" % best[1] if best[1] else "an obstruction"
                who_pad = "%dx%d" % (2 * half_x, 2 * half_y)
                out[key] = (
                    "no via landing site: a %s nm via pad on %s is at most %d nm from the metal "
                    "of %s, spacing is %d nm" % (who_pad, first, best[0], who, space)
                )
    return out


def _blocked_multi(wide, multi_keys):
    """The blocked pins of nets with more than one pin (the ones that keep a net unrouted)."""
    return sorted(k for k in wide if k in multi_keys)


def plan_grid_access(problem, grid, origin, endcap, cuts, multi_keys):
    """Via cuts and blocked pins for one grid origin: ((rows, cols), {pin: reason}).

    The wide default via is used unless some multi-pin net has a pin it cannot land on; then the
    run uses single cuts (see `run_anaroute`)."""
    wide = pin_access_blockers(problem, grid, origin[0], origin[1], endcap, cuts)
    if tuple(cuts) != (1, 1) and _blocked_multi(wide, multi_keys):
        cuts = (1, 1)
        wide = pin_access_blockers(problem, grid, origin[0], origin[1], endcap, cuts)
    return tuple(cuts), wide


def origin_shifts(grid, step):
    """Grid origin shifts (nm, one axis) within one grid period, as multiples of `step`, nearest
    to 0 first. Different shifts modulo `grid` give different grids; the rest repeat one."""
    step = max(int(step), 1)
    n = max(grid // step, 1)
    return sorted(set(((k * step + grid // 2) % grid) - grid // 2 for k in range(n)), key=abs)


def choose_grid_origin(problem, grid, default, endcap, cuts, multi_keys, step=10):
    """Routing-grid origin that leaves the fewest pins without a via landing site.

    Anaroute makes access points only at grid points, so the grid origin decides which positions
    of a pin it can use. `default` is the origin the run would use (anchored at the lowest pin
    centre). When it leaves no blocked pin (in a net with more than one pin) it is kept, so the
    output stays as it was. Otherwise the origins within one grid period (shifts that are
    multiples of `step`, an even number of nm: the router works in half nanometres and mirrors
    geometry about symmetry axes of integer coordinates) are tried nearest to the default first,
    and the one with the fewest blocked pins is taken, the nearest to the default on a tie. Only
    pin access decides, never routed wirelength or DRC results.

    Returns (origin, cuts, blocked {pin: reason}, info) with info None when the origin is kept,
    else {"shift": (dx, dy), "before": [pins], "after": [pins]}.
    """
    cuts0, wide0 = plan_grid_access(problem, grid, default, endcap, cuts, multi_keys)
    before = _blocked_multi(wide0, multi_keys)
    if not before:
        return default, cuts0, wide0, None
    shifts = origin_shifts(grid, step)
    cands = sorted(
        ((dx, dy) for dx in shifts for dy in shifts if (dx, dy) != (0, 0)),
        key=lambda d: (d[0] * d[0] + d[1] * d[1], abs(d[0]), abs(d[1]), d),
    )
    best = None  # (blocked count, shift, cuts, wide)
    for dx, dy in cands:
        c, w = plan_grid_access(
            problem, grid, (default[0] + dx, default[1] + dy), endcap, cuts, multi_keys
        )
        n = len(_blocked_multi(w, multi_keys))
        if n < len(before) and (best is None or n < best[0]):
            best = (n, (dx, dy), c, w)  # strictly fewer than every earlier (nearer) candidate
            if n == 0:
                break
    if best is None:
        return default, cuts0, wide0, None
    _n, (dx, dy), c, w = best
    info = {"shift": (dx, dy), "before": before, "after": _blocked_multi(w, multi_keys)}
    return (default[0] + dx, default[1] + dy), c, w, info


def _rect_nm(tech, r):
    return (_nm(tech, r["x1"]), _nm(tech, r["y1"]), _nm(tech, r["x2"]), _nm(tech, r["y2"]))


def _pad_clearance(pad, foreign):
    """Smallest gap to a shape, the larger axis gap per shape (Anaroute grows the pad by a box)."""
    best, who = 1 << 30, None
    for owner, r in foreign:
        gx = max(pad[0] - r[2], r[0] - pad[2], 0)
        gy = max(pad[1] - r[3], r[1] - pad[3], 0)
        gap = max(gx, gy)
        if gap < best:
            best, who = gap, owner
    return best, who


def even_up(v):
    """Round a length/coordinate up to the next even integer (nm)."""
    return v + (v & 1)


def even_grid(grid):
    """An even placement grid >= 2 (IdeaPlaceEx's `forceExtendToGrid` needs even grid and lengths)."""
    grid = int(grid)
    return max(2, grid + (grid & 1))


def even_cell_size(width_nm, height_nm):
    """Cell shape size with even width/height. IdeaPlaceEx pads a cell bbox to a grid multiple
    by `(grid - len % grid) / 2` per side; an odd length loses 1 nm and its assert aborts."""
    return even_up(int(width_nm)), even_up(int(height_nm))


def grid_cell_size(width_nm, height_nm, grid):
    """Cell shape size grown outward to multiples of the (even) grid: (cw, ch).

    IdeaPlaceEx warns about cell boxes that are not grid multiples (and a run on many such
    cells has aborted in its NLP): the shape it gets is the block grown to the grid.
    """
    w, h = int(width_nm), int(height_nm)
    return max(grid, -(-w // grid) * grid), max(grid, -(-h // grid) * grid)


def halo_cell_geometry(bw, bh, halo_nm, grid, mirror, centred=False):
    """Cell shape of a block grown by `halo_nm` on all four sides, then to the grid: (cw, ch, ox, oy).
    (ox, oy) is the block's lower-left corner inside the cell: the halo, plus the grid padding on the
    left of a mirrored cell (growth is on the right/top of a plain cell, left/top of a mirrored one, so
    the shapes stay mirror images). `centred` (a self-symmetric cell, never in a pair) splits the x grid
    padding equally, so the block's centre is the cell's centre (within 0.5 nm for an odd padding) and
    IdeaPlaceEx's axis through the cell is the block's own. Halo 0 gives the plain grid growth."""
    h = int(halo_nm)
    cw, ch = grid_cell_size(*even_cell_size(bw + 2 * h, bh + 2 * h), grid)
    pad = cw - bw - 2 * h
    if centred:
        return cw, ch, h + pad // 2, h
    return cw, ch, h + (pad if mirror else 0), h


def mirror_box_x(box, width_nm):
    """A box (x1, y1, x2, y2) mirrored about the vertical line x = width_nm / 2."""
    x1, y1, x2, y2 = box
    return width_nm - x2, y1, width_nm - x1, y2


def even_pin_box(box, width_nm, height_nm):
    """Round a pin box (x1, y1, x2, y2 in nm) outward to even coordinates, clamped to the
    (even-sized) cell shape so it never grows the cell bbox with odd extents."""
    x1, y1, x2, y2 = box
    x1 = max(0, x1 - (x1 & 1))
    y1 = max(0, y1 - (y1 & 1))
    x2 = min(width_nm, even_up(x2))
    y2 = min(height_nm, even_up(y2))
    return x1, y1, x2, y2


def _restore_cwd(fn):
    """Run `fn`, then return to the starting directory (`_work_dir` changes into the run dir)."""

    def wrapper(*args, **kwargs):
        start = os.getcwd()
        try:
            return fn(*args, **kwargs)
        finally:
            os.chdir(start)

    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _work_dir(ctx):
    d = os.path.abspath(ctx.get("run_dir") or os.getcwd())
    if not os.path.isdir(d):
        os.makedirs(d)
    # Anaroute drops `<circuit>_init.gds` in its cwd: keep the (worker) process in the run dir
    os.chdir(d)
    return d


def _tech_dir(ctx):
    settings = ctx.get("settings") or {}
    home = os.path.expanduser(settings.get("magical_home") or "~/Workspace/tools/magical")
    tdir = settings.get("tech_dir") or "src/examples/mockPDK"
    tdir = os.path.expanduser(tdir)
    return tdir if os.path.isabs(tdir) else os.path.join(home, tdir)


def _pin_box(block, pin, mirror):
    """Bounding box (x1, y1, x2, y2) of the first shape of a pin; mirrored about the block's
    vertical centre line for the right half of a symmetry pair."""
    shapes = pin.get("shapes") or []
    if not shapes:
        return None
    r = shapes[0]["rect"]
    x1, y1, x2, y2 = r["x1"], r["y1"], r["x2"], r["y2"]
    if mirror:
        x1, x2 = block["width"] - x2, block["width"] - x1
    return x1, y1, x2, y2


def symmetry_groups(problem):
    """[(pairs, selfs)] of the constraints' `symmetry_groups` (one entry per axis), else None
    (the flat symmetry_pairs / self_symmetric are then the one group)."""
    groups = (problem.get("constraints") or {}).get("symmetry_groups") or []
    if not groups:
        return None
    return [([(p["a"], p["b"]) for p in g.get("pairs", [])], list(g.get("self_symmetric", []))) for g in groups]


def symmetric_pairs(problem):
    groups = symmetry_groups(problem)
    if groups is not None:
        return [p for g in groups for p in g[0]]
    return [(p["a"], p["b"]) for p in (problem.get("constraints") or {}).get("symmetry_pairs", [])]


def self_symmetric(problem):
    groups = symmetry_groups(problem)
    if groups is not None:
        return [n for g in groups for n in g[1]]
    return list((problem.get("constraints") or {}).get("self_symmetric", []))


def magical_sym_lines(pairs, self_names):
    """The .sym lines: one "a b" line per pair, one single-name line per self-symmetric instance."""
    return ["%s %s" % p for p in pairs] + list(self_names)


def magical_sym_text(groups):
    """The .sym file of several groups: each group's lines, groups separated by one blank line
    (IdeaPlaceEx's ParserSymFile starts a new group after an empty line); an empty group is left out."""
    return "\n".join("".join(ln + "\n" for ln in magical_sym_lines(*g)) for g in groups if g[0] or g[1])


def _axis4(pairs, selfs, c):
    """4 x the group's axis (nm): the most frequent mirror-pair midpoint (the sum of the two doubled
    centres; first seen wins a tie). A group without pairs: the most frequent self-symmetric centre
    (a self cell's block is centred in its grown cell, to within 0.5 nm)."""
    counts = {}
    for a, b in pairs:
        counts[c[a][0] + c[b][0]] = counts.get(c[a][0] + c[b][0], 0) + 1
    if not counts:
        for n in selfs:
            counts[2 * c[n][0]] = counts.get(2 * c[n][0], 0) + 1
    return max(counts, key=lambda k: counts[k]) if counts else None


def select_published_symmetry(groups, c):
    """The single axis handed to the router and the per-group report (nm, exact integers).

    `groups` [(pairs, selfs)] per symmetry root, `c` name -> (2 x centre x, 2 x centre y) in nm.
    The chosen root is the one with the most pairs (the first on a tie). Its axis is its most
    frequent pair midpoint (none: its self cells' centre); a pair holds when its two centres mirror about that axis exactly (the
    placement is in integer nm, below the manufacturing grid) and share their y; a self-symmetric
    cell holds when centred on it. Returns {"chosen", "axis_nm", "pairs", "selfs", "dropped_pairs",
    "dropped_selfs", "others", "groups"}; the roots other than the chosen one are left out."""
    def holds(pair, ax4):
        a, b = pair
        return ax4 is not None and c[a][0] + c[b][0] == ax4 and c[a][1] == c[b][1]

    report = []
    for i, (pairs, selfs) in enumerate(groups):
        ax4 = _axis4(pairs, selfs, c)
        report.append({
            "group": i, "pairs": [list(p) for p in pairs], "self": list(selfs),
            "axis_nm": None if ax4 is None else ax4 / 4.0,
            "pairs_mirrored": [list(p) for p in pairs if holds(p, ax4)],
            "self_centred": [n for n in selfs if ax4 is not None and 2 * c[n][0] == ax4],
        })  # fmt: skip
    idx = max(range(len(groups)), key=lambda i: (len(groups[i][0]), -i)) if groups else None
    out = {"chosen": idx, "axis_nm": None, "pairs": [], "selfs": [], "dropped_pairs": [], "dropped_selfs": [],
           "others": [], "groups": report}  # fmt: skip
    if idx is None:
        return out
    ch = report[idx]
    out.update(axis_nm=ch["axis_nm"], pairs=[tuple(p) for p in ch["pairs_mirrored"]], selfs=ch["self_centred"],
               dropped_pairs=[p for p in ch["pairs"] if p not in ch["pairs_mirrored"]],
               dropped_selfs=[n for n in ch["self"] if n not in ch["self_centred"]],
               others=[{"group": g["group"], "pairs": g["pairs"], "self": g["self"]} for g in report if g["group"] != idx])  # fmt: skip
    return out


def magical_sym_nets(problem, pairs, selfs=None):
    """Net pairs by MAGICAL's symNet rule (S3DET.py symNet); no self-symmetric nets.

    The instance partner map is bidirectional (a -> b and b -> a; a self-symmetric instance is
    its own partner, as selfSym does). Nets A != B, neither power nor ground (MAGICAL's
    ignore_set = vdd/vss), pair when both are non-empty, have the same number of distinct
    instances, and every instance on A has its partner on B. Each net is in at most one pair
    (first match in net order).
    """
    partner = {}
    for a, b in pairs:
        partner[a] = b
        partner[b] = a
    for n in self_symmetric(problem) if selfs is None else selfs:
        partner[n] = n
    devs = []
    for net in problem.get("nets", []):
        ds = set()
        if net.get("kind", "signal") not in ("power", "ground"):
            ds = set(ref["instance"] for ref in net.get("pins", []))
        devs.append((net["name"], ds))
    out = []
    taken = set()
    for i, (na, da) in enumerate(devs):
        if na in taken:
            continue
        for nb, db in devs[i + 1:]:
            if nb in taken or na == nb or not da or len(da) != len(db):
                continue
            if all(d in partner and partner[d] in db for d in da):
                out.append((na, nb))
                taken.update((na, nb))
                break
    return out


# ---------------------------------------------------------------- placer


@_restore_cwd
def run_ideaplace(problem, options, ctx, notify):
    import IdeaPlaceExPy

    tech = problem["tech"]
    instances = problem["instances"]
    blocks = problem["blocks"]
    pairs = symmetric_pairs(problem)
    right = set(b for _a, b in pairs)
    names = [i["name"] for i in instances]
    known = set(names)
    for a, b in pairs:
        if a not in known or b not in known:
            raise HostError("symmetry pair (%s, %s) names an unknown instance" % (a, b))
    selfs = self_symmetric(problem)
    in_pair = set(n for p in pairs for n in p)
    selfs_set = set(selfs)
    for n in selfs:
        if n not in known:
            raise HostError("self-symmetric instance %s is unknown" % n)
        if n in in_pair:
            raise HostError("instance %s is self-symmetric and also in a symmetry pair" % n)
    work = _work_dir(ctx)
    tdir = _tech_dir(ctx)
    simple = options.get("simple_tech_file") or os.path.join(tdir, "techfile.simple")
    if options.get("simple_tech_text"):  # a real PDK: layer numbers from the IR's tech
        simple = os.path.join(work, "techfile.simple")
        with open(simple, "w") as f:
            f.write(options["simple_tech_text"])
    if not os.path.isfile(simple):
        raise HostError("MAGICAL simple tech file not found: %s" % simple)
    layers = tech.get("layers") or []
    grid_req = int(options.get("grid_step_nm") or DEFAULT_GRID_NM)
    grid = even_grid(grid_req)
    halo_um = float(options.get("halo_um") or 0.0)
    if halo_um < 0:
        raise HostError("halo_um %s is negative" % halo_um)
    halo = int(round(halo_um * 1000))
    messages = [_note(tech)]
    messages.append("self_padding=centred: self-symmetric cells carry their x grid padding on both sides")
    if halo:
        messages.append("halo_um=%g: every cell shape grown by %d nm on all four sides" % (halo_um, halo))
    if grid != grid_req:
        messages.append(
            "grid_step_nm %d is odd: rounded to %d (IdeaPlaceEx needs an even grid)"
            % (grid_req, grid)
        )

    placer = IdeaPlaceExPy.IdeaPlaceEx()
    placer.readTechSimpleFile(simple)
    pin_index = {}
    pads = {}
    grown = []
    for idx, inst in enumerate(instances):
        cell = placer.allocateCell()
        if cell != idx:
            raise HostError("cell index mismatch")
        placer.setCellName(cell, inst["name"])
        block = blocks[inst["block"]]
        mirror = inst["name"] in right
        # the cell shape is the block grown outward to the grid (IdeaPlaceEx needs grid-multiple
        # boxes). Growth is on the right/top of a left cell and on the left/top of a mirrored
        # one, so the shapes stay mirror images; `pads` maps the cell's lower-left back to the
        # block's own lower-left corner
        bw, bh = _nm(tech, block["width"]), _nm(tech, block["height"])
        cw, ch, ox, oy = halo_cell_geometry(bw, bh, halo, grid, mirror, centred=inst["name"] in selfs_set)
        pads[inst["name"]] = (ox, oy)
        grown.append((inst["name"], cw - bw - 2 * halo, ch - bh - 2 * halo))
        for pin in block.get("pins", []):
            box = _pin_box(block, pin, False)
            if box is None:
                continue
            pidx = placer.allocatePin(cell)
            placer.setPinName(pidx, pin["name"])
            nbox = [_nm(tech, v) for v in box]
            if mirror:  # mirrored in the block's own frame, then moved into the grown cell
                nbox = list(mirror_box_x(nbox, bw))
            nbox[0] += ox
            nbox[2] += ox
            nbox[1] += oy
            nbox[3] += oy
            px1, py1, px2, py2 = even_pin_box(nbox, cw, ch)
            placer.addPinShape(pidx, px1, py1, px2, py2)
            pin_index[(inst["name"], pin["name"])] = pidx
        placer.addCellShape(cell, 0, 0, 0, cw, ch)
    net_names = []
    for net in problem.get("nets", []):
        nidx = placer.allocateNet()
        placer.setNetName(nidx, net["name"])
        net_names.append(net["name"])
        if net.get("kind", "signal") != "signal":
            placer.setNetWgt(nidx, 0)
        for ref in net.get("pins", []):
            pidx = pin_index.get((ref["instance"], ref["pin"]))
            if pidx is not None:
                placer.addPinToNet(pidx, nidx)
        if net.get("kind") == "power":
            placer.markAsVddNet(nidx)
        elif net.get("kind") == "ground":
            placer.markAsVssNet(nidx)
    # symmetry files as MAGICAL's own flow writes them (S3DET.py:89-153): .sym = the pairs plus
    # one single-name line per self-symmetric instance only (the `self_symmetric` constraint);
    # .symnet = the symNet rule (magical_sym_nets), net pairs only, no self-symmetric nets
    groups = symmetry_groups(problem)
    if groups is not None:  # one .sym group per symmetry root (blank-line separated); .symnet stays blank-free
        owner = {}
        for gi, (gp, gs) in enumerate(groups):
            for n in [x for p in gp for x in p] + list(gs):
                if owner.setdefault(n, gi) != gi:
                    raise HostError("instance %s is in two symmetry groups" % n)
    with open(os.path.join(work, "ideaplace.sym"), "w") as f:
        if groups is None:
            f.write("".join(ln + "\n" for ln in magical_sym_lines(pairs, selfs)))  # no blank lines
        else:
            f.write(magical_sym_text(groups))
    net_pairs = magical_sym_nets(problem, pairs)
    with open(os.path.join(work, "ideaplace.symnet"), "w") as f:
        f.write("".join("%s %s\n" % p for p in net_pairs))  # an empty file is fine, a blank line asserts
    placer.readSymFile(os.path.join(work, "ideaplace.sym"))
    placer.openVirtualPinAssignment()
    placer.setIoPinBoundaryExtension(12 * grid)
    placer.setIoPinInterval(10 * grid)
    placer.readSymNetFile(os.path.join(work, "ideaplace.symnet"))
    placer.numThreads(int(options.get("threads") or 1))
    notify("progress", {"fraction": 0.2, "message": "IdeaPlaceEx solve"})
    t0 = time.time()
    sym_axis = placer.solve(grid)
    runtime = time.time() - t0
    out = []
    for idx, inst in enumerate(instances):
        sx, sy = pads[inst["name"]]
        out.append({
            "name": inst["name"],
            "x": _from_nm(tech, placer.xCellLoc(idx) + sx),
            "y": _from_nm(tech, placer.yCellLoc(idx) + sy),
            "orient": "MY" if inst["name"] in right else "R0",
        })  # fmt: skip
    minx = min(o["x"] for o in out) if out else 0
    miny = min(o["y"] for o in out) if out else 0
    for o in out:  # IdeaPlaceEx's origin is arbitrary: anchor the placement at (0, 0)
        o["x"] -= minx
        o["y"] -= miny
    padded = [g for g in grown if g[1] or g[2]]
    if padded:
        worst = max(padded, key=lambda g: g[1] + g[2])
        messages.append(
            "%d of %d cells grown to the %d nm placement grid (up to %d nm in x, %d nm in y, "
            "largest: %s); placements are in the blocks' own coordinates"
            % (len(padded), len(grown), grid, max(g[1] for g in padded),
               max(g[2] for g in padded), worst[0])
        )  # fmt: skip
    sym = {
        "axis_orientation": "vertical",
        "axis_um": (_from_nm(tech, sym_axis) - minx) / float(tech["dbu_per_um"]),
        "device_pairs": [[a, b] for a, b in pairs if a != b],
        "self_devices": list(selfs) + [a for a, b in pairs if a == b],
        "net_pairs": [[a, b] for a, b in net_pairs],
        "self_nets": [],
        "self_padding": "centred",  # self-symmetric cells' x grid padding split equally (older records: absent)
    }
    if groups is not None:
        # several roots: the router takes ONE axis. It gets the root with the most pairs (the first on a
        # tie), only its pairs that mirror exactly about its axis; the per-root report is kept beside
        cen = {}
        for idx, inst in enumerate(instances):
            sx, sy = pads[inst["name"]]
            blk = blocks[inst["block"]]
            cen[inst["name"]] = (2 * (placer.xCellLoc(idx) + sx) + _nm(tech, blk["width"]),
                                 2 * (placer.yCellLoc(idx) + sy) + _nm(tech, blk["height"]))  # fmt: skip
        sel = select_published_symmetry(groups, cen)
        dbu = float(tech["dbu_per_um"])
        to_um = lambda nm: None if nm is None else (nm * dbu / 1000.0 - minx) / dbu  # noqa: E731
        sym.update(
            axis_um=to_um(sel["axis_nm"]),
            device_pairs=[list(p) for p in sel["pairs"]],
            self_devices=list(sel["selfs"]),
            net_pairs=[[a, b] for a, b in magical_sym_nets(problem, sel["pairs"], sel["selfs"])],
            selection={k: sel[k] for k in ("chosen", "axis_nm", "dropped_pairs", "dropped_selfs", "others")},
            groups=sel["groups"],
        )  # fmt: skip
    return {
        "placements": out,
        "symmetry": sym,
        "metrics": {
            "solver": "ideaplace",
            "runtime_s": round(runtime, 3),
            "symmetry_axis_um": (_from_nm(tech, sym_axis) - minx) / float(tech["dbu_per_um"]),
            "grid_step_nm": grid,
            **({"halo_um": halo_um} if halo else {}),
        },
        "messages": messages,
    }


_PASSIVE_PCELLS = ("rppd", "rsil", "rhigh", "cmim", "cap_cmim")
_PASSIVE_TERMINALS = (("1", "2"), ("PLUS", "MINUS"))


def _passive_terminals(inst, pins):
    """The two signal terminals (t0, t1) of a two-terminal passive instance, else None (body pin B ignored)."""
    if str(((inst or {}).get("params") or {}).get("pcell", "")).lower() not in _PASSIVE_PCELLS:
        return None
    for terms in _PASSIVE_TERMINALS:
        if all(t in pins for t in terms):
            return terms
    return None


def _structural_loads(problem, pin_net, supply):
    """net -> multiset (dict) of (kind, model, W, L, fingers, m, pin) over the device terminals on it.

    Supplies are left out; a passive's pin is "terminal" (orientation-free), a MOS's its pin name.
    """
    insts = {i["name"]: i for i in problem.get("instances", [])}

    def num(params, *keys, default=1):
        for k in keys:
            v = params.get(k)
            if v is not None:
                try:
                    return round(float(v), 15)
                except (TypeError, ValueError):
                    continue
        return default

    loads = {}
    for (inst, pin), net in pin_net.items():
        if net in supply:
            continue
        params = {k.lower(): v for k, v in ((insts.get(inst) or {}).get("params") or {}).items()}
        passive = str(params.get("pcell", "")).lower() in _PASSIVE_PCELLS
        if passive and pin not in ("1", "2", "PLUS", "MINUS"):
            continue
        if passive:
            kind = model = str(params["pcell"]).lower()
        else:
            hv = str(params.get("hv", "")).lower() in ("true", "1")
            kind = "mos"
            model = ("hv_" if hv else "lv_") + str(params.get("polarity", "")).lower()
        desc = (
            kind,
            model,
            num(params, "w", default=None),
            num(params, "l", default=None),
            num(params, "nf", "ng"),
            num(params, "m", "multi"),
            "terminal" if passive else pin,
        )
        loads.setdefault(net, {})
        loads[net][desc] = loads[net].get(desc, 0) + 1
    return loads


def derive_net_pairs(problem, pairs):
    """Net pairs implied by symmetric instance pairs (same pin, different nets).

    A two-terminal passive pair drawn with swapped terminals is paired across (a.t0 with b.t1,
    a.t1 with b.t0) when only that assignment mirrors the loads of the nets.
    """
    pin_net = {}
    supply = set()
    for net in problem.get("nets", []):
        if net.get("kind", "signal") in ("power", "ground"):
            supply.add(net["name"])
        for ref in net.get("pins", []):
            pin_net[(ref["instance"], ref["pin"])] = net["name"]
    insts = {i["name"]: i for i in problem.get("instances", [])}
    loads = None

    def mirrored(ns):
        return bool(ns) and all(loads.get(x) == loads.get(y) for x, y in ns)

    found = {}
    taken = set()
    for a, b in pairs:
        pins_a = {pin for (inst, pin) in pin_net if inst == a}
        pins_b = {pin for (inst, pin) in pin_net if inst == b}
        terms = _passive_terminals(insts.get(a), pins_a)
        candidates = None
        if terms is not None and terms == _passive_terminals(insts.get(b), pins_b):
            t0, t1 = terms

            def keep(ps):
                return [(x, y) for x, y in ps if x != y and x not in supply and y not in supply]

            straight = keep([(pin_net[(a, t)], pin_net[(b, t)]) for t in terms])
            crossed = keep([(pin_net[(a, t0)], pin_net[(b, t1)]), (pin_net[(a, t1)], pin_net[(b, t0)])])
            if loads is None:
                loads = _structural_loads(problem, pin_net, supply)
            if not mirrored(straight) and mirrored(crossed):
                candidates = crossed
        if candidates is None:
            candidates = []
            for (inst, pin), na in sorted(pin_net.items()):
                if inst == a:
                    candidates.append((na, pin_net.get((b, pin))))
        for na, nb in candidates:
            if nb is None or nb == na or na in taken or nb in taken:
                continue
            if na in supply or nb in supply:
                continue
            found[na] = nb
            taken.add(na)
            taken.add(nb)
    return list(found.items())


# ---------------------------------------------------------------- router


def write_techfile(tech, path, options=None):
    """MAGICAL/Anaroute techfile: `techLayers(` with `( NAME number NAME )` lines.

    `options["od_layer"]` is the GDS number of the active-area layer Anaroute looks up as "OD"
    (without it an unused number is made up); `options["base_layers"]` adds the layers below the
    first routing layer (name, gds_layer).
    """
    options = options or {}
    lines = ["techLayers(", " ;( techLayer       number  abbreviation     )"]
    # Anaroute's GDS reader looks up the active ("OD") layer by name; the IR has no such layer
    used = set(la["gds_layer"] for la in tech["layers"]) | set(v["gds_layer"] for v in tech["vias"])
    od = options.get("od_layer")
    if od is None:
        od = 6 if 6 not in used else max(used) + 1
    lines.append(" ( %-16s %-6d %-16s )" % ("OD", od, "OD"))
    for base in options.get("base_layers") or []:
        if base.get("gds_layer") is not None:
            lines.append(" ( %-16s %-6d %-16s )" % (base["name"], base["gds_layer"], base["name"]))
    for lay in tech["layers"]:
        lines.append(" ( %-16s %-6d %-16s )" % (lay["name"], lay["gds_layer"], lay["name"]))
    for via in tech["vias"]:
        lines.append(" ( %-16s %-6d %-16s )" % (via["name"], via["gds_layer"], via["name"]))
    lines += [")", ""]
    with open(path, "w") as f:
        f.write("\n".join(lines))


def write_lef(tech, path, options=None):
    """A LEF with the tech's routing layers, cut layers and default vias per cut layer.

    Options (all optional; the defaults give the mock-PDK LEF): `base_layers` (the masterslice
    and cut layer below the first routing layer, Anaroute needs them at LEF layer index 0 and 1),
    `via_endcap` (metal overhang of a via pad along the track, dbu; the layer enclosures of the
    tech are then the overhang across it. Without it the enclosures are the overhang along the
    track, none across), `min_area` ({layer: dbu^2}).
    Every VIARULE GENERATE variant must stay feasible (Anaroute crashes on a skipped one), so
    multi-cut vias stay possible; the router adapter reduces each to one via.
    """
    options = options or {}
    dbu = float(tech["dbu_per_um"])
    endcap = options.get("via_endcap")
    min_area = options.get("min_area") or {}

    def um(v):
        return "%.6f" % (v / dbu)

    out = ["VERSION 5.8 ;", 'BUSBITCHARS "[]" ;', 'DIVIDERCHAR "/" ;', "", "UNITS",
           "  CAPACITANCE PICOFARADS 1 ;", "  DATABASE MICRONS 2000 ;", "END UNITS", "",
           "MANUFACTURINGGRID %s ;" % um(tech.get("manufacturing_grid", 1)), ""]  # fmt: skip
    layers = tech["layers"]
    by_name = dict((la["name"], la) for la in layers)
    vias = dict((v["lower"], v) for v in tech["vias"])
    # Anaroute treats LEF layer index 0 specially (grid nodes need z > 0): like MAGICAL's own
    # LEF, start with the masterslice and cut layers below the first routing layer
    base = options.get("base_layers") or [
        {"name": "PO", "type": "MASTERSLICE"}, {"name": "CO", "type": "CUT"}]  # fmt: skip
    for b in base:
        out += ["LAYER %s" % b["name"], "  TYPE %s ;" % b["type"], "END %s" % b["name"], ""]
    for lay in layers:
        area = min_area.get(lay["name"])
        out += [
            "LAYER %s" % lay["name"], "  TYPE ROUTING ;",
            "  DIRECTION %s ;" % lay["direction"].upper(),
            "  PITCH %s %s ;" % (um(lay["track_pitch"]), um(lay["track_pitch"])),
            "  WIDTH %s ;" % um(lay["width"]),
            "  AREA %.6f ;" % (area / dbu / dbu if area else 0.02),
            "  SPACINGTABLE", "    PARALLELRUNLENGTH 0",
            "    WIDTH 0    %s" % um(lay["spacing"]),
            "    WIDTH %s    %s ;" % (um(lay["width"] * 2), um(lay.get("wide_spacing") or lay["spacing"])),
            "  SPACING %s ENDOFLINE %s WITHIN %s ;" % (um(lay["spacing"]), um(lay["spacing"]), um(lay["width"] // 4)),
            "  MINSTEP %s MAXEDGES 1 ;" % um(lay["width"] // 2),
            "END %s" % lay["name"], "",
        ]  # fmt: skip
        via = vias.get(lay["name"])
        if via:
            cut = via.get("cut_width") or lay["width"]
            out += [
                "LAYER %s" % via["name"], "  TYPE CUT ;", "  SPACING %s ;" % um(via.get("cut_spacing") or lay["spacing"]),
                "  WIDTH %s ;" % um(cut), "END %s" % via["name"], "",
            ]  # fmt: skip

    def pad_half(enc, vertical, hc):
        """Half extents (hx, hy) of a via pad on a layer, long along x unless `vertical`."""
        end, side = (endcap, enc) if endcap is not None else (enc, 0)
        hx, hy = hc + end, hc + side
        return (hy, hx) if vertical else (hx, hy)

    def rect(layer, hx, hy):
        return ["    LAYER %s ;" % layer, "        RECT %s %s %s %s ;" % (
            "%.6f" % (-hx / dbu), "%.6f" % (-hy / dbu), "%.6f" % (hx / dbu), "%.6f" % (hy / dbu))]  # fmt: skip

    for via in tech["vias"]:
        lo, up = by_name[via["lower"]], by_name[via["upper"]]
        cut = via.get("cut_width") or lo["width"]
        enc_l = via.get("enclosure_lower") or 0
        enc_u = via.get("enclosure_upper") or 0
        hc = cut / 2.0
        lo_v, up_v = lo["direction"] == "vertical", up["direction"] == "vertical"
        name = via_lef_name(tech, via) + "_1C"
        # default: every pad long along its own layer's direction; _H / _V: both along x / y
        for var, (lv, uv) in (("", (lo_v, up_v)), ("_H", (False, False)), ("_V", (True, True))):
            out += ["VIA %s%s DEFAULT" % (name, var)]
            out += rect(via["lower"], *pad_half(enc_l, lv, hc))
            out += rect(via["name"], hc, hc)
            out += rect(via["upper"], *pad_half(enc_u, uv, hc))
            out += ["END %s%s" % (name, var), ""]
    # Anaroute builds its multi-cut vias from GENERATE rules (LefViaTable::generateVias)
    for via in tech["vias"]:
        lo = by_name[via["lower"]]
        cut = via.get("cut_width") or lo["width"]
        pitch = cut + (via.get("cut_spacing") or lo["spacing"])
        rule = "VIAG" + via_lef_name(tech, via)[3:]
        out += ["VIARULE %s GENERATE" % rule]
        for lname, enc in (
            (via["lower"], via.get("enclosure_lower") or 0),
            (via["upper"], via.get("enclosure_upper") or 0),
        ):
            lay = by_name[lname]
            first, second = (endcap, enc) if endcap is not None else (enc, 0)
            out += ["  LAYER %s ;" % lname, "    ENCLOSURE %s %s ;" % (um(first), um(second)),
                    "    WIDTH %s TO 4.50 ;" % um(min(lay["width"], cut))]  # fmt: skip
        out += ["  LAYER %s ;" % via["name"],
                "    RECT %.6f %.6f %.6f %.6f ;" % (-cut / 2.0 / dbu, -cut / 2.0 / dbu, cut / 2.0 / dbu, cut / 2.0 / dbu),
                "    SPACING %s BY %s ;" % (um(pitch), um(pitch)), "END %s" % rule, ""]  # fmt: skip
    out += [
        "SITE CoreSite",
        "  CLASS CORE ;",
        "  SIZE 0.2 BY 0.2 ;",
        "END CoreSite",
        "",
        "END LIBRARY",
        "",
    ]
    with open(path, "w") as f:
        f.write("\n".join(out))


def via_lef_name(tech, via):
    names = [la["name"] for la in tech["layers"]]
    return "VIA%d%d" % (names.index(via["lower"]) + 1, names.index(via["upper"]) + 1)


@_restore_cwd
def run_anaroute(problem, options, ctx, notify):
    import anaroutePy
    import gdspy

    tech = problem["tech"]
    work = _work_dir(ctx)
    lef = os.path.join(work, "anaroute.lef")
    techfile = os.path.join(work, "anaroute.techfile")
    write_lef(tech, lef, options)
    write_techfile(tech, techfile, options)
    layer_idx = dict((la["name"], i) for i, la in enumerate(tech["layers"]))
    top = problem.get("name") or "top"
    place_gds = os.path.join(work, top + ".place.gds")
    route_gds = os.path.join(work, top + ".route.gds")

    # placed layout: every pin and obstruction shape as a box on its routing layer
    gdspy.current_library = gdspy.GdsLibrary()
    cell = gdspy.Cell(top)
    glayer = dict(
        (la["name"], (la["gds_layer"], la.get("gds_datatype", 0))) for la in tech["layers"]
    )

    def add_box(layer, r):
        lay, dt = glayer[layer]
        k = 1000.0 / tech["dbu_per_um"] / 1000.0  # dbu -> um
        cell.add(
            gdspy.Rectangle(
                (r["x1"] * k, r["y1"] * k), (r["x2"] * k, r["y2"] * k), layer=lay, datatype=dt
            )
        )

    region = problem["region"]
    for inst in problem["instances"]:
        for pin in inst.get("pins", []):
            for s in pin["shapes"]:
                add_box(s["layer"], s["rect"])
        for s in inst.get("obstructions", []):
            add_box(s["layer"], s["rect"])
    for s in problem.get("obstructions", []):
        add_box(s["layer"], s["rect"])
    gdspy.write_gds(place_gds, [cell], unit=1.0e-6, precision=1.0e-9)

    grid = int(options.get("grid_step_nm") or DEFAULT_GRID_NM)
    sym_axis = options.get("symmetry_axis_nm")
    if sym_axis is None:
        sym_axis = _nm(tech, (region["x1"] + region["x2"]) // 2)
    # PnR.findOrigin: the lower-left of all pin-shape centres anchors the routing grid
    centres = [
        (
            (_nm(tech, sh["rect"]["x1"]) + _nm(tech, sh["rect"]["x2"])) // 2,
            (_nm(tech, sh["rect"]["y1"]) + _nm(tech, sh["rect"]["y2"])) // 2,
        )
        for inst in problem["instances"]
        for pin in inst.get("pins", [])
        for sh in pin["shapes"]
    ]
    origin_x = min(c[0] for c in centres) if centres else _nm(tech, region["x1"])
    origin_y = min(c[1] for c in centres) if centres else _nm(tech, region["y1"])
    s = ROUTER_SCALE
    # Cuts per via (rows, columns). MAGICAL's default is 1x2, whose lower-metal pad is twice as
    # wide: it cannot land on a gate pad (0.3 um) or between the interleaved source/drain strips
    # of a fingered device, and a net with such a pin fails every retry (and with it the whole
    # run). When any pin is like that the whole run uses single-cut vias (mixing them with wide
    # ones fails on the dense Metal1 of the same devices). A net that no pad can reach is not
    # sent to Anaroute at all.
    rows, cols = (int(v) for v in (options.get("via_cuts") or (1, 2)))
    endcap = int(options.get("via_endcap") or 0)
    default_off = (origin_x - grid * 10, origin_y - grid * 10)
    pins_of = dict(
        (n["name"], [(r["instance"], r["pin"]) for r in n.get("pins", [])]) for n in problem["nets"]
    )
    multi = [k for k, v in pins_of.items() if len(v) > 1]
    multi_keys = set(k for n in multi for k in pins_of[n])
    # The grid origin (default: lowest pin centre) decides which pin positions Anaroute can use:
    # when it leaves pins without a via landing site, the best origin within one grid period is
    # taken (pin access only, never routed results). Even shifts: router units are half nm.
    step = max(10, even_up(_nm(tech, max(int(tech.get("manufacturing_grid") or 1), 1))))
    off, (rows, cols), wide, moved = choose_grid_origin(
        problem, grid, default_off, endcap, (rows, cols), multi_keys, step
    )
    origin_msgs = []
    if moved:
        origin_msgs.append(
            "routing grid origin moved by (%d, %d) nm from the lowest pin centre so that pins "
            "get a via landing site: %d blocked pin(s) %s -> %d %s (chosen by pin access only)"
            % (moved["shift"][0], moved["shift"][1], len(moved["before"]),
               ", ".join("%s.%s" % k for k in moved["before"]), len(moved["after"]),
               ", ".join("%s.%s" % k for k in moved["after"]) or "-")
        )  # fmt: skip
    skipped = {}  # nets Anaroute cannot reach: name -> reason
    for name in multi:
        for k in pins_of[name]:
            if k in wide and name not in skipped:
                skipped[name] = "pin %s.%s: %s" % (k[0], k[1], wide[k])
    router = anaroutePy.AnaroutePy()
    router.setCircuitName(top)
    router.parseLef(lef)
    router.parseTechfile(techfile)
    router.parseGds(place_gds)
    router.init()
    pin_ids = {}
    next_pin = 0
    nets = [n for n in problem["nets"] if n["name"] not in skipped]
    inst_by_name = dict((i["name"], i) for i in problem["instances"])
    for net in nets:
        for ref in net.get("pins", []):
            inst = inst_by_name.get(ref["instance"])
            pin = next((p for p in (inst or {}).get("pins", []) if p["name"] == ref["pin"]), None)
            if pin is None:
                continue
            # Anaroute's power mode needs the power-stripe pins MAGICAL's placer adds; the IR has
            # none, so power and ground nets are routed like signals (wider via `width`)
            router.addPin(str(next_pin), False, False)
            for sh in pin["shapes"]:
                r = sh["rect"]
                router.addShape2Pin(
                    next_pin,
                    layer_idx[sh["layer"]],
                    s * _nm(tech, r["x1"]),
                    s * _nm(tech, r["y1"]),
                    s * _nm(tech, r["x2"]),
                    s * _nm(tech, r["y2"]),
                )
            pin_ids[(ref["instance"], ref["pin"])] = next_pin
            next_pin += 1
    width_default = max(la["width"] for la in tech["layers"][:2])
    unrouted = []
    for net in nets:
        width = s * _nm(tech, net.get("width") or width_default)
        nidx = router.addNet(net["name"], width, rows * cols, False, rows, cols)
        for ref in net.get("pins", []):
            pid = pin_ids.get((ref["instance"], ref["pin"]))
            if pid is not None:
                router.addPin2Net(pid, nidx)
    router.setGridStep(s * grid)
    router.setSymAxisX(s * int(sym_axis))
    router.setGridOffsetX(s * off[0])
    router.setGridOffsetY(s * off[1])
    for name in options.get("io_nets") or []:  # nets that leave the cell (MAGICAL: net.isIo())
        router.addIOPort(name)
    notify("progress", {"fraction": 0.3, "message": "Anaroute solve"})
    t0 = time.time()
    ok = router.solve(False)
    runtime = time.time() - t0
    if not ok:
        return {"wires": [], "vias": [], "unrouted": [n["name"] for n in problem["nets"]],
                "metrics": {"solver": "anaroute", "runtime_s": round(runtime, 3)},
                "messages": ["Anaroute failed to route the problem", _note(tech)] + origin_msgs
                + ["unrouted %s: %s" % (n, skipped[n]) for n in sorted(skipped)]}  # fmt: skip
    router.evaluate()
    metrics = {
        "solver": "anaroute",
        "runtime_s": round(runtime, 3),
        "anaroute_wire_length_um": router.computeTotalWireLength() / 2000.0,
        "anaroute_via_count": int(router.computeTotalViaCnt()),
    }
    router.writeLayoutGds(place_gds, route_gds, True)
    pin_boxes = [
        (net["name"], sh["layer"], sh["rect"])
        for net in nets
        for ref in net.get("pins", [])
        for sh in next((p for p in (inst_by_name.get(ref["instance"]) or {}).get("pins", []) if p["name"] == ref["pin"]), {"shapes": []})["shapes"]
    ]  # fmt: skip
    new = new_shapes(gdspy, tech, place_gds, route_gds)
    new, via_msgs, dropped = drop_redundant_vias(tech, new, pin_boxes, endcap)
    wires, vias = extract_routing(gdspy, tech, place_gds, route_gds, options, new, dropped)
    shapes = routed_shapes(gdspy, tech, place_gds, route_gds, new)
    unrouted = attribute_nets(tech, wires, vias, pin_boxes, shapes)
    messages = [_note(tech), "wire/via nets are inferred from touching pin shapes "
                "(Anaroute's GDS has no net names)"] + origin_msgs + via_msgs  # fmt: skip
    unrouted = sorted(set(unrouted) | set(skipped))
    messages += ["unrouted %s: %s" % (n, skipped[n]) for n in sorted(skipped)]
    loose = [w for w in wires if not w["net"]] + [v for v in vias if not v["net"]]
    if loose:  # a shape that reaches no pin cannot be attributed: report, do not draw
        messages.append("%d routed shape(s) touch no pin and were dropped" % len(loose))
        wires = [w for w in wires if w["net"]]
        vias = [v for v in vias if v["net"]]
    return {
        "wires": wires,
        "vias": vias,
        "unrouted": unrouted,
        "metrics": metrics,
        "shapes": shapes,
        "messages": messages,
    }


def _polys(gdspy, path):
    lib = gdspy.GdsLibrary()
    lib.read_gds(path)
    top = lib.top_level()[0]
    return top.get_polygons(by_spec=True)


def _bbox(poly):
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def new_shapes(gdspy, tech, place_gds, route_gds):
    """Rectangles (dbu) in the routed GDS that the placed GDS does not have: {(layer, dt): [box]}."""
    before = _polys(gdspy, place_gds)
    after = _polys(gdspy, route_gds)
    k = tech["dbu_per_um"]

    def key(poly):
        return tuple(sorted((round(x, 4), round(y, 4)) for x, y in poly))

    out = {}
    for spec, polys in after.items():
        old = set(key(p) for p in before.get(spec, []))
        boxes = [_bbox(p) for p in polys if key(p) not in old]
        if boxes:
            out[spec] = [tuple(int(round(v * k)) for v in b) for b in boxes]
    return out


def routed_shapes(gdspy, tech, place_gds, route_gds, new=None):
    """Every shape Anaroute added (metal and cuts) as IR shapes {layer, rect}, layer by name.
    `new` is `new_shapes` (after `drop_redundant_vias`) when the caller has it already."""
    names = dict(
        ((la["gds_layer"], la.get("gds_datatype", 0)), la["name"]) for la in tech["layers"]
    )
    names.update(((v["gds_layer"], v.get("gds_datatype", 0)), v["name"]) for v in tech["vias"])
    out = []
    if new is None:
        new = new_shapes(gdspy, tech, place_gds, route_gds)
    for spec, boxes in sorted(new.items()):
        if spec in names:
            for x1, y1, x2, y2 in boxes:
                out.append({"layer": names[spec], "rect": {"x1": x1, "y1": y1, "x2": x2, "y2": y2}})
    return out


def _touch(a, b):
    """Rectangles share area or an edge."""
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _overlap(a, b):
    """Rectangles share area."""
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _gap2(a, b):
    """Squared distance between two rectangles (0 when they touch or overlap)."""
    gx = max(a[0] - b[2], b[0] - a[2], 0)
    gy = max(a[1] - b[3], b[1] - a[3], 0)
    return gx * gx + gy * gy


def _pairs(boxes, reach, test):
    """Index pairs (i < j) of `boxes` for which `test(a, b)` holds, only looking at boxes whose
    x ranges are within `reach` of each other (a sweep over x)."""
    order = sorted(range(len(boxes)), key=lambda i: boxes[i][0])
    out = []
    for n, i in enumerate(order):
        for j in order[n + 1:]:
            if boxes[j][0] > boxes[i][2] + reach:
                break
            if test(boxes[i], boxes[j]):
                out.append((min(i, j), max(i, j)))
    return out


def _covered(box, rects):
    """True when the union of `rects` (x1, y1, x2, y2; integers) covers every point of `box`.
    Abutting and overlapping rectangles join, as the strips of a routed wire do."""
    x1, y1, x2, y2 = box
    near = [r for r in rects if r[0] < x2 and r[2] > x1 and r[1] < y2 and r[3] > y1]
    xs = sorted(set([x1, x2] + [v for r in near for v in (r[0], r[2]) if x1 < v < x2]))
    for lo, hi in zip(xs, xs[1:]):
        reach = y1  # the box is covered up to here in this x slab
        for r in sorted((r for r in near if r[0] <= lo and r[2] >= hi), key=lambda r: r[1]):
            if r[1] > reach:
                return False
            reach = max(reach, r[3])
            if reach >= y2:
                break
        if reach < y2:
            return False
    return True


def _enclosed(cut, metals, side, end):
    """The union of the rectangles `metals` encloses `cut` by `side` on all sides and by `end` on
    both ends of one axis (the via end cap): the cut grown by `side` in one axis and by the larger
    of `side` and `end` in the other lies completely inside the union."""
    big = max(side, end)
    return (_covered((cut[0] - big, cut[1] - side, cut[2] + big, cut[3] + side), metals)
            or _covered((cut[0] - side, cut[1] - big, cut[2] + side, cut[3] + big), metals))


def drop_redundant_vias(tech, new, pin_boxes, endcap=0):
    """Drop via arrays that duplicate another of the same net, only when that is provably safe.

    Anaroute routes a net it takes for self-symmetric twice, the second time mirrored about the
    axis it detected; when that axis is not compatible with the routing grid the mirror image of
    every via lands a few nm beside the original. The two cut arrays then overlap or sit closer
    than the cut spacing (V1.a / V1.b), although either one joins the same metal.

    `new` is `new_shapes` ({(layer, datatype): [box]}), `pin_boxes` [(net, layer, rect)]. Cuts of
    one array are neighbours in a row or column at exactly the cut spacing. Two arrays of the same
    net and cut layer conflict when a cut of one overlaps or is closer than the spacing to a cut of
    the other. Per group of conflicting arrays the one with most cuts (then the lowest-left one)
    is kept and the others are dropped, one by one, when
      - the connectivity of the metal and pin shapes of their net stays exactly the same without
        the cut (every shape of it stays connected, through the metal and the remaining cuts), and
      - every cut of the arrays it conflicts with, which stay, is enclosed by the metal of both
        its layers as the tech asks (side enclosure, end cap).
    Metal is never removed. The net comes from the pin shapes the connected shapes touch (Anaroute's
    GDS has no net names): a group touching no pin, or pins of two nets, is left as it is and so
    are arrays of different nets. Returns (new without the dropped cuts, messages, {spec: dropped
    cut boxes}); a conflict that stays gets a warning. The dropped cuts' metal pads stay, and
    `extract_routing` takes them as pads of the via that stays (it is given the dropped cuts).
    """
    layer_of = dict(((la["gds_layer"], la.get("gds_datatype", 0)), la["name"]) for la in tech["layers"])
    cut_of = dict(((v["gds_layer"], v.get("gds_datatype", 0)), v) for v in tech["vias"])
    # nodes: (kind "m" metal | "c" cut, layer or cut-layer name, box, net, spec, index in new[spec])
    nodes = []
    for net, layer, r in pin_boxes:
        nodes.append(("m", layer, (r["x1"], r["y1"], r["x2"], r["y2"]), net, None, None))
    for spec, boxes in new.items():
        if spec in layer_of:
            nodes += [("m", layer_of[spec], tuple(b), "", spec, i) for i, b in enumerate(boxes)]
        elif spec in cut_of:
            nodes += [("c", cut_of[spec]["name"], tuple(b), "", spec, i) for i, b in enumerate(boxes)]
    by_via = dict((v["name"], v) for v in tech["vias"])
    cuts_of = {}
    for i, n in enumerate(nodes):
        if n[0] == "c":
            cuts_of.setdefault(n[1], []).append(i)
    # conflicting cut pairs per cut layer: overlap, or closer than the spacing
    conflicts = []
    for name, idx in cuts_of.items():
        sp = by_via[name].get("cut_spacing") or 0
        pairs = _pairs([nodes[i][2] for i in idx], sp,
                       lambda a, b, sp=sp: _gap2(a, b) < sp * sp)  # fmt: skip
        conflicts += [(idx[a], idx[b]) for a, b in pairs]
    if not conflicts:
        return new, [], {}
    # connectivity graph of everything: metal touching metal of its layer, cut overlapping metal
    adj = dict((i, set()) for i in range(len(nodes)))
    layers = sorted(set(n[1] for n in nodes if n[0] == "m"))
    for layer in layers:
        idx = [i for i, n in enumerate(nodes) if n[0] == "m" and n[1] == layer]
        for a, b in _pairs([nodes[i][2] for i in idx], 0, _touch):
            adj[idx[a]].add(idx[b])
            adj[idx[b]].add(idx[a])
    for name, idx in cuts_of.items():
        d = by_via[name]
        for lay in (d["lower"], d["upper"]):
            mi = [i for i, n in enumerate(nodes) if n[0] == "m" and n[1] == lay]
            boxes = [nodes[i][2] for i in idx] + [nodes[i][2] for i in mi]
            for a, b in _pairs(boxes, 0, _overlap):
                if (a < len(idx)) != (b < len(idx)):
                    c, m = (idx[a], mi[b - len(idx)]) if a < len(idx) else (idx[b], mi[a - len(idx)])
                    adj[c].add(m)
                    adj[m].add(c)
    comp = {}
    for i in adj:
        if i in comp:
            continue
        comp[i], stack = i, [i]
        while stack:
            for j in adj[stack.pop()]:
                if j not in comp:
                    comp[j] = i
                    stack.append(j)
    nets = {}
    for i, n in enumerate(nodes):
        if n[3]:
            nets.setdefault(comp[i], set()).add(n[3])
    members = {}
    for i, c in comp.items():
        members.setdefault(c, []).append(i)

    def connected(root, gone):
        """All metal nodes of the component of `root` stay one piece without the cuts `gone`."""
        metals = [i for i in members[root] if nodes[i][0] == "m"]
        seen, stack = {metals[0]}, [metals[0]]
        while stack:
            for j in adj[stack.pop()]:
                if j not in gone and j not in seen:
                    seen.add(j)
                    stack.append(j)
        return all(i in seen for i in metals)

    def arrays_of(cuts, name):
        """Group `cuts` (node indices) into arrays: aligned neighbours at exactly the spacing."""
        sp = by_via[name].get("cut_spacing") or 0
        parent = dict((i, i) for i in cuts)

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def neighbours(a, b):
            gx = max(a[0] - b[2], b[0] - a[2])
            gy = max(a[1] - b[3], b[1] - a[3])
            return (gx == sp and gy <= 0 and min(a[3], b[3]) - max(a[1], b[1]) > 0) or (
                gy == sp and gx <= 0 and min(a[2], b[2]) - max(a[0], b[0]) > 0
            )

        for a, b in _pairs([nodes[i][2] for i in cuts], sp, neighbours):
            parent[find(cuts[a])] = find(cuts[b])
        groups = {}
        for i in cuts:
            groups.setdefault(find(i), []).append(i)
        return sorted(groups.values(), key=lambda g: (-len(g), min(nodes[i][2][:2] for i in g)))

    def um(v):
        return "%g" % (v / float(tech["dbu_per_um"]))

    def where(arr):
        xs = [nodes[i][2] for i in arr]
        return "(%s, %s)" % (
            um((min(b[0] for b in xs) + max(b[2] for b in xs)) // 2),
            um((min(b[1] for b in xs) + max(b[3] for b in xs)) // 2),
        )

    gone = set()
    msgs = []
    conflicting = set()
    for a, b in conflicts:
        conflicting.update((a, b))
    for name, idx in sorted(cuts_of.items()):
        d = by_via[name]
        sp = d.get("cut_spacing") or 0
        usable = {}
        for c in set(i for i in idx if i in conflicting):
            root = comp[c]
            if len(nets.get(root, ())) == 1:
                usable.setdefault(root, []).append(c)
        for root, cs in sorted(usable.items()):
            net = next(iter(nets[root]))
            arrays = arrays_of([i for i in members[root] if nodes[i][0] == "c" and nodes[i][1] == name], name)
            of = {}
            for k, arr in enumerate(arrays):
                for i in arr:
                    of[i] = k
            clash = dict((k, set()) for k in range(len(arrays)))
            for a, b in conflicts:
                if a in of and b in of and of[a] != of[b] and comp[a] == root == comp[b]:
                    clash[of[a]].add(of[b])
                    clash[of[b]].add(of[a])
            kept = set(range(len(arrays)))
            refused = {}
            for k in reversed(range(len(arrays))):  # least preferred array first
                rivals = sorted(r for r in clash[k] if r in kept)
                if not rivals or k not in kept:
                    continue
                arr = arrays[k]
                reason = None
                if not connected(root, gone | set(arr)):
                    reason = "it joins metal that the other array does not"
                else:
                    for r in rivals:
                        for i in arrays[r]:
                            for lay, side, end in (
                                (d["lower"], d.get("enclosure_lower") or 0,
                                 max(d.get("endcap_lower") or 0, endcap)),
                                (d["upper"], d.get("enclosure_upper") or 0,
                                 max(d.get("endcap_upper") or 0, endcap)),
                            ):  # fmt: skip
                                metals = [nodes[j][2] for j in members[root]
                                          if nodes[j][0] == "m" and nodes[j][1] == lay]  # fmt: skip
                                if not _enclosed(nodes[i][2], metals, side, end):
                                    reason = "the array that stays is not enclosed by %s" % lay
                if reason:
                    refused[k] = (reason, rivals[0])
                    continue
                gone.update(arr)
                kept.discard(k)
                msgs.append("removed a redundant %s array of net %s at %s (%d cut(s)): it overlaps "
                            "or is closer than the cut spacing (%s um) to the array at %s, which "
                            "joins the same metal (connectivity and enclosure unchanged)"
                            % (name, net, where(arr), len(arr), um(sp), where(arrays[rivals[0]])))  # fmt: skip
            pairs = {}
            for k, (reason, rival) in sorted(refused.items()):
                if k in kept and rival in kept:  # the conflict is still there
                    pairs.setdefault((min(k, rival), max(k, rival)), []).append(reason)
            for (a, b), reasons in sorted(pairs.items()):
                msgs.append("warning: %s arrays of net %s at %s and %s overlap or are closer "
                            "than the cut spacing (%s um) and were left: %s"
                            % (name, net, where(arrays[a]), where(arrays[b]), um(sp), "; ".join(reasons)))  # fmt: skip
    if not gone:
        return new, msgs, {}
    out, removed = {}, {}
    drop = dict()
    for i in gone:
        drop.setdefault(nodes[i][4], set()).add(nodes[i][5])
    for spec, boxes in new.items():
        out[spec] = [b for k, b in enumerate(boxes) if k not in drop.get(spec, ())]
        if spec in drop:
            removed[spec] = [b for k, b in enumerate(boxes) if k in drop[spec]]
    return out, msgs, removed


def _cluster_cuts(cuts, spacing):
    """Group cut rectangles that are neighbours (gap <= spacing + 5 dbu); one via per group."""
    parent = list(range(len(cuts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(cuts)):
        for j in range(i + 1, len(cuts)):
            a, b = cuts[i], cuts[j]
            gx = max(a[0] - b[2], b[0] - a[2], 0)
            gy = max(a[1] - b[3], b[1] - a[3], 0)
            if max(gx, gy) <= spacing + 5 and min(gx, gy) == 0:
                parent[find(i)] = find(j)
    groups = {}
    for i, c in enumerate(cuts):
        groups.setdefault(find(i), []).append(c)
    out = []
    for g in groups.values():
        x1, y1 = min(c[0] for c in g), min(c[1] for c in g)
        x2, y2 = max(c[2] for c in g), max(c[3] for c in g)
        out.append(((x1 + x2) // 2, (y1 + y2) // 2, (x1, y1, x2, y2)))
    return out


def extract_routing(gdspy, tech, place_gds, route_gds, options=None, new=None, dropped=None):
    """Wires and vias of the routed GDS (shapes absent from the placed GDS), as IR wires and vias.

    Anaroute draws each via as its cut(s) with a metal pad per layer, and patches small notches:
    cut rectangles are clustered into one via each, metal rectangles around a via centre are
    pads and thin ones are patches (both dropped); every other metal rectangle is a wire (centre
    line along its long side, its short side as the width). Wire ends that touch a pad or a
    perpendicular wire are snapped to the via centre / the wire's centre line, so the centre
    lines connect the way the metal does.
    """
    if new is None:
        new = new_shapes(gdspy, tech, place_gds, route_gds)
    layers = dict(((la["gds_layer"], la.get("gds_datatype", 0)), la) for la in tech["layers"])
    cut_defs = dict(((v["gds_layer"], v.get("gds_datatype", 0)), v) for v in tech["vias"])
    vias = []
    pad_box = []  # per via: the largest rectangle a pad of it can be (cuts plus the overhang)
    endcap = (options or {}).get("via_endcap") or 0
    for spec, boxes in new.items():
        vd = cut_defs.get(spec)
        if vd is None:
            continue
        slack = max(vd.get("enclosure_lower") or 0, vd.get("enclosure_upper") or 0, endcap) + 5
        sp = vd.get("cut_spacing") or 0
        for cx, cy, bb in _cluster_cuts(boxes, sp):
            vias.append({"net": "", "via": vd["name"], "x": cx, "y": cy})
            # the pad of a dropped (redundant) array next to this via is a pad of it too
            ghost = [g for g in (dropped or {}).get(spec, []) if _gap2(g, bb) < sp * sp]
            bb = (min([bb[0]] + [g[0] for g in ghost]), min([bb[1]] + [g[1] for g in ghost]),
                  max([bb[2]] + [g[2] for g in ghost]), max([bb[3]] + [g[3] for g in ghost]))  # fmt: skip
            pad_box.append((bb[0] - slack, bb[1] - slack, bb[2] + slack, bb[3] + slack))
    tol = 2
    wires, wire_boxes, pads = [], [], []
    for spec, boxes in new.items():
        lay = layers.get(spec)
        if lay is None:
            continue
        adjacent = [(v, pb) for v, pb in zip(vias, pad_box)
                    if lay["name"] in (_by(tech, v["via"])["lower"], _by(tech, v["via"])["upper"])]  # fmt: skip
        for x1, y1, x2, y2 in boxes:
            centres = [v for v, pb in adjacent
                       if x1 - tol <= v["x"] <= x2 + tol and y1 - tol <= v["y"] <= y2 + tol
                       and pb[0] <= x1 and pb[1] <= y1 and x2 <= pb[2] and y2 <= pb[3]]  # fmt: skip
            if centres:
                pads.append((lay["name"], (x1, y1, x2, y2), centres))
                continue
            w, h = x2 - x1, y2 - y1
            if min(w, h) < 0.75 * lay["width"]:
                continue  # a patch Anaroute adds to fix a notch or minimum area
            horiz = w >= h
            width = h if horiz else w
            cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
            pts = [[x1, cy], [x2, cy]] if horiz else [[cx, y1], [cx, y2]]
            wires.append({"net": "", "layer": lay["name"], "points": pts, "width": width,
                          "_axis": 0 if horiz else 1})  # fmt: skip
            wire_boxes.append((x1, y1, x2, y2))
    _snap_ends(wires, wire_boxes, pads, tol)
    for w in wires:
        w["points"] = [{"x": int(p[0]), "y": int(p[1])} for p in w["points"]]
        del w["_axis"]
    return wires, vias


def _by(tech, via_name):
    return next(v for v in tech["vias"] if v["name"] == via_name)


def _snap_ends(wires, boxes, pads, tol):
    """Move each wire end that touches a pad to its via centre, else onto a crossing wire."""
    for wi, w in enumerate(wires):
        axis = w["_axis"]
        for ei in (0, 1):
            e = w["points"][ei]
            done = False
            for layer, (x1, y1, x2, y2), centres in pads:
                if (
                    layer == w["layer"]
                    and x1 - tol <= e[0] <= x2 + tol
                    and y1 - tol <= e[1] <= y2 + tol
                ):
                    e[axis] = min(centres, key=lambda v: abs(v["xy"[axis]] - e[axis]))["xy"[axis]]
                    done = True
                    break
            if done:
                continue
            for oj, o in enumerate(wires):
                if oj == wi or o["layer"] != w["layer"] or o["_axis"] == axis:
                    continue
                x1, y1, x2, y2 = boxes[oj]
                if x1 - tol <= e[0] <= x2 + tol and y1 - tol <= e[1] <= y2 + tol:
                    e[axis] = o["points"][0][1 - o["_axis"]]
                    break


def attribute_nets(tech, wires, vias, pin_boxes, shapes=None):
    """Name the net of every extracted wire/via: Anaroute's GDS carries no net names, so shapes
    are grouped by touching (same layer) and via overlap, and a group takes the net of the pin
    shapes in it. `pin_boxes` is [(net, layer, {x1,y1,x2,y2})]; shapes of groups without a pin
    keep the empty net. `shapes` ([{layer, rect}], the metal and cuts Anaroute drew) joins the
    groups by the real geometry, not only by the centre lines. Returns the nets whose pin shapes
    fall into more than one group (open)."""
    nodes = []  # (layer, x1, y1, x2, y2, net)
    for net, layer, r in pin_boxes:
        nodes.append((layer, r["x1"], r["y1"], r["x2"], r["y2"], net))
    for w in wires:
        (a, b), h = w["points"], w["width"] / 2.0
        hx, hy = (0, h) if a["y"] == b["y"] else (h, 0)  # half-extent across the wire
        nodes.append((w["layer"], min(a["x"], b["x"]) - hx, min(a["y"], b["y"]) - hy,
                      max(a["x"], b["x"]) + hx, max(a["y"], b["y"]) + hy, ""))  # fmt: skip
    cuts = []
    by_cut = dict((v["name"], v) for v in tech["vias"])
    for sh in shapes or []:
        r = sh["rect"]
        if sh["layer"] in by_cut:
            cuts.append((sh["layer"], r["x1"], r["y1"], r["x2"], r["y2"]))
        else:
            nodes.append((sh["layer"], r["x1"], r["y1"], r["x2"], r["y2"], ""))
    parent = list(range(len(nodes) + len(vias) + len(cuts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        parent[find(i)] = find(j)

    for i in range(len(nodes)):
        for j in range(i + 1, len(nodes)):
            a, b = nodes[i], nodes[j]
            if a[0] == b[0] and a[1] <= b[3] and b[1] <= a[3] and a[2] <= b[4] and b[2] <= a[4]:
                union(i, j)
    for vi, via in enumerate(vias):
        d = by_cut[via["via"]]
        for i, n in enumerate(nodes):
            if (
                n[0] in (d["lower"], d["upper"])
                and n[1] <= via["x"] <= n[3]
                and n[2] <= via["y"] <= n[4]
            ):
                union(len(nodes) + vi, i)
    for ci, c in enumerate(cuts):  # a cut joins the metal above and below it that it overlaps
        d = by_cut[c[0]]
        for i, n in enumerate(nodes):
            if (
                n[0] in (d["lower"], d["upper"])
                and n[1] <= c[3]
                and c[1] <= n[3]
                and n[2] <= c[4]
                and c[2] <= n[4]
            ):
                union(len(nodes) + len(vias) + ci, i)
    group_net = {}
    for i, n in enumerate(nodes):
        if n[5]:
            group_net[find(i)] = n[5]
    for wi, w in enumerate(wires):
        w["net"] = group_net.get(find(len(pin_boxes) + wi), "")
    for vi, via in enumerate(vias):
        via["net"] = group_net.get(find(len(nodes) + vi), "")
    groups = {}
    for i, (net, _layer, _r) in enumerate(pin_boxes):
        groups.setdefault(net, set()).add(find(i))
    return sorted(net for net, g in groups.items() if len(g) > 1)


# ---------------------------------------------------------------- plugin table and protocol

PLUGINS = {
    "magical.ideaplace": {
        "kind": "placer",
        "description": "MAGICAL IdeaPlaceEx analog placer (mock TSMC40-like tech and IHP SG13G2)",
        "run": run_ideaplace,
        "options_schema": {
            "title": "IdeaPlaceOptions",
            "type": "object",
            "properties": {
                "grid_step_nm": {"type": ["integer", "null"], "default": None, "description": "Placement grid (nm); default: first routing layer track pitch"},
                "halo_um": {"type": "number", "default": 0, "minimum": 0, "description": "Every cell shape grown by this many um on all four sides"},
                "threads": {"type": "integer", "default": 1, "minimum": 1},
                "simple_tech_file": {"type": ["string", "null"], "default": None},
            },
        },
    },
    "magical.anaroute": {
        "kind": "router",
        "description": "MAGICAL Anaroute analog router (mock TSMC40-like tech and IHP SG13G2)",
        "run": run_anaroute,
        "options_schema": {
            "title": "AnarouteOptions",
            "type": "object",
            "properties": {
                "grid_step_nm": {"type": ["integer", "null"], "default": None},
                "symmetry_axis_nm": {"type": ["integer", "null"], "default": None, "description": "Vertical symmetry axis x (nm); default: region centre"},
                "via_cuts": {"type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 2, "maxItems": 2, "default": [1, 2], "description": "Cuts per via as [rows, columns]; single cuts are used when a pin cannot take that pad"},
                "io_nets": {"type": "array", "items": {"type": "string"}, "default": [], "description": "Nets that are cell ports (Anaroute addIOPort)"},
            },
        },
    },
}  # fmt: skip


def result(id_, value):
    return {"jsonrpc": "2.0", "id": id_, "result": value}


def error(id_, code, message, data=None):
    err = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": id_, "error": err}


class Host(object):
    def __init__(self, name, out):
        if name not in PLUGINS:
            raise HostError("unknown plugin %r (have: %s)" % (name, ", ".join(sorted(PLUGINS))))
        self.name = name
        self.spec = PLUGINS[name]
        self.out = out

    def send(self, msg):
        self.out.write((json.dumps(msg, separators=(",", ":")) + "\n").encode())
        self.out.flush()

    def notify(self, method, params):
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def handle(self, msg):
        """Serve one message; False after `shutdown`."""
        id_ = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}
        try:
            if method == "describe":
                self.send(result(id_, {
                    "name": self.name, "kind": self.spec["kind"], "version": VERSION,
                    "description": self.spec["description"],
                    "options_schema": self.spec["options_schema"],
                }))  # fmt: skip
            elif method == "run":
                dump = os.environ.get("AICDO_MAGICAL_HOST_DUMP")  # save the request (debugging)
                if dump:
                    with open(dump, "w") as f:
                        json.dump(msg, f)
                res = self.spec["run"](
                    params["request"],
                    params.get("options") or {},
                    params.get("ctx") or {},
                    self.notify,
                )
                self.send(result(id_, res))
            elif method == "shutdown":
                self.send(result(id_, True))
                return False
            else:
                self.send(error(id_, -32601, "unknown method %r" % (method,)))
        except Exception as exc:
            self.send(
                error(id_, -32000, "%s: %s" % (type(exc).__name__, exc), traceback.format_exc())
            )
        return True

    def serve(self, stdin):
        for line in stdin:
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except ValueError as exc:
                self.send(error(None, -32700, str(exc)))
                continue
            if not self.handle(msg):
                break


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    name = None
    if "--name" in argv:
        name = argv[argv.index("--name") + 1]
    if not name:
        sys.stderr.write("usage: plugin_host.py --name NAME\n")
        return 2
    # MAGICAL's C++ code prints to fd 1: keep the protocol on a private copy of it
    log_file = os.environ.get("AICDO_MAGICAL_HOST_LOG")  # keep the full tool output (debugging)
    if log_file:
        os.dup2(os.open(log_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644), 2)
    proto = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    Host(name, proto).serve(sys.stdin)
    return 0


if __name__ == "__main__":
    sys.exit(main())
