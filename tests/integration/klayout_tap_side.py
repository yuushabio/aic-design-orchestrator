# Run with:  klayout -b -r klayout_tap_side.py -rd gds=<file.gds> -rd cell=<top>
# Where the bulk taps of an IHP SG13G2 cell are relative to its transistors: a tap is p+ / n+ Activ
# without gate poly, a transistor's gate is GatPoly over Activ.  Prints one `RESULT ...` line (JSON)
# `{"left": n, "right": n, "inside": n}`: the taps left of, right of and between the gates (Activ
# polygons merged, a tap column counts once).
import json

import klayout.db as db  # type: ignore[import-not-found]

GDS = globals()["gds"]
CELL = globals()["cell"]

ly = db.Layout()
ly.read(GDS)
top = ly.cell(CELL)


def region(num: int, dt: int = 0) -> db.Region:
    idx = ly.find_layer(num, dt)
    return db.Region() if idx is None else db.Region(top.begin_shapes_rec(idx))


activ, poly = region(1).merged(), region(5).merged()
gates = poly & activ
taps = activ.not_interacting(poly)
gx0 = min(g.bbox().left for g in gates.each())
gx1 = max(g.bbox().right for g in gates.each())
counts = {"left": 0, "right": 0, "inside": 0}
res: dict[str, object] = {"gate_x": [gx0, gx1]}
for t in taps.each():
    c = t.bbox().center().x
    counts["left" if c < gx0 else "right" if c > gx1 else "inside"] += 1
res.update(counts)
print("RESULT " + json.dumps(res))
