* CMOS inverter. Ports and device names match the BAG inv_analog cell (in out VDD VSS; XN, XP),
* so that cell can stand in for this subcircuit as an abstract block.
.subckt inv in out VDD VSS
XN out in VSS VSS nmos w=0.8 l=lmin ng=2
XP out in VDD VDD pmos w=1.2 l=lmin ng=2
.ends inv
