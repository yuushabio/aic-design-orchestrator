* Two-stage Miller OTA: 5T first stage, PMOS common-source second stage with an NMOS current
* sink (both tails from vb), Miller capacitor XC1 as a MIM device
.subckt ota_two_stage inp inn out vb VDD VSS
XM1 n1 inp tail VSS nmos w=4 l=0.5 ng=2
XM2 n2 inn tail VSS nmos w=4 l=0.5 ng=2
XM3 n1 n1 VDD VDD pmos w=8 l=0.5 ng=2
XM4 n2 n1 VDD VDD pmos w=8 l=0.5 ng=2
XM5 tail vb VSS VSS nmos w=4 l=1 ng=2
XM6 out n2 VDD VDD pmos w=32 l=0.5 ng=8
XM7 out vb VSS VSS nmos w=8 l=1 ng=4
XC1 n2 out mimcap w=15 l=15
.ends ota_two_stage
