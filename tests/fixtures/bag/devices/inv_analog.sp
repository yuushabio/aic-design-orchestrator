* standard SPICE by aicdo netlist converter (ihp-sg13g2, dialect bag); source inv_analog.cdl
.subckt inv_analog in out VDD VSS
*.ipin in
*.opin out
*.iopin VDD
*.iopin VSS
XN out in VSS VSS sg13_lv_nmos w=0.8u l=0.13u ng=2 m=1
XP out in VDD VDD sg13_lv_pmos w=1.2u l=0.13u ng=2 m=1
.ends
