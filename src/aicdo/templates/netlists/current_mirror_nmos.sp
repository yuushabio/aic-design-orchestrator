* NMOS current mirror 1:1, long channel for output resistance
.subckt current_mirror_nmos iin iout VSS
XM1 iin iin VSS VSS nmos w=4 l=1 ng=2
XM2 iout iin VSS VSS nmos w=4 l=1 ng=2
.ends current_mirror_nmos
