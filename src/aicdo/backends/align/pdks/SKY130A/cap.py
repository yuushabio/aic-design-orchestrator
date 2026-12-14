import math
from align.primitive.default.canvas import DefaultCanvas
from align.cell_fabric.generators import *
from align.cell_fabric.grid import *

import logging
logger = logging.getLogger(__name__)

class CapGenerator(DefaultCanvas):
    """SKY130 MIM cap (sky130_fd_pr__cap_mim_m3_*): the capm layer sits on
    met3 (abstraction M4, bottom plate); the top plate is contacted by via3
    (abstraction V4 / CapMIMContact) up to met4 (abstraction M5).

    Backported from the ihpsg13g2 cap generator:
    - the bottom plate is centered on an M4 routing track: ALIGN's extractor
      connects vias to metal only at matching centerlines, so an off-track
      plate would be an electrical island (the source of the OPEN errors of
      the previous generator),
    - the via3 patch on the MIM top plate is drawn as the CapMIMContact
      region, which is intentionally invisible to connectivity extraction
      (a real V4 there would falsely short the plates); the top plate is
      made extraction-visible by extending a met4 strap sideways and
      dropping a real V4 onto a separate on-grid M4 rail,
    - both terminals are brought down to M3 pins: M3 shares the M1 pitch,
      so the pins stay on the routing grid for any placement (the previous
      M4 pins sat on a 3x-M2-pitch grid and went off grid for placements
      not aligned to it)."""

    def __init__(self, pdk):
        super().__init__(pdk)

        self.Cboundary = self.addGen( Region( 'Cboundary', 'Cboundary', h_grid=self.m2.clg, v_grid=self.m1.clg))

        # 2nm reference grid for the MIM plate and its (extraction-invisible)
        # contact patch; Regions pass through extraction with exact coordinates
        clg_mim = UncoloredCenterLineGrid( pitch=2, width=2)
        self.CapMIMC = self.addGen( Region( 'CapMIMC', 'CapMIMContact', h_grid=clg_mim, v_grid=clg_mim))
        self.CapMIM = self.addGen( Region( 'CapMIM', 'CapMIMLayer', h_grid=clg_mim, v_grid=clg_mim))

    def addCap( self, length, width):
        x_length = int(length)   # MIM plate size (nm)
        y_length = int(width)

        enc = self.pdk['CapMIMLayer']['Enclosure']         # met3 over capm
        cenc = self.pdk['CapMIMContact']['Enclosure']      # capm over via3
        cwidth = self.pdk['CapMIMContact']['WidthX']       # via3 size
        m1_p = self.pdk['M1']['Pitch']
        m2_p = self.pdk['M2']['Pitch']
        m3_p = self.pdk['M3']['Pitch']
        m4_p = self.pdk['M4']['Pitch']
        m4_w = self.pdk['M4']['Width']
        m5_w = self.pdk['Cap']['m5Width']

        plate_x = x_length + 2*enc
        plate_y = y_length + 2*enc

        # Plate center sits exactly on an M4 routing row
        r_mim = max(1, math.ceil((plate_y/2)/m4_p))
        assert y_length >= 2*(cenc + cwidth//2), \
            f"cap too small to satisfy MIM enclosure of via3: {x_length}x{y_length}"

        # met3 bottom plate (PLUS)
        m4plate = Wire( 'm4plate', 'M4', 'h',
                        clg=UncoloredCenterLineGrid( pitch=2*plate_y, width=plate_y, offset=r_mim*m4_p),
                        spg=EnclosureGrid( pitch=plate_x, stoppoint=0, check=False))

        # first free M4 row above the plate for the MINUS rail
        rail_row = math.ceil((r_mim*m4_p + plate_y/2 + 300 + m4_w/2 + 1)/m4_p)

        strap_x = ((plate_x//2)//10)*10
        # met4 strap (MINUS) from above the MIM contact to above the rail
        m5strap = Wire( 'm5strap', 'M5', 'v',
                        clg=UncoloredCenterLineGrid( pitch=2*m5_w, width=m5_w, offset=strap_x),
                        spg=EnclosureGrid( pitch=m4_p, stoppoint=0, check=False))

        # real via3 (extraction-visible) from the strap down to the rail
        v4c = self.addGen( Via( 'v4c', 'V4',
                                h_clg=self.m4.clg,
                                v_clg=CenterLineGrid(),
                                WidthX=cwidth, WidthY=cwidth))
        v4c.v_clg.addCenterLine( 0, cwidth, False)
        v4c.v_clg.addCenterLine( strap_x, cwidth, True)
        v4c.v_clg.addCenterLine( plate_x, cwidth, False)

        self.addWire( m4plate, 'PLUS', 0, (0, -1), (1, 1))
        # MIM top plate (MINUS), centered on the bottom plate
        mim_y0 = r_mim*m4_p - y_length//2
        mim_y1 = r_mim*m4_p + y_length//2
        self.addRegion( self.CapMIM, 'MINUS', (enc+1)//2, (mim_y0+1)//2, (enc+x_length-1)//2, (mim_y1-1)//2)
        self.addWire( m5strap, 'MINUS', 0, (max(0, r_mim-1), -1), (rail_row+1, -1))
        self.addVia( v4c, 'MINUS', 1, rail_row)

        # extraction-invisible via3 patch on the MIM top plate
        patch_y = r_mim*m4_p
        gridx0 = (strap_x - cwidth//2)//2
        gridx1 = (strap_x + cwidth//2)//2
        gridy0 = (patch_y - cwidth//2)//2
        gridy1 = (patch_y + cwidth//2)//2
        self.addRegion( self.CapMIMC, None, gridx0, gridy0, gridx1, gridy1)

        # MINUS rail on the M4 routing grid (V4 landing pad)
        x_hi_m3 = max(2, plate_x//m3_p)
        self.addWire( self.m4, 'MINUS', rail_row, (0, -1), (x_hi_m3, 1))

        # Bring both terminals down to M3 pins: M3 shares the M1 pitch, so
        # the pins stay on the routing grid for any placement.
        cp = max(1, round((enc + x_length/2)/m3_p) - 1)
        cm = cp + 2
        for net, col, row in (('PLUS', cp, r_mim), ('MINUS', cm, rail_row)):
            self.addVia( self.v3, net, col, row)
            y_lo = max(0, (row*m4_p)//m2_p - 2)
            y_hi = (row*m4_p)//m2_p + 2
            self.addWire( self.m3, net, col, (y_lo, -1), (y_hi, 1), netType = 'pin')

        x_number = math.ceil(plate_x/m1_p)
        y_number = math.ceil((rail_row*m4_p + m4_w)/m2_p)

        logger.debug( f"Cap {x_length}x{y_length}: r_mim={r_mim} rail_row={rail_row} tracks {x_number}x{y_number}")

        self.addRegion( self.boundary, 'Boundary', -2, -1,
                        x_number+2,
                        y_number+1)
