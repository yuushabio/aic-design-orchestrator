# Run with:  klayout -b -r klayout_tie_check.py -rd gds=<file.gds> -rd cell=<top>
# Metal connectivity of the source / drain diffusion and the bulk taps of an IHP SG13G2 cell, read
# from the layout alone (independent of LVS): the nets of Cont, Metal1-3 and Via1-2 joined with
# the diffusion pieces beside a gate ("sd": Activ not covered by GatPoly, touching it), the
# substrate taps (p+ Activ without gate poly, inside pSD), the well taps (n+ Activ without gate
# poly, outside pSD) and the gates.  Prints one `RESULT ...` line (JSON): a list of the nets
# that hold any of these, each with its pin labels (text on the label datatype 25 of Metal1-3)
# and the counts `{"sd", "tap_p", "tap_n", "gate"}` of its shapes.  Exits 0.
import json

import klayout.db as db  # type: ignore[import-not-found]

GDS = globals()["gds"]
CELL = globals()["cell"]

ly = db.Layout()
ly.read(GDS)
top = ly.cell(CELL)
l2n = db.LayoutToNetlist(db.RecursiveShapeIterator(ly, top, []))


def layer(num: int, dt: int = 0) -> db.Region:
    idx = ly.find_layer(num, dt)
    if idx is None:
        idx = ly.insert_layer(db.LayerInfo(num, dt))
    return l2n.make_layer(idx, f"L{num}_{dt}")


def text_layer(num: int, dt: int) -> db.Region:
    idx = ly.find_layer(num, dt)
    if idx is None:
        idx = ly.insert_layer(db.LayerInfo(num, dt))
    return l2n.make_text_layer(idx, f"T{num}_{dt}")


activ, poly, psd = layer(1), layer(5), layer(14)
cont, m1, v1, m2, v2, m3 = layer(6), layer(8), layer(19), layer(10), layer(29), layer(30)
t1, t2, t3 = text_layer(8, 25), text_layer(10, 25), text_layer(30, 25)

diff = activ.not_inside(poly) - poly  # Activ minus the gates
sd = diff.interacting(poly)
tap = activ.not_interacting(poly)
tap_p = tap.interacting(psd)
tap_n = tap.not_interacting(psd)
gate = activ & poly
for name, reg in (("sd", sd), ("tap_p", tap_p), ("tap_n", tap_n), ("gate", gate)):
    l2n.register(reg, name)

for a, b in (
    (gate, poly), (sd, cont), (tap_p, cont), (tap_n, cont), (poly, cont), (cont, m1), (m1, v1),
    (v1, m2), (m2, v2), (v2, m3), (m1, t1), (m2, t2), (m3, t3),
):
    l2n.connect(a, b)
l2n.extract_netlist()

nets = []
for net in l2n.netlist().circuit_by_name(CELL).each_net():
    counts = {
        "sd": l2n.shapes_of_net(net, sd, True).count(),
        "tap_p": l2n.shapes_of_net(net, tap_p, True).count(),
        "tap_n": l2n.shapes_of_net(net, tap_n, True).count(),
        "gate": l2n.shapes_of_net(net, gate, True).count(),
    }
    if any(counts.values()):
        nets.append({"labels": sorted(net.name.split(",")) if net.name else [], **counts})
print("RESULT " + json.dumps(nets))
