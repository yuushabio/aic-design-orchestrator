# SPDX-License-Identifier: Apache-2.0
# Copyright aicdo contributors.  This package is aicdo's own code, not part of BAG.
# Style follows the BAG3 digital library's InvCore (Apache-2.0, Blue Cheetah Analog Design Inc.).

"""A single MOS transistor as a cell of its own, for place-and-route by other tools.

The cell is one row with one transistor of `seg` fingers.  Its terminals are separate pins,
`D`, `G`, `S` and `B`; nothing is connected to anything else: no supply rails join the source and
the bulk (unless `tie_source`, below), so another placer and router can connect the cell's pins
as the design's netlist says.
`B` is the substrate (NMOS) or N-well (PMOS) tap rail.  Wrap it in
`aicdo_bag_analog.layout.tapped.TapWrapper` with `draw_taps: true` and `pwr_gnd_list` naming the
bulk pin (see `specs_gen/mos_device`); the taps are then tied to the `B` rail with metal.

With `tie_source` (a device whose source and bulk are on one net) the source is wired to the
row's `sup` rail inside the cell, the way the templates wire a source to the supply, and the
wrapper joins the taps to that rail (`bulk: S`, `rail_in_core: true`): source and bulk are the one
pin `S`, there is no `B` pin.
"""

import json
from typing import Any, Dict, List, Optional, Type, cast

from pybag.enum import MinLenMode

from bag.design.database import ModuleDB
from bag.design.module import Module
from bag.layout.routing.base import TrackID, WireArray
from bag.layout.template import TemplateDB
from bag.util.immutable import Param
from bag.util.importlib import import_class
from xbase.layout.enum import MOSWireType
from xbase.layout.mos.base import MOSBase, MOSBasePlaceInfo

from ._util import ihp_m2_pin
from .tapped import TapWrapper, _sup_track


class _MOSDeviceCore(MOSBase):
    """One transistor in one row; the row needs a `sig` wire below it (the gate), two above it
    (drain, source) and a `sup` wire for the bulk rail (below an NMOS row, above a PMOS row)."""

    #: name of the schematic cell (netlist_info/<name>.yaml)
    sch_name = ""

    def __init__(self, temp_db: TemplateDB, params: Param, **kwargs: Any) -> None:
        MOSBase.__init__(self, temp_db, params, **kwargs)

    @classmethod
    def get_schematic_class(cls) -> Optional[Type[Module]]:
        # noinspection PyTypeChecker
        return ModuleDB.get_schematic_class("aicdo_bag_analog", cls.sch_name)

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            pinfo="The MOSBasePlaceInfo object (one row).",
            seg="fingers of the transistor.",
            w="device width, 0 for the row width.",
            tie_source="True: the source is the row's `sup` rail (pin `S`) the taps join.",
        )

    @classmethod
    def get_default_param_values(cls) -> Dict[str, Any]:
        return dict(w=0, tie_source=False)

    def draw_layout(self) -> None:
        pinfo = MOSBasePlaceInfo.make_place_info(self.grid, self.params["pinfo"])
        self.draw_base(pinfo)

        seg: int = self.params["seg"]
        w: int = self.params["w"]
        ridx = 0

        m = self.add_mos(ridx, 0, seg, w=w)
        self.set_mos_size()

        hm_layer = self.conn_layer + 1
        tr_w = self.tr_manager.get_width(hm_layer, "sig")

        def hm(wtype: MOSWireType, idx: int) -> TrackID:
            return TrackID(hm_layer, self.get_track_index(ridx, wtype, "sig", idx), tr_w)

        # Expose the wires that join the fingers directly as routing pins.
        mlm = MinLenMode.MIDDLE
        pins = [("G", m.g, MOSWireType.G, 0), ("D", m.d, MOSWireType.DS, 0)]
        if not self.params["tie_source"]:
            pins.append(("S", m.s, MOSWireType.DS, 1))
        for name, port, wtype, idx in pins:
            wire = self.connect_to_tracks(port, hm(wtype, idx), min_len_mode=mlm)
            self.add_pin(name, ihp_m2_pin(self, wire))

        row = self.get_row_info(ridx)
        if self.params["tie_source"]:
            # the source goes to the row's rail (as the templates' sources go to the supply); the
            # wrapper draws the taps and joins them to this rail, so S and B are one net
            top = not row.row_type.is_pwell  # a PMOS row's rail is above
            rail = self.connect_to_tracks(
                m.s, self.get_track_id(ridx, top, "sup"),
                track_lower=0, track_upper=self.bound_box.xh,
            )
            self.add_pin("S", rail)
        self.sch_params = dict(
            lch=self.place_info.lch,
            w=w or row.width,
            th=row.threshold,
            seg=seg,
        )


class NMOSDeviceCore(_MOSDeviceCore):
    sch_name = "nmos_device"


class PMOSDeviceCore(_MOSDeviceCore):
    sch_name = "pmos_device"


