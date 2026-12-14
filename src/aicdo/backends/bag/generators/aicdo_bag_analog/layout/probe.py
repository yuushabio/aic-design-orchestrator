from typing import Any, Dict
from bag.util.immutable import Param
from bag.layout.template import TemplateDB
from xbase.layout.enum import MOSWireType
from xbase.layout.mos.base import MOSBasePlaceInfo, MOSBase


class Probe(MOSBase):
    @classmethod
    def get_params_info(cls) -> Dict[str, str]:
        return dict(pinfo='p')

    def draw_layout(self) -> None:
        pinfo = MOSBasePlaceInfo.make_place_info(self.grid, self.params['pinfo'])
        self.draw_base(pinfo)
        self.add_mos(0, 0, 2)
        self.add_mos(1, 0, 2)
        self.set_mos_size()
        for r in range(pinfo.num_rows):
            ri = self.get_row_info(r)
            print('ROW', r, ri.row_type, 'flip', ri.flip, 'w', ri.width)
            for wt in (MOSWireType.G, MOSWireType.DS, MOSWireType.DS_GATE):
                for nm in ('sig', 'sup'):
                    try:
                        n = self.get_num_wires(r, wt, nm)
                    except Exception as e:
                        n = repr(e)
                    idxs = []
                    if isinstance(n, int):
                        idxs = [self.get_track_index(r, wt, nm, i) for i in range(n)]
                    print('  ', wt.name, nm, n, idxs)
        print('SIZE cols', self.num_cols, 'bbox', self.bound_box, 'sd_pitch', self.sd_pitch, 'min_sep', self.min_sep_col)
