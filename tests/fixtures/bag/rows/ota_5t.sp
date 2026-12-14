* standard SPICE by aicdo netlist converter (ihp-sg13g2, dialect bag); source bagrow_ota_5t.cdl
.subckt bagrow_ota_5t inn inp vb out VDD VSS
*.ipin inn
*.ipin inp
*.ipin vb
*.opin out
*.iopin VDD
*.iopin VSS
XINN out inn tail VSS sg13_lv_nmos w=1.6u l=0.13u ng=4 m=1
XINP d1 inp tail VSS sg13_lv_nmos w=1.6u l=0.13u ng=4 m=1
XLD d1 d1 VDD VDD sg13_lv_pmos w=2.4u l=0.13u ng=4 m=1
XLO out d1 VDD VDD sg13_lv_pmos w=2.4u l=0.13u ng=4 m=1
XT tail vb VSS VSS sg13_lv_nmos w=1.6u l=0.13u ng=4 m=1
.ends