class DeviceTapCell(MOSBase):
    """The device with the bulk taps the `taps` mode asks for, joined to the pin named `bulk`.

    * both: two tap columns joined by a Metal2 bulk wire.
    * one: one tap column, on the side `tap_side` names (left | right), with a local bulk pin.
    * none: an unlaid bulk terminal, to be tied through the substrate or well.

    Row cells keep their in-row supply rail and join the taps to it.
    """

    def __init__(self, temp_db: TemplateDB, params: Param, **kwargs: Any) -> None:
        MOSBase.__init__(self, temp_db, params, **kwargs)
        self._sch_cls: Optional[Type[Module]] = None
        self._core: Optional[MOSBase] = None

    @property
    def core(self) -> Optional[MOSBase]:
        return self._core

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(
            cls_name="wrapped class name.",
            params="parameters for the wrapped class.",
            taps="both | one | none.",
            bulk="name of the bulk pin.",
            rail_in_core="True when the core draws the bulk rail and its pin (a row cell).",
            tap_side="side of the tap column with taps=one: left | right.",
        )

    @classmethod
    def get_default_param_values(cls) -> Dict[str, Any]:
        return dict(rail_in_core=False, tap_side="right")

    def get_schematic_class_inst(self) -> Optional[Type[Module]]:
        return self._sch_cls

    def get_layout_basename(self) -> str:
        return str(self.params["cls_name"]).split(".")[-1] + "DevTap"

    def draw_layout(self) -> None:
        gen_cls = cast(Type[MOSBase], import_class(self.params["cls_name"]))
        taps: str = self.params["taps"]
        bulk: str = self.params["bulk"]
        rail_core: bool = self.params["rail_in_core"]
        tap_side: str = self.params["tap_side"]
        if tap_side not in ("left", "right"):
            raise ValueError("tap_side must be left or right")
        master: MOSBase = self.new_template(gen_cls, params=self.params["params"])
        self._core = master
        self.draw_base(master.draw_base_info)

        tap_ncol = self.get_tap_ncol(tile_idx=0)
        side = tap_ncol + self.sub_sep_col  # columns of one tap area
        if taps == "both":
            left, right = side, side
        elif taps == "one":
            left, right = (side, 0) if tap_side == "left" else (0, side)
        else:
            left, right = 0, 0
        num_cols = master.num_cols + left + right
        self.set_mos_size(num_cols, num_tiles=1)
        xr = self.bound_box.xh
        inst = self.add_tile(master, 0, left)

        wires: List[WireArray] = []
        if taps != "none":
            vdd_list: List[WireArray] = []
            vss_list: List[WireArray] = []
            if left:
                self.add_tap(0, vdd_list, vss_list)
            if right:
                self.add_tap(num_cols, vdd_list, vss_list, flip_lr=True)
            wires = vss_list + vdd_list
        if taps in ("both", "one"):
            tid = _sup_track(self, 0, 0)
            if tid is None:
                raise ValueError("the row has no sup track for the tap rail")
            rail_extent = dict(track_lower=0, track_upper=xr) if rail_core else {}
            rail = self.connect_to_tracks(wires, tid, **rail_extent)
            self.add_pin(bulk, ihp_m2_pin(self, rail), connect=rail_core)

        for name in inst.port_names_iter():
            if rail_core and name == bulk and taps != "none":
                continue  # the wrapper's rail above spans the cell: it is the pin
            self.reexport(inst.get_port(name), connect=rail_core and name == bulk)
        self.sch_params = master.sch_params
        self._sch_cls = master.get_schematic_class_inst()


class MOSDeviceWrapper(TapWrapper):
    """`TapWrapper` with `DeviceTapCell` (`taps`: both | one | none) that also writes the cell's bounding box (nm, lower left at the origin) to the
    JSON file `box_file`: BAG's GDS carries no cell boundary, and the shapes' extent is not the
    cell's box (the taps' wells, the pin straps and the rows' margins differ), so a library that
    wants the exact box takes it from here."""

    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        info = dict(TapWrapper.get_params_info())
        info["box_file"] = "JSON file the cell's bounding box is written to (empty: not written)."
        info["taps"] = "both | one | none: tap columns drawn (see DeviceTapCell)."
        info["bulk"] = "name of the bulk pin."
        info["tap_side"] = "side of the tap column with taps=one: left | right."
        info["rail_in_core"] = "True when the core draws the bulk rail and its pin (a row cell)."
        return info

    @classmethod
    def get_default_param_values(cls) -> Dict[str, Any]:
        out = dict(TapWrapper.get_default_param_values())
        out["box_file"] = ""
        out["taps"] = "both"
        out["bulk"] = "B"
        out["tap_side"] = "right"
        out["rail_in_core"] = False
        return out

    def draw_layout(self) -> None:
        master = self.new_template(
            DeviceTapCell,
            params=dict(
                cls_name=self.params["cls_name"], params=self.params["params"],
                taps=self.params["taps"], bulk=self.params["bulk"],
                rail_in_core=self.params["rail_in_core"],
                tap_side=self.params["tap_side"],
            ),
        )
        self.wrap_mos_base(master, False)
        path = self.params["box_file"]
        if path:
            box = self.bound_box
            k = 1000.0 * self.grid.resolution  # resolution units -> nm
            with open(path, "w") as fp:
                json.dump(
                    {
                        "xl": round(box.xl * k), "yl": round(box.yl * k),
                        "xh": round(box.xh * k), "yh": round(box.yh * k),
                    },
                    fp,
                )
