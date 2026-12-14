* Five-transistor OTA: NMOS pair, PMOS mirror load, NMOS tail source biased from vb
.subckt ota_5t inp inn out vb VDD VSS
XM1 n1 inp tail VSS nmos w=4 l=0.5 ng=2
XM2 out inn tail VSS nmos w=4 l=0.5 ng=2
XM3 n1 n1 VDD VDD pmos w=8 l=0.5 ng=2
XM4 out n1 VDD VDD pmos w=8 l=0.5 ng=2
XM5 tail vb VSS VSS nmos w=4 l=1 ng=2
.ends ota_5t
