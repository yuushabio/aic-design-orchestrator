* IHP SG13G2 primitives for VACASK/ngspice op comparison (xschem-style X cards)
.subckt devs d1 g1 d2 g2 d3 g3 r1
XN1 d1 g1 0 0 sg13_lv_nmos w=1u l=0.13u ng=1 m=1
XN2 d2 g2 0 0 sg13_hv_nmos w=1u l=0.45u ng=1 m=1
XP1 d3 g3 0 0 sg13_lv_pmos w=1u l=0.13u ng=1 m=1
XR1 r1 0 0 rppd w=0.5u l=5u
.ends devs
