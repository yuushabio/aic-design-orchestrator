"""MOS template geometry for the IHP SG13G2 open PDK (LV NMOS/PMOS, written for aicdo).

Implements the xbase MOSTech interface. IHP has no local interconnect: Cont lands straight on
Metal1, so Metal1 is the MOSBase connection layer (layer 0, vertical). Layout rules come from
the IHP DRC deck (see data/tech_params.yaml). Unsupported: guard rings, abutment, double gates.

Row layout (bottom to top, nch row; a pch row is mirrored by xbase):
  gate-contact pad (GatPoly bar with one Cont per finger pair) -> Activ with gate fingers ->
  GatPoly endcap. Source/drain Cont arrays sit on the Activ, Metal1 wires run vertically.
"""

from typing import Tuple, FrozenSet, List, Mapping, Any, Optional

from dataclasses import dataclass

from pybag.enum import Orient2D
from pybag.core import BBox

from bag.layout.tech import TechInfo
from bag.layout.routing.grid import TrackSpec
from bag.util.immutable import ImmutableSortedDict, ImmutableList, Param

from xbase.layout.enum import MOSType, MOSPortType, MOSCutMode, MOSAbutMode, DeviceType
from xbase.layout.data import LayoutInfoBuilder, ViaInfo, CornerLayInfo
from xbase.layout.mos.tech import MOSTech
from xbase.layout.mos.data import (
    MOSRowSpecs, MOSRowInfo, BlkExtInfo, MOSEdgeInfo, MOSLayInfo, ExtWidthInfo, LayoutInfo,
    ExtEndLayInfo, RowExtInfo
)
from ..util import add_base, add_pimp, is_p_plus, ceil_div


@dataclass(eq=True, frozen=True)
class ConnInfo:
    """Wire (Metal1) and contact (Cont) geometry of one source/drain or gate connection."""
    w: int
    len_min: int
    sp_le: int
    orient: Orient2D
    via_w: int
    via_h: int
    via_sp: int
    via_bot_enc: int
    via_top_enc: int

    def get_via_info(self, via_type: str, xc: int, yc: int, bot_w: int, ortho: bool = True,
                     num: int = 1, nx: int = 1, ny: int = 1, spx: int = 0, spy: int = 0) -> ViaInfo:
        vw, vh, vsp = self.via_w, self.via_h, self.via_sp
        bot_orient = self.orient.perpendicular() if ortho else self.orient
        if bot_orient is Orient2D.x:
            bot_encx, bot_ency = self.via_bot_enc, (bot_w - vh) // 2
        else:
            bot_encx, bot_ency = (bot_w - vw) // 2, self.via_bot_enc
        if self.orient is Orient2D.x:
            top_encx, top_ency = self.via_top_enc, (self.w - vh) // 2
            vnx, vny = num, 1
        else:
            top_encx, top_ency = (self.w - vw) // 2, self.via_top_enc
            vnx, vny = 1, num
        enc1 = (bot_encx, bot_encx, bot_ency, bot_ency)
        enc2 = (top_encx, top_encx, top_ency, top_ency)
        return ViaInfo(via_type, xc, yc, vw, vh, enc1, enc2, vnx, vny, vsp, vsp, nx, ny, spx, spy)


