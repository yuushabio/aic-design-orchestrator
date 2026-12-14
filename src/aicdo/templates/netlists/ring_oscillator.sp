* Five-stage ring oscillator: a NAND2 (enable) and four inverters. With en high the loop has five
* inversions and oscillates, with en low the NAND output is held high and the ring is parked.
.subckt ring_oscillator en out VDD VSS
XN1 en out n1 VDD VSS nand2
XI1 n1 n2 VDD VSS inv
XI2 n2 n3 VDD VSS inv
XI3 n3 n4 VDD VSS inv
XI4 n4 out VDD VSS inv
.ends ring_oscillator
