** IHP SG13G2 device models recognized by the ALIGN abstraction.
** Real simulation models live in IHP-Open-PDK (libs.tech/ngspice); these stubs
** only declare device type and accepted instance parameters for ALIGN.
.model sg13_lv_nmos nmos w=1 l=1 nf=1 m=1 mult=1 stack=1 parallel=1
.model sg13_lv_pmos pmos w=1 l=1 nf=1 m=1 mult=1 stack=1 parallel=1
.model sg13_hv_nmos nmos w=1 l=1 nf=1 m=1 mult=1 stack=1 parallel=1
.model sg13_hv_pmos pmos w=1 l=1 nf=1 m=1 mult=1 stack=1 parallel=1
.model nmos_lv nmos l=1 w=1 nfin=1 nf=1 m=1 mult=1 stack=1 parallel=1
.model pmos_lv pmos l=1 w=1 nfin=1 nf=1 m=1 mult=1 stack=1 parallel=1
.model nmos_hv nmos l=1 w=1 nfin=1 nf=1 m=1 mult=1 stack=1 parallel=1
.model pmos_hv pmos l=1 w=1 nfin=1 nf=1 m=1 mult=1 stack=1 parallel=1
.model nfet nmos nfin=1 nf=1 l=1 m=1  stack=1 parallel=1
.model pfet pmos nfin=1 nf=1 l=1 m=1  stack=1 parallel=1
.model resistor res r=1
.model rsil res r=1 w=1 l=1 m=1
.model rppd res r=1 w=1 l=1 m=1
.model rhigh res r=1 w=1 l=1 m=1
.model cap_cmim cap l=1 w=1 m=1 mf=1
.model inductor ind ind=1
