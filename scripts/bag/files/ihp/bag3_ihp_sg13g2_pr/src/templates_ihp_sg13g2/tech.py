"""TechInfo for the IHP SG13G2 open PDK (written for aicdo). MOS rows only."""

from typing import Tuple, Optional, Mapping

from pybag.core import BBox

from bag.util.immutable import Param
from bag.layout.tech import TechInfo
from bag.layout.template import TemplateBase

from xbase.layout.enum import DeviceType

from . import config as _config
from . import config_fname as _config_fname
from .mos.tech import MOSTechIHPSG13G2


class TechInfoIHPSG13G2(TechInfo):
    """MOS rows (MOSBase) are supported. MIM caps, resistors and guard rings are not."""

    def __init__(self, process_params):
        TechInfo.__init__(self, process_params, _config, _config_fname)
        self.register_device_tech('mos', MOSTechIHPSG13G2)

    def get_margin(self, is_vertical: bool, edge1: Param, edge2: Optional[Param]) -> int:
        if edge2 is None:
            dev_type = edge1['dev_type']
            if dev_type is DeviceType.MOS:
                margins: Mapping[str, int] = edge1['margins']
                table: Mapping[str, Tuple[int, int]] = self.config['margins']
                max_sp = 0
                for name, val in margins.items():
                    sp_tot = -(-table[name][is_vertical] // 2)
                    max_sp = max(sp_tot - val, max_sp)
                return max_sp
            raise ValueError('Only MOS devices are supported by the IHP SG13G2 plugin.')
        raise ValueError('Abutting two different edges is not supported by the IHP SG13G2 plugin.')

    def finalize_template(self, template: TemplateBase) -> None:
        # BAG labels supply pins "VDD:" (Virtuoso connect-by-name). The IHP KLayout LVS matches
        # the label text against the schematic port name, so drop the trailing colon.
        for params in template._port_params.values():
            params['label'] = params['label'].rstrip(':') or params['label']
        TechInfo.finalize_template(self, template)

    def add_cell_boundary(self, template: TemplateBase, box: BBox) -> None:
        # no prBoundary drawn: the IHP layer map has no placement boundary in the DRC deck
        pass

    def draw_device_blockage(self, template: TemplateBase) -> None:
        pass

    def get_metal_em_specs(self, layer: str, purpose: str, w: int, length: int = -1,
                           vertical: bool = False, dc_temp: int = -1000, rms_dt: int = -1000
                           ) -> Tuple[float, float, float]:
        # IHP LEF DCCURRENTDENSITY (mA/um): Metal1 1, Metal2-5 2; w in 5 nm units
        dens = 1.0 if layer == 'Metal1' else 2.0
        idc = self.get_idc_scale_factor(layer, purpose, self.get_dc_temp(dc_temp)) * dens * w * 5e-6
        irms = 1.5 * idc
        return idc, irms, float('inf')

    def get_via_em_specs(self, layer_dir: int, layer: str, purpose: str, adj_layer: str,
                         adj_purpose: str, cut_w: int, cut_h: int, m_w: int = -1, m_l: int = -1,
                         adj_m_w: int = -1, adj_m_l: int = -1, array: bool = False,
                         dc_temp: int = -1000, rms_dt: int = -1000) -> Tuple[float, float, float]:
        # LEF DCCURRENTDENSITY per cut: 0.4 mA for Via1-4
        scale = self.get_idc_scale_factor(layer, purpose or self.default_purpose,
                                          self.get_dc_temp(dc_temp))
        return 0.4e-3 * scale, float('inf'), float('inf')

    def get_res_em_specs(self, res_type: str, w: int, *, length: int = -1,
                         dc_temp: int = -1000, rms_dt: int = -1000) -> Tuple[float, float, float]:
        raise ValueError('Resistors are not supported by the IHP SG13G2 plugin.')
