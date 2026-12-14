* ota_se_telescopic_resistor_reference on ihp -- written by make_netlists.py: Analog Canvas ybcwjhc6s5
.subckt ota_se_telescopic_resistor_reference VDD VSS Vinp Vinn Voutp
*.iopin VDD
*.iopin VSS
*.iopin Vinp
*.iopin Vinn
*.iopin Voutp
XM1 net4 net0 net15 VSS sg13_hv_nmos w=2.34u l=0.9u nf=4 m=2
XM10 net0 net0 net2 VSS sg13_hv_nmos w=520n l=0.9u nf=2 m=1
XM11 net0 net5 VDD VDD sg13_hv_pmos w=2.6u l=1.6u nf=48 m=2
XM12 net10 net7 net6 VDD sg13_hv_pmos w=2.6u l=1.6u nf=48 m=2
XM13 net7 net7 net5 VDD sg13_hv_pmos w=2.6u l=1.6u nf=48 m=2
XM14 net6 net5 VDD VDD sg13_hv_pmos w=2.6u l=1.6u nf=48 m=2
XM15 net5 net5 VDD VDD sg13_hv_pmos w=2.6u l=1.6u nf=48 m=2
XM16 net10 net10 net9 VSS sg13_hv_nmos w=2.6u l=1.8u nf=36 m=2
XM17 net7 net10 net8 VSS sg13_hv_nmos w=2.6u l=1.8u nf=36 m=2
XM18 net9 net9 net13 VSS sg13_hv_nmos w=2.6u l=1.8u nf=36 m=2
XM19 net8 net9 net11 VSS sg13_hv_nmos w=2.86u l=1.8u nf=64 m=4
XM2 Voutp net0 net1 VSS sg13_hv_nmos w=2.34u l=0.9u nf=4 m=2
XM20 net13 net13 VSS VSS sg13_hv_nmos w=2.6u l=1.8u nf=36 m=2
XM21 net14 net14 VSS VSS sg13_hv_nmos w=1.82u l=1.8u nf=6 m=2
XM22 net14 net5 VDD VDD sg13_hv_pmos w=2.6u l=1.6u nf=48 m=2
XM3 net15 Vinp net2 VSS sg13_hv_nmos w=2.34u l=0.9u nf=4 m=2
XM4 net1 Vinn net2 VSS sg13_hv_nmos w=2.34u l=0.9u nf=4 m=2
XM5 net4 net4 net3 VDD sg13_hv_pmos w=2.34u l=0.8u nf=10 m=2
XM6 Voutp net4 net12 VDD sg13_hv_pmos w=2.34u l=0.8u nf=10 m=2
XM7 net3 net3 VDD VDD sg13_hv_pmos w=1.82u l=1.6u nf=18 m=3
XM8 net12 net3 VDD VDD sg13_hv_pmos w=1.82u l=1.6u nf=18 m=3
XM9 net2 net14 VSS VSS sg13_hv_nmos w=2.34u l=1.8u nf=14 m=2
R1 net11 VSS rppd r=63.388k
.ends
