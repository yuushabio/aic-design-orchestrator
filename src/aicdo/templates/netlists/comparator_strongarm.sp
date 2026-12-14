* StrongARM latch comparator: clk low resets outp, outn and the pair's drains high, clk high
* evaluates: the side with the larger input pulls its opposite output low (inp > inn gives outn
* low and outp high)
.subckt comparator_strongarm inp inn clk outp outn VDD VSS
XM0 tail clk VSS VSS nmos w=8 l=lmin ng=4
XM1 x inp tail VSS nmos w=4 l=lmin ng=2
XM2 y inn tail VSS nmos w=4 l=lmin ng=2
XM3 outn outp x VSS nmos w=2 l=lmin ng=1
XM4 outp outn y VSS nmos w=2 l=lmin ng=1
XM5 outn outp VDD VDD pmos w=2.4 l=lmin ng=2
XM6 outp outn VDD VDD pmos w=2.4 l=lmin ng=2
XM7 outn clk VDD VDD pmos w=1.2 l=lmin ng=1
XM8 outp clk VDD VDD pmos w=1.2 l=lmin ng=1
XM9 x clk VDD VDD pmos w=1.2 l=lmin ng=1
XM10 y clk VDD VDD pmos w=1.2 l=lmin ng=1
.ends comparator_strongarm