class MOSTechIHPSG13G2(MOSTech):
    ignore_vm_sp_le_layers: FrozenSet[str] = frozenset()

    def __init__(self, tech_info: TechInfo, lch: int, arr_options: Mapping[str, Any]) -> None:
        MOSTech.__init__(self, tech_info, lch, arr_options)

    # ------------------------------------------------------------------ simple properties

    @property
    def can_draw_double_gate(self) -> bool:
        return False

    @property
    def has_double_guard_ring(self) -> bool:
        return False

    @property
    def blk_h_pitch(self) -> int:
        return self.mos_config['blk_h_pitch']

    @property
    def end_h_min(self) -> int:
        return ceil_div(self.mos_config['end_margin'], self.blk_h_pitch) * self.blk_h_pitch

    @property
    def min_sep_col(self) -> int:
        # two devices: Act.b Activ space
        sd_pitch = self.sd_pitch
        return ceil_div(self.mos_config['od_spx'] + sd_pitch, sd_pitch)

    @property
    def sub_sep_col(self) -> int:
        # pSD of a tap (Activ + enclosure) must stay imp_diff_sp away from N+ Activ
        sd_pitch = self.sd_pitch
        mc = self.mos_config
        od_sep = max(mc['od_spx'], mc['imp_od_encx'] + mc['imp_diff_sp'])
        ans = ceil_div(od_sep + sd_pitch, sd_pitch)
        return ans + (ans & 1)

    @property
    def min_sub_col(self) -> int:
        return self.min_od_col

    @property
    def gr_edge_col(self) -> int:
        return self.min_od_col

    @property
    def min_od_col(self) -> int:
        od_w_min: int = self.mos_config['mos_w_range'][0]
        return ceil_div(max(0, od_w_min - 2 * self.od_po_extx - self.lch), self.sd_pitch) + 1

    @property
    def abut_mode(self) -> MOSAbutMode:
        return MOSAbutMode.NONE

    @property
    def od_po_extx(self) -> int:
        return self.mos_config['od_po_extx']

    @property
    def well_w_edge(self) -> int:
        mc = self.mos_config
        w = -(self.sd_pitch - self.lch) // 2 + self.od_po_extx + mc['nwell_imp'] + mc['imp_od_encx']
        return ceil_div(w, self.sd_pitch) * self.sd_pitch

    def get_max_col_spacing_from_tap(self, pad_prox: bool = True) -> int:
        latchup = self.mos_config['latchup']
        dist = latchup['max_distance_from_tap__near' if pad_prox else 'max_distance_from_tap__far']
        return dist // self.sd_pitch

    # ------------------------------------------------------------------ connections / grid

    def get_conn_info(self, conn_layer: int, is_gate: bool) -> ConnInfo:
        wire_info = self.mos_config['g_wire_info' if is_gate else 'd_wire_info']
        idx = conn_layer - wire_info['bot_layer']
        w, is_horiz, v_w, v_h, v_sp, v_bot_enc, v_top_enc = wire_info['info_list'][idx]
        orient = Orient2D(int(is_horiz ^ 1))
        tech_info = self.tech_info
        lay, purp = tech_info.get_lay_purp_list(conn_layer)[0]
        # the minimum length covers the endcap enclosure of the Cont and the Metal1 area rule
        cur_len = 2 * v_top_enc + (v_w if is_horiz else v_h)
        len_min = tech_info.get_next_length(lay, purp, orient, w, cur_len, even=True)
        sp_le = tech_info.get_min_line_end_space(lay, w, purpose=purp, even=True)
        return ConnInfo(w, len_min, sp_le, orient, v_w, v_h, v_sp, v_bot_enc, v_top_enc)

    def can_short_adj_tracks(self, conn_layer: int) -> bool:
        return False

    def get_track_specs(self, conn_layer: int, top_layer: int) -> List[TrackSpec]:
        assert conn_layer == 0, 'currently only work for conn_layer = 0'
        return [TrackSpec(layer=lay, direction=Orient2D.y, width=vm_w, space=vm_sp,
                          offset=(num_sd * (vm_w + vm_sp)) // 2)
                for lay, vm_w, vm_sp, num_sd in self.mos_config['grid_info']
                if conn_layer <= lay <= top_layer]

    def get_edge_width(self, mos_arr_width: int, blk_pitch: int) -> int:
        mc = self.mos_config
        od_extx = self.od_po_extx - (self.sd_pitch - self.lch) // 2
        num_sd = ceil_div(od_extx + mc['imp_od_encx'], self.sd_pitch)
        return ceil_div(mc['edge_margin'], self.sd_pitch) * self.sd_pitch + num_sd * self.sd_pitch

    # ------------------------------------------------------------------ rows

    def _pimp_y(self, mos_type: MOSType, od_yl: int, od_yh: int) -> Optional[Tuple[int, int]]:
        """pSD y-range around Activ [od_yl, od_yh] of a p+ device or tap (None for n+)."""
        if not is_p_plus(mos_type):
            return None
        enc = self.mos_config['pimp_tap_ency' if mos_type.is_substrate else 'pimp_gate_ency']
        return od_yl - enc, od_yh + enc

    def _conn_array(self, info: ConnInfo, bot_cl: int, bot_ch: int) -> Tuple[int, int, int]:
        """(wire yl, wire yh, number of Cont) for an Activ spanning [bot_cl, bot_ch]."""
        v_dim = info.via_h if info.orient is Orient2D.y else info.via_w
        v_pitch = v_dim + info.via_sp
        v_num = (bot_ch - bot_cl - info.via_bot_enc * 2 + info.via_sp) // v_pitch
        v_dim_arr = v_num * v_pitch - info.via_sp
        top_dim = max(info.len_min, v_dim_arr + 2 * info.via_top_enc)
        top_cl = (bot_cl + bot_ch - top_dim) // 2
        return top_cl, top_cl + top_dim, v_num

    def get_mos_row_info(self, conn_layer: int, specs: MOSRowSpecs, bot_mos_type: MOSType,
                         top_mos_type: MOSType, global_options: Param) -> MOSRowInfo:
        if specs.options.get('guard_ring', False) or specs.options.get('guard_ring_col', False):
            raise ValueError('guard rings are not supported by the IHP SG13G2 plugin')
        assert conn_layer == 0, 'currently only work for conn_layer = 0'

        blk_p = self.blk_h_pitch
        w = specs.width
        w_sub = specs.sub_width
        mos_type = specs.mos_type
        threshold = specs.threshold

        mc = self.mos_config
        po_spy: int = mc['po_spy']
        od_spy: int = mc['od_spy']
        po_h_gate: int = mc['po_h_gate']
        po_od_exty: int = mc['po_od_exty']
        po_spy2 = po_spy // 2

        md_info = self.get_conn_info(0, False)
        md_spy = md_info.sp_le
        v0_h = md_info.via_h

        po_yl = po_spy2
        po_yh_gate = po_yl + po_h_gate
        # NWell enclosure of the Activ on the side facing another row
        if mos_type is MOSType.pch:
            well_margin = mc['nw_enc_pch']
        elif mos_type is MOSType.ntap:
            well_margin = mc['nw_enc_ntap']
        elif mos_type is MOSType.ptap:
            well_margin = mc['nw_sp_ptap']
        else:
            well_margin = 0

        if mos_type.is_substrate:
            od_yl = max(po_spy2 + po_od_exty, well_margin)
            gmd_yl = gmd_yh = 0
        else:
            mg_info = self.get_conn_info(0, True)
            po_yc_gate = (po_yl + po_yh_gate) // 2
            gmd_yh = po_yc_gate + v0_h // 2 + mg_info.via_top_enc
            gmd_yl = min(po_yc_gate - v0_h // 2 - mg_info.via_top_enc, gmd_yh - mg_info.len_min)
            # Cnt.e (Cont on GatPoly to Activ) and Gat.d (GatPoly to Activ)
            od_yl = max(po_yh_gate + mc['po_od_sp'], po_yc_gate + v0_h // 2 + mc['po_cnt_od_sp'])
            # the drain/source Metal1 starts at least a line-end space above the gate Metal1
            dmd_min = gmd_yh + md_spy
            top_cl, _, _ = self._conn_array(md_info, 0, w)
            od_yl = max(od_yl, dmd_min - top_cl)

        od_yh = od_yl + w
        po_yh = od_yh + po_od_exty
        blk_yh = max(od_yh + well_margin, po_yh + po_spy2)
        if mos_type is MOSType.pch:
            blk_yh = max(blk_yh, od_yh + mc['pimp_gate_ency'])
        blk_yh = ceil_div(blk_yh, blk_p) * blk_p

        dmd_yl, dmd_yh, _ = self._conn_array(md_info, od_yl, od_yh)
        if mos_type.is_substrate:
            gmd_yl, gmd_yh = dmd_yl, dmd_yh

        imp_y = self._pimp_y(mos_type, od_yl, od_yh) or (od_yl, od_yh)

        def _ext(od_m: int, po_m: int, md_m: int) -> RowExtInfo:
            return RowExtInfo(mos_type, threshold, ImmutableSortedDict(dict(
                mos_type=mos_type,
                margins=dict(od=(od_m, od_spy), po=(po_m, po_spy), md=(md_m, md_spy)),
                guard_ring=False,
                guard_ring_col=False,
            )))

        top_einfo = _ext(blk_yh - od_yh, blk_yh - po_yh, blk_yh - dmd_yh)
        bot_einfo = _ext(od_yl, po_yl, gmd_yl)
        info = dict(imp_y=imp_y, od_y=(od_yl, od_yh), po_y=(po_yh_gate, po_yh),
                    po_y_gate=(po_yl, po_yh_gate))

        if mos_type.is_substrate:
            g_y = ds_y = ds_g_y = sub_y = (dmd_yl, dmd_yh)
        else:
            g_y = (gmd_yl, gmd_yh)
            ds_y = ds_g_y = sub_y = (dmd_yl, dmd_yh)
        g_m_y = (0, po_yl)
        ds_m_y = (po_yh, blk_yh)
        return MOSRowInfo(self.lch, w, w_sub, mos_type, threshold, blk_yh, specs.flip,
                          top_einfo, bot_einfo, ImmutableSortedDict(info), g_y, g_m_y, ds_y,
                          ds_m_y, ds_g_y, sub_y, guard_ring=False)

    def get_ext_width_info(self, bot_row_ext_info: RowExtInfo, top_row_ext_info: RowExtInfo,
                           ignore_vm_sp_le: bool = False) -> ExtWidthInfo:
        assert not ignore_vm_sp_le, 'ignore_vm_sp_le is not supported'
        blk_p = self.blk_h_pitch
        mc = self.mos_config
        bot_margins = bot_row_ext_info['margins']
        top_margins = top_row_ext_info['margins']
        ext_h_min = 0
        for key, (bot_val, sp) in bot_margins.items():
            top_info = top_margins.get(key, None)
            if top_info is not None:
                ext_h_min = max(ext_h_min, sp - (top_info[0] + bot_val))

        bt, tt = bot_row_ext_info.row_type, top_row_ext_info.row_type
        bot_od = bot_margins['od'][0]
        top_od = top_margins['od'][0]
        od_gap = bot_od + top_od
        if bt.is_pwell != tt.is_pwell:
            # NWell boundary sits on the edge of the n-well row; the p-well Activ keeps nw_sp away
            pw_type, pw_od = (bt, bot_od) if bt.is_pwell else (tt, top_od)
            sp = mc['nw_sp_ptap'] if pw_type.is_substrate else mc['nw_sp_nch']
            ext_h_min = max(ext_h_min, sp - pw_od)
        # pSD of a ptap (Activ + enclosure) stays imp_nfet_sp away from the NFET gate (Activ edge)
        if {bt, tt} == {MOSType.nch, MOSType.ptap}:
            ext_h_min = max(ext_h_min, mc['imp_nfet_sp'] + mc['pimp_tap_ency'] - od_gap)
        # pSD of a pch keeps clear of an ntap
        if {bt, tt} == {MOSType.pch, MOSType.ntap}:
            ext_h_min = max(ext_h_min, mc['pimp_gate_ency'] + 6 - od_gap)
        return ExtWidthInfo([], ceil_div(ext_h_min, blk_p) if ext_h_min > 0 else 0)

    def get_extension_regions(self, bot_info: RowExtInfo, top_info: RowExtInfo, height: int
                              ) -> Tuple[MOSCutMode, int, int]:
        if _extend_bot_implant(bot_info, top_info):
            return MOSCutMode.TOP, height, 0
        return MOSCutMode.BOT, 0, height

    # ------------------------------------------------------------------ device blocks

    def get_mos_conn_info(self, row_info: MOSRowInfo, conn_layer: int, seg: int, w: int, stack: int,
                          g_on_s: bool, options: Param) -> MOSLayInfo:
        assert conn_layer == 0, 'currently only work for conn_layer = 0'

        sep_g = options.get('sep_g', False)
        export_mid = options.get('export_mid', False) and stack == 2

        sd_pitch = self.sd_pitch
        height = row_info.height
        row_type = row_info.row_type
        imp_y: Tuple[int, int] = row_info['imp_y']
        po_y_gate: Tuple[int, int] = row_info['po_y_gate']

        fg = seg * stack
        wire_pitch = stack * sd_pitch
        conn_pitch = 2 * wire_pitch
        num_s = seg // 2 + 1
        num_d = (seg + 1) // 2
        s_xc = 0
        d_xc = wire_pitch

        g_pitch = 2 * sd_pitch
        if g_on_s:
            g_xc = 0
            num_g = fg // 2 + 1
        else:
            g_xc = sd_pitch
            num_g = (fg + 1) // 2

        builder = LayoutInfoBuilder()
        od_y = self._add_mos_active(builder, row_info, 0, fg, w)
        self._draw_g_conn(builder, sep_g, g_xc, po_y_gate, fg, g_pitch, g_on_s)

        d0_info = self.get_conn_info(0, False)
        md_yl, md_yh, num_vc = self._conn_array(d0_info, od_y[0], od_y[1])
        md_y = (md_yl, md_yh)
        self._draw_ds_conn(builder, d0_info, od_y, md_y, num_vc, d_xc, num_d, conn_pitch)
        self._draw_ds_conn(builder, d0_info, od_y, md_y, num_vc, s_xc, num_s, conn_pitch)

        if export_mid:
            m_xc = sd_pitch
            num_m = fg + 1 - num_s - num_d
            m_info = (m_xc, num_m, wire_pitch)
            self._draw_ds_conn(builder, d0_info, od_y, md_y, num_vc, m_xc, num_m, wire_pitch)
        else:
            m_info = None

        bbox = BBox(0, 0, fg * sd_pitch, height)
        edge_info = MOSEdgeInfo(mos_type=row_type, imp_y=imp_y, has_od=True)
        be = BlkExtInfo(row_type, row_info.threshold, False, ImmutableList([(fg, row_type)]),
                        ImmutableSortedDict())
        return MOSLayInfo(builder.get_info(bbox), edge_info, edge_info, be, be,
                          g_info=(g_xc, num_g, g_pitch), d_info=(d_xc, num_d, conn_pitch),
                          s_info=(s_xc, num_s, conn_pitch), m_info=m_info,
                          shorted_ports=ImmutableList([MOSPortType.G]))

    def _draw_g_conn(self, builder: LayoutInfoBuilder, sep_g: bool, g_xc: int,
                     po_y_gate: Tuple[int, int], fg: int, conn_pitch: int, g_on_s: bool) -> None:
        lch = self.lch
        sd_pitch = self.sd_pitch
        g0_info = self.get_conn_info(0, True)
        po_lp = self.tech_info.config['mos_lay_table']['PO']

        # each Cont sits between two fingers: stubs join the two fingers to the Cont column
        if g_on_s:
            num_g = fg // 2 + 1
            po_xl_even, po_xh_even = g_xc, g_xc + sd_pitch // 2 + lch // 2
            po_xl_odd, po_xh_odd = sd_pitch + sd_pitch // 2 - lch // 2, 2 * sd_pitch
        else:
            num_g = (fg + 1) // 2
            po_xl_even, po_xh_even = sd_pitch // 2 - lch // 2, sd_pitch
            po_xl_odd, po_xh_odd = sd_pitch, sd_pitch + sd_pitch // 2 + lch // 2

        builder.add_rect_arr(po_lp, BBox(po_xl_even, po_y_gate[0], po_xh_even, po_y_gate[1]),
                             nx=(fg - (fg // 2)), spx=conn_pitch)
        builder.add_rect_arr(po_lp, BBox(po_xl_odd, po_y_gate[0], po_xh_odd, po_y_gate[1]),
                             nx=(fg // 2), spx=conn_pitch)

        po_yc_gate = (po_y_gate[0] + po_y_gate[1]) // 2
        # PYM1_C: bottom = GatPoly pad (sd_pitch - lch wide), top = Metal1 wire
        builder.add_via(g0_info.get_via_info('PYM1_C', g_xc, po_yc_gate, sd_pitch - lch,
                                             ortho=False, num=1, nx=num_g, spx=conn_pitch))

        if sep_g:
            po_w_min = g0_info.len_min
            mp_xl = g_xc - po_w_min // 2
            builder.add_rect_arr(po_lp, BBox(mp_xl, po_y_gate[0], mp_xl + po_w_min, po_y_gate[1]),
                                 nx=num_g, spx=conn_pitch)
        else:
            mp_dx = g0_info.via_w
            mp_xl = g_xc - mp_dx
            mp_xh = g_xc + (num_g - 1) * conn_pitch + mp_dx
            builder.add_rect_arr(po_lp, BBox(mp_xl, po_y_gate[0], mp_xh, po_y_gate[1]))

    def _draw_ds_conn(self, builder: LayoutInfoBuilder, d0_info: ConnInfo,
                      od_y: Tuple[int, int], md_y: Tuple[int, int], num_vc: int,
                      xc: int, nx: int, spx: int) -> None:
        md_w = d0_info.w
        vc_w, vc_h, vc_sp = d0_info.via_w, d0_info.via_h, d0_info.via_sp
        vc_p = vc_w + vc_sp
        vc_w2, vc_h2, md_w2 = vc_w // 2, vc_h // 2, md_w // 2
        md_lp = self.tech_info.config['mos_lay_table']['MD']

        od_yc = (od_y[0] + od_y[1]) // 2
        vc_h_arr = num_vc * vc_p - vc_sp
        vc_yc_bot = od_yc + (vc_h - vc_h_arr) // 2
        vc_box = BBox(xc - vc_w2, vc_yc_bot - vc_h2, xc + vc_w2, vc_yc_bot + vc_h2)
        md_box = BBox(xc - md_w2, md_y[0], xc + md_w2, md_y[1])
        builder.add_rect_arr(('Cont', 'drawing'), vc_box, nx=nx, spx=spx, ny=num_vc, spy=vc_p)
        builder.add_rect_arr(md_lp, md_box, nx=nx, spx=spx)

    def get_mos_abut_info(self, row_info: MOSRowInfo, edgel: MOSEdgeInfo, edger: MOSEdgeInfo
                          ) -> LayoutInfo:
        raise ValueError('This method is not supported in this technology.')

    def get_mos_tap_info(self, row_info: MOSRowInfo, conn_layer: int, seg: int,
                         options: Param) -> MOSLayInfo:
        assert conn_layer == 0, 'currently only work for conn_layer = 0'
        if options.get('guard_ring', False) or options.get('guard_ring_col', False):
            raise ValueError('guard rings are not supported by the IHP SG13G2 plugin')
        row_type = row_info.row_type
        sub_type: MOSType = row_type.sub_type
        sd_pitch = self.sd_pitch
        w: int = row_info.sub_width
        height: int = row_info.height

        builder = LayoutInfoBuilder()
        od_y = self._add_mos_active(builder, row_info, 0, seg, w, is_sub=True, sub_type=sub_type)
        d0_info = self.get_conn_info(0, False)
        md_yl, md_yh, num_vc = self._conn_array(d0_info, od_y[0], od_y[1])
        self._draw_ds_conn(builder, d0_info, od_y, (md_yl, md_yh), num_vc, 0, seg + 1, sd_pitch)

        bbox = BBox(0, 0, seg * sd_pitch, height)
        imp_y = self._pimp_y(sub_type, od_y[0], od_y[1]) or (od_y[0], od_y[1])
        edge_info = MOSEdgeInfo(mos_type=sub_type, imp_y=imp_y, has_od=True)
        be = BlkExtInfo(row_type, row_info.threshold, False, ImmutableList([(seg, sub_type)]),
                        ImmutableSortedDict())
        wire_info = (0, seg + 1, sd_pitch)
        return MOSLayInfo(builder.get_info(bbox), edge_info, edge_info, be, be,
                          g_info=wire_info, d_info=wire_info, s_info=wire_info,
                          shorted_ports=ImmutableList())

    def get_mos_space_info(self, row_info: MOSRowInfo, num_cols: int, left_info: MOSEdgeInfo,
                           right_info: MOSEdgeInfo) -> MOSLayInfo:
        sd_pitch = self.sd_pitch
        mc = self.mos_config
        row_type = row_info.row_type
        threshold = row_info.threshold
        od_yl, od_yh = row_info['od_y']
        imp_y: Tuple[int, int] = row_info['imp_y']
        sub_w = row_info.sub_width

        def pimp_y(mos_type: MOSType) -> Optional[Tuple[int, int]]:
            if mos_type.is_substrate and not row_type.is_substrate:
                return self._pimp_y(mos_type, od_yl, od_yl + sub_w)
            return self._pimp_y(mos_type, od_yl, od_yh)

        blk_xh = num_cols * sd_pitch
        blk_yh = row_info.height
        bbox = BBox(0, 0, blk_xh, blk_yh)

        if left_info:
            typel: MOSType = left_info['mos_type']
            typer: MOSType = right_info['mos_type'] if right_info else typel
        elif right_info:
            typer = right_info['mos_type']
            typel = typer
        else:
            typel = typer = row_type

        # Activ overhang past a block boundary plus pSD enclosure
        od_extx = self.od_po_extx - (sd_pitch - self.lch) // 2
        delta_implant = ceil_div(od_extx + mc['imp_od_encx'], sd_pitch) * sd_pitch

        builder = LayoutInfoBuilder()
        if typel == typer:
            be = BlkExtInfo(row_type, threshold, False, ImmutableList([(num_cols, typel)]),
                            ImmutableSortedDict())
            add_base(builder, typel, bbox, pimp_y(typel))
            edger = edgel = MOSEdgeInfo(mos_type=typel, imp_y=imp_y, has_od=False)
        else:
            if typel is not row_type:
                if delta_implant > blk_xh:
                    raise ValueError('Insufficient space to satisfy implant-OD enclosure.')
                add_base(builder, typel, BBox(0, 0, delta_implant, blk_yh), pimp_y(typel))
                xl = delta_implant
                fgl = delta_implant // sd_pitch
            else:
                xl = 0
                fgl = 0
            if typer is not row_type:
                xr = blk_xh - delta_implant
                if xr < xl:
                    raise ValueError('Insufficient space to satisfy implant-OD enclosure.')
                add_base(builder, typer, BBox(xr, 0, blk_xh, blk_yh), pimp_y(typer))
                fgr = delta_implant // sd_pitch
            else:
                xr = blk_xh
                fgr = 0
            if xr > xl:
                fgm = (xr - xl) // sd_pitch
                if typel is row_type:
                    fgl += fgm
                    add_base(builder, typel, BBox(xl, 0, xr, blk_yh), pimp_y(typel))
                else:
                    fgr += fgm
                    add_base(builder, typer, BBox(xl, 0, xr, blk_yh), pimp_y(typer))
            fg_dev_list = []
            if fgl > 0:
                fg_dev_list.append((fgl, typel))
            if fgr > 0:
                fg_dev_list.append((fgr, typer))
            be = BlkExtInfo(row_type, threshold, False, ImmutableList(fg_dev_list),
                            ImmutableSortedDict())
            edgel = MOSEdgeInfo(mos_type=typel, imp_y=imp_y, has_od=False)
            edger = edgel.copy_with(mos_type=typer)

        wire_info = (0, 0, 0)
        return MOSLayInfo(builder.get_info(bbox), edgel, edger, be, be, g_info=wire_info,
                          d_info=wire_info, s_info=wire_info, shorted_ports=ImmutableList())

    # ------------------------------------------------------------------ extension / edges

    def get_mos_ext_info(self, num_cols: int, blk_h: int, bot_einfo: RowExtInfo,
                         top_einfo: RowExtInfo, gr_info: Tuple[int, int]) -> ExtEndLayInfo:
        owner = bot_einfo if _extend_bot_implant(bot_einfo, top_einfo) else top_einfo
        return self._ext_helper(num_cols, blk_h, owner.row_type, owner.threshold)

    def get_mos_ext_gr_info(self, num_cols: int, edge_cols: int, blk_h: int, bot_einfo: RowExtInfo,
                            top_einfo: RowExtInfo, sub_type: MOSType, einfo: MOSEdgeInfo
                            ) -> ExtEndLayInfo:
        raise ValueError('guard rings are not supported by the IHP SG13G2 plugin')

    def _ext_helper(self, num_cols: int, blk_h: int, row_type: MOSType, threshold: str
                    ) -> ExtEndLayInfo:
        blk_rect = BBox(0, 0, num_cols * self.sd_pitch, blk_h)
        builder = LayoutInfoBuilder()
        add_base(builder, row_type, blk_rect, (0, blk_h))
        edge_info = MOSEdgeInfo(blk_h=blk_h, row_type=row_type, mos_type=row_type,
                                threshold=threshold, imp_y=(0, 0))
        return ExtEndLayInfo(builder.get_info(blk_rect), edge_info)

    def get_ext_geometries(self, re_bot: RowExtInfo, re_top: RowExtInfo,
                           be_bot: ImmutableList[BlkExtInfo], be_top: ImmutableList[BlkExtInfo],
                           cut_mode: MOSCutMode, bot_exty: int, top_exty: int,
                           dx: int, dy: int, w_edge: int) -> LayoutInfo:
        sd_pitch = self.sd_pitch
        well_w_edge = self.well_w_edge
        ymid = dy + bot_exty
        ytop = ymid + top_exty

        builder = LayoutInfoBuilder()
        for exty, binfos, yl, yh in ((bot_exty, be_bot, dy, ymid), (top_exty, be_top, ymid, ytop)):
            if exty <= 0:
                continue
            xcur = dx
            for info in binfos:
                for fg, dev in info.fg_dev:
                    xh = xcur + fg * sd_pitch
                    add_base(builder, dev, BBox(xcur, yl, xh, yh), (yl, yh))
                    xcur = xh
            w_tot = xcur + w_edge
            _add_ext_edge(sd_pitch, builder, binfos[0], yl, yh, w_edge, 0, well_w_edge)
            _add_ext_edge(sd_pitch, builder, binfos[-1], yl, yh, w_edge, w_tot, well_w_edge)
        return builder.get_info(BBox(0, 0, 0, 0))

    def get_mos_end_info(self, blk_h: int, num_cols: int, einfo: RowExtInfo) -> ExtEndLayInfo:
        blk_rect = BBox(0, 0, num_cols * self.sd_pitch, blk_h)
        builder = LayoutInfoBuilder()
        row_type = einfo.row_type
        add_base(builder, row_type, blk_rect)
        edge_info = MOSEdgeInfo(row_type=row_type, imp_y=(blk_rect.yl, blk_rect.yl),
                                threshold=einfo.threshold)
        return ExtEndLayInfo(builder.get_info(blk_rect), edge_info)

    def get_mos_row_edge_info(self, blk_w: int, rinfo: MOSRowInfo, einfo: MOSEdgeInfo
                              ) -> LayoutInfo:
        mos_type: MOSType = einfo['mos_type']
        return self._edge_helper(blk_w, rinfo.height, mos_type, einfo.get('imp_y', rinfo['imp_y']))

    def get_mos_ext_edge_info(self, blk_w: int, einfo: MOSEdgeInfo) -> LayoutInfo:
        row_type: MOSType = einfo['row_type']
        blk_h: int = einfo['blk_h']
        return self._edge_helper(blk_w, blk_h, row_type, (0, blk_h))

    def _edge_helper(self, blk_w: int, blk_h: int, mos_type: MOSType, imp_y: Tuple[int, int]
                     ) -> LayoutInfo:
        sd_pitch = self.sd_pitch
        blk_rect = BBox(blk_w - sd_pitch, 0, blk_w, blk_h)
        builder = LayoutInfoBuilder()
        add_base(builder, mos_type, blk_rect, imp_y, well_x=(blk_w - self.well_w_edge, blk_w))
        return builder.get_info(blk_rect)

    def get_mos_corner_info(self, blk_w: int, blk_h: int, einfo: MOSEdgeInfo) -> CornerLayInfo:
        sd_pitch = self.sd_pitch
        well_w_edge = self.well_w_edge
        row_type: MOSType = einfo['row_type']
        lch = self.lch

        well_yl = 0
        blk_rect = BBox(blk_w - sd_pitch, well_yl, blk_w, blk_h)
        builder = LayoutInfoBuilder()
        well_xl = blk_w - well_w_edge
        add_base(builder, row_type, blk_rect, well_x=(well_xl, blk_w))

        x_margins = dict(well=well_xl)
        y_margins = dict(well=well_yl)
        edgel = ImmutableSortedDict(dict(dev_type=DeviceType.MOS, lch=lch, margins=x_margins))
        edgeb = ImmutableSortedDict(dict(dev_type=DeviceType.MOS, lch=lch, margins=y_margins))
        return CornerLayInfo(builder.get_info(blk_rect), (0, 0), edgel, edgeb)

    # ------------------------------------------------------------------ Activ / GatPoly / pSD

    def _add_mos_active(self, builder: LayoutInfoBuilder, row_info: MOSRowInfo, start: int,
                        stop: int, w: int, is_sub: bool = False,
                        sub_type: Optional[MOSType] = None) -> Tuple[int, int]:
        po_yl: int = row_info['po_y_gate'][0]
        od_yl: int = row_info['od_y'][0]
        sd_pitch = self.sd_pitch
        mc = self.mos_config
        od_lp = self.tech_info.config['mos_lay_table']['OD']['sub' if is_sub else 'active']
        od_yh = od_yl + w

        if is_sub:
            md_info = self.get_conn_info(0, False)
            od_sd_dx = mc['od_tap_extx'] + md_info.via_w // 2
            mos_type = sub_type if sub_type is not None else row_info.row_type.sub_type
        else:
            po_y = (po_yl, od_yh + mc['po_od_exty'])
            self._add_po_array(builder, po_y, start, stop)
            od_sd_dx = sd_pitch // 2
            mos_type = row_info.row_type

        od_xl = start * sd_pitch - od_sd_dx
        od_xh = stop * sd_pitch + od_sd_dx
        builder.add_rect_arr(od_lp, BBox(od_xl, od_yl, od_xh, od_yh))

        imp_od_encx: int = mc['imp_od_encx']
        pimp_y = self._pimp_y(mos_type, od_yl, od_yh)
        if pimp_y is not None:
            add_pimp(builder, mos_type, (od_xl - imp_od_encx, od_xh + imp_od_encx), pimp_y)
        if not mos_type.is_pwell:
            builder.add_rect_arr(('NWell', 'drawing'),
                                 BBox(od_xl - imp_od_encx, 0, od_xh + imp_od_encx, row_info.height))
        return od_yl, od_yh

    def _add_po_array(self, builder: LayoutInfoBuilder, po_y: Tuple[int, int], start: int,
                      stop: int) -> None:
        po_lp = self.tech_info.config['mos_lay_table']['PO']
        lch = self.lch
        sd_pitch = self.sd_pitch
        po_x0 = (sd_pitch - lch) // 2 + sd_pitch * start
        if po_y[1] > po_y[0] and stop > start:
            builder.add_rect_arr(po_lp, BBox(po_x0, po_y[0], po_x0 + lch, po_y[1]),
                                 nx=stop - start, spx=sd_pitch)


def _extend_bot_implant(bot_info: RowExtInfo, top_info: RowExtInfo) -> bool:
    """True if the extension region takes the implant/well of the bottom row."""
    bot_row_type = bot_info.row_type
    top_row_type = top_info.row_type
    # the p-well side owns the region, so the NWell edge sits on the n-well row edge
    if bot_row_type.is_pwell:
        return True
    if top_row_type.is_pwell:
        return False
    if not bot_row_type.is_substrate and top_row_type.is_substrate:
        return True
    if not top_row_type.is_substrate and bot_row_type.is_substrate:
        return False
    return bot_info.threshold < top_info.threshold


def _add_ext_edge(sd_pitch: int, builder: LayoutInfoBuilder, binfo: BlkExtInfo,
                  yl: int, yh: int, blk_w: int, w_tot: int, well_w_edge: int) -> None:
    if w_tot == 0:
        blk_rect = BBox(blk_w - sd_pitch, yl, blk_w, yh)
        mos_idx = 0
        well_x = (blk_w - well_w_edge, blk_w)
    else:
        xl = w_tot - blk_w
        blk_rect = BBox(xl, yl, xl + sd_pitch, yh)
        mos_idx = -1
        well_x = (xl, xl + well_w_edge)
    add_base(builder, binfo.fg_dev[mos_idx][1], blk_rect, (yl, yh), well_x=well_x)
