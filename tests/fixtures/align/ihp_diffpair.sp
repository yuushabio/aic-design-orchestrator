.subckt diffpair outp outn inp inn tail vss
xm0 outn inp tail vss sg13_lv_nmos w=1.04u l=0.5u nf=2 m=2
xm1 outp inn tail vss sg13_lv_nmos w=1.04u l=0.5u nf=2 m=2
.ends diffpair
