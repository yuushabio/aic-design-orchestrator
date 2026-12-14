* Buffer of four inverters (non-inverting). The subcircuit inv is added from the inverter template.
.subckt inv_chain in out VDD VSS
XI1 in n1 VDD VSS inv
XI2 n1 n2 VDD VSS inv
XI3 n2 n3 VDD VSS inv
XI4 n3 out VDD VSS inv
.ends inv_chain
