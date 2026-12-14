.subckt vari a b c VDD VSS
XN1 a b VSS VSS sky130_fd_pr__nfet_01v8 w=0.42 l=0.15 nf=1 mult=1
XN2 a b c VSS sky130_fd_pr__nfet_01v8 w=1 l=0.15 nf=1 mult=1
XN3 a b VSS VSS sky130_fd_pr__nfet_01v8 w=10 l=0.15 nf=8 mult=1
XN4 a c VSS VSS sky130_fd_pr__nfet_01v8 w=3 l=2 nf=3 mult=1
XP1 a b VDD VDD sky130_fd_pr__pfet_01v8 w=0.42 l=0.15 nf=1 mult=1
XP2 a c VDD VDD sky130_fd_pr__pfet_01v8 w=1 l=0.15 nf=1 mult=1
XP3 b c VDD VDD sky130_fd_pr__pfet_01v8 w=12 l=0.15 nf=6 mult=1
XP4 b c VDD VDD sky130_fd_pr__pfet_01v8 w=4 l=1 nf=2 mult=1
.ends vari
