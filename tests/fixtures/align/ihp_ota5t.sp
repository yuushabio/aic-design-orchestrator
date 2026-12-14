.subckt ota5t inp inn out vb vdd vss
xm1 n1 inp tail vss sg13_lv_nmos w=3.12u l=0.5u nf=2 m=2
xm2 out inn tail vss sg13_lv_nmos w=3.12u l=0.5u nf=2 m=2
xm3 n1 n1 vdd vdd sg13_lv_pmos w=3.12u l=0.5u nf=2 m=2
xm4 out n1 vdd vdd sg13_lv_pmos w=3.12u l=0.5u nf=2 m=2
xm5 tail vb vss vss sg13_lv_nmos w=3.12u l=1u nf=4 m=2
.ends ota5t
