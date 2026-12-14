# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.
# Style follows the BAG3 digital library's InvCore (Apache-2.0, Blue Cheetah Analog Design Inc.).

"""One device row of a template as a cell of its own, for place-and-route by other tools.

`RowCore` draws what BAG's templates draw inside one row, driven by a description instead of a
fixed circuit: the row's transistors left to right (`seg` fingers each, `min_sep_col` apart, as
`ota_5t` / `comp_strongarm` place a row), the wiring of every net that stays inside the row and
the supply rail of the row (the sources on the bulk net).  A net that connects outside the row is
a **pin** on the wire that joins its terminals, the bulk net's pin is the
Metal2 rail.  Nothing joins one row to another: a placer and router of another backend does that.

Wrap it in `aicdo_bag_analog.layout.mos_device.MOSDeviceWrapper` (`taps`: both | one | none,
`bulk`: the bulk net, `rail_in_core: true`) for the substrate / N-well taps, which are joined to
the rail with metal.

Parameters of `RowCore`:

* `pinfo`: the place info with one row; it needs one `sig` wire per net that has a gate in the row
  below the devices, one `sig` wire per net on a drain or source (the bulk net's sources go to
  the `sup` rail) above them, and the `sup` track (below an NMOS row, above a PMOS row);
* `devices`: the transistors in layout order, each `{name, seg, w, d, g, s}` (`w` per finger in
  resolution units, `d`, `g`, `s` the nets);
* `rail`: the bulk net (the rail's pin name);
* `pins`: the nets that are pins (every net on a drain, gate or source that connects outside the
  row).
"""

from typing import Any, Dict, List, Optional, Type

from bag.design.module import Module
from bag.layout.routing.base import WireArray
from bag.layout.template import TemplateDB
from bag.util.immutable import Param
from xbase.layout.enum import MOSWireType
from xbase.layout.mos.base import MOSBase, MOSBasePlaceInfo

from ._util import HmSpec, ihp_m2_pin, route_nets

G, DS = MOSWireType.G, MOSWireType.DS


class RowCore(MOSBase):
    """The transistors of one row with the in-row wiring, the rail and the pins (see module)."""

    def __init__(self, temp_db: TemplateDB, params: Param, **kwargs: Any) -> None:
        MOSBase.__init__(self, temp_db, params, **kwargs)

    @classmethod
    def get_schematic_class(cls) -> Optional[Type[Module]]:
        return None  # the netlist of a row is written by aicdo (a subcircuit of its devices)

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            pinfo="The MOSBasePlaceInfo object (one row).",
            devices="Transistors left to right: {name, seg, w, d, g, s}.",
            rail="The bulk net: the sources on it join the row's sup rail (its pin).",
            pins="Nets that connect outside the row (they are pins).",
        )

    @classmethod
    def get_default_param_values(cls) -> Dict[str, Any]:
        return dict()

    def draw_layout(self) -> None:
        pinfo = MOSBasePlaceInfo.make_place_info(self.grid, self.params["pinfo"])
        self.draw_base(pinfo)
        devs: List[Any] = list(self.params["devices"])
        rail: str = self.params["rail"]
        pin_nets = set(self.params["pins"])
        ridx = 0
        sep = self.min_sep_col

        ports: Dict[str, Any] = {}
        col = 0
        for d in devs:
            ports[d["name"]] = self.add_mos(ridx, col, d["seg"], w=d["w"])
            col += d["seg"] + sep
        self.set_mos_size()

        # terminals per net: gate wires (below the row), drain / source wires (above it); the
        # sources on the bulk net go to the rail instead
        gate: Dict[str, List[WireArray]] = {}
        dsrc: Dict[str, List[WireArray]] = {}
        rail_src: List[WireArray] = []
        for d in devs:
            p = ports[d["name"]]
            gate.setdefault(d["g"], []).append(p.g)
            dsrc.setdefault(d["d"], []).append(p.d)
            if d["s"] == rail:
                rail_src.append(p.s)
            else:
                dsrc.setdefault(d["s"], []).append(p.s)
        specs: Dict[str, List[HmSpec]] = {}
        for i, (net, pins) in enumerate(gate.items()):
            specs.setdefault(net, []).append((ridx, G, i, pins))
        for i, (net, pins) in enumerate(dsrc.items()):
            specs.setdefault(net, []).append((ridx, DS, i, pins))

        for net, wire in route_nets(self, specs).items():
            if net in pin_nets:
                pin = ihp_m2_pin(self, wire) if wire.layer_id == self.conn_layer + 1 else wire
                self.add_pin(net, pin)

        if rail_src:
            top = not self.get_row_info(ridx).row_type.is_pwell  # a PMOS row's rail is above
            xr = self.bound_box.xh
            self.add_pin(
                rail,
                self.connect_to_tracks(
                    rail_src, self.get_track_id(ridx, top, "sup"), track_lower=0, track_upper=xr
                ),
            )
        self.sch_params = dict()
