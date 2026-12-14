* Two-input NAND, series NMOS stack wider than the PMOS pull-ups
.subckt nand2 a b out VDD VSS
XN1 out a n1 VSS nmos w=1.6 l=lmin ng=2
XN2 n1 b VSS VSS nmos w=1.6 l=lmin ng=2
XP1 out a VDD VDD pmos w=1.2 l=lmin ng=2
XP2 out b VDD VDD pmos w=1.2 l=lmin ng=2
.ends nand2
