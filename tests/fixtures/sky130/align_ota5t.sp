* 5-transistor OTA for the ALIGN sky130A PDK: w a multiple of 210 nm (2..12 fins), nf even
.subckt align_ota5t inp inn out vb vdd vss
XM1 n1 inp tail vss sky130_fd_pr__nfet_01v8 w=2.1 l=0.15 nf=2
XM2 out inn tail vss sky130_fd_pr__nfet_01v8 w=2.1 l=0.15 nf=2
XM3 n1 n1 vdd vdd sky130_fd_pr__pfet_01v8 w=2.1 l=0.15 nf=4
XM4 out n1 vdd vdd sky130_fd_pr__pfet_01v8 w=2.1 l=0.15 nf=4
XM5 tail vb vss vss sky130_fd_pr__nfet_01v8 w=2.1 l=0.15 nf=2
.ends align_ota5t
