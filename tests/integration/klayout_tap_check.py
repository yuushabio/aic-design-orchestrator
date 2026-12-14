# Run with:  klayout -b -r klayout_tap_check.py -rd gds=<file.gds> -rd cell=<top>
# Direct tap check on an IHP SG13G2 layout, independent of LVS: every substrate tap (p+ Activ
# without gate poly, inside pSD) and every well tap (n+ Activ without gate poly, outside pSD) must
# be joined by metal (Cont, Metal1-3, Via1-2) to the net labelled VSS / VDD; no net may hold both
# kinds of tap.  Prints one `RESULT ...` line (JSON) and exits 1 when a check fails.
import json
import sys

import klayout.db as db  # type: ignore[import-not-found]

# gds / cell come from -rd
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

tap = activ.not_interacting(poly)
tap_p = tap.interacting(psd)  # substrate taps (VSS)
tap_n = tap.not_interacting(psd)  # N-well taps (VDD)
l2n.register(tap_p, "tap_p")
l2n.register(tap_n, "tap_n")

for a, b in (
    (tap_p, cont),
    (tap_n, cont),
    (cont, m1),
    (m1, v1),
    (v1, m2),
    (m2, v2),
    (v2, m3),
    (m1, t1),
    (m2, t2),
    (m3, t3),
):
    l2n.connect(a, b)
l2n.extract_netlist()

nets: list[tuple[str, dict[str, int]]] = []  # (label, tap counts) of every supply or tap net
for net in l2n.netlist().circuit_by_name(CELL).each_net():
    n_p = l2n.shapes_of_net(net, tap_p, True).count()
    n_n = l2n.shapes_of_net(net, tap_n, True).count()
    if n_p or n_n or net.name in ("VDD", "VSS"):
        nets.append((net.name or net.expanded_name(), {"tap_p": n_p, "tap_n": n_n}))

total_p = tap_p.merged().count()
total_n = tap_n.merged().count()
errors = []
if total_p == 0:
    errors.append("no substrate taps drawn")
names = [n for n, _ in nets]
if total_n == 0 and "VDD" in names:
    errors.append("no well taps drawn")
for sup in ("VDD", "VSS"):
    if names.count(sup) > 1:  # same label on several nets: only an implicit join would hide it
        errors.append(f"{sup} is split into {names.count(sup)} unconnected nets")
for name, c in nets:
    if c["tap_p"] and c["tap_n"]:
        errors.append(f"net {name} holds substrate and well taps (VDD-VSS short)")
    if c["tap_p"] and name != "VSS":
        errors.append(f"substrate tap on net {name}, not VSS")
    if c["tap_n"] and name != "VDD":
        errors.append(f"well tap on net {name}, not VDD")
res = {"substrate_taps": total_p, "well_taps": total_n, "nets": nets, "errors": errors}
print("RESULT " + json.dumps(res))
sys.exit(1 if errors else 0)
