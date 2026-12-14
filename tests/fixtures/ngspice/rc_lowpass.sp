* RC low-pass, fc = 1/(2*pi*1k*1u) = 159.15 Hz
.subckt rc in out
R1 in out 1k
C1 out 0 1u
.ends rc
