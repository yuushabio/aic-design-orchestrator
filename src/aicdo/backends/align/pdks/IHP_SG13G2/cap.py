import math
from align.primitive.default.canvas import DefaultCanvas
from align.cell_fabric.generators import *
from align.cell_fabric.grid import *

import logging
logger = logging.getLogger(__name__)

class CapGenerator(DefaultCanvas):
    """SG13G2 MIM cap (cap_cmim).

    Stack (bottom to top): Metal5 (abstraction M5) bottom plate, MIM layer
    (top plate), TopVia1 on MIM contacting TopMetal1 (abstraction M6).

    The TopVia1 patch that lands on the MIM top plate is drawn as the
    CapMIMContact region, which is intentionally invisible to ALIGN's
    connectivity extraction (a real V5 there would falsely short the plates,
    since extraction cannot see the MIM dielectric). The top plate is instead
    made extraction-visible by extending the TopMetal1 strap sideways and
    dropping a real V5 onto a separate on-grid Metal5 rail (the MINUS pin).
    Layout rules used (SG13G2 Rev 0.4): MIM.a >= 1.14u, Metal5 enclosure of
    MIM 0.6u (MIM.c), MIM enclosure of TopVia1 0.36u (MIM.d), TopVia1
    0.42u square (TV1.a), Metal5 enclosure of TopVia1 0.1u (TV1.c),
    TopMetal1 enclosure of TopVia1 0.42u (TV1.d)."""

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

        enc = self.pdk['CapMIMLayer']['Enclosure']         # Metal5 over MIM (MIM.c)
        cenc = self.pdk['CapMIMContact']['Enclosure']      # MIM over TopVia1 (MIM.d)
        cwidth = self.pdk['CapMIMContact']['WidthX']       # TopVia1 size (TV1.a)
        m1_p = self.pdk['M1']['Pitch']
        m2_p = self.pdk['M2']['Pitch']
        m4_p = self.pdk['M4']['Pitch']
        m5_p = self.pdk['M5']['Pitch']
        m5_w = self.pdk['M5']['Width']
        m6_w = self.pdk['Cap']['m6Width']

        plate_x = x_length + 2*enc
        plate_y = y_length + 2*enc

        # Plate center sits exactly on an M5 routing track: ALIGN's extraction
        # connects vias to metal only at matching centerlines, so an off-track
        # plate would be an electrical island.
        c_mim = max(1, math.ceil((plate_x/2)/m5_p))
        assert x_length >= 2*(cenc + cwidth//2), \
            f"cap too small to satisfy MIM enclosure of TopVia1: {x_length}x{y_length}"

        # Metal5 bottom plate (PLUS)
        m5plate = Wire( 'm5plate', 'M5', 'v',
                        clg=UncoloredCenterLineGrid( pitch=2*plate_x, width=plate_x, offset=c_mim*m5_p),
                        spg=EnclosureGrid( pitch=plate_y, stoppoint=0, check=False))

        # first free M5 track to the right of the plate for the MINUS rail
        rail_col = math.ceil((c_mim*m5_p + plate_x/2 + 420 + m5_w/2 + 1)/m5_p)

        strap_y = ((plate_y//2)//10)*10
        # TopMetal1 strap (MINUS) from above the MIM contact to above the rail
        m6strap = Wire( 'm6strap', 'M6', 'h',
                        clg=UncoloredCenterLineGrid( pitch=2*m6_w, width=m6_w, offset=strap_y),
                        spg=EnclosureGrid( pitch=m5_p, stoppoint=0, check=False))

        # real TopVia1 (extraction-visible) from the strap down to the rail
        v5c = self.addGen( Via( 'v5c', 'V5',
                                h_clg=CenterLineGrid(),
                                v_clg=self.m5.clg,
                                WidthX=cwidth, WidthY=cwidth))
        v5c.h_clg.addCenterLine( 0, cwidth, False)
        v5c.h_clg.addCenterLine( strap_y, cwidth, True)
        v5c.h_clg.addCenterLine( plate_y, cwidth, False)

        self.addWire( m5plate, 'PLUS', 0, (0, -1), (1, 1))
        # MIM top plate (MINUS), centered on the bottom plate
        mim_x0 = c_mim*m5_p - x_length//2
        mim_x1 = c_mim*m5_p + x_length//2
        self.addRegion( self.CapMIM, 'MINUS', (mim_x0+1)//2, (enc+1)//2, (mim_x1-1)//2, (enc+y_length-1)//2)
        self.addWire( m6strap, 'MINUS', 0, (max(0, c_mim-1), -1), (rail_col+1, -1))
        self.addVia( v5c, 'MINUS', rail_col, 1)

        # extraction-invisible TopVia1 patch on the MIM top plate
        patch_x = c_mim*m5_p
        gridx0 = (patch_x - cwidth//2)//2
        gridx1 = (patch_x + cwidth//2)//2
        gridy0 = (strap_y - cwidth//2)//2
        gridy1 = (strap_y + cwidth//2)//2
        self.addRegion( self.CapMIMC, None, gridx0, gridy0, gridx1, gridy1)

        # MINUS rail on the M5 routing grid (V5 landing pad)
        y_hi_m4 = max(2, plate_y//m4_p)
        self.addWire( self.m5, 'MINUS', rail_col, (0, -1), (y_hi_m4, 1))

        # Bring both terminals down to M3 pins: M3 sits on the M1 pitch, so the
        # pins stay on the routing grid for any placement, while M5 (2x M1
        # pitch) pins would go off grid for odd placement columns.
        rp, rm = 1, 2
        for net, col, row in (('PLUS', c_mim, rp), ('MINUS', rail_col, rm)):
            self.addVia( self.v4, net, col, row)
            self.addWire( self.m4, net, row, (2*col-1, -1), (2*col+1, 1))
            self.addVia( self.v3, net, 2*col, row)
            y_lo = max(0, (row*m4_p)//m2_p - 1)
            y_hi = (row*m4_p)//m2_p + 2
            self.addWire( self.m3, net, 2*col, (y_lo, -1), (y_hi, 1), netType = 'pin')

        x_number = math.ceil((rail_col*m5_p + m5_w//2)/m1_p)
        y_number = math.ceil(plate_y/m2_p)

        logger.debug( f"Cap {x_length}x{y_length}: c_mim={c_mim} rail_col={rail_col} tracks {x_number}x{y_number}")

        self.addRegion( self.boundary, 'Boundary', -1, -2,
                        x_number+1,
                        y_number+2)
