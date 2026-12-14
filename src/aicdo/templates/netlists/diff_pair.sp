* NMOS differential pair with diode-connected PMOS loads and an NMOS tail source
.subckt diff_pair inp inn outp outn vb VDD VSS
XM1 outn inp tail VSS nmos w=4 l=0.5 ng=2
XM2 outp inn tail VSS nmos w=4 l=0.5 ng=2
XM3 outn outn VDD VDD pmos w=4 l=0.5 ng=2
XM4 outp outp VDD VDD pmos w=4 l=0.5 ng=2
XM5 tail vb VSS VSS nmos w=4 l=1 ng=2
.ends diff_pair
